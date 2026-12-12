"""Uncovered speech, with injected reference intervals."""

from __future__ import annotations

from eclume_engines import Segment, Word
from eclume_worker.coverage import merge, uncovered_speech, word_spans


def _words(*spans: tuple[float, float]) -> list[Segment]:
    words = [Word("x", s, e) for s, e in spans]
    return [Segment(words[0].start or 0.0, words[-1].end or 0.0, "x", None, words)]


def test_merge_joins_overlaps_and_drops_empty_intervals():
    assert merge([(5, 6), (0, 2), (1, 3), (4, 4)]) == [(0, 3), (5, 6)]


def test_fully_covered_speech_has_no_uncovered_stretch():
    result = uncovered_speech([(0, 10)], word_spans(_words((0, 5), (5, 10))))
    assert result["uncovered_speech_s"] == 0.0
    assert result["uncovered_speech_share"] == 0.0
    assert result["uncovered_stretches"] == 0


def test_a_gap_of_two_seconds_or_more_counts_and_a_shorter_one_does_not():
    spans = word_spans(_words((0, 2), (3, 5), (8, 10)))
    result = uncovered_speech([(0, 10)], spans)
    assert result["uncovered_speech_s"] == 3.0
    assert result["uncovered_stretches"] == 1
    assert result["uncovered_speech_share"] == 0.3


def test_leading_and_trailing_stretches_inside_the_reference_count():
    result = uncovered_speech([(0, 10)], word_spans(_words((3, 6))))
    assert result["uncovered_speech_s"] == 7.0
    assert result["uncovered_stretches"] == 2


def test_words_outside_the_reference_do_not_hide_uncovered_speech():
    result = uncovered_speech([(10, 20)], word_spans(_words((0, 5))))
    assert result["uncovered_speech_s"] == 10.0


def test_an_empty_reference_has_a_null_share():
    result = uncovered_speech([], word_spans(_words((0, 1))))
    assert result["uncovered_speech_share"] is None
    assert result["uncovered_speech_s"] == 0.0


def test_a_word_without_times_covers_its_segment():
    segment = Segment(0.0, 10.0, "x", None, [Word("x", None, None)])
    assert uncovered_speech([(0, 10)], word_spans([segment]))["uncovered_speech_s"] == 0.0


def test_a_segment_without_words_covers_itself():
    assert word_spans([Segment(1.0, 4.0, "x")]) == [(1.0, 4.0)]


def test_word_times_go_back_through_the_preprocessing_pieces():
    # Processed 0-5 s is original 0-5 s; processed 5 s onwards is original 25 s onwards (a 20 s cut).
    pieces = [(0, 0), (5000, 25000)]
    spans = word_spans(_words((0, 5), (5, 10)), pieces)
    assert spans == [(0.0, 5.0), (25.0, 30.0)]
    result = uncovered_speech([(0, 5), (25, 30)], spans)
    assert result["uncovered_speech_s"] == 0.0
