"""Proper-noun correction (`glossary.py`): folding, candidates, scoring and the rewrite of a segment.

Every term and sentence here is invented: no production recording, transcript or account vocabulary.
"""

from __future__ import annotations

import pytest

from eclume_server.glossary import (
    CORRECTION_THRESHOLD,
    candidate_runs,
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
    assert _rewrites("falei com Quelmiratusk ontem", "Quelmira Tusk", "Bia Souza") == [
        ("Quelmiratusk", "Quelmira Tusk")
    ]
    assert _rewrites("o projeto Zor Vanta começou", "Zorvanta", "Bia Souza") == [("Zor Vanta", "Zorvanta")]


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
