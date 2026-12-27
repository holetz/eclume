"""The lines of old `## Discoveries`, sorted with no model before one is asked whether they hold.

Every function here is pure: the verbs (`commands.findings_import`) read the store and write. A line
is an *item*, a top-level bullet with its continuation lines. `blocked:` and `unblocked:` items are
no old line. A rule drops the items that already have a destination and those that are decisions or
proof; a doubtful one stays, because a wrong drop loses a finding in silence."""
from __future__ import annotations

import datetime
import hashlib
import re

from quenching.specs.parse.execution import OLD_SECTION
from quenching.specs.parse.sections import parse_sections

WINDOW_DAYS = 90
CAP = 50

_FENCE = re.compile(r"^ {0,3}(```|~~~)")
_BLOCK = re.compile(r"^(un)?blocked:")
_DATE = r"\d{4}-\d{2}-\d{2}(?:T[\d:]+Z?)?\s*(?:—|–|-|:)?\s*"
_LEAD = re.compile(rf"^(?:[*_`\[]+|{_DATE})+")
# A label ends in `:` or `—`, after an optional `(…)` and closing emphasis.
_END = r"(?:\s*\([^)]*\))?[*_`\]]*\s*(?::|—)"
_DECISION = ("decision", "decisão", "decisao")
_RECORD = ("red", "files-added", "measurement", "medição", "medicao", "proof", "prova", "verify",
           "verificação", "verificacao", "claim", "effort", "esforço", "esforco", "sweep",
           "varredura", "handoff", "conclude", "conclusão", "conclusao", "develop",
           "desenvolvimento", "authorization", "autorização", "autorizacao", "budget",
           "orçamento", "orcamento", "reopened", "reaberta", "reaberto")
_DESTINATION = ("promoted", "promovido", "promovida", "declined", "declinado", "declinada",
                "recusado", "recusada", "dismissed", "descartado", "descartada", "resolved",
                "resolvido", "resolvida")


def _labels(words: tuple[str, ...]) -> str:
    return rf"(?:{'|'.join(words)}){_END}"


_RULES = (
    ("decision", re.compile(_labels(_DECISION), re.I)),
    ("record", re.compile(
        rf"{_labels(_RECORD)}|(?:task|tarefa)\s+\S+\s+(?:unchecked|desmarcada)\b|"
        r"reopened\s+from\b|reaberta\s+do\b|release\s+window\b|janela\s+de\s+release\b", re.I)),
    ("destination", re.compile(_labels(_DESTINATION), re.I)),
    ("none", re.compile(r"(?:none|nenhum|nenhuma)\s*—", re.I)),
)
_STRUCK = re.compile(r"~~.+?~~", re.S)
_MARK = re.compile(r"→\s*`?#\d+|\bpromoted:\s*#?\d+|\bfixed in\s+`?(?:#\d+|[0-9a-f]{7,40}\b)", re.I)
_PATH = re.compile(r"(?<![\w.-])/?((?:[\w.-]+/)+[\w.-]*\w\.[A-Za-z]{1,5})(?![\w/])")


def split(body: str) -> list[tuple[bool, str]]:
    """The chunks of a section body in document order: `(True, …)` a top-level `- ` bullet with
    its continuation lines, `(False, …)` a line that belongs to none."""
    found: list[tuple[bool, list[str]]] = []
    current: list[str] | None = None
    blank: list[str] = []
    fence = None
    for line in body.splitlines():
        opened = _FENCE.match(line)
        if fence is None and line.startswith("- "):
            current, blank = [line], []
            found.append((True, current))
        elif not line.strip() and fence is None:
            blank.append(line)
            continue
        elif current is not None and (fence is not None or not blank or line[:1] in (" ", "\t")) \
                and not (fence is None and line.startswith("#")):
            current += [*blank, line]
            blank = []
        else:
            current, blank = None, []
            found.append((False, [line]))
        if opened:
            fence = None if fence == opened.group(1) else fence or opened.group(1)
    return [(item, "\n".join(lines)) for item, lines in found]


def text_of(block: str) -> str:
    """An item without its bullet marker."""
    return block[2:].strip()


def is_block_line(text: str) -> bool:
    return _BLOCK.match(text) is not None


def old_items(text: str) -> list[str]:
    """The old lines of a whole spec document, in order: every item of old `## Discoveries` that
    is no block line."""
    section = parse_sections(text, compute_filled=False).get(OLD_SECTION)
    chunks = split(section["body"]) if section else []
    return [held for item, block in chunks
            if item and (held := text_of(block)) and not is_block_line(held)]


def rule(text: str) -> str | None:
    """The rule that drops the item `text` (`decision`, `record`, `destination`, `none`, `mark`),
    or None when a model has to judge it."""
    head = _LEAD.sub("", text)
    for name, shape in _RULES:
        if shape.match(head):
            return name
    if _STRUCK.match(head) or _MARK.search(text):
        return "mark"
    return None


def line_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()[:12]


def line_key(spec: int, text: str) -> str:
    return f"import:{spec}:{line_hash(text)}"


def paths(text: str) -> list[str]:
    return list(dict.fromkeys(_PATH.findall(text)))


def file_class(text: str, exists) -> int:
    """0 when a file the line names is there, 1 when it names none, 2 when all of them are gone."""
    named = paths(text)
    if not named:
        return 1
    return 0 if any(exists(path) for path in named) else 2


def _day(value) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def window_start(archived_dates, since: str | None = None) -> str | None:
    """The first capture date of an archived spec inside the window: `since`, else
    `WINDOW_DAYS` before the newest of `archived_dates` (those of the archived specs that hold
    old lines). None when no date says."""
    if since:
        return since
    held = [day for day in map(_day, archived_dates) if day]
    return (max(held) - datetime.timedelta(days=WINDOW_DAYS)).isoformat() if held else None


def inside(phase: str, date, start: str | None) -> bool:
    """Whether a spec's lines are in the window: every open one, and an archived one captured
    since `start`."""
    day = _day(date)
    return phase == "plans" or bool(start and day and day.isoformat() >= start)


def order_key(line: dict, exists) -> tuple:
    """Open specs first; then by what the line's files say; then the newest spec first, the lines
    of one spec in their order. `line` holds `phase`, `date`, `spec`, `at` and `text`."""
    day = _day(line["date"])
    return (line["phase"] != "plans", file_class(line["text"], exists),
            -(day.toordinal() if day else 0), -line["spec"], line["at"])
