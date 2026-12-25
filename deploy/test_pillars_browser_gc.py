# ruff: noqa: INP001, S101, S603, S607  # loose tests of the deploy scripts; deploy/ is not a Python package
"""No pillar run outside GitHub Actions collects the Playwright browsers, which every checkout shares."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

PILLARS = Path(__file__).with_name("pillars.sh")


@pytest.mark.parametrize("pillar", ["web-browser", "extension", "desktop"])
@pytest.mark.parametrize(
    ("env", "skip"),
    [({}, "1"), ({"CI": "true"}, "1"), ({"CI": "true", "GITHUB_ACTIONS": "true"}, "")],
    ids=["workstation", "ci-variable-only", "github-actions"],
)
def test_each_install_of_the_pillar_keeps_the_browsers_of_others(
    tmp_path: Path, pillar: str, env: dict[str, str], skip: str
) -> None:
    """The tools are stubs that log the variable: no real `playwright install` touches the shared cache."""
    calls = tmp_path / "calls"
    for name in ("npm", "cargo", "node"):
        stub = tmp_path / name
        stub.write_text(f'#!/bin/sh\necho "$PLAYWRIGHT_SKIP_BROWSER_GC|{name} $*" >> "{calls}"\n', encoding="utf-8")
        stub.chmod(0o755)
    subprocess.run(
        ["bash", str(PILLARS), pillar],
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "HOME": str(tmp_path), **env},
        check=True,
        capture_output=True,
    )
    lines = calls.read_text(encoding="utf-8").splitlines()
    installs = [line for line in lines if " exec -- playwright install " in line]
    assert [line.split("|")[0] for line in installs] == [skip]
