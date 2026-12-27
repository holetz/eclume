"""The user's recordings: list, get, edit, delete, audio, retranscribe and split."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field, model_validator
from redis.exceptions import RedisError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from eclume_server.auth import Principal, requires
from eclume_server.collection_ids import settled
from eclume_server.context import AppContext, get_ctx
from eclume_server.db import tables as t
from eclume_server.db.session import system_tx, user_tx
from eclume_server.dispatch import dispatch_after_commit
from eclume_server.fields import mark_edited
from eclume_server.input_limits import (
    IN_RANGE,
    MAX_METADATA_ENTRIES,
    MAX_METADATA_KEY_LENGTH,
    MAX_METADATA_VALUE_LENGTH,
    MAX_RECORDING_COLLECTIONS,
    MAX_RECORDING_TAGS,
    RecordingTag,
    StoredBigInt,
    StoredText,
)
from eclume_server.meeting_tracks import recording_period, settle
from eclume_server.operations import change_agenda_type
from eclume_server.pagination import Cursor, Limit
from eclume_server.pipeline import lock_account, lock_recording_rows
from eclume_server.problems import ApiProblemError, conflict, forbidden, invalid_field, not_found, unauthorized
from eclume_server.queue import resume_chains
from eclume_server.recordings import (
    Awaiting,
    Library,
    Sort,
    Status,
    cancel_transcription,
    delete_recording_of,
    get_visible,
    list_library,
    lock_recording,
    render,
    start_next_revision,
)
from eclume_server.security import sign, signature_matches
from eclume_server.serialize import Row
from eclume_server.settings_admin import SpeakerCount
from eclume_server.speaker_naming import CONTINUED, release
from eclume_server.splits import get_split, request_split
from eclume_server.summaries import promote_done_summaries
from eclume_server.tags import adopt
from eclume_server.upload_completion import LANGUAGE, Kind

log = logging.getLogger(__name__)
router = APIRouter()
media_router = APIRouter()
Ctx = Annotated[AppContext, Depends(get_ctx)]
Reader = Annotated[Principal, Depends(requires("recordings:read"))]
Writer = Annotated[Principal, Depends(requires("recordings:write"))]
Deleter = Annotated[Principal, Depends(requires("recordings:delete"))]
# The split deletes the original (and, with `discard_after`, audio): it needs both scopes.
Splitter = Annotated[Principal, Depends(requires("recordings:write", "recordings:delete"))]
Many = Annotated[list[StoredText] | None, Query()]
AUDIO_URL_TTL_SECONDS = 3600


class RecordingPatch(BaseModel):
    """Schema `RecordingPatch`."""

    title: StoredText | None = Field(default=None, min_length=1)
    recorded_at: Annotated[datetime, IN_RANGE] | None = None
    kind: Kind | None = None
    language: str | None = Field(default=None, pattern=LANGUAGE)
    tags: list[RecordingTag] | None = Field(default=None, max_length=MAX_RECORDING_TAGS)
    collection_ids: list[UUID] | None = Field(default=None, max_length=MAX_RECORDING_COLLECTIONS)
    metadata: (
        dict[
            Annotated[StoredText, Field(max_length=MAX_METADATA_KEY_LENGTH)],
            Annotated[StoredText, Field(max_length=MAX_METADATA_VALUE_LENGTH)],
        ]
        | None
    ) = Field(default=None, max_length=MAX_METADATA_ENTRIES)
    agenda_type_id: UUID | None = None


class RetranscribeRequest(BaseModel):
    """Schema `RetranscribeRequest`."""

    language: str | None = Field(default=None, pattern=LANGUAGE)
    min_speakers: SpeakerCount = None
    max_speakers: SpeakerCount = None

    @model_validator(mode="after")
    def _ordered(self) -> RetranscribeRequest:
        if self.min_speakers and self.max_speakers and self.min_speakers > self.max_speakers:
            msg = "min_speakers cannot exceed max_speakers"
            raise ValueError(msg)
        return self


class RecordingSplitRequest(BaseModel):
    """Schema `RecordingSplitRequest`."""

    at_ms: StoredBigInt = Field(ge=0)
    discard_after: bool = False


@router.get("/recordings")
async def list_recordings(
    principal: Reader,
    ctx: Ctx,
    cursor: Cursor = None,
    limit: Limit = 50,
    since: Annotated[datetime, IN_RANGE] | None = None,
    from_: Annotated[Annotated[datetime, IN_RANGE] | None, Query(alias="from")] = None,
    to: Annotated[datetime, IN_RANGE] | None = None,
    sort: Sort = "created_desc",
    kind: Annotated[list[Kind] | None, Query()] = None,
    status: Annotated[list[Status] | None, Query()] = None,
    tag: Many = None,
    collection: Annotated[list[UUID] | None, Query()] = None,
    person: Annotated[list[UUID] | None, Query()] = None,
    field: Many = None,
    person_company: Many = None,
    person_department: Many = None,
    person_tag: Many = None,
    awaiting: Annotated[list[Awaiting] | None, Query()] = None,
) -> dict[str, Any]:
    """The library: by `recorded_at` range and filters (OR within a filter, AND across filters).

    The person attributes (`person_*`) apply to one and the same participant: someone linked to a
    speaker of the recording who meets all of them.
    """
    library = Library(
        since,
        from_,
        to,
        kind,
        status,
        tag,
        collection,
        person,
        field,
        person_company=person_company,
        person_department=person_department,
        person_tag=person_tag,
        awaiting=awaiting,
    )
    return await list_library(ctx, principal.user_id, library, sort=sort, cursor=cursor, limit=limit)


@router.get("/recordings/{recording_id}")
async def get_recording(recording_id: UUID, principal: Reader, ctx: Ctx) -> dict[str, Any]:
    """Recording and job state."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        row = await get_visible(conn, recording_id)
    return (await render(ctx, principal.user_id, [row]))[0]


async def _write(
    conn: AsyncConnection, owner_id: UUID, recording: Row, values: dict[str, Any], now: datetime
) -> list[tuple[UUID, int]]:
    """Writes the edited columns; with a new date, returns the chains the meeting tracks released (`settle`)."""
    recording_id = recording["id"]
    if "collection_ids" in values:
        values["collection_ids"] = await settled(conn, values["collection_ids"], recording["collection_ids"])
        # The user touched the collections: the agent no longer changes them.
        values["collections_origin"] = "edited"
    before = await recording_period(conn, owner_id, recording_id)
    await conn.execute(update(t.recordings).where(t.recordings.c.id == recording_id).values(**values, updated_at=now))
    await mark_edited(conn, recording_id, owner_id, values)
    if "recorded_at" not in values:
        return []
    # The tracks of the old date and of the new one, after a title of the same edit: that one stays.
    after = await recording_period(conn, owner_id, recording_id)
    return await settle(conn, owner_id, *before, *after)


async def _enqueue_committed_summary(ctx: AppContext, summary_id: UUID | None) -> None:
    """After the commit: a summary Redis does not take stays `queued`, and `resume_pipelines` enqueues it."""
    if summary_id is None:
        return
    try:
        await ctx.queue.enqueue_summarize(summary_id)
    except (RedisError, OSError) as exc:
        log.warning("summary %s not enqueued, Redis did not answer: %r", summary_id, exc)


@router.patch("/recordings/{recording_id}")
async def update_recording(recording_id: UUID, body: RecordingPatch, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Edits the metadata (lists and `metadata` replace the whole value).

    Choosing the agenda type (source `edited`) reapplies the title pattern and the default tags and
    opens a new automatic summary from its instructions; `null` removes the type and hands the choice
    back to detection.
    """
    values = body.model_dump(exclude_unset=True)
    if not values:
        raise invalid_field("body", "send at least one field")
    for field, value in values.items():
        if value is None and field != "agenda_type_id":
            raise invalid_field(field, "cannot be null")
    type_changed = "agenda_type_id" in values
    agenda_type_id = values.pop("agenda_type_id", None)
    if "recorded_at" in values:
        values["recorded_at_source"] = "user"
    summary_id = None
    promotions: list[tuple[UUID, int]] = []
    released: list[tuple[UUID, int]] = []
    async with user_tx(ctx.engine, principal.user_id) as conn:
        # In this order: the account, the tag catalog, the recording.
        if "recorded_at" in values or values.get("collection_ids"):
            await lock_account(conn, principal.user_id)
        if "tags" in values:
            values["tags"] = await adopt(conn, principal.user_id, values["tags"], recording_id=recording_id)
        await lock_recording_rows(conn, t.recordings.c.id == recording_id)
        recording = await get_visible(conn, recording_id)
        now = datetime.now(UTC)
        if values:
            released = await _write(conn, principal.user_id, recording, values, now)
        # Title, date and tags appear in the transcript: `?since=` must see the change.
        await conn.execute(
            update(t.transcripts).where(t.transcripts.c.recording_id == recording_id).values(updated_at=now)
        )
        if type_changed:
            summary_id = await change_agenda_type(conn, recording_id, agenda_type_id, deferred=promotions)
        row = await get_visible(conn, recording_id)
    await promote_done_summaries(ctx.engine, recording_id, promotions)
    await resume_chains(ctx.queue.pool, released)
    await _enqueue_committed_summary(ctx, summary_id)
    return (await render(ctx, principal.user_id, [row]))[0]


@router.delete("/recordings/{recording_id}", status_code=204)
async def delete_recording(recording_id: UUID, principal: Deleter, ctx: Ctx) -> Response:
    """Deletes the recording and everything it owns: transcript, summary versions, chat, markers and audio.

    The FKs cascade to the children; a job still in the queue finds the recording deleted and does nothing.
    """
    await delete_recording_of(ctx, principal.user_id, recording_id)
    return Response(status_code=204)


def audio_deleted() -> ApiProblemError:
    """410 — the audio was deleted by retention; the transcript remains."""
    return ApiProblemError(410, "audio_deleted", "The audio of this recording was deleted by the retention policy.")


Variant = Literal["original", "listening"]
LISTENING: Variant = "listening"


def _signed_parts(recording_id: UUID, expires: int, variant: Variant) -> tuple[object, ...]:
    """What the audio URL signs: the original keeps the parts it always had; the rendition adds its name."""
    parts: tuple[object, ...] = ("audio", recording_id, expires)
    return (*parts, LISTENING) if variant == LISTENING else parts


@router.get("/recordings/{recording_id}/audio", status_code=302)
async def get_audio(
    recording_id: UUID, request: Request, principal: Reader, ctx: Ctx, variant: Variant = "original"
) -> RedirectResponse:
    """Redirects to a temporary signed URL of the audio, which accepts `Range`.

    `variant=listening` signs the listening rendition when the recording has one; without it, the
    original's URL answers.
    """
    async with user_tx(ctx.engine, principal.user_id) as conn:
        row = await get_visible(conn, recording_id)
    if row["audio_deleted_at"] is not None:
        raise audio_deleted()
    if row["listening_audio_key"] is None:
        variant = "original"
    expires = int(time.time()) + AUDIO_URL_TTL_SECONDS
    sig = sign(ctx.settings.secret_key, *_signed_parts(recording_id, expires, variant))
    base = (ctx.settings.public_url or str(request.base_url)).rstrip("/")
    suffix = f"&variant={LISTENING}" if variant == LISTENING else ""
    return RedirectResponse(
        f"{base}/media/recordings/{recording_id}/audio?expires={expires}&sig={sig}{suffix}", status_code=302
    )


@media_router.get("/media/recordings/{recording_id}/audio", include_in_schema=False)
async def stream_audio(
    recording_id: UUID,
    ctx: Ctx,
    expires: int | None = None,
    sig: str | None = None,
    variant: Variant = "original",
    range_header: Annotated[str | None, Header(alias="Range")] = None,
) -> StreamingResponse:
    """Serves the audio (URL signed by `GET .../audio`), with `Range` support for the player.

    The listening rendition falls back to the original when it went away after the URL was signed
    (a retranscription that made none); a purged recording answers 410 for both.
    """
    if (
        expires is None
        or not sig
        or not signature_matches(ctx.settings.secret_key, sig, *_signed_parts(recording_id, expires, variant))
    ):
        raise unauthorized("Invalid audio URL.")
    if expires < time.time():
        raise forbidden("Expired audio URL.")
    recordings = t.recordings
    async with system_tx(ctx.engine) as conn:
        found = (
            await conn.execute(
                select(recordings.c.audio_key, recordings.c.listening_audio_key, recordings.c.audio_deleted_at).where(
                    recordings.c.id == recording_id
                )
            )
        ).first()
    if found is None:
        raise not_found("Recording does not exist.")
    original, listening, deleted_at = found
    if original is None or deleted_at is not None:
        raise audio_deleted()
    key = listening if variant == LISTENING and listening is not None else original
    obj = await ctx.storage.open_range(
        key, range_header if range_header and range_header.startswith("bytes=") else None
    )
    headers = {"Accept-Ranges": "bytes", "Content-Length": str(obj.content_length)}
    if obj.content_range:
        headers["Content-Range"] = obj.content_range
    return StreamingResponse(
        obj.chunks, status_code=206 if obj.content_range else 200, media_type=obj.content_type, headers=headers
    )


@router.post("/recordings/{recording_id}/retranscribe", status_code=202)
async def retranscribe(
    recording_id: UUID, principal: Writer, ctx: Ctx, body: RetranscribeRequest | None = None
) -> dict[str, Any]:
    """Transcribes again with the current configuration; the transcript's `revision` goes up."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        row = await lock_recording(conn, recording_id)
        if row["job_state"] in {"queued", "running"}:
            raise conflict("A transcription job is already in progress.")
        if body is not None and body.language is not None:
            await conn.execute(
                update(t.recordings).where(t.recordings.c.id == recording_id).values(language=body.language)
            )
        language = body.language if body is not None and body.language else row["language"]
        speakers = None
        if body is not None and (body.min_speakers or body.max_speakers):
            speakers = (body.min_speakers, body.max_speakers)
        await start_next_revision(conn, row, language, speakers)
        refreshed = await get_visible(conn, recording_id)
    await dispatch_after_commit(ctx.engine, ctx.queue.pool, principal.user_id)
    return (await render(ctx, principal.user_id, [refreshed]))[0]


@router.post("/recordings/{recording_id}/cancel", status_code=202)
async def cancel_recording_transcription(recording_id: UUID, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Cancels the running or queued transcription; the GPU worker stops at its next checkpoint."""
    row = await cancel_transcription(ctx, principal.user_id, recording_id)
    return (await render(ctx, principal.user_id, [row]))[0]


@router.post("/recordings/{recording_id}/continue")
async def continue_without_names(recording_id: UUID, principal: Writer, ctx: Ctx) -> dict[str, Any]:
    """Releases the recording held waiting for speaker names: the chain proceeds without them."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        await get_visible(conn, recording_id)
        revision = await release(conn, recording_id, CONTINUED)
        if revision is None:
            await get_visible(conn, recording_id)  # deleted since it was read, it waits for nothing either
            raise conflict("The recording is not waiting for the speaker names.")
        refreshed = await get_visible(conn, recording_id)
    await ctx.queue.resume_chains([(recording_id, revision)])
    return (await render(ctx, principal.user_id, [refreshed]))[0]


@router.post("/recordings/{recording_id}/split", status_code=202)
async def split_recording(
    recording_id: UUID, body: RecordingSplitRequest, response: Response, principal: Splitter, ctx: Ctx
) -> dict[str, Any]:
    """Splits the recording at `at_ms` in the background; the same split already open answers 200."""
    split, created = await request_split(
        ctx, principal.user_id, recording_id, body.at_ms, discard_after=body.discard_after
    )
    if not created:
        response.status_code = 200
    return split


@router.get("/recording-splits/{split_id}")
async def get_recording_split(split_id: UUID, principal: Reader, ctx: Ctx) -> dict[str, Any]:
    """State of a split; it outlives the original recording, which the split deletes when done."""
    return await get_split(ctx, principal.user_id, split_id)
