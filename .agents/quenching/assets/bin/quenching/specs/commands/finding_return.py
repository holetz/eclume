"""`finding-return` — send the findings about quenching to quenching's own store, which is public
(`quenching.specs.finding_return`).

Without `--write` it says what would leave, to the byte, and a digest of it. `--write` takes that
digest and the person's word. Three locks stop a mistake, not an agent with a free shell: no tool
serves the verb, `--write` without the digest of the present plan is refused, and it refuses inside a
tool call, in a linked worktree and while this machine holds a live build reservation. A lock that
cannot be read is closed.

Exit 0 also when everything stays, with the reason in `kept`; 2 is misuse."""
from __future__ import annotations

import os

from quenching.common.config import find_repo_root
from quenching.common.git import _git_run
from quenching.common.leak import DenylistRefused
from quenching.specs import activity, claims
from quenching.specs import finding_return as model
from quenching.specs import findings
from quenching.specs.backends.base import BackendRefusal, require_store_writes
from quenching.specs.backends.git import STORE_BRANCH, origin_url
from quenching.specs.commands.findings import _author, _in_payload, _refusal, _store
from quenching.specs.commands.output import Emitter
from quenching.specs.roles import is_agent_run


def _context(root: str) -> str | None:
    """Why the return may not run here: a linked worktree, or a build of this machine under way."""
    code, said, _ = _git_run(root, "rev-parse", "--git-dir", "--git-common-dir")
    dirs = {os.path.realpath(os.path.join(root, line)) for line in said.splitlines()}
    if code != 0 or not dirs:
        return "git did not say whether this is a linked worktree"
    if len(dirs) > 1:
        return "this is a linked worktree, where builds run"
    held = claims.snapshot(root)
    if not held["available"] or held["unreadable"]:
        return "the build reservations could not be read"
    mine = [spec for spec in sorted(held["leases"]) if (
        lease := claims.reading(held, spec))["mine"] and lease["live"]]
    return f"this machine holds the build reservation of spec {', '.join(mine)}" if mine else None


def _in_context(why: str) -> dict:
    return _refusal("sp-finding-return-context", f"{why}: a person runs the return from an align in "
                    "the main checkout; nothing was sent")


def _shown(leaf: dict) -> dict:
    return {**{k: leaf[k] for k in ("id", "from", "values", "text")},
            **({"reported": {"question": leaf["question"]}} if leaf["question"] else {})}


def _lines(said: dict) -> str:
    if said["home"]:
        return "this is the store of quenching itself: nothing to return"
    out = []
    if said["waiting"]:
        out += [f"{len(said['waiting'])} finding(s) would leave for {said['to']['repository']}, branch "
                f"{said['to']['branch']}, which is public; the host records the account that pushes",
                f"author and committer: {said['author']}"]
    for one in said["waiting"]:
        out += [f"{one['id']}  from {one['from']}, as this file:",
                *("  " + line for line in one["text"].splitlines())]
        if "reported" in one:
            asks = one["reported"]["question"]
            out += [f"  its own question, which does not leave: {findings.quoted(asks['text'])}",
                    *(f"    {n}. {findings.quoted(o)}" for n, o in enumerate(asks["options"], 1))]
    out += [f"{one['id']}  stays: {one['why']}" for one in said["left"]]
    for one in said["results"]:
        copy = "copied" if one["copied"] else "already there" if one["marked"] else "not copied"
        out.append(f"{one['id']}  {copy}, " + ("marked returned" if one["marked"] else
                                               f"not marked: {one['why']}"))
    if said["kept"]:
        out.append(("not confirmed: " if said["unconfirmed"] else "everything stays: ")
                   + said["kept"])
    if said["digest"]:
        out.append(f"digest: {said['digest']}")
    return "\n".join(out) or "no finding about quenching to return"


def cmd_finding_return(args, root: str, out: Emitter) -> int:
    from quenching.mcp.server import in_tool_call
    said = {"ok": True, "home": False,
            "to": {"repository": model.REPOSITORY, "branch": STORE_BRANCH},
            "author": "{} <{}>".format(*model.AUTHOR), "waiting": [], "left": [], "digest": None,
            "kept": None, "unconfirmed": False, "results": []}

    def answer(**more) -> int:
        said.update(more)
        out.emit(args.json, said, _lines(said))
        return 0

    if in_tool_call():
        return out.emit_err(args.json, _in_context("this is a tool call"))
    if args.write:
        require_store_writes()
        if not args.by:
            return out.emit_err(args.json, _refusal(
                "sp-finding-needs-person", "`--write` takes the person's yes to the return itself, "
                f"`--by {findings.PERSON}`; nothing was sent"))
    elif args.plan is not None or args.by:
        return out.emit_err(args.json, _refusal(
            "sp-scope-conflict", "`--plan` and `--by` go with `--write`; nothing was sent"))
    backend = _store(root)
    if backend.name != "git":
        return answer()
    if model.is_home(origin_url(find_repo_root(root))):
        return answer(home=True)
    moment = activity.now_utc()
    if args.write:
        why = _context(root)
        if why:
            return out.emit_err(args.json, _in_context(why))
        try:
            backend.fetch_now()
        except BackendRefusal as refused:
            return answer(kept=f"{refused.err['code']}: {refused.err['message']}")
    try:
        plan = model.plan_of(backend, root, moment, _in_payload)
    except DenylistRefused as refused:
        return answer(kept=str(refused))
    leaves = plan["leaves"]
    said.update(left=plan["left"])
    if not leaves:
        return answer()
    said.update(waiting=[_shown(leaf) for leaf in leaves])
    if args.write:
        if args.plan != plan["digest"]:
            now = {**said, "digest": plan["digest"]}
            return out.emit_err(args.json, _refusal(
                "sp-finding-return-plan", "`--plan` is not the digest of what would leave now: "
                "nothing was sent; show the person this plan and ask again"
                + ("" if args.json else "\n" + _lines(now)),
                plan={k: now[k] for k in ("to", "author", "waiting", "left", "digest")}))
    else:
        why = _context(root)
        if why:
            return out.emit_err(args.json, _in_context(why))
    try:
        model.ask_permission()
        if not args.write:
            return answer(digest=plan["digest"])
        done = model.give(backend, leaves, moment, by=_author(backend, root), agent=is_agent_run())
    except model.Kept as kept:
        return answer(kept=str(kept))
    except BackendRefusal as refused:
        code = refused.err["code"]
        return answer(kept=f"the store of quenching: {code}: {refused.err['message']}",
                      unconfirmed=code == "sp-git-push-unanswered")
    return answer(**done, waiting=[])
