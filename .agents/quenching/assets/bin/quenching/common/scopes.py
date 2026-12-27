"""The scopes a project declares in `proof.cost.scopes`, for the readers outside the proof front.

The merge, the audit and the workspace name the project's own command. They read it here, from the
repository's document alone, because the `proof` package is a module a target may not install.
"""
from __future__ import annotations

SCOPES = ("task", "close", "ci")
# The scopes whose record a merge accepts, and what each one is recorded as (`config/ci.py`).
RECORDED_AS = {"ci": "full", "close": "affected"}


def of_document(document) -> dict[str, str]:
    """The non-empty commands of a configuration document, in the order of `SCOPES`."""
    held = document
    for key in ("proof", "cost", "scopes"):
        held = held.get(key) if isinstance(held, dict) else None
    if not isinstance(held, dict):
        return {}
    return {name: held[name].strip() for name in SCOPES
            if isinstance(held.get(name), str) and held[name].strip()}


def of_repository(root: str) -> dict[str, str]:
    """`of_document` of the repository's own layer: a user or local layer proves nothing."""
    from quenching.common.config import repository_document

    return of_document(repository_document(root)[0])
