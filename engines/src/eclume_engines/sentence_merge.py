"""Joins the sequential decoder's fragments back into sentence-sized segments (holetz/eclume#494).

faster-whisper's sequential mode ends a segment at every timestamp token it emits, so one sentence
can come out as several short segments, each starting with a capital letter. The batched pipeline
cuts by VAD chunk and does not. This module is pure: it reads the decoded segments (`start`, `end`,
`text`) and returns them with the unfinished ones joined to the next, before alignment, so the
words, their times and their per-word speaker stay what the aligner and diarization produce.

A segment absorbs the next one while its text does not end a sentence, the silence before the next
one is under `MAX_JOIN_GAP_S`, and the joined span stays within `MAX_SEGMENT_S`. A blank segment is
passed through as it is and never joined.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

MAX_JOIN_GAP_S = 1.5
MAX_SEGMENT_S = 30.0

_SENTENCE_END = (".", "?", "!", "…")


def _joinable(open_: dict[str, Any], following: dict[str, Any]) -> bool:
    open_text, following_text = open_["text"].strip(), following["text"].strip()
    return (
        bool(open_text)
        and bool(following_text)
        and not open_text.endswith(_SENTENCE_END)
        and float(following["start"]) - float(open_["end"]) < MAX_JOIN_GAP_S
        and float(following["end"]) - float(open_["start"]) <= MAX_SEGMENT_S
    )


def merge_fragments(segments: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The segments with every sentence fragment joined to the one that finishes it."""
    merged: list[dict[str, Any]] = []
    for segment in segments:
        if merged and _joinable(merged[-1], segment):
            last = merged[-1]
            merged[-1] = {
                "start": last["start"],
                "end": segment["end"],
                "text": f"{last['text'].rstrip()} {segment['text'].lstrip()}",
            }
        else:
            merged.append(dict(segment))
    return merged
