"""Bounds the audio a segment takes to the aligner (holetz/eclume#753).

wav2vec2 reads a segment whole and its attention grows with the square of the duration. The
sequential decoder hears the audio without its silences and then restores the original times, so a
segment that crosses a long pause comes out far longer than the speech in it. This module is pure:
from the speech spans inside such a segment it says which samples to join, and it takes the times
the aligner measured on the joined audio back to the original one.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

# Above this a segment is aligned on its own speech only: one decoder window, as in `sentence_merge`.
MAX_ALIGN_S = 30.0
# The most joined speech a segment may take to the aligner (~0.5 GiB per attention tensor).
MAX_JOINED_S = 60.0


def is_long(segment: dict[str, Any]) -> bool:
    """Tell whether the segment spans more audio than the aligner takes at once."""
    return float(segment["end"]) - float(segment["start"]) > MAX_ALIGN_S


@dataclass(frozen=True)
class _Span:
    joined: float  # where the span starts in the joined audio (s)
    original: float  # where it starts in the original audio (s)
    duration: float


@dataclass(frozen=True)
class JoinedSpeech:
    """The speech spans of one segment, placed one after the other."""

    spans: tuple[_Span, ...]

    @property
    def duration_s(self) -> float:
        """Length of the joined audio."""
        return sum(span.duration for span in self.spans)

    @property
    def aligns(self) -> bool:
        """Tell whether there is speech, and little enough of it for the aligner."""
        return 0 < self.duration_s <= MAX_JOINED_S

    def _span_at(self, time: float) -> _Span:
        return next((span for span in reversed(self.spans) if span.joined <= time), self.spans[0])

    def _interval(self, start: float, end: float) -> tuple[float, float]:
        """Both ends by the span that holds the middle, so that a word never crosses a removed silence."""
        span = self._span_at((start + end) / 2)
        low, high = span.original, span.original + span.duration
        shift = span.original - span.joined
        return min(max(start + shift, low), high), min(max(end + shift, low), high)

    def restore(self, aligned: dict[str, Any]) -> dict[str, Any]:
        """A segment the aligner returned over the joined audio, with the original times."""
        words = []
        for word in aligned.get("words", []):
            if word.get("start") is None or word.get("end") is None:
                words.append(dict(word))
                continue
            start, end = self._interval(float(word["start"]), float(word["end"]))
            words.append({**word, "start": start, "end": end})
        timed = [word for word in words if word.get("start") is not None and word.get("end") is not None]
        if timed:
            start, end = min(word["start"] for word in timed), max(word["end"] for word in timed)
        else:
            # No word to go by: each end by its own span, the last one when it falls on a seam.
            start = self._interval(float(aligned["start"]), float(aligned["start"]))[0]
            last = max((s for s in self.spans if s.joined < float(aligned["end"])), key=lambda s: s.joined)
            end = min(float(aligned["end"]) - last.joined, last.duration) + last.original
        return {**aligned, "start": start, "end": end, "words": words}


def joined_speech(chunks: Sequence[dict[str, int]], offset: int, sample_rate: int) -> JoinedSpeech:
    """The `{start, end}` sample chunks of a VAD run over the slice that starts at sample `offset`."""
    spans: list[_Span] = []
    joined = 0
    for chunk in chunks:
        length = chunk["end"] - chunk["start"]
        spans.append(_Span(joined / sample_rate, (offset + chunk["start"]) / sample_rate, length / sample_rate))
        joined += length
    return JoinedSpeech(tuple(spans))
