"""Versioned summaries of transcripts, following an agenda type's instructions.

Everything belongs to the owner: RLS shows only the account's types, transcripts and summaries.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, tuple_
from sqlalchemy.ext.asyncio import AsyncConnection

from eclume_server.auth import Principal, requires
from eclume_server.context import AppContext, get_ctx
from eclume_server.db import tables as t
from eclume_server.db.session import user_tx
from eclume_server.input_limits import StoredText
from eclume_server.pagination import Cursor, Limit, decode_ordered_position, encode_position
from eclume_server.problems import not_found
from eclume_server.quotas import (
    agent_limit,
    check_open_summaries,
    claim_open_summary,
    committing,
    refunding,
    take_agent_request,
)
from eclume_server.serialize import Row
from eclume_server.summaries import (
    INTERNAL_ERROR,
    create_summary,
    delete_all,
    deletion_first,
    edit_summary,
    fail_summary,
    lock_summarized,
    recording_transcript,
    revert_summary,
    summary_agenda_type,
    summary_json,
    summary_provider,
    summary_state,
    touch_recording,
)

router = APIRouter()
Ctx = Annotated[AppContext, Depends(get_ctx)]
Reader = Annotated[Principal, Depends(requires("summaries:read"))]
Writer = Annotated[Principal, Depends(requires("summaries:write"))]


class SummaryCreate(BaseModel):
    """Schema `SummaryCreate`."""

    agenda_type_id: UUID | None = None
    provider_id: UUID | None = None


class SummaryEdit(BaseModel):
    """Schema `SummaryEdit`."""

    content_md: StoredText = Field(min_length=1, max_length=200_000)
    base_version: int = Field(ge=0)


# --- summaries ----------------------------------------------------------------------------------


async def _transcript(conn: AsyncConnection, transcript_id: UUID) -> Row:
    """The user's transcript, or 404."""
    row = (await conn.execute(select(t.transcripts).where(t.transcripts.c.id == transcript_id))).mappings().first()
    if row is None:
        raise not_found("Transcript does not exist or is not accessible.")
    return row


async def _summary(conn: AsyncConnection, summary_id: UUID) -> Row:
    row = (await conn.execute(select(t.summaries).where(t.summaries.c.id == summary_id))).mappings().first()
    if row is None:
        raise not_found("Summary does not exist or is not accessible.")
    return row


@router.get("/transcripts/{transcript_id}/summaries")
async def list_summaries(
    transcript_id: UUID, principal: Reader, ctx: Ctx, cursor: Cursor = None, limit: Limit = 50
) -> dict[str, Any]:
    """The transcript's summaries, from the highest `version` to the lowest (generation takes the number on finishing)."""
    c = t.summaries.c
    query = (
        select(t.summaries)
        .where(c.transcript_id == transcript_id)
        .order_by(c.version.desc(), c.id.desc())
        .limit(limit + 1)
    )
    if cursor:
        query = query.where(tuple_(c.version, c.id) < decode_ordered_position(cursor))
    async with user_tx(ctx.engine, principal.user_id) as conn:
        await _transcript(conn, transcript_id)
        rows = list((await conn.execute(query)).mappings().all())
    next_cursor = encode_position(rows[limit - 1]["version"], rows[limit - 1]["id"]) if len(rows) > limit else None
    return {"items": [summary_json(row) for row in rows[:limit]], "next_cursor": next_cursor}


async def _abandon(ctx: AppContext, summary_id: UUID) -> None:
    """Fail the summary whose job did not enter the queue: it would stay open and count against the ceiling."""
    await fail_summary(ctx.engine, summary_id, INTERNAL_ERROR, "O pedido não chegou ao worker; peça de novo.", 0)


@router.post("/transcripts/{transcript_id}/summaries", status_code=202)
async def create_transcript_summary(
    transcript_id: UUID, body: SummaryCreate, principal: Writer, ctx: Ctx
) -> dict[str, Any]:
    """Generate a new version of the summary for that agenda type, on the CPU worker queue."""
    async with deletion_first(ctx.engine, principal, lambda conn: _transcript(conn, transcript_id)):
        # The quota is charged between two short transactions, never inside one: a Redis that stops answering must
        # not hold the API's database connections. The charge comes first, so nothing is saved without it.
        async with user_tx(ctx.engine, principal.user_id) as conn:
            transcript = await _transcript(conn, transcript_id)
            agenda_type = await summary_agenda_type(conn, transcript, body.agenda_type_id)
            provider = await summary_provider(conn, body.provider_id)
            await check_open_summaries(conn, principal.user_id)
            quota = await agent_limit(conn, principal.user_id)
        async with refunding(ctx.queue.pool, principal.user_id) as charge:
            charge.token = await take_agent_request(ctx.queue.pool, principal.user_id, quota)

            async def save() -> Row:
                async with user_tx(ctx.engine, principal.user_id) as conn:
                    transcript = await _transcript(conn, transcript_id)
                    await claim_open_summary(conn, principal.user_id)  # another request may have opened one meanwhile
                    return await create_summary(
                        conn,
                        transcript=transcript,
                        agenda_type=agenda_type,
                        provider=provider,
                        trigger="manual",
                        created_by=principal.user_id,
                    )

            row = await committing(
                charge, save, lambda row: ctx.queue.enqueue_summarize(row["id"]), lambda row: _abandon(ctx, row["id"])
            )
    return summary_json(row)


@router.get("/summaries/{summary_id}")
async def get_summary(summary_id: UUID, principal: Reader, ctx: Ctx) -> dict[str, Any]:
    """One summary (the client polls until `done` or `failed`)."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        return summary_json(await _summary(conn, summary_id))


@router.delete("/summaries/{summary_id}", status_code=204)
async def delete_summary(summary_id: UUID, principal: Writer, ctx: Ctx) -> Response:
    """Delete a version; a job still in the queue finds the summary deleted and does nothing."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        its_transcript = select(t.summaries.c.transcript_id).where(t.summaries.c.id == summary_id)
        await lock_summarized(conn, t.transcripts.c.id.in_(its_transcript))
        transcript_id = (
            await conn.execute(
                delete(t.summaries).where(t.summaries.c.id == summary_id).returning(t.summaries.c.transcript_id)
            )
        ).scalar_one_or_none()
        if transcript_id is None:
            raise not_found("Summary does not exist or is not accessible.")
        await touch_recording(conn, transcript_id)
    return Response(status_code=204)


# --- the recording's summary: versions ----------------------------------------------------------


@router.get("/recordings/{recording_id}/summary")
async def get_recording_summary(recording_id: UUID, principal: Reader, ctx: Ctx) -> dict[str, Any]:
    """The current version, the generated reference one and the open generation."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        transcript = await recording_transcript(conn, recording_id)
        return await summary_state(conn, transcript["id"])


@router.put("/recordings/{recording_id}/summary")
async def put_recording_summary(recording_id: UUID, body: SummaryEdit, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Save the hand edit as a `manual` version (409 `summary_changed` if another got in first)."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        transcript = await recording_transcript(conn, recording_id)
        row = await edit_summary(conn, transcript, body.content_md, body.base_version, principal.user_id)
    return summary_json(row)


@router.post("/recordings/{recording_id}/summary/revert", status_code=201)
async def revert_recording_summary(recording_id: UUID, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Revert to the generated reference in a new version (409 `summary_missing` with no generated one)."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        transcript = await recording_transcript(conn, recording_id)
        row = await revert_summary(conn, transcript, principal.user_id)
    return summary_json(row)


@router.delete("/recordings/{recording_id}/summary", status_code=204)
async def delete_recording_summary(recording_id: UUID, principal: Writer, ctx: Ctx) -> Response:
    """Delete every version and the recording's adjustment chat."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        transcript = await recording_transcript(conn, recording_id)
        await delete_all(conn, transcript)
        await touch_recording(conn, transcript["id"])
    return Response(status_code=204)
