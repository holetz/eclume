# ruff: noqa: INP001  # loose script, called by the `changes` job of ci.yml; deploy/ is not a package
"""The CI jobs a push to `main` does not need to run: the pull request already passed them on this same tree.

Usage: python3 deploy/ci_proof.py --repo <owner/name> --sha <pushed commit>

Prints `jobs=<JSON list>` for $GITHUB_OUTPUT and, on stderr, what each job rests on. A green `ci.yml`
run of the merged head counts when the commit it tested (GitHub's test merge, which ends the title of
the run) has the tree of the pushed one; from it, only the jobs that ended in `success` are proved: one
the path filter skipped there proved nothing. Without an answer from GitHub, nothing is proved.
Contract: docs/standards/code/monorepo.md.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from typing import Any

TESTED = re.compile(r" · ([0-9a-f]{40})\Z")


def _api(path: str) -> Any:  # noqa: ANN401 — any JSON
    command = ["gh", "api", path]
    return json.loads(subprocess.run(command, check=True, capture_output=True, text=True).stdout)  # noqa: S603


def _tested_tree(repo: str, run: dict[str, Any], head: str) -> str | None:
    """The tree this green pull request run tested for the head, or None when the run does not say."""
    title = TESTED.search(run["display_title"])
    if title is None or (run["event"], run["conclusion"], run["head_sha"]) != ("pull_request", "success", head):
        return None
    commit = _api(f"repos/{repo}/git/commits/{title[1]}")
    merged = [parent["sha"] for parent in commit["parents"][1:]]
    return commit["tree"]["sha"] if head in merged else None


def proved_jobs(repo: str, sha: str) -> dict[str, str]:
    """The jobs that passed on the tree of `sha` in a pull request it merges, each with the run that shows it."""
    pushed = _api(f"repos/{repo}/git/commits/{sha}")
    proved: dict[str, str] = {}
    for head in [parent["sha"] for parent in pushed["parents"][1:]]:
        query = f"event=pull_request&status=success&head_sha={head}&per_page=100"
        for run in _api(f"repos/{repo}/actions/workflows/ci.yml/runs?{query}")["workflow_runs"]:
            if _tested_tree(repo, run, head) != pushed["tree"]["sha"]:
                continue
            jobs = _api(f"repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
            proved |= {job["name"]: run["html_url"] for job in jobs if job["conclusion"] == "success"}
    proved.pop("changes", None)
    return proved


def main() -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--sha", required=True)
    args = parser.parse_args()
    try:
        proved = proved_jobs(args.repo, args.sha)
    except (OSError, subprocess.CalledProcessError, ValueError, LookupError, TypeError) as error:
        sys.stderr.write(f"No proof looked up, every job the filter asks for runs: {error!r}\n")
        proved = {}
    for job, url in sorted(proved.items()):
        sys.stderr.write(f"{job}: passed on this same tree in {url}\n")
    sys.stdout.write(f"jobs={json.dumps(sorted(proved))}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
