"""The user's fields: list, create, get, edit and delete.

Title and tags are built in: they are never removed and never change type. Each recording's values
live in `field_values`, with their source (`auto`, `edited`, `accepted`).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, insert, select, tuple_, update

from eclume_server.agenda_types import next_position
from eclume_server.auth import Principal, requires
from eclume_server.context import AppContext, get_ctx
from eclume_server.db import tables as t
from eclume_server.db.session import user_tx
from eclume_server.fields import (
    FieldCreate,
    FieldDraft,
    FieldPatch,
    check_options,
    field_json,
    free_key,
    get_field,
    recording_values,
    set_value,
    validate_value,
)
from eclume_server.pagination import Cursor, Limit, decode_ordered_position, encode_position
from eclume_server.pipeline import lock_account, lock_recording_rows
from eclume_server.previews import MAX_RECORDINGS, create_preview
from eclume_server.problems import conflict, invalid_field, not_found
from eclume_server.quotas import agent_limit
from eclume_server.routes.previews import check_transcribed
from eclume_server.tags import adopt

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

    from eclume_server.serialize import Row

router = APIRouter()
Ctx = Annotated[AppContext, Depends(get_ctx)]
Reader = Annotated[Principal, Depends(requires("recordings:read"))]
Writer = Annotated[Principal, Depends(requires("recordings:write"))]
_NOT_NULL = ("name", "kind", "options", "instructions", "auto_fill", "position")


@router.get("/fields")
async def list_fields(principal: Reader, ctx: Ctx, cursor: Cursor = None, limit: Limit = 50) -> dict[str, Any]:
    """The user's fields, in list order (the built-in ones start it)."""
    c = t.fields.c
    query = select(t.fields).order_by(c.position, c.id).limit(limit + 1)
    if cursor:
        query = query.where(tuple_(c.position, c.id) > decode_ordered_position(cursor))
    async with user_tx(ctx.engine, principal.user_id) as conn:
        rows = (await conn.execute(query)).mappings().all()
    next_cursor = encode_position(rows[limit - 1]["position"], rows[limit - 1]["id"]) if len(rows) > limit else None
    return {"items": [field_json(row) for row in rows[:limit]], "next_cursor": next_cursor}


@router.post("/fields", status_code=201)
async def create_field(body: FieldCreate, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Creates a field; the key comes from the name and never changes afterwards."""
    values = body.model_dump()
    values["options"] = check_options(values["kind"], values["options"])
    async with user_tx(ctx.engine, principal.user_id) as conn:
        # Serializes the account's creations: the free key is chosen before the INSERT.
        await conn.execute(select(t.users.c.id).where(t.users.c.id == principal.user_id).with_for_update())
        if values["position"] is None:
            values["position"] = await next_position(conn, t.fields)
        values["key"] = await free_key(conn, values["name"])
        row = (
            (await conn.execute(insert(t.fields).values(owner_id=principal.user_id, **values).returning(t.fields)))
            .mappings()
            .one()
        )
    return field_json(row)


class FieldPreviewRequest(BaseModel):
    """Schema `FieldPreviewRequest`."""

    model_config = ConfigDict(extra="forbid")

    field: FieldDraft
    recording_ids: list[UUID] = Field(default_factory=list, max_length=MAX_RECORDINGS)


@router.post("/fields/preview", status_code=202)
async def preview_field(body: FieldPreviewRequest, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Tests a draft field's rule on up to 3 transcribed recordings, without storing anything."""
    check_options(body.field.kind, body.field.options)
    ids = list(dict.fromkeys(body.recording_ids))
    async with user_tx(ctx.engine, principal.user_id) as conn:
        await check_transcribed(conn, ids, "recording_ids")
        quota = await agent_limit(conn, principal.user_id)
    request = {"field": body.field.model_dump(), "recording_ids": [str(value) for value in ids]}
    return await create_preview(ctx.queue.pool, principal.user_id, "field_rule", request, agent_quota=quota)


@router.get("/fields/{field_id}")
async def get_field_route(field_id: UUID, principal: Reader, ctx: Ctx) -> dict[str, Any]:
    """One of the user's fields."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        return field_json(await get_field(conn, field_id))


@router.patch("/fields/{field_id}")
async def update_field(field_id: UUID, body: FieldPatch, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Edits the field; changing the type discards the values already filled (the format changes)."""
    values = body.model_dump(exclude_unset=True)
    if not values:
        raise invalid_field("body", "send at least one field")
    for name in _NOT_NULL:
        if name in values and values[name] is None:
            raise invalid_field(name, "cannot be null")
    async with user_tx(ctx.engine, principal.user_id) as conn:
        if "kind" in values:
            # The values go with the kind: the field before them, and never beside the account's deletion.
            await lock_account(conn, principal.user_id)
        current = await get_field(conn, field_id, lock=True)
        kind = values.get("kind", current["kind"])
        kind_changed = kind != current["kind"]
        if kind_changed and current["builtin"]:
            raise invalid_field("kind", "a built-in field does not change type")
        if "options" in values or kind_changed:
            options = values.get("options", current["options"] if kind == "choice" else [])
            values["options"] = check_options(kind, options)
        if kind_changed:
            await conn.execute(delete(t.field_values).where(t.field_values.c.field_id == field_id))
        row = (
            (
                await conn.execute(
                    update(t.fields)
                    .where(t.fields.c.id == field_id)
                    .values(**values, updated_at=datetime.now(UTC))
                    .returning(t.fields)
                )
            )
            .mappings()
            .one()
        )
    return field_json(row)


@router.delete("/fields/{field_id}", status_code=204)
async def delete_field(field_id: UUID, principal: Writer, ctx: Ctx) -> Response:
    """Deletes the field and its values; built-in ones stay (409 `builtin_field`)."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        await lock_account(conn, principal.user_id)
        current = await get_field(conn, field_id)
        if current["builtin"]:
            raise conflict("Title and tags are built-in fields and cannot be deleted.", "builtin_field")
        await conn.execute(delete(t.fields).where(t.fields.c.id == field_id))
    return Response(status_code=204)


# --- values per recording ------------------------------------------------------------------------


class FieldValuePut(BaseModel):
    """Schema `FieldValuePut`."""

    model_config = ConfigDict(extra="forbid")

    value: Any


async def _recording(conn: AsyncConnection, recording_id: UUID) -> Row:
    row = (await conn.execute(select(t.recordings).where(t.recordings.c.id == recording_id))).mappings().first()
    if row is None:
        raise not_found("Recording does not exist or is not accessible.")
    return row


async def _values(conn: AsyncConnection, recording_id: UUID) -> dict[str, Any]:
    return {"items": await recording_values(conn, await _recording(conn, recording_id))}


@router.get("/recordings/{recording_id}/fields")
async def list_recording_fields(recording_id: UUID, principal: Reader, ctx: Ctx) -> dict[str, Any]:
    """Each of the user's fields with its value in the recording and the source (none: `null`)."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        return await _values(conn, recording_id)


@router.put("/recordings/{recording_id}/fields/{field_id}")
async def put_recording_field(
    recording_id: UUID, field_id: UUID, body: FieldValuePut, principal: Writer, ctx: Ctx
) -> dict[str, Any]:
    """The user writes the value: source `edited`, which automatic filling does not overwrite."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        await _recording(conn, recording_id)
        field = await get_field(conn, field_id)
        value = validate_value(field, body.value)
        if field["builtin"] == "tags":
            value = await adopt(conn, principal.user_id, value, recording_id=recording_id)
        await set_value(conn, recording_id, field, value, "edited")
        return await _values(conn, recording_id)


async def _accept(conn: AsyncConnection, recording_id: UUID, field_id: UUID | None = None) -> int:
    await lock_recording_rows(conn, t.recordings.c.id == recording_id)
    fv = t.field_values.c
    query = update(t.field_values).where(fv.recording_id == recording_id, fv.origin == "auto")
    if field_id is not None:
        query = query.where(fv.field_id == field_id)
    return (await conn.execute(query.values(origin="accepted", updated_at=func.now()))).rowcount


@router.post("/recordings/{recording_id}/fields/accept")
async def accept_recording_fields(recording_id: UUID, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Accepts every automatic value of the recording (source `accepted`)."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        await _recording(conn, recording_id)
        await _accept(conn, recording_id)
        return await _values(conn, recording_id)


@router.post("/recordings/{recording_id}/fields/{field_id}/accept")
async def accept_recording_field(recording_id: UUID, field_id: UUID, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Accepts the field's automatic value; a value that is not `auto` gives 409 `not_auto`."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        await _recording(conn, recording_id)
        await get_field(conn, field_id)
        if not await _accept(conn, recording_id, field_id):
            # Neither may have been deleted since it was read.
            await _recording(conn, recording_id)
            await get_field(conn, field_id)
            raise conflict("The field has no automatic value to accept.", "not_auto")
        return await _values(conn, recording_id)
