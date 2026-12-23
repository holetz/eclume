"""Dictation beside the queue, with a fake engine and the real ffmpeg."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import shutil
import threading
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from eclume_engines import EngineError, EngineOptions
from eclume_worker import dictation
from eclume_worker.config import WorkerConfig
from eclume_worker.health import RESTARTING_KEY
from eclume_worker.jobs import WARM_HOLD_S, EngineRegistry

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is required")


def clip(seconds: float) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16_000)
        audio.writeframes(b"\x00\x00" * int(16_000 * seconds))
    return buffer.getvalue()


class FakeEngine:
    name = "whisperx-local"

    def __init__(self, **_kwargs: Any) -> None:
        self.calls: list[tuple[Path, EngineOptions]] = []
        self.unloads = 0
        self.error: Exception | None = None
        self.meeting_started = threading.Event()
        self.meeting_release = threading.Event()
        self.dictation_hook: Any = None
        self.warmed: list[EngineOptions] = []
        self.warm_up_hook: Any = None

    def loaded_models(self) -> list[dict[str, Any]]:
        return [{"name": "large-v3-turbo", "kind": "asr"}] if self.warmed else []

    def warm_up(self, options: EngineOptions) -> None:
        if self.warm_up_hook:
            self.warm_up_hook()
        if self.error:
            raise self.error
        self.warmed.append(options)

    def dictate(self, path: Path, options: EngineOptions) -> Any:
        assert path.is_file()
        self.calls.append((path, options))
        if self.dictation_hook:
            self.dictation_hook()
        if self.error:
            raise self.error
        return SimpleNamespace(text="texto ditado", language=options.language or "en")

    def transcribe(self, *_args: Any) -> str:
        self.meeting_started.set()
        assert self.meeting_release.wait(10)
        return "meeting"

    def unload(self) -> None:
        self.unloads += 1
        self.warmed = []


type Setup = tuple[WorkerConfig, EngineRegistry, FakeEngine]


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Setup:
    monkeypatch.setattr(dictation, "MEMORY_DIR", tmp_path / "shm")
    (tmp_path / "shm").mkdir()
    config = WorkerConfig(work_dir=tmp_path / "work")
    engine = FakeEngine()
    registry = EngineRegistry(config, factory=lambda _name, **_kw: engine, hf_token=lambda: None)
    return config, registry, engine


def ask(config: WorkerConfig, registry: EngineRegistry, audio: bytes, **options: Any) -> dict:
    return asyncio.run(dictation.handle(config, registry, {"options": options}, audio))


def test_returns_the_text_and_leaves_no_file_nor_text_in_the_log(setup: Setup, caplog: pytest.LogCaptureFixture):
    config, registry, engine = setup
    caplog.set_level(logging.DEBUG)

    reply = ask(config, registry, clip(2), language="pt-BR", vocabulary=["Eclume"], model="large-v3-turbo")

    assert reply == {"ok": True, "text": "texto ditado", "language": "pt", "duration_ms": 2000}
    path, options = engine.calls[0]
    assert options.language == "pt"
    assert options.vocabulary == ("Eclume",)
    assert not path.parent.exists()
    assert "texto ditado" not in caplog.text


@pytest.mark.parametrize(
    ("audio", "code"),
    [(clip(306), "audio_too_long"), (b"#EXTM3U\n", "audio_decode_failed"), (b"", "audio_decode_failed")],
    # Without ids, pytest puts the clip's bytes in `PYTEST_CURRENT_TEST` and no subprocess starts.
    ids=["too-long", "playlist", "empty"],
)
def test_refuses_a_clip_that_is_too_long_or_not_audio(setup: Setup, audio: bytes, code: str):
    config, registry, engine = setup

    assert ask(config, registry, audio) == {"ok": False, "error_code": code}
    assert engine.calls == []
    assert list(dictation.MEMORY_DIR.iterdir()) == []


def test_takes_five_minutes_and_what_the_microphone_had_already_delivered(setup: Setup):
    config, registry, _ = setup
    for seconds in (dictation.MAX_CLIP_S, dictation.MAX_CLIP_S + dictation.TOLERANCE_S):
        assert ask(config, registry, clip(seconds))["duration_ms"] == seconds * 1000
    assert dictation.MAX_CLIP_S == 300


def test_engine_failure_replies_its_code(setup: Setup):
    config, registry, engine = setup
    engine.error = EngineError("out_of_memory", "no VRAM")

    assert ask(config, registry, clip(1)) == {"ok": False, "error_code": "out_of_memory"}


def test_does_not_wait_for_the_running_meeting(setup: Setup):
    config, registry, engine = setup
    meeting = threading.Thread(target=registry.run, args=("whisperx-local", Path("m"), EngineOptions(), None))
    meeting.start()
    try:
        assert engine.meeting_started.wait(10)
        assert ask(config, registry, clip(1))["ok"] is True
        assert meeting.is_alive()
    finally:
        engine.meeting_release.set()
        meeting.join(10)


def test_idle_unload_waits_for_the_dictation_in_flight(setup: Setup):
    config, registry, engine = setup
    seen: list[bool] = []
    engine.dictation_hook = lambda: seen.extend((registry.dictating, registry.unload_if_idle(0)))

    ask(config, registry, clip(1))

    assert seen == [True, False]
    assert engine.unloads == 0
    assert registry.dictating is False
    assert registry.unload_if_idle(0) is True


def test_an_engine_without_a_fast_path_transcribes_the_clip(setup: Setup):
    config, _, _ = setup
    asked: list[EngineOptions] = []

    def transcribe(_path: Path, options: EngineOptions) -> Any:
        asked.append(options)
        return SimpleNamespace(segments=[SimpleNamespace(text=" um "), SimpleNamespace(text="dois")], language="pt")

    plain = SimpleNamespace(transcribe=transcribe, unload=lambda: None)
    registry = EngineRegistry(config, factory=lambda _name, **_kw: plain, hf_token=lambda: None)

    assert ask(config, registry, clip(1), engine="cpu")["text"] == "um dois"
    assert (asked[0].diarize, asked[0].embeddings) == (False, False)


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(setup: Setup) -> Clock:
    _, registry, _ = setup
    registry.clock = clock = Clock()
    return clock


def test_a_warm_up_loads_the_model_once(setup: Setup):
    _, registry, engine = setup

    assert registry.warm_up("whisperx-local", EngineOptions()) is True
    assert registry.warm_up("whisperx-local", EngineOptions()) is False
    assert len(engine.warmed) == 1
    assert registry.dictating is False


def test_a_model_no_dictation_used_is_given_back_whatever_the_idle_setting(setup: Setup, clock: Clock):
    _, registry, engine = setup
    registry.warm_up("whisperx-local", EngineOptions())

    clock.now += WARM_HOLD_S - 1
    assert registry.unload_if_idle(0) is False, "the person may still be speaking"
    clock.now += 1
    assert registry.unload_if_idle(3600) is True
    assert engine.unloads == 1


def test_a_loaded_model_waits_for_a_recording_as_long_as_the_idle_time(setup: Setup, clock: Clock):
    """A clip of 300 s starts with the model loaded: the 300 s of idle would end while the person speaks."""
    config, registry, _ = setup
    registry.warm_up("whisperx-local", EngineOptions())
    ask(config, registry, clip(1))
    clock.now += 200
    assert registry.warm_up("whisperx-local", EngineOptions()) is False

    clock.now += WARM_HOLD_S - 1
    assert registry.unload_if_idle(300) is False
    clock.now += 1
    assert registry.unload_if_idle(300) is True, "nobody dictated: the hold ends"


def test_a_dictation_puts_a_warmed_model_back_on_the_idle_clock(setup: Setup, clock: Clock):
    config, registry, _ = setup
    registry.warm_up("whisperx-local", EngineOptions())
    ask(config, registry, clip(1))

    clock.now += WARM_HOLD_S
    assert registry.unload_if_idle(3600) is False
    # Loaded: a warm-up holds the model for its recording, and does not start the idle clock again.
    assert registry.warm_up("whisperx-local", EngineOptions()) is False
    clock.now += 3600 - WARM_HOLD_S
    assert registry.unload_if_idle(3600) is True


def test_a_short_dictation_ends_the_hold_of_its_recording(setup: Setup, clock: Clock):
    config, registry, _ = setup
    registry.warm_up("whisperx-local", EngineOptions())
    ask(config, registry, clip(1))

    clock.now += 60
    assert registry.unload_if_idle(60) is True, "the operator's idle time applies again"


def test_a_warm_up_in_progress_holds_the_idle_unload_and_the_recycle(setup: Setup):
    _, registry, engine = setup
    seen: list[bool] = []
    engine.warm_up_hook = lambda: seen.extend((registry.dictating, registry.busy, registry.unload_if_idle(0)))

    registry.warm_up("whisperx-local", EngineOptions())

    assert seen == [True, False, False]


def test_a_warm_up_is_refused_while_a_meeting_or_a_dictation_runs(setup: Setup):
    config, registry, engine = setup
    refused: list[bool] = []
    engine.dictation_hook = lambda: refused.append(registry.warm_up("whisperx-local", EngineOptions()))
    ask(config, registry, clip(1))
    registry.current_job = "transcribe:r1:1"
    refused.append(registry.warm_up("whisperx-local", EngineOptions()))

    assert refused == [False, False]
    assert engine.warmed == []


def test_a_dictation_and_a_warm_up_are_refused_while_a_game_holds_the_gpu(setup: Setup):
    config, registry, engine = setup
    registry.on_hold = True

    assert ask(config, registry, clip(1)) == {"ok": False, "error_code": "host_in_use"}
    assert registry.warm_up("whisperx-local", EngineOptions()) is False
    assert (engine.calls, engine.warmed) == ([], [])

    registry.on_hold = False
    assert ask(config, registry, clip(1))["ok"] is True


def test_a_game_takes_the_model_a_recording_in_progress_was_keeping(setup: Setup):
    _, registry, engine = setup
    registry.warm_up("whisperx-local", EngineOptions())
    assert registry.unload_if_idle(0) is False

    assert registry.free() is True
    assert engine.unloads == 1
    # Nothing left to unload, and nothing in use either.
    assert registry.free() is True
    assert engine.unloads == 1


def test_the_gpu_is_not_freed_under_a_dictation_nor_under_a_meeting(setup: Setup):
    config, registry, engine = setup
    freed: list[bool] = []
    engine.dictation_hook = lambda: freed.append(registry.free())
    ask(config, registry, clip(1))
    registry.current_job = "transcribe:r1:1"
    freed.append(registry.free())

    assert freed == [False, False]
    assert engine.unloads == 0


def test_a_warm_up_does_nothing_on_an_engine_that_has_no_model_to_load(setup: Setup):
    config, _, _ = setup
    plain = SimpleNamespace(transcribe=None, unload=lambda: None)
    registry = EngineRegistry(config, factory=lambda _name, **_kw: plain, hf_token=lambda: None)

    assert registry.warm_up("cpu", EngineOptions()) is False


def test_a_failed_warm_up_leaves_the_registry_free(setup: Setup, clock: Clock):
    config, registry, engine = setup
    engine.error = EngineError("out_of_memory", "no VRAM")
    with pytest.raises(EngineError):
        registry.warm_up("whisperx-local", EngineOptions())
    assert registry.dictating is False

    engine.error = None
    assert ask(config, registry, clip(1))["ok"] is True
    clock.now += WARM_HOLD_S
    assert registry.unload_if_idle(3600) is False


def test_a_failed_warm_up_does_not_recycle_the_worker_under_its_dictation(setup: Setup, clock: Clock):
    _, registry, engine = setup
    engine.error = EngineError("out_of_memory", "no VRAM")
    with pytest.raises(EngineError):
        registry.warm_up("whisperx-local", EngineOptions())
    assert registry.unload_if_idle(0) is False
    clock.now += WARM_HOLD_S
    assert registry.unload_if_idle(3600) is True


def warm(registry: EngineRegistry, **options: Any) -> dict:
    return asyncio.run(dictation.handle_warm_up(registry, {"options": options}))


def test_a_warm_up_asks_for_the_model_its_dictation_will_use(setup: Setup, caplog: pytest.LogCaptureFixture):
    config, registry, engine = setup
    caplog.set_level(logging.INFO)

    assert warm(registry, language="pt-BR", model="large-v3-turbo", compute_type="int8") == {}
    ask(config, registry, clip(1), language="pt-BR", model="large-v3-turbo", compute_type="int8")

    assert engine.warmed == [engine.calls[0][1]]
    assert "model loaded ahead of a dictation" in caplog.text


def test_a_failed_warm_up_only_goes_to_the_log(setup: Setup, caplog: pytest.LogCaptureFixture):
    _, registry, engine = setup
    engine.error = RuntimeError("segredo")

    assert warm(registry) == {}
    assert "warm-up failed: RuntimeError" in caplog.text
    assert "segredo" not in caplog.text


class Keys:
    def __init__(self, **keys: Any) -> None:
        self.keys: dict[str, Any] = keys

    async def getdel(self, key: str) -> Any:
        return self.keys.pop(key, None)

    async def delete(self, key: str) -> None:
        self.keys.pop(key, None)


def test_a_new_process_ends_the_restart_and_takes_the_warm_up_that_waited(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
):
    config, registry, engine = setup
    listening: list[str] = []

    async def serve(redis: Keys, channel: str, _handler: Any, *, stop: asyncio.Event, ready: Any) -> None:
        assert not stop.is_set()
        listening.append(channel)
        await ready()

    monkeypatch.setattr(dictation.rpc, "serve", serve)
    redis = Keys()
    redis.keys = {RESTARTING_KEY: 1, dictation.PENDING_WARM_UP_KEY: json.dumps({"language": "pt"}).encode()}

    for _ in range(2):
        asyncio.run(dictation.serve_dictations(redis, config, registry, asyncio.Event()))

    assert set(listening) == {"eclume:gpu:dictation", "eclume:gpu:dictation:warm-up"}
    assert redis.keys == {}
    assert [options.language for options in engine.warmed] == ["pt"]
