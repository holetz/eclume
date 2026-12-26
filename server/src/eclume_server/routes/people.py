"""The user's people: directory, registration and the transcripts in which each one speaks."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import Select, delete, exists, insert, select, tuple_, update

from eclume_server.auth import Principal, requires
from eclume_server.context import AppContext, get_ctx
from eclume_server.db import tables as t
from eclume_server.db.session import user_tx
from eclume_server.db.violations import refusing
from eclume_server.input_limits import MAX_EMAIL, MAX_PERSON_NOTES, StoredText
from eclume_server.pagination import Cursor, Limit, decode_cursor, decode_named_position, encode_position, page
from eclume_server.people import (
    MAX_PERSON_TAG,
    MAX_PERSON_TAGS,
    clean_attribute,
    clean_tags,
    facets,
    get_person,
    person_json,
    person_select,
    prefix_filter,
)
from eclume_server.pipeline import lock_account
from eclume_server.problems import conflict, invalid_field, not_found
from eclume_server.routes.auth import check_email
from eclume_server.transcripts import (
    load_speakers,
    lock_recordings,
    mark_speakers_edited,
    summary_json,
    transcript_select,
)

router = APIRouter()
Ctx = Annotated[AppContext, Depends(get_ctx)]
Reader = Annotated[Principal, Depends(requires("people:read"))]
Writer = Annotated[Principal, Depends(requires("people:write"))]
TranscriptReader = Annotated[Principal, Depends(requires("people:read", "transcripts:read"))]
EMAIL_TAKEN = "You already have a person with this e-mail."


PersonTag = Annotated[StoredText, Field(min_length=1, max_length=MAX_PERSON_TAG)]
MAX_PERSON_NAME = 200
Attribute = Annotated[StoredText | None, Field(max_length=120)]


def _optional_email(value: str | None) -> str | None:
    return None if value is None else check_email(value)


def _clean_tags(value: list[str] | None) -> list[str] | None:
    return None if value is None else clean_tags(value)


class PersonCreate(BaseModel):
    """Schema `PersonCreate`."""

    name: StoredText = Field(min_length=1, max_length=MAX_PERSON_NAME)
    email: StoredText | None = Field(default=None, max_length=MAX_EMAIL)
    notes: StoredText | None = Field(default=None, max_length=MAX_PERSON_NOTES)
    company: Attribute = None
    department: Attribute = None
    job_title: Attribute = None
    phone: StoredText | None = Field(default=None, max_length=40)
    tags: list[PersonTag] = Field(default_factory=list, max_length=MAX_PERSON_TAGS)

    _email = field_validator("email")(_optional_email)
    _attributes = field_validator("company", "department", "job_title", "phone")(clean_attribute)
    _tags = field_validator("tags")(_clean_tags)


class PersonPatch(BaseModel):
    """Schema `PersonPatch`."""

    name: StoredText | None = Field(default=None, min_length=1, max_length=MAX_PERSON_NAME)
    email: StoredText | None = Field(default=None, max_length=MAX_EMAIL)
    notes: StoredText | None = Field(default=None, max_length=MAX_PERSON_NOTES)
    company: Attribute = None
    department: Attribute = None
    job_title: Attribute = None
    phone: StoredText | None = Field(default=None, max_length=40)
    tags: list[PersonTag] | None = Field(default=None, max_length=MAX_PERSON_TAGS)

    _email = field_validator("email")(_optional_email)
    _attributes = field_validator("company", "department", "job_title", "phone")(clean_attribute)
    _tags = field_validator("tags")(_clean_tags)


@router.get("/people")
async def list_people(
    principal: Reader, ctx: Ctx, cursor: Cursor = None, limit: Limit = 50, q: StoredText | None = None
) -> dict[str, Any]:
    """People in alphabetical order (accent-insensitive); `q` filters by name or e-mail prefix."""
    c = t.people.c
    query = person_select().order_by(c.sort_name, c.id).limit(limit + 1)
    if q and q.strip():
        query = query.where(prefix_filter(q))
    if cursor:
        position = decode_named_position(cursor)
        query = query.where(tuple_(c.sort_name, c.id) > position)
    async with user_tx(ctx.engine, principal.user_id) as conn:
        rows = (await conn.execute(query)).mappings().all()
    next_cursor = encode_position(rows[limit - 1]["sort_name"], rows[limit - 1]["id"]) if len(rows) > limit else None
    return {"items": [person_json(row) for row in rows[:limit]], "next_cursor": next_cursor}


@router.get("/people/facets")
async def list_person_facets(principal: Reader, ctx: Ctx) -> dict[str, Any]:
    """Companies, areas and person tags in use, with how many people use each one."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        return await facets(conn)


@router.post("/people", status_code=201)
async def create_person(body: PersonCreate, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Register a person; an e-mail repeated among the user's people is 409."""
    with refusing("people_email_idx", conflict(EMAIL_TAKEN)):
        async with user_tx(ctx.engine, principal.user_id) as conn:
            person_id = (
                await conn.execute(
                    insert(t.people)
                    .values(owner_id=principal.user_id, created_by=principal.user_id, **body.model_dump())
                    .returning(t.people.c.id)
                )
            ).scalar_one()
            row = await get_person(conn, person_id)
    return person_json(row)


@router.get("/people/{person_id}")
async def read_person(person_id: UUID, principal: Reader, ctx: Ctx) -> dict[str, Any]:
    """One person."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        return person_json(await get_person(conn, person_id))


def _spoke_in(person_id: UUID) -> Select:
    """The transcripts where the person speaks."""
    return select(t.speakers.c.transcript_id).where(t.speakers.c.person_id == person_id)


@router.patch("/people/{person_id}")
async def update_person(person_id: UUID, body: PersonPatch, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Edit name, e-mail, notes and attributes; renaming bumps the `updated_at` of the transcripts they speak in."""
    values = body.model_dump(exclude_unset=True)
    if not values:
        raise invalid_field("body", "send at least one field")
    for field in ("name", "tags"):
        if field in values and values[field] is None:
            raise invalid_field(field, "cannot be null")
    # The contract declares no 409 on PATCH: a repeated e-mail is an invalid field.
    with refusing("people_email_idx", invalid_field("email", EMAIL_TAKEN)):
        async with user_tx(ctx.engine, principal.user_id) as conn:
            await get_person(conn, person_id)
            if "name" in values:
                # The trigger of a new name writes every transcript where the person speaks.
                await lock_account(conn, principal.user_id)
                await lock_recordings(conn, t.transcripts.c.id.in_(_spoke_in(person_id)))
            await conn.execute(
                update(t.people).where(t.people.c.id == person_id).values(**values, updated_at=datetime.now(UTC))
            )
            row = await get_person(conn, person_id)
    return person_json(row)


@router.delete("/people/{person_id}", status_code=204)
async def delete_person(person_id: UUID, principal: Writer, ctx: Ctx) -> Response:
    """Delete the person; the speakers linked to them are left with no person and keep the `label`."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        # The FK's `SET NULL (person_id)` leaves `auto_score`, which `speakers_auto_score_check` ties to a
        # person: clear it first (the touch trigger still reads the links, which stay until the delete).
        # Taking the person off their speakers is a person's edit of who speaks there.
        spoke_in = _spoke_in(person_id)
        # The account lock first: no track is matched or applied while several recordings are held here.
        await lock_account(conn, principal.user_id)
        await lock_recordings(conn, t.transcripts.c.id.in_(spoke_in))
        await mark_speakers_edited(conn, t.transcripts.c.id.in_(spoke_in))
        await conn.execute(update(t.speakers).where(t.speakers.c.person_id == person_id).values(auto_score=None))
        result = await conn.execute(delete(t.people).where(t.people.c.id == person_id))
        if result.rowcount == 0:
            raise not_found("Person does not exist or is not accessible.")
    return Response(status_code=204)


@router.get("/people/{person_id}/transcripts")
async def list_person_transcripts(
    person_id: UUID, principal: TranscriptReader, ctx: Ctx, cursor: Cursor = None, limit: Limit = 50
) -> dict[str, Any]:
    """The user's transcripts in which the person speaks, from the most recent recording to the oldest."""
    tc = t.transcripts.c
    recorded_at = t.recordings.c.recorded_at
    query = (
        transcript_select()
        .where(exists().where(t.speakers.c.transcript_id == tc.id, t.speakers.c.person_id == person_id))
        .order_by(recorded_at.desc(), tc.id.desc())
        .limit(limit + 1)
    )
    if cursor:
        query = query.where(tuple_(recorded_at, tc.id) < decode_cursor(cursor))
    async with user_tx(ctx.engine, principal.user_id) as conn:
        await get_person(conn, person_id)
        rows = list((await conn.execute(query)).mappings().all())
        speakers = await load_speakers(conn, [row["id"] for row in rows[:limit]])
    items = [summary_json(row, speakers.get(row["id"], [])) for row in rows]
    return page(items, rows, limit, "recorded_at")
