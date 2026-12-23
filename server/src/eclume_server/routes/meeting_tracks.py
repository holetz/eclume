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
    put_part,
    put_track,
    recording_tracks,
    require_track,
    track_json,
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
    """Close the track."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        await complete(conn, principal.user_id, track_id, body)
        return await track_json(conn, await require_track(conn, principal.user_id, track_id))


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
        await get_visible(conn, recording_id)
        rows = await recording_tracks(conn, principal.user_id, recording_id)
        return {"items": [await track_json(conn, row) for row in rows]}
