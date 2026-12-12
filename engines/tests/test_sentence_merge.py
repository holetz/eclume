"""The sentence merge over fragments shaped like the failure of holetz/eclume#494.

The fixtures model the reported pattern with invented text (no recording is stored): one sentence
decoded as several short segments, each starting with a capital letter.
"""

from __future__ import annotations

from eclume_engines.sentence_merge import MAX_JOIN_GAP_S, MAX_SEGMENT_S, merge_fragments


def seg(start: float, end: float, text: str) -> dict:
    return {"start": start, "end": end, "text": text}


def test_fragments_of_one_sentence_become_one_segment_with_the_same_words():
    segments = [
        seg(0.0, 2.0, " Eu acho que a gente"),
        seg(2.1, 4.0, " Precisa revisar"),
        seg(4.1, 6.0, " O orçamento ainda hoje."),
        seg(6.5, 8.0, " Combinado."),
    ]

    assert merge_fragments(segments) == [
        seg(0.0, 6.0, " Eu acho que a gente Precisa revisar O orçamento ainda hoje."),
        seg(6.5, 8.0, " Combinado."),
    ]


def test_every_sentence_end_closes_the_segment():
    for mark in (".", "?", "!", "…"):
        segments = [seg(0.0, 2.0, f" Primeira{mark}"), seg(2.1, 4.0, " Segunda")]

        assert merge_fragments(segments) == segments


def test_a_silence_of_the_gap_or_more_keeps_the_segments_apart():
    segments = [seg(0.0, 2.0, " Primeira parte,"), seg(2.0 + MAX_JOIN_GAP_S, 5.0, " segunda parte.")]

    assert merge_fragments(segments) == segments


def test_a_silence_just_under_the_gap_joins():
    segments = [seg(0.0, 2.0, " Primeira parte,"), seg(3.4, 5.0, " segunda parte.")]

    assert merge_fragments(segments) == [seg(0.0, 5.0, " Primeira parte, segunda parte.")]


def test_the_joined_span_never_passes_the_ceiling():
    segments = [seg(0.0, 20.0, " Sem pontuação"), seg(20.0, 29.0, " ainda sem"), seg(29.0, 31.0, " mais")]

    merged = merge_fragments(segments)

    assert merged == [seg(0.0, 29.0, " Sem pontuação ainda sem"), seg(29.0, 31.0, " mais")]
    assert all(s["end"] - s["start"] <= MAX_SEGMENT_S for s in merged)


def test_a_blank_segment_is_passed_through_and_never_absorbed():
    segments = [seg(0.0, 2.0, " Sem ponto"), seg(2.0, 3.0, " "), seg(3.0, 5.0, " Depois.")]

    assert merge_fragments(segments) == segments


def test_a_complete_transcript_is_unchanged_and_the_input_is_not_mutated():
    segments = [seg(0.0, 3.0, " Bom dia."), seg(3.0, 6.0, " Tudo bem?")]
    before = [dict(s) for s in segments]

    assert merge_fragments(segments) == before
    assert segments == before


def test_no_segments_give_none():
    assert merge_fragments([]) == []
