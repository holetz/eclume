"""Robustness metrics over the engine's segments: repetition loops and mixed-speaker segments.

Both are pure functions of the segments and their words, so a later stage that rewrites segments
is measured by running it first and passing the result here.

- A loop is a maximal run where a phrase of 1 to 8 words (normalized by `wer.normalize`) repeats
  4 or more times back to back. Runs are counted across segment boundaries, once each.
- A mixed-speaker segment holds words labelled with more than one speaker. The metric is `None`
  when diarization did not run (no word and no segment carries a speaker).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from eclume_worker.wer import normalize

if TYPE_CHECKING:
    from collections.abc import Sequence

    from eclume_engines import Segment

MIN_REPEATS = 4
MAX_PHRASE_WORDS = 8


@dataclass(frozen=True)
class LoopRun:
    """A maximal run of one phrase repeated back to back."""

    phrase_words: int
    repeats: int

    @property
    def words(self) -> int:
        """Words the run holds."""
        return self.phrase_words * self.repeats


def _tokens(segments: Sequence[Segment]) -> list[str]:
    """Normalized words of every segment in order; a segment without words contributes its text."""
    tokens: list[str] = []
    for segment in segments:
        if segment.words:
            for word in segment.words:
                tokens.extend(normalize(word.text).split())
        else:
            tokens.extend(normalize(segment.text).split())
    return tokens


def _repeats(tokens: Sequence[str], start: int, size: int) -> int:
    """How many times `tokens[start:start + size]` repeats back to back from `start`."""
    phrase = tokens[start : start + size]
    count = 1
    while tokens[start + count * size : start + (count + 1) * size] == phrase:
        count += 1
    return count


def loop_runs(segments: Sequence[Segment]) -> list[LoopRun]:
    """Maximal loop runs, scanning left to right; the longest run (then the shortest phrase) wins at a position."""
    tokens = _tokens(segments)
    runs: list[LoopRun] = []
    index = 0
    while index < len(tokens):
        best: LoopRun | None = None
        for size in range(1, MAX_PHRASE_WORDS + 1):
            if index + size * MIN_REPEATS > len(tokens):
                break
            repeats = _repeats(tokens, index, size)
            if repeats >= MIN_REPEATS and (best is None or size * repeats > best.words):
                best = LoopRun(size, repeats)
        if best is None:
            index += 1
        else:
            runs.append(best)
            index += best.words
    return runs


def loops_report(segments: Sequence[Segment]) -> dict[str, Any]:
    """The `loops` count and the words held by the runs."""
    runs = loop_runs(segments)
    return {
        "count": len(runs),
        "words": sum(run.words for run in runs),
        "runs": [{"phrase_words": run.phrase_words, "repeats": run.repeats, "words": run.words} for run in runs],
    }


def mixed_speaker_report(segments: Sequence[Segment]) -> dict[str, Any]:
    """Segments whose words carry more than one speaker; both values `None` without diarization."""
    diarized = any(s.speaker is not None or any(w.speaker is not None for w in s.words) for s in segments)
    if not diarized:
        return {"segments": None, "share": None}
    mixed = sum(1 for s in segments if len({w.speaker for w in s.words if w.speaker is not None}) > 1)
    return {"segments": mixed, "share": round(mixed / len(segments), 4) if segments else 0.0}
