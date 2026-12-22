"""Engine `whisperx-local` over a fake `whisperx` module: the shape of the calls and the rules."""

from __future__ import annotations

import dataclasses
import logging
import re
import subprocess
import sys
import threading
import types
import weakref
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from eclume_engines import EngineOptions, Turn, get_engine, whisperx_local
from eclume_engines.base import EngineError
from eclume_engines.hf_token import resolve_hf_token
from eclume_engines.vram import PeakVram, initial_batch_size
from eclume_engines.whisperx_local import (
    DIARIZATION_MODEL,
    EMBEDDING_MODEL,
    WARN_ALIGN_PARTIAL,
    WARN_BATCH_REDUCED,
    WARN_FALLBACK_MEDIUM,
    WARN_FLOAT16_REJECTED,
    WARN_HINT_REDECODED,
    WARN_NO_ACCESS,
    WARN_NO_TOKEN,
    WhisperXLocalEngine,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

AUDIO = Path("/tmp/audio.ogg")  # noqa: S108 — the fake does not open the file


class FakeAudio:
    """Only the `len` of the samples array matters to the engine."""

    def __init__(self, samples: int) -> None:
        self.samples = samples

    def __len__(self) -> int:
        return self.samples


class FakeVram:
    def __init__(self, free: int | None = 6000) -> None:
        self.free = free
        self.used = [400, 2610, 2610, 3250, 3250, 4230]  # before/after each load: ASR, aligner, pyannote

    def free_mb(self) -> int | None:
        return self.free

    def used_mb(self) -> int | None:
        return self.used.pop(0) if self.free is not None and self.used else None

    @contextmanager
    def track(self) -> Iterator[PeakVram]:
        peak = PeakVram(baseline=300)
        yield peak
        peak.observe(2800)


class FakeAlignModel:
    """Class instance: `object()` does not accept `weakref`."""


@dataclasses.dataclass(frozen=True)
class FakeAsrOptions:
    hotwords: str | None = None


class FakeWhisperX:
    """Record the calls; `oom_batches` defines the batches that run out of memory."""

    def __init__(self, oom_batches: set[int] | None = None, oom_models: set[str] | None = None) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.oom_batches = oom_batches or set()
        self.oom_models = oom_models or set()
        # What a batch in `oom_batches` raises: CTranslate2's text, or pyannote's VAD `MemoryError`.
        # A fresh exception each time: a reused one keeps its traceback, and the traceback keeps the model.
        self.oom_error: Callable[[], Exception] = lambda: RuntimeError("CUDA failed with error out of memory")
        self.hotwords: list[str | None] = []  # the hotwords the ASR saw in each transcribe
        self.model_calls: list[dict[str, Any]] = []  # the kwargs of each `WhisperModel.transcribe`
        # Segments (start, end, text) the next `WhisperModel.transcribe` calls return, one list per call.
        self.scripted: list[list[tuple[float, float, str]]] = []
        self.models: list[tuple[str, weakref.ref]] = []  # (role, weak reference) of each model created

    def track(self, kind: str, model: Any) -> Any:
        self.models.append((kind, weakref.ref(model)))
        return model

    def alive(self) -> list[str]:
        return [kind for kind, ref in self.models if ref() is not None]

    def module(self) -> types.ModuleType:
        mod = types.ModuleType("whisperx")
        mod.load_audio = self.load_audio
        mod.load_model = self.load_model
        mod.load_align_model = self.load_align_model
        mod.align = self.align
        mod.assign_word_speakers = self.assign_word_speakers
        return mod

    def load_audio(self, path: str) -> FakeAudio:
        self.calls.append(("load_audio", path))
        return FakeAudio(16_000 * 90)

    def load_model(self, model: str, device: str, *, compute_type: str, language: str | None) -> Any:
        self.calls.append(("load_model", (model, device, compute_type, language)))
        fake = self

        class Model:
            """The `faster_whisper.WhisperModel` under the pipeline: dictation and sequential decoding call it."""

            def transcribe(self, audio: Any, **kw: Any) -> tuple[Any, Any]:
                fake.calls.append(("dictation", kw))
                fake.model_calls.append(kw)
                if model in fake.oom_models:
                    msg = "CUDA failed with error out of memory"
                    raise RuntimeError(msg)
                segments = [
                    types.SimpleNamespace(start=0.0, end=30.0, text=" Olá, tudo bem? "),
                    types.SimpleNamespace(start=30.0, end=45.0, text=" "),
                ]
                if fake.scripted:
                    segments = [types.SimpleNamespace(start=a, end=b, text=t) for a, b, t in fake.scripted.pop(0)]
                return iter(segments), types.SimpleNamespace(language=kw["language"] or "en", duration=90.0)

        class Pipeline:
            options = FakeAsrOptions()
            model = Model()

            def transcribe(self, audio: Any, *, batch_size: int, language: str | None, progress_callback: Any) -> dict:
                fake.calls.append(("transcribe", (model, batch_size, language)))
                fake.hotwords.append(self.options.hotwords)
                if model in fake.oom_models:
                    msg = "CUDA failed with error out of memory"
                    raise RuntimeError(msg)
                if batch_size in fake.oom_batches:
                    raise fake.oom_error()
                progress_callback(50.0)
                return {
                    "segments": [
                        {"start": 0.0, "end": 2.0, "text": " Olá, tudo bem?"},
                        {"start": 2.5, "end": 4.0, "text": " Tudo ótimo."},
                    ],
                    # With no requested language, WhisperX returns the detected one.
                    "language": language or "en",
                }

        return self.track("asr", Pipeline())

    def load_align_model(self, *, language_code: str, device: str) -> tuple[Any, dict]:
        self.calls.append(("load_align_model", (language_code, device)))
        return self.track("alignment", FakeAlignModel()), {
            "language": language_code,
            "dictionary": {},
            "type": "huggingface",
        }

    def align(self, segments: list, model: Any, metadata: dict, audio: Any, device: str, **kw: Any) -> dict:
        self.calls.append(("align", kw))
        return {
            "segments": [
                {
                    "start": 0.1,
                    "end": 1.9,
                    "text": " Olá, tudo bem?",
                    "words": [
                        {"word": "Olá,", "start": 0.1, "end": 0.5, "score": 0.9},
                        {"word": "tudo", "start": 0.6, "end": 1.0, "score": 0.8},
                        {"word": "bem?", "start": 1.1, "end": 1.9, "score": 0.7},
                    ],
                },
                {
                    "start": 2.5,
                    "end": 4.0,
                    "text": " Tudo ótimo.",
                    "words": [
                        {"word": "Tudo", "start": 2.5, "end": 2.9, "score": 0.95},
                        {"word": "2026", "start": None, "end": None},
                        {"word": "ótimo.", "start": 3.0, "end": 4.0, "score": float("nan")},
                    ],
                },
            ]
        }

    def assign_word_speakers(self, diarize_df: Any, result: dict, *, fill_nearest: bool) -> dict:
        self.calls.append(("assign_word_speakers", fill_nearest))
        for seg, speaker in zip(result["segments"], ["SPEAKER_01", "SPEAKER_00"], strict=True):
            seg["speaker"] = speaker
        for word, speaker in zip(
            result["segments"][0]["words"], ["SPEAKER_01", "SPEAKER_01", "SPEAKER_00"], strict=True
        ):
            word["speaker"] = speaker
        return result

    def diarize_module(self) -> types.ModuleType:
        fake = self
        mod = types.ModuleType("whisperx.diarize")

        class DiarizationPipeline:
            def __init__(self, *, model_name: str, token: str, device: str) -> None:
                fake.calls.append(("DiarizationPipeline", (model_name, token, device)))
                fake.track("diarization", self)

            def __call__(self, audio: Any, **kw: Any) -> Any:
                fake.calls.append(("diarize", kw))
                kw["progress_callback"](100.0)
                df = {"start": [0.5, 2.0], "end": [1.9, 4.25], "speaker": ["SPEAKER_01", "SPEAKER_00"]}
                if kw["return_embeddings"]:
                    return df, {"SPEAKER_00": [0.1, 0.2], "SPEAKER_01": [0.3, 0.4]}
                return df

        mod.DiarizationPipeline = DiarizationPipeline
        return mod

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


class EmptyCacheSpy:
    """Fake `torch`: on each `empty_cache`, note which models created by `source` are still alive."""

    def __init__(self) -> None:
        self.source: FakeWhisperX | None = None
        self.snapshots: list[tuple[str, ...]] = []

    def empty_cache(self) -> None:
        self.snapshots.append(tuple(self.source.alive()) if self.source else ())


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> EmptyCacheSpy:
    spy = EmptyCacheSpy()
    torch = types.ModuleType("torch")
    torch.cuda = types.SimpleNamespace(is_available=lambda: True, empty_cache=spy.empty_cache)
    monkeypatch.setitem(sys.modules, "torch", torch)
    return spy


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeWhisperX:
    fake = FakeWhisperX()
    install(monkeypatch, fake)
    return fake


def install(monkeypatch: pytest.MonkeyPatch, fake: FakeWhisperX) -> None:
    alignment = types.ModuleType("whisperx.alignment")
    alignment.DEFAULT_ALIGN_MODELS_HF = {"pt": "jonatasgrosman/wav2vec2-large-xlsr-53-portuguese"}
    monkeypatch.setitem(sys.modules, "whisperx", fake.module())
    monkeypatch.setitem(sys.modules, "whisperx.asr", types.ModuleType("whisperx.asr"))
    monkeypatch.setitem(sys.modules, "whisperx.diarize", fake.diarize_module())
    monkeypatch.setitem(sys.modules, "whisperx.alignment", alignment)


def engine(token: str | None = "hf_x", free: int | None = 6000) -> WhisperXLocalEngine:
    return WhisperXLocalEngine(hf_token=token, device="cuda", vram=FakeVram(free))


def test_factory_returns_the_whisperx_engine():
    assert get_engine("whisperx-local", vram=FakeVram()).name == "whisperx-local"


def test_full_pipeline_with_diarization_and_embeddings(fake: FakeWhisperX):
    stages: list[tuple[str, float]] = []
    result = engine().transcribe(
        AUDIO, EngineOptions(min_speakers=2, max_speakers=3), lambda s, p: stages.append((s, p))
    )

    assert fake.names() == [
        "load_audio",
        "load_model",
        "transcribe",
        "load_align_model",
        "align",
        "DiarizationPipeline",
        "diarize",
        "assign_word_speakers",
    ]
    assert ("load_model", ("large-v3-turbo", "cuda", "int8_float16", "pt")) in fake.calls
    assert ("DiarizationPipeline", (DIARIZATION_MODEL, "hf_x", "cuda")) in fake.calls
    diarize_kw = dict(fake.calls)["diarize"]
    assert diarize_kw["min_speakers"] == 2
    assert diarize_kw["max_speakers"] == 3
    assert diarize_kw["return_embeddings"] is True
    assert dict(fake.calls)["assign_word_speakers"] is True

    assert result.model == "large-v3-turbo"
    assert result.compute_type == "int8_float16"
    assert result.batch_size == 4
    assert result.duration_s == 90.0
    assert result.align_model == "jonatasgrosman/wav2vec2-large-xlsr-53-portuguese"
    assert result.diarization_model == DIARIZATION_MODEL
    assert result.embedding_model == EMBEDDING_MODEL
    assert result.speaker_embeddings == {"SPEAKER_00": [0.1, 0.2], "SPEAKER_01": [0.3, 0.4]}
    assert result.peak_vram_mb == 2500
    assert result.warnings == []

    first, second = result.segments
    assert first.speaker == "SPEAKER_01"
    assert first.text == "Olá, tudo bem?"
    assert [w.text for w in first.words] == ["Olá,", "tudo", "bem?"]
    assert first.confidence == pytest.approx(0.8)
    assert second.words[1].start is None
    assert second.words[2].score is None  # NaN becomes absence
    assert [s for s, _ in stages] == ["asr", "asr", "align", "diarize", "diarize", "embed"]
    assert result.turns == [Turn(0.5, 1.9, "SPEAKER_01"), Turn(2.0, 4.25, "SPEAKER_00")]


def test_words_keep_the_speaker_assign_word_speakers_wrote(fake: FakeWhisperX):
    result = engine().transcribe(AUDIO, EngineOptions())

    first, second = result.segments
    assert [w.speaker for w in first.words] == ["SPEAKER_01", "SPEAKER_01", "SPEAKER_00"]
    assert first.speaker == "SPEAKER_01"
    assert [w.speaker for w in second.words] == [None, None, None]


def test_without_token_degrades_to_one_speaker(fake: FakeWhisperX):
    result = engine(token=None).transcribe(AUDIO, EngineOptions())
    assert "DiarizationPipeline" not in fake.names()
    assert result.warnings == [WARN_NO_TOKEN]
    assert result.speaker_embeddings == {}
    assert result.diarization_model is None
    assert result.embedding_model is None
    assert all(s.speaker is None for s in result.segments)
    assert result.turns == []


def test_without_requested_diarization_no_warning(fake: FakeWhisperX):
    result = engine(token=None).transcribe(AUDIO, EngineOptions(diarize=False))
    assert result.warnings == []
    assert "DiarizationPipeline" not in fake.names()
    assert result.turns == []


def test_diarization_without_embeddings(fake: FakeWhisperX):
    result = engine().transcribe(AUDIO, EngineOptions(embeddings=False))
    assert dict(fake.calls)["diarize"]["return_embeddings"] is False
    assert result.speaker_embeddings == {}
    assert result.embedding_model is None
    assert result.diarization_model == DIARIZATION_MODEL


def test_oom_halves_the_batch(monkeypatch: pytest.MonkeyPatch):
    fake = FakeWhisperX(oom_batches={4, 2})
    install(monkeypatch, fake)
    result = engine().transcribe(AUDIO, EngineOptions(diarize=False))
    batches = [args[1] for name, args in fake.calls if name == "transcribe"]
    assert batches == [4, 2, 1]
    assert result.batch_size == 1
    assert result.warnings == [WARN_BATCH_REDUCED]


def test_vad_memory_error_halves_the_batch(monkeypatch: pytest.MonkeyPatch):
    # pyannote's VAD inside whisperx's transcribe runs out of memory with a `MemoryError` and no "out of memory".
    fake = FakeWhisperX(oom_batches={4, 2})
    fake.oom_error = lambda: MemoryError(
        "batch_size ( 32) is probably too large. Try with a smaller value until memory error disappears."
    )
    install(monkeypatch, fake)
    result = engine().transcribe(AUDIO, EngineOptions(diarize=False))
    batches = [args[1] for name, args in fake.calls if name == "transcribe"]
    assert batches == [4, 2, 1]
    assert result.batch_size == 1
    assert result.warnings == [WARN_BATCH_REDUCED]


@pytest.mark.parametrize(
    ("kwargs", "free"),
    [({"oom_batches": {4}}, 6000), ({"oom_models": {"large-v3-turbo"}}, 3000)],
    ids=["halve-the-batch", "fall-back-to-medium"],
)
def test_oom_in_the_asr_frees_the_model_before_the_reload(
    monkeypatch: pytest.MonkeyPatch, spy: EmptyCacheSpy, kwargs: dict, free: int
):
    fake = FakeWhisperX(**kwargs)
    spy.source = fake
    install(monkeypatch, fake)
    engine(free=free).transcribe(AUDIO, EngineOptions(diarize=False))
    # Each ASR that blew up leaves an `empty_cache`; in it the model is already unreachable.
    retreats = sum(kind == "asr" for kind, _ in fake.models) - 1
    assert retreats >= 1
    assert all("asr" not in alive for alive in spy.snapshots[:retreats]), spy.snapshots


def test_fixed_batch_in_the_constructor(fake: FakeWhisperX):
    eng = WhisperXLocalEngine(hf_token=None, vram=FakeVram(6000), batch_size=4)
    assert eng.transcribe(AUDIO, EngineOptions(diarize=False)).batch_size == 4


def test_persistent_oom_falls_back_to_medium(monkeypatch: pytest.MonkeyPatch):
    fake = FakeWhisperX(oom_models={"large-v3-turbo"})
    install(monkeypatch, fake)
    result = engine(free=3000).transcribe(AUDIO, EngineOptions(diarize=False))
    transcribes = [args[:2] for name, args in fake.calls if name == "transcribe"]
    assert transcribes == [("large-v3-turbo", 2), ("large-v3-turbo", 1), ("medium", 2)]
    assert result.model == "medium"
    assert result.warnings == [WARN_BATCH_REDUCED, WARN_FALLBACK_MEDIUM]


def test_oom_even_on_medium_fails_with_out_of_memory(monkeypatch: pytest.MonkeyPatch):
    fake = FakeWhisperX(oom_models={"large-v3-turbo", "medium"})
    install(monkeypatch, fake)
    with pytest.raises(EngineError) as info:
        engine(free=1000).transcribe(AUDIO, EngineOptions(diarize=False))
    assert info.value.code == "out_of_memory"


def test_float16_is_refused(fake: FakeWhisperX):
    result = engine().transcribe(AUDIO, EngineOptions(compute_type="float16", diarize=False))
    assert result.compute_type == "int8_float16"
    assert result.warnings == [WARN_FLOAT16_REJECTED]


def test_compute_type_refused_by_the_backend_falls_back_to_int8(monkeypatch: pytest.MonkeyPatch):
    fake = FakeWhisperX()
    original = fake.load_model

    def load_model(model: str, device: str, *, compute_type: str, language: str) -> Any:
        if compute_type == "int8_float16":
            msg = "Requested int8_float16 compute type, but the target device does not support it"
            raise ValueError(msg)
        return original(model, device, compute_type=compute_type, language=language)

    fake.load_model = load_model
    install(monkeypatch, fake)
    result = engine().transcribe(AUDIO, EngineOptions(diarize=False))
    assert result.compute_type == "int8"


def test_decode_error(monkeypatch: pytest.MonkeyPatch, fake: FakeWhisperX):
    def boom(_path: str) -> None:
        msg = "ffmpeg: invalid data"
        raise RuntimeError(msg)

    monkeypatch.setattr(sys.modules["whisperx"], "load_audio", boom)
    with pytest.raises(EngineError) as info:
        engine().transcribe(AUDIO, EngineOptions())
    assert info.value.code == "audio_decode_failed"


class _Response:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


def _hub_error(status: int, message: str = "hub answered") -> Exception:
    """Stand-in for huggingface_hub's `HfHubHTTPError`: same class name, the response on `.response`."""
    error = type("HfHubHTTPError", (Exception,), {})(message)
    error.response = _Response(status)  # type: ignore[attr-defined]
    return error


@pytest.mark.parametrize(
    "error",
    [
        _hub_error(503, "503 Server Error: Service Unavailable"),
        _hub_error(429, "429 Client Error: Too Many Requests"),
        _hub_error(500, "restricted upstream: 403 shards unavailable"),
        type("ConnectionError", (Exception,), {})("Max retries exceeded"),
        type("LocalEntryNotFoundError", (Exception,), {})("cannot find the files and outgoing traffic is disabled"),
    ],
    ids=["503", "429", "500-with-misleading-text", "connection", "offline-cache-miss"],
)
def test_a_hub_blip_fails_retryable_and_never_skips_diarization(
    monkeypatch: pytest.MonkeyPatch, fake: FakeWhisperX, error: Exception
):
    class Blip:
        def __init__(self, **_kw: Any) -> None:
            raise error

    monkeypatch.setattr(sys.modules["whisperx.diarize"], "DiarizationPipeline", Blip)
    with pytest.raises(EngineError) as info:
        engine().transcribe(AUDIO, EngineOptions())
    assert info.value.code == "transient_failure"


@pytest.mark.parametrize("status", [401, 403, 404])
def test_a_hub_refusal_status_is_no_access(monkeypatch: pytest.MonkeyPatch, fake: FakeWhisperX, status: int):
    class Refused:
        def __init__(self, **_kw: Any) -> None:
            raise _hub_error(status)

    monkeypatch.setattr(sys.modules["whisperx.diarize"], "DiarizationPipeline", Refused)
    assert engine().transcribe(AUDIO, EngineOptions()).warnings == [WARN_NO_ACCESS]


def test_status_numbers_inside_other_numbers_are_not_access(monkeypatch: pytest.MonkeyPatch, fake: FakeWhisperX):
    class Boom:
        def __init__(self, **_kw: Any) -> None:
            msg = "shard 14031 of 14403 failed"
            raise RuntimeError(msg)

    monkeypatch.setattr(sys.modules["whisperx.diarize"], "DiarizationPipeline", Boom)
    with pytest.raises(EngineError) as info:
        engine().transcribe(AUDIO, EngineOptions())
    assert info.value.code == "diarization_failed"


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (MemoryError(), "out_of_memory"),
        (subprocess.CalledProcessError(-9, ["ffmpeg"]), "transient_failure"),
        (subprocess.TimeoutExpired(["ffmpeg"], 60), "transient_failure"),
        (OSError(28, "No space left on device"), "transient_failure"),
        (RuntimeError("ffmpeg: invalid data"), "audio_decode_failed"),
    ],
    ids=["memory", "killed", "timeout", "enospc", "plain"],
)
def test_load_audio_failures_are_classified(
    monkeypatch: pytest.MonkeyPatch, fake: FakeWhisperX, error: Exception, code: str
):
    def boom(_path: str) -> None:
        raise error

    monkeypatch.setattr(sys.modules["whisperx"], "load_audio", boom)
    with pytest.raises(EngineError) as info:
        engine().transcribe(AUDIO, EngineOptions())
    assert info.value.code == code
    with pytest.raises(EngineError) as dictation:
        engine().dictate(AUDIO, EngineOptions())
    assert dictation.value.code == code


def test_diarization_failure_with_a_token_fails_the_job(monkeypatch: pytest.MonkeyPatch, fake: FakeWhisperX):
    original = sys.modules["whisperx.diarize"].DiarizationPipeline

    class Boom(original):
        def __call__(self, audio: Any, **kw: Any) -> Any:
            msg = "shape mismatch in segmentation"
            raise RuntimeError(msg)

    monkeypatch.setattr(sys.modules["whisperx.diarize"], "DiarizationPipeline", Boom)
    with pytest.raises(EngineError) as info:
        engine().transcribe(AUDIO, EngineOptions())
    assert info.value.code == "diarization_failed"


@pytest.mark.parametrize(
    "error",
    [
        AttributeError("'NoneType' object has no attribute 'to'"),  # pyannote 4 returns None on a 403
        RuntimeError("403 Client Error: Cannot access gated repo. Not in the authorized list."),
        type("GatedRepoError", (Exception,), {})("access denied"),
    ],
)
def test_without_access_to_the_gated_model_degrades(
    monkeypatch: pytest.MonkeyPatch, fake: FakeWhisperX, error: Exception
):
    class NoAccess:
        def __init__(self, **_kw: Any) -> None:
            raise error

    monkeypatch.setattr(sys.modules["whisperx.diarize"], "DiarizationPipeline", NoAccess)
    result = engine().transcribe(AUDIO, EngineOptions())
    assert result.warnings == [WARN_NO_ACCESS]
    assert result.diarization_model is None
    assert result.speaker_embeddings == {}
    assert all(s.speaker is None for s in result.segments)
    assert result.turns == []


def test_asr_stays_resident_between_jobs_and_the_stage_leaves(fake: FakeWhisperX):
    eng = engine()
    eng.transcribe(AUDIO, EngineOptions())
    assert [m["kind"] for m in eng.loaded_models()] == ["asr"]
    eng.transcribe(AUDIO, EngineOptions())
    # The second job does not reload the ASR; the aligner and pyannote come back on each job.
    assert fake.names().count("load_model") == 1
    assert fake.names().count("load_align_model") == 2
    assert fake.names().count("DiarizationPipeline") == 2
    eng.unload()
    assert eng.loaded_models() == []


def test_tight_vram_unloads_the_asr_before_the_stage(fake: FakeWhisperX):
    eng = engine(free=1500)
    eng.transcribe(AUDIO, EngineOptions())
    eng.transcribe(AUDIO, EngineOptions())
    assert fake.names().count("load_model") == 2
    assert eng.loaded_models() == []


def test_single_slot_as_before(fake: FakeWhisperX):
    eng = WhisperXLocalEngine(hf_token="hf_x", device="cuda", vram=FakeVram(), keep_asr_resident=False)
    eng.transcribe(AUDIO, EngineOptions())
    assert [m["kind"] for m in eng.loaded_models()] == ["diarization"]
    eng.transcribe(AUDIO, EngineOptions())
    assert fake.names().count("load_model") == 2


def test_oom_in_the_stage_with_resident_asr_unloads_and_repeats(monkeypatch: pytest.MonkeyPatch, fake: FakeWhisperX):
    eng = engine()
    tries = []
    original = fake.align

    def align_oom_once(*args: Any, **kw: Any) -> dict:
        tries.append([m["kind"] for m in eng.loaded_models()])
        if len(tries) == 1:
            msg = "CUDA out of memory"
            raise RuntimeError(msg)
        return original(*args, **kw)

    monkeypatch.setattr(sys.modules["whisperx"], "align", align_oom_once)
    result = eng.transcribe(AUDIO, EngineOptions(diarize=False))
    assert tries == [["asr", "alignment"], ["alignment"]]
    assert result.segments


class SliceableAudio(FakeAudio):
    """Audio whose slices and joins keep only their length."""

    def __getitem__(self, cut: slice) -> SliceableAudio:
        return SliceableAudio(len(range(*cut.indices(self.samples))))


@dataclasses.dataclass
class StretchedSegment:
    """A 90 s recording whose second segment crosses a long silence, and what the aligner received."""

    chunks: list[dict[str, int]]
    errors: list[Exception] = dataclasses.field(default_factory=list)  # raised by the next long-segment calls
    received: list[tuple[float, list[tuple[float, float]]]] = dataclasses.field(default_factory=list)

    def align(self, segments: list, _model: Any, _metadata: dict, audio: Any, _device: str, **_kw: Any) -> dict:
        self.received.append((len(audio) / 16_000, [(s["start"], s["end"]) for s in segments]))
        if len(audio) != 16_000 * 90 and self.errors:
            raise self.errors.pop(0)
        return {
            "segments": [
                {**s, "words": [{"word": s["text"].strip(), "start": s["start"], "end": s["end"], "score": 0.9}]}
                for s in segments
            ]
        }


@pytest.fixture
def stretched(monkeypatch: pytest.MonkeyPatch, fake: FakeWhisperX) -> StretchedSegment:
    # The segment starts at 5 s: 2 s of speech, a silence, 3 s of speech.
    case = StretchedSegment([{"start": 0, "end": 2 * 16_000}, {"start": 72 * 16_000, "end": 75 * 16_000}])
    fake.scripted = [[(0.0, 4.0, " Antes."), (5.0, 80.0, " Esticado."), (81.0, 85.0, " Depois.")]]
    whisperx = sys.modules["whisperx"]
    monkeypatch.setattr(whisperx, "align", case.align)
    monkeypatch.setattr(whisperx, "load_audio", lambda _path: SliceableAudio(16_000 * 90))
    vad = types.ModuleType("faster_whisper.vad")
    vad.get_speech_timestamps = lambda _samples: case.chunks
    numpy = types.ModuleType("numpy")
    numpy.concatenate = lambda parts: SliceableAudio(sum(len(part) for part in parts))
    monkeypatch.setitem(sys.modules, "faster_whisper.vad", vad)
    monkeypatch.setitem(sys.modules, "numpy", numpy)
    return case


STRETCHED_OPTIONS = EngineOptions(diarize=False, decoding="sequential")


def test_a_segment_stretched_over_silence_takes_only_its_speech_to_the_aligner(stretched: StretchedSegment):
    result = engine().transcribe(AUDIO, STRETCHED_OPTIONS)

    assert stretched.received == [(90.0, [(0.0, 4.0), (81.0, 85.0)]), (5.0, [(0.0, 5.0)])]
    assert [s.text for s in result.segments] == ["Antes.", "Esticado.", "Depois."]
    # The only word spans the join, so it stays in the speech that holds its middle.
    word = result.segments[1].words[0]
    assert (word.start, word.end) == (77.0, 80.0)
    assert result.warnings == []


@pytest.mark.parametrize("chunks", [[], [{"start": 0, "end": 61 * 16_000}]])
def test_a_long_segment_with_no_bounded_speech_is_kept_without_words(stretched: StretchedSegment, chunks: list):
    stretched.chunks = chunks
    result = engine().transcribe(AUDIO, STRETCHED_OPTIONS)

    assert len(stretched.received) == 1
    kept = result.segments[1]
    assert (kept.start, kept.end, kept.text, kept.words) == (5.0, 80.0, "Esticado.", [])
    assert result.warnings == [WARN_ALIGN_PARTIAL]


def test_oom_on_a_long_segment_unloads_the_asr_and_then_keeps_the_segment(stretched: StretchedSegment):
    stretched.errors = [RuntimeError("CUDA out of memory") for _ in range(2)]
    eng = engine()
    result = eng.transcribe(AUDIO, STRETCHED_OPTIONS)

    assert [seconds for seconds, _ in stretched.received] == [90.0, 5.0, 90.0, 5.0]
    assert [s.text for s in result.segments] == ["Antes.", "Esticado.", "Depois."]
    assert result.segments[1].words == []
    assert result.segments[0].words
    assert result.warnings == [WARN_ALIGN_PARTIAL]


def test_another_failure_on_a_long_segment_still_fails_the_job(stretched: StretchedSegment):
    stretched.errors = [RuntimeError("boom")]
    with pytest.raises(EngineError) as error:
        engine().transcribe(AUDIO, STRETCHED_OPTIONS)
    assert error.value.code == "alignment_failed"


def test_oom_in_the_stage_frees_the_stage_before_repeating(
    monkeypatch: pytest.MonkeyPatch, spy: EmptyCacheSpy, fake: FakeWhisperX
):
    spy.source = fake
    eng = engine()
    tries = []
    original = fake.align

    def align_oom_once(*args: Any, **kw: Any) -> dict:
        tries.append([m["kind"] for m in eng.loaded_models()])
        if len(tries) == 1:
            msg = "CUDA out of memory"
            raise RuntimeError(msg)
        return original(*args, **kw)

    monkeypatch.setattr(sys.modules["whisperx"], "align", align_oom_once)
    eng.transcribe(AUDIO, EngineOptions(diarize=False))
    assert tries == [["asr", "alignment"], ["alignment"]]
    # The aligner that blew up is already unreachable on the first `empty_cache` of the retreat.
    assert spy.snapshots
    assert "alignment" not in spy.snapshots[0], spy.snapshots


@pytest.mark.parametrize(("stage", "code"), [("alignment", "alignment_failed"), ("diarization", "diarization_failed")])
def test_failing_stage_leaves_the_gpu(
    monkeypatch: pytest.MonkeyPatch, spy: EmptyCacheSpy, fake: FakeWhisperX, stage: str, code: str
):
    spy.source = fake
    msg = "shape mismatch"
    if stage == "alignment":

        def boom(*_args: Any, **_kw: Any) -> dict:
            raise RuntimeError(msg)

        monkeypatch.setattr(sys.modules["whisperx"], "align", boom)
    else:
        original = sys.modules["whisperx.diarize"].DiarizationPipeline

        class Boom(original):
            def __call__(self, audio: Any, **kw: Any) -> Any:
                raise RuntimeError(msg)

        monkeypatch.setattr(sys.modules["whisperx.diarize"], "DiarizationPipeline", Boom)
    eng = engine()
    with pytest.raises(EngineError) as info:
        eng.transcribe(AUDIO, EngineOptions())
    assert info.value.code == code
    assert [m["kind"] for m in eng.loaded_models()] == ["asr"]
    # On the last `empty_cache` (the exit of the failed stage) only the resident ASR is alive.
    assert spy.snapshots[-1] == ("asr",), spy.snapshots


@pytest.mark.parametrize(("free", "batch"), [(None, 4), (6000, 4), (3500, 4), (3499, 2), (1000, 2)])
def test_initial_batch_from_the_free_vram(free: int | None, batch: int):
    assert initial_batch_size(free) == batch


def test_environment_token_wins_over_the_file(tmp_path: Path):
    file = tmp_path / "hf_token"
    file.write_text("hf_file\n")
    assert resolve_hf_token({"HF_TOKEN": " hf_env ", "ECLUME_HF_TOKEN_FILE": str(file)}) == "hf_env"
    assert resolve_hf_token({"ECLUME_HF_TOKEN_FILE": str(file)}) == "hf_file"


def test_without_token_returns_none(tmp_path: Path):
    assert resolve_hf_token({"ECLUME_HF_TOKEN_FILE": str(tmp_path / "does-not-exist")}) is None
    empty = tmp_path / "empty"
    empty.write_text("  \n")
    assert resolve_hf_token({"ECLUME_HF_TOKEN_FILE": str(empty)}) is None


def test_resident_model_for_the_heartbeat(fake: FakeWhisperX):
    eng = WhisperXLocalEngine(hf_token="hf_x", device="cuda", vram=FakeVram(), keep_asr_resident=False)
    assert eng.loaded_models() == []
    eng.transcribe(AUDIO, EngineOptions(diarize=False))
    (aligner,) = eng.loaded_models()
    assert aligner["kind"] == "alignment"
    assert aligner["name"] == "jonatasgrosman/wav2vec2-large-xlsr-53-portuguese"
    assert aligner["vram_mb"] == 640  # 3250 - 2610 of FakeVram
    assert aligner["loaded_at"].endswith("Z")
    eng.transcribe(AUDIO, EngineOptions(model="large-v3"))
    assert [m["kind"] for m in eng.loaded_models()] == ["diarization"]
    eng.unload()
    assert eng.loaded_models() == []


def test_heartbeat_declares_the_resident_asr(fake: FakeWhisperX):
    eng = engine()
    eng.transcribe(AUDIO, EngineOptions(diarize=False))
    (asr,) = eng.loaded_models()
    assert (asr["kind"], asr["name"], asr["vram_mb"]) == ("asr", "large-v3-turbo", 2210)  # 2610 - 400


def test_admin_options_batch_fallback_and_diarization_model(monkeypatch: pytest.MonkeyPatch):
    fake = FakeWhisperX(oom_models={"large-v3"})
    install(monkeypatch, fake)
    options = EngineOptions(
        model="large-v3", batch_size=2, fallback_model="small", diarization_model="pyannote/other-pipeline"
    )
    result = engine().transcribe(AUDIO, options)
    transcribes = [args[:2] for name, args in fake.calls if name == "transcribe"]
    assert transcribes == [("large-v3", 2), ("large-v3", 1), ("small", 2)]
    assert result.model == "small"
    assert WARN_FALLBACK_MEDIUM in result.warnings
    assert ("DiarizationPipeline", ("pyannote/other-pipeline", "hf_x", "cuda")) in fake.calls
    assert result.diarization_model == "pyannote/other-pipeline"


def test_environment_batch_wins_over_the_admin_one(fake: FakeWhisperX):
    eng = WhisperXLocalEngine(hf_token=None, vram=FakeVram(6000), batch_size=8)
    assert eng.transcribe(AUDIO, EngineOptions(diarize=False, batch_size=2)).batch_size == 8


def test_without_language_detects_and_aligns_by_the_detected_one(fake: FakeWhisperX):
    result = engine().transcribe(AUDIO, EngineOptions(language=None, diarize=False))
    assert result.language == "en"
    calls = dict(fake.calls)
    assert calls["load_model"][3] is None
    assert calls["transcribe"][2] is None
    assert calls["load_align_model"][0] == "en"


def test_vocabulary_becomes_hotwords_only_in_the_job_and_does_not_reload(fake: FakeWhisperX):
    eng = engine()
    eng.transcribe(AUDIO, EngineOptions(vocabulary=("Ana Souza", "Acme")))
    eng.transcribe(AUDIO, EngineOptions())
    eng.transcribe(AUDIO, EngineOptions(vocabulary=("Outra Conta",)))
    assert fake.hotwords == ["Ana Souza Acme", None, "Outra Conta"]
    assert fake.names().count("load_model") == 1


def test_hotwords_go_back_to_normal_when_the_asr_runs_out_of_memory(monkeypatch: pytest.MonkeyPatch):
    fake = FakeWhisperX(oom_batches={8})
    install(monkeypatch, fake)
    engine().transcribe(AUDIO, EngineOptions(vocabulary=("Ana",), batch_size=8))
    assert set(fake.hotwords) == {"Ana"}


def test_job_options_carry_the_vocabulary():
    assert EngineOptions.from_mapping({"vocabulary": ["Ana", " ", "Bia"]}).vocabulary == ("Ana", "Bia")
    assert EngineOptions.from_mapping({}).vocabulary == ()


# -- sequential decoding ------------------------------------------------------------------------


SEQUENTIAL = EngineOptions(decoding="sequential", diarize=False)


def test_sequential_decodes_on_the_resident_model_with_explicit_parameters(fake: FakeWhisperX):
    result = engine().transcribe(AUDIO, dataclasses.replace(SEQUENTIAL, vocabulary=("Zorvane", "Kelitra")))

    assert fake.names() == ["load_audio", "load_model", "dictation", "load_align_model", "align"]
    assert fake.model_calls == [
        {
            "language": "pt",
            "hotwords": "Zorvane Kelitra",
            "beam_size": 5,
            "vad_filter": True,
            "temperature": (0.0, 0.2, 0.4, 0.6, 0.8, 1.0),
            "compression_ratio_threshold": 2.4,
            "log_prob_threshold": -1.0,
            "no_speech_threshold": 0.6,
            "condition_on_previous_text": False,
            "without_timestamps": False,
            "word_timestamps": False,
        }
    ]
    assert result.decoding == "sequential"
    assert result.batch_size is None
    assert [s.text for s in result.segments] == ["Olá, tudo bem?", "Tudo ótimo."]  # the aligner's words


def test_sequential_hands_the_batched_shape_to_the_aligner(monkeypatch: pytest.MonkeyPatch, fake: FakeWhisperX):
    seen: list[list[dict]] = []
    align = fake.align
    monkeypatch.setattr(
        sys.modules["whisperx"], "align", lambda segments, *a, **kw: seen.append(segments) or align(segments, *a, **kw)
    )
    engine().transcribe(AUDIO, SEQUENTIAL)
    assert seen == [
        [{"start": 0.0, "end": 30.0, "text": " Olá, tudo bem? "}, {"start": 30.0, "end": 45.0, "text": " "}]
    ]


def test_sequential_leaves_the_pipeline_options_untouched(fake: FakeWhisperX):
    eng = engine()
    eng.transcribe(AUDIO, dataclasses.replace(SEQUENTIAL, vocabulary=("Zorvane",)))
    eng.transcribe(AUDIO, EngineOptions(diarize=False))
    assert [kw["hotwords"] for kw in fake.model_calls] == ["Zorvane"]
    assert fake.hotwords == [None]  # the next batched job saw no term of the previous one
    assert fake.names().count("load_model") == 1


def test_sequential_reports_progress_from_segment_ends(fake: FakeWhisperX):
    stages: list[tuple[str, float]] = []
    engine().transcribe(AUDIO, SEQUENTIAL, lambda s, p: stages.append((s, p)))
    assert [p for s, p in stages if s == "asr"] == [pytest.approx(100 / 3), 50.0, 100.0]


def test_sequential_detects_the_language(fake: FakeWhisperX):
    result = engine().transcribe(AUDIO, dataclasses.replace(SEQUENTIAL, language=None))
    assert fake.model_calls[0]["language"] is None
    assert result.language == "en"
    assert dict(fake.calls)["load_align_model"][0] == "en"


def test_sequential_decodes_a_hint_hallucination_again_without_the_hints(fake: FakeWhisperX):
    fake.scripted = [
        [
            (0.0, 8.0, " A reunião começou."),
            (8.0, 11.0, " Zorvane Kelitra Kelitra Kelitra Kelitra"),
            (40.0, 45.0, " Seguimos."),
        ],
        [(9.0, 15.0, " O Zorvane concordou."), (20.0, 30.0, " E fechamos o ponto.")],
    ]
    seen: list[list[dict]] = []
    sys.modules["whisperx"].align = lambda segments, *_a, **_kw: seen.append(segments) or {"segments": []}

    result = engine().transcribe(AUDIO, dataclasses.replace(SEQUENTIAL, vocabulary=("Zorvane Kelitra",)))

    first, second = fake.model_calls
    assert first["hotwords"] == "Zorvane Kelitra"
    assert "clip_timestamps" not in first
    assert second["hotwords"] is None
    assert second["clip_timestamps"] == [8.0, 40.0]
    assert second["beam_size"] == 5  # the same decode parameters
    assert [s["text"] for s in seen[0]] == [
        " A reunião começou.",
        " O Zorvane concordou.",
        " E fechamos o ponto.",
        " Seguimos.",
    ]
    assert WARN_HINT_REDECODED in result.warnings


def test_sequential_decodes_the_gap_after_a_truncated_chunk_again(fake: FakeWhisperX):
    fake.scripted = [
        [(0.0, 6.0, " Eu queria falar do"), (30.0, 45.0, " Fim.")],
        [(10.0, 20.0, " orçamento do ano.")],
    ]

    result = engine().transcribe(AUDIO, dataclasses.replace(SEQUENTIAL, vocabulary=("Zorvane",)))

    assert fake.model_calls[1]["clip_timestamps"] == [6.0, 30.0]
    assert fake.model_calls[1]["hotwords"] is None
    assert WARN_HINT_REDECODED in result.warnings


def test_sequential_without_a_flagged_window_decodes_once(fake: FakeWhisperX):
    result = engine().transcribe(AUDIO, dataclasses.replace(SEQUENTIAL, vocabulary=("Zorvane",)))

    assert len(fake.model_calls) == 1
    assert WARN_HINT_REDECODED not in result.warnings


def test_sequential_without_vocabulary_never_decodes_again(fake: FakeWhisperX):
    fake.scripted = [[(0.0, 6.0, " Eu queria falar do"), (30.0, 45.0, " Fim.")]]

    result = engine().transcribe(AUDIO, SEQUENTIAL)

    assert len(fake.model_calls) == 1
    assert WARN_HINT_REDECODED not in result.warnings


def test_batched_path_is_untouched(fake: FakeWhisperX):
    result = engine().transcribe(AUDIO, EngineOptions(diarize=False))
    assert "dictation" not in fake.names()
    assert fake.model_calls == []
    assert result.decoding == "batched"
    assert result.batch_size == 4


def test_sequential_oom_goes_straight_to_the_fallback_model(monkeypatch: pytest.MonkeyPatch):
    fake = FakeWhisperX(oom_models={"large-v3-turbo"})
    install(monkeypatch, fake)
    result = engine().transcribe(AUDIO, SEQUENTIAL)
    loads = [args[0] for name, args in fake.calls if name == "load_model"]
    assert loads == ["large-v3-turbo", "medium"]
    assert len(fake.model_calls) == 2
    assert "transcribe" not in fake.names()
    assert result.model == "medium"
    assert result.batch_size is None
    assert result.warnings == [WARN_FALLBACK_MEDIUM]


def test_sequential_oom_on_the_fallback_fails_with_out_of_memory(monkeypatch: pytest.MonkeyPatch):
    fake = FakeWhisperX(oom_models={"large-v3-turbo", "medium"})
    install(monkeypatch, fake)
    with pytest.raises(EngineError) as info:
        engine().transcribe(AUDIO, SEQUENTIAL)
    assert info.value.code == "out_of_memory"
    assert len(fake.model_calls) == 2


# -- dictation ----------------------------------------------------------------------------------


def test_dictation_runs_only_the_asr_and_returns_the_plain_text(fake: FakeWhisperX):
    result = engine().dictate(AUDIO, EngineOptions(language="pt", vocabulary=("Eclume", "Holetz")))

    assert fake.names() == ["load_audio", "load_model", "dictation"]
    assert result.text == "Olá, tudo bem?"
    assert result.language == "pt"
    assert result.duration_s == 90.0
    kw = dict(fake.calls)["dictation"]
    assert kw["language"] == "pt"
    assert kw["hotwords"] == "Eclume Holetz"
    assert kw["vad_filter"] is True


def test_dictation_reuses_the_asr_a_meeting_loaded_in_another_language(fake: FakeWhisperX):
    whisper = engine()
    whisper.transcribe(AUDIO, EngineOptions(language="pt", diarize=False))

    result = whisper.dictate(AUDIO, EngineOptions(language=None))

    assert fake.names().count("load_model") == 1
    assert result.language == "en"
    assert dict(fake.calls)["dictation"]["hotwords"] is None


def test_dictation_loading_the_asr_leaves_the_stage_in_use_alone(fake: FakeWhisperX):
    whisper = engine()
    whisper._load(("align", "pt"), object, "aligner")

    whisper.dictate(AUDIO, EngineOptions())

    assert sorted(m["kind"] for m in whisper.loaded_models()) == ["alignment", "asr"]


def test_a_warm_up_loads_the_asr_the_next_dictation_uses(fake: FakeWhisperX):
    whisper = engine()

    whisper.warm_up(EngineOptions(language="pt"))
    assert fake.names() == ["load_model"], "no clip, no transcription"
    assert [m["kind"] for m in whisper.loaded_models()] == ["asr"]

    whisper.dictate(AUDIO, EngineOptions(language="en"))
    whisper.warm_up(EngineOptions(language="en"))
    assert fake.names().count("load_model") == 1


def test_a_dictation_during_a_warm_up_waits_for_the_same_load(fake: FakeWhisperX, monkeypatch: pytest.MonkeyPatch):
    whisper = engine()
    loading, finish = threading.Event(), threading.Event()
    load_model = sys.modules["whisperx"].load_model

    def slow(*args: Any, **kwargs: Any) -> Any:
        loading.set()
        assert finish.wait(5)
        return load_model(*args, **kwargs)

    monkeypatch.setattr(sys.modules["whisperx"], "load_model", slow)
    results: list[str] = []
    warm = threading.Thread(target=whisper.warm_up, args=(EngineOptions(),))
    dictation = threading.Thread(target=lambda: results.append(whisper.dictate(AUDIO, EngineOptions()).text))
    warm.start()
    assert loading.wait(5)
    dictation.start()
    dictation.join(0.1)
    assert dictation.is_alive(), "it waits for the load in progress"
    finish.set()
    warm.join(5)
    dictation.join(5)
    assert results == ["Olá, tudo bem?"]
    assert fake.names().count("load_model") == 1


def test_a_cold_load_is_logged_as_imports_and_model_load(
    fake: FakeWhisperX, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    def importing(name: str) -> types.ModuleType:
        return sys.modules.setdefault(name, types.ModuleType(name))

    monkeypatch.delitem(sys.modules, "whisperx.asr")
    monkeypatch.setattr(whisperx_local.importlib, "import_module", importing)
    whisper = engine()

    with caplog.at_level(logging.INFO, logger=whisperx_local.__name__):
        whisper.dictate(AUDIO, EngineOptions(vocabulary=("Holetz",)))
        whisper.dictate(AUDIO, EngineOptions(vocabulary=("Holetz",)))

    assert [re.sub(r"\d+ ms", "N ms", message) for message in caplog.messages] == [
        "cold load: imports in N ms",
        "loaded asr large-v3-turbo in N ms",
    ]


def test_dictation_out_of_memory_is_an_engine_error(fake: FakeWhisperX):
    fake.oom_models = {"large-v3-turbo"}

    with pytest.raises(EngineError) as raised:
        engine().dictate(AUDIO, EngineOptions())

    assert raised.value.code == "out_of_memory"


def test_sequential_joins_the_fragments_of_a_sentence_before_the_aligner(fake: FakeWhisperX):
    fake.scripted = [
        [
            (0.0, 3.0, " A gente precisa"),
            (3.1, 6.0, " Revisar o orçamento"),
            (6.1, 9.0, " Ainda hoje."),
            (9.5, 12.0, " Combinado."),
        ]
    ]
    seen: list[list[dict]] = []
    sys.modules["whisperx"].align = lambda segments, *_a, **_kw: seen.append(segments) or {"segments": []}

    engine().transcribe(AUDIO, SEQUENTIAL)

    assert seen == [
        [
            {"start": 0.0, "end": 9.0, "text": " A gente precisa Revisar o orçamento Ainda hoje."},
            {"start": 9.5, "end": 12.0, "text": " Combinado."},
        ]
    ]
