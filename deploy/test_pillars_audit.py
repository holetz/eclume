# ruff: noqa: INP001, S101, S603, S607, D103  # loose tests of the deploy scripts; deploy/ is not a Python package
"""`pillar_audit` fails on a passed deadline in either `deny.toml`, which cargo-deny does not read."""

from __future__ import annotations

import datetime
import os
import shutil
import subprocess
from pathlib import Path

import pytest

PILLARS = Path(__file__).with_name("pillars.sh")
TODAY = datetime.datetime.now(tz=datetime.UTC).date()


def audit(root: Path, desktop: str = "", mobile: str = "") -> subprocess.CompletedProcess[str]:
    """Run the real pillar over a fake tree, with every audit tool stubbed to succeed."""
    (root / "deploy").mkdir()
    shutil.copy(PILLARS, root / "deploy" / "pillars.sh")
    (root / "deploy" / "audit-exceptions.txt").write_text("", encoding="utf-8")
    for workspace, text in (("desktop", desktop), ("mobile", mobile)):
        (root / workspace).mkdir()
        (root / workspace / "deny.toml").write_text(f"[advisories]\n{text}\n", encoding="utf-8")
    stubs = root / "bin"
    stubs.mkdir()
    for tool in ("uv", "pip-audit", "npm", "cargo"):
        (stubs / tool).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (stubs / tool).chmod(0o755)
    return subprocess.run(
        ["bash", str(root / "deploy" / "pillars.sh"), "audit"],
        env={"PATH": f"{stubs}{os.pathsep}/usr/bin:/bin", "TMPDIR": str(root), "TZ": "UTC"},
        capture_output=True,
        text=True,
        check=False,
    )


def exception(deadline: datetime.date) -> str:
    return f'ignore = [\n  {{ id = "RUSTSEC-2000-0001", reason = "x · deadline {deadline}" }},\n]'


@pytest.mark.parametrize("workspace", ["desktop", "mobile"])
@pytest.mark.parametrize("days", [0, -1])
def test_a_passed_deadline_fails_the_pillar(tmp_path: Path, workspace: str, days: int) -> None:
    result = audit(tmp_path, **{workspace: exception(TODAY + datetime.timedelta(days=days))})
    assert result.returncode == 1, result.stderr
    assert f"{workspace}/deny.toml: the deadline of this exception has passed" in result.stderr


def test_a_future_deadline_and_a_commented_line_pass(tmp_path: Path) -> None:
    result = audit(
        tmp_path,
        desktop=exception(TODAY + datetime.timedelta(days=1)),
        mobile='#   ignore = [{ reason = "deadline 2000-01-01" }]\nignore = []',
    )
    assert result.returncode == 0, result.stderr
