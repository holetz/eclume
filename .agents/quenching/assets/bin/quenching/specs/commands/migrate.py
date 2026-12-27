"""`migrate --to git` — move the specs of a tracker backend onto the `quenching` branch.

Dry run unless `--write`. The whole front is read from the configured tracker backend (every
continuation part included, because `read_spec` reassembles the document), written under the
SAME IDs in ONE commit — open specs in `specs/`, closed ones in `specs/archive/` — with the
specs-axis configuration in the branch's `quenching.json` and, in `.migration.json`, a hash of
each spec moved. The tracker is only read: its readers (`specs/legacy/`) have no write method.

The check that makes the move trustworthy is an equality, not a promise: after the commit every
spec that moved must equal its source modulo locator, and every difference is reported. Only then
does the configuration file name the git store, when it named the tracker read. A run that stops
on the way is run again: before the push nothing exists, after it the rerun finishes the key.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone

from quenching.common.config import (DEFAULT_PROVIDER, config_path, find_repo_root,
                                     personal_layers, repository_document, store_declaration)
from quenching.common.config import load_config as load_envelope
from quenching.common.frontmatter import parse_frontmatter
from quenching.common.io import write_text
from quenching.common.leak import guard_text
from quenching.common.remote import without_credentials
from quenching.specs.backends import config_refusal, named_backend, provider_refusal
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.backends.git import open_git_backend
from quenching.specs.cards import card_settings
from quenching.specs.commands.output import Emitter
from quenching.specs.config import BRANCH_CONFIG_KEYS, CONFIG_FILE, load_config
from quenching.specs.legacy.probe import TRACKERS, open_reader
from quenching.specs.parse import FIELD_KEYS, derive_info
from quenching.specs.parse.fields import (UnclosedFence, redact_email, set_frontmatter_key)
from quenching.specs.parse.records import spec_records
from quenching.specs.parse.tasks import task_progress


# The config the branch gains from the source repository: the specs-axis keys the loader lets
# the branch own, minus the ones that are ABOUT the card or the language and are decided apart.
CARD_KEYS = ("card", "cardAt")
CARRIED_KEYS = tuple(k for k in BRANCH_CONFIG_KEYS
                     if k not in (*CARD_KEYS, "artifactLanguage"))


def reassemble(info: dict) -> str:
    """The canonical document with the fields a tracker stores natively put back into its
    frontmatter. A tracker backend keeps `tags`/`assignee`/`start`/`target` in native fields
    and strips them from the stored text, so the text alone is not the whole spec; the git
    store has no native fields and holds all of it in the one file."""
    text = info["text"]
    held = parse_frontmatter(text)
    for key in FIELD_KEYS:
        value = (info.get("frontmatter") or {}).get(key)
        if value in (None, "", []) or key in held:
            continue
        if isinstance(value, list):
            value = "[" + ", ".join(json.dumps(v, ensure_ascii=False) for v in value) + "]"
        text = set_frontmatter_key(text, key, str(value))
    return text


def comparable(info: dict) -> dict:
    """What `list --json` says about a spec, minus the locator — the equality's unit."""
    checked, blocked, total = task_progress(info["tasks"])
    fm = info["frontmatter"]
    return {"id": info["id"], "phase": info["phase"], "date": info["date"],
            "title": fm.get("title", ""), "stage": info["stage"],
            "outcome": fm.get("outcome") or None, "records": spec_records(fm),
            "tasks": {"checked": checked, "blocked": blocked, "total": total}}


def read_front(backend) -> tuple[list[dict], list[dict]]:
    """`(infos, unreadable)` for the whole front, in listing order."""
    infos, unreadable = [], []
    for row in backend.list_specs():
        info, err = backend.read_spec(row["id"])
        if err or info is None:
            unreadable.append({"id": row["id"], "code": (err or {}).get("code")})
        else:
            infos.append(info)
    return infos, unreadable


def diff_fronts(source: list[dict], target: list[dict]) -> list[dict]:
    """Every difference between two fronts, modulo locator."""
    left = {i["id"]: comparable(i) for i in source}
    right = {i["id"]: comparable(i) for i in target}
    diffs = []
    for spec_id in sorted(set(left) | set(right)):
        if spec_id not in right:
            diffs.append({"id": spec_id, "kind": "missing-in-target"})
        elif spec_id not in left:
            diffs.append({"id": spec_id, "kind": "extra-in-target"})
        elif left[spec_id] != right[spec_id]:
            diffs.append({"id": spec_id, "kind": "differs",
                          "fields": sorted(k for k in left[spec_id]
                                           if left[spec_id][k] != right[spec_id][k])})
    return diffs


def migration_config(source_namespace: dict, held: dict) -> dict:
    """The branch's `specs` namespace after the move: what it already holds wins over what
    the source declares, so a re-run never undoes a hand edit on the branch. A card nobody
    declared stays undeclared, which is off: a card would be the old item itself, rewritten."""
    config = {k: v for k, v in source_namespace.items() if k in (*CARRIED_KEYS, *CARD_KEYS)}
    config.update(held)
    return config


# Each specs-axis list whose entries are elements on the git store: `(key, element kind)`.
ELEMENT_LISTS = (("milestones", "milestone"), ("okrs", "okr"), ("projects", "project"))


def held_elements(backend, kind: str) -> list[dict]:
    """The elements of one kind of a store, or none for one that holds no elements."""
    try:
        return backend.list_elements(kind)[0]
    except BackendRefusal as exc:
        if exc.err.get("code") != "sp-element-unsupported":
            raise
        return []


def _covered(entry, holder) -> bool:
    """Whether `holder` says everything `entry` says; a blank field says nothing."""
    if not (isinstance(entry, dict) and isinstance(holder, dict)):
        return entry == holder
    return all(value in (None, "", []) or holder.get(field) == value
               for field, value in entry.items())


def _ident(entry) -> str:
    return str(entry.get("id") or "").strip() if isinstance(entry, dict) else ""


def merge_declared(source_namespace: dict, own: dict, held: dict[str, dict],
                   config: dict) -> list[dict]:
    """Add to `config` the list entries only the source declares, and return what the branch
    holds differently, `[{key, id?, values}]`: `values` is the source's, which is not carried.
    `held` is the branch's elements by id, per list key; an element speaks over a listed entry."""
    discarded: list[dict] = []
    for key, value in source_namespace.items():
        if key not in CARRIED_KEYS:
            continue
        elements_ = held.get(key) or {}
        branch = own.get(key)
        if isinstance(value, list) and (key in own or elements_) \
                and isinstance(branch, (list, type(None))):
            out = list(branch or [])
            listed = {_ident(e): e for e in out if _ident(e)}
            for entry in value:
                ident = _ident(entry)
                holder = elements_.get(ident) or listed.get(ident) if ident else None
                if holder is not None:
                    if not _covered(entry, holder):
                        discarded.append({"key": key, "id": ident, "values": entry})
                elif entry not in out:
                    out.append(entry)
            config[key] = out
        elif key in own and branch != value:
            discarded.append({"key": key, "values": value})
    return discarded


def _masked(value):
    """`value` as a report may show it: no token, no credential and no e-mail in any string."""
    if isinstance(value, str):
        return redact_email(without_credentials(value))
    if isinstance(value, list):
        return [_masked(v) for v in value]
    if isinstance(value, dict):
        return {_masked(k): _masked(v) for k, v in value.items()}
    return value


def repository_specs(root: str) -> dict:
    """The repository file's own `specs` namespace, with no personal layer over it: what a
    migration may carry from this side."""
    document = repository_document(root)[0]
    specs = document.get("specs") if isinstance(document, dict) else None
    return specs if isinstance(specs, dict) else {}


def personal_only(root: str, branch: dict, held: dict[str, dict]) -> list[str]:
    """The keys under which the user or local layer declares something that neither the
    repository file nor the branch holds. Migration leaves it there and never says its values."""
    declared = repository_specs(root)
    found = set()
    for layer in personal_layers(root):
        specs = layer.get("specs")
        for key, value in (specs.items() if isinstance(specs, dict) else ()):
            if key not in BRANCH_CONFIG_KEYS:
                continue
            shared = [side[key] for side in (declared, branch) if key in side]
            if isinstance(value, list):
                listed = [e for s in shared if isinstance(s, list) for e in s]
                ids = {_ident(e) for e in listed} | set(held.get(key) or ())
                if any(_ident(e) not in ids if _ident(e) else e not in listed for e in value):
                    found.add(key)
            elif not shared:
                found.add(key)
    return sorted(found)


def _personal_lines(report: dict) -> list[str]:
    return [f"  `{key}` is also in the personal layer and was left there; a value the "
            "repository declares takes its place" for key in report.get("personalLayer", [])]


def _said_discarded(row: dict) -> str:
    name = f"{row['key']} `{row['id']}`" if row.get("id") else row["key"]
    return f"{name}: {json.dumps(row['values'], ensure_ascii=False)}"


def _data_loss(loss: dict, discarded: list[dict], why: str) -> BackendRefusal:
    said = "".join(f"; not carried, {_said_discarded(row)}" for row in discarded)
    return _refuse("sp-migrate-data-loss", f"{why}{said} — nothing was written; --accept-loss "
                   "writes without them", loss=loss, discarded=discarded)


# The refusal code of each kind of problem that keeps a spec from moving, in the order the
# refusal takes its own.
PROBLEM_CODES = {"unreadable": "sp-migrate-unreadable", "frontmatter": "sp-migrate-frontmatter",
                 "leak": "sp-leak", "taken": "sp-git-id-taken"}
REWRITES = {"local-path": "a path of this machine is written in its short form"}


def _problem(spec_id, kind: str, message: str) -> dict:
    return {"id": spec_id, "kind": kind, "message": message}


def landing(infos: list[dict], unreadable: list[dict], target,
            carry) -> tuple[list[tuple[int, str, str]], list[dict], list[dict]]:
    """`(items, problems, rewritten)`: each spec as `(id, phase, text)` with the text the
    destination will hold, what keeps a spec from moving, and `[{id, kinds}]` for the text the
    destination converts. `carry` makes the document of one `info`."""
    items, rewritten = [], []
    problems = [_problem(u["id"], "unreadable", f"the source could not read it ({u['code']})")
                for u in unreadable]
    root = getattr(target, "repo_root", None) or getattr(target, "cwd", None)
    for info in infos:
        spec_id, kinds = int(info["id"]), []
        try:
            text = carry(info)
        except UnclosedFence:
            text = info["text"]
            problems.append(_problem(spec_id, "frontmatter", "its `---` frontmatter never closes"))
        clean, findings = guard_text(text, root)
        if clean != text:
            kinds.append("local-path")
        if findings:
            problems.append(_problem(spec_id, "leak", "it matches the leak gate: " + ", ".join(
                f"[{f.label}] at line {f.line}" for f in findings)))
        if kinds:
            rewritten.append({"id": spec_id, "kinds": kinds})
        items.append((spec_id, info["phase"], clean))
    return items, problems, rewritten


def _spec_refusal(problems: list[dict]) -> BackendRefusal | None:
    """The refusal that names every spec that cannot move, or None when all of them can."""
    if not problems:
        return None
    found = {p["kind"] for p in problems}
    code = next(code for kind, code in PROBLEM_CODES.items() if kind in found)
    return _refuse(code, "specs that cannot move: " + "; ".join(
        f"spec {p['id']}: {p['message']}" for p in problems) + " — nothing was written",
        problems=problems)


def _spec_lines(report: dict) -> list[str]:
    return [f"  spec {p['id']} cannot move: {p['message']}" for p in report["problems"]] + [
        f"  spec {r['id']}: {'; '.join(REWRITES[k] for k in r['kinds'])}"
        for r in report["rewritten"]]


def spec_hash(phase: str, text: str) -> str:
    """What the migration record keeps of one spec: its phase and its whole text."""
    return hashlib.sha256(f"{phase}\n{text}".encode("utf-8")).hexdigest()


def _taken(target, items: list[tuple[int, str, str]]) -> tuple[list[int], list[dict]]:
    """`(kept, problems)` of the specs the branch holds with another text. One the tracker left as
    the migration read it was edited on the branch since, whose text stays; any other is a
    problem, because nothing says which side is right."""
    conflicts = set(target.import_conflicts(items))
    moved = ((target.migration_record() or {}).get("specs") or {}) if conflicts else {}
    kept, problems = [], []
    for spec_id, phase, text in items:
        if spec_id not in conflicts:
            continue
        if moved.get(str(spec_id)) == spec_hash(phase, text):
            kept.append(spec_id)
        else:
            problems.append(_problem(spec_id, "taken", (
                "it was edited in the tracker after it moved, and the branch holds another text"
                if str(spec_id) in moved else
                "the branch already holds another document under its id")))
    return kept, problems


def _record_of(source, items: list[tuple[int, str, str]]) -> dict:
    place = getattr(source, "repo", None) or "/".join(
        str(part).rstrip("/") for part in (getattr(source, "org", None),
                                           getattr(source, "project", None)) if part)
    return {"provider": source.name, "source": without_credentials(place),
            "date": datetime.now(timezone.utc).date().isoformat(),
            "specs": {str(i): spec_hash(phase, text) for i, phase, text in items}}


def migrate(source, target, source_namespace: dict, *, write: bool,
            accept_loss: bool = False) -> dict:
    """Run (or preview) the move; returns the report `cmd_migrate` prints."""
    refresh = getattr(target, "fetched_view", None)
    if refresh:         # a copy of the branch some seconds old would hide what another clone wrote
        refresh()
    infos, unreadable = read_front(source)
    if not infos and not unreadable:
        raise _refuse("sp-migrate-empty-source", f"no spec was found in {source.name}, so there is "
                      "nothing to move and no proof that the store is empty — nothing was written "
                      "and the configuration was left as it is; if it really holds no spec, set "
                      '`"backend": "git"` in the configuration by hand')
    items, problems, rewritten = landing(infos, unreadable, target, reassemble)
    kept, taken = _taken(target, items)
    problems += taken
    own = target.read_config()
    config = migration_config(source_namespace, own)
    # A milestone, an objective or a project the branch already holds as an element is not
    # copied back as an entry.
    held = {key: {e["id"]: e for e in held_elements(target, kind)} for key, kind in ELEMENT_LISTS}
    discarded = _masked(merge_declared(source_namespace, own, held, config))
    differ = {row["key"] for row in discarded}
    # Only a key whose whole content the branch holds may leave the file.
    carried = {key for key, value in source_namespace.items() if key not in differ
               and (key in CARRIED_KEYS or config.get(key) == value)}
    open_ids = [i for i, phase, _ in items if phase == "plans"]
    ids = {i for i, _, _ in items}
    report = {"ok": True, "from": source.name, "to": "git", "dryRun": not write,
              "count": len(items), "open": len(open_ids), "quoted": getattr(source, "quoting", []),
              "closed": len(items) - len(open_ids), "unreadable": unreadable,
              "problems": problems, "rewritten": rewritten,
              "ids": [i for i, _, _ in items], "keptOnBranch": kept,
              "notChecked": list(getattr(source, "unchecked", ())),
              "onlyOnBranch": [int(row["id"]) for row in target.list_specs()
                               if int(row["id"]) not in ids],
              "branchConfig": config,
              "configChange": {"file": CONFIG_FILE, "set": {"backend": "git"}, "applied": False,
                               "card": config.get("card"), "remove": sorted(carried),
                               "keep": sorted(set(source_namespace) - carried),
                               "note": "once the branch is pushed, remove from the specs "
                                       "namespace here only the keys under `remove`; those "
                                       "under `keep` hold content the branch does not"}}
    loss = {"configEntries": len(discarded)} if discarded else {}
    if loss:
        report.update(loss=loss, discarded=discarded)
    rebuilt = [derive_info(i, text) for i, (_, _, text) in zip(infos, items)]
    changed = {r["id"] for r in rewritten}
    # What the branch keeps of its own is not compared: it is another text by decision.
    pairs = [(new if int(old["id"]) in changed else old, new)
             for old, new in zip(infos, rebuilt) if int(old["id"]) not in kept]
    infos, rebuilt = [old for old, _ in pairs], [new for _, new in pairs]
    refusal = _spec_refusal(problems)
    if refusal is None and loss and not accept_loss:
        refusal = _data_loss(loss, discarded, "the branch already holds a different value for "
                             "what the configuration file declares")
    if not write:
        report["diffs"] = diff_fronts(infos, rebuilt)
        report["ok"] = not report["diffs"] and refusal is None
        return report
    if refusal:
        raise refusal
    moving = [item for item in items if item[0] not in kept]
    report["written"] = target.import_specs(moving, config=config,
                                            record=_record_of(source, items))
    wanted, compared = {i for i, _, _ in moving}, target.tracked_tip()
    after = [info for info in read_front(target)[0] if int(info["id"]) in wanted]
    report["diffs"] = diff_fronts(infos, after)
    texts = {int(info["id"]): info["text"] for info in after}
    report["identical"] = all(texts.get(i) == text for i, _, text in moving)
    report["ok"] = not report["diffs"] and report["identical"]
    if report["ok"]:
        _same_tip(target, compared, report)
    return report


def _same_tip(target, compared: str | None, report: dict) -> None:
    """Take the proof back when the remote is not at the commit that was compared: a server may
    rewrite or delete a branch right after it accepted the push, and this clone would not know."""
    try:
        now = target.remote_tip()
        said = "no longer has the branch" if now is None else f"is at {now[:12]}"
    except BackendRefusal as exc:
        now, said = None, f"could not be asked ({exc.err.get('message')})"
    if now is None or now != compared:
        report.update(ok=False, code="sp-migrate-branch-moved", message=(
            f"the specs were compared at commit {str(compared)[:12]} of the `quenching` branch, and "
            f"the remote {said}; the configuration was left as it is and the old store is intact — "
            "look at the branch on the remote, then run this again"))


def _with_backend(text: str, name: str) -> str:
    """The JSON object `text` with the value of its top-level `backend` replaced, and not one
    other character. The last of a repeated key is the one a reader takes."""
    decode, at, span = json.JSONDecoder().raw_decode, text.index("{") + 1, None
    blank = re.compile(r"[\s,:]*")
    while text[(at := blank.match(text, at).end())] != "}":
        key, at = decode(text, at)
        start = blank.match(text, at).end()
        _, at = decode(text, start)
        if key == "backend":
            span = start, at
    if span is None:
        raise ValueError("it names no `backend`")
    return text[:span[0]] + json.dumps(name) + text[span[1]:]


def _name_git_store(root: str) -> None:
    """Set `backend` to `git` in the repository's own file. Raises OSError or ValueError."""
    info = repository_document(root)[1]
    if info["name"] != DEFAULT_PROVIDER:
        raise OSError(f"the configuration comes from the `{info['name']}` provider, not a file")
    with open(info["path"], encoding="utf-8", newline="") as handle:
        text = handle.read()
    write_text(info["path"], _with_backend(text, "git"))


def _refuse(code: str, message: str, **extra) -> BackendRefusal:
    return BackendRefusal({"code": code, "exit": 2, "message": message, **extra})


def _loss_lines(report: dict, args) -> list[str]:
    if not report.get("loss"):
        return []
    lines = ["  left behind: configuration entries held with another value: "
             f"{report['loss']['configEntries']}"]
    lines += [f"  not carried, {_said_discarded(row)}" for row in report.get("discarded", [])]
    if not args.write and not getattr(args, "accept_loss", False):
        lines.append("  --write refuses while anything would be lost; --accept-loss "
                     "acknowledges it")
    return lines


def _config_file(root: str) -> str:
    """The configuration file this repository is actually read from, repo-relative: the legacy
    `.claude/quenching.json` while it exists, else the `.agents/` home."""
    repo = find_repo_root(root)
    return os.path.relpath(config_path(repo), repo)


def open_source(root: str, name: str | None):
    """`(reader, refusal)` of the tracker `name`, read only. A configuration no store can be
    named from refuses as it does for every other verb."""
    envelope = load_envelope(root)
    refusal = config_refusal(root, envelope)
    if refusal is None and name not in TRACKERS:
        refusal = provider_refusal(root, envelope)
    return (None, refusal) if refusal else open_reader(root, name)


CARDS_OFF = ("no card is written: the items of the tracker stay as they are. To keep a card beside "
             'each spec, set `"card": {"provider": "%s"}` under `specs` in the `quenching.json` of '
             "the `quenching` branch; the next transition of each open spec then rewrites its old "
             "item as a card")


def _finish_key(root: str, report: dict) -> None:
    """The last step of a move that was proved: the repository's file names the git store, when it
    named the tracker just read. Whatever stops it leaves the move done and is reported."""
    change = report["configChange"]
    if not report["ok"] or named_backend(repository_document(root)[0]) != report["from"]:
        return
    try:
        _name_git_store(root)
    except (OSError, ValueError, IndexError) as exc:
        why = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        report.update(ok=False, code="sp-migrate-config-not-set", message=(
            f"the specs moved and are equal to their source, but {change['file']} could not be "
            f'written ({why}); set `"backend": "git"` in it, or run this again'))
        return
    change["applied"] = True


def cmd_migrate(args, root: str, out: Emitter) -> int:
    cfg = load_config(root)
    if not getattr(args, "to", None):
        return out.emit_err(args.json, {
            "code": "sp-local-backend-removed", "exit": 2,
            "backend": cfg.get("backend"),
            "message": "no destination given: `--to git` moves the specs of "
                       "a tracker backend onto the `quenching` branch (the removed local "
                       "files backend has no migration)"})
    named = getattr(args, "from_", None)
    if store_declaration(repository_document(root)[0]) == "git" and not named:
        return out.emit_err(args.json, {
            "code": "sp-migrate-already-git", "exit": 2,
            "message": "the repository already uses the `git` store; when a tracker still holds "
                       "specs, name it: --from github or --from azure-boards"})
    source, err = open_source(root, named or cfg.get("provider"))
    if err:
        return out.emit_err(args.json, err)
    target, err = open_git_backend(root)
    if err:
        return out.emit_err(args.json, err)
    try:
        report = migrate(source, target, dict(repository_specs(root)),
                         write=args.write, accept_loss=getattr(args, "accept_loss", False))
    except BackendRefusal as exc:
        return out.emit_err(args.json, exc.err)
    change = report["configChange"]
    change.update(file=_config_file(root),
                  applied=named_backend(repository_document(root)[0]) == "git")
    if card_settings(report["branchConfig"])["provider"] == "none":
        change["cards"] = CARDS_OFF % report["from"]
    held = {key: {e["id"]: e for e in held_elements(target, kind)} for key, kind in ELEMENT_LISTS}
    personal = personal_only(root, target.read_config(), held)
    if personal:
        report["personalLayer"] = personal
    mine, theirs = (side.get("artifactLanguage")
                    for side in (repository_specs(root), target.read_config()))
    if args.write:
        _finish_key(root, report)       # after every read: an error in one never leaves the key set
    if args.json:
        out.emit(True, report, "")
        return 0 if report["ok"] else 1
    verb = "migrated" if args.write else "dry run — would migrate"
    lines = [f"{verb} {report['count']} specs ({report['open']} open, {report['closed']} "
             f"archived) from {report['from']} to the `quenching` branch"]
    lines.append("  compare with the tracker, spec by spec: " + ", ".join(map(str, report["ids"])))
    lines += _spec_lines(report)
    if report["quoted"]:
        lines.append("  ordinary items that only quote the spec marker inside code, not moved: "
                     + ", ".join(map(str, report["quoted"])))
    lines += [f"  diff: {d['id']} {d['kind']} {d.get('fields', '')}" for d in report["diffs"]]
    lines += [f"  spec {i}: edited on the branch since it moved; the branch's text stays"
              for i in report["keptOnBranch"]]
    if report["onlyOnBranch"]:
        lines.append("  only on the branch: " + ", ".join(map(str, report["onlyOnBranch"])))
    lines.append("equality: " + ("every spec that moves matches its source modulo locator"
                                 if not report["diffs"]
                                 else f"{len(report['diffs'])} difference(s)"))
    lines.append(f"{'set' if change['applied'] else 'apply'} in {change['file']}: "
                 + json.dumps(change["set"]) + f" (card: {json.dumps(change['card'])})")
    if report.get("message"):
        lines.append(f"{report['code']}: {report['message']}")
    if change.get("cards"):
        lines.append(f"  {change['cards']}")
    lines += _loss_lines(report, args)
    lines += _personal_lines(report)
    lines += [f"  {word}: {', '.join(report['configChange'][word])}"
              for word in ("remove", "keep") if report["configChange"][word]]
    if mine and theirs and mine != theirs:
        lines.append(f"  artifactLanguage: the branch says {json.dumps(_masked(theirs))} and the "
                     f"file {json.dumps(_masked(mine))}; the branch's wins")
    lines += [f"  not checked: {limit}" for limit in report["notChecked"]]
    if not args.write:
        lines.append("nothing was written — pass --write to commit the batch")
    out.emit(False, report, "\n".join(lines))
    return 0 if report["ok"] else 1
