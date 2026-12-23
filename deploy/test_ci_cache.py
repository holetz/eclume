# ruff: noqa: INP001, S101  # loose tests of the deploy scripts; deploy/ is not a Python package
"""The rust-cache of the workflows is saved only from `main`.

GitHub gives the repository 10 GB of cache, and a copy saved by a pull request is read only by that
pull request: up to 1.5 GB each, they pushed out the copies of `main` that every branch reads.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
STEPS = [
    pytest.param(step, id=f"{path.name}:{name}")
    for path in sorted(WORKFLOWS.glob("*.yml"))
    for name, job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].items()
    for step in job.get("steps") or []
    if str(step.get("uses", "")).startswith("Swatinem/rust-cache@")
]


def test_the_rust_workflows_are_covered() -> None:
    """The four cargo jobs of CI are here: an empty list would pass without checking anything."""
    assert {"ci.yml:desktop", "ci.yml:mobile", "ci.yml:windows", "ci.yml:android"} <= {param.id for param in STEPS}


@pytest.mark.parametrize("step", STEPS)
def test_only_main_saves_the_rust_cache(step: dict[str, dict[str, str]]) -> None:
    """A pull request restores the copy of `main` and leaves none."""
    assert step["with"]["save-if"] == "${{ github.ref == 'refs/heads/main' }}"
