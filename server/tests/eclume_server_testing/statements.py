"""The SQL text of a statement, for the helpers that look at every statement a request or a job runs."""

from __future__ import annotations

from typing import Any

from sqlalchemy.sql.elements import ClauseElement

_texts: dict[Any, str] = {}


def sql_of(statement: object) -> str:
    """`str(statement)` on one line; the text of a statement built again is not compiled again.

    SQLAlchemy keeps its own compiled SQL by the same key: two statements that share it differ only in the values
    of their parameters, which the text does not show.
    """
    key = statement._generate_cache_key() if isinstance(statement, ClauseElement) else None  # noqa: SLF001
    if key is None:
        return " ".join(str(statement).split())
    if key.key not in _texts:
        _texts[key.key] = " ".join(str(statement).split())
    return _texts[key.key]
