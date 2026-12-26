"""Transcripts: incremental listing (`?since=`), reading, Markdown export and editing by the owner."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, exists, insert, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncConnection

from eclume_server.auth import Principal, requires
from eclume_server.context import AppContext, get_ctx
from eclume_server.db import tables as t
from eclume_server.db.session import user_tx
from eclume_server.db.violations import refusing
from eclume_server.exports import slug
from eclume_server.input_limits import IN_RANGE, MAX_SEGMENT_TEXT, StoredText
from eclume_server.name_refusals import refuse_name
from eclume_server.pagination import Cursor, Limit, decode_cursor, page
from eclume_server.people import get_person
from eclume_server.problems import ApiProblemError, conflict, invalid_field, not_found
from eclume_server.speaker_naming import release_if_named
from eclume_server.transcripts import (
    SegmentSplitError,
    bump_revision,
    editable_transcript,
    load_speakers,
    load_transcript,
    lock_recordings,
    mark_speakers_edited,
    recompute_talk,
    render_markdown,
    segment_json,
    speaker_json,
    speakers_select,
    split_parts,
    summary_json,
    transcript_select,
)
from eclume_server.voice import SpeakerKey, keeps_samples, load_suggestions, on_link

router = APIRouter()
Ctx = Annotated[AppContext, Depends(get_ctx)]
Reader = Annotated[Principal, Depends(requires("transcripts:read"))]
Editor = Annotated[Principal, Depends(requires("transcripts:write"))]
SPEAKER_ID = r"^S[0-9]+$"
SpeakerId = Annotated[str, Field(pattern=SPEAKER_ID)]


class SpeakerPatch(BaseModel):
    """Schema `SpeakerPatch`."""

    label: StoredText | None = Field(default=None, min_length=1)
    person_id: UUID | None = None


class SpeakerMerge(BaseModel):
    """Schema `SpeakerMerge`."""

    source_speaker_ids: list[SpeakerId] = Field(min_length=1)
    target_speaker_id: SpeakerId


class SegmentPatch(BaseModel):
    """Schema `SegmentPatch`."""

    text: StoredText | None = Field(default=None, max_length=MAX_SEGMENT_TEXT)
    speaker_id: SpeakerId | None = None


class SegmentSplit(BaseModel):
    """Schema `SegmentSplit`."""

    base_revision: int = Field(ge=1)
    at_word: int = Field(ge=1)
    first_speaker_id: SpeakerId | None = None
    second_speaker_id: SpeakerId | None = None


@router.get("/transcripts")
async def list_transcripts(
    principal: Reader,
    ctx: Ctx,
    cursor: Cursor = None,
    limit: Limit = 50,
    since: Annotated[datetime, IN_RANGE] | None = None,
    person: UUID | None = None,
    recording_id: UUID | None = None,
) -> dict[str, Any]:
    """The user's transcripts, in ascending `(updated_at, id)` order; `since` is inclusive."""
    c = t.transcripts.c
    query = transcript_select().order_by(c.updated_at, c.id).limit(limit + 1)
    if since is not None:
        query = query.where(c.updated_at >= since)
    if recording_id is not None:
        query = query.where(c.recording_id == recording_id)
    if person is not None:
        query = query.where(exists().where(t.speakers.c.transcript_id == c.id, t.speakers.c.person_id == person))
    if cursor:
        query = query.where(tuple_(c.updated_at, c.id) > decode_cursor(cursor))
    async with user_tx(ctx.engine, principal.user_id) as conn:
        rows = list((await conn.execute(query)).mappings().all())
        speakers = await load_speakers(conn, [row["id"] for row in rows[:limit]])
    items = [summary_json(row, speakers.get(row["id"], [])) for row in rows]
    return page(items, rows, limit, "updated_at")


@router.get("/transcripts/{transcript_id}")
async def get_transcript(
    transcript_id: UUID, principal: Reader, ctx: Ctx, include: Literal["words"] | None = None
) -> dict[str, Any]:
    """Full transcript; `include=words` brings the timed words."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        return await load_transcript(conn, transcript_id, words=include == "words")


@router.get("/transcripts/{transcript_id}/export")
async def export_transcript(
    transcript_id: UUID,
    export_format: Annotated[Literal["md"], Query(alias="format")],
    principal: Reader,
    ctx: Ctx,
) -> Response:
    """Exports the transcript (`md`: YAML frontmatter and one line per segment)."""
    async with user_tx(ctx.engine, principal.user_id) as conn:
        transcript = await load_transcript(conn, transcript_id, words=False)
    del export_format  # only `md` exists in v1; new formats come in additively
    return Response(
        render_markdown(transcript),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{slug(transcript["title"])}.md"'},
    )


def _patch_values(body: BaseModel) -> dict[str, Any]:
    """Fields sent (`minProperties: 1`); `null` only holds where the schema allows it."""
    values = body.model_dump(exclude_unset=True)
    if not values:
        raise invalid_field("body", "send at least one field")
    for field, value in values.items():
        if value is None and field != "person_id":
            raise invalid_field(field, "cannot be null")
    return values


async def _speaker_ids(conn: AsyncConnection, transcript_id: UUID) -> set[str]:
    query = select(t.speakers.c.speaker_id).where(t.speakers.c.transcript_id == transcript_id)
    return set((await conn.execute(query)).scalars())


@router.patch("/transcripts/{transcript_id}/speakers/{speaker_id}")
async def update_speaker(
    transcript_id: UUID,
    speaker_id: Annotated[str, Path(pattern=SPEAKER_ID)],
    body: SpeakerPatch,
    principal: Editor,
    ctx: Ctx,
) -> dict[str, Any]:
    """Renames the speaker and/or links it to a person (`null` undoes); linking without `label` uses the person's name."""
    values = _patch_values(body)
    missing = invalid_field("person_id", "person does not exist")
    async with user_tx(ctx.engine, principal.user_id) as conn:
        # First, as it locks the recording; a refused edit rolls it back.
        await mark_speakers_edited(conn, t.transcripts.c.id == transcript_id)
        await editable_transcript(conn, transcript_id)
        if values.get("person_id") is not None:
            # Before the speaker: an opt-out waits for the sample, or this waits for it and keeps none.
            await keeps_samples(conn, principal.user_id, lock=True)
        where = (t.speakers.c.transcript_id == transcript_id, t.speakers.c.speaker_id == speaker_id)
        current = (await conn.execute(speakers_select().where(*where))).mappings().first()
        if current is None:
            raise not_found("Speaker does not exist in this transcript.")
        if values.get("person_id") is not None:
            try:
                person = await get_person(conn, values["person_id"])
            except ApiProblemError as exc:
                raise missing from exc
            values.setdefault("label", person["name"])
        if "person_id" in values:
            # Linking, confirming or unlinking is a person's decision: it stops being an automatic link.
            values["auto_score"] = None
            if current["meeting_name"] is not None and values["person_id"] != current["person_id"]:
                # The person's own choice from here on, so no longer the meeting's.
                values["meeting_name"] = None
                if values["person_id"] is None:
                    # The meeting's link, undone by the person: its name stays out of this recording.
                    await refuse_name(conn, await _recording_id(conn, transcript_id), current["meeting_name"])
        with refusing("speakers_person_fk", missing):  # deleted since it was read
            await conn.execute(update(t.speakers).where(*where).values(**values))
        if "person_id" in values:
            key = SpeakerKey(transcript_id, speaker_id)
            await on_link(conn, principal, key, values["person_id"])
        await bump_revision(conn, transcript_id)
        released = await release_held(conn, transcript_id) if "person_id" in values else None
        response = await speaker_response(conn, transcript_id, speaker_id)
    await resume_chain(ctx, released)
    return response


async def _recording_id(conn: AsyncConnection, transcript_id: UUID) -> UUID:
    query = select(t.transcripts.c.recording_id).where(t.transcripts.c.id == transcript_id)
    return (await conn.execute(query)).scalar_one()


async def release_held(conn: AsyncConnection, transcript_id: UUID) -> tuple[UUID, int] | None:
    """Releases the recording held waiting for names once the last speaker got a person."""
    recording_id = await _recording_id(conn, transcript_id)
    revision = await release_if_named(conn, recording_id)
    return (recording_id, revision) if revision is not None else None


async def resume_chain(ctx: AppContext, released: tuple[UUID, int] | None) -> None:
    """After the commit, the agent chain proceeds by agenda type."""
    if released is not None:
        await ctx.queue.resume_chains([released])


async def speaker_response(conn: AsyncConnection, transcript_id: UUID, speaker_id: str) -> dict[str, Any]:
    """Schema `Speaker` of the speaker, with the pending suggestions."""
    where = (t.speakers.c.transcript_id == transcript_id, t.speakers.c.speaker_id == speaker_id)
    row = (await conn.execute(speakers_select().where(*where))).mappings().one()
    suggestions = await load_suggestions(conn, [transcript_id])
    return speaker_json({**row, "suggestions": suggestions.get((transcript_id, speaker_id), [])})


@router.post("/transcripts/{transcript_id}/speakers/merge")
async def merge_speakers(transcript_id: UUID, body: SpeakerMerge, principal: Editor, ctx: Ctx) -> dict[str, Any]:
    """Moves the segments of the source speakers to the target one and deletes the source ones."""
    sources = set(body.source_speaker_ids)
    if len(sources) != len(body.source_speaker_ids):
        raise invalid_field("source_speaker_ids", "repeated ids")
    if body.target_speaker_id in sources:
        raise invalid_field("source_speaker_ids", "the target cannot be among the sources")
    async with user_tx(ctx.engine, principal.user_id) as conn:
        # First, as it locks the recording; a refused merge rolls it back.
        await mark_speakers_edited(conn, t.transcripts.c.id == transcript_id)
        await editable_transcript(conn, transcript_id)
        existing = await _speaker_ids(conn, transcript_id)
        if body.target_speaker_id not in existing:
            raise invalid_field("target_speaker_id", "speaker does not exist")
        if not sources <= existing:
            raise invalid_field(
                "source_speaker_ids", f"speaker does not exist: {', '.join(sorted(sources - existing))}"
            )
        await conn.execute(
            update(t.segments)
            .where(t.segments.c.transcript_id == transcript_id, t.segments.c.speaker_id.in_(sources))
            .values(speaker_id=body.target_speaker_id)
        )
        # The voiceprint of whoever disappears no longer describes anyone.
        for table in (t.speaker_embeddings, t.speakers):
            await conn.execute(
                delete(table).where(table.c.transcript_id == transcript_id, table.c.speaker_id.in_(sources))
            )
        await recompute_talk(conn, transcript_id, {body.target_speaker_id})
        await bump_revision(conn, transcript_id)
        # Merging a speaker with no person into a named one can also clear what was missing.
        released = await release_held(conn, transcript_id)
        response = await load_transcript(conn, transcript_id, words=False)
    await resume_chain(ctx, released)
    return response


@router.patch("/transcripts/{transcript_id}/segments/{segment_id}")
async def update_segment(
    transcript_id: UUID, segment_id: StoredText, body: SegmentPatch, principal: Editor, ctx: Ctx
) -> dict[str, Any]:
    """Fixes the text (discards the `words`) and/or changes the segment's speaker."""
    values = _patch_values(body)
    where = (t.segments.c.transcript_id == transcript_id, t.segments.c.segment_id == segment_id)
    async with user_tx(ctx.engine, principal.user_id) as conn:
        await lock_recordings(conn, t.transcripts.c.id == transcript_id)
        await editable_transcript(conn, transcript_id)
        current = (await conn.execute(select(t.segments.c.speaker_id).where(*where))).scalar()
        if current is None:
            raise not_found("Segment does not exist in this transcript.")
        if "speaker_id" in values and values["speaker_id"] not in await _speaker_ids(conn, transcript_id):
            raise invalid_field("speaker_id", "speaker does not exist")
        if "text" in values:
            values["words"] = None
        await conn.execute(update(t.segments).where(*where).values(**values))
        if values.get("speaker_id", current) != current:
            await recompute_talk(conn, transcript_id, {current, values["speaker_id"]})
            await mark_speakers_edited(conn, t.transcripts.c.id == transcript_id)
        await bump_revision(conn, transcript_id)
        row = (await conn.execute(select(t.segments).where(*where))).mappings().one()
    return segment_json(row, words=False)


def _free_segment_id(segment_id: str, taken: set[str]) -> str:
    """The smallest `<segment_id>-<k>` with k >= 2 not yet used in the transcript."""
    k = 2
    while f"{segment_id}-{k}" in taken:
        k += 1
    return f"{segment_id}-{k}"


@router.post("/transcripts/{transcript_id}/segments/{segment_id}/split")
async def split_segment(
    transcript_id: UUID, segment_id: StoredText, body: SegmentSplit, principal: Editor, ctx: Ctx
) -> dict[str, Any]:
    """Splits the segment in two before the word `at_word`; one speaker per part."""
    sg = t.segments.c
    async with user_tx(ctx.engine, principal.user_id) as conn:
        # The locks serialize splits and a retranscription's ingest; whoever loses sees another revision.
        await lock_recordings(conn, t.transcripts.c.id == transcript_id)
        revision = (
            await conn.execute(
                select(t.transcripts.c.revision).where(t.transcripts.c.id == transcript_id).with_for_update()
            )
        ).scalar()
        if revision is None:
            raise not_found("Transcript does not exist or is not accessible.")
        where = (sg.transcript_id == transcript_id, sg.segment_id == segment_id)
        segment = (await conn.execute(select(t.segments).where(*where))).mappings().first()
        if segment is None:
            raise not_found("Segment does not exist in this transcript.")
        if body.base_revision != revision:
            raise conflict("The transcript changed since it was read; read it again.", "transcript_changed")
        speakers = await _speaker_ids(conn, transcript_id)
        for field in ("first_speaker_id", "second_speaker_id"):
            if getattr(body, field) not in {None, *speakers}:
                raise invalid_field(field, "speaker does not exist")
        try:
            first, second = split_parts(segment, body.at_word)
        except SegmentSplitError as exc:
            raise invalid_field("at_word", str(exc)) from exc
        first_speaker = body.first_speaker_id or segment["speaker_id"]
        second_speaker = body.second_speaker_id or segment["speaker_id"]
        taken = set((await conn.execute(select(sg.segment_id).where(sg.transcript_id == transcript_id))).scalars())
        await conn.execute(
            update(t.segments)
            .where(sg.transcript_id == transcript_id, sg.position > segment["position"])
            .values(position=sg.position + 1)
        )
        await conn.execute(update(t.segments).where(*where).values(speaker_id=first_speaker, **first))
        await conn.execute(
            insert(t.segments).values(
                transcript_id=transcript_id,
                owner_id=segment["owner_id"],
                segment_id=_free_segment_id(segment_id, taken),
                position=segment["position"] + 1,
                speaker_id=second_speaker,
                **second,
            )
        )
        await recompute_talk(conn, transcript_id, {segment["speaker_id"], first_speaker, second_speaker})
        if {first_speaker, second_speaker} != {segment["speaker_id"]}:
            await mark_speakers_edited(conn, t.transcripts.c.id == transcript_id)
        await bump_revision(conn, transcript_id)
        # Moving speech between speakers changes what the speaker-naming wait counts.
        released = await release_held(conn, transcript_id)
        response = await load_transcript(conn, transcript_id, words=False)
    await resume_chain(ctx, released)
    return response
