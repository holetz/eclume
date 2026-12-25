# ruff: noqa: INP001, S101, S603, S607, D103  # loose tests of the deploy scripts; deploy/ is not a Python package
"""`pillar_audit` fails on a passed `deny.toml` deadline and when pip-audit did not audit torch."""

from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

PILLARS = Path(__file__).with_name("pillars.sh")
TODAY = datetime.datetime.now(tz=datetime.UTC).date()
TORCH = {"name": "torch", "version": "2.8.0", "vulns": []}


def audit(
    root: Path, desktop: str = "", mobile: str = "", audited: tuple[dict, ...] = (TORCH,), findings: str = ""
) -> subprocess.CompletedProcess[str]:
    """Run the real pillar over a fake tree, with every audit tool stubbed.

    pip-audit writes `audited` to its `--output` file and, given `findings`, prints them and exits 1.
    """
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
    (root / "listing.json").write_text(json.dumps({"dependencies": audited}), encoding="utf-8")
    report = f"echo '{findings}'\nexit 1\n" if findings else "exit 0\n"
    (stubs / "pip-audit").write_text(
        f'#!/bin/sh\nfor a; do [ "$last" = --output ] && cp "{root}/listing.json" "$a"; last=$a; done\n{report}',
        encoding="utf-8",
    )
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


@pytest.mark.parametrize(
    "audited",
    [(), ({"name": "nltk", "version": "3.10.4", "vulns": []},), ({"name": "torch", "skip_reason": "not found"},)],
)
def test_torch_missing_from_the_audit_fails_the_pillar(tmp_path: Path, audited: tuple[dict, ...]) -> None:
    result = audit(tmp_path, audited=audited)
    assert result.returncode == 1, result.stderr
    assert "pip-audit did not audit torch" in result.stderr


def test_findings_still_fail_the_pillar_and_are_printed(tmp_path: Path) -> None:
    result = audit(tmp_path, findings="torch 2.8.0 PYSEC-2000-0001")
    assert result.returncode == 1, result.stderr
    assert "PYSEC-2000-0001" in result.stdout
