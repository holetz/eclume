"""Splitting a recording after the fact: the request (API) and the cut (CPU worker, `split_recording`).

The API checks the limits under the recording's lock and records the split with the parts' ids
already chosen; the CPU worker cuts the audio, uploads the parts and, in one transaction, creates
them, moves the markers, opens their jobs and deletes the original. Until that commit the original is
untouched. Rules in docs/standards/code/server-nucleo.md.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from sqlalchemy import insert, select, update

from eclume_server.db import tables as t
from eclume_server.db.session import user_tx
from eclume_server.pagination import iso
from eclume_server.problems import conflict, invalid_field, not_found
from eclume_server.recordings import lock_recording

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncConnection

    from eclume_server.context import AppContext
    from eclume_server.serialize import Row

# Each part keeps at least this much audio.
MIN_PART_MS = 30_000
# An open split older than this belongs to a dead worker: the next request fails it and starts over.
STALE_AFTER = timedelta(minutes=30)
OPEN_STATES = ("queued", "running")
SPLITTABLE = ("transcribed", "failed")
STORAGE_FAILED = "storage_failed"


def split_json(row: Row) -> dict[str, Any]:
    """Schema `RecordingSplit`."""
    error = None
    if row["error_code"]:
        error = {"code": row["error_code"], "message": row["error_message"] or ""}
    return {
        "id": str(row["id"]),
        "recording_id": str(row["recording_id"]),
        "at_ms": row["at_ms"],
        "discard_after": row["discard_after"],
        "state": row["state"],
        "recording_ids": [str(part) for part in row["part_ids"]] if row["state"] == "done" else [],
        "error": error,
        "created_at": iso(row["created_at"]),
        "finished_at": iso(row["finished_at"]),
    }


async def _open_split(conn: AsyncConnection, recording_id: UUID) -> Row | None:
    s = t.recording_splits.c
    query = select(t.recording_splits).where(s.recording_id == recording_id, s.state.in_(OPEN_STATES)).with_for_update()
    return (await conn.execute(query)).mappings().first()


async def fail_split(conn: AsyncConnection, split_id: UUID | str, code: str, message: str) -> None:
    """Mark the split `failed`; the original recording stays as it was."""
    await conn.execute(
        update(t.recording_splits)
        .where(t.recording_splits.c.id == split_id)
        .values(state="failed", error_code=code, error_message=message, finished_at=datetime.now(UTC))
    )


def _check_limits(recording: Row, at_ms: int) -> None:
    if recording["status"] not in SPLITTABLE or recording["job_state"] in OPEN_STATES:
        raise conflict("The recording is being transcribed; split it when the job ends.", "recording_busy")
    if recording["audio_deleted_at"] is not None:
        raise conflict("The audio of this recording was deleted by the retention policy.", "audio_deleted")
    duration = recording["duration_ms"]
    if duration is None:
        raise invalid_field("at_ms", "the recording's duration is unknown")
    if at_ms < MIN_PART_MS or duration - at_ms < MIN_PART_MS:
        raise invalid_field("at_ms", f"each part must keep at least {MIN_PART_MS // 1000} s of the {duration} ms")


async def request_split(
    ctx: AppContext, user_id: UUID, recording_id: UUID, at_ms: int, *, discard_after: bool
) -> tuple[dict[str, Any], bool]:
    """`POST /recordings/{id}/split`: the split (an open one at the same point, or a new one) and whether it is new."""
    async with user_tx(ctx.engine, user_id) as conn:
        recording = await lock_recording(conn, recording_id)
        current = await _open_split(conn, recording_id)
        if current is not None:
            if (current["at_ms"], current["discard_after"]) == (at_ms, discard_after):
                return split_json(current), False
            if current["created_at"] > datetime.now(UTC) - STALE_AFTER:
                raise conflict("Another split of this recording is in progress.", "split_in_progress")
            await fail_split(conn, current["id"], STORAGE_FAILED, "The split stalled and was abandoned.")
        _check_limits(recording, at_ms)
        parts = [uuid4()] if discard_after else [uuid4(), uuid4()]
        row = (
            (
                await conn.execute(
                    insert(t.recording_splits)
                    .values(
                        owner_id=user_id,
                        recording_id=recording_id,
                        at_ms=at_ms,
                        discard_after=discard_after,
                        part_ids=parts,
                    )
                    .returning(t.recording_splits)
                )
            )
            .mappings()
            .one()
        )
    await ctx.queue.enqueue_split(row["id"])
    return split_json(row), True


async def get_split(ctx: AppContext, user_id: UUID, split_id: UUID) -> dict[str, Any]:
    """`GET /recording-splits/{id}` (RLS shows only the account's), or 404."""
    async with user_tx(ctx.engine, user_id) as conn:
        query = select(t.recording_splits).where(t.recording_splits.c.id == split_id)
        row = (await conn.execute(query)).mappings().first()
    if row is None:
        raise not_found("Split does not exist or is not accessible.")
    return split_json(row)
