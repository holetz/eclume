# ruff: noqa: INP001, S101, S603, S607, D103  # loose tests of the deploy scripts; deploy/ is not a Python package
"""Tests of `skips.py` and of the list `pillars.sh` picks: an unlisted skip fails, a listed one passes."""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("skips", Path(__file__).with_name("skips.py"))
assert _spec is not None
assert _spec.loader is not None
skips = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(skips)

ROOT = Path(__file__).resolve().parent
LIST = "# c\nworker-gpu/tests/test_a.py::test_one | reason\n"


def report(*cases: tuple[str, str, bool]) -> str:
    skip = '<skipped message="x"/>'
    items = "".join(f'<testcase classname="{c}" name="{n}">{skip if s else ""}</testcase>' for c, n, s in cases)
    return f"<testsuites><testsuite>{items}</testsuite></testsuites>"


def problems(xml: str, listing: str = LIST) -> list[str]:
    return skips.compare(skips.read_skips(xml), skips.read_list(listing))


def test_listed_skip_passes() -> None:
    assert problems(report(("worker-gpu.tests.test_a", "test_one", True), ("x.test_b", "test_ok", False))) == []


def test_unlisted_skip_fails() -> None:
    out = problems(report(("worker-gpu.tests.test_a", "test_one", True), ("server.tests.test_b", "test_new", True)))
    assert len(out) == 1
    assert "test_new" in out[0]


def test_listed_skip_that_did_not_happen_fails() -> None:
    out = problems(report(("worker-gpu.tests.test_a", "test_one", False)))
    assert len(out) == 1
    assert "stale" in out[0]


REAL_CLAUDE = "server/tests/test_agents_real.py"


def _tests_of(path: str) -> set[str]:
    source = (ROOT.parent / path).read_text(encoding="utf-8")
    return {f"{path}::{name}" for name in re.findall(r"^def (test_\w+)", source, re.MULTILINE)}


def test_what_the_python_pillar_skips_runs_in_a_pillar_of_the_host() -> None:
    """No side runs the GPU and the real claude in `python`: their own pillars do, where a skip is a failure."""
    ci = skips.read_list((ROOT / "expected-skips-ci.txt").read_text())
    gate = skips.read_list((ROOT / "expected-skips-gate.txt").read_text())
    assert ci == _tests_of(REAL_CLAUDE) | _tests_of("worker-gpu/tests/test_gpu_e2e.py")
    for pillar in ("claude", "gpu-e2e"):
        assert skips.read_list((ROOT / f"expected-skips-{pillar}.txt").read_text()) == set()
    # The gate's pillar container lacks Docker (the proofs on the production Redis and Caddy images, and
    # the restore rehearsal against staging's Postgres).
    aof = "deploy/test_redis_aof_reload.py"
    edge = "deploy/test_caddy_body_limits.py"
    clip = f"{edge}::test_a_five_minute_clip_crosses_the_edge_on_its_own_route_alone"
    headers = f"{edge}::test_the_api_answers_with_the_security_headers_the_smoke_demands"
    rehearsal = "deploy/test_rehearsal_restore.py"
    assert ci < gate
    assert gate - ci == {
        f"{aof}::test_aof_transaction_survives_restart_under_the_acl",
        f"{aof}::test_deploy_probe_is_granted_by_the_acl",
        f"{aof}::test_the_acl_covers_the_warm_up_and_the_restart",
        f"{aof}::test_a_worker_that_reads_nothing_keeps_its_subscription_and_no_clip_reaches_the_disk",
        *(f"{test}[docker-compose.{name}.yml]" for test in (clip, headers) for name in ("prod", "e2e", "staging")),
        f"{rehearsal}::test_ready_means_the_final_server_and_not_the_one_of_the_initialization",
        f"{rehearsal}::test_the_rehearsal_restores_the_backup_into_a_real_postgres",
    }


def _skips_list(env: dict[str, str]) -> str:
    text = (ROOT / "pillars.sh").read_text(encoding="utf-8")
    found = re.search(r"^skips_list\(\) \{\n.*?^\}\n", text, re.DOTALL | re.MULTILINE)
    assert found
    return subprocess.run(
        ["bash", "-c", found.group(0) + "skips_list\n"],
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.mark.parametrize(
    ("env", "listing"),
    [
        ({}, "ci"),
        ({"ECLUME_SKIPS": "gate"}, "gate"),
        ({"ECLUME_PULOS": "gate"}, "gate"),  # the deprecated name still works
        ({"ECLUME_SKIPS": "gpu-e2e", "ECLUME_PULOS": "gate"}, "gpu-e2e"),  # the new name wins
    ],
)
def test_skips_list_reads_the_new_name_then_the_old_one(env: dict[str, str], listing: str) -> None:
    path = _skips_list(env)
    assert path == f"deploy/expected-skips-{listing}.txt"
    assert (ROOT.parent / path).is_file()


SUITE = """import pytest

@pytest.mark.parametrize("n", range(6))
def test_runs(n):
    pass

@pytest.mark.skip(reason="no GPU")
def test_needs_gpu():
    pass

def test_skips_while_running():
    pytest.skip("no daemon")
"""


def _junit(tmp_path: Path, *args: str) -> str:
    """The junit report of the same small suite, run by a pytest of its own."""
    (tmp_path / "pkg").mkdir(exist_ok=True)
    (tmp_path / "pkg" / "test_small.py").write_text(SUITE, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--rootdir=.", "--junitxml=junit.xml", *args, "pkg"],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
    )
    return (tmp_path / "junit.xml").read_text(encoding="utf-8")


def test_parallel_report_carries_the_same_skips_as_a_serial_one(tmp_path: Path) -> None:
    """The workers send their results to one report, so the lists of expected skips hold for both."""
    serial = skips.read_skips(_junit(tmp_path))
    parallel_xml = _junit(tmp_path, "-n", "2", "--dist", "worksteal")
    assert skips.read_skips(parallel_xml) == serial
    assert parallel_xml.count("<testcase ") == 8  # noqa: PLR2004 — six that pass and two skips
    listing = "pkg/test_small.py::test_needs_gpu | GPU\npkg/test_small.py::test_skips_while_running | Docker\n"
    assert problems(parallel_xml, listing) == []


def _pillar(pillar: str, tmp_path: Path, env: dict[str, str]) -> tuple[list[str], str]:
    """The arguments a pillar gives to pytest and its list of skips, with `uv` and `python3` replaced on the PATH."""
    calls = tmp_path / "calls"
    for name in ("uv", "python3"):
        stub = tmp_path / name
        stub.write_text(f'#!/bin/sh\necho "{name} $*$ECLUME_TEST_CLAUDE" >> "{calls}"\n', encoding="utf-8")
        stub.chmod(0o755)
    subprocess.run(
        ["bash", str(ROOT / "pillars.sh"), pillar],
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}", "TMPDIR": str(tmp_path), **env},
        check=True,
        capture_output=True,
    )
    lines = calls.read_text(encoding="utf-8").splitlines()
    checked, listing = lines[-1].removeprefix("python3 deploy/skips.py ").split()
    [suite] = [line.split() for line in lines if line.startswith("uv run pytest")]
    assert f"--junitxml={checked}" in suite[-1]
    return suite[3:], listing


@pytest.mark.parametrize(("env", "workers"), [({}, "4"), ({"ECLUME_PYTEST_WORKERS": "3"}, "3")])
def test_python_pillar_runs_the_suite_in_parallel(tmp_path: Path, env: dict[str, str], workers: str) -> None:
    """Four processes unless the caller says how many CPUs it reserved; one junit report for the skip check."""
    junit = f"--junitxml={tmp_path}/eclume-pytest-junit.xml"
    listing = "deploy/expected-skips-ci.txt"
    assert _pillar("python", tmp_path, env) == (["-n", workers, "--dist", "worksteal", junit], listing)


def test_claude_pillar_turns_the_real_tests_on_and_accepts_no_skip(tmp_path: Path) -> None:
    """Only that file, with the variable that lets it run (the `1` the stub adds) and the empty list."""
    junit = f"--junitxml={tmp_path}/eclume-claude-junit.xml1"
    listing = "deploy/expected-skips-claude.txt"
    assert _pillar("claude", tmp_path, {"ECLUME_SKIPS": "gate"}) == ([REAL_CLAUDE, junit], listing)
