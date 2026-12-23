# ruff: noqa: INP001, S101, S603  # loose tests of the deploy scripts; deploy/ is not a Python package
"""Tests of `ci_proof.py`, with `gh` replaced on the PATH, and of how `ci.yml` uses its answer."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CI = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
JOBS = sorted(set(CI["jobs"]) - {"changes"})

REPO = "holetz/eclume"
MAIN, HEAD, MERGE, TESTED = "a" * 40, "b" * 40, "c" * 40, "d" * 40
TREE, OTHER_TREE = "1" * 40, "2" * 40
RUNS = f"repos/{REPO}/actions/workflows/ci.yml/runs?event=pull_request&status=success&head_sha={HEAD}&per_page=100"
RUN_JOBS = f"repos/{REPO}/actions/runs/7/jobs?per_page=100"
GH = f"""#!{sys.executable}
import json, os, sys
answers = json.load(open(os.environ["ANSWERS"], encoding="utf-8"))
if sys.argv[2] not in answers:
    sys.exit("HTTP 404")
print(json.dumps(answers[sys.argv[2]]))
"""


def commit(tree: str, *parents: str) -> dict[str, Any]:
    """A commit as `git/commits/<sha>` answers it."""
    return {"tree": {"sha": tree}, "parents": [{"sha": p} for p in parents]}


def pr_run(**changes: object) -> dict[str, Any]:
    """The green run of the pull request, titled with the commit it tested."""
    run = {"id": 7, "event": "pull_request", "conclusion": "success", "head_sha": HEAD, "html_url": "https://run/7"}
    return run | {"display_title": f"Cut the CI time · {TESTED}"} | changes


def answers(**changes: object) -> dict[str, object]:
    """GitHub when MERGE brings to main exactly the tree the pull request tested; `web` was not needed there."""
    jobs = [("changes", "success"), ("python", "success"), ("docs", "success"), ("web", "skipped")]
    base = {
        "pushed": (f"repos/{REPO}/git/commits/{MERGE}", commit(TREE, MAIN, HEAD)),
        "tested": (f"repos/{REPO}/git/commits/{TESTED}", commit(TREE, MAIN, HEAD)),
        "runs": (RUNS, {"workflow_runs": [pr_run()]}),
        "jobs": (RUN_JOBS, {"jobs": [{"name": n, "conclusion": c} for n, c in jobs]}),
    }
    replaced = {name: (path, changes.get(name, answer)) for name, (path, answer) in base.items()}
    return {path: answer for path, answer in replaced.values() if answer is not None}


def proved(tmp_path: Path, github: dict[str, object]) -> list[str]:
    """The jobs `ci_proof.py` says the push does not need to run."""
    (tmp_path / "gh").write_text(GH, encoding="utf-8")
    (tmp_path / "gh").chmod(0o755)
    (tmp_path / "answers.json").write_text(json.dumps(github), encoding="utf-8")
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "ANSWERS": str(tmp_path / "answers.json")}
    result = subprocess.run(
        [sys.executable, str(ROOT / "deploy/ci_proof.py"), "--repo", REPO, "--sha", MERGE],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    [line] = result.stdout.splitlines()
    name, _, value = line.partition("=")
    assert name == "jobs"
    return json.loads(value)


def test_the_jobs_that_passed_on_the_same_tree_are_proved(tmp_path: Path) -> None:
    """Only the ones that really ran: `web` was skipped by the filter of the pull request."""
    assert proved(tmp_path, answers()) == ["docs", "python"]


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"pushed": commit(OTHER_TREE, MAIN, HEAD)}, id="main moved: the pushed tree is another"),
        pytest.param({"pushed": commit(TREE, HEAD)}, id="a push that is not a merge"),
        pytest.param({"tested": commit(TREE, MAIN, MAIN)}, id="the tested commit does not merge this head"),
        pytest.param({"runs": {"workflow_runs": []}}, id="no green run"),
        pytest.param({"runs": {"workflow_runs": [pr_run(conclusion="failure")]}}, id="a red run"),
        pytest.param({"runs": {"workflow_runs": [pr_run(event="push")]}}, id="not a pull request run"),
        pytest.param({"runs": {"workflow_runs": [pr_run(head_sha=MAIN)]}}, id="a run of another head"),
        pytest.param({"runs": {"workflow_runs": [pr_run(display_title="No commit")]}}, id="a title without commit"),
        pytest.param(
            {"runs": {"workflow_runs": [pr_run(display_title=f"{TESTED} first")]}}, id="commit not at the end"
        ),
        pytest.param({"pushed": None}, id="GitHub does not know the pushed commit"),
        pytest.param({"tested": None}, id="GitHub no longer has the tested commit"),
        pytest.param({"runs": None}, id="GitHub does not list the runs"),
        pytest.param({"jobs": None}, id="GitHub does not list the jobs"),
        pytest.param({"runs": {"message": "rate limited"}}, id="an answer of another shape"),
    ],
)
def test_anything_short_of_that_proves_nothing(tmp_path: Path, changes: dict[str, object]) -> None:
    """No job is skipped, and the script still ends well: the push runs them."""
    assert proved(tmp_path, answers(**changes)) == []


# --- ci.yml -----------------------------------------------------------------------------------------


def _runs(job: str, event: str, **outputs: str) -> bool:
    """Whether the `changes` job turns this one on, with the outputs of its steps given as `<step>_<output>`."""
    expression = CI["jobs"]["changes"]["outputs"][job].removeprefix("${{").removesuffix("}}")
    python = re.sub(r"steps\.([\w-]+)\.outputs\.([\w-]+)", r"output('\1_\2')", expression)
    python = python.replace("github.event_name", "event").replace("!contains", "not contains")
    python = python.replace("&&", "and").replace("||", "or").strip()
    names = {"event": event, "contains": lambda items, item: item in items, "fromJSON": json.loads}
    return bool(eval(python, {"output": lambda name: outputs.get(name, ""), **names}))  # noqa: S307 — our own workflow


@pytest.mark.parametrize("job", JOBS)
def test_a_push_runs_a_job_unless_it_was_proved(job: str) -> None:
    """The filter still decides; the proof only takes a job out, and only its own."""
    needed = {f"filter_{job}": "true"}
    others = json.dumps([j for j in JOBS if j != job])
    assert _runs(job, "push", **needed)
    assert _runs(job, "push", **needed, proof_jobs="[]")
    assert _runs(job, "push", **needed, proof_jobs=others)
    assert not _runs(job, "push", **needed, proof_jobs=json.dumps([job]))
    assert not _runs(job, "push", proof_jobs=others)
    assert _runs(job, "pull_request", **needed)
    assert _runs(job, "workflow_dispatch")
    assert _runs(job, "schedule")
    assert not _runs(job, "schedule", nightly_skip="true")


def test_only_a_push_looks_for_a_proof() -> None:
    """By hand and nightly run everything, and a failed search leaves the job green with nothing proved."""
    [step] = [s for s in CI["jobs"]["changes"]["steps"] if s.get("id") == "proof"]
    assert step["if"] == "github.event_name == 'push'"
    assert step["continue-on-error"] is True
    assert "deploy/ci_proof.py" in step["run"]
    assert CI["jobs"]["changes"]["permissions"]["actions"] == "read"


def test_the_title_of_a_pull_request_run_ends_with_the_tested_commit() -> None:
    """`ci_proof.py` reads it from there: the run only carries the head of the branch."""
    title = "format('{0} · {1}', github.event.pull_request.title, github.sha)"
    assert CI["run-name"] == f"${{{{ github.event_name == 'pull_request' && {title} || '' }}}}"


def test_jobs_keep_their_id_as_name() -> None:
    """The proof matches a job by the name GitHub lists, which is the id while there is no `name:`."""
    assert [name for name, job in CI["jobs"].items() if "name" in job] == []
