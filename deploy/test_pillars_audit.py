# ruff: noqa: INP001, S101, S603, S607, D103  # loose tests of the deploy scripts; deploy/ is not a Python package
"""`pillar_audit` fails on a passed or unreadable deadline or a torch not audited, and only warns about an unused exception."""

from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

PILLARS = Path(__file__).with_name("pillars.sh")
TODAY = datetime.datetime.now(tz=datetime.UTC).date()
TORCH = {"name": "torch", "version": "2.8.0", "vulns": []}


def audit(  # noqa: PLR0913  # one knob per thing a test fakes
    root: Path,
    *,
    desktop: str = "",
    mobile: str = "",
    audited: tuple[dict, ...] = (TORCH,),
    findings: str = "",
    exceptions: str = "",
    unignored: tuple[dict, ...] | None = None,
    files: dict[str, str | None] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the real pillar over a fake tree, with every audit tool stubbed.

    `files` replaces the whole deny.toml of a workspace, and None leaves it out.
    pip-audit writes `audited` to its `--output` file and, given `findings`, prints them and exits 1.
    The run without exceptions (`*.all.json`) writes `unignored` and exits 1, or crashes when it is None.
    """
    (root / "deploy").mkdir()
    shutil.copy(PILLARS, root / "deploy" / "pillars.sh")
    (root / "deploy" / "audit-exceptions.txt").write_text(exceptions, encoding="utf-8")
    for workspace, text in (("desktop", desktop), ("mobile", mobile)):
        (root / workspace).mkdir()
        content = (files or {}).get(workspace, f"[advisories]\n{text}\n")
        if content is not None:
            (root / workspace / "deny.toml").write_text(content, encoding="utf-8")
    stubs = root / "bin"
    stubs.mkdir()
    for tool in ("uv", "pip-audit", "npm", "cargo"):
        (stubs / tool).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (stubs / tool).chmod(0o755)
    (root / "listing.json").write_text(json.dumps({"dependencies": audited}), encoding="utf-8")
    if unignored is not None:
        (root / "unignored.json").write_text(json.dumps({"dependencies": unignored}), encoding="utf-8")
    report = f"echo '{findings}'\nexit 1\n" if findings else "exit 0\n"
    (stubs / "pip-audit").write_text(
        '#!/bin/sh\nfor a; do [ "$last" = --output ] && out=$a; last=$a; done\n'
        f'case "$out" in *.all.json) cp "{root}/unignored.json" "$out"; echo extra run broke >&2; exit 1;; esac\n'
        f'[ -n "$out" ] && cp "{root}/listing.json" "$out"\n{report}',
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


FUTURE = f"deadline {TODAY + datetime.timedelta(days=30)}"
ID = "RUSTSEC-2000-0001"


def entries(*items: str) -> str:
    return f"ignore = [ {', '.join(items)} ]"


def table(reason: str, rest: str = "") -> str:
    return f'{{ id = "{ID}", reason = "{reason}"{rest} }}'


NO_DEADLINE = "this exception has no `deadline YYYY-MM-DD` in a reason"
PASSED = "the deadline of this exception has passed"
UNKNOWN = "unknown form of exception"


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        pytest.param(entries(table("x · deadline 2020-01-01")), PASSED, id="control"),
        pytest.param(entries(f'"{ID}"'), NO_DEADLINE, id="id alone"),
        pytest.param(entries(f'{{ id = "{ID}" }}'), NO_DEADLINE, id="table without reason"),
        pytest.param(entries(table("no date")), NO_DEADLINE, id="reason without deadline"),
        pytest.param(entries(table(FUTURE), table("deadline 2020-01-01")), PASSED, id="two on a line"),
        pytest.param(entries(table("deadline: 2020-01-01")), NO_DEADLINE, id="colon"),
        pytest.param(entries(table(f"{FUTURE}1")), NO_DEADLINE, id="extra digit"),
        pytest.param(entries(table(f"{FUTURE}, was deadline 2020-01-01")), PASSED, id="second deadline"),
        pytest.param(
            f'ignore = [\n  {{ id = "{ID}", reason = """\nx\ndeadline 2020-01-01""" }},\n]', PASSED, id="several lines"
        ),
        pytest.param(
            entries(table("deadline 2026-13-45")), "the deadline of this exception is not a date", id="impossible date"
        ),
        pytest.param(entries('"yanked@0.1.1"'), NO_DEADLINE, id="crate string"),
        pytest.param(entries('{ crate = "yanked@0.1.1" }'), NO_DEADLINE, id="crate table"),
        pytest.param(entries(table(FUTURE, ', until = "x"')), UNKNOWN, id="unknown key"),
        pytest.param(entries(f'{{ reason = "{FUTURE}" }}'), UNKNOWN, id="no id"),
        pytest.param(entries(f'{{ id = "{ID}", crate = "a@1", reason = "{FUTURE}" }}'), UNKNOWN, id="id and crate"),
        pytest.param(entries("1"), UNKNOWN, id="number"),
    ],
)
def test_an_exception_without_a_readable_future_deadline_fails(tmp_path: Path, text: str, problem: str) -> None:
    result = audit(tmp_path, desktop=text)
    assert result.returncode == 1, result.stderr
    named = tomllib.loads(text)["ignore"][-1]
    assert "desktop/deny.toml: " in result.stderr
    assert f"{problem}: {named!r}" in result.stderr


def test_the_last_line_without_a_newline_is_read(tmp_path: Path) -> None:
    text = f"[advisories]\n{entries(table('deadline 2020-01-01'))}"
    result = audit(tmp_path, files={"mobile": text})
    assert result.returncode == 1, result.stderr
    assert f"mobile/deny.toml: {PASSED}" in result.stderr


@pytest.mark.parametrize(
    ("content", "error"),
    [
        pytest.param("[advisories\n", "TOMLDecodeError", id="not TOML"),
        pytest.param(None, "FileNotFoundError", id="missing"),
        pytest.param('[advisories]\nignore = "x"\n', "TypeError", id="not an array"),
    ],
)
def test_a_file_that_cannot_be_read_fails(tmp_path: Path, content: str | None, error: str) -> None:
    result = audit(tmp_path, files={"desktop": content})
    assert result.returncode == 1, result.stderr
    assert f"desktop/deny.toml: cannot read the exceptions: {error}" in result.stderr


def test_the_forms_cargo_deny_documents_pass_with_a_future_deadline(tmp_path: Path) -> None:
    text = entries(table(FUTURE, ', expiry = "2999-01-01"'), f'{{ crate = "yanked@0.1.1", reason = "{FUTURE}" }}')
    result = audit(tmp_path, desktop=text, mobile="ignore = []")
    assert result.returncode == 0, result.stderr


def test_a_future_deadline_and_a_commented_line_pass(tmp_path: Path) -> None:
    # Read here: a run that started before midnight UTC has yesterday in TODAY.
    tomorrow = datetime.datetime.now(tz=datetime.UTC).date() + datetime.timedelta(days=1)
    result = audit(
        tmp_path,
        desktop=exception(tomorrow),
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


EXCEPTIONS = """# comment
PYSEC-2000-0001 2999-01-01 found by id
CVE-2000-0002 2999-01-01 found by alias
PYSEC-2000-0003 2000-01-01 expired and unused
"""
UNIGNORED = (
    {**TORCH, "vulns": [{"id": "PYSEC-2000-0001", "aliases": []}]},
    {"name": "nltk", "vulns": [{"id": "PYSEC-2000-0009", "aliases": ["CVE-2000-0002"]}]},
)


def test_only_an_exception_that_matches_no_finding_is_warned_about(tmp_path: Path) -> None:
    result = audit(tmp_path, exceptions=EXCEPTIONS, unignored=UNIGNORED)
    assert result.returncode == 0, result.stderr
    assert [line for line in result.stdout.splitlines() if line.startswith("::warning")] == [
        "::warning file=deploy/audit-exceptions.txt,line=4::PYSEC-2000-0003 matches no finding: remove the line"
    ]


@pytest.mark.parametrize(("findings", "status"), [("", 0), ("torch 2.8.0 PYSEC-2000-0008", 1)])
def test_a_crash_of_the_extra_run_keeps_the_pillar_result(tmp_path: Path, findings: str, status: int) -> None:
    result = audit(tmp_path, exceptions=EXCEPTIONS, findings=findings)
    assert result.returncode == status, result.stderr
    if status == 0:
        assert "could not check for unused audit exceptions" in result.stdout
        assert "extra run broke" in result.stdout
        assert "matches no finding" not in result.stdout
    else:
        assert findings in result.stdout
