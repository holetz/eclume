# ruff: noqa: INP001  # loose script, called by the `changes` job of ci.yml and by gate-host.sh; deploy/ is not a package
"""What the CI runs prove of the tree of a commit, stdlib and `gh` only.

Usage: python3 deploy/ci_proof.py --repo <owner/name> --sha <commit> [--day <UTC day>] [--pillars a,b]

For a push to `main`: prints `jobs=<JSON list>` for $GITHUB_OUTPUT, the jobs it does not need to run
because they already passed on its tree, and, on stderr, what each one rests on. Without an answer from
GitHub, nothing is proved. Nothing is proved either while another run of the tree has not ended (GITHUB_RUN_ID
names the asking one, which does not count against itself), nor when the asking run is being run again
(GITHUB_RUN_ATTEMPT): in both, the newest result of a job may not be known yet.

For the host gate (`--pillars`): prints `<pillar> <state> <start> <run> <reason>` for each one, with the
state `proved`, `failed` or `unproved` and `-` for what there is not. Exits 0 when the answer is final, 1
when no run tested this tree and 75 when a run is still going or GitHub did not answer: in these two no
pillar is proved, and asking again may change it.

A run of `ci.yml` counts when its head is the commit, or one the commit merges, it tested the same git
tree and the head belongs to this repository. What a run says about itself, its title included, comes
from the `ci.yml` of the head, so one whose head is in a fork counts for nothing. Of the results of a job
that was not skipped, in every attempt of these runs, the one that started last decides it: proved only if
the job and its run ended in `success`, and `audit` only on the UTC day it ran. When GitHub has more runs or
jobs than it listed, nothing is proved.
Contract: docs/standards/code/monorepo.md.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from typing import Any, NamedTuple

from gate import PROVED_FOR_THE_DAY

TESTED = re.compile(r" · ([0-9a-f]{40})\Z")
ASK_AGAIN = 75
# `gh` failed, or answered something of another shape.
NO_ANSWER = (OSError, subprocess.CalledProcessError, ValueError, LookupError, TypeError, AttributeError)
# These events run on the head as it is; `pull_request` runs on GitHub's test merge, which the run only
# names in its title.
ON_THE_HEAD = ("push", "workflow_dispatch", "schedule")


class CutListingError(ValueError):
    """GitHub has more than it listed: no verdict can stand on part of the runs or of the jobs."""


class Verdict(NamedTuple):
    """How a job ended on the tree: `proved`, `failed` or `unproved`, when it started, where, and why."""

    state: str
    at: str
    url: str
    reason: str


def _api(path: str) -> Any:  # noqa: ANN401 — any JSON
    command = ["gh", "api", path]
    return json.loads(subprocess.run(command, check=True, capture_output=True, text=True).stdout)  # noqa: S603


def _listed(path: str, key: str) -> list[dict[str, Any]]:
    """The list under `key`, only when it is all GitHub has."""
    answer = _api(path)
    items = answer[key]
    if answer.get("total_count", 0) > len(items):
        msg = f"GitHub listed only {len(items)} of {answer['total_count']} {key}"
        raise CutListingError(msg)
    return items


def _tested_tree(repo: str, run: dict[str, Any], head: str) -> str | None:
    """The tree this run of the head tested, or None when nothing GitHub filled in shows it."""
    if (run["head_repository"] or {}).get("full_name") != repo or run["head_sha"] != head:
        return None
    if run["event"] in ON_THE_HEAD:
        return _api(f"repos/{repo}/git/commits/{head}")["tree"]["sha"]
    title = TESTED.search(run["display_title"])
    if run["event"] != "pull_request" or title is None:
        return None
    commit = _api(f"repos/{repo}/git/commits/{title[1]}")
    merged = [parent["sha"] for parent in commit["parents"][1:]]
    return commit["tree"]["sha"] if head in merged else None


def runs_of_the_tree(repo: str, sha: str) -> list[dict[str, Any]]:
    """The runs that tested the tree of `sha`, on it or on a commit it merges, newest first."""
    commit = _api(f"repos/{repo}/git/commits/{sha}")
    runs = [
        run
        for head in [sha, *(parent["sha"] for parent in commit["parents"][1:])]
        for run in _listed(f"repos/{repo}/actions/workflows/ci.yml/runs?head_sha={head}&per_page=100", "workflow_runs")
        if _tested_tree(repo, run, head) == commit["tree"]["sha"]
    ]
    return sorted(runs, key=lambda run: run["run_started_at"], reverse=True)


def _verdict(run: dict[str, Any], job: dict[str, Any], day: str) -> Verdict:
    ran = job["started_at"][:10]
    if job["name"] in PROVED_FOR_THE_DAY and ran != day:
        state, reason = "unproved", f"ran on {ran} and holds only for that UTC day"
    elif job["conclusion"] == "failure":
        state, reason = "failed", "the job failed"
    elif (run["conclusion"], job["conclusion"]) != ("success", "success"):
        state, reason = "unproved", f"the job ended in {job['conclusion']}, the run in {run['conclusion']}"
    else:
        state, reason = "proved", "passed on this same tree"
    return Verdict(state, job["started_at"], run["html_url"], reason)


def verdicts(repo: str, runs: list[dict[str, Any]], day: str) -> dict[str, Verdict]:
    """The verdict of each job that some completed run did not skip, by its result that started last."""
    found: dict[str, Verdict] = {}
    for run in runs:
        if run["status"] != "completed":
            continue
        # Without the filter GitHub lists only the latest attempt, and a red of an earlier one would be gone.
        for job in _listed(f"repos/{repo}/actions/runs/{run['id']}/jobs?filter=all&per_page=100", "jobs"):
            if job["conclusion"] == "skipped":
                continue
            verdict = _verdict(run, job, day)
            # A run again lists the jobs it does not run once more, with the start they had: the same verdict.
            last = found.setdefault(job["name"], verdict)
            # With no order between two, the doubt wins.
            if (verdict.at, verdict.state != "proved") > (last.at, last.state != "proved"):
                found[job["name"]] = verdict
    found.pop("changes", None)
    return found


def _proof_for_the_push(repo: str, sha: str, day: str) -> dict[str, Verdict]:
    """The verdicts the push may skip jobs on: none while a newest result may not be known yet."""
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    if attempt != "1":
        # Only runs that ended are read, and this one did not: its earlier attempt may hold the newest red.
        sys.stderr.write(f"Attempt {attempt} of this run, nothing is proved: every job the filter asks for runs\n")
        return {}
    runs = runs_of_the_tree(repo, sha)
    asking = os.environ.get("GITHUB_RUN_ID", "")
    going = [run["html_url"] for run in runs if run["status"] != "completed" and str(run["id"]) != asking]
    if going:
        sys.stderr.write(f"{going[0]} has not ended, nothing is proved: every job the filter asks for runs\n")
        return {}
    return verdicts(repo, runs, day)


def _answer_the_gate(repo: str, sha: str, day: str, pillars: list[str]) -> int:
    code, reason, found = 0, "no run of this tree ran the job", {}
    try:
        runs = runs_of_the_tree(repo, sha)
        going = [run["html_url"] for run in runs if run["status"] != "completed"]
        if going:
            code, reason = ASK_AGAIN, f"{going[0]} has not ended"
        elif runs:
            found = verdicts(repo, runs, day)
        else:
            code, reason = 1, "no CI run tested this tree"
    except CutListingError as error:
        # Final: asking again would list the same.
        sys.stderr.write(f"{error}\n")
        reason = str(error)
    except NO_ANSWER as error:
        sys.stderr.write(f"{error!r}\n")
        code, reason = ASK_AGAIN, "GitHub did not answer"
    for pillar in pillars:
        sys.stdout.write(" ".join([pillar, *found.get(pillar, Verdict("unproved", "-", "-", reason))]) + "\n")
    return code


def main() -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--day", default=f"{datetime.now(UTC):%Y-%m-%d}")
    parser.add_argument("--pillars", default="")
    args = parser.parse_args()
    if args.pillars:
        return _answer_the_gate(args.repo, args.sha, args.day, args.pillars.split(","))
    try:
        found = _proof_for_the_push(args.repo, args.sha, args.day)
    except NO_ANSWER as error:
        sys.stderr.write(f"No proof looked up, every job the filter asks for runs: {error!r}\n")
        found = {}
    for job, verdict in sorted(found.items()):
        sys.stderr.write(f"{job}: {verdict.state}, {verdict.reason}: {verdict.url}\n")
    proved = sorted(job for job, verdict in found.items() if verdict.state == "proved")
    sys.stdout.write(f"jobs={json.dumps(proved)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
