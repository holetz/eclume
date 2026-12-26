"""The summary's adjustment chat: ask, list the conversation and poll the reply until `done`.

Everything belongs to the owner: RLS shows only the account's recordings and messages.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select, tuple_

from eclume_server.auth import Principal, requires
from eclume_server.context import AppContext, get_ctx
from eclume_server.db import tables as t
from eclume_server.db.session import user_tx
from eclume_server.input_limits import StoredText
from eclume_server.pagination import Cursor, Limit, decode_cursor, page
from eclume_server.problems import not_found
from eclume_server.quotas import agent_limit, committing, refunding, take_agent_request
from eclume_server.serialize import Row
from eclume_server.summaries import deletion_first, recording_transcript
from eclume_server.summary_chat import abandon_reply, chat_message_json, ensure_not_busy, open_request

router = APIRouter()
Ctx = Annotated[AppContext, Depends(get_ctx)]
Reader = Annotated[Principal, Depends(requires("summaries:read"))]
Writer = Annotated[Principal, Depends(requires("summaries:write"))]


class SummaryChatRequest(BaseModel):
    """Schema `SummaryChatRequest`."""

    message: StoredText = Field(min_length=1, max_length=4000)


@router.post("/recordings/{recording_id}/summary/chat", status_code=202)
async def send_summary_chat(
    recording_id: UUID, body: SummaryChatRequest, principal: Writer, ctx: Ctx
) -> dict[str, Any]:
    """Save the request and the open reply and enqueue `summary_chat` on the CPU worker."""
    async with deletion_first(ctx.engine, principal, lambda conn: recording_transcript(conn, recording_id)):
        # The quota is charged between two short transactions, never inside one (see `create_transcript_summary`).
        async with user_tx(ctx.engine, principal.user_id) as conn:
            await ensure_not_busy(conn, await recording_transcript(conn, recording_id))
            quota = await agent_limit(conn, principal.user_id)
        async with refunding(ctx.queue.pool, principal.user_id) as charge:
            charge.token = await take_agent_request(ctx.queue.pool, principal.user_id, quota)

            async def save() -> tuple[Row, Row]:
                async with user_tx(ctx.engine, principal.user_id) as conn:
                    transcript = await recording_transcript(conn, recording_id)
                    return await open_request(conn, transcript, body.message, principal.user_id)

            request, reply = await committing(
                charge,
                save,
                lambda saved: ctx.queue.enqueue_summary_chat(saved[1]["id"]),
                lambda saved: abandon_reply(ctx.engine, saved[1]["id"]),
            )
    return {"message": chat_message_json(request), "reply": chat_message_json(reply)}


@router.get("/recordings/{recording_id}/summary/chat")
async def list_summary_chat(
    recording_id: UUID, principal: Reader, ctx: Ctx, cursor: Cursor = None, limit: Limit = 50
) -> dict[str, Any]:
    """The recording's chat messages, in chronological order."""
    m = t.summary_chat_messages.c
    query = (
        select(t.summary_chat_messages)
        .where(m.recording_id == recording_id)
        .order_by(m.created_at, m.id)
        .limit(limit + 1)
    )
    if cursor:
        query = query.where(tuple_(m.created_at, m.id) > decode_cursor(cursor))
    async with user_tx(ctx.engine, principal.user_id) as conn:
        if (await conn.execute(select(t.recordings.c.id).where(t.recordings.c.id == recording_id))).first() is None:
            raise not_found("Recording does not exist or is not accessible.")
        rows = list((await conn.execute(query)).mappings().all())
    return page([chat_message_json(row) for row in rows], rows, limit, "created_at")


@router.get("/summary-chat-messages/{message_id}")
async def get_summary_chat_message(message_id: UUID, principal: Reader, ctx: Ctx) -> dict[str, Any]:
    """One message (the client polls the reply until `done` or `failed`)."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        row = (
            (await conn.execute(select(t.summary_chat_messages).where(t.summary_chat_messages.c.id == message_id)))
            .mappings()
            .first()
        )
    if row is None:
        raise not_found("Message does not exist or is not accessible.")
    return chat_message_json(row)
