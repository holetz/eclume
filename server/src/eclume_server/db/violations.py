"""Which constraint a statement broke: a refusal speaks of that one, never of any `IntegrityError`."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from sqlalchemy.exc import IntegrityError

if TYPE_CHECKING:
    from collections.abc import Iterator

_FOREIGN_KEY = "23503"


def broken_constraint(exc: IntegrityError) -> str | None:
    """The name of the constraint, or of the unique index, as the driver tells it."""
    return getattr(exc.orig.__cause__, "constraint_name", None) if exc.orig is not None else None


def breaks_foreign_key(exc: IntegrityError) -> bool:
    """Whether what the row refers to is not there."""
    return getattr(exc.orig, "sqlstate", None) == _FOREIGN_KEY


@contextmanager
def refusing(constraint: str, problem: Exception) -> Iterator[None]:
    """Raise `problem` when the block breaks this constraint; any other violation goes on as it is."""
    try:
        yield
    except IntegrityError as exc:
        if broken_constraint(exc) != constraint:
            raise
        raise problem from exc


__all__ = ["breaks_foreign_key", "broken_constraint", "refusing"]
