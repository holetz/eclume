"""Proper-noun correction: the agenda type's glossary and the account's people names, applied after ASR.

A capitalized word (or a run of them) in a segment's `words` is rewritten to a vocabulary term when their
accent- and case-folded similarity reaches `CORRECTION_THRESHOLD`; common words, short words and ties are
never rewritten. The decoder never sees the glossary. Contract and decisions in
docs/standards/code/processamento-automatico.md.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

# Provisional: the value measured on the recording that motivated the correction (#473); re-measured on
# the noisy regression set. A candidate is rewritten when its best score reaches it.
CORRECTION_THRESHOLD = 0.75
# A candidate whose folded form is shorter than this is never rewritten: too many short words look alike.
MIN_FOLDED_CHARS = 4
# A lowercase particle ("de", "da", "dos") of up to this many letters may sit inside a run of capitalized words.
MAX_PARTICLE = 3

_EDGES = re.compile(r"^(\W*)(.*?)(\W*)$", re.DOTALL)
_LETTERS = re.compile(r"[^\W\d_]+")


def fold(value: str) -> str:
    """Accent- and case-folded, whitespace collapsed: NFKD with the combining marks dropped, then casefold."""
    decomposed = unicodedata.normalize("NFKD", value)
    bare = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(bare.casefold().split())


@dataclass(frozen=True)
class Term:
    """A vocabulary term, with its folded form and its word count."""

    text: str
    folded: str
    words: int


@dataclass(frozen=True)
class Match:
    """Tokens `[start, end)` of a segment's words to be rewritten to `term`."""

    start: int
    end: int
    term: Term
    score: float


def correction_terms(*sources: Iterable[str]) -> list[Term]:
    """The correction vocabulary: every source's terms in order, whitespace collapsed, deduplicated ignoring case.

    The sources are the agenda type's glossary, then the account's people names; a later source (a
    recording's own terms) plugs in as one more argument.
    """
    terms: list[Term] = []
    seen: set[str] = set()
    for source in sources:
        for raw in source:
            text = " ".join((raw or "").split())
            if not text or text.casefold() in seen:
                continue
            seen.add(text.casefold())
            terms.append(Term(text=text, folded=fold(text), words=len(text.split())))
    return terms


def split_token(text: str) -> tuple[str, str, str]:
    """`(leading punctuation, core, trailing punctuation)` of a word's text."""
    match = _EDGES.match(text)
    assert match is not None  # noqa: S101 — the pattern matches any string
    return match.group(1), match.group(2), match.group(3)


def lowercase_words(texts: Iterable[str]) -> set[str]:
    """The folded words a transcript writes in lowercase: its own evidence of what is a common word."""
    return {fold(word) for text in texts for word in _LETTERS.findall(text) if word == word.lower()}


def _capitalized(core: str) -> bool:
    return core[:1].isupper()


def _particle(core: str) -> bool:
    return 0 < len(core) <= MAX_PARTICLE and core.isalpha() and core == core.lower()


def candidate_runs(tokens: list[str]) -> list[list[int]]:
    """Runs of capitalized tokens (indexes), with lowercase particles allowed inside, never across punctuation.

    A run ends at a token with trailing punctuation and before one with leading punctuation, so "Ana, Bia"
    gives two runs. A particle at either end of a run is dropped.
    """
    runs: list[list[int]] = []
    current: list[int] = []

    def close() -> None:
        while current and not _capitalized(split_token(tokens[current[-1]])[1]):
            current.pop()
        if current:
            runs.append(current.copy())
        current.clear()

    for index, token in enumerate(tokens):
        lead, core, trail = split_token(token)
        if lead and current:
            close()
        if _capitalized(core) or (current and _particle(core) and not lead):
            current.append(index)
        else:
            close()
            continue
        if trail:
            close()
    close()
    return runs


def _score(candidate: str, term: Term, threshold: float) -> float:
    matcher = SequenceMatcher(None, candidate, term.folded)
    if matcher.real_quick_ratio() < threshold or matcher.quick_ratio() < threshold:
        return 0.0
    return matcher.ratio()


def _best(candidate: str, terms: list[Term], threshold: float) -> tuple[Term, float] | None:
    """The single best term at or above the threshold; `None` below it or on a tie between two terms."""
    best: list[Term] = []
    best_score = 0.0
    for term in terms:
        score = _score(candidate, term, threshold)
        if score < threshold:
            continue
        if score > best_score:
            best, best_score = [term], score
        elif score == best_score:
            best.append(term)
    if len(best) != 1:
        return None
    return best[0], best_score


def _windows(tokens: list[str], longest: int) -> Iterator[tuple[int, int, str]]:
    """`(start, end, folded text)` of every window of 1..`longest` tokens of a run that starts and ends capitalized."""
    for run in candidate_runs(tokens):
        for size in range(1, min(longest, len(run)) + 1):
            for offset in range(len(run) - size + 1):
                window = run[offset : offset + size]
                cores = [split_token(tokens[index])[1] for index in window]
                if _capitalized(cores[0]) and _capitalized(cores[-1]):
                    yield window[0], window[-1] + 1, fold(" ".join(cores))


def find_matches(
    tokens: list[str], terms: list[Term], common: set[str], threshold: float = CORRECTION_THRESHOLD
) -> list[Match]:
    """The spans of `tokens` to rewrite, without overlaps (longest window first, then highest score), in order.

    A window is never rewritten when it already equals a term after folding, when it folds to fewer than
    `MIN_FOLDED_CHARS` characters, when it is one token whose folded form the transcript writes in
    lowercase (`common`), or when two terms tie for its best score.
    """
    if not terms:
        return []
    exact = {term.folded for term in terms}
    found: list[Match] = []
    for start, end, candidate in _windows(tokens, max(term.words for term in terms)):
        if candidate in exact or len(candidate) < MIN_FOLDED_CHARS or (end - start == 1 and candidate in common):
            continue
        if (best := _best(candidate, terms, threshold)) is not None:
            found.append(Match(start=start, end=end, term=best[0], score=best[1]))
    chosen: list[Match] = []
    taken: set[int] = set()
    for match in sorted(found, key=lambda m: (-(m.end - m.start), -m.score, m.start)):
        span = set(range(match.start, match.end))
        if not span & taken:
            taken |= span
            chosen.append(match)
    return sorted(chosen, key=lambda m: m.start)
