# ruff: noqa: S603 — ffmpeg from PATH, with arguments built here and no shell
"""Short clips transcribed beside the `eclume:gpu` queue (contract in docs/standards/api/dictation.md).

The server publishes the audio on `eclume:gpu:dictation` (`eclume_engines.rpc`, memory only) and
waits for the text. The clip is written to memory (`/dev/shm`), converted by the same allowlisted
ffmpeg input as a meeting's and deleted before the reply. Nothing goes to the bucket or the queue,
and the log carries no text.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import logging
import shutil
import subprocess
import tempfile
import time
import wave
from pathlib import Path
from typing import TYPE_CHECKING, Any

from eclume_engines import EngineError, EngineOptions, rpc
from eclume_worker.jobs import INTERNAL_ERROR, JobFailedError
from eclume_worker.preprocess import AUDIO_DECODE_FAILED, SAMPLE_RATE, PreprocessError, demuxer
from eclume_worker.workdirs import claim_workdir

if TYPE_CHECKING:
    from eclume_worker.config import WorkerConfig
    from eclume_worker.jobs import EngineRegistry

logger = logging.getLogger(__name__)

CHANNEL = "eclume:gpu:dictation"
AUDIO_TOO_LONG = "audio_too_long"
MAX_CLIP_S = 120
# A recorder closes the last frame a little after the ceiling.
_TOLERANCE_S = 0.5
CONVERT_TIMEOUT_S = 30.0
MEMORY_DIR = Path("/dev/shm")  # noqa: S108 — tmpfs: the clip never reaches the disk


def _convert(source: Path, target: Path) -> float:
    """16 kHz mono WAV of at most a little over the ceiling; return its duration in seconds."""
    try:
        fmt = demuxer(source)
        command = ["ffmpeg", "-hide_banner", "-nostdin", "-protocol_whitelist", "file", "-f", fmt]
        command += ["-i", f"file:{source}", "-t", str(MAX_CLIP_S + 1), "-ac", "1", "-ar", str(SAMPLE_RATE)]
        command += ["-c:a", "pcm_s16le", str(target)]
        subprocess.run(command, capture_output=True, check=True, timeout=CONVERT_TIMEOUT_S)
        with wave.open(str(target)) as audio:
            return audio.getnframes() / audio.getframerate()
    except (PreprocessError, subprocess.SubprocessError, OSError, wave.Error, EOFError) as exc:
        raise JobFailedError(AUDIO_DECODE_FAILED, f"the clip does not open ({type(exc).__name__})") from exc


def _transcribe(
    config: WorkerConfig, registry: EngineRegistry, options: dict[str, Any], audio: bytes
) -> dict[str, Any]:
    engine_options = EngineOptions.from_mapping(options)
    if engine_options.language:
        engine_options = dataclasses.replace(engine_options, language=engine_options.language.split("-", 1)[0].lower())
    name = registry.resolve_name(options)
    if options.get("engine") and name != options["engine"]:
        # As in `transcribe`: the admin's model belongs to the engine they chose.
        engine_options = dataclasses.replace(engine_options, model=None, compute_type=None)
    if MEMORY_DIR.is_dir():
        # tmpfs is emptied by a restart and never swept: no claim, no lock file in it.
        claim = None
        workdir = Path(tempfile.mkdtemp(prefix="eclume-dictation-", dir=MEMORY_DIR))
    else:
        # Under `work_dir` the startup sweep applies: the directory is claimed like a job's.
        claim = claim_workdir(config.work_dir, "eclume-dictation-")
        workdir = claim.path
    try:
        source = workdir / "clip"
        source.write_bytes(audio)
        wav = workdir / "clip.wav"
        duration_s = _convert(source, wav)
        if duration_s > MAX_CLIP_S + _TOLERANCE_S:
            raise JobFailedError(AUDIO_TOO_LONG, f"the clip passes {MAX_CLIP_S} s")
        text, language = registry.dictate(name, wav, engine_options, base_url=options.get("endpoint_url"))
    finally:
        if claim is None:
            shutil.rmtree(workdir, ignore_errors=True)
        else:
            claim.release()
    return {"ok": True, "text": text, "language": language, "duration_ms": round(duration_s * 1000)}


async def handle(
    config: WorkerConfig, registry: EngineRegistry, header: dict[str, Any], audio: bytes
) -> dict[str, Any]:
    """Answer one dictation: `{ok, text, language, duration_ms}` or `{ok: false, error_code}`."""
    started = time.monotonic()
    try:
        reply = await asyncio.to_thread(_transcribe, config, registry, dict(header.get("options") or {}), audio)
    except (EngineError, JobFailedError) as exc:
        logger.error("dictation failed (%s): %s", exc.code, exc.message)  # noqa: TRY400
        return {"ok": False, "error_code": exc.code}
    except Exception as exc:  # noqa: BLE001 — the caller waits for a reply; only the type goes to the log
        logger.error("dictation failed: %s", type(exc).__name__)  # noqa: TRY400
        return {"ok": False, "error_code": INTERNAL_ERROR}
    elapsed_ms = round((time.monotonic() - started) * 1000)
    logger.info("dictation: %d ms of audio in %d ms", reply["duration_ms"], elapsed_ms)
    return reply


async def serve_dictations(redis: Any, config: WorkerConfig, registry: EngineRegistry, stop: asyncio.Event) -> None:  # noqa: ANN401 — ArqRedis
    """Answer dictations, one at a time, until `stop`."""
    await rpc.serve(redis, CHANNEL, functools.partial(handle, config, registry), stop=stop)
