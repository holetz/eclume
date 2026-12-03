"""Dictation beside the queue, with a fake engine and the real ffmpeg."""

from __future__ import annotations

import asyncio
import io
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
from eclume_worker.jobs import EngineRegistry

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
    [(clip(121), "audio_too_long"), (b"#EXTM3U\n", "audio_decode_failed"), (b"", "audio_decode_failed")],
    # Without ids, pytest puts the clip's bytes in `PYTEST_CURRENT_TEST` and no subprocess starts.
    ids=["too-long", "playlist", "empty"],
)
def test_refuses_a_clip_that_is_too_long_or_not_audio(setup: Setup, audio: bytes, code: str):
    config, registry, engine = setup

    assert ask(config, registry, audio) == {"ok": False, "error_code": code}
    assert engine.calls == []
    assert list(dictation.MEMORY_DIR.iterdir()) == []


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
