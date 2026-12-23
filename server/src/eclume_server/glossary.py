"""Proper-noun correction: the agenda type's glossary and the account's people names, applied after ASR.

A capitalized word (or a run of them) in a segment's `words` is rewritten to a vocabulary term when their
accent- and case-folded similarity reaches `CORRECTION_THRESHOLD`; common words, short words and ties are
never rewritten. The decoder never sees the glossary. Contract and decisions in
docs/standards/code/processamento-automatico.md.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select, type_coerce, update
from sqlalchemy.dialects.postgresql import JSONB

from eclume_server.db import tables as t
from eclume_server.pipeline import current_revision
from eclume_server.transcripts import bump_revision

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncConnection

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
    """Tokens `[start, end)` of a segment's words to be rewritten to `term` (`None`: kept as written)."""

    start: int
    end: int
    term: Term | None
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
    lowercase (`common`), or when two terms tie for its best score. A window that already equals a term,
    or whole consecutive words of one (a first name alone), keeps its tokens: it takes part in the
    overlap resolution as a span left as written, so a shorter window inside it is never rewritten.
    """
    if not terms:
        return []
    written = {" ".join(words) for term in terms for words in _sub_phrases(term.folded.split())}
    found: list[Match] = []
    for start, end, candidate in _windows(tokens, max(term.words for term in terms)):
        if candidate in written:
            found.append(Match(start=start, end=end, term=None, score=1.0))
            continue
        if len(candidate) < MIN_FOLDED_CHARS or (end - start == 1 and candidate in common):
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
    return sorted((match for match in chosen if match.term is not None), key=lambda m: m.start)


def _sub_phrases(words: list[str]) -> Iterator[list[str]]:
    """Every run of consecutive words of a term, the whole term included."""
    for size in range(1, len(words) + 1):
        for offset in range(len(words) - size + 1):
            yield words[offset : offset + size]


def _replacement(words: list[dict[str, Any]], term: Term) -> list[dict[str, Any]]:
    """The word entries that replace `words` with `term`, each corrected one carrying `original`.

    The same number of words: each word's text is swapped and its timing kept. Otherwise the span becomes
    one entry with the first word's start, the last word's end and the lowest confidence. The first word's
    leading and the last word's trailing punctuation survive either way.
    """
    parts = term.text.split()
    if len(parts) == len(words):
        replaced = []
        for word, part in zip(words, parts, strict=True):
            lead, _, trail = split_token(word["text"])
            text = f"{lead}{part}{trail}"
            replaced.append(word if text == word["text"] else {**word, "text": text, "original": word["text"]})
        return replaced
    lead, trail = split_token(words[0]["text"])[0], split_token(words[-1]["text"])[2]
    merged = {
        **words[0],
        "text": f"{lead}{term.text}{trail}",
        "end_ms": words[-1].get("end_ms"),
        "original": " ".join(word["text"] for word in words),
    }
    confidences = [word["confidence"] for word in words if word.get("confidence") is not None]
    if confidences:
        merged["confidence"] = min(confidences)
    return [merged]


def _find_span(text: str, span: str, start: int) -> int:
    """The position of `span` in `text` from `start`, as whole words; -1 when it is not there."""
    position = text.find(span, start)
    while position >= 0:
        before = text[position - 1] if position else " "
        after = text[position + len(span)] if position + len(span) < len(text) else " "
        if not before.isalnum() and not after.isalnum():
            return position
        position = text.find(span, position + 1)
    return -1


def correct_segment(
    text: str,
    words: list[dict[str, Any]] | None,
    terms: list[Term],
    common: set[str],
    threshold: float = CORRECTION_THRESHOLD,
) -> tuple[str, list[dict[str, Any]], int] | None:
    """`(text, words, rewritten spans)` of a segment after the correction; `None` when nothing changed.

    Only a segment with `words` is corrected: one a person edited has none. The segment text gets each
    replacement at the span's position, searched forward from the previous one; a span not found in the
    text is skipped whole, in the words too.
    """
    if not words:
        return None
    tokens = [str(word.get("text") or "") for word in words]
    out_words: list[dict[str, Any]] = []
    out_text: list[str] = []
    cursor = 0
    done = 0
    corrected = 0
    for match in find_matches(tokens, terms, common, threshold):
        span = " ".join(tokens[match.start : match.end])
        position = _find_span(text, span, cursor)
        if position < 0 or match.term is None:
            continue
        replacement = _replacement(words[match.start : match.end], match.term)
        out_words += [*words[done : match.start], *replacement]
        out_text += [text[cursor:position], " ".join(word["text"] for word in replacement)]
        done, cursor = match.end, position + len(span)
        corrected += 1
    if not corrected:
        return None
    return "".join([*out_text, text[cursor:]]), [*out_words, *words[done:]], corrected


def vocabulary_sha256(terms: list[Term]) -> str:
    r"""The hash of the correction vocabulary: the terms in order, joined by `\n`, UTF-8."""
    return hashlib.sha256("\n".join(term.text for term in terms).encode()).hexdigest()


async def record_correction(conn: AsyncConnection, recording_id: UUID, revision: int, info: dict[str, Any]) -> None:
    """Merge `info` as `engine_info.correction` of the revision's transcription job."""
    jobs = t.transcription_jobs.c
    merged = func.coalesce(jobs.engine_info, type_coerce({}, JSONB)).op("||")(type_coerce({"correction": info}, JSONB))
    await conn.execute(
        update(t.transcription_jobs)
        .where(jobs.recording_id == recording_id, jobs.revision == revision)
        .values(engine_info=merged)
    )


async def correct_recording(
    conn: AsyncConnection, recording_id: UUID, revision: int, threshold: float = CORRECTION_THRESHOLD
) -> dict[str, Any] | None:
    """Apply the proper-noun correction to the revision's transcript, once its agenda type is settled.

    The vocabulary is the type's glossary followed by the account's people names. The segments are
    locked and rewritten in this transaction; a change bumps the transcript's revision, so `?since=`
    clients and the desktop's synced folder see it. What ran is merged into the job's `engine_info` as
    `correction`: counts, the vocabulary hash, the threshold and the spans rewritten, never terms or text.
    `None` (and nothing written) when the recording is gone, the revision is no longer the current one or
    there is no transcript.
    """
    recording = (
        (
            await conn.execute(
                select(t.recordings.c.owner_id, t.recordings.c.agenda_type_id)
                .where(t.recordings.c.id == recording_id)
                .with_for_update(
                    key_share=True
                )  # first, before the segments: the order of every speaker or segment write
            )
        )
        .mappings()
        .first()
    )
    if recording is None or await current_revision(conn, recording_id) != revision:
        return None
    transcript_id = (
        await conn.execute(select(t.transcripts.c.id).where(t.transcripts.c.recording_id == recording_id))
    ).scalar()
    if transcript_id is None:
        return None
    glossary: list[str] = []
    if recording["agenda_type_id"] is not None:
        glossary = list(
            (
                await conn.execute(
                    select(t.agenda_types.c.glossary).where(t.agenda_types.c.id == recording["agenda_type_id"])
                )
            ).scalar()
            or []
        )
    people = (
        await conn.execute(
            select(t.people.c.name)
            .where(t.people.c.owner_id == recording["owner_id"])
            .order_by(t.people.c.sort_name, t.people.c.id)
        )
    ).scalars()
    own = correction_terms(glossary)
    terms = correction_terms(glossary, people)
    sg = t.segments.c
    segments = (
        (
            await conn.execute(
                select(sg.segment_id, sg.text, sg.words)
                .where(sg.transcript_id == transcript_id)
                .order_by(sg.position)
                .with_for_update()
            )
        )
        .mappings()
        .all()
    )
    common = lowercase_words(segment["text"] or "" for segment in segments)
    corrected = 0
    for segment in segments:
        fixed = correct_segment(segment["text"] or "", segment["words"], terms, common, threshold)
        if fixed is None:
            continue
        text, words, spans = fixed
        await conn.execute(
            update(t.segments)
            .where(sg.transcript_id == transcript_id, sg.segment_id == segment["segment_id"])
            .values(text=text, words=words)
        )
        corrected += spans
    if corrected:
        await bump_revision(conn, transcript_id)
    info = {
        "glossary_terms": len(own),
        "people_terms": len(terms) - len(own),
        "sha256": vocabulary_sha256(terms),
        "threshold": threshold,
        "corrected": corrected,
        "agenda_type_id": str(recording["agenda_type_id"]) if recording["agenda_type_id"] else None,
    }
    await record_correction(conn, recording_id, revision, info)
    return info
