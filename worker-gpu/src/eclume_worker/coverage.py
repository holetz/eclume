"""Uncovered speech: reference speech stretches that no transcribed word overlaps.

The reference speech intervals never depend on the setting under test: on a set item they are the
manifest's placed clips; on a single audio they come from the Silero VAD bundled with
faster-whisper, run with its defaults on the original input (`silero_intervals`). All times here
are seconds on the original timeline: `to_original_spans` maps engine word times back through the
preprocessing pieces first.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, Any

from eclume_worker.preprocess import SAMPLE_RATE, to_original

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from eclume_engines import Segment

type Interval = tuple[float, float]

MIN_UNCOVERED_S = 2.0
_DECODE_TIMEOUT_S = 3600


def merge(intervals: Sequence[Interval]) -> list[Interval]:
    """Sorted, non-overlapping union of the intervals; empty or inverted ones are dropped."""
    merged: list[Interval] = []
    for start, end in sorted(i for i in intervals if i[1] > i[0]):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def word_spans(segments: Sequence[Segment], pieces: list[tuple[int, int]] | None = None) -> list[Interval]:
    """Seconds each word covers; a word without times covers its segment, a segment without words itself.

    With `pieces` (the preprocessing time map), times go back to the original timeline.
    """

    def back(start: float, end: float) -> Interval:
        if pieces is None:
            return start, end
        # The end is mapped from its last millisecond, so an end on a cut belongs to the piece before it.
        last = max(round(end * 1000) - 1, round(start * 1000))
        return to_original(pieces, round(start * 1000)) / 1000, (to_original(pieces, last) + 1) / 1000

    spans: list[Interval] = []
    for segment in segments:
        whole = back(segment.start, segment.end)
        if not segment.words:
            spans.append(whole)
            continue
        for word in segment.words:
            if word.start is None or word.end is None:
                spans.append(whole)
            else:
                spans.append(back(word.start, word.end))
    return spans


def uncovered_speech(
    reference: Sequence[Interval], spans: Sequence[Interval], min_s: float = MIN_UNCOVERED_S
) -> dict[str, Any]:
    """Maximal stretches of `min_s` or more inside `reference` that no span overlaps."""
    covered = merge(spans)
    speech = merge(reference)
    total = sum(end - start for start, end in speech)
    uncovered = 0.0
    stretches = 0
    for start, end in speech:
        cursor = start
        for span_start, span_end in covered:
            if span_end <= cursor:
                continue
            if span_start >= end:
                break
            gap = min(span_start, end) - cursor
            if gap >= min_s:
                uncovered += gap
                stretches += 1
            cursor = max(cursor, span_end)
        if end - cursor >= min_s:
            uncovered += end - cursor
            stretches += 1
    return {
        "reference_speech_s": round(total, 2),
        "uncovered_speech_s": round(uncovered, 2),
        "uncovered_speech_share": round(uncovered / total, 4) if total else None,
        "uncovered_stretches": stretches,
    }


def silero_intervals(audio: Path) -> list[Interval]:
    """Reference speech of an audio: faster-whisper's Silero VAD with its default options.

    The input is decoded with ffmpeg rather than `faster_whisper.audio.decode_audio`: the PyAV in the
    GPU image rejects the `metadata_errors` argument that function passes to `av.open`.
    """
    import numpy as np  # noqa: PLC0415 — heavy and optional: only the bench needs it
    from faster_whisper.vad import get_speech_timestamps  # noqa: PLC0415

    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(audio)]
    command += ["-f", "s16le", "-ac", "1", "-ar", str(SAMPLE_RATE), "pipe:1"]
    raw = subprocess.run(command, capture_output=True, check=True, timeout=_DECODE_TIMEOUT_S).stdout  # noqa: S603
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    return [(chunk["start"] / SAMPLE_RATE, chunk["end"] / SAMPLE_RATE) for chunk in get_speech_timestamps(samples)]
