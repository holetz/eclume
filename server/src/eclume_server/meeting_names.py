"""What the meeting says about a recording, and what a person decides about the names it gave.

Rules in docs/standards/code/server-nucleo.md `§Meeting tracks`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, update

from eclume_server.db import tables as t
from eclume_server.db.violations import refusing
from eclume_server.fields import builtin_fields
from eclume_server.meeting_tracks import (
    DEFAULT_LABEL,
    people_named,
    ready_transcript,
    recording_tracks,
    title_origin,
)
from eclume_server.name_refusals import is_refused, name_key, refuse_name
from eclume_server.problems import conflict, invalid_field, not_found

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncConnection

    from eclume_server.serialize import Row


@dataclass(frozen=True)
class _Open:
    """The suggestions still open, and the transcript and speakers they are about."""

    transcript_id: UUID | None
    speakers: dict[str, Row]
    names: dict[tuple[str, str], str]


async def _open_suggestions(conn: AsyncConnection, recording: Row, tracks: list[Row]) -> _Open:
    transcript_id, revision = await ready_transcript(conn, recording["id"])
    if transcript_id is None:
        return _Open(None, {}, {})
    sp = t.speakers.c
    rows = (await conn.execute(select(t.speakers).where(sp.transcript_id == transcript_id))).mappings().all()
    speakers = {row["speaker_id"]: row for row in rows}
    names: dict[tuple[str, str], str] = {}
    for track in tracks:
        if track["applied_revision"] != revision:
            continue
        for entry in track["speakers"]:
            speaker = speakers.get(entry["speaker_id"])
            # Only a speaker nobody named: whatever a person did to it ends the suggestion.
            if speaker is None or speaker["person_id"] is not None or not DEFAULT_LABEL.fullmatch(speaker["label"]):
                continue
            if not is_refused(recording, entry["name"]):
                names.setdefault((entry["speaker_id"], name_key(entry["name"])), entry["name"])
    return _Open(transcript_id, speakers, names)


async def meeting_json(conn: AsyncConnection, owner_id: UUID, recording: Row) -> dict[str, Any]:
    """`title_from_meeting` and `names` of Schema `MeetingTrackList`."""
    tracks = await recording_tracks(conn, owner_id, recording["id"])
    field = (await builtin_fields(conn, owner_id)).get("title")
    from_meeting = any(track["title_applied"] and track["title"] == recording["title"] for track in tracks)
    if from_meeting and field is not None:
        # A title a person wrote or accepted is theirs, even with the same words.
        from_meeting = await title_origin(conn, recording["id"], field["id"]) == "auto"
    opened = await _open_suggestions(conn, recording, tracks)
    order = {speaker_id: row["position"] for speaker_id, row in opened.speakers.items()}
    names = []
    for (speaker_id, _), name in sorted(opened.names.items(), key=lambda item: (order[item[0][0]], item[0][1])):
        people = await people_named(conn, owner_id, name)
        names.append(
            {
                "speaker_id": speaker_id,
                "name": name,
                "people": [{"id": str(person["id"]), "name": person["name"]} for person in people],
            }
        )
    return {"title_from_meeting": from_meeting, "names": names}


def _gone() -> Exception:
    return conflict("The suggestion is no longer open; read the recording again.", "suggestion_gone")


async def lock_recording(conn: AsyncConnection, owner_id: UUID, recording_id: UUID) -> Row:
    """The account's recording, locked as every edit and track apply locks it, or 404."""
    r = t.recordings.c
    query = select(t.recordings).where(r.owner_id == owner_id, r.id == recording_id)
    row = (await conn.execute(query.with_for_update(key_share=True))).mappings().first()
    if row is None:
        raise not_found("Recording does not exist or is not accessible.")
    return row


@dataclass(frozen=True)
class Accepted:
    """The speaker an accept wrote: what the route does next."""

    transcript_id: UUID
    person_id: UUID | None


async def accept_name(  # noqa: PLR0913, PLR0917
    conn: AsyncConnection, owner_id: UUID, recording: Row, speaker_id: str, name: str, person_id: UUID | None
) -> Accepted | None:
    """Give the speaker the suggested name, or `None` when an earlier send of this accept already did.

    The caller holds the recording's lock.
    """
    opened = await _open_suggestions(conn, recording, await recording_tracks(conn, owner_id, recording["id"]))
    suggested = opened.names.get((speaker_id, name_key(name)))
    if suggested is None:
        speaker = opened.speakers.get(speaker_id)
        ours = speaker is not None and speaker["meeting_name"] is not None and speaker["person_id"] == person_id
        same = ours and name_key(speaker["meeting_name"]) == name_key(name)
        if same and (person_id is not None or name_key(speaker["label"]) == name_key(name)):
            return None
        raise _gone()
    people = {person["id"]: person["name"] for person in await people_named(conn, owner_id, suggested)}
    nobody = invalid_field("person_id", "person does not have the suggested name")
    if person_id is None:
        if people:
            raise _gone()
        label = suggested
    else:
        if person_id not in people:
            raise nobody
        label = people[person_id]
    sp = t.speakers.c
    with refusing("speakers_person_fk", nobody):  # deleted since it was read
        await conn.execute(
            update(t.speakers)
            .where(sp.transcript_id == opened.transcript_id, sp.speaker_id == speaker_id)
            .values(person_id=person_id, label=label, auto_score=None, meeting_name=suggested)
        )
    return Accepted(opened.transcript_id, person_id)


async def refuse(conn: AsyncConnection, owner_id: UUID, recording: Row, speaker_id: str, name: str) -> None:
    """Refuse the suggestion; sending it again changes nothing. The caller holds the recording's lock."""
    if is_refused(recording, name):
        return
    opened = await _open_suggestions(conn, recording, await recording_tracks(conn, owner_id, recording["id"]))
    suggested = opened.names.get((speaker_id, name_key(name)))
    if suggested is None:
        raise _gone()
    await refuse_name(conn, recording["id"], suggested)
