"""`config` and `doctor` — the repository's declared parameters and provider health.

The two verbs that ask about the WORKSPACE rather than about a spec, which is why `config`
never opens a store and `doctor` is the only one that also asks the tracker whether it still holds
specs. `doctor`'s contract is to reach the end and report, never to refuse."""
from __future__ import annotations

import json
from quenching.common.config import (STORE_KEY_IGNORED, config_name, repository_document,
                                     store_declaration)
from quenching.common.output import flag_value, say as print, shell_line
from quenching.config.schema import unknown_leaves
from quenching.common.doctor import configuration_warnings
from quenching.common.io import duplicate_keys_message
from quenching.specs.backends import open_backend
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.backends.git import store_duplicates
from quenching.specs.cards import card_choice
from quenching.specs.commands.output import Emitter, front_fields
from quenching.specs.commands.validate import _finding
from quenching.specs.config import (RESERVED_TYPES, CONFIG_FILE, CONFIG_KEYS,
                                    LEGACY_CONFIG_FILE,
                                    load_config)
from quenching.specs.parse import derive_info
from quenching.specs.roles import unread_policy
from quenching.specs.selective import load_release_calendar
from quenching.specs.iterations import declared_milestones, unread_milestone
from quenching.specs.milestone_scope import load_scope
from quenching.specs.okrs import issues
from quenching.specs import projects
from quenching.specs.elements import valid_id
from quenching.specs.service import spec_service


def _policy_line(policy: dict) -> str:
    return ", ".join(f"{cls} " + ", ".join(f"{k} {v}" for k, v in knobs.items())
                     for cls, knobs in policy.items())


def _iterations_removed(message: str, remedy: str, **extra) -> dict:
    """`sp-iterations-removed` (spec 2613): iterations left quenching, and what remains of them
    is ignored, never refused."""
    return _finding("sp-iterations-removed", "warn", message, remedy=remedy, **extra)


def _milestone_remedy(spec_id: object, ident: str) -> str:
    off = shell_line(["cq", "specs", "milestone", spec_id, *flag_value("--remove", ident)])
    if not valid_id(ident):     # no milestone can be created under it
        return f"`{off}`"
    return f"`{off}`, or create it (`{shell_line(['cq', 'specs', 'milestone-set', ident])}`)"


def _element_command(verb: str, ident: str | None) -> str:
    if not ident:
        return f"cq specs {verb} <id>"
    return shell_line(["cq", "specs", verb, *(["--"] if ident.startswith("-") else []), ident])


def _store_findings(root: str) -> list[dict]:
    """Why the one store does not open, the specs a tracker still holds beside it, and the card nobody
    decided about. Reaching the tracker is this diagnostic's alone: no other verb asks it once the
    branch is there."""
    backend, err = open_backend(root)
    refusal = err or getattr(backend, "undecided", None)
    if refusal:
        if not refusal["code"].startswith("sp-store-tracker-"):
            return []                   # said by the configuration findings
        return [_finding(refusal["code"], "error", refusal["message"], path=CONFIG_FILE,
                         backend=refusal["backend"], remedy=refusal["remedy"])]
    from quenching.specs.legacy.probe import left_behind     # it loads both trackers
    findings = []
    provider, ids = left_behind(root)
    if ids:
        shown = ", ".join(map(str, ids[:20])) + (f" and {len(ids) - 20} more" if len(ids) > 20 else "")
        move = shell_line(["cq", "specs", "migrate", "--to", "git", "--from", provider])
        findings.append(_finding(
            "sp-tracker-specs-left", "warn",
            f"`{provider}` still holds {len(ids)} spec(s) that the store branch lacks: {shown}",
            path=CONFIG_FILE, backend=provider, ids=ids,
            remedy=f"preview the move with `{move}`, then run it with `--write`"))
    try:
        choice = card_choice(root)
    except BackendRefusal:              # said by the checks that read the store
        return findings
    if choice["owed"]:
        findings.append(_finding(
            "sp-card-undeclared", "warn",
            f"{choice['count']} spec(s) have a card and nothing declares `specs.card.provider`, so new "
            "specs get no card and the existing ones no longer follow their spec",
            path=CONFIG_FILE, count=choice["count"],
            remedy="declare `specs.card.provider`: `github` keeps the cards, `none` stops them"))
    return findings


def _queue_findings(root: str) -> list[dict]:
    """The unsent writes the next push would refuse, by the push's own judgement (spec 2862)."""
    backend, err = open_backend(root)
    if err or not hasattr(backend, "stuck_queue"):
        return []
    try:
        stuck = backend.stuck_queue()
    except BackendRefusal:      # an unreadable store is said by the checks that read it
        return []
    if not stuck:
        return []
    return [_finding(stuck["code"], "warn", stuck["message"], ids=stuck["ids"],
                     remedy=stuck["remedy"])]


def _service_findings(root: str, cfg: dict) -> list[dict]:
    """The open front against its class-of-service policy (spec 758): expedite past its WIP
    limit, a due already gone, a fixed-date inside its lead, a fixed-date with no due."""
    backend, err = open_backend(root)
    if err:
        return []
    try:
        specs = backend.list_specs("plans")
        batch = backend.read_specs([s["id"] for s in specs])
        reach = load_scope(backend, cfg)
    except BackendRefusal as refusal:
        return [_finding(refusal.err["code"], "warn", refusal.err["message"],
                         remedy="the open front could not be read, so no due date or class "
                                "of service was checked")]
    policy = cfg["classesOfService"]
    findings, expedite, leftover = [], [], []
    for s in specs:
        info = batch.get(str(s["id"])) or derive_info(s, "")
        known = {m["id"] for m in cfg["milestones"]}
        for ident in declared_milestones(info.get("frontmatter") or {}):
            if ident not in known and not unread_milestone(ident, cfg):
                findings.append(_finding(
                    "sp-milestone-unknown", "warn",
                    f"spec {s['id']} is linked to milestone `{ident}`, which does not exist",
                    path=str(s["id"]), spec=s["id"], milestone=ident,
                    remedy=_milestone_remedy(s["id"], ident)))
        if (info.get("frontmatter") or {}).get("iteration") not in (None, ""):
            leftover.append(s["id"])
        service = spec_service(info, cfg, scope=reach)
        sid, cls, due = s["id"], service["classOfService"], service["due"]
        origin = f" (via milestone {service['dueMilestone']})" \
            if service["dueVia"] == "milestone" else ""
        if cls == "expedite":
            expedite.append(sid)
        if service["dueState"] == "late":
            findings.append(_finding("sp-due-late", "warn",
                                     f"spec {sid} ({cls}) is past its due {due}{origin} by "
                                     f"{-service['daysToDue']}d", path=str(sid), due=due,
                                     remedy="deliver it, renegotiate the date (`cq specs due`) "
                                            "or close it"))
        elif cls == "fixed-date" and service["dueState"] == "near":
            findings.append(_finding("sp-due-near", "warn",
                                     f"fixed-date spec {sid} is due {due}{origin}, in "
                                     f"{service['daysToDue']}d — inside the "
                                     f"{policy['fixed-date']['leadDays']}d lead", path=str(sid),
                                     due=due, remedy="pull it now: `cq specs rank` puts it "
                                                     "right after the expedite ones"))
        if cls == "fixed-date" and not due:
            lacks = ("and its due is unknown: a milestone could not be read"
                     if service["dueReason"] == "milestone-unread" else "with no due")
            findings.append(_finding("sp-fixed-date-no-due", "warn",
                                     f"spec {sid} is fixed-date {lacks}", path=str(sid),
                                     remedy=f"`cq specs due {sid} <YYYY-MM-DD>`, or a milestone "
                                            f"with a due"))
    if leftover:
        findings.append(_iterations_removed(
            f"{len(leftover)} open spec(s) still carry `iteration:`, which nothing reads since "
            f"spec 2613: {', '.join(str(i) for i in leftover)}",
            "delete the `iteration:` key from each (`cq specs` ignores it)", specs=leftover))
    limit = policy["expedite"]["wipLimit"]
    if len(expedite) > limit:
        findings.append(_finding("sp-expedite-wip-exceeded", "warn",
                                 f"{len(expedite)} expedite specs are open, over the WIP limit "
                                 f"of {limit}: {', '.join(str(i) for i in expedite)}",
                                 specs=expedite, limit=limit,
                                 remedy="finish or reclassify one (`cq specs service <id> "
                                        "standard`), or raise "
                                        "`specs.classesOfService.expedite.wipLimit`"))
    return findings


def _integration_findings(root: str, cfg: dict) -> list[dict]:
    """`sp-integration-over-age` (spec 2700): each spec past `specs.release.maxAgeDays` on the
    integration branch without `released`. The store is read only when the key is declared."""
    calendar, err = load_release_calendar(root)
    if calendar is None:
        # A config that does not parse is already `sp-config-unparseable`.
        return [] if cfg["unparseable"] else [
            _finding(err["code"], "warn", err["message"], path=CONFIG_FILE,
                     remedy="fix the key: until then no age and no cadence is checked")]
    if calendar["maxAgeDays"] is None:
        return []
    from quenching.specs import forecast as fc
    from quenching.specs.iterations import today
    backend, err = open_backend(root)
    if err:
        return []
    try:
        store = fc.read_store(backend)
    except BackendRefusal as refusal:
        return [_finding(refusal.err["code"], "warn", refusal.err["message"],
                         remedy="the archive could not be read, so no age on the integration "
                                "branch was checked")]
    over = fc.integration_alert({**calendar, "cadence": None}, store["archived"], store,
                                cfg["flow"], today())["overAge"]
    findings = []
    for row in over["specs"]:
        sid = row["id"]
        decided = f", decided `{row['decision']}`" if row["decision"] else ""
        findings.append(_finding(
            "sp-integration-over-age", "warn",
            f"spec {sid} has been on the integration branch for {row['waitDays']}d without "
            f"`released`, over the {over['maxAgeDays']}d of `specs.release.maxAgeDays`{decided}",
            path=str(sid), waitDays=row["waitDays"], decision=row["decision"],
            remedy=f"decide it: `cq specs record {sid} integrationDecision --set "
                   f"decision=include` (the next release), `/quenching-git revert spec:{sid}` "
                   f"(leaves the integration), or `--set decision=defer --set "
                   f"until=<YYYY-MM-DD>`; already in production → stamp `released`"))
    return findings


def _element_store(root: str):
    """The open store when it holds elements, or None."""
    backend, err = open_backend(root)
    return backend if not err and hasattr(backend, "read_elements") else None


def _okr_findings(root: str, cfg: dict) -> list[dict]:
    """What is wrong with the objectives (`quenching.specs.okrs`): the configured list, and the
    store's elements where the store holds them."""
    backend = _element_store(root)      # what is left out is said by `read_notice`
    held, unreadable = backend.read_elements("okr") if backend else ([], [])
    return [_finding(issue["code"], "warn", issue["message"], id=issue["id"],
                     remedy=f"`{_element_command('okr-set', issue['id'])}` (git store), or edit "
                            "`specs.okrs` / the file under `specs/artifacts/_okrs/`")
            for issue in issues(cfg.get("okrs"), held, unreadable)]


def _project_findings(root: str, cfg: dict) -> list[dict]:
    """The same for the projects (`quenching.specs.projects`)."""
    backend = _element_store(root)
    held, unreadable = backend.read_elements("project") if backend else ([], [])
    return [_finding(issue["code"], "warn", issue["message"], id=issue["id"],
                     remedy=f"`{_element_command('project-set', issue['id'])}` (git store), or edit "
                            "`specs.projects` / the file under `specs/artifacts/_projects/`")
            for issue in projects.issues(cfg.get("projects"), held, unreadable)]


def _step_findings(root: str, cfg: dict) -> list[dict]:
    """The same for the human steps (`quenching.specs.steps`), and the links to nothing."""
    backend = _element_store(root)
    if backend is None:
        return []
    held, unreadable = backend.read_elements("step")
    if not held and not unreadable:
        return []
    from quenching.specs import steps
    try:
        specs = {str(s["id"]) for s in backend.list_specs(None)}
    except BackendRefusal:
        specs = None
    known, lost = backend.read_elements("project")
    named = {p["id"] for p in projects.with_elements(cfg.get("projects"), known)} | set(lost)
    found = steps.issues(held, unreadable, specs, {m["id"] for m in cfg["milestones"]}, named)
    return [_finding(issue["code"], "warn", issue["message"], id=issue["id"],
                     remedy=f"`{_element_command('step-set', issue['id'])}` changes the links or "
                            "closes it, or edit the file under `specs/artifacts/_steps/`")
            for issue in found]


def _finding_findings(root: str) -> list[dict]:
    """The findings of the registry (`quenching.specs.findings`) nobody can read, and the ids held
    open and closed at once. Of a closed one only the path is read."""
    backend = _element_store(root)
    if backend is None:
        return []
    held = backend.list_findings()
    if not held["ids"]:
        return []
    from quenching.specs import findings
    held = findings.sift(held)
    return [_finding("sp-element-unreadable", "warn", f"the finding `{ident}` on the store branch "
                     "is no JSON object or holds what no finding holds, so no list shows it", id=ident,
                     remedy="edit or remove its file under `specs/artifacts/_findings/`")
            for ident in held["unreadable"]] + [
        _finding("sp-finding-both-folders", "warn", f"the finding `{ident}` is open and closed at "
                 "once, and reads as closed", id=ident,
                 remedy=f"`{_element_command('finding-set', ident)} --reopen \"<why>\"` leaves it "
                        "open and one file; to keep it closed, remove the one under "
                        "`specs/artifacts/_findings/`")
        for ident in held["both"]]


def cmd_config(args, root: str, out: Emitter) -> int:
    """The workspace's declared parameters, as data. Exit 0 even with nothing declared —
    a missing config is the normal case, and `doctor` is where a malformed one is judged."""
    cfg = load_config(root)
    lines = [f"quenching config — {cfg['path']}",
             f"  backend: {cfg['backend']}"
             + (" (default)" if not cfg["present"] else ""),
             "  worktreeSetup: " + (cfg["worktreeSetup"] or "(none declared)"),
             "  sharedPaths: " + (", ".join(cfg["sharedPaths"]) or "(none declared)"),
             "  azureStates: " + (", ".join(f"{p}={s}" for p, s in cfg["azureStates"].items())
                                  if cfg["azureStates"] else "(none declared)"),
             "  hooks: " + (", ".join(f"{event}: {len(entries)}" for event, entries in cfg["hooks"].items())
                            if cfg["hooks"] else "(none declared)"),
             "  profiles: " + (", ".join(cfg["profiles"]["installed"])
                               if cfg["profiles"] else "(none declared)"),
             "  people: " + (", ".join(p["id"] for p in cfg.get("people", []))
                             if cfg.get("people") else "(none declared)"),
             "  teams: " + (", ".join(t["id"] for t in cfg.get("teams", []))
                            if cfg.get("teams") else "(none declared)"),
             "  areas: " + (", ".join(f"{a['id']} ({a.get('team') or 'no team'})"
                                      for a in cfg.get("areas", []))
                            if cfg.get("areas") else "(none declared)"),
             "  milestones: " + (", ".join(m["id"] + (f" (due {m['due']})" if m.get("due") else "")
                                           for m in cfg["milestones"])
                                 if cfg.get("milestones") else "(none declared)"),
             "  classesOfService: " + _policy_line(cfg["classesOfService"]),
             "  flow: " + ", ".join(f"{k} {v}" for k, v in cfg["flow"].items()),
             "  rolePolicy: " + _role_line(cfg["rolePolicy"])]
    if cfg["legacyPath"]:
        lines.append(f"  legacy config still on disk, unread: {cfg['legacyPath']}")
    # `fileDeclared` is the writes' fallback and `policyUnread` the role guard's, as is `handlesUnread`.
    shown = {k: v for k, v in cfg.items() if k not in ("fileDeclared", "policyUnread", "handlesUnread")}
    payload = {"ok": True, **front_fields(root), **shown}
    if getattr(args, "fields", None) is not None:
        return _config_fields(args, payload, out)
    out.emit(args.json, payload, "\n".join(lines))
    return 0


# Keys the payload carries only when the repository declares them: asked and absent, they read null.
_DECLARED_ONLY = ("store", "storeRefusal", "configUnread")
# What says the configuration could not be read: a narrow answer carries them unasked, or its
# empty values read as "nothing declared".
_READ_SIGNALS = ("unparseable", "migrationRefusal", "storeRefusal", "configProviderRefusal",
                 "configUnread")


def _config_fields(args, payload: dict, out: Emitter) -> int:
    """`config --fields`: `ok` and each dotted path as its own key, one line of JSON, as `status`,
    then any read signal the whole answer carries."""
    fields = list(dict.fromkeys(f for f in args.fields if f))
    valid = [*payload, *(k for k in _DECLARED_ONLY if k not in payload)]
    unknown = [f for f in fields if f.split(".")[0] not in valid]
    if unknown or not fields:
        return out.emit_err(args.json, {
            "code": "sp-unknown-field", "exit": 2, "fields": valid,
            "message": f"unknown field(s) {', '.join(unknown) or '(none given)'}; the top-level "
                       f"fields are {', '.join(valid)}"})
    row = {"ok": True}
    for path in fields:
        value = payload
        for part in path.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        row[path] = value
    row.update({k: payload[k] for k in _READ_SIGNALS if payload.get(k)})
    print(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
    return 0


def _role_line(policy: dict) -> str:
    """`mode M · agents A · action roles, …` — the role policy on one line."""
    actions = ", ".join(f"{a} {'/'.join(r) or '—'}" for a, r in policy["actions"].items())
    return f"mode {policy['mode']} · agents {policy['agents']} · {actions}"


def cmd_doctor(args, root: str, out: Emitter) -> int:
    findings: list[dict] = []
    # Configuration is the only local state this diagnostic owns. The specs front lives in
    # the provider, so there is no local phase tree, root, lock or migration shape to inspect.
    # The real failure mode of a machine-read config is `worktree_setup` written where
    # `worktreeSetup` was expected, followed by silence — the file is valid JSON, the key
    # is simply never looked at, and the setup that was declared never runs. Both findings
    # exist so that silence cannot happen; neither is an error, because a workspace with a
    # malformed config is still a workspace and every other command still works. What stops the
    # writes is said apart, by the role policy's own finding below.
    cfg = load_config(root)
    name = config_name(cfg.get("path"))
    if cfg["unparseable"]:
        findings.append(_finding("sp-config-unparseable", "warn",
                                 f"{name} is not valid JSON: {cfg['unparseable']}",
                                 path=CONFIG_FILE,
                                 remedy=f"fix the JSON, or remove {name} — an absent "
                                        f"config declares nothing and is not a finding"))
    for key in cfg["unknownKeys"]:
        findings.append(_finding("sp-config-unknown-key", "warn",
                                 f"{name} declares `{key}`, which nothing reads",
                                 path=CONFIG_FILE, key=key,
                                 remedy=f"the recognised key(s): {', '.join(CONFIG_KEYS)}"))
    document = repository_document(root)[0]
    for key in unknown_leaves(document) if isinstance(document, dict) else []:
        findings.append(_finding("sp-config-unknown-leaf", "warn",
                                 f"{name} declares `{key}`, which nothing reads — "
                                 f"its default applies",
                                 path=CONFIG_FILE, key=key,
                                 remedy="compare it with the keys `cq config schema` lists, "
                                        "or remove it"))
    twice = store_duplicates(root) if cfg["backend"] == "git" else []
    for said in [*configuration_warnings(root),
                 *([duplicate_keys_message("quenching:quenching.json", twice)] if twice else [])]:
        findings.append(_finding("sp-config-layer", "warn", said, path=CONFIG_FILE,
                                 remedy="join the declarations of each key into one, or fix the "
                                        "file it names"))
    # The one configuration error: until it is fixed, every write a role guards is refused.
    unread = unread_policy(root, cfg)
    if unread:
        findings.append(_finding(unread["code"], "error",
                                 f"every write the role policy guards is refused: {unread['message']}",
                                 path=unread.get("config", "quenching:quenching.json"),
                                 remedy="fix what the message names, then `cq specs roles` shows "
                                        "the policy that was read"))
    # The directory of people and teams (`quenching.specs.directory`) and the areas
    # (`quenching.specs.areas`), the milestones (`quenching.specs.iterations`):
    # the read kept what it could and named the rest; every issue is a `warn`, the remedy is an
    # edit of the file.
    for issue in (cfg.get("directoryIssues", []) + cfg.get("areaIssues", [])
                  + cfg.get("planIssues", []) + cfg.get("serviceIssues", [])
                  + cfg.get("flowIssues", []) + cfg.get("roleIssues", [])
                  + cfg.get("typeIssues", [])):
        extra = {k: v for k, v in issue.items() if k not in ("code", "message", "remedy")}
        findings.append(_finding(issue["code"], "warn", issue["message"], path=CONFIG_FILE,
                                 remedy=issue.get("remedy") or
                                 f"fix `specs.{issue['key']}` in the store branch's "
                                 f"quenching.json (or {name})", **extra))
    for key in RESERVED_TYPES:
        if key in cfg.get("workItemTypes", {}):
            findings.append(_finding(
                "sp-type-epic-reserved", "warn",
                f"`workItemTypes` declares `{key}`, which no new spec takes: the level is "
                f"derived from the document (`level: {key}`); a spec already typed `{key}` "
                f"still reads",
                path=CONFIG_FILE, type=key,
                remedy=f"remove `workItemTypes.{key}` once no spec needs its provider name"))
    if cfg.get("iterationsDeclared"):
        findings.append(_iterations_removed(
            f"{name} (or the store branch's quenching.json) declares `specs.iterations`, which "
            f"nothing reads since spec 2613 — iterations (sprints) left quenching; milestones "
            f"and `due` stay", "delete the `iterations` key", path=CONFIG_FILE, key="iterations"))
    document = repository_document(root)[0] or {}
    if "backend" in document and store_declaration(document) == "git":
        findings.append(_finding("sp-store-key-ignored", "info", f"{name}: {STORE_KEY_IGNORED}",
                                 path=CONFIG_FILE,
                                 remedy="nothing to do; the key can go once every clone runs a "
                                        "version without tracker stores"))
    if cfg["unknownBackend"]:
        findings.append(_finding("sp-config-unknown-backend", "warn",
                                 f"{name} declares backend `{cfg['unknownBackend']}`, "
                                 f"which is not supported and will be refused — no backend "
                                 f"is in effect",
                                 path=CONFIG_FILE, backend=cfg["unknownBackend"],
                                 remedy="remove the key: the only spec store is `git`"))
    # The config moved to `.claude/`, and a repo that upgrades without moving its file is the
    # one shape where every command keeps working while nothing it declared is read — the
    # silence the two findings above exist to prevent, reappearing one directory over. Named
    # here rather than merged in load_config: two configs with no stated winner is worse than
    # one that is plainly stranded.
    if cfg["legacyPath"]:
        findings.append(_finding("sp-config-legacy-location", "warn",
                                 f"`/.specs/{LEGACY_CONFIG_FILE}` is still on disk and is no "
                                 f"longer read — the plugin's config is {name}",
                                 path=f".specs/{LEGACY_CONFIG_FILE}",
                                 remedy=f"move its keys into {name} and delete it; "
                                        f"whatever it declares is doing nothing today"))

    # A slot is reused, so `acquire` runs the setup again over a tree that already holds what
    # the last run installed. A setup that assumes a fresh tree breaks on the second acquire;
    # the target says once that it does not, and the warning stops.
    if cfg.get("worktreeSetup"):
        from quenching.git.slots import setup_idempotent
        from quenching.specs.config import find_repo_root

        if not setup_idempotent(find_repo_root(root) or root):
            findings.append(_finding(
                "sp-config-setup-idempotence", "warn",
                f"{name} declares `worktreeSetup`, which `cq git worktree acquire` runs "
                "on every acquire of a reused slot — it must be idempotent",
                path=CONFIG_FILE, command=cfg["worktreeSetup"],
                remedy="make the setup safe to run over a slot that already holds its "
                       "dependencies, then declare `shared.worktreeSlots.setupIdempotent: true`"))

    findings.extend(_store_findings(root))
    findings.extend(_queue_findings(root))
    findings.extend(_service_findings(root, cfg))
    findings.extend(_integration_findings(root, cfg))
    findings.extend(_okr_findings(root, cfg))
    findings.extend(_project_findings(root, cfg))
    findings.extend(_step_findings(root, cfg))
    findings.extend(_finding_findings(root))
    return _emit_doctor(args, root, findings)


def _emit_doctor(args, root: str, findings: list[dict]) -> int:
    errors = [f for f in findings if f["severity"] == "error"]
    warnings = [f for f in findings if f["severity"] == "warn"]
    if args.json:
        print(json.dumps({"ok": not errors, **front_fields(root), "findings": findings},
                         indent=2, ensure_ascii=False))
    else:
        print(f"specs doctor — {root} ({len(errors)} error(s), "
              f"{len(warnings)} warning(s))")
        for f in findings:
            print(f"  [{f['severity']:<5}] {f['message']}  ({f['code']})")
            print(f"          remedy: {f['remedy']}")
        if not findings:
            print("  OK — workspace conforms.")
    return 1 if errors else 0
