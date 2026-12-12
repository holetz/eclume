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

`--set DIR --settings A.json --settings B.json` is the A/B over a built noisy set
(`python -m eclume_worker.noisyset build`): every setting runs over every item of `DIR/manifest.json`
on one resident engine, and the JSON carries per-item and aggregate quality and robustness metrics,
plus a `delta` of each setting against the first. WER and CER are micro-averaged from the summed
edit counts; the uncovered share is summed seconds over summed reference seconds.

`--settings FILE` runs the audio as the worker does, with the file as the job's `options` mapping:
`preprocess()` first (with `ECLUME_RNNOISE_MODEL`), then the engine on the processed audio. The
report echoes the effective engine options and the preprocessing that ran, since unknown keys are
ignored and a typo must not pass as "no change". `tests/fixtures/noisy-set/production.json` is the
production-equivalent baseline.

`--decoding sequential` decodes with faster-whisper's own `transcribe` instead of the batched pass
(default `batched`), so both modes run on the same file and model; the report carries the
`decoding` that ran. With `--settings`, the file's `decoding` key is the switch.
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
from eclume_engines.base import BATCHED, DECODING_MODES
from eclume_engines.hf_token import resolve_hf_token
from eclume_engines.vram import VramMonitor
from eclume_worker.coverage import silero_intervals, uncovered_speech, word_spans
from eclume_worker.preprocess import preprocess
from eclume_worker.robustness import loops_report, mixed_speaker_report
from eclume_worker.storage import sha256_file
from eclume_worker.transcript import build_transcript
from eclume_worker.wer import EditCounts, char_counts, sum_counts, word_counts

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from eclume_engines import Engine, EngineResult
    from eclume_worker.coverage import Interval
    from eclume_worker.preprocess import PreprocessResult


_OPTION_FLAGS = ("model", "compute_type", "batch_size", "no_diarize", "no_embeddings", "decoding")


class SettingError(Exception):
    """A settings file the bench refuses."""


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """CLI arguments."""
    parser = argparse.ArgumentParser(prog="python -m eclume_worker.bench", description=__doc__.splitlines()[0])
    parser.add_argument("audio", type=Path, nargs="?")
    parser.add_argument("--engine", default="whisperx-local")
    parser.add_argument("--model")
    parser.add_argument("--compute-type")
    parser.add_argument("--language", default="pt")
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--batch-size", type=int, help="fixed initial ASR batch (default: from the free VRAM)")
    parser.add_argument("--no-diarize", action="store_true")
    parser.add_argument("--no-embeddings", action="store_true")
    parser.add_argument("--decoding", choices=DECODING_MODES, help=f"ASR decoding mode (default: {BATCHED})")
    parser.add_argument("--reference", type=Path, help="reference text (UTF-8) to measure WER and CER")
    parser.add_argument("--transcript", type=Path, help="write the transcript.raw.json to this path")
    parser.add_argument("--repeat", type=int, default=1, help="jobs in a row on the same engine (default: 1)")
    parser.add_argument("--single-slot", action="store_true", help="one model at a time, without the resident ASR")
    parser.add_argument("--set", type=Path, dest="set_dir", help="a built noisy set (with manifest.json): A/B mode")
    parser.add_argument(
        "--settings",
        type=Path,
        action="append",
        default=[],
        help="JSON file shaped like the job's `options`, run through preprocess() as the worker does",
    )
    args = parser.parse_args(argv)
    if args.set_dir is not None:
        if args.audio is not None or args.reference or args.transcript:
            parser.error("--set takes no audio, --reference or --transcript: the manifest holds them")
        if not args.settings:
            parser.error("--set needs at least one --settings file; the first is the baseline")
        if len({path.stem for path in args.settings}) != len(args.settings):
            parser.error("the --settings files must have distinct names")
    elif args.audio is None:
        parser.error("give an audio file, or --set with --settings")
    elif len(args.settings) > 1:
        parser.error("the single-file bench takes one --settings file")
    if args.settings:
        refused = [f"--{name.replace('_', '-')}" for name in _OPTION_FLAGS if getattr(args, name)]
        if refused:
            parser.error(
                f"{', '.join(refused)} cannot be combined with --settings: the file is the only source of options"
            )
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
    if args.set_dir is not None:
        return run_set(args, factory, preprocess_fn)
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
            decoding=args.decoding or BATCHED,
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
        "decoding": result.decoding,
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


_METRICS = (
    "wer",
    "cer",
    "loops",
    "loop_words",
    "uncovered_speech_s",
    "uncovered_speech_share",
    "mixed_speaker_segments",
    "mixed_speaker_share",
)


def _hex_digest(path: Path) -> str:
    """The file's sha256 as plain hex, the form the manifest holds."""
    return sha256_file(path).removeprefix("sha256:")


def _score_item(
    entry: dict[str, Any], result: EngineResult, pre: PreprocessResult, manifest_item: dict[str, Any]
) -> tuple[EditCounts, EditCounts]:
    """Fill `entry` with the item's quality and robustness against the manifest's reference and speech."""
    hypothesis = " ".join(s.text for s in result.segments)
    words, chars = (
        word_counts(manifest_item["reference"], hypothesis),
        char_counts(manifest_item["reference"], hypothesis),
    )
    reference = [(span["start"], span["end"]) for span in manifest_item["speech"]]
    entry["quality"] = _quality(manifest_item["reference"], hypothesis)
    entry["robustness"] = {
        "loops": loops_report(result.segments),
        "uncovered_speech": uncovered_speech(reference, word_spans(result.segments, pre.pieces())),
        "mixed_speaker": mixed_speaker_report(result.segments),
    }
    return words, chars


def _aggregate(
    entries: list[dict[str, Any]], words: list[EditCounts], chars: list[EditCounts], processing_s: float
) -> dict[str, Any]:
    """One setting's numbers over the whole set, from the summed counts."""
    wer_total, cer_total = sum_counts(words), sum_counts(chars)
    uncovered = sum(e["robustness"]["uncovered_speech"]["uncovered_speech_s"] for e in entries)
    speech = sum(e["robustness"]["uncovered_speech"]["reference_speech_s"] for e in entries)
    loops = [e["robustness"]["loops"] for e in entries]
    mixed = [e["robustness"]["mixed_speaker"]["segments"] for e in entries]
    segments = sum(e["segments"] for e in entries)
    mixed_total = None if all(m is None for m in mixed) else sum(m or 0 for m in mixed)
    duration = sum(e["duration_s"] for e in entries)
    return {
        "wer": None if wer_total.rate is None else round(wer_total.rate, 4),
        "cer": None if cer_total.rate is None else round(cer_total.rate, 4),
        "wer_errors": wer_total.errors,
        "wer_reference_len": wer_total.reference_len,
        "loops": sum(item["count"] for item in loops),
        "loop_words": sum(item["words"] for item in loops),
        "uncovered_speech_s": round(uncovered, 2),
        "reference_speech_s": round(speech, 2),
        "uncovered_speech_share": round(uncovered / speech, 4) if speech else None,
        "mixed_speaker_segments": mixed_total,
        "mixed_speaker_share": None if mixed_total is None or not segments else round(mixed_total / segments, 4),
        "segments": segments,
        "duration_s": round(duration, 2),
        "processing_s": round(processing_s, 2),
        "realtime_factor": round(processing_s / duration, 4) if duration else None,
    }


def _delta(settings: dict[str, dict[str, Any]]) -> dict[str, dict[str, float | None]]:
    """Each later setting's metrics minus the first one's (`None` when either side has no value)."""
    names = list(settings)
    base = settings[names[0]]["aggregate"]
    out: dict[str, dict[str, float | None]] = {}
    for name in names[1:]:
        current = settings[name]["aggregate"]
        out[name] = {
            metric: None
            if current[metric] is None or base[metric] is None
            else round(current[metric] - base[metric], 4)
            for metric in _METRICS
        }
    return out


def run_set(
    args: argparse.Namespace,
    factory: Callable[..., Engine] = get_engine,
    preprocess_fn: Callable[..., PreprocessResult] = preprocess,
) -> dict[str, Any]:
    """The A/B: every settings file over every item of the built set, on one resident engine."""
    manifest_path = args.set_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    items = []
    for item in manifest["items"]:
        audio = args.set_dir / item["file"]
        actual = _hex_digest(audio)
        if actual != item["audio_sha256"]:
            msg = f"{audio}: sha256 does not match the manifest, rebuild the set"
            raise SettingError(msg)
        items.append((item, audio))
    mappings = {path.stem: load_setting(path) for path in args.settings}
    engine = factory(args.engine, **_engine_kwargs(args))
    settings: dict[str, dict[str, Any]] = {}
    for name, mapping in mappings.items():
        options = EngineOptions.from_mapping(mapping)
        entries: list[dict[str, Any]] = []
        words: list[EditCounts] = []
        chars: list[EditCounts] = []
        processing_s = 0.0
        for item, audio in items:
            with tempfile.TemporaryDirectory(prefix="bench-") as scratch:
                pre = preprocess_fn(
                    audio, Path(scratch), mapping.get("preprocess"), os.environ.get("ECLUME_RNNOISE_MODEL")
                )
                started = time.monotonic()
                result = engine.transcribe(pre.paths[0], options)
                elapsed = time.monotonic() - started
            processing_s += elapsed
            entry: dict[str, Any] = {
                "id": item["id"],
                "audio_sha256": item["audio_sha256"],
                "duration_s": round(item["duration_s"], 2),
                "processing_s": round(elapsed, 2),
                "segments": len(result.segments),
                "words": sum(len(s.words) for s in result.segments),
                "preprocess": pre.info(),
                "warnings": result.warnings,
            }
            counts = _score_item(entry, result, pre, item)
            words.append(counts[0])
            chars.append(counts[1])
            entries.append(entry)
        settings[name] = {
            "options": dataclasses.asdict(options),
            "aggregate": _aggregate(entries, words, chars, processing_s),
            "items": entries,
        }
    engine.unload()
    return {
        "set": {
            "manifest_sha256": _hex_digest(manifest_path),
            "items": [{"id": item["id"], "audio_sha256": item["audio_sha256"]} for item, _ in items],
        },
        "settings": settings,
        "delta": _delta(settings),
    }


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
