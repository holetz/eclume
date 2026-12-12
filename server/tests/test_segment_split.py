"""The pure partition of a segment split (`transcripts.split_parts`), on synthetic segments."""

from __future__ import annotations

from typing import Any

import pytest

from eclume_server.transcripts import SegmentSplitError, split_parts


def _word(text: str, start: int | None, end: int | None, confidence: float | None = None) -> dict[str, Any]:
    word: dict[str, Any] = {"text": text, "start_ms": start, "end_ms": end}
    if confidence is not None:
        word["confidence"] = confidence
    return word


def _segment(words: list[dict[str, Any]] | None, confidence: float | None = 0.5) -> dict[str, Any]:
    return {"start_ms": 1000, "end_ms": 5000, "text": "x", "confidence": confidence, "words": words}


WORDS = [
    _word("alpha", 1100, 1500, 0.9),
    _word("beta", 1600, 2000, 0.7),
    _word("gamma", 3000, 3500, 0.8),
    _word("delta", 3600, 4800, 0.6),
]


def test_split_partitions_words_text_and_inner_times():
    first, second = split_parts(_segment(WORDS), 2)
    assert first == {
        "text": "alpha beta",
        "start_ms": 1000,
        "end_ms": 2000,
        "words": WORDS[:2],
        "confidence": pytest.approx(0.8),
    }
    assert second == {
        "text": "gamma delta",
        "start_ms": 3000,
        "end_ms": 5000,
        "words": WORDS[2:],
        "confidence": pytest.approx(0.7),
    }


@pytest.mark.parametrize(
    ("at_word", "first_text", "second_text"), [(1, "alpha", "beta gamma delta"), (3, "alpha beta gamma", "delta")]
)
def test_split_at_the_first_and_last_boundary(at_word: int, first_text: str, second_text: str):
    first, second = split_parts(_segment(WORDS), at_word)
    assert (first["text"], second["text"]) == (first_text, second_text)
    assert first["start_ms"] == 1000
    assert second["end_ms"] == 5000
    assert first["words"] + second["words"] == WORDS


def test_words_without_times_do_not_count_toward_a_boundary():
    words = [_word("one", 1100, 1400), _word("2", None, None), _word("three", None, None), _word("four", 4000, 4500)]
    first, second = split_parts(_segment(words), 2)
    assert (first["end_ms"], second["start_ms"]) == (1400, 4000)
    assert first["text"] == "one 2"
    assert second["text"] == "three four"


def test_confidence_falls_back_to_the_segments():
    words = [_word("one", 1100, 1400), _word("two", 2000, 2400, 0.4)]
    first, second = split_parts(_segment(words, confidence=0.55), 1)
    assert first["confidence"] == 0.55
    assert second["confidence"] == 0.4
    assert split_parts(_segment(words, confidence=None), 1)[0]["confidence"] is None


def test_word_fields_are_kept():
    words = [_word("one", 1100, 1400), {**_word("Nemora", 2000, 2400), "original": "nemo ra"}]
    assert split_parts(_segment(words), 1)[1]["words"] == [words[1]]


@pytest.mark.parametrize("at_word", [0, 4, -1, 9])
def test_out_of_range_index_is_refused(at_word: int):
    with pytest.raises(SegmentSplitError, match="between 1 and 3"):
        split_parts(_segment(WORDS), at_word)


@pytest.mark.parametrize("words", [None, []])
def test_segment_without_words_is_refused(words: list[dict[str, Any]] | None):
    with pytest.raises(SegmentSplitError, match="no words"):
        split_parts(_segment(words), 1)


def test_side_without_a_timed_word_is_refused():
    words = [_word("one", 1100, 1400), _word("2", None, None), _word("3", None, 2000)]
    with pytest.raises(SegmentSplitError, match="word with times"):
        split_parts(_segment(words), 1)
