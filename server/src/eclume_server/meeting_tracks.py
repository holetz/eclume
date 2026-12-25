"""Meeting tracks: what the call page knows (platform, title, limits and caption turns), sent by a client.

The client names the track and sends the turns in parts, so every call may be resent. Rules in
docs/standards/code/server-nucleo.md `§Meeting tracks`.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator
from sqlalchemy import delete, func, insert, literal, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from eclume_server.agenda_types import refresh_title
from eclume_server.db import tables as t
from eclume_server.fields import LOCKED, builtin_fields, set_value
from eclume_server.input_limits import IN_RANGE
from eclume_server.meeting_matching import (
    TOLERANCE_MS,
    estimate_delay,
    match_recording,
    name_speakers,
    split_points,
)
from eclume_server.meeting_matching import (
    Turn as CaptionTurn,
)
from eclume_server.name_refusals import is_refused
from eclume_server.pagination import iso
from eclume_server.people import normalized
from eclume_server.pipeline import current_revision, mark_recording_changed
from eclume_server.problems import HASH_MISMATCH, conflict, invalid_field, not_found
from eclume_server.speaker_naming import release_if_named

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncConnection

    from eclume_server.meeting_matching import Winner
    from eclume_server.serialize import Row

MAX_PARTS = 200
MAX_TURNS_PER_PART = 1000
MAX_TURNS = 20_000
MAX_TITLE = 300
MAX_NAME = 200
MAX_TEXT = 2000
MAX_CALL_MS = 24 * 3600 * 1000
# Of a longer recording, only this much looks for tracks.
LONGEST_MS = 2 * MAX_CALL_MS
# A split keeps at least this much audio on each side.
MIN_PART_MS = 30_000
# Tracks of one account still waiting for a recording.
MAX_UNMATCHED = 100
# A track with no recording is deleted this long after its last change.
UNMATCHED_RETENTION = timedelta(days=7)
# The label diarization gives a speaker; any other one was written by a person.
DEFAULT_LABEL = re.compile(r"(Locutor|Speaker) \d+")

Offset = Annotated[int, Field(ge=0, le=MAX_CALL_MS)]


class TrackStart(BaseModel):
    """Schema `MeetingTrackStart`."""

    platform: Literal["teams", "meet"]
    title: str | None = Field(default=None, max_length=MAX_TITLE)
    started_at: Annotated[AwareDatetime, IN_RANGE]

    @field_validator("title")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return (value or "").strip() or None


class Turn(BaseModel):
    """Schema `MeetingTurn`."""

    name: str = Field(min_length=1, max_length=MAX_NAME)
    start_ms: Offset
    end_ms: Offset
    text: str = Field(default="", max_length=MAX_TEXT)

    @model_validator(mode="after")
    def _ordered(self) -> Turn:
        if self.end_ms < self.start_ms:
            msg = "end_ms cannot precede start_ms"
            raise ValueError(msg)
        return self


class TrackPart(BaseModel):
    """Schema `MeetingTrackPart`."""

    turns: list[Turn] = Field(max_length=MAX_TURNS_PER_PART)


class TrackComplete(BaseModel):
    """Schema `MeetingTrackComplete`."""

    ended_at: Annotated[AwareDatetime, IN_RANGE]
    parts: int = Field(ge=0, le=MAX_PARTS)


def _closed(row: Row) -> bool:
    return row["ended_at"] is not None


def _track_closed() -> Exception:
    return conflict("The track is closed and this differs from what it holds.", "track_closed")


async def _find(conn: AsyncConnection, owner_id: UUID, track_id: UUID, *, lock: bool = False) -> Row | None:
    tr = t.meeting_tracks.c
    query = select(t.meeting_tracks).where(tr.owner_id == owner_id, tr.id == track_id)
    return (await conn.execute(query.with_for_update() if lock else query)).mappings().first()


async def require_track(conn: AsyncConnection, owner_id: UUID, track_id: UUID, *, lock: bool = False) -> Row:
    """The account's track, or 404."""
    row = await _find(conn, owner_id, track_id, lock=lock)
    if row is None:
        raise not_found("Meeting track does not exist or is not accessible.")
    return row


async def _update(conn: AsyncConnection, owner_id: UUID, track_id: UUID, **values: Any) -> None:  # noqa: ANN401
    tr = t.meeting_tracks.c
    await conn.execute(
        update(t.meeting_tracks)
        .where(tr.owner_id == owner_id, tr.id == track_id)
        .values(**values, updated_at=datetime.now(UTC))
    )


async def put_track(conn: AsyncConnection, owner_id: UUID, track_id: UUID, body: TrackStart) -> bool:
    """Open the track or update the open one; `True` when it was created."""
    values = body.model_dump()
    # The same first call sent twice at once is a resend of the one that opened the track. When that one is gone
    # again (deleted, or it failed), this call opens the track.
    while (row := await _find(conn, owner_id, track_id, lock=True)) is None:
        tr = t.meeting_tracks.c
        new = pg_insert(t.meeting_tracks).values(owner_id=owner_id, id=track_id, **values)
        if (await conn.execute(new.on_conflict_do_nothing().returning(tr.id))).first() is not None:
            waiting = select(func.count()).where(tr.owner_id == owner_id, tr.recording_id.is_(None))
            if (await conn.execute(waiting)).scalar_one() > MAX_UNMATCHED:
                raise conflict(f"At most {MAX_UNMATCHED} tracks may wait for a recording.", "track_limit")
            return True
    if any(row[key] != value for key, value in values.items()):
        if _closed(row):
            raise _track_closed()
        await _update(conn, owner_id, track_id, **values)
    return False


async def put_part(conn: AsyncConnection, owner_id: UUID, track_id: UUID, number: int, body: TrackPart) -> None:
    """Write part `number`, replacing what it held."""
    row = await require_track(conn, owner_id, track_id, lock=True)
    p = t.meeting_track_parts.c
    where = (p.owner_id == owner_id, p.track_id == track_id)
    turns = [turn.model_dump() for turn in body.turns]
    held = (await conn.execute(select(p.turns).where(*where, p.number == number))).scalar_one_or_none()
    if held == turns:
        return
    if _closed(row):
        raise _track_closed()
    others = select(func.coalesce(func.sum(p.turn_count), 0)).where(*where, p.number != number)
    if (await conn.execute(others)).scalar_one() + len(turns) > MAX_TURNS:
        raise conflict(f"A track holds at most {MAX_TURNS} turns.", "track_limit")
    await conn.execute(delete(t.meeting_track_parts).where(*where, p.number == number))
    await conn.execute(
        insert(t.meeting_track_parts).values(
            owner_id=owner_id, track_id=track_id, number=number, turns=turns, turn_count=len(turns)
        )
    )
    await _update(conn, owner_id, track_id)


async def part_numbers(conn: AsyncConnection, owner_id: UUID, track_id: UUID) -> tuple[list[int], int]:
    """The parts received, in order, and how many turns they hold."""
    p = t.meeting_track_parts.c
    rows = (
        await conn.execute(
            select(p.number, p.turn_count).where(p.owner_id == owner_id, p.track_id == track_id).order_by(p.number)
        )
    ).all()
    return [row.number for row in rows], sum(row.turn_count for row in rows)


async def complete(conn: AsyncConnection, owner_id: UUID, track_id: UUID, body: TrackComplete) -> bool:
    """Close the track; `True` when this call closed it (a resend of the same values does not)."""
    row = await require_track(conn, owner_id, track_id, lock=True)
    if _closed(row):
        if (row["ended_at"], row["declared_parts"]) != (body.ended_at, body.parts):
            raise _track_closed()
        return False
    length = body.ended_at - row["started_at"]
    if not timedelta(0) <= length <= timedelta(milliseconds=MAX_CALL_MS):
        raise invalid_field("ended_at", "must be at or after started_at and at most 24 h later")
    received, _ = await part_numbers(conn, owner_id, track_id)
    if received != list(range(1, body.parts + 1)):
        missing = sorted(set(range(1, body.parts + 1)) - set(received))
        detail = f"Missing parts: {missing[:20]}." if missing else f"More parts were received than {body.parts}."
        raise conflict(detail, "parts_missing")
    await _update(conn, owner_id, track_id, ended_at=body.ended_at, declared_parts=body.parts)
    return True


async def delete_track(conn: AsyncConnection, owner_id: UUID, track_id: UUID) -> None:
    """Delete the track and its parts, or 404."""
    await require_track(conn, owner_id, track_id, lock=True)
    tr = t.meeting_tracks.c
    await conn.execute(delete(t.meeting_tracks).where(tr.owner_id == owner_id, tr.id == track_id))


async def track_json(conn: AsyncConnection, row: Row, *, split_at_ms: int | None = None) -> dict[str, Any]:
    """Schema `MeetingTrack`."""
    parts, turn_count = await part_numbers(conn, row["owner_id"], row["id"])
    return {
        "id": str(row["id"]),
        "platform": row["platform"],
        "title": row["title"],
        "started_at": iso(row["started_at"]),
        "ended_at": iso(row["ended_at"]),
        "state": "closed" if _closed(row) else "open",
        "parts": parts,
        "turn_count": turn_count,
        "recording_id": None if row["recording_id"] is None else str(row["recording_id"]),
        "title_applied": row["title_applied"],
        "speakers": row["speakers"],
        "split_at_ms": split_at_ms,
        "expires_at": None if row["recording_id"] else iso(row["updated_at"] + UNMATCHED_RETENTION),
    }


async def recording_tracks_json(conn: AsyncConnection, owner_id: UUID, recording: Row) -> list[dict[str, Any]]:
    """The recording's tracks, each later one with the point where its call begins."""
    rows = await recording_tracks(conn, owner_id, recording["id"])
    duration = recording["duration_ms"]
    points: list[int | None] = [None] * len(rows)
    if duration is not None:
        spans = [
            (
                (_ms(row["started_at"] - recording["recorded_at"]), _ms(row["ended_at"] - recording["recorded_at"])),
                row["delay_ms"],
            )
            for row in rows
        ]
        points = split_points(spans, duration, MIN_PART_MS)
    return [await track_json(conn, row, split_at_ms=point) for row, point in zip(rows, points, strict=True)]


async def recording_tracks(conn: AsyncConnection, owner_id: UUID, recording_id: UUID) -> list[Row]:
    """The tracks matched to the recording, in order of start."""
    tr = t.meeting_tracks.c
    query = (
        select(t.meeting_tracks)
        .where(tr.owner_id == owner_id, tr.recording_id == recording_id)
        .order_by(tr.started_at, tr.id)
    )
    return list((await conn.execute(query)).mappings().all())


async def purge_unmatched(conn: AsyncConnection, now: datetime) -> int:
    """Delete the tracks that found no recording within `UNMATCHED_RETENTION`."""
    tr = t.meeting_tracks.c
    result = await conn.execute(
        delete(t.meeting_tracks).where(tr.recording_id.is_(None), tr.updated_at < now - UNMATCHED_RETENTION)
    )
    return result.rowcount


# --- matching and use ---------------------------------------------------------------------------------


def _ms(delta: timedelta) -> int:
    return delta // timedelta(milliseconds=1)


async def lock_recording_account(conn: AsyncConnection, recording_id: UUID) -> None:
    """`lock_account` of the recording's owner, when it still exists (the worker knows only the recording)."""
    query = select(t.recordings.c.owner_id).where(t.recordings.c.id == recording_id)
    if (owner_id := (await conn.execute(query)).scalar_one_or_none()) is not None:
        await lock_account(conn, owner_id)


async def lock_account(conn: AsyncConnection, owner_id: UUID) -> None:
    """Serialize, until the commit, everything that matches the account's tracks and recordings.

    Without it, a track closed while its recording is being written would miss it, and the reverse.
    Taken before any row lock of the transaction.
    """
    await conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('meeting_tracks:' || :owner, 0))"), {"owner": str(owner_id)}
    )


async def _match(conn: AsyncConnection, owner_id: UUID, track: Row) -> UUID | None:
    """The recording of the track's call.

    A date that is the upload time says nothing about the call, and an upload that failed its hash check is not
    the audio of one: the client sends it again.
    """
    r = t.recordings.c
    jobs = t.transcription_jobs.c
    error = select(jobs.error_code).where(jobs.recording_id == r.id).order_by(jobs.revision.desc()).limit(1)
    tolerance = timedelta(milliseconds=TOLERANCE_MS)
    longest = timedelta(milliseconds=LONGEST_MS)
    query = select(r.id, r.recorded_at, r.duration_ms).where(
        r.owner_id == owner_id,
        r.recorded_at_source != "upload",
        r.duration_ms.is_not(None),
        error.scalar_subquery().is_distinct_from(HASH_MISMATCH),
        # Summed by Postgres, whose dates go further than Python's.
        r.recorded_at <= literal(track["ended_at"]) + tolerance,
        r.recorded_at >= literal(track["started_at"]) - longest,
    )
    origin = track["started_at"]
    spans = {
        row.id: (_ms(row.recorded_at - origin), _ms(row.recorded_at - origin) + row.duration_ms)
        for row in await conn.execute(query)
    }
    return match_recording((0, _ms(track["ended_at"] - origin)), spans)


_UNMATCHED = {"title_applied": False, "applied_revision": None, "speakers": [], "delay_ms": 0}


async def release_tracks(conn: AsyncConnection, owner_id: UUID, recording_id: UUID) -> None:
    """Take the tracks off a recording about to be replaced by its parts."""
    tr = t.meeting_tracks.c
    await conn.execute(
        update(t.meeting_tracks)
        .where(tr.owner_id == owner_id, tr.recording_id == recording_id)
        .values(recording_id=None, updated_at=datetime.now(UTC), **_UNMATCHED)
    )


async def rematch(conn: AsyncConnection, owner_id: UUID, start: datetime, end: datetime) -> list[UUID]:
    """Match again the closed tracks around `[start, end]`; return the recordings that have one."""
    tr = t.meeting_tracks.c
    tolerance = timedelta(milliseconds=TOLERANCE_MS)
    query = select(t.meeting_tracks).where(
        tr.owner_id == owner_id,
        tr.ended_at.is_not(None),
        tr.started_at <= literal(end) + tolerance,
        tr.ended_at >= literal(start) - tolerance,
    )
    matched: dict[UUID, None] = {}
    for track in (await conn.execute(query.order_by(tr.started_at, tr.id))).mappings().all():
        recording_id = await _match(conn, owner_id, track)
        if recording_id != track["recording_id"]:
            await _update(conn, owner_id, track["id"], recording_id=recording_id, **_UNMATCHED)
        if recording_id is not None:
            matched[recording_id] = None
    return list(matched)


async def title_origin(conn: AsyncConnection, recording_id: UUID, field_id: UUID) -> str | None:
    """Where the recording's title came from, or `None` when it has no value."""
    fv = t.field_values.c
    query = select(fv.origin).where(fv.recording_id == recording_id, fv.field_id == field_id)
    return (await conn.execute(query)).scalar_one_or_none()


async def _apply_title(conn: AsyncConnection, owner_id: UUID, recording: Row, tracks: list[Row]) -> bool:
    """Give an automatic title the meeting's one, from the track that shares most with the recording."""
    titled = [track for track in tracks if track["title"]]
    if not titled:
        return False
    start, length = recording["recorded_at"], recording["duration_ms"]
    chosen = max(
        titled, key=lambda tr: min(length, _ms(tr["ended_at"] - start)) - max(0, _ms(tr["started_at"] - start))
    )
    field = (await builtin_fields(conn, owner_id)).get("title")
    if field is None or await title_origin(conn, recording["id"], field["id"]) in LOCKED:
        return False
    if not chosen["title_applied"]:
        await set_value(conn, recording["id"], field, chosen["title"], "auto")
        await _update(conn, owner_id, chosen["id"], title_applied=True)
        await refresh_title(conn, recording["id"])
        return True
    return False


async def _turns(conn: AsyncConnection, owner_id: UUID, track: Row, recorded_at: datetime) -> list[CaptionTurn]:
    p = t.meeting_track_parts.c
    query = select(p.turns).where(p.owner_id == owner_id, p.track_id == track["id"]).order_by(p.number)
    base = _ms(track["started_at"] - recorded_at)
    return [
        CaptionTurn(" ".join(turn["name"].split()), base + turn["start_ms"], base + turn["end_ms"])
        for part in (await conn.execute(query)).scalars()
        for turn in part
        if turn["name"].strip() and turn["end_ms"] > turn["start_ms"]
    ]


async def people_named(conn: AsyncConnection, owner_id: UUID, name: str) -> list[Row]:
    """The account's people whose name is this one, ignoring case, accents and spacing."""
    p = t.people.c
    collapsed = func.regexp_replace(func.btrim(p.name), r"\s+", " ", "g")
    query = select(p.id, p.name).where(p.owner_id == owner_id, normalized(collapsed) == normalized(name)).limit(5)
    return list((await conn.execute(query)).mappings().all())


@dataclass(frozen=True)
class _Heard:
    """What one track says about the speech of one transcription revision."""

    revision: int
    # The transcript's own revision, which goes up with each edit.
    edits: int
    delay: int
    winners: dict[str, Winner]


async def ready_transcript(conn: AsyncConnection, recording_id: UUID) -> tuple[UUID | None, int]:
    """The transcript of the current revision, when its transcription succeeded, and that revision."""
    revision = await current_revision(conn, recording_id)
    jobs = t.transcription_jobs.c
    state = await conn.execute(select(jobs.state).where(jobs.recording_id == recording_id, jobs.revision == revision))
    if state.scalar_one_or_none() != "succeeded":
        return None, revision
    query = select(t.transcripts.c.id).where(t.transcripts.c.recording_id == recording_id)
    return (await conn.execute(query)).scalar_one_or_none(), revision


async def _edits(conn: AsyncConnection, transcript_id: UUID) -> int:
    query = select(t.transcripts.c.revision).where(t.transcripts.c.id == transcript_id)
    return (await conn.execute(query)).scalar_one()


async def _hear(conn: AsyncConnection, recording: Row, track: Row, transcript: tuple[UUID, int]) -> _Heard:
    """Match the captions against the speech: the slow part, seconds for the largest track and transcript."""
    transcript_id, revision = transcript
    # Before the segments: an edit between the two reads makes this one old, never the other way.
    edits = await _edits(conn, transcript_id)
    turns = await _turns(conn, recording["owner_id"], track, recording["recorded_at"])
    s = t.segments.c
    speech: dict[str, list[tuple[int, int]]] = {}
    for row in await conn.execute(select(s.speaker_id, s.start_ms, s.end_ms).where(s.transcript_id == transcript_id)):
        speech.setdefault(row.speaker_id, []).append((row.start_ms, row.end_ms))
    window = (
        _ms(track["started_at"] - recording["recorded_at"]),
        _ms(track["ended_at"] - recording["recorded_at"]),
    )
    delay = await asyncio.to_thread(estimate_delay, turns, speech)
    winners = await asyncio.to_thread(name_speakers, turns, speech, window, delay)
    return _Heard(revision, edits, delay, winners)


async def _hear_tracks(conn: AsyncConnection, owner_id: UUID, recording_id: UUID) -> dict[UUID, _Heard]:
    """`_hear` each track still to be applied, by track id, before the recording is locked.

    So a person's edit does not wait for the matching. Nothing here decides what is written:
    `apply_tracks` reads that again once it holds the lock.
    """
    query = select(t.recordings).where(t.recordings.c.owner_id == owner_id, t.recordings.c.id == recording_id)
    recording = (await conn.execute(query)).mappings().first()
    if recording is None or recording["duration_ms"] is None:
        return {}
    transcript_id, revision = await ready_transcript(conn, recording_id)
    if transcript_id is None:
        return {}
    return {
        track["id"]: await _hear(conn, recording, track, (transcript_id, revision))
        for track in await recording_tracks(conn, owner_id, recording_id)
        if track["applied_revision"] != revision
    }


async def _apply_names(conn: AsyncConnection, recording: Row, track: Row, transcript_id: UUID, heard: _Heard) -> bool:
    """Name the transcript's unnamed speakers from what was heard; `True` when one was linked."""
    owner_id, delay, winners = recording["owner_id"], heard.delay, heard.winners
    speakers = (
        (await conn.execute(select(t.speakers).where(t.speakers.c.transcript_id == transcript_id))).mappings().all()
    )
    # A name that won two speakers is two voices (a room, say): it is linked to neither.
    won: dict[str, int] = {}
    for winner in winners.values():
        won[winner.name] = won.get(winner.name, 0) + 1
    linked = {row["person_id"] for row in speakers if row["person_id"] is not None}
    # Once a person edited who speaks here, the track only suggests: it writes neither person nor label.
    edited = recording["speakers_edited"]
    report, changed = [], False
    for row in sorted(speakers, key=lambda sp: sp["position"]):
        winner = winners.get(row["speaker_id"])
        if winner is None or row["person_id"] is not None or not DEFAULT_LABEL.fullmatch(row["label"]):
            continue
        # A name the person refused here is neither linked nor suggested again.
        if is_refused(recording, winner.name):
            continue
        people = await people_named(conn, owner_id, winner.name)
        person = (
            people[0]
            if not edited and len(people) == 1 and won[winner.name] == 1 and people[0]["id"] not in linked
            else None
        )
        if person is not None:
            linked.add(person["id"])
            sp = t.speakers.c
            # An automatic link (`auto_score`): it never feeds a voiceprint until a person confirms it.
            await conn.execute(
                update(t.speakers)
                .where(sp.transcript_id == transcript_id, sp.speaker_id == row["speaker_id"])
                .values(person_id=person["id"], label=person["name"], auto_score=winner.share, meeting_name=winner.name)
            )
            changed = True
        report.append(
            {
                "speaker_id": row["speaker_id"],
                "name": winner.name,
                "outcome": "linked" if person is not None else "suggested",
                "person_id": None if person is None else str(person["id"]),
                "candidate_ids": [] if person is not None else [str(p["id"]) for p in people],
                "share": winner.share,
            }
        )
    await _update(conn, owner_id, track["id"], applied_revision=heard.revision, speakers=report, delay_ms=delay)
    return changed


async def apply_tracks(conn: AsyncConnection, owner_id: UUID, recording_id: UUID, heard: dict[UUID, _Heard]) -> bool:
    """Use the recording's tracks: the title and, once per transcription revision, the speaker names.

    `True` when a speaker was linked. The recording row is locked first (`FOR NO KEY UPDATE`: it excludes
    edits and other applies, not the key-share of rows that reference it): everything decided here is read
    after it, so a person's edit is either seen or waits for this transaction.
    """
    query = select(t.recordings).where(t.recordings.c.owner_id == owner_id, t.recordings.c.id == recording_id)
    recording = (await conn.execute(query.with_for_update(key_share=True))).mappings().first()
    tracks = await recording_tracks(conn, owner_id, recording_id)
    if recording is None or not tracks or recording["duration_ms"] is None:
        return False
    changed = await _apply_title(conn, owner_id, recording, tracks)
    transcript_id, revision = await ready_transcript(conn, recording_id)
    linked = False
    if transcript_id is not None:
        edits = await _edits(conn, transcript_id)
        for track in tracks:
            if track["applied_revision"] == revision:
                continue
            of_track = heard.get(track["id"])
            # Compared before the lock: an edit may have moved the speech to other speakers meanwhile.
            if of_track is None or (of_track.revision, of_track.edits) != (revision, edits):
                of_track = await _hear(conn, recording, track, (transcript_id, revision))
            linked |= await _apply_names(conn, recording, track, transcript_id, of_track)
    if changed or linked:
        await mark_recording_changed(conn, recording_id)
    return linked


async def _publish_names(conn: AsyncConnection, recording_id: UUID) -> int | None:
    """Show the names just linked to `?since=` clients; the revision of the chain they released, if one waited."""
    transcripts = t.transcripts.c
    await conn.execute(
        update(t.transcripts)
        .where(transcripts.recording_id == recording_id)
        .values(revision=transcripts.revision + 1, updated_at=datetime.now(UTC))
    )
    return await release_if_named(conn, recording_id)


async def settle(
    conn: AsyncConnection, owner_id: UUID, *periods: tuple[datetime, datetime], writing: UUID | None = None
) -> list[tuple[UUID, int]]:
    """Match and use the tracks around the periods; return `(recording_id, revision)` of the released chains.

    A track of a period may name the speakers of any recording near it, so every caller puts the released chains
    in the queue after the commit (`queue.resume_chains`). `writing` is the recording whose transcript this
    transaction writes: its revision and its chain are the caller's.
    """
    await lock_account(conn, owner_id)
    # Ascending, the order every transaction that locks several recordings follows.
    matched = sorted({match for period in periods for match in await rematch(conn, owner_id, *period)})
    heard = [(recording_id, await _hear_tracks(conn, owner_id, recording_id)) for recording_id in matched]
    released = []
    for recording_id, of_recording in heard:
        linked = await apply_tracks(conn, owner_id, recording_id, of_recording)
        if not linked or recording_id == writing:
            continue
        revision = await _publish_names(conn, recording_id)
        if revision is not None:
            released.append((recording_id, revision))
    return released


async def recording_period(
    conn: AsyncConnection, owner_id: UUID, recording_id: UUID
) -> list[tuple[datetime, datetime]]:
    """When the recording happened, for `settle`; empty while it has no duration."""
    r = t.recordings.c
    query = select(r.recorded_at, r.duration_ms).where(r.owner_id == owner_id, r.id == recording_id)
    row = (await conn.execute(query)).first()
    if row is None or row.duration_ms is None:
        return []
    # The duration is what the client says: the end stops at the last date there is.
    length = min(row.duration_ms, LONGEST_MS, _ms(datetime.max.replace(tzinfo=UTC) - row.recorded_at))
    return [(row.recorded_at, row.recorded_at + timedelta(milliseconds=length))]


async def settle_recording(conn: AsyncConnection, owner_id: UUID, recording_id: UUID) -> list[tuple[UUID, int]]:
    """`settle` around a recording this transaction writes, once it has a date and a duration."""
    return await settle(conn, owner_id, *await recording_period(conn, owner_id, recording_id), writing=recording_id)


async def use_closed_track(conn: AsyncConnection, owner_id: UUID, track_id: UUID) -> list[tuple[UUID, int]]:
    """`settle` around the just-closed track."""
    track = await require_track(conn, owner_id, track_id)
    return await settle(conn, owner_id, (track["started_at"], track["ended_at"]))
