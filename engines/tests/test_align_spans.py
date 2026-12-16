"""The speech of a stretched segment, joined for the aligner and mapped back (holetz/eclume#753)."""

from __future__ import annotations

import pytest

from eclume_engines.align_spans import MAX_ALIGN_S, MAX_JOINED_S, is_long, joined_speech

RATE = 16_000


def chunk(start: float, end: float) -> dict[str, int]:
    return {"start": int(start * RATE), "end": int(end * RATE)}


def test_only_a_segment_above_the_limit_is_long():
    assert not is_long({"start": 10.0, "end": 10.0 + MAX_ALIGN_S})
    assert is_long({"start": 10.0, "end": 10.1 + MAX_ALIGN_S})


def test_words_go_back_to_the_speech_they_came_from():
    # A segment at 100 s: 4 s of speech, 106 s of silence, 5 s of speech.
    speech = joined_speech([chunk(0, 4), chunk(110, 115)], 100 * RATE, RATE)
    assert speech.duration_s == 9.0
    assert speech.aligns

    restored = speech.restore(
        {
            "start": 0.5,
            "end": 8.0,
            "text": "antes 2026 depois",
            "words": [
                {"word": "antes", "start": 0.5, "end": 1.5, "score": 0.9},
                {"word": "2026"},
                {"word": "depois", "start": 4.5, "end": 8.0, "score": 0.8},
            ],
        }
    )

    assert restored["words"] == [
        {"word": "antes", "start": 100.5, "end": 101.5, "score": 0.9},
        {"word": "2026"},
        {"word": "depois", "start": 210.5, "end": 214.0, "score": 0.8},
    ]
    assert (restored["start"], restored["end"]) == (100.5, 214.0)
    assert restored["text"] == "antes 2026 depois"


def test_a_word_over_the_seam_stays_on_one_side_of_the_silence():
    speech = joined_speech([chunk(0, 4), chunk(110, 115)], 0, RATE)
    (before, after) = speech.restore(
        {
            "start": 3.5,
            "end": 4.8,
            "words": [{"word": "a", "start": 3.5, "end": 4.2}, {"word": "b", "start": 3.9, "end": 4.8}],
        }
    )["words"]
    assert (before["start"], before["end"]) == (3.5, 4.0)
    assert (after["start"], after["end"]) == (110.0, pytest.approx(110.8))


def test_a_segment_without_timed_words_maps_its_own_ends():
    speech = joined_speech([chunk(2, 4), chunk(50, 53)], 0, RATE)
    restored = speech.restore({"start": 0.0, "end": 5.0, "text": "2026", "words": []})
    assert (restored["start"], restored["end"]) == (2.0, 53.0)
    # An end on the seam belongs to the speech before it, not to the next one.
    assert speech.restore({"start": 0.0, "end": 2.0, "text": "", "words": []})["end"] == 4.0


def test_no_speech_or_too_much_of_it_does_not_align():
    assert not joined_speech([], 0, RATE).aligns
    assert joined_speech([chunk(0, MAX_JOINED_S)], 0, RATE).aligns
    assert not joined_speech([chunk(0, MAX_JOINED_S), chunk(70, 71)], 0, RATE).aligns
