"""`cq git release proof [--commit <rev>]` — did the CI already judge the content of a commit, and did
it judge the same content more than once?

Git says what is the same content; the host says which runs happened on it. No log is read.

* **Content** is the commit, plus the head of the PR it merged when both hold: the two trees are
  equal, and the primary before the merge was already in the head. Then every older base was in it
  too, so whichever merge a run of that PR checked out had this same tree.
* **A run counts** when it checked that content out: a push, a manual, a scheduled or a merge-queue
  run of one of those commits, or a run of the PR itself. A PR whose head also went to another base is
  left out, because its runs cannot be told apart.
* **`proved`** needs every check the primary requires (`required_checks.py`; the blocking build
  policies on Azure DevOps) to have ended well in a run that counts, and no run that counts to have
  ended red. A green run of a workflow nobody requires proves nothing, and with no required check the
  answer is `unknown`: nothing says which run is the gate.
* **A cancelled or unfinished run can hide a red.** A job that ended red in one that counts makes the content
  `not-proved`, and the run enters `red` with those `jobs`. On GitHub every attempt is read and a job is
  judged by the last one that ended it, because a re-run cancelled before the job, or still running,
  answered nothing about the earlier red. Jobs not read whole are `unknown`. On Azure DevOps the list names no
  job, so a cancelled or unfinished build that counts is `unknown`.
* **A summary of a cancellation is not a red.** In a cancelled run, a red job that started after a cancelled
  job of the same attempt ended only told of the cancellation, as a summary job that always runs does. With
  a time missing, or equal times, it stays red. A job stopped by its own timeout also ends `cancelled`, so a
  later job that depends on it, runs anyway and really fails may be excused: accepted, because a green run of
  every required check is still needed to prove.
* **`repeated`** lists each workflow that ended green on the content more than once, by push or PR,
  with the minutes of each run. It does not depend on the verdict.

`state` is `proved`, `not-proved` or `unknown` (the host did not answer, or not enough); `reasons`
says why for the last two. Without `--commit` it judges the last merge into the primary of the remote,
which is what a promotion or a PR put there; the release asks about `HEAD`. It fetches the remote and
writes nothing else.

Exit 0 proved · 1 not proved or unknown · 2 refusal."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from urllib.parse import quote

from quenching.common.config import GitFlowRefusal, check_flow_branches, load_config, origin_remote
from quenching.common.git import _git, _git_run
from quenching.common.output import FINDINGS, OK, REFUSAL, emit, emit_err
from quenching.common.remote import azure_target
from quenching.git import build_policy, required_checks
from quenching.git.base import branch_flow
from quenching.git.pull import _tool as _host_tool

PAGE = 100
AZURE_TOP = 200
RED = ("failure", "timed_out", "startup_failure", "failed")
GREEN = ("success", "succeeded")
CANCELLED = ("cancelled", "canceled")
OWN_EVENTS = ("push", "workflow_dispatch", "schedule", "merge_group",
              "individualCI", "batchedCI", "manual")
PR_EVENTS = ("pull_request", "pullRequest")
AUTOMATIC = ("push", "individualCI", "batchedCI", *PR_EVENTS)
_PR_RE = re.compile(r"^(?:Merge pull request #|Merged PR )(\d+)")


class Unanswered(Exception):
    """The host did not answer something the verdict needs."""


def _tool(cwd: str, *argv: str) -> tuple[int, str, str]:
    return _host_tool(argv[0], *argv[1:])


def _json(argv: list[str], what: str):
    code, out, err = _tool("", *argv)
    if code != 0:
        said = (err or out).strip().splitlines()
        raise Unanswered(f"{what}: {said[-1] if said else f'{argv[0]} exited {code}'}")
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        raise Unanswered(f"{what}: {argv[0]} returned an unreadable payload") from None


def _when(stamp: object) -> datetime:
    return datetime.fromisoformat(re.sub(r"\.\d+", "", str(stamp)).replace("Z", "+00:00"))


def _minutes(start: object, end: object) -> float | None:
    try:
        begun, ended = _when(start), _when(end)
    except ValueError:
        return None
    return round((ended - begun).total_seconds() / 60, 1)


def content_of(repo: str, sha: str) -> dict:
    """`{commit, tree, head, pr}`: `head` is the merged PR's, when it holds this same content."""
    tree = _git(repo, "rev-parse", f"{sha}^{{tree}}").strip()
    line, _, subject = _git(repo, "log", "-1", "--format=%P%x1f%s", sha).strip().partition("\x1f")
    parents = line.split()
    named = _PR_RE.match(subject)
    head = None
    if (len(parents) == 2 and _git(repo, "rev-parse", f"{parents[1]}^{{tree}}").strip() == tree
            and _git_run(repo, "merge-base", "--is-ancestor", parents[0], parents[1])[0] == 0):
        head = parents[1]
    return {"commit": sha, "tree": tree, "head": head, "pr": int(named.group(1)) if named else None}


def _run(rid: object, workflow: str, event: str, commit: str, status: bool, conclusion: object,
         start: object, end: object) -> dict:
    return {"id": rid, "workflow": workflow, "event": event, "commit": commit, "completed": status,
            "conclusion": conclusion, "minutes": _minutes(start, end) if status else None}


def _told_of_the_cancellation(job: dict, jobs: list[dict]) -> bool:
    """Whether the job started after a cancelled job of its attempt ended. Without both times, no."""
    ends = [_when(other["completed_at"]) for other in jobs
            if other.get("conclusion") in CANCELLED and other.get("completed_at")
            and other.get("run_attempt") == job.get("run_attempt")]
    return bool(ends and job.get("started_at")) and _when(job["started_at"]) > min(ends)


def _ending(run: dict) -> str:
    return f"ended {run['conclusion']}" if run["completed"] else "is not finished"


class GitHub:
    """Runs by commit, and the jobs of a run by the name a required check carries."""

    def __init__(self, repo: str, primary: str):
        self.repo, self.primary = repo, primary

    def _api(self, path: str, what: str):
        return _json(["gh", "api", f"repos/{{owner}}/{{repo}}/{path}"], what)

    def required(self) -> list[str]:
        row = required_checks.read(_tool, self.repo, "gh", self.primary)
        if row["state"] == "unreadable":
            raise Unanswered(f"the required checks of {self.primary}: {row['why']}")
        return row["contexts"]

    def _only_into_primary(self, number: int, head: str) -> bool:
        pull = self._api(f"pulls/{number}", f"PR {number}")
        source = pull.get("head") or {}
        owner = ((source.get("repo") or {}).get("owner") or {}).get("login")
        if source.get("sha") != head or not owner:
            return False
        ref = quote(f"{owner}:{source['ref']}", safe="")
        same = self._api(f"pulls?state=all&head={ref}&per_page={PAGE}", f"the PRs of {source['ref']}")
        return len(same) < PAGE and all((p.get("base") or {}).get("ref") == self.primary
                                        for p in same if (p.get("head") or {}).get("sha") == head)

    def runs(self, content: dict) -> list[dict]:
        found, from_pr = [], None
        for commit in filter(None, (content["commit"], content["head"])):
            page = self._api(f"actions/runs?head_sha={commit}&per_page={PAGE}", f"the runs of {commit[:9]}")
            if page.get("total_count", 0) > PAGE:
                raise Unanswered(f"the runs of {commit[:9]}: more than {PAGE}")
            for row in page.get("workflow_runs") or []:
                event = row.get("event")
                if event in PR_EVENTS:
                    if commit != content["head"] or content["pr"] is None:
                        continue
                    if from_pr is None:
                        from_pr = self._only_into_primary(content["pr"], commit)
                    if not from_pr:
                        continue
                elif event not in OWN_EVENTS:
                    continue
                found.append(_run(row["id"], str(row["path"]).split("@")[0], event, commit,
                                  row.get("status") == "completed", row.get("conclusion"),
                                  row.get("run_started_at"), row.get("updated_at")))
        return found

    def red_jobs(self, run: dict) -> list[str]:
        """The jobs of a cancelled or unfinished run whose last attempt that ended them ended them red."""
        what = f"the jobs of run {run['id']}, {_ending(run)}"
        page = self._api(f"actions/runs/{run['id']}/jobs?filter=all&per_page={PAGE}", what)
        jobs = page.get("jobs") if isinstance(page, dict) else None
        if not isinstance(jobs, list) or page.get("total_count") != len(jobs):
            raise Unanswered(f"{what}: the list did not come whole")
        cancelled = run["completed"] and run["conclusion"] in CANCELLED
        last: dict[str, tuple[int, bool]] = {}
        for job in jobs:
            if job.get("conclusion") in (*GREEN, *RED):
                if cancelled and job["conclusion"] in RED and _told_of_the_cancellation(job, jobs):
                    continue
                name, ended = str(job.get("name")), (job.get("run_attempt") or 0, job["conclusion"] in RED)
                last[name] = max(last.get(name, ended), ended)
        return sorted(name for name, (_attempt, red) in last.items() if red)

    def passed(self, runs: list[dict], wanted: list[str]) -> set[str]:
        """The required checks a completed run holds green. A skipped job satisfies GitHub's own
        rule and judges nothing, so it is not one."""
        good: set[str] = set()
        for run in runs:
            if not run["completed"] or set(wanted) <= good:
                continue
            page = self._api(f"actions/runs/{run['id']}/jobs?per_page={PAGE}", f"the jobs of run {run['id']}")
            good |= {job.get("name") for job in page.get("jobs") or [] if job.get("conclusion") in GREEN}
        return good


class Azure:
    """Builds since the content's commit date, and the pipelines the primary's build policies name."""

    def __init__(self, repo: str, primary: str, url: str):
        self.repo, self.primary, self.url = repo, primary, url
        self.verdict = build_policy.read(_tool, repo, url, primary)

    def required(self) -> list[str]:
        if self.verdict["state"] == "unreadable":
            raise Unanswered(f"the build policies of {self.primary}: {self.verdict['why']}")
        return [str(n) for n in self.verdict.get("definitions", [])]

    def runs(self, content: dict) -> list[dict]:
        repository = self.verdict.get("repositoryId")
        if not repository:
            raise Unanswered(f"the builds: {self.verdict.get('why') or 'the repository has no id'}")
        org, project, _name = azure_target(self.url)
        born = int(_git(self.repo, "log", "-1", "--format=%ct", content["head"] or content["commit"]))
        since = datetime.fromtimestamp(born, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        page = _json(["az", "rest", "--method=get", f"--resource={build_policy.AZURE_DEVOPS_RESOURCE}",
                      f"--url={org}/{quote(project, safe='')}/_apis/build/builds?repositoryId={repository}"
                      f"&repositoryType=TfsGit&minTime={since}&queryOrder=queueTimeAscending"
                      f"&$top={AZURE_TOP}&api-version=7.1", "--output=json"], "the builds")
        rows = page.get("value") if isinstance(page, dict) else None
        if not isinstance(rows, list):
            raise Unanswered("the builds: the list has no `value`")
        if len(rows) >= AZURE_TOP:
            raise Unanswered(f"the builds since {since}: {AZURE_TOP} or more, so the list may be cut")
        found = []
        for row in rows:
            event, commit = row.get("reason"), row.get("sourceVersion")
            if event in PR_EVENTS:
                trigger = row.get("triggerInfo") or {}
                if (content["pr"] is None or row.get("sourceBranch") != f"refs/pull/{content['pr']}/merge"
                        or not content["head"]):
                    continue
                if not trigger.get("pr.sourceSha"):
                    raise Unanswered(f"build {row.get('id')} names no pull request source commit")
                commit = trigger["pr.sourceSha"]
                if commit != content["head"]:
                    continue
            elif event not in OWN_EVENTS or commit not in (content["commit"], content["head"]):
                continue
            definition = row.get("definition") or {}
            found.append({**_run(row.get("id"), str(definition.get("name")), event, commit,
                                 row.get("status") == "completed", row.get("result"),
                                 row.get("startTime"), row.get("finishTime")),
                          "definition": str(definition.get("id"))})
        return found

    def red_jobs(self, run: dict) -> list[str]:
        raise Unanswered(f"build {run['id']} of {run['workflow']} {_ending(run)} on this content, and the "
                         "list of builds does not say how its jobs ended")

    def passed(self, runs: list[dict], wanted: list[str]) -> set[str]:
        return {run["definition"] for run in runs if run["completed"] and run["conclusion"] in GREEN}


def _repeated(runs: list[dict]) -> list[dict]:
    by_workflow: dict[str, list[dict]] = {}
    for run in runs:
        if run["completed"] and run["conclusion"] in GREEN and run["event"] in AUTOMATIC:
            by_workflow.setdefault(run["workflow"], []).append(run)
    return [{"workflow": name, "runs": [{k: r[k] for k in ("id", "event", "commit", "minutes")} for r in rows]}
            for name, rows in sorted(by_workflow.items()) if len(rows) > 1]


def _hidden_red(host: "GitHub | Azure", runs: list[dict]) -> list[dict]:
    """The cancelled and unfinished runs with a red job. One that is found decides, though another did not answer."""
    red, unanswered = [], None
    for run in runs:
        if not run["completed"] or run["conclusion"] in CANCELLED:
            try:
                if jobs := host.red_jobs(run):
                    red.append({**run, "jobs": jobs})
            except Unanswered as exc:
                unanswered = unanswered or exc
    if unanswered and not red:
        raise unanswered
    return red


def judge(host: "GitHub | Azure", content: dict) -> dict:
    """`{state, required, runs, red, repeated, reasons}` of one content."""
    out: dict = {"state": "unknown", "required": [], "runs": [], "red": [], "repeated": [], "reasons": []}
    try:
        out["runs"] = runs = host.runs(content)
        out["repeated"] = _repeated(runs)
        out["red"] = [run for run in runs if run["completed"] and run["conclusion"] in RED]
        out["red"] = out["red"] or _hidden_red(host, runs)
        if out["red"]:
            out["state"] = "not-proved"
            out["reasons"] = [f"run {r['id']} of {r['workflow']} {_ending(r)} on this content"
                              + (f", after its job {', '.join(r['jobs'])} ended red" if r.get("jobs") else "")
                              for r in out["red"]]
            return out
        out["required"] = wanted = host.required()
        if not wanted:
            out["reasons"] = [f"{host.primary} requires no check, so nothing says which run is the gate"]
            return out
        missing = [name for name in wanted if name not in host.passed(runs, wanted)]
    except Unanswered as exc:
        out["reasons"] = [str(exc)]
        return out
    out["state"] = "not-proved" if missing else "proved"
    out["reasons"] = [f"no green run of the required check {name} on this content" for name in missing]
    return out


def _host(repo: str, remote: str, provider: str | None, primary: str) -> "GitHub | Azure | None":
    if remote != "origin":   # `provider` and `gh` both speak of `origin`
        return None
    if provider == "github":
        return GitHub(repo, primary)
    return Azure(repo, primary, origin_remote(repo)) if provider == "azure-boards" else None


def _render(payload: dict) -> str:
    lines = [f"{payload['state']}: {payload['commit'][:9]} (tree {payload['tree'][:9]})"
             + (f", the same content as the PR head {payload['head'][:9]}" if payload["head"] else "")]
    lines += [f"  run {r['id']} {r['workflow']} ({r['event']}): {r['conclusion'] or 'not finished'}"
              for r in payload["runs"]]
    lines += [f"repeated: {row['workflow']} ended green {len(row['runs'])} times on this content ("
              + ", ".join(f"{r['event']} {r['minutes']} min" for r in row["runs"]) + ")"
              for row in payload["repeated"]]
    return "\n".join([*lines, *(f"reason: {reason}" for reason in payload["reasons"])])


def cmd_proof(args) -> int:
    def refused(code: str, message: str, **extra) -> int:
        return emit_err(args.json, {"code": code, "exit": REFUSAL, "message": message, **extra})

    repo = _git(os.getcwd(), "rev-parse", "--show-toplevel").strip()
    if not repo:
        return refused("git-release-no-repo", "not inside a git repository")
    remote = args.remote
    if remote not in _git(repo, "remote").split():
        return refused("git-release-remote-unknown", f"no remote named {remote!r}")
    cfg = load_config(repo)
    try:
        check_flow_branches(cfg)
        primary = branch_flow(repo, cfg, remote=remote)["releaseBranch"]
    except GitFlowRefusal as exc:
        return emit_err(args.json, exc.err)
    code, _out, err = _git_run(repo, "fetch", "--quiet", "--no-tags", "--", remote)
    if code != 0:
        return refused("git-release-fetch-failed", f"could not fetch {remote}: {err.strip()}")
    tip = f"refs/remotes/{remote}/{primary}"
    wanted = args.commit or _git(repo, "rev-list", "--first-parent", "--merges", "-1", tip).strip() or tip
    sha = _git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{wanted}^{{commit}}").strip()
    if not sha:
        return refused("git-release-commit-unknown", f"{wanted!r} is not a commit of this clone")
    content = content_of(repo, sha)
    host = _host(repo, remote, cfg.get("provider"), primary)
    if host is None:
        verdict = {"state": "unknown", "required": [], "runs": [], "red": [], "repeated": [],
                   "reasons": [f"{remote} is not an `origin` on GitHub or Azure DevOps, so no CI was asked"]}
    else:
        verdict = judge(host, content)
    payload = {"ok": verdict["state"] == "proved", "releaseBranch": primary, **content, **verdict}
    emit(args.json, payload, _render(payload))
    return OK if payload["ok"] else FINDINGS
