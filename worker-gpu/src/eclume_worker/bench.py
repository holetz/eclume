"""Benchmark of an engine on an audio file.

```bash
python -m eclume_worker.bench /data/bench.ogg --engine whisperx-local --no-diarize
```

Prints a JSON with the real-time factor (processing ÷ duration), the processing minutes per hour
of audio and the peak VRAM above the baseline. With `--transcript`, it also writes the
`transcript.raw.json` for inspection. `--repeat N` runs N jobs in a row on the same engine (as the
worker does) and lists each one's time in `runs_s`: with the ASR resident, from the second on there
is no model load; `--single-slot` measures the old behaviour, one model at a time. With
`--reference text.txt`, the JSON also carries `quality`: WER and CER of the recognized text against
the reference, with the pt-BR normalization of `eclume_worker.wer`.

`--settings FILE` runs the audio as the worker does, with the file as the job's `options` mapping:
`preprocess()` first (with `ECLUME_RNNOISE_MODEL`), then the engine on the processed audio. The
report echoes the effective engine options and the preprocessing that ran, since unknown keys are
ignored and a typo must not pass as "no change". `tests/fixtures/noisy-set/production.json` is the
production-equivalent baseline.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import os
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from eclume_engines import EngineOptions, get_engine
from eclume_engines.hf_token import resolve_hf_token
from eclume_engines.vram import VramMonitor
from eclume_worker.coverage import silero_intervals, uncovered_speech, word_spans
from eclume_worker.preprocess import preprocess
from eclume_worker.robustness import loops_report, mixed_speaker_report
from eclume_worker.storage import sha256_file
from eclume_worker.transcript import build_transcript
from eclume_worker.wer import EditCounts, char_counts, word_counts

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from eclume_engines import Engine
    from eclume_worker.coverage import Interval
    from eclume_worker.preprocess import PreprocessResult


_OPTION_FLAGS = ("model", "compute_type", "batch_size", "no_diarize", "no_embeddings")


class SettingError(Exception):
    """A settings file the bench refuses."""


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """CLI arguments."""
    parser = argparse.ArgumentParser(prog="python -m eclume_worker.bench", description=__doc__.splitlines()[0])
    parser.add_argument("audio", type=Path)
    parser.add_argument("--engine", default="whisperx-local")
    parser.add_argument("--model")
    parser.add_argument("--compute-type")
    parser.add_argument("--language", default="pt")
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--batch-size", type=int, help="fixed initial ASR batch (default: from the free VRAM)")
    parser.add_argument("--no-diarize", action="store_true")
    parser.add_argument("--no-embeddings", action="store_true")
    parser.add_argument("--reference", type=Path, help="reference text (UTF-8) to measure WER and CER")
    parser.add_argument("--transcript", type=Path, help="write the transcript.raw.json to this path")
    parser.add_argument("--repeat", type=int, default=1, help="jobs in a row on the same engine (default: 1)")
    parser.add_argument("--single-slot", action="store_true", help="one model at a time, without the resident ASR")
    parser.add_argument(
        "--settings",
        type=Path,
        action="append",
        default=[],
        help="JSON file shaped like the job's `options`, run through preprocess() as the worker does",
    )
    args = parser.parse_args(argv)
    if args.settings:
        refused = [f"--{name.replace('_', '-')}" for name in _OPTION_FLAGS if getattr(args, name)]
        if refused:
            parser.error(
                f"{', '.join(refused)} cannot be combined with --settings: the file is the only source of options"
            )
        if len(args.settings) > 1:
            parser.error("the single-file bench takes one --settings file")
    return args


def load_setting(path: Path) -> dict[str, Any]:
    """A settings file: the job's `options` mapping. A setting that splits channels is refused, the audio is mono."""
    try:
        options = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        msg = f"{path}: {error}"
        raise SettingError(msg) from error
    if not isinstance(options, dict):
        msg = f"{path}: expected a JSON object shaped like the job's options"
        raise SettingError(msg)
    if ((options.get("preprocess") or {}).get("split_channels") or {}).get("enabled"):
        msg = f"{path}: split_channels is enabled and the set is mono"
        raise SettingError(msg)
    return options


def _quality(reference: str, hypothesis: str) -> dict[str, Any]:
    """WER and CER with the counts that explain them."""

    def block(counts: EditCounts) -> dict[str, Any]:
        return {
            "rate": None if counts.rate is None else round(counts.rate, 4),
            "reference_len": counts.reference_len,
            "substitutions": counts.substitutions,
            "deletions": counts.deletions,
            "insertions": counts.insertions,
        }

    return {"wer": block(word_counts(reference, hypothesis)), "cer": block(char_counts(reference, hypothesis))}


def _engine_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    if args.engine != "whisperx-local":
        return {}
    return {
        "device": args.device,
        "hf_token": resolve_hf_token(),
        "batch_size": args.batch_size,
        "keep_asr_resident": not args.single_slot,
    }


def run(
    args: argparse.Namespace,
    factory: Callable[..., Engine] = get_engine,
    preprocess_fn: Callable[..., PreprocessResult] = preprocess,
    vad: Callable[[Path], list[Interval]] = silero_intervals,
) -> dict[str, Any]:
    """Run the engine once and return the measurements."""
    engine = factory(args.engine, **_engine_kwargs(args))
    pre: PreprocessResult | None = None
    scratch = tempfile.TemporaryDirectory(prefix="bench-")
    audio = args.audio
    if args.settings:
        mapping = load_setting(args.settings[0])
        options = EngineOptions.from_mapping(mapping)
        pre = preprocess_fn(
            args.audio, Path(scratch.name), mapping.get("preprocess"), os.environ.get("ECLUME_RNNOISE_MODEL")
        )
        audio = pre.paths[0]
    else:
        options = EngineOptions(
            language=args.language,
            model=args.model,
            compute_type=args.compute_type,
            diarize=not args.no_diarize,
            embeddings=not args.no_embeddings,
        )
    free_before = VramMonitor().free_mb()
    runs_s = []
    for _ in range(max(1, args.repeat)):
        started = time.monotonic()
        result = engine.transcribe(audio, options)
        runs_s.append(round(time.monotonic() - started, 2))
    processing_s = runs_s[0]
    engine.unload()
    if scratch is not None:
        scratch.cleanup()

    if args.transcript is not None:
        document = build_transcript(
            result,
            recording_id=str(uuid.uuid5(uuid.NAMESPACE_URL, str(args.audio))),
            revision=1,
            content_hash=sha256_file(args.audio),
            language=options.language or result.language,
            now=datetime.now(UTC),
            time_map=pre.pieces() if pre else None,
            duration_ms=pre.duration_ms if pre else None,
        )
        args.transcript.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")

    rtf = processing_s / result.duration_s if result.duration_s else None
    report = {
        "audio": str(args.audio),
        "engine": result.engine,
        "model": result.model,
        "compute_type": result.compute_type,
        "batch_size": result.batch_size,
        "diarization": result.diarization_model is not None,
        "duration_s": round(result.duration_s, 2),
        "processing_s": round(processing_s, 2),
        "runs_s": runs_s,
        "realtime_factor": None if rtf is None else round(rtf, 4),
        "minutes_per_audio_hour": None if rtf is None else round(rtf * 60, 2),
        "peak_vram_mb": result.peak_vram_mb,
        "free_vram_before_mb": free_before,
        "segments": len(result.segments),
        "words": sum(len(s.words) for s in result.segments),
        "speakers": len({s.speaker for s in result.segments if s.speaker is not None}),
        "warnings": result.warnings,
        "robustness": {
            "loops": loops_report(result.segments),
            # The reference speech is the VAD of the original input, never of the processed audio under test.
            "uncovered_speech": uncovered_speech(
                vad(args.audio), word_spans(result.segments, pre.pieces() if pre else None)
            ),
            "mixed_speaker": mixed_speaker_report(result.segments),
        },
    }
    if pre is not None:
        report["setting"] = {
            "name": args.settings[0].stem,
            "options": dataclasses.asdict(options),
            "preprocess": pre.info(),
        }
    if args.reference is not None:
        hypothesis = " ".join(s.text for s in result.segments)
        report["quality"] = _quality(args.reference.read_text(encoding="utf-8"), hypothesis)
    return report


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    try:
        report = run(parse_args(argv))
    except SettingError as error:
        sys.stderr.write(f"bench: {error}\n")
        return 2
    sys.stdout.write(json.dumps(report, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
