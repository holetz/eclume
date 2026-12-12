"""Guard for the sequential decoder against its own hotwords: an invented name and the speech lost after it.

With the people names as `hotwords`, the decoder can emit a name from the list followed by its
surname repeated a few times, then lose the speech that follows (holetz/eclume#492). A short repeat
sits below the compression-ratio check and below the loop metric of 4 repeats, so the temperature
fallback never fires. This module is pure: it reads the decoded segments and the hint terms and
returns the windows to decode again without the hints.

- A hallucinated segment holds one word repeated `MIN_NAME_REPEATS` or more times back to back
  that is also a word of a hint term (the hint match keeps real stutter out of it). Its window runs
  from the segment's start to the next segment's start.
- A truncated segment does not end a sentence and is followed by `MIN_GAP_S` or more with no
  segment. Its window is that gap.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

MIN_NAME_REPEATS = 3
MIN_GAP_S = 10.0

_SENTENCE_END = (".", "?", "!", "…")
_WORD_RE = re.compile(r"[\w'-]+")


@dataclass(frozen=True)
class Window:
    """Audio span to decode again; `replaces` is the index of the hallucinated segment inside it, if any."""

    start: float
    end: float
    replaces: tuple[int, ...] = ()


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(unicodedata.normalize("NFC", text).casefold())


def hint_words(vocabulary: Sequence[str]) -> frozenset[str]:
    """The normalized words of the hint terms."""
    return frozenset(word for term in vocabulary for word in _words(term))


def _repeats_a_hint(text: str, hints: frozenset[str]) -> bool:
    run, previous = 0, None
    for word in _words(text):
        run = run + 1 if word == previous else 1
        previous = word
        if run >= MIN_NAME_REPEATS and word in hints:
            return True
    return False


def _unfinished(text: str) -> bool:
    """Words that stop short of the end of a sentence; a blank segment says nothing."""
    text = text.strip()
    return bool(text) and not text.endswith(_SENTENCE_END)


def _gap_after(segments: Sequence[dict[str, Any]], index: int, audio_end: float) -> float:
    following = segments[index + 1]["start"] if index + 1 < len(segments) else audio_end
    return float(following) - float(segments[index]["end"])


def redecode_windows(segments: Sequence[dict[str, Any]], vocabulary: Sequence[str], audio_end: float) -> list[Window]:
    """Windows to decode again without hints, in time order and merged where they overlap.

    No vocabulary, no windows: without hints nothing can be a hint hallucination.
    """
    hints = hint_words(vocabulary)
    if not hints:
        return []
    windows: list[Window] = []
    for index, segment in enumerate(segments):
        following = float(segments[index + 1]["start"]) if index + 1 < len(segments) else audio_end
        if _repeats_a_hint(segment["text"], hints):
            windows.append(Window(float(segment["start"]), following, (index,)))
        elif _unfinished(segment["text"]) and _gap_after(segments, index, audio_end) >= MIN_GAP_S:
            windows.append(Window(float(segment["end"]), following))
    return _merge(windows)


def _merge(windows: list[Window]) -> list[Window]:
    merged: list[Window] = []
    for window in windows:
        if merged and window.start <= merged[-1].end:
            last = merged[-1]
            merged[-1] = Window(last.start, max(last.end, window.end), last.replaces + window.replaces)
        else:
            merged.append(window)
    return merged


def splice(
    segments: Sequence[dict[str, Any]], windows: Sequence[Window], redecoded: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The segments without the hallucinated ones, plus the re-decoded ones, in start order."""
    dropped = {index for window in windows for index in window.replaces}
    kept = [segment for index, segment in enumerate(segments) if index not in dropped]
    return sorted([*kept, *redecoded], key=lambda segment: segment["start"])
