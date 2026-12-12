"""The hint guard over segments shaped like the failure of holetz/eclume#492.

The fixtures model the reported pattern with invented names (no recording is stored): a hint name
followed by its surname repeated 3 to 6 times, then 25 to 29 s with no word; and a chunk cut
mid-sentence before a 14 to 29 s hole.
"""

from __future__ import annotations

from eclume_engines.hint_guard import MIN_GAP_S, Window, hint_words, redecode_windows, splice

VOCABULARY = ("Zorvane Kelitra", "Anselmo Quirino")


def seg(start: float, end: float, text: str) -> dict:
    return {"start": start, "end": end, "text": text}


def test_a_hint_name_with_its_surname_repeated_is_a_hallucination_and_its_gap_a_window():
    segments = [
        seg(0.0, 8.0, " A reunião começou agora."),
        seg(8.0, 11.0, " Zorvane Kelitra Kelitra Kelitra Kelitra"),
        seg(40.0, 45.0, " Então vamos ao próximo ponto."),
    ]

    assert redecode_windows(segments, VOCABULARY, audio_end=60.0) == [Window(8.0, 40.0, (1,))]


def test_a_repetition_of_three_is_enough_and_six_too():
    for repeats in (3, 6):
        text = "Quirino " * repeats
        segments = [seg(0.0, 4.0, text), seg(30.0, 32.0, " Certo.")]

        assert redecode_windows(segments, VOCABULARY, audio_end=40.0) == [Window(0.0, 30.0, (0,))]


def test_a_repeated_word_that_is_not_a_hint_is_left_alone():
    segments = [seg(0.0, 5.0, " Não, não, não, não pode ser."), seg(5.0, 9.0, " Pode sim.")]

    assert redecode_windows(segments, VOCABULARY, audio_end=9.0) == []


def test_a_hint_name_said_once_or_twice_is_left_alone():
    segments = [seg(0.0, 5.0, " Zorvane Kelitra falou, Kelitra concordou."), seg(5.0, 9.0, " Anselmo Anselmo.")]

    assert redecode_windows(segments, VOCABULARY, audio_end=9.0) == []


def test_a_chunk_cut_mid_sentence_before_a_long_gap_gives_the_gap_as_a_window():
    segments = [
        seg(0.0, 6.0, " Eu queria falar sobre o orçamento e"),
        seg(6.0 + MIN_GAP_S, 30.0, " Isso é tudo."),
    ]

    assert redecode_windows(segments, VOCABULARY, audio_end=30.0) == [Window(6.0, 16.0)]


def test_a_finished_sentence_before_a_long_gap_is_a_real_pause():
    segments = [seg(0.0, 6.0, " Terminei o que tinha a dizer."), seg(40.0, 45.0, " Voltei.")]

    assert redecode_windows(segments, VOCABULARY, audio_end=45.0) == []


def test_a_short_gap_after_an_unfinished_sentence_is_left_alone():
    segments = [seg(0.0, 6.0, " Eu queria falar sobre o"), seg(9.0, 12.0, " orçamento.")]

    assert redecode_windows(segments, VOCABULARY, audio_end=12.0) == []


def test_a_blank_segment_is_not_a_truncated_sentence():
    segments = [seg(0.0, 6.0, " Fim da fala."), seg(6.0, 8.0, "  "), seg(40.0, 41.0, " Voltei.")]

    assert redecode_windows(segments, VOCABULARY, audio_end=41.0) == []


def test_the_last_segment_counts_the_gap_to_the_end_of_the_audio():
    segments = [seg(0.0, 6.0, " Eu queria falar sobre o")]

    assert redecode_windows(segments, VOCABULARY, audio_end=60.0) == [Window(6.0, 60.0)]


def test_without_vocabulary_nothing_is_flagged():
    segments = [seg(0.0, 4.0, " Zorvane Kelitra Kelitra Kelitra"), seg(40.0, 41.0, " Certo")]

    assert redecode_windows(segments, (), audio_end=45.0) == []


def test_overlapping_windows_merge_into_one():
    segments = [
        seg(0.0, 4.0, " Começo da frase e"),  # unfinished, gap of 10 s to the next
        seg(14.0, 17.0, " Kelitra Kelitra Kelitra"),
        seg(50.0, 52.0, " Fim."),
    ]

    assert redecode_windows(segments, VOCABULARY, audio_end=52.0) == [Window(4.0, 50.0, (1,))]


def test_splice_drops_the_hallucinated_segments_and_orders_the_new_ones():
    segments = [seg(0.0, 8.0, " Antes."), seg(8.0, 11.0, " Kelitra Kelitra Kelitra"), seg(40.0, 45.0, " Depois.")]
    windows = [Window(8.0, 40.0, (1,))]
    redecoded = [seg(9.0, 14.0, " O Zorvane disse isso."), seg(20.0, 30.0, " E eu concordei.")]

    assert [s["text"] for s in splice(segments, windows, redecoded)] == [
        " Antes.",
        " O Zorvane disse isso.",
        " E eu concordei.",
        " Depois.",
    ]


def test_hint_words_are_normalized():
    assert hint_words(("Zorvane Kelitra", "ÂNSELMO")) == {"zorvane", "kelitra", "ânselmo"}
