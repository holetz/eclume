"""Running the checks of the upgrade actions, and saying what is pending.

The only process this module starts is a check: a `cq` verb of class `read`, with no flag, from
the payload that is running. The `run` words of a `command` action are validated here and printed
as a command line; nothing here executes them, so a grant that covers `cq deploy` reaches no
command an action names. The line runs under that command's own grant."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

from quenching.common import upgrade
from quenching.common.output import shell_line
from quenching.mcp import catalog

CHECK_SECONDS = 60
LAUNCHER = r".agents\quenching\bin\cq.cmd" if os.name == "nt" else ".agents/quenching/bin/cq"
# A check's answer besides yes and unknown (`upgrade.YES`, `upgrade.UNKNOWN`).
NO = "no"


def owned_pillars(source: Path) -> set[str]:
    """The pillars `quenching-specs` owns, so no check can answer "module absent"."""
    document = json.loads((source / "assets" / "modules.json").read_text(encoding="utf-8"))
    return {package for module in document["modules"] if module["name"] == "quenching-specs"
            for package in module["owned"]["packages"]}


def _parses(pillar: str, argv: list[str]) -> bool:
    try:
        parser = catalog._pillar_parser(pillar)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            parser.parse_args(argv)
    except (SystemExit, AttributeError, KeyError, ImportError):
        return False
    return True


def check_refusal(words: list[str], pillars: set[str]) -> str | None:
    """Why `words` may not run as a check; `None` when they name a verb that only reads."""
    if any(word.startswith("-") for word in words):
        return "a check takes no flag"
    rows = [row for row in catalog.CATALOG.values()
            if words[:1 + len(row.path)] == [row.pillar, *row.path]]
    if not rows:
        return "it names no verb of the catalog"
    row = max(rows, key=lambda row: len(row.path))
    if row.cls != "read":
        return f"the verb is of class {row.cls}, not read"
    if row.pillar not in pillars:
        return f"quenching-specs does not own the pillar {row.pillar}"
    if not _parses(row.pillar, [*words[1:], "--json"]):
        return "the verb does not take these words and `--json`"
    return None


def validate(actions: dict[str, upgrade.Action], source: Path) -> None:
    """`PayloadError` for a check that does more than read, or a `run` that names no verb."""
    if not actions:
        return
    pillars = owned_pillars(source)
    for action in actions.values():
        for name, check in (("applies", action.applies), ("done", action.done)):
            why = check_refusal(check["cq"], pillars)
            if why:
                raise upgrade.PayloadError(f"upgrade action {action.id}: `{name}`: {why}")
        if action.run and (action.run[0] not in catalog.router().PILLARS
                           or not _parses(action.run[0], list(action.run[1:]))):
            raise upgrade.PayloadError(f"upgrade action {action.id}: `run` names no verb of cq "
                                       "that takes these words")


def load(source: Path) -> dict[str, upgrade.Action]:
    """The actions of the payload at `source`, parsed and validated."""
    actions = upgrade.load(source)
    validate(actions, source)
    return actions


def run_check(check: dict, target: Path) -> tuple[str, int | None]:
    """`(yes|no|unknown, exit)`. Only a JSON object on stdout with exit 0 or 1 is an answer: a
    Python traceback also exits 1."""
    try:
        done = subprocess.run(
            [sys.executable, catalog.ROUTER_PATH, *check["cq"], "--json"], cwd=target,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=CHECK_SECONDS, check=False,
            # A check reads: not even bytecode lands in the target.
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    except (OSError, subprocess.SubprocessError):
        return upgrade.UNKNOWN, None
    try:
        answered = done.returncode in (0, 1) and isinstance(json.loads(done.stdout), dict)
    except (ValueError, RecursionError):
        answered = False
    if not answered:
        return upgrade.UNKNOWN, done.returncode
    return (upgrade.YES if done.returncode == check["yes"] else NO), done.returncode


def answer(action: upgrade.Action, target: Path) -> tuple[str, dict | None]:
    """What the checks say of `action`, and the check that answered nothing, if one did.

    `done` is asked first: a finished action often no longer applies, and it must still count as
    finished for what it replaces."""
    done, done_exit = run_check(action.done, target)
    if done == upgrade.YES:
        return upgrade.DONE, None
    applies, applies_exit = run_check(action.applies, target)
    if applies == NO:
        return upgrade.NOT_APPLICABLE, None
    for state, check, code in ((done, action.done, done_exit),
                               (applies, action.applies, applies_exit)):
        if state == upgrade.UNKNOWN:
            return upgrade.UNKNOWN, {"check": shell_line(["cq", *check["cq"]]), "exit": code}
    return upgrade.YES, None


def _named(action: upgrade.Action, status: str) -> dict:
    return {"id": action.id, "title": action.title, "runner": action.runner, "status": status}


def evaluate(actions: dict[str, upgrade.Action], ids: list[str],
             target: Path) -> tuple[list[str], list[dict]]:
    """Run the checks of `ids`: the ids still pending, and one report entry for each. An unknown
    one withholds its steps and its command line."""
    answers = {action_id: answer(actions[action_id], target) for action_id in ids}
    kept = upgrade.settle(actions, {key: value[0] for key, value in answers.items()})
    report = []
    for action_id in kept:
        action, (state, failed) = actions[action_id], answers[action_id]
        if state == upgrade.UNKNOWN:
            report.append({**_named(action, "unknown"), **failed})
        elif action.runner == "command":
            report.append({**_named(action, "pending"),
                           "command": shell_line([LAUNCHER, *action.run])})
        else:
            report.append({**_named(action, "pending"), "do": list(action.do)})
    return kept, report


def recorded(actions: dict[str, upgrade.Action], ids) -> list[dict]:
    """The recorded ids the payload ships, named with no check run and nothing to follow."""
    known = sorted((actions[i] for i in ids if i in actions), key=upgrade.order_key)
    return [_named(action, "recorded") for action in known]


def lines(report: list[dict], unknown_ids: list[str], ignored: int) -> list[str]:
    """The human rendering of one report."""
    out = []
    for item in report:
        out.append(f"  {item['status']:<8} {item['id']} [{item['runner']}] {item['title']}")
        if "command" in item:
            out.append(f"    run: {item['command']}")
        out.extend(f"    - {step}" for step in item.get("do", ()))
        if "check" in item:
            code = "nothing" if item["exit"] is None else f"exit {item['exit']}"
            out.append(f"    `{item['check']}` answered {code}: steps withheld")
    if unknown_ids:
        out.append("  ids this cq does not ship, kept and not followed: " + ", ".join(unknown_ids))
    if ignored:
        out.append(f"  {ignored} value(s) in {upgrade.PENDING_LIST} are not action ids: ignored")
    return out
