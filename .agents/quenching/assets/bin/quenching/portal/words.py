"""The words of the portal, in the language of the request being answered.

The pt-BR sentence stays in the code and is the key of its English entry, in `assets/portal/shell/lang/en.json`: the one
catalogue of the Python side and of the shell (`js/words.js`). `tr` answers a sentence in the language `speaking` set, the
sentence itself in pt-BR and when it has no entry; a value goes in a named place (`{n}`), so the order of the words is
the language's own. What follows `@@` in a key is never shown: it tells apart two meanings, or two numbers, that pt-BR
writes alike and English does not (`Início@@start`). A table of the module, read before any request, marks its words with
`noted` and is translated where it is used; what is kept past a request is kept untranslated, or with its language. `quenching/tests/test_portal_language.py` refuses a sentence with no entry and an entry with no sentence.

What a person wrote, what a verb of `cq` answers and the message of a failure are values, never sentences: they pass as
they came. An extension's own words are its own (`Words`)."""
from __future__ import annotations

import contextlib
import json
import re
import sys
import unicodedata
from collections.abc import Iterator, Mapping
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Any

from quenching.common.language import DEFAULT, LANGUAGES

_SPOKEN: ContextVar[str] = ContextVar("quenching_portal_language", default=DEFAULT)
_PLACE = re.compile(r"\{(\w+)\}")
#: Beside `bin/` (the plugin and the reader) or beside `scripts/` (the Codex translation), as the shell's assets.
_CATALOGUES = [Path(__file__).resolve().parents[n] / "portal" / "shell" / "lang" for n in (3, 4)]


def language() -> str:
    """The language of the request being answered, pt-BR outside one."""
    return _SPOKEN.get()


@contextlib.contextmanager
def speaking(code: str) -> Iterator[None]:
    """Answer in `code`, one of `LANGUAGES`, inside the block."""
    held = _SPOKEN.set(code if code in LANGUAGES else DEFAULT)
    try:
        yield
    finally:
        _SPOKEN.reset(held)


@lru_cache(maxsize=None)
def entries(code: str) -> Mapping[str, str]:
    """The catalogue of `code`: `{pt-BR sentence: its words}`. pt-BR has none, and one that cannot be read is empty, so
    the portal answers in pt-BR rather than failing."""
    if code == DEFAULT:
        return {}
    for home in _CATALOGUES:
        with contextlib.suppress(OSError, ValueError):
            return json.loads((home / f"{code}.json").read_text("utf-8"))
    return {}


def fill(sentence: str, values: Mapping[str, Any]) -> str:
    """`sentence` with `values` in its places; a place with no value stays as written."""
    return _PLACE.sub(lambda m: str(values[m[1]]) if m[1] in values else m[0], sentence)


def tr(sentence: str, **values: Any) -> str:
    """`sentence`, one of the portal's own, in the language of the request."""
    return fill(entries(_SPOKEN.get()).get(sentence) or sentence.partition("@@")[0], values)


def trn(one: str, many: str, n: int, **values: Any) -> str:
    """`one` when `n` is 1, else `many`, with `n` in its place: both languages count alike."""
    return tr(one if n == 1 else many, **{"n": n, **values})


def noted(sentence: str) -> str:
    """`sentence` as it is, marked as one of the portal's: for a table read before any request, translated where it is
    used."""
    return sentence


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def day(iso: str) -> str:
    """The ISO date as the kit writes it (`longDate`): `18.12.2026`, or `Dec 18, 2026` in English."""
    if _SPOKEN.get() != "en":
        return f"{iso[8:10]}.{iso[5:7]}.{iso[:4]}"
    return f"{_MONTHS[int(iso[5:7]) - 1]} {int(iso[8:10])}, {iso[:4]}"


def shown_day(iso: str) -> str:
    """The ISO date inside a sentence that pt-BR writes with the date as it is: `day` in English."""
    return day(iso) if _SPOKEN.get() == "en" and re.match(r"\d{4}-(0[1-9]|1[0-2])-\d\d", iso) else iso


def order(text: str) -> tuple[str, str]:
    """The key that sorts what a person reads: by its letters in English, whatever their case and accents. In pt-BR the
    lists keep the order they always had, by code point, which leaves the accented letters after `z`."""
    if _SPOKEN.get() != "en":
        return text, ""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).casefold(), text


class Words:
    """The words of an extension: `Words("en", {"pt-BR": {"{n} tables": "{n} tabelas"}})` answers a sentence written in
    the first language in the one of the request. One with no words there is answered as it was written, and said once on
    the host's stderr: who builds the extension reads it, who uses the portal never does."""

    def __init__(self, written: str, tables: Mapping[str, Mapping[str, str]] | None = None) -> None:
        self.written, self.tables = written, {code: dict(table) for code, table in (tables or {}).items()}
        self._told: set[tuple[str, str]] = set()

    def __call__(self, sentence: str, **values: Any) -> str:
        code = _SPOKEN.get()
        if code == self.written:
            return fill(sentence, values)
        found = self.tables.get(code, {}).get(sentence)
        if found is None and (code, sentence) not in self._told:
            self._told.add((code, sentence))
            with contextlib.suppress(Exception):
                print(f"quenching portal: an extension has no {code} words for: {sentence}", file=sys.stderr)
        return fill(sentence if found is None else found, values)


__all__ = ["Words", "day", "entries", "fill", "language", "noted", "order", "shown_day", "speaking", "tr", "trn"]
