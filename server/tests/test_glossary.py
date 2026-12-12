"""Proper-noun correction (`glossary.py`): folding, candidates, scoring and the rewrite of a segment.

Every term and sentence here is invented: no production recording, transcript or account vocabulary.
"""

from __future__ import annotations

from typing import Any

import pytest

from eclume_server.glossary import (
    CORRECTION_THRESHOLD,
    candidate_runs,
    correct_segment,
    correction_terms,
    find_matches,
    fold,
    lowercase_words,
    split_token,
)


def _rewrites(
    sentence: str, *terms: str, common: set[str] | None = None, threshold: float = CORRECTION_THRESHOLD
) -> list[tuple[str, str]]:
    tokens = sentence.split()
    matches = find_matches(tokens, correction_terms(terms), common or set(), threshold)
    return [(" ".join(tokens[m.start : m.end]), m.term.text) for m in matches]


def test_fold_drops_accents_and_case_and_collapses_whitespace():
    assert fold("  Ébrinor   DA  Quelmíra ") == "ebrinor da quelmira"
    assert fold("ÇÃO") == "cao"


def test_terms_keep_the_order_and_drop_repeats_and_blanks():
    terms = correction_terms(["Zorvanta", " ", "zorvanta"], ["Velkora  Brint", "ZORVANTA"])
    assert [(term.text, term.words) for term in terms] == [("Zorvanta", 1), ("Velkora Brint", 2)]


def test_split_token_keeps_the_punctuation_apart():
    assert split_token("(Zorvanta),") == ("(", "Zorvanta", "),")
    assert split_token("Zorvanta") == ("", "Zorvanta", "")


def test_runs_take_capitalized_words_with_inner_particles_and_stop_at_punctuation():
    tokens = ["e", "a", "Quelmira", "de", "Tusk", "falou", "com", "Ana,", "Bia", "e", "Caio", "de", "(Davi)", "hoje"]
    assert [[tokens[i] for i in run] for run in candidate_runs(tokens)] == [
        ["Quelmira", "de", "Tusk"],
        ["Ana,"],
        ["Bia", "e", "Caio"],
        ["(Davi)"],
    ]


def test_lowercase_words_are_folded():
    assert lowercase_words(["Ontem a Ponte caiu.", "a PONTE nova é"]) == {"a", "caiu", "nova", "e"}


def test_a_misspelled_term_is_rewritten():
    assert _rewrites("ontem fomos a Zorvanda com a equipe", "Zorvanta") == [("Zorvanda", "Zorvanta")]


def test_accent_and_case_differences_alone_are_not_rewritten():
    assert _rewrites("visitamos Ebrinor ontem", "Ébrinor") == []
    assert _rewrites("visitamos ZORVANTA ontem", "Zorvanta") == []


def test_a_lowercase_word_is_never_a_candidate():
    assert _rewrites("ontem fomos a zorvanda", "Zorvanta") == []


def test_a_multi_word_term_matches_a_multi_word_span():
    assert _rewrites("falei com Quelmira Tosk na reunião", "Quelmira Tusk") == [("Quelmira Tosk", "Quelmira Tusk")]


def test_a_multi_word_term_matches_a_span_of_another_length():
    assert _rewrites("falei com Quelmiratusk ontem", "Quelmira Tusk", "Brelna Oskvar") == [
        ("Quelmiratusk", "Quelmira Tusk")
    ]
    assert _rewrites("o projeto Zor Vanta começou", "Zorvanta", "Brelna Oskvar") == [("Zor Vanta", "Zorvanta")]


def test_below_the_threshold_nothing_is_rewritten():
    assert _rewrites("ontem fomos a Zarvenda", "Zorvanta") == []
    assert _rewrites("ontem fomos a Zarvenda", "Zorvanta", threshold=0.6) == [("Zarvenda", "Zorvanta")]


def test_short_words_are_never_rewritten():
    # "Bio" is close to "Bia" but folds to fewer than 4 characters.
    assert _rewrites("falei com Bio ontem", "Bia") == []


def test_a_word_the_transcript_writes_in_lowercase_is_a_common_word():
    common = lowercase_words(["a ponte nova caiu"])
    assert _rewrites("Ponte caiu", "Ponti", common=common) == []
    assert _rewrites("Ponte caiu", "Ponti") == [("Ponte", "Ponti")]


def test_a_tie_between_two_terms_rewrites_nothing():
    assert _rewrites("ontem fomos a Zorvanda", "Zorvanta", "Zorvande") == []


@pytest.mark.parametrize("punctuated", ["Zorvanda,", "(Zorvanda)", "Zorvanda."])
def test_punctuation_does_not_hide_a_candidate(punctuated: str):
    assert _rewrites(f"ontem fomos a {punctuated} cedo", "Zorvanta") == [(punctuated, "Zorvanta")]


def test_overlaps_resolve_longest_window_first():
    matches = _rewrites("o Velkora Brinte chegou", "Velkora Brint", "Brinta")
    assert matches == [("Velkora Brinte", "Velkora Brint")]


def test_an_exact_term_stays_and_its_neighbour_is_still_corrected():
    assert _rewrites("Zorvanta e Quelmyra", "Zorvanta", "Quelmira") == [("Quelmyra", "Quelmira")]


def test_no_terms_no_matches():
    assert _rewrites("ontem fomos a Zorvanda") == []


def _words(sentence: str) -> list[dict[str, Any]]:
    return [
        {"text": token, "start_ms": 100 * i, "end_ms": 100 * i + 90, "confidence": round(0.9 - i / 100, 2)}
        for i, token in enumerate(sentence.split())
    ]


def _correct(
    text: str, words: list[dict[str, Any]] | None, *terms: str
) -> tuple[str, list[dict[str, Any]], int] | None:
    return correct_segment(text, words, correction_terms(terms), set())


def test_equal_word_counts_swap_each_text_and_keep_the_timing():
    words = _words("falei com Quelmira Tosk hoje")
    text, fixed, corrected = _correct("falei com Quelmira Tosk hoje", words, "Quelmira Tusk")
    assert (text, corrected) == ("falei com Quelmira Tusk hoje", 1)
    assert fixed[2] == words[2]
    assert fixed[3] == {**words[3], "text": "Tusk", "original": "Tosk"}
    assert [w["text"] for w in fixed] == ["falei", "com", "Quelmira", "Tusk", "hoje"]


def test_unequal_word_counts_merge_into_one_entry():
    words = _words("o projeto Zor Vanta começou")
    text, fixed, _ = _correct("o projeto Zor Vanta começou", words, "Zorvanta", "Brelna Oskvar")
    assert text == "o projeto Zorvanta começou"
    assert fixed[2] == {
        "text": "Zorvanta",
        "start_ms": words[2]["start_ms"],
        "end_ms": words[3]["end_ms"],
        "confidence": min(words[2]["confidence"], words[3]["confidence"]),
        "original": "Zor Vanta",
    }
    assert [w["text"] for w in fixed] == ["o", "projeto", "Zorvanta", "começou"]


def test_a_split_term_becomes_one_entry_per_word_only_when_counts_match():
    words = _words("falei com Quelmiratusk ontem")
    text, fixed, _ = _correct("falei com Quelmiratusk ontem", words, "Quelmira Tusk")
    assert text == "falei com Quelmira Tusk ontem"
    assert fixed[2]["text"] == "Quelmira Tusk"
    assert fixed[2]["original"] == "Quelmiratusk"
    assert len(fixed) == len(words)


def test_punctuation_around_the_span_survives():
    sentence = "fomos a (Zor Vanta), cedo"
    text, fixed, _ = _correct(sentence, _words(sentence), "Zorvanta", "Brelna Oskvar")
    assert text == "fomos a (Zorvanta), cedo"
    assert fixed[2]["text"] == "(Zorvanta),"
    assert fixed[2]["original"] == "(Zor Vanta),"


def test_a_confidence_absent_on_every_word_stays_absent():
    words = [{"text": "Zor", "start_ms": 0, "end_ms": 90}, {"text": "Vanta", "start_ms": 100, "end_ms": None}]
    _, fixed, _ = _correct("Zor Vanta", words, "Zorvanta", "Brelna Oskvar")
    assert fixed == [{"text": "Zorvanta", "start_ms": 0, "end_ms": None, "original": "Zor Vanta"}]


def test_several_spans_in_one_segment_follow_the_text_forward():
    sentence = "Zorvanda e Quelmyra, depois Zorvanda"
    text, fixed, corrected = _correct(sentence, _words(sentence), "Zorvanta", "Quelmira")
    assert text == "Zorvanta e Quelmira, depois Zorvanta"
    assert corrected == 3
    assert [w.get("original") for w in fixed] == ["Zorvanda", None, "Quelmyra,", None, "Zorvanda"]


def test_a_span_not_found_in_the_text_is_skipped_whole():
    # The text drifted from the words (a different spacing): neither is partly rewritten.
    words = _words("fomos a Zor Vanta cedo")
    assert _correct("fomos a Zor  Vanta cedo", words, "Zorvanta", "Brelna Oskvar") is None


def test_a_span_is_matched_as_whole_words_in_the_text():
    words = _words("Zorvanda cedo")
    text, _, _ = _correct("AZorvanda e Zorvanda cedo", words, "Zorvanta")
    assert text == "AZorvanda e Zorvanta cedo"


@pytest.mark.parametrize("words", [None, []], ids=["edited", "untimed"])
def test_a_segment_without_words_is_never_rewritten(words: list[dict[str, Any]] | None):
    assert _correct("ontem fomos a Zorvanda", words, "Zorvanta") is None


def test_nothing_to_rewrite_returns_none_and_a_rerun_is_idempotent():
    sentence = "ontem fomos a Zorvanda"
    text, fixed, _ = _correct(sentence, _words(sentence), "Zorvanta")
    assert _correct(text, fixed, "Zorvanta") is None


def test_a_term_already_written_keeps_its_words_and_a_second_pass_changes_nothing():
    terms = correction_terms(["Quelmira Tusk"])
    sentence = "A Quelmyra Tusk falou."
    words = _words(sentence)
    first = correct_segment(sentence, words, terms, set())
    assert first is not None
    assert first[0] == "A Quelmira Tusk falou."
    # Run again over its own output: "Quelmira" alone scores near the full name, yet sits inside it.
    assert correct_segment(first[0], first[1], terms, set()) is None


def test_part_of_a_name_alone_is_never_expanded_to_the_whole_name():
    terms = correction_terms(["Quelmira Tusk"])
    sentence = "Falei com a Quelmira ontem."
    assert correct_segment(sentence, _words(sentence), terms, set()) is None
