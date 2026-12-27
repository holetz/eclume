"""Whether the review of a repair still covers the head that a PR publishes.

A repair (`quenching.specs.repair`) is reviewed before its gate and its PR, so a commit made after
the review reaches the base unread. `refusal` is asked before the PR exists and again before the
merge, for the head the remote has. What may follow the reviewed commit is the conclude's own
commits and merges of the base, as long as neither touches a file of a place or of a case's test."""
from __future__ import annotations

import os

from quenching.common.git import _git_run
from quenching.common.workref import is_conclude
from quenching.specs import repair as model
from quenching.specs.backends.base import BackendRefusal

CODE = "git-pr-repair-unreviewed"


def _names(cwd: str, *argv: str) -> set[str] | None:
    code, out, _ = _git_run(cwd, "diff-tree", "-r", "-z", "--name-only", "--no-renames", *argv,
                            raw=True)
    return set(filter(None, out.split("\0"))) if code == 0 else None


def _is_ancestor(cwd: str, older: str, newer: str) -> bool:
    return _git_run(cwd, "merge-base", "--is-ancestor", older, newer)[0] == 0


def _merge_problem(cwd: str, sha: str, parents: list[str], base: str, guarded: set[str]) -> str | None:
    """What is wrong with a merge made after the review, or None. Its tree is compared with the one
    git gives for the same parents, so an edit made by hand inside it is seen."""
    if len(parents) != 2:
        return f"{sha[:9]} merges more than one branch"
    if not any(_is_ancestor(cwd, parents[1], ref)
               for ref in (f"refs/remotes/origin/{base}", f"refs/heads/{base}")):
        return f"{sha[:9]} merges commits that are not of {base}"
    code, out, err = _git_run(cwd, "merge-tree", "--write-tree", *parents)
    tree = out.split("\n", 1)[0].strip()
    if code not in (0, 1) or not tree:
        return f"the merge {sha[:9]} could not be repeated: {(err or 'no answer').strip()[:200]}"
    names = _names(cwd, tree, sha)
    if names is None:
        return f"the files of {sha[:9]} could not be read"
    touched = sorted(names & guarded)
    return f"{sha[:9]} changes {', '.join(touched)} inside a merge" if touched else None


def _problem(cwd: str, reviewed: str, head: str, base: str, branch: str,
             guarded: set[str]) -> str | None:
    """The first thing after the reviewed commit that the review does not cover, or None."""
    for sha in (reviewed, head):
        if _git_run(cwd, "cat-file", "-e", f"{sha}^{{commit}}")[0] != 0:
            return f"commit {sha[:9]} is not in this clone"
    if not _is_ancestor(cwd, reviewed, head):
        return f"the head {head[:9]} does not carry the reviewed commit {reviewed[:9]}"
    code, out, _ = _git_run(cwd, "rev-list", "--first-parent", "--parents", head, f"^{reviewed}")
    if code != 0:
        return "the commits after the review could not be listed"
    for line in out.splitlines():
        sha, *parents = line.split()
        if len(parents) > 1:
            if why := _merge_problem(cwd, sha, parents, base, guarded):
                return why
            continue
        subject = _git_run(cwd, "log", "-1", "--format=%s", sha)[1].strip()
        if not is_conclude(subject, branch):
            return f"{sha[:9]} came after the review and is not the conclude's"
        names = _names(cwd, "--no-commit-id", "--root", sha)
        if names is None:
            return f"the files of {sha[:9]} could not be read"
        if touched := sorted(names & guarded):
            return f"{sha[:9]} changes {', '.join(touched)}, which the review read"
    return None


def _guarded(backend, info: dict, held: dict, doc: dict) -> set[str]:
    """The files a review is about: every place, now and at each round, and the tests of the cases."""
    view = backend.list_findings(closed=True)
    known = {f["id"]: f for f in view["open"] + view["closed"]}
    places = model.places({i: known.get(i) or {} for i in held["findings"]}, info["tasks"])
    return {f for files in places.values() for f in files} \
        | {f for one in doc["rounds"] for d in one["defects"] for f in d["files"]} \
        | {c["test"].partition("::")[0] for c in doc["cases"]}


def refusal(backend, info: dict, head: str | None, base: str, branch: str) -> dict | None:
    """The refusal of a repair's PR, or of its merge, when it carries what no review read."""
    held, cwd = model.held_by(info["frontmatter"]), os.getcwd()
    try:
        doc = model.read(backend.read_artifact(info["id"], model.ARTIFACT)) if held else None
        if held is None:
            why = "its `repair` record cannot be read"
        elif doc is None:
            why = f"`{model.ARTIFACT}` cannot be read"
        elif held.get("state") != "clean" or model.counted(doc)[1] != "clean":
            why = f"the repair is `{held.get('state')}`, not `clean`"
        elif not head:
            why = "the head of the branch on the remote could not be read"
        else:
            why = _problem(cwd, model.reviewed_head(doc), head, base, branch,
                           _guarded(backend, info, held, doc))
    except BackendRefusal as refused:
        why = str(refused.err.get("message"))
    return None if why is None else {
        "code": CODE, "exit": 2,
        "message": f"spec {info['id']} is a repair and its review does not cover this head: {why}. "
                   "A review of the head recorded with `repair_set` is the way out"}
