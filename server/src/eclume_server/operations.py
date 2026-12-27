"""The write operations on a recording, shared by MCP, the API and the Agent.

Each function runs inside the caller's transaction, under the owner's RLS (`user_tx`): another
account's recording is 404, as in the route. The caller checks the scope (MCP by the token, the
route by the dependency, the Agent on confirmation) and, after the commit, enqueues the returned
summary. The Agent calls these functions in its own process, instead of `/mcp` over HTTP
(holetz/eclume#145). Contract in docs/standards/code/server-agentes.md §Agente and
docs/standards/code/server-mcp-e-dispositivos.md.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import select, update

from eclume_server.agenda_types import apply_type
from eclume_server.db import tables as t
from eclume_server.db.violations import refusing
from eclume_server.fields import builtin_fields, set_value, validate_value
from eclume_server.pipeline import current_revision, lock_recording_rows
from eclume_server.problems import invalid_field
from eclume_server.quotas import agent_limit, check_open_summaries, claim_open_summary
from eclume_server.recordings import get_visible
from eclume_server.summaries import (
    create_summary,
    recording_transcript,
    start_auto_summary,
    summary_agenda_type,
    summary_provider,
)
from eclume_server.tags import adopt

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncConnection

    from eclume_server.serialize import Row


@dataclass(frozen=True)
class Regeneration:
    """What `prepare_regeneration` read: the type and provider to use and the account's effective agent quota."""

    agenda_type: Row
    provider: Row
    quota: int | None


async def prepare_regeneration(conn: AsyncConnection, owner_id: UUID, recording_id: UUID) -> Regeneration:
    """The checks of a regeneration, with no write and no Redis: 404, 409 `transcript_missing`, 429.

    Runs in a short transaction before the quota is charged, so Redis is never awaited with a connection held.
    """
    transcript = await recording_transcript(conn, recording_id)
    agenda_type = await summary_agenda_type(conn, transcript, None)
    provider = await summary_provider(conn, None)
    await check_open_summaries(conn, owner_id)
    return Regeneration(agenda_type, provider, await agent_limit(conn, owner_id))


async def create_regeneration(conn: AsyncConnection, owner_id: UUID, recording_id: UUID, plan: Regeneration) -> UUID:
    """Open the summary after the quota was charged; the transcript and the open summaries are read again.

    The charge came first, so the caller refunds it if this raises (the summary is then not saved).
    """
    transcript = await recording_transcript(conn, recording_id)
    await claim_open_summary(conn, owner_id)
    row = await create_summary(
        conn,
        transcript=transcript,
        agenda_type=plan.agenda_type,
        provider=plan.provider,
        trigger="manual",
        created_by=owner_id,
    )
    return row["id"]


async def _touch(conn: AsyncConnection, recording_id: UUID, now: datetime) -> None:
    # What shows in the transcript changed: `?since=` must see it.
    await conn.execute(update(t.transcripts).where(t.transcripts.c.recording_id == recording_id).values(updated_at=now))


async def edit_tags(
    conn: AsyncConnection, owner_id: UUID, recording_id: UUID, *, add: list[str], remove: list[str]
) -> bool:
    """Add and remove tags (origin `edited`, as on screen); `False` if nothing changed."""
    await get_visible(conn, recording_id)
    field = (await builtin_fields(conn, owner_id))["tags"]
    new = validate_value(field, [tag for tag in add if tag.strip()])
    added = await adopt(conn, owner_id, new, recording_id=recording_id)
    # Read under its lock, and never adopted: a tag deleted meanwhile is no longer there, and does not come back.
    await lock_recording_rows(conn, t.recordings.c.id == recording_id)
    current = list((await get_visible(conn, recording_id))["tags"] or [])
    removed = {tag.casefold() for tag in remove}
    kept = [tag for tag in current if tag.casefold() not in removed]
    present = {tag.casefold() for tag in kept}
    wanted = kept + [tag for tag in added if tag.casefold() not in present]
    if wanted == current:
        return False
    await set_value(conn, recording_id, field, validate_value(field, wanted), "edited")
    now = datetime.now(UTC)
    await conn.execute(update(t.recordings).where(t.recordings.c.id == recording_id).values(updated_at=now))
    await _touch(conn, recording_id, now)
    return True


async def check_collections(conn: AsyncConnection, collection_ids: list[UUID]) -> None:
    """422 if some id is not a collection of the transaction's user."""
    wanted = set(collection_ids)
    if not wanted:
        return
    found = set((await conn.execute(select(t.collections.c.id).where(t.collections.c.id.in_(wanted)))).scalars())
    if wanted - found:
        raise invalid_field("collection_ids", "collection does not exist")


async def edit_collections(conn: AsyncConnection, recording_id: UUID, *, add: list[UUID], remove: list[UUID]) -> bool:
    """Add the recording to and remove it from existing collections; the collections agent no longer changes them.

    422 if some collection of `add` is not the owner's; `False` if nothing changed.
    """
    await check_collections(conn, add)
    recording = await get_visible(conn, recording_id)
    current = list(recording["collection_ids"] or [])
    wanted = [cid for cid in current if cid not in set(remove)]
    wanted += [cid for cid in dict.fromkeys(add) if cid not in wanted]
    if wanted == current:
        return False
    now = datetime.now(UTC)
    await conn.execute(
        update(t.recordings)
        .where(t.recordings.c.id == recording_id)
        .values(collection_ids=wanted, collections_origin="edited", updated_at=now)
    )
    await _touch(conn, recording_id, now)
    return True


async def change_agenda_type(
    conn: AsyncConnection,
    recording_id: UUID,
    agenda_type_id: UUID | None,
    *,
    deferred: list[tuple[UUID, int]],
) -> UUID | None:
    """The type the user chose: apply title and tags and, once transcribed, open the new automatic summary.

    `None` removes the type and hands the choice back to detection. Return the summary to enqueue, if any.

    Under the owner's RLS a finished summary of the type cannot be promoted here: it lands in `deferred`
    (`(summary_id, revision)`), and the caller runs `promote_done_summaries` after the transaction commits.
    """
    missing = invalid_field("agenda_type_id", "agenda type does not exist or is not accessible")
    agenda_type = None
    if agenda_type_id is not None:
        agenda_type = (
            (await conn.execute(select(t.agenda_types).where(t.agenda_types.c.id == agenda_type_id))).mappings().first()
        )
        if agenda_type is None:
            raise missing
    current = (await conn.execute(select(t.recordings).where(t.recordings.c.id == recording_id))).mappings().one()
    with refusing("recordings_agenda_type_fk", missing):  # deleted since it was read
        await apply_type(conn, current, agenda_type, "edited" if agenda_type is not None else None)
    revision = await current_revision(conn, recording_id)
    if agenda_type is None or current["status"] != "transcribed" or revision is None:
        return None
    return await start_auto_summary(conn, recording_id, revision, deferred=deferred)


__all__ = [
    "Regeneration",
    "change_agenda_type",
    "create_regeneration",
    "edit_collections",
    "edit_tags",
    "prepare_regeneration",
]
