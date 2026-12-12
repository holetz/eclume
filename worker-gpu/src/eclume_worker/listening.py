"""The listening rendition: the audio the player plays by default, beside the untouched original.

It starts from the shared preprocessing chain's pre-trim output (`PreprocessResult.full_paths`:
high-pass, denoise and loudness normalization, on the original's timeline), so the denoise is paid
once. On top of it, a gain per diarization turn brings each turn's speech level to the loudest
speaker's median level, capped at `MAX_GAIN_DB`, with `RAMP_MS` linear ramps; noise-only turns and
everything outside turns stay at 0 dB. One linear gain to the target loudness, a peak limiter run at
48 kHz with room left for the codec's overshoot, and the Opus encode close it; the encoded file is
measured, and one more encode corrects a loudness the limiter pulled off target.
The timeline is the original's: no trimming, no compaction, so the transcript's marks hold.

The arithmetic here is per 100 ms frame and per 10 ms envelope step, in the stdlib; ffmpeg does the
per-sample work. Contract in docs/standards/api/jobs-transcricao.md.
"""

from __future__ import annotations

import json
import math
import re
import statistics
import time
import wave
from array import array
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from eclume_worker.preprocess import SAMPLE_RATE, _input, _run, _tail, _timeout, highpass_filter

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

    from eclume_engines import Turn

CONTENT_TYPE = "audio/ogg; codecs=opus"
BITRATE_KBPS = 32
TARGET_LUFS = -16.0
TRUE_PEAK_DB = -1.5
LRA = 11.0
# The encoded loudness may sit this far from the target before one corrective encode.
LOUDNESS_TOLERANCE_LU = 0.5
# The limiter's sample ceiling, at `LIMIT_RATE`: Opus overshoots the peaks it is given by about
# 1 dB on speech, so the decoded true peak lands near `TRUE_PEAK_DB` and below -1 dBTP.
LIMIT_DB = -2.5
LIMIT_RATE = 48000
# Added only when the shared chain recorded no high-pass of its own.
HIGHPASS_HZ = 90.0
# The speech band the levels are measured in.
SPEECH_BAND_HZ = (150, 4000)

# Levels are speech-band energies of frames this long.
FRAME_MS = 100
# The gain envelope's step (a 100 Hz control signal).
STEP_MS = 10
RAMP_MS = 150
MAX_GAIN_DB = 12.0
# The noise floor is this percentile of the file's frame levels; the gate sits `GATE_DB` above it.
NOISE_PERCENTILE = 0.10
GATE_DB = 6.0
# The level of a frame with no energy at all.
SILENT_DB = -120.0

_RMS_LEVEL = re.compile(r"lavfi\.astats\.Overall\.RMS_level=(\S+)")
_JSON = re.compile(r"\{[^{}]*\}")
_SAMPLES = re.compile(r"Number of samples: (\d+)")


class RenditionError(Exception):
    """An ffmpeg step of the rendition failed; the job records it and plays the original."""


@dataclass(frozen=True)
class Span:
    """A turn's stretch on the original's timeline, in ms, `[start_ms, end_ms)`."""

    start_ms: int
    end_ms: int
    speaker: str


@dataclass(frozen=True)
class TurnGain:
    """A span's gated speech level (`None` when noise-only) and the gain it gets."""

    span: Span
    level_db: float | None
    gain_db: float


@dataclass(frozen=True)
class GainPlan:
    """The gate, the target level and each span's gain."""

    gate_db: float
    target_db: float | None
    turns: list[TurnGain]

    @property
    def gained_turns(self) -> int:
        """Spans whose gain is not 0 dB."""
        return sum(1 for turn in self.turns if turn.gain_db != 0)

    @property
    def max_gain_db(self) -> float:
        """The largest lift; 0 when nothing was lifted."""
        return max((turn.gain_db for turn in self.turns), default=0.0)


def map_turns(turns: Iterable[Turn], pieces: Sequence[tuple[int, int]]) -> list[Span]:
    """Move turns from the processed timeline (s) to the original's (ms), piece by piece.

    `pieces` are `(processed_start_ms, original_start_ms)`, as `PreprocessResult.pieces()` returns:
    a turn that crosses a compaction cut splits there, so the removed silence never sits inside it.
    """
    spans: list[Span] = []
    for turn in turns:
        start, end = round(turn.start * 1000), round(turn.end * 1000)
        for index, (processed, original) in enumerate(pieces):
            piece_end = pieces[index + 1][0] if index + 1 < len(pieces) else end
            low, high = max(start, processed), min(end, piece_end)
            if high > low:
                shift = original - processed
                spans.append(Span(low + shift, high + shift, turn.speaker))
    return spans


def _energy_mean(levels: Sequence[float]) -> float:
    return 10 * math.log10(sum(10 ** (level / 10) for level in levels) / len(levels))


def noise_gate(levels: Sequence[float]) -> float:
    """The noise floor (the `NOISE_PERCENTILE` of the frame levels) plus `GATE_DB`."""
    ordered = sorted(levels)
    return ordered[int(NOISE_PERCENTILE * (len(ordered) - 1))] + GATE_DB


def span_level(levels: Sequence[float], span: Span, gate_db: float) -> float | None:
    """The energy mean of the span's frames above the gate; `None` when none is (noise-only)."""
    frames = levels[span.start_ms // FRAME_MS : math.ceil(span.end_ms / FRAME_MS)]
    voiced = [level for level in frames if level > gate_db]
    return _energy_mean(voiced) if voiced else None


def speaker_levels(levels: Sequence[float], spans: Iterable[Span], gate_db: float) -> dict[str, float]:
    """Each speaker's level: the median of its spans' levels, noise-only spans left out."""
    by_speaker: dict[str, list[float]] = {}
    for span in spans:
        level = span_level(levels, span, gate_db)
        if level is not None:
            by_speaker.setdefault(span.speaker, []).append(level)
    return {speaker: statistics.median(values) for speaker, values in by_speaker.items()}


def plan_gains(levels: Sequence[float], spans: Sequence[Span]) -> GainPlan:
    """Each span's gain toward the loudest speaker's median level, at most `MAX_GAIN_DB`.

    A span above the target is brought down (only the boost is capped); a noise-only span stays at 0.
    """
    gate = noise_gate(levels) if levels else SILENT_DB
    target = max(speaker_levels(levels, spans, gate).values(), default=None)
    planned = []
    for span in spans:
        level = span_level(levels, span, gate)
        # Rounded to 0.1 dB: below that a gain is no change, and no turn counts as gained for it.
        gain = 0.0 if level is None or target is None else round(min(target - level, MAX_GAIN_DB), 1) + 0.0
        planned.append(TurnGain(span, level, gain))
    return GainPlan(gate, target, planned)


def envelope(plan: GainPlan, total_ms: int) -> list[float]:
    """The gain in dB every `STEP_MS` over `total_ms`, with `RAMP_MS` linear ramps at each change.

    Outside turns the gain is 0 dB; where spans overlap the smaller gain wins. A centred moving
    average `RAMP_MS` wide turns each step into a linear ramp of that length.
    """
    count = math.ceil(total_ms / STEP_MS)
    steps: list[float | None] = [None] * count
    for turn in plan.turns:
        for index in range(turn.span.start_ms // STEP_MS, min(math.ceil(turn.span.end_ms / STEP_MS), count)):
            current = steps[index]
            steps[index] = turn.gain_db if current is None else min(current, turn.gain_db)
    gains = [0.0 if value is None else value for value in steps]
    if not gains:
        return []
    half = RAMP_MS // STEP_MS // 2
    padded = [gains[0]] * half + gains + [gains[-1]] * half
    sums = [0.0]
    for value in padded:
        sums.append(sums[-1] + value)
    width = 2 * half + 1
    return [(sums[index + width] - sums[index]) / width for index in range(count)]


# -- ffmpeg ---------------------------------------------------------------------------------


def _level(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        return SILENT_DB
    return value if math.isfinite(value) else SILENT_DB


def band_levels(path: Path, fmt: str = "wav", *, timeout: float) -> list[float]:
    """The speech-band level (dBFS) of each `FRAME_MS` frame of `path`, from the start."""
    low, high = SPEECH_BAND_HZ
    frame = SAMPLE_RATE * FRAME_MS // 1000
    result = _run(
        *_input(path, fmt),
        "-af",
        f"aresample={SAMPLE_RATE},aformat=channel_layouts=mono,highpass=f={low},lowpass=f={high},"
        f"asetnsamples=n={frame}:p=0,astats=metadata=1:reset=1,"
        "ametadata=print:key=lavfi.astats.Overall.RMS_level",
        "-f",
        "null",
        "-",
        timeout=timeout,
    )
    if result.returncode != 0:
        msg = f"speech-band levels: {_tail(result.stderr)}"
        raise RenditionError(msg)
    return [_level(value) for value in _RMS_LEVEL.findall(result.stderr)]


def _loudnorm_stats(stderr: str) -> dict[str, str]:
    blocks = _JSON.findall(stderr)
    if not blocks:
        msg = f"loudnorm printed no measurement: {_tail(stderr)}"
        raise RenditionError(msg)
    return json.loads(blocks[-1])


def _loudnorm() -> str:
    """The loudness measurement: `loudnorm` prints the integrated loudness and true peak of its input."""
    return f"loudnorm=I={TARGET_LUFS:g}:TP={TRUE_PEAK_DB:g}:LRA={LRA:g}:print_format=json"


def _finite(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _encode(inputs: Sequence[str], graph: str, gain_db: float, target: Path, *, timeout: float) -> None:
    """One linear gain, the peak limiter at `LIMIT_RATE` and the Opus encode into `target`.

    A linear gain keeps the levels the per-turn plan set; `loudnorm`'s dynamic mode, which it
    falls back to whenever the true peak forbids its linear one, would compress them again.
    """
    limit = 10 ** (LIMIT_DB / 20)
    chain = (
        f"{graph},volume={gain_db:.2f}dB,aresample={LIMIT_RATE},"
        f"alimiter=limit={limit:.4f}:attack=5:release=50:level=0,aresample={SAMPLE_RATE}"
    )
    encode = ["-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "libopus", "-b:a", f"{BITRATE_KBPS}k", "-f", "ogg"]
    result = _run("-y", *inputs, "-filter_complex", chain, *encode, f"file:{target}", timeout=timeout)
    if result.returncode != 0:
        msg = f"rendition, encode: {_tail(result.stderr)}"
        raise RenditionError(msg)


def measure(path: Path, fmt: str = "ogg", spans: Sequence[Span] = (), *, timeout: float) -> dict[str, Any]:
    """Integrated loudness, true peak, duration and, given spans, each speaker's speech-band level.

    The duration counts the decoded samples: an Ogg container's stated duration may differ from what
    plays by a fraction of an Opus frame.
    """
    graph = f"aresample={SAMPLE_RATE},astats,{_loudnorm()}"
    result = _run(*_input(path, fmt), "-af", graph, "-f", "null", "-", timeout=timeout)
    samples = _SAMPLES.findall(result.stderr)
    if result.returncode != 0 or not samples:
        msg = f"loudness measurement: {_tail(result.stderr)}"
        raise RenditionError(msg)
    stats = _loudnorm_stats(result.stderr)
    measured: dict[str, Any] = {
        "lufs": float(stats["input_i"]),
        "true_peak_db": float(stats["input_tp"]),
        "duration_ms": round(int(samples[-1]) * 1000 / SAMPLE_RATE),
    }
    if spans:
        levels = band_levels(path, fmt, timeout=timeout)
        measured["speakers"] = speaker_levels(levels, spans, noise_gate(levels))
    return measured


def _write_envelope(gains_db: Sequence[float], target: Path) -> None:
    """The envelope as raw float32 linear factors at 100 Hz, padded one second past the audio."""
    factors = array("f", (10 ** (gain / 20) for gain in gains_db))
    factors.extend([factors[-1] if factors else 1.0] * (1000 // STEP_MS))
    target.write_bytes(factors.tobytes())


def _wav_ms(path: Path) -> int:
    try:
        with wave.open(str(path)) as audio:
            return round(audio.getnframes() * 1000 / audio.getframerate())
    except (OSError, EOFError, wave.Error) as exc:
        msg = f"the processed audio does not open: {exc}"
        raise RenditionError(msg) from exc


def render(  # noqa: PLR0913 — the shared stage's outputs, the turns and where to write
    full_paths: Sequence[Path],
    turns: Sequence[Turn],
    pieces: Sequence[tuple[int, int]],
    steps: Sequence[dict[str, Any]],
    target: Path,
    *,
    duration_ms: int | None = None,
) -> dict[str, Any]:
    """Render the listening rendition into `target` (mono Opus in Ogg) and return its record.

    One processed file: the per-turn gain from `turns` (processed timeline, s, mapped through
    `pieces`). Two (split channels): a mono mix, with no per-turn gain, since each channel was
    already normalized on its own. Either way the high-pass the shared steps did not record, then a
    linear gain to `TARGET_LUFS` under a peak limiter, measured after the encode and corrected once.
    `RenditionError` on any ffmpeg failure.
    """
    started = time.monotonic()
    timeout = _timeout(duration_ms)
    split = len(full_paths) > 1
    inputs = [arg for path in full_paths for arg in _input(path, "wav")]
    if split:
        graph = f"{''.join(f'[{n}:a]' for n in range(len(full_paths)))}amerge=inputs={len(full_paths)},"
        graph += "pan=mono|c0=" + "+".join(f"c{n}" for n in range(len(full_paths)))
        plan = GainPlan(SILENT_DB, None, [])
    else:
        graph = "[0:a]aformat=sample_fmts=flt:channel_layouts=mono"
        total_ms = _wav_ms(full_paths[0])
        spans = map_turns(turns, pieces)
        levels = band_levels(full_paths[0], timeout=timeout) if spans else []
        plan = plan_gains(levels, spans)
        if plan.gained_turns:
            envelope_path = target.with_name(target.stem + ".envelope.f32")
            _write_envelope(envelope(plan, total_ms), envelope_path)
            rate = 1000 // STEP_MS
            inputs += ["-protocol_whitelist", "file", "-f", "f32le", "-ar", str(rate), "-ac", "1"]
            inputs += ["-i", f"file:{envelope_path}"]
            graph += f"[a];[1:a]aresample={SAMPLE_RATE},aformat=sample_fmts=flt:channel_layouts=mono[e];[a][e]amultiply"
    shared = any(step.get("step") == "highpass" and step.get("state") == "done" for step in steps)
    if not shared:
        graph += "," + highpass_filter(HIGHPASS_HZ)
    first = _run(*inputs, "-filter_complex", f"{graph},{_loudnorm()}", "-f", "null", "-", timeout=timeout)
    if first.returncode != 0:
        msg = f"rendition, first pass: {_tail(first.stderr)}"
        raise RenditionError(msg)
    loudness = _finite(_loudnorm_stats(first.stderr)["input_i"])
    # A silent file has no loudness to bring anywhere: it keeps its level.
    gain_db = 0.0 if loudness is None else TARGET_LUFS - loudness
    _encode(inputs, graph, gain_db, target, timeout=timeout)
    out = measure(target, timeout=timeout)
    # The limiter takes loudness from the peaks it holds down: one more encode gives it back.
    if loudness is not None and math.isfinite(out["lufs"]) and abs(out["lufs"] - TARGET_LUFS) > LOUDNESS_TOLERANCE_LU:
        gain_db += TARGET_LUFS - out["lufs"]
        _encode(inputs, graph, gain_db, target, timeout=timeout)
        out = measure(target, timeout=timeout)
    return {
        "ms": round((time.monotonic() - started) * 1000),
        "duration_ms": out["duration_ms"],
        "lufs": round(out["lufs"], 1),
        "true_peak_db": round(out["true_peak_db"], 1),
        "bitrate_kbps": BITRATE_KBPS,
        "turns": len(plan.turns),
        "gained_turns": plan.gained_turns,
        "max_gain_db": round(plan.max_gain_db, 1),
        "split": split,
        "highpass": "shared" if shared else "added",
    }
