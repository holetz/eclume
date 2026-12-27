"""Where a spec keeps the lines of its build, and how an old, a new and a mixed spec is read.

A block line stays in `## Discoveries`, a decision goes to `## Design` and the proof of the build to
`## Execution`. A finding is kept by the registry (`quenching.specs.findings`), never by a spec. The
lines `## Discoveries` held before this split are read where they are and never rewritten."""
from __future__ import annotations

import re

from quenching.specs.parse.edit import upsert_section

# The major that moves `blocked:` and `unblocked:` out of `## Discoveries`: an older `cq` in another
# worktree reads them only there. `test_discoveries_retired.py` fails once VERSION reaches it.
BLOCKS_IN_DISCOVERIES_BEFORE = 14

DECISIONS_HEADING = "### Decisions during the build"
# The section an older spec holds its lines in, and the block lines still go to.
OLD_SECTION = "Discoveries"

_ROUTES = (("blocked:", "Discoveries"), ("unblocked:", "Discoveries"), ("decision:", "Design"),
           ("claim:", "Execution"))
_BLOCK = re.compile(r"^- (un)?blocked:")
_DECISION = re.compile(r"^- (?:\d{4}-\d{2}-\d{2} — )?decision:")
_RECORD = re.compile(r"^- (?:files-added:|task \S+ unchecked:|reopened from the archive|effort:|"
                     r"claim:|release window abandoned)")


def route(text: str) -> str | None:
    """The section the line `text` belongs to by its prefix, or None for a finding."""
    return next((heading for prefix, heading in _ROUTES if text.startswith(prefix)), None)


def _outside_fences(lines: list[str]):
    fenced = False
    for at, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced:
            yield at, line


def _bullets(info: dict, *headings: str) -> list[str]:
    return [line for heading in headings
            for _, line in _outside_fences(
                (info["sections"].get(heading) or {}).get("body", "").splitlines())
            if line.startswith("- ")]


def record_lines(info: dict) -> list[str]:
    """The proof of the build, the old lines of `## Discoveries` first."""
    return [line for line in _bullets(info, "Discoveries", "Execution") if _RECORD.match(line)]


def decision_lines(info: dict) -> list[str]:
    return [line for line in _bullets(info, "Discoveries", "Design") if _DECISION.match(line)]


def old_notes(info: dict) -> list[str]:
    """What `## Discoveries` holds that is neither a block line nor a decision."""
    return [line for line in _bullets(info, "Discoveries")
            if not _BLOCK.match(line) and not _DECISION.match(line)]


def append(info: dict, heading: str, entry: str, date: str = "") -> str:
    """The document with `entry` as one more bullet of `heading`. In `## Design` it goes under its
    own sub-heading, dated, so it stays out of the sub-headings the design wrote."""
    section = info["sections"].get(heading)
    held = section["body"].rstrip() if section and section["filled"] else ""
    lines = held.split("\n") if held else []
    if heading == "Design":
        entry = f"{date} — {entry}" if date else entry
        headings = [(at, line) for at, line in _outside_fences(lines) if line.startswith("#")]
        start = next((at for at, line in headings if line.rstrip() == DECISIONS_HEADING), None)
        if start is None:
            lines += [*([""] if lines else []), DECISIONS_HEADING, "", f"- {entry}"]
        else:
            end = next((at for at, _ in headings if at > start), len(lines))
            while end > start + 1 and not lines[end - 1].strip():
                end -= 1
            lines[end:end] = [f"- {entry}"]
    else:
        lines.append(f"- {entry}")
    body = "\n".join(lines)
    gap = "" if held else "\n"
    # A section followed by another one keeps the blank line between them.
    end = "\n\n" if _is_followed(info, heading) else "\n"
    return upsert_section(info, heading, f"## {heading}\n{gap}{body}{end}")[0]


def _is_followed(info: dict, heading: str) -> bool:
    section = info["sections"].get(heading)
    return bool(section) and any(other["lineno"] > section["lineno"]
                                 for other in info["sections"].values())
