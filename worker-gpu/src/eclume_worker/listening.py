"""The listening rendition: the audio the player plays by default, beside the untouched original.

It starts from the shared preprocessing chain's pre-trim output (`PreprocessResult.full_paths`:
high-pass, denoise and loudness normalization, on the original's timeline), so the denoise is paid
once. On top of it, a gain per diarization turn brings each turn's speech level to the loudest
speaker's median level, capped at `MAX_GAIN_DB`, with `RAMP_MS` linear ramps; noise-only turns and
everything outside turns stay at 0 dB. A final loudness normalization and the Opus encode close it.
The timeline is the original's: no trimming, no compaction, so the transcript's marks hold.

The arithmetic here is per 100 ms frame and per 10 ms envelope step, in the stdlib; ffmpeg does the
per-sample work. Contract in docs/standards/api/jobs-transcricao.md.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from eclume_engines import Turn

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
        gain = 0.0 if level is None or target is None else min(target - level, MAX_GAIN_DB)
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
