# ruff: noqa: INP001  # loose script, called by the `changes` job of ci.yml; deploy/ is not a package
"""What the CI runs prove of the tree of a commit, stdlib and `gh` only.

Usage: python3 deploy/ci_proof.py --repo <owner/name> --sha <commit> [--day <UTC day>]

Prints `jobs=<JSON list>` for $GITHUB_OUTPUT, the jobs a push to `main` does not need to run because they
already passed on its tree, and, on stderr, what each one rests on. Without an answer from GitHub,
nothing is proved.

A run of `ci.yml` counts when its head is the commit, or one the commit merges, it tested the same git
tree and the head belongs to this repository. What a run says about itself, its title included, comes
from the `ci.yml` of the head, so one whose head is in a fork counts for nothing. The newest run where a
job was not skipped decides that job: proved only if the job and the run ended in `success`, and `audit`
only on the UTC day it ran.
Contract: docs/standards/code/monorepo.md.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from typing import Any, NamedTuple

from gate import PROVED_FOR_THE_DAY

TESTED = re.compile(r" · ([0-9a-f]{40})\Z")
# These events run on the head as it is; `pull_request` runs on GitHub's test merge, which the run only
# names in its title.
ON_THE_HEAD = ("push", "workflow_dispatch", "schedule")


class Verdict(NamedTuple):
    """How a job ended on the tree: `proved`, `failed` or `unproved`, when it started, where, and why."""

    state: str
    at: str
    url: str
    reason: str


def _api(path: str) -> Any:  # noqa: ANN401 — any JSON
    command = ["gh", "api", path]
    return json.loads(subprocess.run(command, check=True, capture_output=True, text=True).stdout)  # noqa: S603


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
        for run in _api(f"repos/{repo}/actions/workflows/ci.yml/runs?head_sha={head}&per_page=100")["workflow_runs"]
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
    """The verdict of each job that some completed run did not skip."""
    found: dict[str, Verdict] = {}
    for run in runs:
        if run["status"] != "completed":
            continue
        for job in _api(f"repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]:
            if job["conclusion"] != "skipped":
                found.setdefault(job["name"], _verdict(run, job, day))
    found.pop("changes", None)
    return found


def main() -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--day", default=f"{datetime.now(UTC):%Y-%m-%d}")
    args = parser.parse_args()
    try:
        found = verdicts(args.repo, runs_of_the_tree(args.repo, args.sha), args.day)
    except (OSError, subprocess.CalledProcessError, ValueError, LookupError, TypeError, AttributeError) as error:
        sys.stderr.write(f"No proof looked up, every job the filter asks for runs: {error!r}\n")
        found = {}
    for job, verdict in sorted(found.items()):
        sys.stderr.write(f"{job}: {verdict.state}, {verdict.reason}: {verdict.url}\n")
    proved = sorted(job for job, verdict in found.items() if verdict.state == "proved")
    sys.stdout.write(f"jobs={json.dumps(proved)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
