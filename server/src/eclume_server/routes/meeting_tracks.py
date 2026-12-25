"""Meeting tracks: open, send in parts, close, read and delete.

Everything belongs to the owner: RLS shows only the account's tracks and recordings.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Response
from pydantic import BaseModel, Field

from eclume_server.auth import Principal, requires
from eclume_server.context import AppContext, get_ctx
from eclume_server.db import tables as t
from eclume_server.db.session import user_tx
from eclume_server.meeting_names import accept_name, lock_recording, meeting_json, refuse
from eclume_server.meeting_tracks import (
    MAX_NAME,
    MAX_PARTS,
    TrackComplete,
    TrackPart,
    TrackStart,
    complete,
    delete_track,
    put_part,
    put_track,
    recording_tracks_json,
    require_track,
    track_json,
    use_closed_track,
)
from eclume_server.pipeline import lock_account
from eclume_server.queue import resume_chains
from eclume_server.recordings import get_visible
from eclume_server.routes.transcripts import SPEAKER_ID, release_held, resume_chain
from eclume_server.transcripts import bump_revision, mark_speakers_edited
from eclume_server.voice import SpeakerKey, keeps_samples, on_link

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

router = APIRouter()
Ctx = Annotated[AppContext, Depends(get_ctx)]
Reader = Annotated[Principal, Depends(requires("recordings:read"))]
Writer = Annotated[Principal, Depends(requires("recordings:write"))]
PartNumber = Annotated[int, Path(ge=1, le=MAX_PARTS)]
# A person decides what a suggestion becomes: never a token.
Member = Annotated[Principal, Depends(requires(session_only=True))]


class NameChoice(BaseModel):
    """Schema `MeetingNameRefuse`."""

    speaker_id: str = Field(pattern=SPEAKER_ID)
    name: str = Field(min_length=1, max_length=MAX_NAME)


class NameAccept(NameChoice):
    """Schema `MeetingNameAccept`."""

    person_id: UUID | None = None


async def _meeting_list(conn: AsyncConnection, owner_id: UUID, recording_id: UUID) -> dict[str, Any]:
    recording = await get_visible(conn, recording_id)
    return {
        "items": await recording_tracks_json(conn, owner_id, recording),
        **await meeting_json(conn, owner_id, recording),
    }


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
    await resume_chains(ctx.queue.pool, released)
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
    """The tracks matched to the recording, what they filled and the names still to decide."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        return await _meeting_list(conn, principal.user_id, recording_id)


@router.post("/recordings/{recording_id}/meeting-names/accept")
async def accept_meeting_name(recording_id: UUID, body: NameAccept, principal: Member, ctx: Ctx) -> dict[str, Any]:
    """Link the speaker to the person chosen, or name it: an edit of who speaks."""
    released = None
    async with user_tx(ctx.engine, principal.user_id) as conn:
        recording = await lock_recording(conn, principal.user_id, recording_id)
        if body.person_id is not None:
            # Before the speaker: an opt-out waits for the sample, or this waits for it and keeps none.
            await keeps_samples(conn, principal.user_id, lock=True)
        accepted = await accept_name(conn, principal.user_id, recording, body.speaker_id, body.name, body.person_id)
        if accepted is not None:
            transcript_id = accepted.transcript_id
            await mark_speakers_edited(conn, t.transcripts.c.id == transcript_id)
            if accepted.person_id is not None:
                await on_link(conn, principal, SpeakerKey(transcript_id, body.speaker_id), accepted.person_id)
            await bump_revision(conn, transcript_id)
            if accepted.person_id is not None:
                released = await release_held(conn, transcript_id)
        response = await _meeting_list(conn, principal.user_id, recording_id)
    await resume_chain(ctx, released)
    return response


@router.post("/recordings/{recording_id}/meeting-names/refuse")
async def refuse_meeting_name(recording_id: UUID, body: NameChoice, principal: Member, ctx: Ctx) -> dict[str, Any]:
    """Keep the name out of this recording, through retranscriptions and later tracks."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        recording = await lock_recording(conn, principal.user_id, recording_id)
        await refuse(conn, principal.user_id, recording, body.speaker_id, body.name)
        return await _meeting_list(conn, principal.user_id, recording_id)
