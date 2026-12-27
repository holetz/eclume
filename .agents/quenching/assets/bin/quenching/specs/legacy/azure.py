"""The old Azure Boards store, read only: what `cq specs migrate --to git` reads and
`cq specs tracker-store` looks at. Nothing here writes: `AzureReader` has no write method.

The transport (`_az_run`, its refusals and the project's resolution) stays in `backends/azure.py`,
which the card uses too, and is reached through that module."""
from __future__ import annotations

import json
import os
import re
import tempfile

from quenching.common.config import config_name
from quenching.specs.backends import azure as az_mod
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.config import AZ_DEFAULT_DISCOVERY_TAG
from quenching.specs.legacy.hybrid import (MARKER_REMEDY, SPEC_LABEL, filled, hybrid_title_join,
                                           hybrid_unwrap, marker_displaced,
                                           marker_quoted, unreadable_fields)
from quenching.specs.parse import PHASES, declared_tags, derive_info


# WIQL answers at most this many ids; at the ceiling the listing may be truncated.
AZ_WIQL_LIMIT = 20_000


def azure_query_wiql(project: str, area_path: str | None, discovery_tag: str | None) -> str:
    """The WIQL this backend's listing runs.

    THE PROJECT IS NAMED LITERALLY, NEVER `@project`. Measured on this org (az 2.89.0 +
    azure-devops 1.0.6): the macro resolves to nothing and the query exits 0 with byte-empty
    stdout AND stderr — identical to a query that legitimately matches zero work items. There
    is no signal at the transport layer to tell the two apart, so the literal name is the
    only fix; a refusal keyed on empty output would refuse the ordinary "no specs yet" case
    just as often as the macro bug it was meant to catch.

    `area_path` and `discovery_tag` are optional here — they come from `azurePlacement` in
    `.agents/quenching.json`, which the opener reads and hands the backend. Unset,
    the query is scoped by project alone, which is the same breadth it always had."""
    clauses = [f"[System.TeamProject] = '{project}'"]
    if area_path:
        clauses.append(f"[System.AreaPath] = '{area_path}'")
    if discovery_tag:
        clauses.append(f"[System.Tags] CONTAINS '{discovery_tag}'")
    return f"SELECT [System.Id] FROM WorkItems WHERE {' AND '.join(clauses)}"


# `workitemsbatch`'s own ceiling — measured against Microsoft's documented limit for the
# resource, not guessed. `_show_many` pays 1 + ⌈N/200⌉ calls for a listing instead of 1 + N.
AZ_BATCH_SIZE = 200


# The fields `_show_many` actually reads back, via `_field`: identity, title, state, the
# hybrid-wrapped document, tags (pulled forward at §2.6 for the untagged-marker sweep), and
# — §3.3 — the assignee and the two scheduling dates that round out the four stored fields.
AZ_BATCH_FIELDS = ("System.Id", "System.Title", "System.State", "System.Description",
                   "System.Tags", "System.AssignedTo",
                   "Microsoft.VSTS.Scheduling.StartDate",
                   "Microsoft.VSTS.Scheduling.TargetDate")


def azure_restore_trailing_newline(doc: str) -> str:
    """Undo the one transport artefact `az`'s `@file` field mechanism leaves on every read:
    measured (task 6.2), it strips EVERY trailing newline unconditionally — `"x\\n"`,
    `"x\\n\\n\\n"` and `"x"` all read back as `"x"`, so whether the document ended in a
    newline cannot survive the round trip in either direction. Every document this tool ever
    writes ends in exactly one (`TEMPLATE_SPEC`, `capture_form`, every section writer) —
    restoring it here is not a guess, it is undoing a transport artefact, on the one backend
    whose transport has it.

    THAT ARTEFACT IS HISTORY, AND THIS IS NOW COMPATIBILITY RATHER THAN A LIVE CORRECTION.
    `@file` was the WRITE mechanism, deleted with `_az_patch`'s arrival; a document now
    leaves as JSON in an `az rest` body and comes back as JSON from `workitemsbatch`, and
    neither touches the trailing newline. Measured 2026-08-07 against the real org: the same
    section written back verbatim twice sent a patch the FIRST time — `System.Description`
    still stored in the stripped form the old transport left — and, the second time, no
    patch at all. So the stored value converges after one write, and this function's job is
    documents written before that change. It stays because it is a no-op on an
    already-terminated document, and because nothing migrates the ones already stored."""
    if doc and not doc.endswith("\n"):
        return doc + "\n"
    return doc


def _person(value) -> bool:
    if isinstance(value, dict):
        value = value.get("uniqueName") or value.get("displayName")
    return filled(value)


def _date(value) -> bool:
    return isinstance(value, str) and bool(re.match(r"\d{4}-\d\d-\d\dT", value))


def _text(value) -> bool:
    return isinstance(value, str)


#: The fields of a work item as Azure's REST reference gives them. A field with no value is not in
#: the answer, even when it was asked for, so all but the two every item has may be absent. A person
#: is an identity object, or a `Name <mail>` string.
AZ_FORMS = {"System.Title": (False, filled), "System.State": (False, filled),
            "System.Description": (True, _text), "System.Tags": (True, _text)}
#: What is read of a spec only.
AZ_SPEC_FORMS = {"System.AssignedTo": (True, _person),
                 "Microsoft.VSTS.Scheduling.StartDate": (True, _date),
                 "Microsoft.VSTS.Scheduling.TargetDate": (True, _date)}


def _unread(message: str, *ids: int) -> BackendRefusal:
    return BackendRefusal({"code": "sp-az-item-unreadable", "exit": 2, "items": list(ids),
                           "message": message + "; nothing was read and nothing was written"})


def _disagree(message: str, ids, remedy: str) -> BackendRefusal:
    return BackendRefusal({
        "code": "sp-az-listing-mismatch", "exit": 2, "items": sorted(ids), "remedy": remedy,
        "message": f"{message}: {', '.join(map(str, sorted(ids)))}; nothing was read and nothing "
                   "was written"})


class AzureReader:
    """Specs held as Azure Boards work items, read through `az`: one item is one spec, the whole
    document in `System.Description`, and the declared archive state means closed.

    The listing is fetched once and kept for the life of the object.

    It reads the whole store or refuses (`_proved_items`): what calls it moves the specs elsewhere or
    says there are none, and a spec that was not read would be left behind in silence."""

    name = "azure-boards"
    #: What Azure's answers cannot prove, for whoever moves the specs to say.
    unchecked = (
        "an assignee or a date that Azure lost on the way, because it leaves an empty field out: "
        "compare the specs that came with none",
        "a spec that both queries of Azure leave out: compare the count and the ids",
        "a spec whose text a person put whole in a code block, or emptied, and that has neither the "
        "discovery tag nor a `spec:` tag, which reads as an ordinary item")

    def __init__(self, org: str, project: str, states: dict, cwd: str,
                 area_path: str | None = None, discovery_tag: str | None = None) -> None:
        self.org = org
        self.project = project
        self.states = states
        self.cwd = cwd
        self.area_path = area_path
        self.discovery_tag = discovery_tag
        #: Ids of the ordinary items that only quote the spec marker, filled by the listing.
        self.quoting: list[int] = []
        # descriptor, id, shell doc, native title, the four stored fields, and the RAW
        # System.Tags the tag reconciliation of a write diffs against — the last costs
        # no call of its own, and is the one place tags are seen before `declared_tags`.
        self._rows: list[tuple[dict, int, str, str, dict, list[str]]] | None = None

    # -- transport ---------------------------------------------------------- #
    def _az_raw(self, action: str, *argv: str, expect: str = "object"):
        """One `az` call outside the `boards` command group, parsed. Raises `BackendRefusal`
        for every way it can fail — the shared half `_az` wraps with the `boards` prefix
        every other call in this backend uses. `workitemsbatch` (`_show_many`) is the one
        caller that needs `az devops invoke` instead.

        `--org` on every call rather than relying on the configured default, for the same
        reason `_az` does: resolution already read it once, and a human changing their `az`
        defaults mid-session must not silently redirect a write to another project.

        `expect='object'` (the default) refuses on exit 0 with empty stdout; `expect='array'`
        never does — see `az_refusal`."""
        code, out, err = az_mod._az_run(self.cwd, *argv, "--org", self.org, "--output", "json")
        if code != 0:
            raise BackendRefusal(az_mod.az_refusal(action, code, out, err))
        if expect == "object" and not (out or "").strip():
            raise BackendRefusal(az_mod.az_refusal(action, 0, out, err))
        try:
            return json.loads(out or "null")
        except json.JSONDecodeError as e:
            raise BackendRefusal({
                "code": "sp-az-bad-response", "exit": 2, "action": action,
                "message": f"`az` exited 0 while {action} but its output is not JSON: {e}",
            }) from e

    def _az(self, action: str, *argv: str, expect: str = "object"):
        """One `az boards` call — see `_az_raw`, which this delegates to with the `boards`
        prefix every call but the batch read shares."""
        return self._az_raw(action, "boards", *argv, expect=expect)

    def _field(self, item: dict, name: str) -> str:
        return str((item.get("fields") or {}).get(name, "") or "")

    def _phase_of(self, item: dict) -> str:
        return "archive" if self._field(item, "System.State") == self.states["archive"] \
            else "plans"

    def _raw_tags(self, item: dict) -> list[str]:
        """`System.Tags` split, RAW — the discovery tag and the `spec:` rendering included.
        Only the write path's reconciliation wants them this way; every reader goes through
        `declared_tags` over the result."""
        return [t.strip() for t in self._field(item, "System.Tags").split(";") if t.strip()]

    def _native_fields(self, item: dict) -> dict:
        """`tags`/`assignee`/`start`/`target`, reassembled from their native counterparts —
        the READ half of `## Design` §Stored is not projected. `System.AssignedTo` comes
        back as an identity object (`displayName`/`uniqueName`), never a plain string;
        `System.Tags` is `; `-joined. The two scheduling fields come back as a full datetime
        (`2026-01-01T03:00:00Z`); only the date is stored.

        `declared_tags` IS THE FILTER, and it removes two things rather than one: the
        discovery tag (this backend's index) and every `spec:` name (the rendering of derived
        state). Neither is part of what a spec declared, and reassembling either would make
        the next write reaffirm it as the document's own content.

        `uniqueName` (the UPN/e-mail), NEVER `displayName` — measured on this org (task 6.1):
        `--assigned-to` refuses a display name outright (`is an unknown identity`) and only
        resolves a UPN. Reading `displayName` back would read a value this same backend could
        never write again, failing the same-fact-read-back test `spec-backend.md` sets."""
        out: dict = {}
        tags = declared_tags(self._raw_tags(item), self.discovery_tag)
        if tags:
            out["tags"] = tags
        assigned = (item.get("fields") or {}).get("System.AssignedTo")
        if isinstance(assigned, dict):
            name = assigned.get("uniqueName") or assigned.get("displayName")
            if name:
                out["assignee"] = name
        elif isinstance(assigned, str) and assigned.strip():
            out["assignee"] = assigned.strip()
        for key, ref in (("start", "Microsoft.VSTS.Scheduling.StartDate"),
                         ("target", "Microsoft.VSTS.Scheduling.TargetDate")):
            value = self._field(item, ref)
            if value:
                out[key] = value[:10]
        return out

    def _guard_wiql(self, action: str, found: list) -> list:
        """Refuse a WIQL result that reached the API's id ceiling: it may be truncated, and a
        listing derived from a cut-short result would read the missing specs as absent."""
        if isinstance(found, list) and len(found) >= AZ_WIQL_LIMIT:
            raise BackendRefusal({
                "code": "sp-az-wiql-truncated", "exit": 2, "action": action,
                "limit": AZ_WIQL_LIMIT, "observed": len(found),
                "message": f"the WIQL query returned {len(found)} work items while {action}, "
                           f"the API's ceiling of {AZ_WIQL_LIMIT}; the listing may be "
                           f"truncated, so nothing was derived from it — narrow the area "
                           f"path or archive old work items",
            })
        return found

    # -- the listing, fetched once ------------------------------------------- #
    def _load(self) -> list[tuple[dict, int, str, str, dict, list[str]]]:
        if self._rows is None:
            self._rows = [row for row in map(self._row_of, self._proved_items()) if row]
        return self._rows

    def _guard_batch(self, wanted: list[int], items: list[dict]) -> None:
        """Refuse a batch read that did not bring every item it was asked for."""
        missing = sorted(set(wanted) - {int(item.get("id") or 0) for item in items})
        if missing:
            raise BackendRefusal({
                "code": "sp-az-batch-short", "exit": 2, "missing": missing,
                "action": "reading the queried work items in batch",
                "message": f"the WIQL query named {len(wanted)} work item(s) but the batch "
                           f"read returned {len(items)}; missing ids {missing} — the listing "
                           f"was cut short, so nothing was derived from it",
                "remedy": "re-run the command — this is a transport fault, not a state",
            })

    def _queried(self, action: str, tag: str | None) -> set[int]:
        """The ids one WIQL query names. `az` prints nothing for a query with no match, and also
        when the answer was lost: the caller decides what silence means."""
        found = self._az(action, "query", "--project", self.project, "--wiql",
                         azure_query_wiql(self.project, self.area_path, tag), expect="array")
        self._guard_wiql(action, found)
        if found is None:
            return set()
        ids = [row.get("id") if isinstance(row, dict) else None for row in found] \
            if isinstance(found, list) else [None]
        if not all(isinstance(i, int) and not isinstance(i, bool) and i > 0 for i in ids):
            raise _unread(f"`az` answered a row that is not a work item with an id while {action}")
        return set(ids)

    def _proved_items(self) -> list[dict]:
        """Every work item of the area, each one readable, after two queries agreed on the specs.

        The second query asks for the area without the tag, and its items are all read, so a spec
        the tag query omits is found by its own marker. An id that both omit is not."""
        tagged = self._queried("querying the work items with the discovery tag", self.discovery_tag)
        area = self._queried("querying every work item of the area", None)
        if not area:
            raise BackendRefusal({
                "code": "sp-az-empty-listing", "exit": 2,
                "message": f"no work item came back for `azurePlacement.areaPath` {self.area_path!r}: `az` prints "
                           "nothing both for an area with no item and for an answer that was lost, "
                           "so nobody can say that there is no spec; nothing was read and nothing "
                           "was written",
                "remedy": "check `azurePlacement.areaPath` and run it again; if the area really is "
                          'empty, set `"backend": "git"` in the configuration by hand'})
        if tagged - area:
            raise _disagree("the query of the whole area omits work items the tag query names",
                            tagged - area, "run it again")
        items = self._show_many(sorted(area))
        if not all(isinstance(item, dict) and isinstance(item.get("id"), int) for item in items):
            raise _unread("the batch read brought an entry that is not a work item with an id")
        ids = [item["id"] for item in items]
        if len(ids) != len(set(ids)):
            twice = sorted({i for i in ids if ids.count(i) > 1})
            raise _unread(f"the batch read brought work item(s) {', '.join(map(str, twice))} twice",
                          *twice)
        self._guard_batch(sorted(area), items)
        lost = [item["id"] for item in items
                if self._is_spec(item, item["id"] in tagged) and item["id"] not in tagged]
        if lost:
            raise _disagree(f"work items hold a spec and the query of the tag "
                            f"'{self.discovery_tag}' does not name them", lost,
                            f"run it again; if they are named again, put the tag "
                            f"'{self.discovery_tag}' back on them")
        displaced = [item["id"] for item in items if marker_displaced(
            self._field(item, "System.Description"), item["id"] in tagged or self._by_tool(item))]
        if displaced:
            raise _unread(f"work item(s) {', '.join(map(str, displaced))}: the text holds the hidden "
                          f"marker of a spec, and not at its start; {MARKER_REMEDY}", *displaced)
        self.quoting = sorted(item["id"] for item in items if marker_quoted(
            self._field(item, "System.Description"), item["id"] in tagged or self._by_tool(item)))
        return items

    def _by_tool(self, item: dict) -> bool:
        """Whether the item has a tag only the tool writes, on a spec or a card."""
        return any(tag.startswith(SPEC_LABEL) for tag in self._raw_tags(item))

    def _is_spec(self, item: dict, tagged: bool) -> bool:
        """Whether the item holds a spec, by the marker its text starts with. Refuses one whose
        fields cannot be read. Azure leaves an empty description out, so an item with no text is an
        ordinary one only when neither the tag query nor a `spec:` tag says a spec was there."""
        number, fields = item["id"], item.get("fields")
        if not isinstance(fields, dict):
            raise _unread(f"work item {number} came back with no fields", number)
        wrong = unreadable_fields(fields, AZ_FORMS)
        text = "" if wrong else fields.get("System.Description", "")
        marked = bool(hybrid_unwrap(text)[1])
        if marked:
            wrong = unreadable_fields(fields, AZ_SPEC_FORMS)
        # The query found the item by its tag, so the tag is among what the item brings.
        if not wrong and tagged and (self.discovery_tag or "").lower() not in fields.get(
                "System.Tags", "").lower():
            wrong = ["System.Tags"]
        if wrong:
            raise _unread(f"work item {number} came back with no readable {', '.join(wrong)}",
                          number)
        if not text.strip() and (tagged or self._by_tool(item)):
            raise _unread(f"work item {number} is tagged as a spec, and its text came back empty",
                          number)
        return marked

    def _row_of(self, item: dict) -> tuple[dict, int, str, str, dict, list[str]] | None:
        """One work item as a listing row, or None where the marker says it is not a spec.

        The marker is what tells a spec apart from the project's real backlog, which this
        backend must never list and must never write over — so an ordinary work item a human
        created answers None here rather than being carried any further."""
        doc, parts = hybrid_unwrap(self._field(item, "System.Description"))
        if not parts:
            return None
        item_id = int(item.get("id") or 0)
        phase = self._phase_of(item)
        return ({
            "id": item_id, "phase": phase, "folder": phase, "legacy": False,
            "path": f"{self.org.rstrip('/')}/{self.project}/_workitems/edit/{item_id}",
        }, item_id, azure_restore_trailing_newline(doc),
            self._field(item, "System.Title"), self._native_fields(item),
            self._raw_tags(item))

    def _show_many(self, ids: list[int]) -> list[dict]:
        """Every work item's requested fields, `AZ_BATCH_SIZE` ids per call via
        `az devops invoke --resource workitemsbatch` — 1 + ⌈N/200⌉ calls for a listing rather
        than 1 + N. `az boards work-item show` takes a single id and has no batch form; the
        REST resource does."""
        items: list[dict] = []
        for start in range(0, len(ids), AZ_BATCH_SIZE):
            chunk = ids[start:start + AZ_BATCH_SIZE]
            fd, path = tempfile.mkstemp(suffix=".json", prefix="quenching-az-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump({"ids": chunk, "fields": list(AZ_BATCH_FIELDS)}, fh)
                result = self._az_raw(
                    f"reading {len(chunk)} work item(s) in batch", "devops", "invoke",
                    "--area", "wit", "--resource", "workitemsbatch",
                    "--route-parameters", f"project={self.project}",
                    "--http-method", "POST", "--in-file", path, "--api-version", "7.1")
            finally:
                os.unlink(path)
            value = result.get("value") if isinstance(result, dict) else None
            items.extend(value if isinstance(value, list) else [])
        return items

    # -- the five primitives -------------------------------------------------- #
    def list_specs(self, phase: str | None = None) -> list[dict]:
        rows = [dict(d) for d, _, _, _, _, _ in self._load()
                if phase is None or d["phase"] == phase]
        return sorted(rows, key=lambda r: (PHASES.index(r["phase"]), r["id"]))

    def read_spec(self, spec_id: str | int) -> tuple[dict | None, dict]:
        """One spec, by the work-item ID the board allocated.

        The same two paths `github`'s own `read_spec` documents, for the same reason: a
        direct `workitemsbatch` for one item when nothing has been loaded — which is what
        the native ID buys — and the row `_load` already holds when a listing in this same
        process paid for it."""
        try:
            item_id = int(spec_id)
        except (TypeError, ValueError):
            return None, {"code": "sp-unknown-id", "exit": 1, "id": spec_id,
                          "message": f"no spec with id '{spec_id}'"}
        row = None
        if self._rows is not None:
            row = next((r for r in self._rows if r[1] == item_id), None)
        if row is None:
            items = self._show_many([item_id])
            row = self._row_of(items[0]) if items else None
        if not row:
            return None, {"code": "sp-unknown-id", "exit": 1, "id": spec_id,
                          "message": f"no spec with id '{spec_id}'"}
        spec, full_text, native_title, native_fields = (dict(row[0]), row[2], row[3], row[4])
        info = derive_info(spec, hybrid_title_join(full_text, native_title))
        # REASSEMBLED, not re-parsed: the stored document never carries these four keys
        # (`write_spec` strips them — §Stored is not projected), so the native fields ARE
        # the only copy, and they win outright over whatever the raw text happened to say.
        info["frontmatter"].update(native_fields)
        return info, {}


def azure_store_refusal(cfg: dict) -> dict | None:
    """The refusal of a configuration that does not say where the old store is, or None."""
    if not cfg["azureStates"]:
        return {
            "code": "sp-az-no-states", "exit": 2, "config": cfg["path"],
            "message": "backend 'azure-boards' needs the phase-to-state mapping declared in "
                       f"{config_name(cfg['path'])} — add "
                       '`"azureStates": {"plans": "<your active state>", "archive": '
                       '"<your closed state>"}`; an Azure Boards state is defined by the '
                       "project's process, so this tool never guesses it. No spec was read "
                       "or written",
        }
    if not cfg["azurePlacement"].get("areaPath"):
        return {
            "code": "sp-az-no-area", "exit": 2, "config": cfg["path"],
            "message": "backend 'azure-boards' needs `areaPath` declared in "
                       f"{config_name(cfg['path'])}'s `azurePlacement` — add "
                       '`"azurePlacement": {"areaPath": "<Project>\\\\<Area>\\\\<Sub-area>"}`; '
                       "an Azure Boards area is defined by the project, and a guessed default "
                       "does not fail loudly — it writes to the wrong part of somebody else's "
                       "board. No spec was read or written",
        }
    return None


def open_azure_reader(cwd: str, cfg: dict) -> tuple[AzureReader | None, dict]:
    """The reader of the project `cwd` belongs to, or the refusal that says why not. `cfg` is the
    specs configuration, read once by the caller."""
    refusal = azure_store_refusal(cfg)
    if refusal:
        return None, refusal
    (org, project), err = az_mod.resolve_azure_project(cwd)
    if err:
        return None, err
    placement = cfg["azurePlacement"]
    return AzureReader(org, project, cfg["azureStates"], cwd, area_path=placement["areaPath"],
                       discovery_tag=placement.get("discoveryTag") or AZ_DEFAULT_DISCOVERY_TAG), {}
