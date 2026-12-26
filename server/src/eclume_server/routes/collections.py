"""The user's collections, with the rule the agent follows to include recordings."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, any_, case, delete, func, insert, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import array

from eclume_server.agents.extraction import MAX_INSTRUCTIONS
from eclume_server.auth import Principal, requires
from eclume_server.context import AppContext, get_ctx
from eclume_server.db import tables as t
from eclume_server.db.session import user_tx
from eclume_server.input_limits import MAX_COLLECTION_DESCRIPTION, MAX_COLLECTION_NAME, StoredText
from eclume_server.pagination import Cursor, Limit, decode_named_position, encode_position, iso
from eclume_server.pipeline import lock_account, lock_recording_rows
from eclume_server.problems import ApiProblemError, invalid_field, not_found

if TYPE_CHECKING:
    from sqlalchemy import Select
    from sqlalchemy.ext.asyncio import AsyncConnection

    from eclume_server.serialize import Row

router = APIRouter()
Ctx = Annotated[AppContext, Depends(get_ctx)]
Reader = Annotated[Principal, Depends(requires("recordings:read"))]
Writer = Annotated[Principal, Depends(requires("recordings:write"))]

_sort_name = func.lower(t.collections.c.name).label("sort_name")
_recording_count = (
    select(func.count())
    .select_from(t.recordings)
    .where(t.collections.c.id == any_(t.recordings.c.collection_ids))
    .scalar_subquery()
    .label("recording_count")
)


class CollectionCreate(BaseModel):
    """Schema `CollectionCreate`."""

    name: StoredText = Field(min_length=1, max_length=MAX_COLLECTION_NAME)
    description: StoredText | None = Field(default=None, max_length=MAX_COLLECTION_DESCRIPTION)
    instructions: StoredText = Field(default="", max_length=MAX_INSTRUCTIONS)
    auto_assign: bool = False


class CollectionPatch(BaseModel):
    """Schema `CollectionPatch`."""

    name: StoredText | None = Field(default=None, min_length=1, max_length=MAX_COLLECTION_NAME)
    description: StoredText | None = Field(default=None, max_length=MAX_COLLECTION_DESCRIPTION)
    instructions: StoredText | None = Field(default=None, max_length=MAX_INSTRUCTIONS)
    auto_assign: bool | None = None


class CollectionMerge(BaseModel):
    """Schema `CollectionMerge`: the collection that receives the recordings."""

    into: UUID


def _select() -> Select:
    """The user's collections (RLS shows only theirs) with the recordings that use them."""
    return select(t.collections, _sort_name, _recording_count)


def collection_json(row: Row) -> dict[str, Any]:
    """Schema `Collection`."""
    return {
        "id": str(row["id"]),
        "name": row["name"],
        "description": row["description"],
        "instructions": row["instructions"],
        "auto_assign": row["auto_assign"],
        "recording_count": row["recording_count"],
        "created_at": iso(row["created_at"]),
        "updated_at": iso(row["updated_at"]),
    }


async def _get(conn: AsyncConnection, collection_id: UUID) -> Row:
    row = (await conn.execute(_select().where(t.collections.c.id == collection_id))).mappings().first()
    if row is None:
        raise not_found("Collection does not exist or is not accessible.")
    return row


async def _lock_recordings(conn: AsyncConnection, owner_id: UUID, collection_id: UUID) -> None:
    """The recordings of the collection, before an update of all of them (server-nucleo.md `§Meeting tracks`)."""
    await lock_account(conn, owner_id)
    await lock_recording_rows(conn, t.recordings.c.collection_ids.contains([collection_id]))


@router.get("/collections")
async def list_collections(principal: Reader, ctx: Ctx, cursor: Cursor = None, limit: Limit = 50) -> dict[str, Any]:
    """The user's collections, in alphabetical order."""
    c = t.collections.c
    query = _select().order_by(func.lower(c.name), c.id).limit(limit + 1)
    if cursor:
        position = decode_named_position(cursor)
        query = query.where(tuple_(func.lower(c.name), c.id) > position)
    async with user_tx(ctx.engine, principal.user_id) as conn:
        rows = (await conn.execute(query)).mappings().all()
    next_cursor = encode_position(rows[limit - 1]["sort_name"], rows[limit - 1]["id"]) if len(rows) > limit else None
    return {"items": [collection_json(row) for row in rows[:limit]], "next_cursor": next_cursor}


@router.post("/collections", status_code=201)
async def create_collection(body: CollectionCreate, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Create a collection for the user."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        collection_id = (
            await conn.execute(
                insert(t.collections)
                .values(owner_id=principal.user_id, **body.model_dump())
                .returning(t.collections.c.id)
            )
        ).scalar_one()
        return collection_json(await _get(conn, collection_id))


@router.patch("/collections/{collection_id}")
async def update_collection(collection_id: UUID, body: CollectionPatch, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Rename or describe the collection."""
    values = body.model_dump(exclude_unset=True)
    if not values:
        raise invalid_field("body", "send at least one field")
    for field in ("name", "instructions", "auto_assign"):
        if field in values and values[field] is None:
            raise invalid_field(field, "cannot be null")
    async with user_tx(ctx.engine, principal.user_id) as conn:
        await _get(conn, collection_id)
        if "name" in values:
            await _lock_recordings(conn, principal.user_id, collection_id)
        await conn.execute(
            update(t.collections)
            .where(t.collections.c.id == collection_id)
            .values(**values, updated_at=datetime.now(UTC))
        )
        if "name" in values:
            # The name is the subfolder of the desktop's synced folder: the collection's recordings
            # reappear in `?since=` and change folder.
            r = t.recordings.c
            await conn.execute(
                update(t.recordings)
                .where(r.collection_ids.contains([collection_id]))
                .values(updated_at=datetime.now(UTC))
            )
        return collection_json(await _get(conn, collection_id))


@router.delete("/collections/{collection_id}", status_code=204)
async def delete_collection(collection_id: UUID, principal: Writer, ctx: Ctx) -> Response:
    """Delete the collection; the recordings stay and only leave it."""
    r = t.recordings.c
    async with user_tx(ctx.engine, principal.user_id) as conn:
        await _lock_recordings(conn, principal.user_id, collection_id)
        result = await conn.execute(delete(t.collections).where(t.collections.c.id == collection_id))
        if result.rowcount == 0:
            raise not_found("Collection does not exist or is not accessible.")
        await conn.execute(
            update(t.recordings)
            .where(r.collection_ids.contains([collection_id]))
            .values(
                collection_ids=func.array_remove(r.collection_ids, collection_id, type_=r.collection_ids.type),
                updated_at=datetime.now(UTC),
            )
        )
    return Response(status_code=204)


@router.post("/collections/{collection_id}/merge")
async def merge_collection(collection_id: UUID, body: CollectionMerge, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Merge the collection into another: its recordings move to `into`, without repeats, and it is deleted.

    The receiving collection keeps its own name, description and rule.
    """
    if body.into == collection_id:
        raise invalid_field("into", "choose another collection")
    r = t.recordings.c
    now = datetime.now(UTC)
    async with user_tx(ctx.engine, principal.user_id) as conn:
        # First: under the account lock neither of the two is deleted.
        await _lock_recordings(conn, principal.user_id, collection_id)
        await _get(conn, collection_id)
        try:
            await _get(conn, body.into)
        except ApiProblemError as exc:
            raise invalid_field("into", "collection does not exist") from exc
        without = func.array_remove(r.collection_ids, collection_id, type_=r.collection_ids.type)
        # The destination is the agent's only if the source was and the destination is absent or already its
        # own: a collection the user chose makes the merged one the user's, so a later run never drops it.
        auto = r.auto_collection_ids
        auto_without = func.array_remove(
            func.array_remove(auto, collection_id, type_=auto.type), body.into, type_=auto.type
        )
        into_stays_automatic = and_(
            auto.contains([collection_id]),
            or_(~r.collection_ids.contains([body.into]), auto.contains([body.into])),
        )
        moved = (
            (
                await conn.execute(
                    update(t.recordings)
                    .where(r.collection_ids.contains([collection_id]))
                    .values(
                        collection_ids=case(
                            (r.collection_ids.contains([body.into]), without),
                            else_=without.concat(array([body.into])),
                        ),
                        auto_collection_ids=case(
                            (into_stays_automatic, auto_without.concat(array([body.into]))),
                            else_=auto_without,
                        ),
                        updated_at=now,
                    )
                    .returning(r.id)
                )
            )
            .scalars()
            .all()
        )
        if moved:
            # Collections are desktop folders: the transcripts reappear in `?since=`.
            await conn.execute(
                update(t.transcripts).where(t.transcripts.c.recording_id.in_(moved)).values(updated_at=now)
            )
        await conn.execute(delete(t.collections).where(t.collections.c.id == collection_id))
        return collection_json(await _get(conn, body.into))
