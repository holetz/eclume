"""The arithmetic of meeting tracks: which recording, what delay, which name and where to split.

No database here: times are milliseconds and spans are `(start, end)` pairs. Rules in
docs/standards/code/server-nucleo.md `§Meeting tracks`.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from itertools import accumulate
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Hashable, Mapping, Sequence

type Span = tuple[int, int]

# How far apart the clocks of the call page and of the recorder may be.
TOLERANCE_MS = 120_000
# A second recording sharing this much of the best one's time makes the match ambiguous.
AMBIGUOUS = 0.8
# A name wins a speaker with this much speech in common, and this part of the speaker's speech in the call.
MIN_SHARED_MS = 5_000
MIN_SHARE = 0.5
_COARSE_STEP = 2_000
_FINE_STEP = 250
# The coarse and the fine search look at this many turns at most.
_COARSE_TURNS = 400
_FINE_TURNS = 4_000
# Names looked at, the ones that talk most: no real call has more, and the work grows with them.
MAX_NAMES = 100
# Delays scoring this close to the best are as good; the smallest wins.
_GOOD_ENOUGH = 0.995


def merged(spans: Sequence[Span]) -> list[Span]:
    """The union of the spans, sorted."""
    result: list[Span] = []
    for start, end in sorted(spans):
        if result and start <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        elif end > start:
            result.append((start, end))
    return result


class Coverage:
    """How much of a stretch a set of spans covers, in logarithmic time."""

    def __init__(self, spans: Sequence[Span]) -> None:
        """Index the union of `spans`."""
        self.spans = merged(spans)
        self.starts = [start for start, _ in self.spans]
        self.before = list(accumulate((end - start for start, end in self.spans), initial=0))

    def _until(self, instant: int) -> int:
        index = bisect_right(self.starts, instant)
        if not index:
            return 0
        start, end = self.spans[index - 1]
        return self.before[index - 1] + min(instant, end) - start

    def within(self, start: int, end: int) -> int:
        """Covered time inside `[start, end)`."""
        return max(0, self._until(end) - self._until(start))


def _shared(a: Span, b: Span) -> int:
    return max(0, min(a[1], b[1]) - max(a[0], b[0]))


def match_recording[K: Hashable](track: Span, recordings: Mapping[K, Span]) -> K | None:
    """The recording of the track's call, or `None` when there is none or two are as likely.

    A recording qualifies when, widened by the clock tolerance, it shares at least half of the shorter
    interval. The time shared without the widening ranks them, unless nothing overlaps without it.
    """
    qualified: dict[K, tuple[int, int]] = {}
    for key, (start, end) in recordings.items():
        widened = _shared(track, (start - TOLERANCE_MS, end + TOLERANCE_MS))
        shorter = min(track[1] - track[0], end - start)
        if widened and widened * 2 >= shorter:
            qualified[key] = (_shared(track, (start, end)), widened)
    if not qualified:
        return None
    measure = 0 if any(exact for exact, _ in qualified.values()) else 1
    ranked = sorted(qualified, key=lambda key: -qualified[key][measure])
    best = qualified[ranked[0]][measure]
    if len(ranked) > 1 and qualified[ranked[1]][measure] >= AMBIGUOUS * best:
        return None
    return ranked[0]


@dataclass(frozen=True)
class Turn:
    """A caption turn on the recording's timeline, before the delay is taken off."""

    name: str
    start: int
    end: int


def _talkative(turns: Sequence[Turn]) -> Sequence[Turn]:
    talk: dict[str, int] = {}
    for turn in turns:
        talk[turn.name] = talk.get(turn.name, 0) + turn.end - turn.start
    if len(talk) <= MAX_NAMES:
        return turns
    kept = set(sorted(talk, key=lambda name: -talk[name])[:MAX_NAMES])
    return [turn for turn in turns if turn.name in kept]


def _every(turns: Sequence[Turn], limit: int) -> Sequence[Turn]:
    return turns[:: max(1, -(-len(turns) // limit))]


def estimate_delay(turns: Sequence[Turn], speech: Mapping[str, Sequence[Span]]) -> int:
    """How late the captions are against the audio (captions lag, and clocks differ), in ms.

    The delay that best explains every name by one speaker: the sum, over names, of the time the
    name's turns share with its best speaker.
    """
    turns = _talkative(turns)
    speakers = [Coverage(spans) for spans in speech.values()]
    if not turns or not speakers:
        return 0

    def best(sample: Sequence[Turn], candidates: range) -> int:
        def score(delay: int) -> int:
            totals: dict[str, list[int]] = {}
            for turn in sample:
                row = totals.setdefault(turn.name, [0] * len(speakers))
                for index, speaker in enumerate(speakers):
                    row[index] += speaker.within(turn.start - delay, turn.end - delay)
            return sum(max(row) for row in totals.values())

        scores = {delay: score(delay) for delay in candidates}
        floor = max(scores.values()) * _GOOD_ENOUGH
        return min((delay for delay, value in scores.items() if value >= floor), key=lambda d: (abs(d), -d))

    rough = best(_every(turns, _COARSE_TURNS), range(-TOLERANCE_MS, TOLERANCE_MS + 1, _COARSE_STEP))
    return best(_every(turns, _FINE_TURNS), range(rough - _COARSE_STEP, rough + _COARSE_STEP + 1, _FINE_STEP))


@dataclass(frozen=True)
class Winner:
    """The name that best covers a speaker's speech."""

    name: str
    share: float


def name_speakers(
    turns: Sequence[Turn], speech: Mapping[str, Sequence[Span]], window: Span, delay: int
) -> dict[str, Winner]:
    """For each speaker, the name whose turns cover most of its speech inside `window`, above the minimum."""
    by_name: dict[str, list[Span]] = {}
    for turn in _talkative(turns):
        by_name.setdefault(turn.name, []).append((turn.start - delay, turn.end - delay))
    names = {name: Coverage(spans) for name, spans in by_name.items()}
    result: dict[str, Winner] = {}
    for speaker, spans in speech.items():
        own = Coverage(spans)
        spoken = own.within(window[0] - delay, window[1] - delay)
        if spoken < MIN_SHARED_MS or not names:
            continue
        shared = {name: sum(covered.within(start, end) for start, end in own.spans) for name, covered in names.items()}
        name = max(shared, key=lambda n: (shared[n], n))
        share = min(1.0, shared[name] / spoken)
        if shared[name] >= MIN_SHARED_MS and share >= MIN_SHARE:
            result[speaker] = Winner(name, round(share, 4))
    return result


def split_points(tracks: Sequence[tuple[Span, int]], duration: int, min_part: int) -> list[int | None]:
    """For tracks in order of start (`(interval on the recording, delay)`), where each later call begins.

    The middle of the gap after the previous track; `None` for the first, for tracks that overlap and
    when one of the parts would be shorter than `min_part`.
    """
    result: list[int | None] = []
    previous: Span | None = None
    for (start, end), delay in tracks:
        span = (start - delay, end - delay)
        point = None
        if previous is not None:
            shorter = min(previous[1] - previous[0], span[1] - span[0])
            if span[0] >= previous[1] - min(TOLERANCE_MS, shorter // 2):
                point = (previous[1] + span[0]) // 2
                if point < min_part or duration - point < min_part:
                    point = None
        result.append(point)
        previous = span
    return result
