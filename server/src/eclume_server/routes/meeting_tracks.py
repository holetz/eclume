"""Meeting tracks: open, send in parts, close, read and delete.

Everything belongs to the owner: RLS shows only the account's tracks and recordings.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Response

from eclume_server.auth import Principal, requires
from eclume_server.context import AppContext, get_ctx
from eclume_server.db.session import user_tx
from eclume_server.meeting_tracks import (
    MAX_PARTS,
    TrackComplete,
    TrackPart,
    TrackStart,
    complete,
    delete_track,
    lock_account,
    put_part,
    put_track,
    recording_tracks_json,
    require_track,
    track_json,
    use_closed_track,
)
from eclume_server.recordings import get_visible

router = APIRouter()
Ctx = Annotated[AppContext, Depends(get_ctx)]
Reader = Annotated[Principal, Depends(requires("recordings:read"))]
Writer = Annotated[Principal, Depends(requires("recordings:write"))]
PartNumber = Annotated[int, Path(ge=1, le=MAX_PARTS)]


@router.put("/meeting-tracks/{track_id}")
async def put_meeting_track(
    track_id: UUID, body: TrackStart, principal: Writer, ctx: Ctx, response: Response
) -> dict[str, Any]:
    """Open the track (201) or update the open one (200)."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        if await put_track(conn, principal.user_id, track_id, body):
            response.status_code = 201
        return await track_json(conn, await require_track(conn, principal.user_id, track_id))


@router.put("/meeting-tracks/{track_id}/parts/{part_number}")
async def put_meeting_track_part(
    track_id: UUID, part_number: PartNumber, body: TrackPart, principal: Writer, ctx: Ctx
) -> dict[str, Any]:
    """Write one part of the caption turns."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        await put_part(conn, principal.user_id, track_id, part_number, body)
        return await track_json(conn, await require_track(conn, principal.user_id, track_id))


@router.post("/meeting-tracks/{track_id}/complete")
async def complete_meeting_track(track_id: UUID, body: TrackComplete, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Close the track and use it on the recording of the same period, when there is one."""
    released: list[tuple[UUID, int]] = []
    async with user_tx(ctx.engine, principal.user_id) as conn:
        await lock_account(conn, principal.user_id)
        if await complete(conn, principal.user_id, track_id, body):
            released = await use_closed_track(conn, principal.user_id, track_id)
        response = await track_json(conn, await require_track(conn, principal.user_id, track_id))
    # After the commit, the chain that waited for names goes on.
    for recording_id, revision in released:
        await ctx.queue.enqueue_step("detect_agenda_type", recording_id, revision)
    return response


@router.get("/meeting-tracks/{track_id}")
async def get_meeting_track(track_id: UUID, principal: Reader, ctx: Ctx) -> dict[str, Any]:
    """The track's state."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        return await track_json(conn, await require_track(conn, principal.user_id, track_id))


@router.delete("/meeting-tracks/{track_id}", status_code=204)
async def delete_meeting_track(track_id: UUID, principal: Writer, ctx: Ctx) -> None:
    """Delete the track; what it filled stays."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        await delete_track(conn, principal.user_id, track_id)


@router.get("/recordings/{recording_id}/meeting-tracks")
async def list_meeting_tracks(recording_id: UUID, principal: Reader, ctx: Ctx) -> dict[str, Any]:
    """The tracks matched to the recording, in order of start."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        recording = await get_visible(conn, recording_id)
        return {"items": await recording_tracks_json(conn, principal.user_id, recording)}
