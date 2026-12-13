# ruff: noqa: INP001, S101, D103, PLR2004  # loose tests of the deploy scripts; deploy/ is not a Python package
"""Every `restore-backup.sh` invocation in docs/ must use flags the script accepts.

The script is the source of truth: the check derives the accepted modes, the `--repository`
values and the confirmation flag from `restore-backup.sh` itself, then parses each invocation
in `docs/` (code spans and fenced blocks) and refuses one the script would exit 2 on.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

DEPLOY = Path(__file__).parent
DOCS = DEPLOY.parent / "docs"
SCRIPT = (DEPLOY / "restore-backup.sh").read_text(encoding="utf-8")

# Modes that take an argument before the optional confirmation.
MODES = set(re.findall(r"^\s+(--[a-z-]+)\)", SCRIPT, re.MULTILINE))
REPOSITORIES = set(re.findall(r'"\$repository" == (\w+)', SCRIPT))
CONFIRM = set(re.findall(r"== (--confirm) \]\]", SCRIPT))
NEEDS_CONFIRM = {"--apply", "--database"}
INVOCATION = re.compile(r"restore-backup\.sh([^`\n]*)")


def invocations() -> list[tuple[Path, int, list[str]]]:
    found = []
    for doc in sorted(DOCS.rglob("*.md")):
        for number, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), 1):
            for match in INVOCATION.finditer(line):
                tail = re.split(r"\s+#|[;|&]", match.group(1))[0]
                try:
                    words = shlex.split(tail)
                except ValueError:
                    words = tail.split()
                found.append((doc, number, words))
    return found


def check(words: list[str]) -> str | None:
    """Return why the script would refuse these arguments, or None."""
    if len(words) < 2 or not any(w.startswith("--") for w in words):
        return None  # prose, or a bare mention of one flag (`restore-backup.sh --database`), is no invocation
    rest = list(words)
    if rest and rest[0] == "--repository":
        if len(rest) < 2 or rest[1] not in REPOSITORIES:
            return f"--repository takes {sorted(REPOSITORIES)}"
        rest = rest[2:]
    if not rest or rest[0] not in MODES:
        return f"mode {rest[:1]} is not one of {sorted(MODES)}"
    mode = rest[0]
    if mode in NEEDS_CONFIRM and (len(rest) < 3 or rest[2] not in CONFIRM):
        return f"{mode} needs {sorted(CONFIRM)} as its third argument"
    unknown = [w for w in rest[1:] if w.startswith("--") and w not in CONFIRM]
    return f"unknown flag {unknown}" if unknown else None


def test_script_flags_were_parsed() -> None:
    assert {"--test", "--apply", "--database", "--new-host"} <= MODES
    assert {"local", "offsite"} == REPOSITORIES
    assert {"--confirm"} == CONFIRM


def test_docs_have_restore_invocations() -> None:
    assert len([i for i in invocations() if len(i[2]) >= 2]) >= 5


def test_every_documented_restore_invocation_uses_flags_the_script_accepts() -> None:
    bad = [
        f"{doc.relative_to(DOCS.parent)}:{n}: {' '.join(words)} -> {why}"
        for doc, n, words in invocations()
        if (why := check(words))
    ]
    assert not bad, "\n".join(bad)


def test_the_check_refuses_the_old_flags() -> None:
    assert check(["--apply", "latest", "--confirmo"])
    assert check(["--repository", "fora", "--test"])
    assert check(["--database", "x.dump"])
    assert check(["--repository", "offsite", "--apply", "latest", "--confirm"]) is None


def test_scratch_names_in_docs_match_the_script() -> None:
    runbook = (DOCS / "project" / "deploy-producao.md").read_text(encoding="utf-8")
    for name in ("eclume_restore_test", "eclume-restore-test"):
        assert name in SCRIPT
        assert name in runbook
