"""Meeting tracks: what the call page knows (platform, title, limits and caption turns), sent by a client.

The client names the track and sends the turns in parts, so every call may be resent. Rules in
docs/standards/code/server-nucleo.md `§Meeting tracks`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator
from sqlalchemy import delete, func, insert, select, update

from eclume_server.db import tables as t
from eclume_server.pagination import iso
from eclume_server.problems import conflict, invalid_field, not_found

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncConnection

    from eclume_server.serialize import Row

MAX_PARTS = 200
MAX_TURNS_PER_PART = 1000
MAX_TURNS = 20_000
MAX_TITLE = 300
MAX_NAME = 200
MAX_TEXT = 2000
MAX_CALL_MS = 24 * 3600 * 1000
# Tracks of one account still waiting for a recording.
MAX_UNMATCHED = 100
# A track with no recording is deleted this long after its last change.
UNMATCHED_RETENTION = timedelta(days=7)

Offset = Annotated[int, Field(ge=0, le=MAX_CALL_MS)]


class TrackStart(BaseModel):
    """Schema `MeetingTrackStart`."""

    platform: Literal["teams", "meet"]
    title: str | None = Field(default=None, max_length=MAX_TITLE)
    started_at: AwareDatetime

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

    ended_at: AwareDatetime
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
    row = await _find(conn, owner_id, track_id, lock=True)
    if row is None:
        tr = t.meeting_tracks.c
        waiting = select(func.count()).where(tr.owner_id == owner_id, tr.recording_id.is_(None))
        if (await conn.execute(waiting)).scalar_one() >= MAX_UNMATCHED:
            raise conflict(f"At most {MAX_UNMATCHED} tracks may wait for a recording.", "track_limit")
        await conn.execute(insert(t.meeting_tracks).values(owner_id=owner_id, id=track_id, **values))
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
