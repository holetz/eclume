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
FORK = "someone/eclume"
TODAY, YESTERDAY = "2026-12-22", "2026-12-21"
# The answers are by path; of the query only the head of the runs and the filter of the jobs matter. Without
# `filter=all`, GitHub lists the jobs of the latest attempt alone.
GH = f"""#!{sys.executable}
import json, os, sys
from urllib.parse import parse_qs, urlsplit
answers = json.load(open(os.environ["ANSWERS"], encoding="utf-8"))
url = urlsplit(sys.argv[2])
query = parse_qs(url.query)
key = " ".join([url.path, *query.get("head_sha", [])])
if key not in answers:
    sys.exit("HTTP 404")
answer = answers[key]
attempts = {{job["run_attempt"] for job in answer.get("jobs", [])}}
if len(attempts) > 1 and query.get("filter") != ["all"]:
    latest = [job for job in answer["jobs"] if job["run_attempt"] == max(attempts)]
    answer = {{"total_count": len(latest), "jobs": latest}}
print(json.dumps(answer))
"""


def commit(tree: str, *parents: str) -> dict[str, Any]:
    """A commit as `git/commits/<sha>` answers it."""
    return {"tree": {"sha": tree}, "parents": [{"sha": p} for p in parents]}


def pr_run(**changes: object) -> dict[str, Any]:
    """The green run of the pull request, titled with the commit it tested."""
    run = {"id": 7, "event": "pull_request", "status": "completed", "conclusion": "success", "head_sha": HEAD}
    run |= {"run_started_at": f"{TODAY}T00:00:07Z", "html_url": "https://run/7", "head_repository": {"full_name": REPO}}
    return run | {"display_title": f"Cut the CI time · {TESTED}"} | changes


def own_run(**changes: object) -> dict[str, Any]:
    """A later green run of the pushed commit itself."""
    run = {"id": 8, "event": "workflow_dispatch", "head_sha": MERGE, "display_title": "ci", "html_url": "https://run/8"}
    return pr_run(**run) | {"run_started_at": f"{TODAY}T00:00:08Z"} | changes


def jobs(*, day: str = TODAY, at: str = "00:00:01", attempt: int = 1, **conclusions: str) -> dict[str, Any]:
    """The jobs of one attempt of a run, with when each one started and how it ended."""
    names = {name.replace("_", "-"): conclusion for name, conclusion in conclusions.items()}
    same = {"started_at": f"{day}T{at}Z", "run_attempt": attempt}
    return {"jobs": [{"name": n, "conclusion": c, **same} for n, c in names.items()]}


def listed(*parts: dict[str, Any]) -> dict[str, Any]:
    """The jobs of every attempt of a run, in one list."""
    together = [job for part in parts for job in part["jobs"]]
    return {"total_count": len(together), "jobs": together}


def answers(**changes: object) -> dict[str, object]:
    """GitHub when MERGE brings to main exactly the tree the pull request tested; `web` was not needed there."""
    base = {
        "pushed": (f"repos/{REPO}/git/commits/{MERGE}", commit(TREE, MAIN, HEAD)),
        "head": (f"repos/{REPO}/git/commits/{HEAD}", commit(TREE, MAIN)),
        "tested": (f"repos/{REPO}/git/commits/{TESTED}", commit(TREE, MAIN, HEAD)),
        "runs": (f"repos/{REPO}/actions/workflows/ci.yml/runs {HEAD}", {"workflow_runs": [pr_run()]}),
        "own_runs": (f"repos/{REPO}/actions/workflows/ci.yml/runs {MERGE}", {"workflow_runs": []}),
        "jobs": (
            f"repos/{REPO}/actions/runs/7/jobs",
            jobs(changes="success", python="success", docs="success", web="skipped"),
        ),
        "own_jobs": (f"repos/{REPO}/actions/runs/8/jobs", jobs(changes="success")),
    }
    replaced = {name: (path, changes.get(name, answer)) for name, (path, answer) in base.items()}
    return {path: answer for path, answer in replaced.values() if answer is not None}


def runs(*listed: dict[str, Any]) -> dict[str, Any]:
    """The runs of one head, as GitHub lists them."""
    return {"workflow_runs": list(listed)}


def ask(
    tmp_path: Path, github: dict[str, object], *args: str, runner: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Runs `ci_proof.py` on MERGE, with these answers from GitHub and these variables of a runner."""
    (tmp_path / "gh").write_text(GH, encoding="utf-8")
    (tmp_path / "gh").chmod(0o755)
    (tmp_path / "answers.json").write_text(json.dumps(github), encoding="utf-8")
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "ANSWERS": str(tmp_path / "answers.json"), **(runner or {})}
    command = [sys.executable, str(ROOT / "deploy/ci_proof.py"), "--repo", REPO, "--sha", MERGE, "--day", TODAY, *args]
    return subprocess.run(command, env=env, capture_output=True, text=True, check=False)


def proved(tmp_path: Path, github: dict[str, object], runner: dict[str, str] | None = None) -> list[str]:
    """The jobs `ci_proof.py` says the push does not need to run."""
    result = ask(tmp_path, github, runner=runner)
    assert result.returncode == 0, result.stderr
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
        pytest.param({"runs": runs()}, id="no run"),
        pytest.param({"runs": runs(pr_run(conclusion="failure"))}, id="a red run"),
        pytest.param({"runs": runs(pr_run(conclusion="cancelled"))}, id="a cancelled run"),
        pytest.param({"runs": runs(pr_run(status="in_progress", conclusion=None))}, id="a run still going"),
        pytest.param({"runs": runs(pr_run(event="pull_request_target"))}, id="an event with the ci.yml of main"),
        pytest.param({"runs": runs(pr_run(head_sha=MAIN))}, id="a run of another head"),
        pytest.param({"runs": runs(pr_run(display_title="No commit"))}, id="a title without commit"),
        pytest.param({"runs": runs(pr_run(display_title=f"{TESTED} first"))}, id="commit not at the end"),
        pytest.param({"runs": runs(pr_run(head_repository={"full_name": FORK}))}, id="a run of a fork"),
        pytest.param({"runs": runs(pr_run(head_repository=None))}, id="a run of a fork that was deleted"),
        pytest.param(
            {"head": commit(OTHER_TREE, MAIN), "runs": runs(pr_run(event="workflow_dispatch"))},
            id="a run by hand of a branch behind main",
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


def test_only_the_commit_ci_yml_puts_at_the_end_of_the_title_counts(tmp_path: Path) -> None:
    """The author of the pull request writes what comes before it: a commit there, with the right tree, was not tested."""
    really = "e" * 40
    github = answers(runs=runs(pr_run(display_title=f"Cut the CI time · {TESTED} · {really}")))
    path = f"repos/{REPO}/git/commits/{really}"
    assert proved(tmp_path, github | {path: commit(OTHER_TREE, MAIN, HEAD)}) == []
    assert proved(tmp_path, github | {path: commit(TREE, MAIN, HEAD)}) == ["docs", "python"]


@pytest.mark.parametrize("event", ["push", "workflow_dispatch", "schedule"])
def test_a_run_of_the_commit_itself_proves_it(tmp_path: Path, event: str) -> None:
    """It tested the head as it is, whatever its title says; with a pull request run beside it, the two add up."""
    own = {"own_runs": runs(own_run(event=event)), "own_jobs": jobs(web="success", docs="skipped")}
    assert proved(tmp_path, answers(**own)) == ["docs", "python", "web"]


def test_a_run_by_hand_of_the_merged_head_proves_the_same_tree(tmp_path: Path) -> None:
    """The head has the tree of the merge when it already carried `main`."""
    assert proved(tmp_path, answers(runs=runs(pr_run(event="workflow_dispatch", display_title="ci")))) == [
        "docs",
        "python",
    ]


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out"])
def test_the_newest_result_of_a_job_decides(tmp_path: Path, conclusion: str) -> None:
    """A later result that did not end well takes the proof back, for the jobs that have it and no other."""
    own = {"own_runs": runs(own_run(conclusion=conclusion))}
    later = own | {"own_jobs": jobs(at="00:00:08", python=conclusion, docs="skipped")}
    assert proved(tmp_path, answers(**later)) == ["docs"]
    earlier = own | {"own_jobs": jobs(day=YESTERDAY, python=conclusion, docs="skipped")}
    assert proved(tmp_path, answers(**earlier)) == ["docs", "python"]


def test_a_green_run_again_does_not_hide_a_newer_red(tmp_path: Path) -> None:
    """Running one job of an older green run again restarts the run, not the jobs it did not run."""
    partly = jobs(python="success", docs="success")
    partly["jobs"] += jobs(at="00:00:09", web="success")["jobs"]
    github = answers(
        runs=runs(pr_run(run_started_at=f"{TODAY}T00:00:09Z")),
        jobs=partly,
        own_runs=runs(own_run(conclusion="failure", run_started_at=f"{TODAY}T00:00:05Z")),
        own_jobs=jobs(at="00:00:05", python="failure"),
    )
    assert proved(tmp_path, github) == ["docs", "web"]
    code, verdicts = asked(tmp_path, github, "python")
    assert code == SETTLED
    assert verdicts["python"][:3] == ["failed", f"{TODAY}T00:00:05Z", "https://run/8"]


def test_of_two_results_that_started_together_the_doubt_wins(tmp_path: Path) -> None:
    """GitHub counts in seconds: with no order between them, nothing is proved."""
    tie = {"own_runs": runs(own_run(conclusion="failure")), "own_jobs": jobs(python="failure")}
    assert proved(tmp_path, answers(**tie)) == ["docs"]


def test_a_green_job_of_a_red_run_proves_nothing(tmp_path: Path) -> None:
    """The run is red until its failed jobs are run again."""
    red = {"runs": runs(pr_run(conclusion="failure")), "jobs": jobs(python="success", docs="failure")}
    assert proved(tmp_path, answers(**red)) == []


def test_audit_proves_the_tree_only_on_the_day_it_ran(tmp_path: Path) -> None:
    """The deadlines of its exceptions count in UTC days; the other jobs have no age."""
    old = jobs(day=YESTERDAY, python="success", audit="success")
    assert proved(tmp_path, answers(jobs=jobs(python="success", audit="success"))) == ["audit", "python"]
    assert proved(tmp_path, answers(jobs=old)) == ["python"]


# --- the gate's question ----------------------------------------------------------------------------

SETTLED, NO_RUN, ASK_AGAIN = 0, 1, 75


def asked(tmp_path: Path, github: dict[str, object], *pillars: str) -> tuple[int, dict[str, list[str]]]:
    """The exit code for the gate and, for each pillar it asked about, the state, the start, the run and why."""
    result = ask(tmp_path, github, "--pillars", ",".join(pillars))
    lines = [line.split(" ", 4) for line in result.stdout.splitlines()]
    assert [line[0] for line in lines] == list(pillars), result.stderr
    return result.returncode, {line[0]: line[1:] for line in lines}


def test_the_gate_gets_a_verdict_for_each_pillar_it_asks_about(tmp_path: Path) -> None:
    """Proved, failed, or not proved with the reason; the jobs it did not ask about are left out."""
    red = {
        "runs": runs(pr_run(conclusion="failure")),
        "jobs": jobs(python="failure", docs="success", desktop="timed_out", web="skipped"),
        "own_runs": runs(own_run()),
        "own_jobs": jobs(at="00:00:08", docs="success", mobile="cancelled"),
    }
    code, verdicts = asked(tmp_path, answers(**red), "python", "docs", "desktop", "mobile", "web", "android")
    assert code == SETTLED
    start = f"{TODAY}T00:00:01Z"
    assert verdicts["docs"][:3] == ["proved", f"{TODAY}T00:00:08Z", "https://run/8"]
    assert verdicts["python"][:3] == ["failed", start, "https://run/7"]
    assert verdicts["desktop"] == ["unproved", start, "https://run/7", "the job ended in timed_out, the run in failure"]
    assert verdicts["mobile"][0] == "unproved"
    assert verdicts["web"] == verdicts["android"] == ["unproved", "-", "-", "no run of this tree ran the job"]


def test_the_gate_asks_again_while_a_run_of_the_tree_is_going(tmp_path: Path) -> None:
    """The run that is going may take back what an older one proved: until it ends there is no verdict."""
    going = {"own_runs": runs(own_run(status="queued", conclusion=None))}
    code, verdicts = asked(tmp_path, answers(**going), "docs", "web")
    assert code == ASK_AGAIN
    assert verdicts["docs"] == verdicts["web"] == ["unproved", "-", "-", "https://run/8 has not ended"]


@pytest.mark.parametrize(
    "changes",
    [
        {"runs": runs()},
        {"runs": runs(pr_run(head_repository={"full_name": FORK}))},
        {"tested": commit(OTHER_TREE, MAIN, HEAD)},
    ],
)
def test_the_gate_knows_when_no_run_tested_the_tree(tmp_path: Path, changes: dict[str, object]) -> None:
    """The run may still be about to start, or will never come: the gate waits less for it."""
    code, verdicts = asked(tmp_path, answers(**changes), "docs")
    assert code == NO_RUN
    assert verdicts["docs"][0] == "unproved"


@pytest.mark.parametrize("missing", ["pushed", "tested", "runs", "own_runs", "jobs"])
def test_the_gate_asks_again_when_github_does_not_answer(tmp_path: Path, missing: str) -> None:
    """No answer is not a proof, and not a refusal either."""
    code, verdicts = asked(tmp_path, answers(**{missing: None}), "docs")
    assert code == ASK_AGAIN
    assert verdicts["docs"] == ["unproved", "-", "-", "GitHub did not answer"]


@pytest.mark.parametrize("cut", ["runs", "jobs"])
def test_a_list_github_did_not_send_whole_proves_nothing(tmp_path: Path, cut: str) -> None:
    """A newer red may be in what was not listed, and asking again would list the same."""
    whole = answers()
    paths = {"runs": f"repos/{REPO}/actions/workflows/ci.yml/runs {HEAD}", "jobs": f"repos/{REPO}/actions/runs/7/jobs"}
    path = paths[cut]
    listing = whole[path]
    assert isinstance(listing, dict)
    github = whole | {path: listing | {"total_count": 101}}
    assert proved(tmp_path, github) == []
    code, verdicts = asked(tmp_path, github, "docs")
    assert code == SETTLED
    assert verdicts["docs"][0] == "unproved"
    assert "of 101" in verdicts["docs"][3]


# --- a newest result that is not known yet ----------------------------------------------------------

# The push run that asks: of the pushed commit itself, listed with the others and not ended.
ASKING = {"id": 9, "event": "push", "status": "in_progress", "conclusion": None, "html_url": "https://run/9"}
RUNNER = {"GITHUB_RUN_ID": "9", "GITHUB_RUN_ATTEMPT": "1"}


def test_the_run_that_asks_does_not_count_against_itself(tmp_path: Path) -> None:
    """It is always going while it asks: counted, the push would never prove anything."""
    github = answers(own_runs=runs(own_run(**ASKING)))
    assert proved(tmp_path, github, RUNNER) == ["docs", "python"]
    # Only the run the runner names is left out.
    assert proved(tmp_path, github, RUNNER | {"GITHUB_RUN_ID": "10"}) == []
    assert proved(tmp_path, github) == []


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting", "pending", "requested"])
def test_an_older_green_proves_nothing_while_a_red_is_run_again(tmp_path: Path, status: str) -> None:
    """The run being run again lists no result yet: neither path may take the older one in its place."""
    again = own_run(status=status, conclusion=None)
    github = answers(own_runs=runs(again, own_run(**ASKING)))
    assert proved(tmp_path, github, RUNNER) == []
    code, verdicts = asked(tmp_path, github, "python")
    assert code == ASK_AGAIN
    assert verdicts["python"][0] == "unproved"


def test_an_older_green_does_not_outlive_a_newer_red(tmp_path: Path) -> None:
    """Once the red has ended, it decides its job on both paths."""
    github = answers(own_runs=runs(own_run(conclusion="failure")), own_jobs=jobs(at="00:00:08", python="failure"))
    assert proved(tmp_path, github, RUNNER) == ["docs"]
    code, verdicts = asked(tmp_path, github, "python")
    assert code == SETTLED
    assert verdicts["python"][0] == "failed"


def test_a_run_that_is_run_again_proves_nothing_to_itself(tmp_path: Path) -> None:
    """It has not ended, so the red of its earlier attempt is not read: an older green must not stand in for it."""
    red = listed(jobs(at="00:00:09", python="failure"), jobs(at="00:00:10", attempt=2, changes="success"))
    github = answers(own_runs=runs(own_run(**ASKING))) | {f"repos/{REPO}/actions/runs/9/jobs": red}
    assert proved(tmp_path, github, RUNNER | {"GITHUB_RUN_ATTEMPT": "2"}) == []


# --- the attempts of a run --------------------------------------------------------------------------


@pytest.mark.parametrize("ended", ["cancelled", "failure"])
def test_a_run_again_that_skips_a_job_does_not_hide_its_red(tmp_path: Path, ended: str) -> None:
    """The second attempt stopped in `changes`: the red of the first is still the newest result of the job."""
    attempts = listed(
        jobs(at="00:00:08", changes="success", python="failure", docs="skipped"),
        jobs(at="00:00:09", attempt=2, changes=ended, python="skipped", docs="skipped"),
    )
    github = answers(own_runs=runs(own_run(run_attempt=2, conclusion=ended)), own_jobs=attempts)
    assert proved(tmp_path, github, RUNNER) == ["docs"]
    code, verdicts = asked(tmp_path, github, "python", "docs")
    assert code == SETTLED
    assert verdicts["python"] == ["failed", f"{TODAY}T00:00:08Z", "https://run/8", "the job failed"]
    assert verdicts["docs"][0] == "proved"


def test_a_job_kept_by_a_run_again_counts_once_with_its_own_start(tmp_path: Path) -> None:
    """GitHub lists it again in the new attempt, with the start it had; the job that did run again is newer."""
    attempts = listed(
        jobs(python="failure", docs="success"),
        jobs(attempt=2, docs="success"),
        jobs(at="00:00:09", attempt=2, python="success"),
    )
    again = {"runs": runs(pr_run(run_attempt=2, run_started_at=f"{TODAY}T00:00:09Z")), "jobs": attempts}
    assert proved(tmp_path, answers(**again)) == ["docs", "python"]
    # A red between the two attempts is newer than the job that was kept, and older than the one that ran.
    red = {"own_runs": runs(own_run(conclusion="failure"))}
    red |= {"own_jobs": jobs(at="00:00:05", docs="failure", python="failure")}
    github = answers(**again, **red)
    assert proved(tmp_path, github) == ["python"]
    code, verdicts = asked(tmp_path, github, "python", "docs")
    assert code == SETTLED
    assert verdicts["python"][:3] == ["proved", f"{TODAY}T00:00:09Z", "https://run/7"]
    assert verdicts["docs"][:3] == ["failed", f"{TODAY}T00:00:05Z", "https://run/8"]


def test_the_jobs_of_every_attempt_count_for_a_cut_list(tmp_path: Path) -> None:
    """The latest attempt alone would fit; the red may be among the jobs of the others that were not listed."""
    attempts = listed(jobs(python="success"), jobs(at="00:00:09", attempt=2, python="success"))
    github = answers(runs=runs(pr_run(run_attempt=2)), jobs=attempts | {"total_count": 101})
    assert proved(tmp_path, github) == []
    code, verdicts = asked(tmp_path, github, "python")
    assert code == SETTLED
    assert verdicts["python"] == ["unproved", "-", "-", "GitHub listed only 2 of 101 jobs"]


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
