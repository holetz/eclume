"""The user's fields: the built-in ones (title and tags) and their own (text, list, choice).

Each field has the rule ("como identificar") the agent follows when filling it. Contract and decisions
in docs/standards/code/processamento-automatico.md.
"""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING, Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import exists, false, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from eclume_server.agenda_types import refresh_title, title_rule
from eclume_server.agents.extraction import (
    MAX_INSTRUCTIONS,
    MAX_TAG,
    MAX_TEXT,
    CollectionSpec,
    FieldSpec,
    Participant,
    RecordingContext,
    TagGuide,
    extract,
)
from eclume_server.collection_ids import existing
from eclume_server.db import tables as t
from eclume_server.db.session import system_tx
from eclume_server.input_limits import NOT_IN_POSTGRES, NOT_STORABLE, StoredInteger, StoredText
from eclume_server.locale import job_locale
from eclume_server.pagination import iso
from eclume_server.pipeline import (
    GONE,
    STALE,
    current_revision,
    get_step,
    lock_account,
    lock_recording_rows,
    recording_exists,
    set_step,
)
from eclume_server.problems import invalid_field, not_found
from eclume_server.summaries import (
    AgentStep,
    call_agent_step,
    load_provider,
    provider_for,
    transcript_text,
)
from eclume_server.tags import MAX_CATALOG, adopt, catalog, prefs, resolve

if TYPE_CHECKING:
    from sqlalchemy import ColumnElement
    from sqlalchemy.ext.asyncio import AsyncConnection

    from eclume_server.serialize import Row

Kind = Literal["text", "list", "choice"]
Option = Annotated[StoredText, Field(min_length=1, max_length=120)]
# Title pattern placeholders a field cannot shadow.
RESERVED_KEYS = frozenset({"assunto", "data", "tipo"})
MAX_KEY = 64
# Items of a list value written by the user.
MAX_VALUE_ITEMS = 50
# O filtro por campo da biblioteca e da busca: `<field_id>:<valor>`.
FIELD_FILTER = r"^([0-9a-fA-F-]{36}):(.+)$"


class FieldDraft(BaseModel):
    """Schema `FieldDraft`: the content of a field, saved or as a draft."""

    model_config = ConfigDict(extra="forbid")

    name: StoredText = Field(min_length=1, max_length=120)
    kind: Kind
    options: list[Option] = Field(default_factory=list, max_length=50)
    instructions: StoredText = Field(default="", max_length=MAX_INSTRUCTIONS)
    auto_fill: bool = True


class FieldCreate(FieldDraft):
    """Schema `FieldCreate`: without `position`, the field goes to the end of the list."""

    position: StoredInteger | None = Field(default=None, ge=0)


class FieldPatch(BaseModel):
    """Schema `FieldPatch`."""

    model_config = ConfigDict(extra="forbid")

    name: StoredText | None = Field(default=None, min_length=1, max_length=120)
    kind: Kind | None = None
    options: list[Option] | None = Field(default=None, max_length=50)
    instructions: StoredText | None = Field(default=None, max_length=MAX_INSTRUCTIONS)
    auto_fill: bool | None = None
    position: StoredInteger | None = Field(default=None, ge=0)


def field_json(row: Row) -> dict[str, Any]:
    """Schema `Field`."""
    return {
        "id": str(row["id"]),
        "key": row["key"],
        "name": row["name"],
        "kind": row["kind"],
        "builtin": row["builtin"],
        "options": list(row["options"]),
        "instructions": row["instructions"],
        "auto_fill": row["auto_fill"],
        "position": row["position"],
    }


def slug(name: str) -> str:
    """The field key from the name: lowercase, without accents, `_` in place of the rest."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", plain).strip("_")[:MAX_KEY] or "campo"


async def free_key(conn: AsyncConnection, name: str) -> str:
    """A free key among the user's fields (suffix `_2`, `_3`… when already taken)."""
    base = slug(name)
    taken = set((await conn.execute(select(t.fields.c.key))).scalars()) | RESERVED_KEYS
    key, n = base, 1
    while key in taken:
        n += 1
        key = f"{base[: MAX_KEY - len(str(n)) - 1]}_{n}"
    return key


def check_options(kind: str, options: list[str]) -> list[str]:
    """Options without repeats; choice requires at least one, and the other types have no options."""
    unique = list(dict.fromkeys(options))
    if kind == "choice" and not unique:
        raise invalid_field("options", "a choice field needs at least one option")
    if kind != "choice" and unique:
        raise invalid_field("options", "only choice fields have options")
    return unique


async def get_field(conn: AsyncConnection, field_id: UUID, *, lock: bool = False) -> Row:
    """The transaction user's field (RLS only shows theirs), or 404; `lock` holds its row (`FOR NO KEY UPDATE`)."""
    query = select(t.fields).where(t.fields.c.id == field_id)
    if lock:
        query = query.with_for_update(key_share=True)
    row = (await conn.execute(query)).mappings().first()
    if row is None:
        raise not_found("Field does not exist or is not accessible.")
    return row


# --- values per recording ------------------------------------------------------------------------


def validate_value(field: Row, value: Any) -> Any:  # noqa: ANN401 — o formato depende do tipo do campo
    """The value in the field type's format, or 422 on `value`; `null` clears (except the title)."""
    kind = field["kind"]
    if value is None:
        if field["builtin"] == "title":
            raise invalid_field("value", "the title cannot be empty")
        return [] if field["builtin"] == "tags" else None
    texts = value if isinstance(value, list) else [value]
    if any(isinstance(text, str) and NOT_IN_POSTGRES.search(text) for text in texts):
        raise invalid_field("value", NOT_STORABLE)
    if kind == "list":
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
            raise invalid_field("value", "a list of non-empty texts")
        items = list(dict.fromkeys(item.strip() for item in value))
        limit = MAX_TAG if field["builtin"] == "tags" else MAX_TEXT
        if len(items) > MAX_VALUE_ITEMS or any(len(item) > limit for item in items):
            raise invalid_field("value", f"up to {MAX_VALUE_ITEMS} items of up to {limit} characters")
        return items
    if not isinstance(value, str) or not value.strip():
        raise invalid_field("value", "a non-empty text")
    value = value.strip()
    if len(value) > MAX_TEXT:
        raise invalid_field("value", f"up to {MAX_TEXT} characters")
    if kind == "choice" and value not in field["options"]:
        raise invalid_field("value", "must be one of the field's options")
    return value


async def set_value(  # noqa: PLR0913 — the value, the origin and the snapshot of who filled it
    conn: AsyncConnection,
    recording_id: UUID,
    field: Row,
    value: Any,  # noqa: ANN401
    origin: str,
    *,
    transcript_revision: int | None = None,
    provider_name: str | None = None,
    model: str | None = None,
) -> bool:
    """Write the value and the origin; title and tags also go to `recordings`, which search reads.

    Serves the routes (under the owner's RLS) and automatic filling (connection role). An `auto`
    value only replaces another `auto`: what the user wrote or accepted in the meantime stays, and
    the function returns `False`. Tags arrive already adopted (`tags.adopt`): that takes the account lock,
    which comes before the recording locked here.
    """
    # The recording before its values, as a meeting track applying its title does.
    await lock_recording_rows(conn, t.recordings.c.id == recording_id)
    fv = t.field_values
    values = {
        "value": value,
        "origin": origin,
        "transcript_revision": transcript_revision,
        "provider_name": provider_name,
        "model": model,
        "updated_at": func.now(),
    }
    written = await conn.execute(
        pg_insert(fv)
        .values(recording_id=recording_id, field_id=field["id"], owner_id=field["owner_id"], **values)
        .on_conflict_do_update(
            index_elements=[fv.c.recording_id, fv.c.field_id],
            set_=values,
            where=(fv.c.origin == "auto") if origin == "auto" else None,
        )
        .returning(fv.c.field_id)
    )
    if written.first() is None:
        return False
    # A built-in field has the name of the `recordings` column where the value also lives.
    column = field["builtin"]
    if column is None or value is None:
        return True
    now = func.now()
    await conn.execute(
        update(t.recordings).where(t.recordings.c.id == recording_id).values({column: value, "updated_at": now})
    )
    # Title and tags appear in the transcript: the clients' `?since=` must see the change.
    await conn.execute(update(t.transcripts).where(t.transcripts.c.recording_id == recording_id).values(updated_at=now))
    return True


async def builtin_fields(conn: AsyncConnection, owner_id: UUID) -> dict[str, Row]:
    """Os campos embutidos da conta, por `builtin` (`title`, `tags`)."""
    rows = (
        (await conn.execute(select(t.fields).where(t.fields.c.owner_id == owner_id, t.fields.c.builtin.is_not(None))))
        .mappings()
        .all()
    )
    return {row["builtin"]: row for row in rows}


async def mark_edited(conn: AsyncConnection, recording_id: UUID, owner_id: UUID, changes: dict[str, Any]) -> None:
    """Title and tags the user wrote (edit or upload) get origin `edited`; the tags arrive adopted."""
    builtins = await builtin_fields(conn, owner_id)
    for builtin in ("title", "tags"):
        if builtin in changes and builtin in builtins:
            await set_value(conn, recording_id, builtins[builtin], changes[builtin], "edited")


async def recording_values(conn: AsyncConnection, recording: Row) -> list[dict[str, Any]]:
    """Schema `RecordingFieldValue` of each of the user's fields, including those without a value (`value`/`origin` null)."""
    fv = t.field_values
    rows = (
        (
            await conn.execute(
                select(t.fields, fv.c.value, fv.c.origin, fv.c.updated_at.label("value_updated_at"))
                .outerjoin(fv, (fv.c.field_id == t.fields.c.id) & (fv.c.recording_id == recording["id"]))
                .order_by(t.fields.c.position, t.fields.c.id)
            )
        )
        .mappings()
        .all()
    )
    items = []
    for row in rows:
        value = row["value"]
        if row["builtin"] == "title":
            value = recording["title"]
        elif row["builtin"] == "tags":
            value = list(recording["tags"])
        items.append(
            {
                "field": field_json(row),
                "value": value,
                "origin": row["origin"],
                "updated_at": iso(row["value_updated_at"]),
            }
        )
    return items


# --- automatic filling (job `fill_fields`) -------------------------------------------------------

LOCKED = ("edited", "accepted")


async def eligible_fields(conn: AsyncConnection, recording_id: UUID, owner_id: UUID) -> list[Row]:
    """Fields to fill: the `auto_fill` ones whose value the user neither wrote nor accepted."""
    fv = t.field_values.c
    locked = select(fv.field_id).where(fv.recording_id == recording_id, fv.origin.in_(LOCKED))
    tr = t.meeting_tracks.c
    # The title a meeting track gave is what the call was named: the agent leaves it.
    from_meeting = exists().where(tr.owner_id == owner_id, tr.recording_id == recording_id, tr.title_applied)
    query = (
        select(t.fields)
        .where(
            t.fields.c.owner_id == owner_id,
            t.fields.c.auto_fill,
            t.fields.c.id.not_in(locked),
            or_(t.fields.c.builtin.is_distinct_from("title"), ~from_meeting),
        )
        .order_by(t.fields.c.position, t.fields.c.id)
    )
    return list((await conn.execute(query)).mappings().all())


async def tag_guide(conn: AsyncConnection, owner_id: UUID) -> TagGuide:
    """The tag catalog and the account mode, for the agent."""
    rows = await catalog(conn, owner_id)
    _, limit = await prefs(conn, owner_id)
    return TagGuide(tags=tuple((row["name"], row["description"]) for row in rows), allow_new=limit)


def spec(row: Row, title: str | None = None) -> FieldSpec:
    """The field as the agent sees it; the title follows the subject rule of the recording's type (`title`)."""
    return FieldSpec(
        key=row["key"],
        kind=row["kind"],
        instructions=title if row["builtin"] == "title" and title else row["instructions"],
        options=tuple(row["options"]),
        max_item=MAX_TAG if row["builtin"] == "tags" else MAX_TEXT,
    )


async def recording_context(conn: AsyncConnection, recording: Row) -> tuple[RecordingContext, list[Row]]:
    """The recording context for the agent and the collections it can choose.

    Eligible collections: the automatic ones with a rule, if the user has not touched the recording's
    collections. Participants: the people linked to the speakers, with their registration data.
    """
    agenda_type = None
    if recording["agenda_type_id"] is not None:
        agenda_type = (
            await conn.execute(select(t.agenda_types.c.name).where(t.agenda_types.c.id == recording["agenda_type_id"]))
        ).scalar()
    p = t.people.c
    people = (
        (
            await conn.execute(
                select(p.name, p.company, p.department, p.job_title, p.tags)
                .distinct()
                .select_from(
                    t.people.join(t.speakers, t.speakers.c.person_id == p.id).join(
                        t.transcripts, t.transcripts.c.id == t.speakers.c.transcript_id
                    )
                )
                .where(t.transcripts.c.recording_id == recording["id"])
                .order_by(p.name)
            )
        )
        .mappings()
        .all()
    )
    collections: list[Row] = []
    if recording["collections_origin"] != "edited":
        c = t.collections.c
        collections = list(
            (
                await conn.execute(
                    select(t.collections)
                    .where(c.owner_id == recording["owner_id"], c.auto_assign, func.trim(c.instructions) != "")
                    .order_by(func.lower(c.name), c.id)
                )
            )
            .mappings()
            .all()
        )
    context = RecordingContext(
        agenda_type=agenda_type,
        participants=tuple(
            Participant(row["name"], row["company"], row["department"], row["job_title"], tuple(row["tags"]))
            for row in people
        ),
        collections=tuple(CollectionSpec(row["name"], row["instructions"]) for row in collections),
    )
    return context, collections


async def apply_collections(conn: AsyncConnection, recording_id: UUID, chosen: list[UUID]) -> int:
    """Write the collections the agent chose among the eligible ones; return how many remained.

    Origin `edited` (the user touched them while the agent worked): nothing changes. Otherwise the
    chosen ones replace the ones the agent added earlier (`auto_collection_ids`), and every other
    collection stays: the agent only ever removes its own additions. A collection deleted while the agent
    worked is left out; the caller holds the account lock when there is any to add.
    """
    recording = (await conn.execute(select(t.recordings).where(t.recordings.c.id == recording_id))).mappings().first()
    if recording is None or recording["collections_origin"] == "edited":
        return 0
    previous = set(recording["auto_collection_ids"] or ())
    there = await existing(conn, [*recording["collection_ids"], *chosen])
    chosen = [c for c in chosen if c in there]
    kept = [c for c in recording["collection_ids"] if c in there and c not in previous]
    updated = list(dict.fromkeys([*kept, *chosen]))
    origin = "auto" if chosen or recording["collections_origin"] == "auto" else None
    added = [c for c in dict.fromkeys(chosen) if c not in kept] if origin else None
    if (
        updated != list(recording["collection_ids"])
        or origin != recording["collections_origin"]
        or added != recording["auto_collection_ids"]
    ):
        now = func.now()
        await conn.execute(
            update(t.recordings)
            .where(t.recordings.c.id == recording_id)
            .values(collection_ids=updated, collections_origin=origin, auto_collection_ids=added, updated_at=now)
        )
        # Collections are the desktop folders: the transcript reappears in `?since=`.
        await conn.execute(
            update(t.transcripts).where(t.transcripts.c.recording_id == recording_id).values(updated_at=now)
        )
    return len(chosen)


async def _lock_for_answer(
    conn: AsyncConnection, recording: Row, values: dict[str, Any], guide: TagGuide, *, collects: bool
) -> bool:
    """Lock the recording to write what the agent answered, after what comes before it: the account, the tag catalog.

    The tags in `values` become the ones of the catalog as it is now: only the ones the agent was shown (`guide`), or
    variations of them, and, in self-managed mode and up to the limit, new ones, registered with origin `auto`. One
    deleted or renamed while the agent worked is left out, not registered again. `collects`: there are collections to
    add, which need the account too. `False` when the recording, or its account, was deleted meanwhile.
    """
    shown = [name for name, _ in guide.tags]
    room = MAX_CATALOG - len(shown)
    kept, new = await resolve(conn, values.get("tags"), shown, allow_new=guide.allow_new, room=room)
    if kept or collects:
        await lock_account(conn, recording["owner_id"])
        if not await recording_exists(conn, recording["id"]):
            return False
    if kept:
        names = [row["name"] for row in await catalog(conn, recording["owner_id"])]
        current, _ = await resolve(conn, kept, [*names, *new], allow_new=0, room=0)
        kept = await adopt(conn, recording["owner_id"], current, origin="auto")
    if "tags" in values:
        values["tags"] = kept or None
    await lock_recording_rows(conn, t.recordings.c.id == recording["id"])
    return True


async def run_fill_fields(ctx: dict[str, Any], recording_id: UUID, revision: int) -> str:
    """The `fill_fields` job: fill the revision's automatic fields and write the `fields` step.

    Runs with the connection role, on the CPU worker, after type detection: the title subject follows
    the rule of the recording's type, and at the end (filled, skipped or failed) the title is rebuilt
    from the type's pattern. It never overwrites an `edited` or `accepted` value. A transient failure
    goes back to the queue (`arq.Retry`); a permanent one leaves the step `failed`, and the chain goes on.
    """
    engine = ctx["engine"]
    async with system_tx(engine) as conn:
        recording = (
            (await conn.execute(select(t.recordings).where(t.recordings.c.id == recording_id))).mappings().first()
        )
        if recording is None:
            return GONE
        if await current_revision(conn, recording_id) != revision:
            return STALE
        step = await get_step(conn, recording_id, revision, "fields")
        fields = await eligible_fields(conn, recording_id, recording["owner_id"])
        context, collections = await recording_context(conn, recording)
        wanted = bool(fields or collections)
        skip = "no_auto_fields" if not wanted else None
        provider = await provider_for(conn, "fields") if wanted else None
        if wanted and provider is None:
            skip = "no_provider"
        if skip is not None:
            await set_step(conn, recording, revision, "fields", "skipped", detail={"reason": skip})
            await refresh_title(conn, recording_id)
            return f"pulada: {skip}"
        provider_row, platform_key = await load_provider(conn, provider["id"])
        transcript_id = (
            await conn.execute(select(t.transcripts.c.id).where(t.transcripts.c.recording_id == recording_id))
        ).scalar_one()
        transcript = await transcript_text(conn, transcript_id)
        tags = await tag_guide(conn, recording["owner_id"])
        rule = await title_rule(conn, recording)
        locale = await job_locale(conn, recording["owner_id"])
        started = step["started_at"] if step is not None and step["started_at"] else None
        detail = dict(step["detail"]) if step is not None else {}
        await set_step(conn, recording, revision, "fields", "active", detail=detail, started_at=started)
    outcome = await call_agent_step(
        ctx,
        AgentStep(recording, revision, "fields", started, detail),
        (provider_row, platform_key),
        lambda provider: extract(
            provider, [spec(row, rule) for row in fields], tags, transcript, context, locale=locale
        ),
    )
    if isinstance(outcome, str):
        async with system_tx(engine) as conn:
            await refresh_title(conn, recording_id)
        return outcome
    values, completion = outcome.values, outcome.completion
    chosen = [collections[index]["id"] for index in outcome.collections]
    async with system_tx(engine) as conn:
        # Before reading what is still open: the user, or the meeting's title, may have filled a field while the
        # agent worked, and that value stays.
        if not await _lock_for_answer(conn, recording, values, tags, collects=bool(chosen)):
            return GONE
        still = {row["id"] for row in await eligible_fields(conn, recording_id, recording["owner_id"])}
        filled = 0
        for row in fields:
            value = values.get(row["key"])
            if row["id"] not in still or (value is None and row["builtin"] == "title"):
                continue
            written = await set_value(
                conn,
                recording_id,
                row,
                value,
                "auto",
                transcript_revision=revision,
                provider_name=provider_row["name"],
                model=completion.model,
            )
            filled += written and value is not None
        placed = await apply_collections(conn, recording_id, chosen) if collections else 0
        await refresh_title(conn, recording_id)
        await set_step(
            conn,
            recording,
            revision,
            "fields",
            "done",
            detail={"filled": filled, "collections": placed, "model": completion.model},
        )
    return f"{filled} campo(s) preenchido(s), {placed} coleção(ões)"


async def field_filters(conn: AsyncConnection, raw: list[str]) -> list[ColumnElement[bool]]:
    """A filter per field (`<field_id>:<valor>`): OR between values of the same field.

    Title and tags are built in and live on the recording; the others, in `field_values` (text or
    choice is the equal value; list, one of the items). A field the account does not have matches
    nothing. The predicates use `recordings`: they apply in `GET /recordings` and in `GET /search`.
    """
    wanted: dict[UUID, list[str]] = {}
    for item in raw:
        match = re.fullmatch(FIELD_FILTER, item)
        if match is None:
            raise invalid_field("field", "use <field_id>:<value>")
        try:
            field_id = UUID(match.group(1))
        except ValueError as exc:
            raise invalid_field("field", "invalid field_id") from exc
        wanted.setdefault(field_id, []).append(match.group(2))
    builtins = dict(
        (await conn.execute(select(t.fields.c.id, t.fields.c.builtin).where(t.fields.c.id.in_(wanted)))).all()
    )
    r, fv = t.recordings.c, t.field_values.c
    filters = []
    for field_id, values in wanted.items():
        if field_id not in builtins:
            filters.append(false())
        elif builtins[field_id] == "title":
            filters.append(r.title.in_(values))
        elif builtins[field_id] == "tags":
            filters.append(r.tags.overlap(values))
        else:
            matches = [
                or_(fv.value == func.to_jsonb(value), fv.value.contains(func.jsonb_build_array(value)))
                for value in values
            ]
            filters.append(exists(select(1).where(fv.recording_id == r.id, fv.field_id == field_id, or_(*matches))))
    return filters
