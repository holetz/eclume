"""How an old spec store held a document in a tracker item, read back.

Nothing writes this form any more (the tests build old items with it): the marker that tells a spec from any
other item, the continuation comments of a long body, and the title the tracker keeps."""
from __future__ import annotations

import re

from quenching.common.frontmatter import key_name, parse_frontmatter


# HYBRID SERIALISATION — the WHOLE canonical document is one issue body, and a document too
# large for one body spills into continuation comments on that same issue.
#
# IT USED TO PUT `## Tasks` IN SUB-ISSUES, one per task, and that mapping is retired. It was
# chosen because `## Tasks` is the one section with a native tracker counterpart carrying its
# own state and identity, which is true and turned out not to be the question. The question is
# whether anything READS the native state, and nothing ever did: `parse_tasks` takes a task's
# checked/blocked from the raw block on both ends, never from the sub-issue, so the issue's own
# open/closed was a projection written and never consulted — the status the issue TITLE also
# held for its whole life, but costing one to three API calls per task per write instead of
# nothing. The title was fixed rather than retired, by making a read consult it
# (`hybrid_title_split`); a sub-issue could not be, because nothing about it was ever free.
# Measured on this repository on 2026-08-03: 68 spec issues against 689 task
# sub-issues, a listing of 8 pages and 4.4 MB taking 8.4s that EVERY specs command pays, and a
# `write_spec` on a ten-task spec spending twelve round trips where one would do.
#
# What the collapse buys, beyond the calls: the round-trip obligation `spec-backend.md` puts on
# an external backend stops being a property to check and becomes the thing that is stored. No
# anchors, no positional keys, no two-part retirement of a removed task's marker — the three
# mechanisms that produced this backend's only two measured defects (every `### N.` group
# heading dropped; a checked task's sub-issue born open). `- [ ]` in an issue body is a native
# GitHub task list anyway: it renders as a checkbox with a progress count, and ticking it in the
# web UI edits the document, which closing a sub-issue never did.
#
# THE MARKER ON THE BODY CARRIES NO IDENTITY. It used to carry `YYYY-MM-DD-<slug>.md`, and that
# prefix was the ONLY reason this marker held a date: the files backend read a spec's capture
# date out of its basename, so a store with no filenames had to keep a synthetic one to stay
# equal to it. The date is a frontmatter field now, read by the one shared derivation in every
# backend, and the marker is back to doing its one job.
#
# That job is what makes a spec issue distinguishable from an ordinary one, and it is why the
# marker did not simply disappear with the date: a repo's issue tracker belongs to its humans,
# and a backend that treated every open issue as a spec would list the bug reports and then
# write over them. An HTML comment is the one place in a markdown body that survives a round
# trip through GitHub's issue editor while staying invisible to a human reading the issue, and
# the same reasoning applies one level down to a continuation comment's own marker, below.
HYBRID_MARKER_RE = re.compile(
    r"\A<!--\s*quenching-spec(?:\s*:\s*\S+)?(?:\s+parts=(\d+))?"
    r"\s*-->[ \t]*\r?\n")


# `azure-boards`'s own marker shape — measured (task 6.1) that `System.Description` strips any
# HTML comment on write, in every position tried, which the comment form above cannot survive.
# A `display:none` div is the nearest equivalent that does: invisible once the field renders,
# present in the raw value every read gets. `hybrid_wrap`'s `fmt='div'` writes it; this is what
# reads it back.
#
# THAT INVISIBILITY HOLDS UNDER `Markdown` TOO, and it was not obvious that it would: the
# original measurement was taken while `System.Description` was `html`, where a div is
# unremarkable. Once the field carries `multilineFieldsFormat: Markdown` the renderer could
# just as well have escaped the tag and printed the marker as the first visible line of every
# card. Verified by inspection of WI 961489 on 2026-08-06, ten sections in and already
# converted: the div stays invisible and the frontmatter's `---` renders as a rule nobody
# minded. So the storage format does NOT change, and the `[//]: # (…)` comment form
# `## Alternatives Considered` holds in reserve stays unbuilt.
#
# The `;?` below is not decoration: Azure normalises `display:none` to `display:none;`, so a
# marker written by this tool and a marker read back from the API differ by one character.
HYBRID_DIV_MARKER_RE = re.compile(
    r'\A<div style="display:\s*none;?"\s*>\s*quenching-spec(?:\s*:\s*\S+)?'
    r'(?:\s+parts=(\d+))?'
    r"\s*</div>[ \t]*\r?\n")


def hybrid_unwrap(body: str) -> tuple[str, int]:
    """`(chunk, parts)` for a spec issue, or `("", 0)` for anything else.

    Line endings are normalised on the way in. GitHub stores and returns issue bodies with
    CRLF, so a document written as LF comes back different from what was stored — every section
    parse, every diff and the round-trip equality would all read that as content having changed.

    `parts` is what tells a reader whether the chunk it just got IS the document or only its
    head, and it is read from the body already in hand. A one-part spec — the normal case —
    never pays a call to discover there is nothing more to fetch.

    BOTH marker shapes are tried, comment first — the reader does not know which backend wrote
    what it was handed, and never needs to: exactly one of the two ever matches a given body.
    A legacy `: <slug>.md` payload still MATCHES and is discarded unread — the two regexes
    keep it optional so the 154 specs captured before the native ID landed stay readable
    without being rewritten. Identity belongs to the provider-native ID, never to this
    marker, so there is no third element left to hand back."""
    body = (body or "").replace("\r\n", "\n")
    for pattern in (HYBRID_MARKER_RE, HYBRID_DIV_MARKER_RE):
        m = pattern.match(body)
        if m:
            return body[m.end():], int(m.group(1) or 1)
    return "", 0


#: The opening of a spec's marker, in either form, wherever it is.
_MARKER_ANYWHERE = re.compile(
    r"(?:<!--|<div[^>]*display:\s*none[^>]*>)\s*quenching-spec(?![\w-])")
_CARD_MARKER = re.compile(r"\A(?:<!--|<div[^>]*>)\s*quenching-card(?![\w-])")
#: What Markdown shows as it is written: a fenced block, up to its end or the text's, an indented
#: line, and a span between backticks on one line.
_CODE = re.compile(
    r"^[ \t>*+\-\d.)]*(?P<fence>`{3,}(?=[^`\n]*$)|~{3,})(?s:.*?)(?:^[ \t>]*(?P=fence)[`~]*[ \t]*$|\Z)"
    r"|^(?: {4}|\t).*$"
    r"|(?<!`)(?P<span>`+)(?!`).*?(?<!`)(?P=span)(?!`)", re.M)
#: What to do with an item `marker_displaced` names.
MARKER_REMEDY = (
    "if it is a spec, edit its text so that the marker is the very first thing in it, on a line of "
    "its own; if it only quotes the marker, put it in a code block and take off any `spec:` label "
    "and the discovery tag")


def marker_displaced(body: str, by_tool: bool) -> bool:
    """Whether a text that is no spec holds the marker of one out of its place, which a reader that
    only looks at the start would leave behind in silence.

    A quotation is told apart by being code: outside it the host hides the marker, so nobody writes
    one there on purpose. `by_tool` says the item has a label or a tag only the tool writes, and
    then even one in code is not taken for a quotation. A card is no spec whatever its text says."""
    body = (body or "").replace("\r\n", "\n")
    if hybrid_unwrap(body)[1] or _CARD_MARKER.match(body) or not _MARKER_ANYWHERE.search(body):
        return False
    return by_tool or bool(_MARKER_ANYWHERE.search(_CODE.sub(" ", body)))


def marker_quoted(body: str, by_tool: bool) -> bool:
    """Whether a text that is no spec and no card holds the marker only as a quotation."""
    body = (body or "").replace("\r\n", "\n")
    return not (hybrid_unwrap(body)[1] or _CARD_MARKER.match(body) or marker_displaced(body, by_tool)
                ) and bool(_MARKER_ANYWHERE.search(body))


HYBRID_PART_MARKER_RE = re.compile(r"\A<!--\s*quenching-spec-part:\s*(\d+)/(\d+)"
                                   r"(?:\s+eol=(\d))?\s*-->[ \t]*\r?\n")
#: The label prefix the tool writes on the items it keeps a spec or a card in.
SPEC_LABEL = "spec:"


def hybrid_unwrap_part(body: str) -> tuple[int, str, bool]:
    """`(index, chunk, eol)` for a continuation comment, or `(0, "", False)` for a comment a
    human wrote. Ordinary discussion on a spec issue must stay possible."""
    body = (body or "").replace("\r\n", "\n")
    m = HYBRID_PART_MARKER_RE.match(body)
    if not m:
        return 0, "", False
    return int(m.group(1)), body[m.end():], m.group(3) == "1"


def filled(value) -> bool:
    """Whether `value` is a text that says something."""
    return isinstance(value, str) and bool(value.strip())


def unreadable_fields(held: dict, forms: dict) -> list[str]:
    """The names of `forms` whose value in `held` cannot be read, by the one rule of the readers: a
    field is either absent in the way its host documents, or well formed.

    `forms` maps a name to `(may be absent, is well formed)`. Whatever is neither was lost or
    changed on the way, and reading on would drop it from the document in silence."""
    return [name for name, (may_lack, well_formed) in forms.items()
            if not (well_formed(held[name]) if name in held else may_lack)]


def hybrid_part_total(body: str) -> int:
    """How many parts a continuation comment says its document has; 0 for a person's comment."""
    m = HYBRID_PART_MARKER_RE.match((body or "").replace("\r\n", "\n"))
    return int(m.group(2)) if m else 0


def hybrid_join(chunks: list[tuple[str, bool]]) -> str:
    """The document back from its parts.

    A chunk whose flag says the cut before it was a line boundary nudges its PREDECESSOR to end
    in a newline. `hybrid_split` slices verbatim and every such predecessor already ends that
    way; the nudge is there because an issue tracker is free to trim trailing whitespace off a
    body it stores, and a chunk that came back one newline short would weld itself to the line
    after it. A cut made MID-line is never nudged, because the newline would be this function's
    invention rather than the document's."""
    out: list[str] = []
    for chunk, eol in chunks:
        if out and eol and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out.append(chunk)
    return "".join(out)


def hybrid_title_join(stored: str, title: str) -> str:
    """Put `title:` and the `# <TITLE>` heading back, at the offsets `hybrid_title_split` cut
    them from. The inverse, and asserted as one by the round-trip case.

    A stored document that still HAS a `title:` was never projected — an older issue, or one
    whose shape `split` refused — and comes back untouched. That is the whole signal: `title`
    is a required frontmatter key, so its absence can only mean the store is holding it."""
    if str(parse_frontmatter(stored).get("title", "")).strip():
        return stored
    lines = stored.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return stored
    close = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if close is None:
        return stored
    # THE OFFSET `split` CUT FROM, re-derived the same way it was chosen: after `slug:`
    # for a legacy document that still leads on it, first otherwise. Inserting at a fixed
    # offset would reorder the frontmatter of every legacy spec on its next write, which is
    # the round trip this function exists to close.
    at = 2 if key_name(lines[1]) == "slug" else 1
    return "".join(lines[:at] + [f"title: {title}\n"] + lines[at:close + 2]
                   + [f"# {title}\n", "\n"] + lines[close + 2:])
