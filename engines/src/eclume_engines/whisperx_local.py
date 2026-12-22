"""Engine `whisperx-local`: ASR, alignment, diarization and embeddings with WhisperX on the GPU.

WhisperX (and with it torch and pyannote) is imported only when a model is needed, so the worker
and the tests can import this module without the heavy dependencies. The calls follow the WhisperX
3.8.6 API, pinned in the `whisperx` extra.

On the GTX 1660 (6 GB, Turing, no tensor cores) there are two slots for models: the ASR one and
the stage one (alignment or diarization). The ASR stays resident between jobs — which saves ~20 s
of loading on each short job — while the free VRAM allows: before loading a stage model, with fewer
than `resident_min_free_mb` free, the ASR is unloaded; an OOM in a stage with the ASR resident
unloads it and repeats the stage once. At the end of the job the stage model leaves and the ASR
stays, until the worker's idle unload. `keep_asr_resident=False` goes back to the single slot
(loading a stage model unloads the previous one). Plain `fp16` is refused (NaN on the 16xx series).

`dictate` runs a short clip on that resident ASR from a second thread, beside a running
`transcribe`: CTranslate2 interleaves the two callers between batches. `warm_up` loads that ASR
ahead of the clip. A cold load leaves two durations in the log: the imports and the model.

`decoding="sequential"` decodes a meeting with faster-whisper's own `transcribe` on that same
resident model (`pipeline.model`), with temperature fallback and the compression-ratio, log-prob
and no-speech checks the batched pass never applies; the fragments of one sentence it returns are
joined back into one segment (`sentence_merge`); alignment and diarization are unchanged.

A segment over `MAX_ALIGN_S` is aligned on its own speech only (`align_spans`): the aligner's memory
grows with the square of the duration, and a long silence inside a segment is enough to exhaust it.
"""

from __future__ import annotations

import dataclasses
import gc
import importlib
import logging
import re
import statistics
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from eclume_engines.align_spans import is_long, joined_speech
from eclume_engines.base import (
    ALIGNMENT_FAILED,
    ASR_FAILED,
    AUDIO_DECODE_FAILED,
    DIARIZATION_FAILED,
    OUT_OF_MEMORY,
    SEQUENTIAL,
    TRANSIENT_FAILURE,
    EngineError,
    EngineOptions,
    EngineResult,
    ProgressFn,
    Segment,
    Turn,
    Word,
    is_host_interrupted,
    is_oom,
)
from eclume_engines.hint_guard import redecode_windows, splice
from eclume_engines.sentence_merge import merge_fragments
from eclume_engines.vram import VramMonitor, initial_batch_size

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
DEFAULT_MODEL = "large-v3-turbo"
FALLBACK_MODEL = "medium"
DEFAULT_COMPUTE_TYPE = "int8_float16"
# Fallback order when the backend refuses the requested compute type (never `float16`).
COMPUTE_TYPE_FALLBACKS = ("int8", "float32")
FORBIDDEN_COMPUTE_TYPES = frozenset({"float16"})
DIARIZATION_MODEL = "pyannote/speaker-diarization-community-1"
# Kind of each resident model, in the `models_loaded` vocabulary of contract v1.
_KINDS = {"asr": "asr", "align": "alignment", "diarize": "diarization"}
# Minimum free VRAM, with the ASR loaded, for it to stay resident when loading a stage: the
# aligner (~0.6 GB) or pyannote (~1 GB) plus their inference, with headroom for Jellyfin.
RESIDENT_MIN_FREE_MB = 2500
EMBEDDING_MODEL = "pyannote/wespeaker-voxceleb-resnet34-LM"

WARN_NO_TOKEN = "diarization_skipped_no_token"  # noqa: S105 — warning code, not a secret
WARN_NO_ACCESS = "diarization_skipped_no_access"
WARN_FALLBACK_MEDIUM = "fallback_medium"
WARN_BATCH_REDUCED = "batch_size_reduced"
WARN_FLOAT16_REJECTED = "compute_type_float16_rejected"
WARN_ALIGN_UNAVAILABLE = "alignment_unavailable"
WARN_HINT_REDECODED = "hint_hallucination_redecoded"
WARN_ALIGN_PARTIAL = "alignment_partial"

# Decode parameters of the sequential mode, explicit so a faster-whisper upgrade cannot change
# them silently. The temperature fallback re-decodes a window whose output fails a check (a
# repetition loop trips the compression ratio); words are left to the WhisperX aligner.
SEQUENTIAL_DECODE: dict[str, Any] = {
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


@contextmanager
def _hotwords(pipeline: Any, vocabulary: tuple[str, ...]) -> Iterator[None]:  # noqa: ANN401 — WhisperX pipeline
    """The account terms as the ASR's `hotwords`, only during the transcription.

    WhisperX reads `pipeline.options` on every call, so the resident model does not reload; the
    original options come back on exit (even on error), and one account's term never reaches the next.
    """
    original = getattr(pipeline, "options", None)
    if not vocabulary or original is None or not dataclasses.is_dataclass(original):
        yield
        return
    pipeline.options = dataclasses.replace(original, hotwords=" ".join(vocabulary))
    try:
        yield
    finally:
        pipeline.options = original


@dataclasses.dataclass(frozen=True)
class DictationResult:
    """Plain text of a short clip."""

    text: str
    language: str
    duration_s: float


def _noop(_stage: str, _pct: float) -> None:
    return None


def _consume(
    model: Any,  # noqa: ANN401 — faster-whisper `WhisperModel`
    audio: Any,  # noqa: ANN401
    language: str | None,
    hotwords: str | None,
    progress: ProgressFn | None = None,
    **extra: Any,  # noqa: ANN401 — `clip_timestamps`
) -> tuple[list[dict[str, Any]], Any]:
    segments, info = model.transcribe(audio, language=language, hotwords=hotwords, **extra, **SEQUENTIAL_DECODE)
    duration = float(info.duration)
    result: list[dict[str, Any]] = []
    for segment in segments:  # the generator decodes as it is consumed
        result.append({"start": segment.start, "end": segment.end, "text": segment.text})
        if progress and duration > 0:
            progress("asr", min(100.0, segment.end / duration * 100))
    return result, info


def _decode_sequential(
    model: Any,  # noqa: ANN401 — faster-whisper `WhisperModel`
    audio: Any,  # noqa: ANN401
    options: EngineOptions,
    progress: ProgressFn,
) -> dict[str, Any]:
    """Sequential decode, in the batched pipeline's result shape (`segments` and `language`).

    The account terms go as a call argument: `pipeline.options` stays untouched. A segment where
    a hint name was invented, and the speech lost after one, are decoded again without the hints
    (`hint_guard`); `hint_redecoded` counts those windows. Segments that stop short of a sentence
    end are then joined to the next one (`sentence_merge`), before alignment.
    """
    hotwords = " ".join(options.vocabulary) or None
    result, info = _consume(model, audio, options.language, hotwords, progress)
    windows = redecode_windows(result, options.vocabulary, float(info.duration))
    if windows:
        logger.warning("Hint hallucination in %d window(s); decoding them again without the hints", len(windows))
        clips = [bound for window in windows for bound in (window.start, window.end)]
        redecoded, _ = _consume(model, audio, options.language, None, clip_timestamps=clips)
        result = splice(result, windows, redecoded)
    return {"segments": merge_fragments(result), "language": info.language, "hint_redecoded": len(windows)}


def _note_hint_redecoded(result: dict[str, Any], warnings: list[str]) -> None:
    """Take the sequential pass's `hint_redecoded` count off the result and warn once when it is not zero."""
    if result.pop("hint_redecoded", 0) and WARN_HINT_REDECODED not in warnings:
        warnings.append(WARN_HINT_REDECODED)


def _decode(
    pipeline: Any,  # noqa: ANN401 — WhisperX pipeline
    audio: Any,  # noqa: ANN401
    options: EngineOptions,
    batch: int | None,
    progress: ProgressFn,
) -> dict[str, Any]:
    """One ASR pass in the job's decoding mode: sequential with no batch, else batched."""
    if batch is None:
        return _decode_sequential(pipeline.model, audio, options, progress)
    with _hotwords(pipeline, options.vocabulary):
        return pipeline.transcribe(
            audio,
            batch_size=batch,
            language=options.language,
            progress_callback=lambda pct: progress("asr", pct),
        )


class WhisperXLocalEngine:
    """WhisperX pipeline in a single CUDA process."""

    name = "whisperx-local"

    def __init__(  # noqa: PLR0913 — engine options, all named
        self,
        *,
        hf_token: str | None = None,
        device: str = "cuda",
        vram: VramMonitor | None = None,
        batch_size: int | None = None,
        keep_asr_resident: bool = True,
        resident_min_free_mb: int = RESIDENT_MIN_FREE_MB,
    ) -> None:
        """`hf_token` enables diarization; without it the job transcribes with a single speaker.

        `batch_size` fixes the ASR's initial batch; `None` picks it from the free VRAM.
        `keep_asr_resident` keeps the ASR loaded between stages and between jobs, while
        `resident_min_free_mb` is free; `False` is the former single slot.
        """
        self.hf_token = hf_token
        self.device = device
        self.batch_size = batch_size
        self.keep_asr_resident = keep_asr_resident
        self.resident_min_free_mb = resident_min_free_mb
        self.vram = vram if vram is not None else VramMonitor()
        # One slot per role ("asr" and "stage"): {role: (key, object, (kind, name, loaded at, VRAM))}.
        # Replaced by whole assignment: the heartbeat reads it from another thread.
        self._slots: dict[str, tuple[tuple[Any, ...], Any, tuple[str, str, str, int | None]]] = {}
        # Held while a slot changes: `transcribe` and `dictate` run in different threads.
        self._slot_lock = threading.RLock()

    # -- resident model -------------------------------------------------------------------

    def _load(self, key: tuple[Any, ...], loader: Any, name: str, *, evict_stage: bool = True) -> Any:  # noqa: ANN401 — WhisperX objects
        """The model of `key`, loading it into its slot; `evict_stage=False` leaves a stage in use alone."""
        role = "asr" if key[0] == "asr" else "stage"
        with self._slot_lock:
            current = self._slots.get(role)
            if current is not None and current[0] == key:
                return current[1]
            self._unload_role(role)
            if role == "asr":
                # The ASR also evicts the stage of the previous job, which is no longer used.
                if evict_stage:
                    self._unload_role("stage")
            elif not self.keep_asr_resident:
                # Single slot: the new model evicts the other.
                self._unload_role("asr")
            elif not self._room_for_stage():
                logger.info("Free VRAM below %d MB: unloading the resident ASR", self.resident_min_free_mb)
                self._unload_role("asr")
            before = self.vram.used_mb()
            started = time.perf_counter()
            model = loader()
            logger.info("loaded %s %s in %d ms", _KINDS[key[0]], name, _elapsed_ms(started))
            after = self.vram.used_mb()
            vram_mb = max(0, after - before) if before is not None and after is not None else None
            loaded_at = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
            self._slots = {**self._slots, role: (key, model, (_KINDS[key[0]], name, loaded_at, vram_mb))}
            return model

    def _room_for_stage(self) -> bool:
        """Does a stage model fit with the ASR resident? Without NVML (no measure), it fits."""
        free = self.vram.free_mb()
        return free is None or free >= self.resident_min_free_mb

    def _unload_role(self, role: str) -> bool:
        with self._slot_lock:
            if role not in self._slots:
                return False
            self._slots = {r: slot for r, slot in self._slots.items() if r != role}
        gc.collect()
        torch = sys.modules.get("torch")
        if torch is not None and torch.cuda.is_available():
            torch.cuda.empty_cache()
        return True

    def loaded_models(self) -> list[dict[str, Any]]:
        """The models resident on the GPU (the ASR and the stage one, at most), for the worker heartbeat."""
        return [
            {"name": name, "kind": kind, "loaded_at": loaded_at, "vram_mb": vram_mb}
            for _key, _model, (kind, name, loaded_at, vram_mb) in self._slots.values()
        ]

    def unload(self) -> None:
        """Unload every resident model and give the VRAM back to the driver."""
        self._unload_role("stage")
        self._unload_role("asr")

    def _stage(self, run: Callable[[], Any]) -> Any:  # noqa: ANN401 — the stage result
        """Run a stage; on an OOM with the ASR resident, unload the ASR and repeat once."""
        try:
            return run()
        except EngineError as exc:
            if exc.code != OUT_OF_MEMORY or "asr" not in self._slots:
                raise
        # Outside the `except`: `exc` is already gone and does not hold the stage frame with the model that blew up.
        logger.warning("OOM in the stage with the ASR resident; repeating without it")
        self._unload_role("stage")
        self._unload_role("asr")
        return run()

    # -- dictation --------------------------------------------------------------------------

    def _resident_asr(self, model: str) -> Any:  # noqa: ANN401 — the WhisperX pipeline or `None`
        """The resident ASR of `model`, whatever language and compute type loaded it."""
        slot = self._slots.get("asr")
        return slot[1] if slot is not None and slot[0][1] == model else None

    def _dictation_asr(self, whisperx: Any, options: EngineOptions) -> Any:  # noqa: ANN401
        model = options.model or DEFAULT_MODEL
        # Without the lock: a dictation does not wait for the meeting job to load its aligner.
        pipeline = self._resident_asr(model)
        if pipeline is not None:
            return pipeline
        with self._slot_lock:
            pipeline = self._resident_asr(model)
            if pipeline is None:
                pipeline, _ = self._load_asr(
                    whisperx, model, self._compute_types(options, []), options.language, evict_stage=False
                )
            return pipeline

    def warm_up(self, options: EngineOptions) -> None:
        """Load the ASR a dictation with these options uses, and nothing else; no-op when it is resident."""
        if self._resident_asr(options.model or DEFAULT_MODEL) is None:
            self._dictation_asr(_import_whisperx(), options)

    def dictate(self, audio_path: Path, options: EngineOptions) -> DictationResult:
        """Text of a short clip on the resident ASR: no alignment, diarization or embeddings.

        Safe beside a `transcribe` running in another thread. `options.language=None` detects it.
        """
        whisperx = _import_whisperx()
        audio = _load_audio(whisperx, audio_path)
        try:
            segments, info = self._dictation_asr(whisperx, options).model.transcribe(
                audio,
                language=options.language,
                beam_size=5,
                vad_filter=True,
                condition_on_previous_text=False,
                hotwords=" ".join(options.vocabulary) or None,
            )
            text = " ".join(filter(None, (segment.text.strip() for segment in segments)))
        except EngineError:
            raise
        except Exception as exc:
            raise EngineError(OUT_OF_MEMORY if is_oom(exc) else ASR_FAILED, f"falha no ditado: {exc}") from exc
        return DictationResult(text=text, language=info.language, duration_s=len(audio) / SAMPLE_RATE)

    # -- pipeline ---------------------------------------------------------------------------

    def transcribe(
        self,
        audio_path: Path,
        options: EngineOptions,
        progress: ProgressFn | None = None,
    ) -> EngineResult:
        """Run ASR → alignment → diarization/embeddings over the file."""
        progress = progress or _noop
        whisperx = _import_whisperx()
        warnings: list[str] = []

        audio = _load_audio(whisperx, audio_path)
        duration_s = len(audio) / SAMPLE_RATE

        try:
            with self.vram.track() as peak:
                result, model, compute_type, batch_size = self._asr(whisperx, audio, options, progress, warnings)
                progress("asr", 100.0)
                # With no requested language, WhisperX detects it; the aligner is the one for the detected language.
                options = dataclasses.replace(options, language=options.language or result.get("language") or "pt")
                aligned, align_model = self._stage(lambda: self._align(whisperx, audio, result, options, warnings))
                progress("align", 100.0)
                result, embeddings, diarization_model, turns = self._stage(
                    lambda: self._diarize(whisperx, audio, aligned, options, progress, warnings)
                )
                progress("diarize", 100.0)
        except BaseException as exc:
            # The in-flight failure still holds the frames of `_align`/`_diarize` with the stage model.
            _clear_frames(exc)
            raise
        finally:
            if self.keep_asr_resident:
                # The ASR stays for the next job; the stage's VRAM goes back to the host, on success or failure.
                self._unload_role("stage")

        segments = _to_segments(result.get("segments", []))
        progress("embed", 100.0)
        return EngineResult(
            engine=self.name,
            model=model,
            compute_type=compute_type,
            language=options.language or "pt",
            duration_s=duration_s,
            segments=segments,
            speaker_embeddings=embeddings or {},
            align_model=align_model,
            diarization_model=diarization_model,
            embedding_model=EMBEDDING_MODEL if embeddings else None,
            batch_size=batch_size,
            decoding=options.decoding,
            peak_vram_mb=peak.mb,
            warnings=warnings,
            turns=turns,
        )

    def _compute_types(self, options: EngineOptions, warnings: list[str]) -> list[str]:
        requested = options.compute_type or DEFAULT_COMPUTE_TYPE
        if requested in FORBIDDEN_COMPUTE_TYPES:
            logger.warning("compute_type %s refused on the GTX 16xx; using %s", requested, DEFAULT_COMPUTE_TYPE)
            warnings.append(WARN_FLOAT16_REJECTED)
            requested = DEFAULT_COMPUTE_TYPE
        return [requested, *(c for c in COMPUTE_TYPE_FALLBACKS if c != requested)]

    def _load_asr(
        self,
        whisperx: Any,  # noqa: ANN401
        model: str,
        compute_types: list[str],
        language: str | None,
        *,
        evict_stage: bool = True,
    ) -> tuple[Any, str]:
        last_error: Exception | None = None
        for compute_type in compute_types:
            try:
                pipeline = self._load(
                    ("asr", model, compute_type, language),
                    lambda ct=compute_type: whisperx.load_model(model, self.device, compute_type=ct, language=language),
                    model,
                    evict_stage=evict_stage,
                )
            except ValueError as exc:  # CTranslate2 refuses the compute type with ValueError
                logger.warning("compute_type %s unavailable: %s", compute_type, exc)
                last_error = exc
                continue
            return pipeline, compute_type
        raise EngineError(ASR_FAILED, f"nenhum compute_type utilizável: {last_error}")

    def _asr(
        self,
        whisperx: Any,  # noqa: ANN401
        audio: Any,  # noqa: ANN401
        options: EngineOptions,
        progress: ProgressFn,
        warnings: list[str],
    ) -> tuple[dict[str, Any], str, str, int | None]:
        """Decode with the requested model, halving the batch on OOM, then with the fallback one.

        Sequential decoding has no batch (`None`): an OOM goes straight to the fallback model.
        """
        sequential = options.decoding == SEQUENTIAL
        requested = options.model or DEFAULT_MODEL
        fallback = options.fallback_model or FALLBACK_MODEL
        models = [requested] if requested == fallback else [requested, fallback]
        compute_types = self._compute_types(options, warnings)
        # `ECLUME_BATCH_SIZE` (host operator) wins over the admin configuration's batch.
        first_batch = self.batch_size or options.batch_size or initial_batch_size(self.vram.free_mb())

        for model in models:
            if model == fallback and model != requested:
                logger.warning("Persistent OOM with %s; falling back to %s", requested, fallback)
                warnings.append(WARN_FALLBACK_MEDIUM)
            batch = None if sequential else first_batch
            while True:
                pipeline = None  # `_load_asr` can also blow up: no model from the previous round survives
                try:
                    pipeline, compute_type = self._load_asr(whisperx, model, compute_types, options.language)
                    result = _decode(pipeline, audio, options, batch, progress)
                except EngineError:
                    raise
                except Exception as exc:
                    if not is_oom(exc):
                        raise EngineError(ASR_FAILED, f"falha no ASR: {exc}") from exc
                else:
                    _note_hint_redecoded(result, warnings)
                    return result, model, compute_type, batch
                # Only the OOM gets here, already outside the `except`: the traceback died with `exc` and does not hold the model.
                pipeline = None
                self.unload()
                if batch in {None, 1}:
                    break
                batch = max(1, batch // 2)
                logger.warning("OOM in the ASR (%s); trying batch_size=%d", model, batch)
                if WARN_BATCH_REDUCED not in warnings:
                    warnings.append(WARN_BATCH_REDUCED)
        floor = "decodificação sequencial" if sequential else "batch_size=1"
        raise EngineError(OUT_OF_MEMORY, f"VRAM insuficiente mesmo com {floor} e o modelo {fallback}")

    def _align(
        self,
        whisperx: Any,  # noqa: ANN401
        audio: Any,  # noqa: ANN401
        result: dict[str, Any],
        options: EngineOptions,
        warnings: list[str],
    ) -> tuple[dict[str, Any], str | None]:
        try:
            align_model, metadata = self._load(
                ("align", options.language),
                lambda: whisperx.load_align_model(language_code=options.language, device=self.device),
                _align_model_name(options.language) or f"alinhamento ({options.language})",
            )
        except ValueError as exc:  # language with no default alignment model
            logger.warning("no alignment for %s: %s", options.language, exc)
            warnings.append(WARN_ALIGN_UNAVAILABLE)
            return result, None
        except Exception as exc:
            raise _stage_error(ALIGNMENT_FAILED, "alinhamento", exc) from exc
        aligner = (align_model, metadata)
        segments = result["segments"]
        long = [segment for segment in segments if is_long(segment)]
        try:
            short = [segment for segment in segments if not is_long(segment)]
            aligned = self._run_aligner(whisperx, aligner, short, audio)
            for segment in long:
                aligned += self._align_long(whisperx, aligner, audio, segment, warnings)
        except Exception as exc:
            raise _stage_error(ALIGNMENT_FAILED, "alinhamento", exc) from exc
        if long:
            aligned.sort(key=lambda segment: segment["start"])
        return {"segments": aligned}, _align_model_name(options.language)

    def _run_aligner(
        self,
        whisperx: Any,  # noqa: ANN401
        aligner: tuple[Any, dict[str, Any]],
        segments: list[dict[str, Any]],
        audio: Any,  # noqa: ANN401
    ) -> list[dict[str, Any]]:
        # The model comes as an argument: a closure over it would outlive `_clear_frames` and hold the VRAM.
        model, metadata = aligner
        return whisperx.align(segments, model, metadata, audio, self.device, return_char_alignments=False)["segments"]

    def _align_long(
        self,
        whisperx: Any,  # noqa: ANN401
        aligner: tuple[Any, dict[str, Any]],
        audio: Any,  # noqa: ANN401
        segment: dict[str, Any],
        warnings: list[str],
    ) -> list[dict[str, Any]]:
        """Align a long segment on its speech alone; what cannot be aligned keeps its text and decoded times."""
        offset = int(segment["start"] * SAMPLE_RATE)
        samples = audio[offset : int(segment["end"] * SAMPLE_RATE)]
        chunks = importlib.import_module("faster_whisper.vad").get_speech_timestamps(samples)
        speech = joined_speech(chunks, offset, SAMPLE_RATE)
        if speech.aligns:
            joined = importlib.import_module("numpy").concatenate([samples[c["start"] : c["end"]] for c in chunks])
            whole = {**segment, "start": 0.0, "end": speech.duration_s}
            try:
                return [speech.restore(piece) for piece in self._run_aligner(whisperx, aligner, [whole], joined)]
            except Exception as exc:
                # With the ASR resident there is still memory to free: `_stage` unloads it and repeats.
                if not is_oom(exc) or "asr" in self._slots:
                    raise
        logger.warning(
            "segment of %.0f s (%.0f s of speech) kept without word times",
            segment["end"] - segment["start"],
            speech.duration_s,
        )
        if WARN_ALIGN_PARTIAL not in warnings:
            warnings.append(WARN_ALIGN_PARTIAL)
        return [{**segment, "words": []}]

    def _diarize(  # noqa: PLR0913, PLR0917 — pipeline stage receives the job state explicitly
        self,
        whisperx: Any,  # noqa: ANN401
        audio: Any,  # noqa: ANN401
        result: dict[str, Any],
        options: EngineOptions,
        progress: ProgressFn,
        warnings: list[str],
    ) -> tuple[dict[str, Any], dict[str, list[float]] | None, str | None, list[Turn]]:
        if not options.diarize:
            return result, None, None, []
        model_name = options.diarization_model or DIARIZATION_MODEL
        if not self.hf_token:
            logger.warning(
                "no Hugging Face token: transcribing without diarization (a single speaker). "
                "Set HF_TOKEN or ECLUME_HF_TOKEN_FILE and accept the terms of %s.",
                model_name,
            )
            warnings.append(WARN_NO_TOKEN)
            return result, None, None, []
        try:
            diarize_module = importlib.import_module("whisperx.diarize")
            pipeline = self._load(
                ("diarize", model_name),
                lambda: diarize_module.DiarizationPipeline(
                    model_name=model_name, token=self.hf_token, device=self.device
                ),
                model_name,
            )
        except Exception as exc:
            if _is_hub_unavailable(exc):
                raise EngineError(TRANSIENT_FAILURE, f"o hub de modelos não respondeu na diarização: {exc}") from exc
            if not _is_access_denied(exc):
                raise _stage_error(DIARIZATION_FAILED, "diarização", exc) from exc
            logger.warning(
                "no access to %s with the current token (model terms not accepted?): transcribing "
                "without diarization (a single speaker). Error: %s",
                model_name,
                exc,
            )
            warnings.append(WARN_NO_ACCESS)
            return result, None, None, []
        try:
            output = pipeline(
                audio,
                min_speakers=options.min_speakers,
                max_speakers=options.max_speakers,
                return_embeddings=options.embeddings,
                progress_callback=lambda pct: progress("diarize", pct),
            )
            diarize_df, embeddings = output if options.embeddings else (output, None)
            turns = _turns(diarize_df)
            result = whisperx.assign_word_speakers(diarize_df, result, fill_nearest=True)
        except Exception as exc:
            raise _stage_error(DIARIZATION_FAILED, "diarização", exc) from exc
        return result, embeddings, model_name, turns


def _turns(diarize_df: Any) -> list[Turn]:  # noqa: ANN401 — the diarization frame (pandas)
    """The diarization frame's rows as turns, before `assign_word_speakers` folds them into words."""
    return [
        Turn(start=float(start), end=float(end), speaker=str(speaker))
        for start, end, speaker in zip(diarize_df["start"], diarize_df["end"], diarize_df["speaker"], strict=True)
    ]


def _align_model_name(language: str) -> str | None:
    alignment = importlib.import_module("whisperx.alignment")
    for table in ("DEFAULT_ALIGN_MODELS_HF", "DEFAULT_ALIGN_MODELS_TORCH"):
        name = getattr(alignment, table, {}).get(language)
        if name:
            return name
    return None


_ACCESS_ERROR_NAMES = frozenset({"GatedRepoError", "RepositoryNotFoundError"})
_ACCESS_STATUSES = frozenset({401, 403, 404})
_ACCESS_MARKERS = ("gated", "authorized list", "restricted")
_ACCESS_STATUS_TOKEN = re.compile(r"\b(?:401|403)\b")
_HUB_UNAVAILABLE_NAMES = frozenset(
    {
        "ConnectionError",
        "ConnectTimeout",
        "ConnectError",
        "ReadTimeout",
        "ReadError",
        "Timeout",
        "ChunkedEncodingError",
        "ProxyError",
        "SSLError",
        "LocalEntryNotFoundError",
    }
)
_TOO_MANY_REQUESTS = 429
_SERVER_ERROR = 500


def _chain(exc: BaseException) -> Iterator[BaseException]:
    seen: BaseException | None = exc
    while seen is not None:
        yield seen
        seen = seen.__cause__ or seen.__context__


def _hub_status(exc: BaseException) -> int | None:
    """The HTTP status of the first hub response in the chain (`HfHubHTTPError.response.status_code`)."""
    for link in _chain(exc):
        status = getattr(getattr(link, "response", None), "status_code", None)
        if isinstance(status, int):
            return status
    return None


def _is_hub_unavailable(exc: BaseException) -> bool:
    """The model hub failed for a moment (429, 5xx, no connection): retrying tends to fix it, access is not in question."""
    status = _hub_status(exc)
    if status is not None:
        return status == _TOO_MANY_REQUESTS or status >= _SERVER_ERROR
    return any(
        type(link).__name__ in _HUB_UNAVAILABLE_NAMES or isinstance(link, ConnectionError | TimeoutError)
        for link in _chain(exc)
    )


def _is_access_denied(exc: BaseException) -> bool:
    """No access to the gated model: token refused or model terms not accepted.

    On a 401/403 pyannote 4 only prints the error and returns `None` from `Pipeline.from_pretrained`,
    and WhisperX then fails on `None.to(device)`; the other cases arrive as a huggingface_hub error,
    decided by the status of its response. A message only counts when no response status contradicts it.
    """
    status = _hub_status(exc)
    if status is not None:
        return status in _ACCESS_STATUSES
    for link in _chain(exc):
        if type(link).__name__ in _ACCESS_ERROR_NAMES:
            return True
        message = str(link).lower()
        if isinstance(link, AttributeError) and "'nonetype' object has no attribute 'to'" in message:
            return True
        if _ACCESS_STATUS_TOKEN.search(message) or any(marker in message for marker in _ACCESS_MARKERS):
            return True
    return False


def _elapsed_ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


def _import_whisperx() -> Any:  # noqa: ANN401 — the module
    """`whisperx` with its ASR submodule, the first import logged with its duration.

    WhisperX imports the submodule, and torch with it, only on the first `load_model`: left to it, the
    imports would count as model load.
    """
    cold = "whisperx.asr" not in sys.modules
    started = time.perf_counter()
    importlib.import_module("whisperx.asr")
    if cold:
        logger.info("cold load: imports in %d ms", _elapsed_ms(started))
    return importlib.import_module("whisperx")


def _load_audio(whisperx: Any, audio_path: Path) -> Any:  # noqa: ANN401
    """Decode with WhisperX; the preprocessing already wrote a decodable WAV, so only the input's own fault is a decode error."""
    try:
        return whisperx.load_audio(str(audio_path))
    except Exception as exc:
        if is_oom(exc):
            raise EngineError(OUT_OF_MEMORY, f"memória insuficiente ao carregar o áudio: {exc}") from exc
        if is_host_interrupted(exc):
            raise EngineError(TRANSIENT_FAILURE, f"o host interrompeu a leitura do áudio: {exc}") from exc
        raise EngineError(AUDIO_DECODE_FAILED, f"falha ao decodificar o áudio: {exc}") from exc


def _clear_frames(exc: BaseException) -> None:
    """Release the locals of the frames in the exception chain (the stage model among them); the traceback stays readable."""
    pending: list[BaseException | None] = [exc]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        traceback.clear_frames(current.__traceback__)
        pending += [current.__cause__, current.__context__]


def _stage_error(code: str, stage: str, exc: Exception) -> EngineError:
    if is_oom(exc):
        return EngineError(OUT_OF_MEMORY, f"VRAM insuficiente na {stage}: {exc}")
    return EngineError(code, f"falha na {stage}: {exc}")


def _score(value: Any) -> float | None:  # noqa: ANN401
    if value is None:
        return None
    score = float(value)
    return None if score != score else min(1.0, max(0.0, score))  # noqa: PLR0124 — NaN


def _time(value: Any) -> float | None:  # noqa: ANN401
    if value is None:
        return None
    time = float(value)
    return None if time != time else time  # noqa: PLR0124 — NaN


def _to_segments(raw_segments: list[dict[str, Any]]) -> list[Segment]:
    segments: list[Segment] = []
    for raw in raw_segments:
        words = [
            Word(
                text=str(w.get("word", "")).strip(),
                start=_time(w.get("start")),
                end=_time(w.get("end")),
                score=_score(w.get("score")),
                speaker=w.get("speaker"),
            )
            for w in raw.get("words", [])
            if str(w.get("word", "")).strip()
        ]
        scores = [w.score for w in words if w.score is not None]
        segments.append(
            Segment(
                start=float(raw["start"]),
                end=float(raw["end"]),
                text=str(raw.get("text", "")).strip(),
                speaker=raw.get("speaker"),
                words=words,
                confidence=statistics.fmean(scores) if scores else None,
            )
        )
    return segments
