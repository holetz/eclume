"""`repair-set` — the one writer of a repair (`quenching.specs.repair`): `--open` takes the findings
of one review, `--cases` replaces the list of cases and `--review` records one review of the head.

Each is one commit sent at once, the `repair` record with the findings or with the `repair.json`
artifact. A clean review also stamps `reviewed`, and what undoes one takes that stamp away."""
from __future__ import annotations

from quenching.common.frontmatter import parse_frontmatter
from quenching.common.git import _git_run
from quenching.specs import activity, iterations
from quenching.specs import findings as registry
from quenching.specs import repair as model
from quenching.specs.backends import open_backend
from quenching.specs.backends.base import BackendRefusal, artifact_unsupported
from quenching.specs.commands.findings import _author
from quenching.specs.commands.output import Emitter, read_one
from quenching.specs.findings import NOTICE, quoted, refuse
from quenching.specs.parse.fields import drop_frontmatter_record, set_frontmatter_record
from quenching.specs.parse.records import unreadable_reason
from quenching.specs.parse.tasks import parse_tasks
from quenching.specs.roles import is_agent_run


def cmd_repair_set(args, root: str, out: Emitter) -> int:
    moves = [m for m in ("open", "cases", "review") if getattr(args, m) is not None]
    if len(moves) != 1:
        raise refuse("sp-scope-conflict", "one of `--open`, `--cases` and `--review` at a time")
    backend, err = open_backend(root)
    if err:
        return out.emit_err(args.json, err)
    if backend is None or backend.name != "git":
        raise BackendRefusal(artifact_unsupported(backend.name if backend else "none"))
    info, err = read_one(backend, args.spec, out)
    if err:
        return out.emit_err(args.json, err)
    if why := unreadable_reason(info, "repair", "branch"):
        raise refuse("sp-record-unreadable", why)
    if info["phase"] != "plans":
        raise refuse("sp-repair-state", f"spec {info['id']} is archived, so it repairs nothing more")
    said = _open(args, root, backend, info) if moves == ["open"] else \
        _write(moves[0], getattr(args, moves[0]), root, backend, info)
    obj = {"ok": True, "id": int(info["id"]), "action": moves[0], **said}
    held = said["repair"]
    text = [f"{info['id']}: repair of {held['review']}, {held['state']}, round {held['round']}, "
            f"{len(held['findings'])} finding(s)" + (" — already so" if said["already"] else "")]
    text += [f"  not taken: {one['id']} — {one['why']}" for one in said.get("left", ())]
    text += [f"  defect: {quoted(one['input'])}" for one in said.get("defects", ())]
    text += [f"  for the registry: {quoted(one)}" for one in said.get("register", ())]
    out.emit(args.json, obj, "\n".join(text))
    return 0


# -- the findings of the repair ------------------------------------------------------- #
def _open(args, root: str, backend, info: dict) -> dict:
    spec, said = int(info["id"]), {}
    at = activity.stamp(activity.now_utc())
    by = {"at": at, "by": _author(backend, root), "agent": is_agent_run()}

    def change(document: str, view: dict, phases: dict, look):
        # Runs again over a newer view after a lost push: everything is read from it.
        said.clear()
        held = {i: f for i, (f, closed) in view.items() if f and registry.readable(f, closed)}
        record = model.held_by(parse_frontmatter(document))
        review, named = _review(args.open, held, view, spec, record)
        if record:
            model.refuse_stopped(record["state"])
        else:
            _first(review, held, spec, look)
        late = bool(record) and (record["round"] != "0" or record["state"] != "open")
        moved, kept, left = {}, [], []
        for ident in sorted(held):
            finding = held[ident]
            if not (ident in named or review != model.PICKED
                    and model.review_of(finding) == review or _points(finding, spec)):
                continue
            why = None if _points(finding, spec) else \
                "the repair was already reviewed: it needs a spec" if late else _outside(finding)
            if why:
                if ident in named or finding["status"]["state"] not in registry.CLOSED_STATES:
                    left.append({"id": ident, "from": registry.from_of(finding), "why": why})
                continue
            kept.append(ident)
            if not _points(finding, spec):
                ask = registry.asked("repair", str(spec), frm=registry.from_of(finding), **by)
                moved[ident] = registry.apply(finding, False, phases, None, ask, ident)[0]
        if not kept:
            raise refuse("sp-repair-empty", "no finding enters this repair: with nothing to take, "
                         "the spec is closed as abandoned", left=left)
        old = record or {"round": "0", "state": "open"}
        now = {"review": review, "findings": kept, "round": old["round"], "state": old["state"]}
        same = bool(record) and not moved and record["findings"] == kept
        said.update(repair=now, already=same, left=left)
        if same:
            return None
        return set_frontmatter_record(document, "repair", {
            **now, "findings": " ".join(kept), "date": iterations.today()}), moved

    backend.open_repair(spec, change)
    return said


def _points(finding: dict, spec: int) -> bool:
    status = finding["status"]
    return status["state"] == "repair" and status["ref"] == spec


def _outside(finding: dict) -> str | None:
    """Why a finding does not enter a repair, or None."""
    status = finding["status"]
    if status["state"] not in ("open", "repair"):
        return f"it is `{status['state']}`"
    if isinstance(status.get("ref"), int):
        return f"spec {status['ref']} repairs it"
    return None if "repro" in finding else "it has no reproduction"


def _review(given: list[str], held: dict, view: dict, spec: int,
            record: dict | None) -> tuple[str, set[str]]:
    """`(review, ids named)`: the one review of the findings named, by id or by the name of a
    repair no spec took, or of the ones that already point at the spec."""
    named: set[str] = set()
    for one in given:
        same = {i for i, f in held.items() if f["status"].get("ref") == one} - {None}
        if one in held:
            named.add(one)
        elif same:
            named |= same
        elif one in view:
            raise refuse("sp-element-unreadable", f"finding `{one}` could not be read")
        else:
            raise registry.unknown(one)
    named = named or {i for i, f in held.items() if _points(f, spec)}
    groups: dict[str, list[str]] = {record["review"]: []} if record else {}
    for ident in sorted(named):
        groups.setdefault(model.review_of(held[ident]) or model.PICKED, []).append(ident)
    if len(groups) > 1:
        raise refuse("sp-repair-mixed", "one repair takes the findings of one review, or of none: "
                     "open one for each", groups=groups)
    if not groups:
        raise refuse("sp-repair-empty", f"no finding was named and none points at spec {spec}")
    return next(iter(groups)), named


def _first(review: str, held: dict, spec: int, look) -> None:
    """Refuse a second repair of one review: another spec that a finding of it names, now or in its
    proof, with a record of the same review, and that was not abandoned."""
    if review == model.PICKED:
        return
    others = set()
    for finding in held.values():
        if model.review_of(finding) == review:
            status = finding["status"]
            others |= {status.get("ref"), (status.get("proof") or {}).get("spec")}
    for other in sorted(o for o in others if isinstance(o, int) and o != spec):
        phase, frontmatter = look(other) or (None, {})
        record = model.held_by(frontmatter)
        if record and record["review"] == review \
                and not (phase == "archive" and frontmatter.get("outcome") == "abandoned"):
            raise refuse("sp-repair-second", f"spec {other} is the repair of this review", spec=other)


# -- the cases and the reviews ----------------------------------------------------------- #
def _file(path: str) -> str:
    try:
        with open(path, "rb") as handle:
            return handle.read().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise refuse("sp-repair-invalid", f"cannot read {quoted(path)} as UTF-8 text: "
                     f"{getattr(exc, 'strerror', None) or 'not UTF-8'}")


def _tip(root: str, info: dict) -> str:
    """The commit `branch.work` is at, in this clone."""
    work = (info["frontmatter"].get("branch") or {}).get("work")
    for ref in (f"refs/heads/{work}", f"refs/remotes/origin/{work}") if work else ():
        code, said, _ = _git_run(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        if code == 0:
            return said.strip()
    raise refuse("sp-repair-head", f"the branch of spec {info['id']} "
                 + (f"({work}) is not in this clone" if work else "is not recorded"))


def _based(root: str, base: str, tip: str) -> str:
    """The full sha of `base`, an ancestor of the branch, or the refusal."""
    code, said, _ = _git_run(root, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    if code != 0 or _git_run(root, "merge-base", "--is-ancestor", said.strip(), tip)[0] != 0:
        model.refuse_incomplete([{"finding": None, "problem": f"the `base` {base} is no ancestor "
                                  "of the branch"}])
    return said.strip()


def _write(kind: str, path: str, root: str, backend, info: dict) -> dict:
    """`--cases` or `--review`: the artifact and the record, in one commit."""
    if model.held_by(info["frontmatter"]) is None:
        raise refuse("sp-repair-none", f"spec {info['id']} is no repair: `--open` makes it one")
    text, spec, said = _file(path), int(info["id"]), {}
    given = model.review_given(text) if kind == "review" else None
    tip = _tip(root, info)
    if given:
        if not tip.startswith(given["head"]):
            raise refuse("sp-repair-head", f"the review read {given['head'][:9]} and the branch is "
                         f"at {tip[:9]}: review the head", head=tip)
        given["head"] = tip
    view = backend.list_findings(closed=True)
    known = {f["id"]: f for f in view["open"] + view["closed"]}

    def change(document: str, artifact: str | None, *_):
        # Runs again over a newer view after a lost push: everything is read from it.
        said.clear()
        record, doc = model.held_by(parse_frontmatter(document)), model.read(artifact)
        if doc is None or record is None:
            raise refuse("sp-repair-invalid", f"the `{model.ARTIFACT}` or the `repair` record of "
                         f"spec {spec} was written outside `repair-set`: repair it on the store "
                         "branch")
        ids = record["findings"]
        if given:
            if doc["base"]:
                _based(root, doc["base"], tip)
            held = model.places({i: known.get(i) or {} for i in ids}, parse_tasks(document))
            new, result = model.add_round(doc, given, ids, held, iterations.today())
        else:
            model.refuse_stopped(model.counted(doc)[1])
            new = {**doc, **model.cases_given(text, ids)}
            model.refuse_incomplete(model.incomplete(new, ids))
            new["base"] = _based(root, new["base"], tip)
            result = {"already": new == doc}
        kept = model.record(record["review"], ids, new, iterations.today())
        said.update(repair={**kept, "findings": ids}, **result)
        said["repair"].pop("date")
        if given:
            said.update(notice=NOTICE, head=tip)
        if new == doc:
            return None
        document = set_frontmatter_record(document, "repair", kept)
        document = set_frontmatter_record(document, "reviewed", _stamp(new, view["open"]
                                                                       + view["closed"], spec)) \
            if kept["state"] == "clean" else drop_frontmatter_record(document, "reviewed")
        return document, model.render(new)

    backend.update_spec_artifact(spec, model.ARTIFACT, change, what="a repair", judged="sp-repair-")
    return said


def _stamp(doc: dict, known: list[dict], spec: int) -> dict:
    """The whole `reviewed` record of a clean review."""
    states = [f["status"]["state"] for f in known if registry.readable(
        f, f["status"]["state"] in registry.CLOSED_STATES) and f["source"].get("spec") == spec]
    return {"date": iterations.today(), "by": "reviewer", "commit": model.reviewed_head(doc),
            "fixed": str(model.fixed(doc)),
            **{name: str(states.count(state)) for name, state in (
                ("open", "open"), ("repair", "repair"), ("spec", "spec"),
                ("question", "waiting"), ("dismissed", "dismissed"))}}
