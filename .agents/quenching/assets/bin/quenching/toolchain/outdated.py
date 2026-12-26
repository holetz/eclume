"""`cq toolchain outdated`: the newer versions and the known vulnerabilities of what a repository
depends on (spec 3063). It reports; only the target's own policy makes it answer exit 1."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quenching.common.ecosystems import ACTIONS, NPM, UV, declared
from quenching.specs.selective import SEVERITIES, load_vulnerability_policy
from quenching.toolchain.sources import UNKNOWN, Answer, actions_answer, npm_answer, uv_answer

# A version younger than this may still be withdrawn, or turn out to be an attack.
WAIT_DAYS = 7
POLICY_KEY = "specs.release.blockVulnerabilityFrom"
_READERS = {UV: uv_answer, NPM: npm_answer}


def _ask(root: Path, ecosystem: str, exact: list[str], cutoff: str) -> Answer:
    if ecosystem not in (*_READERS, ACTIONS):
        return Answer(reasons=["this check reads uv, npm and GitHub Actions only"])
    if not exact:
        return Answer(reasons=["no action is pinned by SHA" if ecosystem == ACTIONS
                               else "declared without a lock"])
    if ecosystem == ACTIONS:
        return actions_answer(root, exact, cutoff)
    answer = Answer()
    for lock in exact:
        answer.add(_READERS[ecosystem](root, lock, cutoff))
    return answer


def _blocks(row: dict[str, Any], policy: str) -> bool:
    """An unknown severity blocks too: nothing shows it is below the declared one."""
    return (row["severity"] == UNKNOWN
            or SEVERITIES.index(row["severity"]) >= SEVERITIES.index(policy))


def check(root: str, now: datetime | None = None) -> tuple[dict[str, Any] | None, dict]:
    """The payload, or a refusal of the declared policy."""
    policy, refusal = load_vulnerability_policy(root)
    if refusal:
        return None, refusal
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=WAIT_DAYS)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    rows = []
    for name, item in declared(root).items():
        answer = _ask(Path(root), name, item.exact, cutoff)
        rows.append({
            "ecosystem": name,
            "state": "not-measured" if answer.reasons else "measured",
            "reasons": list(dict.fromkeys(answer.reasons)),
            "sources": item.exact,
            "notCompared": [*item.loose, *answer.not_compared],
            "updates": answer.updates,
            "vulnerabilities": answer.vulnerabilities,
        })
    blocking = [f"{row['name']} {row['current']}: {row['id']}" for part in rows
                for row in part["vulnerabilities"] if policy and _blocks(row, policy)]
    return {"ok": not blocking, "root": root, "waitDays": WAIT_DAYS, "publishedBefore": cutoff,
            "policy": {"key": POLICY_KEY, "from": policy}, "blocking": blocking,
            "ecosystems": rows}, {}


def _place(row: dict[str, Any], part: dict[str, Any]) -> str:
    """Which lock a row is about, where the ecosystem has more than one."""
    return f" [{row['path']}]" if "path" in row and len(part["sources"]) > 1 else ""


def human(payload: dict[str, Any]) -> str:
    if not payload["ecosystems"]:
        return "toolchain outdated — no dependency ecosystem is declared"
    lines = [f"toolchain outdated — versions published before {payload['publishedBefore']} "
             f"({payload['waitDays']}-day wait)"]
    for part in payload["ecosystems"]:
        lines.append(f"{part['ecosystem']}: {part['state']}; {len(part['updates'])} update(s), "
                     f"{len(part['vulnerabilities'])} vulnerability(ies)")
        lines += [f"  not measured: {reason}" for reason in part["reasons"]]
        lines += [f"  {row['level']:<5} {row['name']} {row['current']} -> {row['target']}"
                  f"{_place(row, part)}"
                  for row in part["updates"]]
        lines += [f"  {row['severity']:<8} {row['name']} {row['current']} {row['id']} "
                  f"(fixed in {row['fixedIn'] or 'no known version'})"
                  f"{_place(row, part)}"
                  for row in part["vulnerabilities"]]
        lines += [f"  not compared: {item}" for item in part["notCompared"]]
    if payload["blocking"]:
        lines.append(f"BLOCKED by {payload['policy']['key']}: {payload['policy']['from']} — "
                     f"{len(payload['blocking'])} vulnerability(ies)")
    return "\n".join(lines)
