"""Whether the git governance a repository declares actually runs in this clone, for `cq doctor`.

`shared.git.protectBranches`, `shared.git.subjectPatterns`, `shared.gitIdentity.allowedEmails` and
`shared.git.leakCheck: block` are judged only by the githooks `cq deploy` ships, and the deploy writes no git configuration; the
OpenCode harness refuses nothing without the `quenching-guard` plugin. A declared control that
does not run here is a finding, one per control, each with the command that activates it. Report
only: nothing here writes."""
from __future__ import annotations

import os

from quenching.common.config import load_config, namespace, repeated_key, repository_document
from quenching.common.opencode_guard import (GITHOOKS, _hooks_path, _hooks_text, guard_report,
                                             hooks_call)

HOOKS_COMMAND = ".agents/quenching/bin/cq git hooks --write"
PLUGIN_COMMAND = "cq deploy --write"
LEAK_KEY = "shared.git.leakCheck"
LEAK_MODES = ("warn", "block")
HOOK_CONTROLS = (
    ("protectBranches", "shared.git.protectBranches (pre-commit and pre-push githooks)"),
    ("subjectPatterns", "shared.git.subjectPatterns (commit-msg githook)"),
    ("gitIdentity", "shared.gitIdentity.allowedEmails (pre-commit and pre-push githooks)"),
    ("leakCheck", f"{LEAK_KEY}: block (pre-commit and pre-push githooks)"),
)


def leak_mode(root: str) -> tuple[str, list[str]]:
    """`(mode, warnings)` of `shared.git.leakCheck`, read raw from the repository's own file so no
    user or local layer relaxes a declared block. What cannot be read is `warn`, and said."""
    document, info, refusal = repository_document(root)
    if refusal or info.get("unparseable"):
        return "warn", [f"the configuration cannot be read, so {LEAK_KEY} is unknown"]
    warnings = []
    if twice := repeated_key(info.get("duplicateKeys"), LEAK_KEY):
        warnings.append(f"`{twice}` is declared more than once, so {LEAK_KEY} may not be the one "
                        "meant; join the declarations")
    shared = (document or {}).get("shared")
    git = shared.get("git") if isinstance(shared, dict) else None
    value = git.get("leakCheck", "warn") if isinstance(git, dict) else "warn"
    if value not in LEAK_MODES:
        warnings.append(f"{LEAK_KEY} is not one of {', '.join(LEAK_MODES)}; it only warns")
        value = "warn"
    return value, warnings


def leak_hooks(root: str) -> dict:
    """What the leak check does in this clone: `{deployed, hooksPath, active, mode, warnings,
    command}`; `active` when the hooks git runs call it, `None` when git could not answer."""
    readable, hooks_path = _hooks_path(root)
    active = None if readable is None else bool(hooks_path) and hooks_call(
        root, hooks_path, "git leak", "security leak", "assets/githooks/{name}")
    mode, warnings = leak_mode(root)
    return {"deployed": os.path.isdir(os.path.join(root, GITHOOKS)), "hooksPath": hooks_path,
            "active": active, "mode": mode, "warnings": warnings,
            "command": None if active else HOOKS_COMMAND if not hooks_path
            else f"the hooks in core.hooksPath {hooks_path} must call {GITHOOKS}"}


def declared_controls(root: str) -> dict:
    shared = namespace(load_config(root, detect_provider_info=False), "shared")
    git = shared.get("git") if isinstance(shared.get("git"), dict) else {}
    identity = shared.get("gitIdentity")
    return {"protectBranches": git.get("protectBranches") is True,
            "subjectPatterns": bool(git.get("subjectPatterns")),
            "gitIdentity": isinstance(identity, dict) and "allowedEmails" in identity,
            "leakCheck": leak_mode(root)[0] == "block"}


def _hooks_command(githooks_report: dict) -> str:
    if githooks_report.get("hooksPath"):
        # A set core.hooksPath is never overwritten: name what its hooks must call.
        return (f"core.hooksPath {githooks_report['hooksPath']} holds no executable shipped hook; "
                f"its hooks must call {GITHOOKS}")
    return HOOKS_COMMAND


def report(root: str, env: dict | None = None, *, harnesses: list[str] | None = None) -> dict:
    """`{declared, active, findings}`: what the repository declares, what runs, what does not."""
    declared = declared_controls(root)
    guard = guard_report(root, env, harnesses=harnesses)
    githooks, hooks_path = _hooks_path(root)
    declared["opencode"] = guard is not None
    active = {"githooks": githooks, "hooksPath": hooks_path,
              "guardPlugin": None if guard is None else guard["installed"]}
    findings = []
    if githooks is False:
        command = _hooks_command({"hooksPath": hooks_path})
        findings = [{"control": key, "message": f"{label} is declared but its githook does not "
                                                 "run in this clone",
                     "command": command} for key, label in HOOK_CONTROLS if declared[key]]
    if guard is not None and not guard["installed"]:
        findings.append({"control": "opencode",
                         "message": "the opencode harness is deployed without the "
                                    "quenching-guard plugin; " + _hooks_text(guard),
                         "command": PLUGIN_COMMAND})
    return {"declared": declared, "active": active, "findings": findings}


def lines(governance: dict) -> list[str]:
    return [f"governance: {item['control']} inert — {item['message']}; run: {item['command']}"
            for item in governance["findings"]]
