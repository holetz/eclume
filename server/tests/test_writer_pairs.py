"""The writers of docs/standards/code/server-nucleo.md `§Meeting tracks`, two by two: no pair may deadlock.

Each one is held after the first of its statements that makes the other wait, on real Postgres (holetz/eclume#809).
A new writer of a recording, or of what hangs from it, goes into `_writers`; so does one that locks another row of the
account and then wants its user row.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine

from eclume_server import (
    accounts,
    agenda_types,
    agent_sessions,
    audio_retention,
    devices,
    fields,
    operations,
    recordings,
    splits,
    summaries,
    summary_chat,
    transcripts,
    upload_completion,
    worker,
)
from eclume_server.accounts import purge_user
from eclume_server.agents.base import Completion
from eclume_server.agents.chat import ChatResult
from eclume_server.auth import Principal
from eclume_server.context import AppContext
from eclume_server.db import tables as t
from eclume_server.db.session import system_tx, user_tx
from eclume_server.meeting_tracks import TrackComplete, TrackPart, TrackStart
from eclume_server.pipeline import lock_account, lock_recording_rows
from eclume_server.routes import admin as admin_routes
from eclume_server.routes import agenda_types as type_routes
from eclume_server.routes import collections, markers, meeting_tracks, people, speaker_naming, tags, voice
from eclume_server.routes import devices as device_routes
from eclume_server.routes import fields as field_routes
from eclume_server.routes import recordings as recording_routes
from eclume_server.routes import summaries as summary_routes
from eclume_server.routes import transcripts as transcript_routes
from eclume_server_testing.api import audio_bytes, upload_file
from eclume_server_testing.fakes import (
    DEFAULT_VOICES,
    EMBEDDING_MODEL,
    ENGINE_INFO,
    FakeAgents,
    raw_transcript,
    run_cpu,
    run_gpu,
)
from eclume_server_testing.harness import run, store_last
from eclume_server_testing.tracks import RECORDED_AT, captions, execute_sql, send_track, track_url, transcribed_call
from eclume_server_testing.writer_pairs import Writer, deadlocks, install, watching

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

CALL_MS = 166_000
VOICES_KEY = "voices"


def _at(seconds: float) -> datetime:
    return datetime.fromisoformat(RECORDED_AT) + timedelta(seconds=seconds)


@dataclass
class Scene:
    """One account where every writer has something to write, most of it in the same two recordings."""

    owner: UUID
    # Two transcribed recordings with a track each, waiting for names, and one whose transcript is arriving.
    low: UUID
    high: UUID
    arriving: UUID
    # Far from the others in time, transcribed with the voices and asked for again.
    again: UUID
    transcript: UUID
    ids: dict[str, UUID]
    version: int
    asked_again: int
    split_parts: list[Path]
    # Not used yet.
    pairing_code: str
    reset_link: str


def _scene(  # noqa: PLR0915 — one thing after another, for each writer to write
    account: Account, api: Api, admin: Api, services: Services, folder: Path
) -> Scene:
    provider = {
        "name": "p",
        "kind": "claude-cli",
        "model": "m",
        "used_for": ["summaries", "fields", "agenda_detection"],
    }
    assert admin.post("/api/v1/admin/agent-providers", json=provider).status_code == 201
    voices = {"voice_identification": {"enabled": True}}
    assert admin.patch("/api/v1/admin/settings", json=voices).status_code == 200

    def new(path: str, **body: Any) -> UUID:  # noqa: ANN401
        response = api.post(f"/api/v1/{path}", json=body)
        assert response.status_code in {200, 201}, response.text
        return UUID(response.json()["id"])

    def upload(at: int, seed: str) -> UUID:
        body = {"recorded_at": _at(at).isoformat(), "source": "desktop", "duration_ms": CALL_MS}
        return UUID(upload_file(api, audio_bytes(300, seed), **body)["id"])

    names = captions(api, services, {"S1": "Alex Example", "S2": "Sam Sample"})
    turns = [turn for turn in names if turn["name"] == "Alex Example"]
    again = UUID(transcribed_call(api, services, seed="again", recorded_at=_at(-864_000).isoformat())["id"])
    assert api.patch("/api/v1/me/speaker-naming", json={"required": True}).status_code == 200
    low, high = sorted((upload(0, "a"), upload(500, "b")))
    # Higher than both: its ingest holds it and then wants the others.
    arriving = upload(250, "c")
    tries = 0
    while arriving < high:
        api.delete(f"/api/v1/recordings/{arriving}")
        tries += 1
        arriving = upload(250, f"c{tries}")
    for _ in range(2):  # one at a time per account, so the third one stays in the queue
        run_gpu(services.settings)
        run_cpu(services.settings)
    # In the table and its indexes the higher id comes first: an update that locks as it reads takes it first.
    for recording, at in ((high, 0), (low, 500)):
        sql = "UPDATE recordings SET recorded_at = :at, created_at = :at WHERE id = :id"
        execute_sql(services, sql, at=_at(at), id=recording)
        send_track(api, turns, title="Project weekly", at=at)
    # Already applied to `low`, with a name nobody accepted or refused yet.
    named = UUID(send_track(api, [turn for turn in names if turn not in turns], title=None, at=500).rsplit("/", 1)[1])
    ids = {
        "alex": new("people", name="Alex Example"),
        "person": new("people", name="One"),
        "sam": new("people", name="Sam Sample"),
        "collection": new("collections", name="one"),
        "collection_2": new("collections", name="two"),
        "type": new("agenda-types", name="one", identify="x", summary_instructions="x", default_tags=["given"]),
        "type_2": new("agenda-types", name="two", identify="x", summary_instructions="x"),
        "tag": new("tags", name="one"),
        "tag_2": new("tags", name="two"),
        "field": new("fields", name="Client", kind="text", instructions="x"),
        "chat": new("agent/sessions", title="one"),
        "chat_2": new("agent/sessions", title="two"),
    }
    items = api.get("/api/v1/fields").json()["items"]
    ids |= {f"field_{item['builtin']}": UUID(item["id"]) for item in items if item["builtin"]}
    for recording in (low, high):
        body = {"collection_ids": [str(ids["collection"])], "agenda_type_id": str(ids["type"]), "tags": ["one"]}
        assert api.patch(f"/api/v1/recordings/{recording}", json=body).status_code == 200
        client = f"/api/v1/recordings/{recording}/fields/{ids['field']}"
        assert api.put(client, json={"value": "x"}).status_code == 200
        execute_sql(
            services,
            "UPDATE speakers SET person_id = :person WHERE speaker_id = 'S3' "
            "AND transcript_id = (SELECT id FROM transcripts WHERE recording_id = :id)",
            person=ids["person"],
            id=recording,
        )
        # The tracks still have their title and names to give, as after a new transcription.
        execute_sql(
            services,
            "UPDATE meeting_tracks SET title_applied = false, applied_revision = NULL "
            "WHERE recording_id = :id AND id <> :named",
            id=recording,
            named=named,
        )
    transcript = UUID(api.get(f"/api/v1/recordings/{low}").json()["transcript_id"])
    # Linked only now: a voice already known would name the speakers of the other recordings.
    spoken = api.get(f"/api/v1/recordings/{again}").json()["transcript_id"]
    linked = api.patch(f"/api/v1/transcripts/{spoken}/speakers/S2", json={"person_id": str(ids["person"])})
    assert linked.status_code == 200, linked.text
    asked = api.post(f"/api/v1/recordings/{again}/retranscribe", json={})
    assert asked.status_code in {200, 202}, asked.text
    marker = {"client_id": str(uuid4()), "at_ms": 1000, "note": "x"}
    marked = api.post(f"/api/v1/recordings/{low}/markers", json={"markers": [marker]}).json()
    ids["marker"] = UUID(marked["items"][0]["id"])
    edited = api.put(f"/api/v1/recordings/{low}/summary", json={"content_md": "x", "base_version": 0})
    ids["edited"] = UUID(edited.json()["id"])
    ids["track"] = UUID(track_url().rsplit("/", 1)[1])
    api.put(
        f"/api/v1/meeting-tracks/{ids['track']}",
        json={"platform": "teams", "title": None, "started_at": _at(150).isoformat()},
    )
    api.put(f"/api/v1/meeting-tracks/{ids['track']}/parts/1", json={"turns": turns[:1]})
    data = audio_bytes(300, "d")
    declared = {
        "filename": "d.ogg",
        "content_type": "audio/ogg",
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "recorded_at": _at(450).isoformat(),
        "duration_ms": CALL_MS,
        "source": "desktop",
        "tags": ["of the upload"],
        "agenda_type_id": str(ids["type"]),
    }
    ids["upload"] = UUID(api.post("/api/v1/uploads", json=declared).json()["id"])
    split_parts = [folder / "1.ogg", folder / "2.ogg"]
    for part in split_parts:
        part.write_bytes(part.name.encode())

    revisions: list[int] = []

    async def rest(conn: Any) -> None:  # noqa: ANN401
        queued = text("SELECT id FROM summaries WHERE transcript_id = :id AND status = 'queued'")
        ids["summary"] = (await conn.execute(queued, {"id": transcript})).scalar_one()
        # The voice of the person linked above, and a suggestion of the same person for another speaker.
        kept = await conn.execute(
            text(
                "INSERT INTO voice_samples (transcript_id, speaker_id, owner_id, person_id, model, embedding, talk_ms) "
                "SELECT e.transcript_id, e.speaker_id, e.owner_id, s.person_id, e.model, e.embedding, s.talk_ms "
                "FROM speaker_embeddings e JOIN speakers s USING (transcript_id, speaker_id) "
                "JOIN transcripts t ON t.id = e.transcript_id "
                "WHERE t.recording_id IN (:low, :high) AND s.person_id = :person"
            ),
            {"low": low, "high": high, "person": ids["person"]},
        )
        assert kept.rowcount == 2
        suggested = await conn.execute(
            text(
                "INSERT INTO speaker_suggestions (transcript_id, speaker_id, owner_id, person_id, score) "
                "SELECT id, 'S1', owner_id, :person, 0.6 FROM transcripts WHERE recording_id IN (:low, :high, :again)"
            ),
            {"low": low, "high": high, "again": again, "person": ids["person"]},
        )
        assert suggested.rowcount == 3
        # What the nightly crons remove: a session, an upload and a track of this account, and the audio of `low`.
        await conn.execute(
            text(
                "INSERT INTO sessions (token_hash, csrf_token, user_id, expires_at) "
                "VALUES ('expired of ' || :id, 'x', CAST(:id AS uuid), now() - interval '3 days')"
            ),
            {"id": str(account.user_id)},
        )
        for sql, row in (
            ("UPDATE uploads SET created_at = now() - interval '40 days' WHERE recording_id = :id", again),
            ("UPDATE meeting_tracks SET updated_at = now() - interval '8 days' WHERE id = :id", ids["track"]),
            ("UPDATE users SET audio_retention_days = 1 WHERE id = :id", account.user_id),
        ):
            assert (await conn.execute(text(sql), {"id": row})).rowcount == 1
        # What the hourly one removes.
        await conn.execute(
            text(
                "INSERT INTO pairing_codes (user_id, code_hmac, expires_at) "
                "VALUES (:id, gen_random_uuid()::text, now() - interval '2 days')"
            ),
            {"id": account.user_id},
        )
        # What automatic work may still replace, and the mode where it registers tags.
        await conn.execute(
            text("UPDATE users SET tag_mode = 'auto', tag_new_limit = 3 WHERE id = :id"), {"id": account.user_id}
        )
        await conn.execute(text("UPDATE field_values SET origin = 'auto' WHERE recording_id = :low"), {"low": low})
        await conn.execute(text("UPDATE recordings SET agenda_type_origin = 'auto' WHERE id = :low"), {"low": low})
        values = {
            "owner": account.user_id,
            "low": low,
            "high": high,
            "transcript": transcript,
            "parts": [uuid4(), uuid4()],
        }
        ids["split"] = (
            await conn.execute(
                text(
                    "INSERT INTO recording_splits (owner_id, recording_id, at_ms, discard_after, part_ids, state) "
                    "VALUES (:owner, :high, 60000, false, :parts, 'running') RETURNING id"
                ),
                values,
            )
        ).scalar_one()
        asked = text("SELECT revision FROM transcription_jobs WHERE recording_id = :id AND state = 'queued'")
        revisions.append((await conn.execute(asked, {"id": again})).scalar_one())
        ids["answer"] = (
            await conn.execute(
                text(
                    "INSERT INTO agent_messages (owner_id, session_id, role, status) "
                    "VALUES (:owner, :chat, 'assistant', 'running') RETURNING id"
                ),
                {"owner": account.user_id, "chat": ids["chat_2"]},
            )
        ).scalar_one()
        ids["reply"] = (
            await conn.execute(
                text(
                    "INSERT INTO summary_chat_messages (owner_id, recording_id, transcript_id, role, content, status, "
                    "created_by, created_at) VALUES (:owner, :low, :transcript, 'assistant', '', 'running', :owner, "
                    "now() - interval '1 hour') RETURNING id"
                ),
                values,
            )
        ).scalar_one()

    run(services.sql(rest))
    # A query that reads the waiting steps as they are stored takes the higher recording first.
    store_last(services, "pipeline_steps", "recording_id", low)
    owner, version = UUID(str(account.user_id)), edited.json()["version"]
    code = api.post("/api/v1/devices/pairing-codes").json()["code"]
    link = admin.post(f"/api/v1/admin/users/{owner}/password-reset").json()["url"].rsplit("#", 1)[1]
    return Scene(owner, low, high, arriving, again, transcript, ids, version, revisions[0], split_parts, code, link)


def _writers(  # noqa: C901, PLR0915 — one small function per writer
    scene: Scene, ctx: AppContext
) -> dict[str, Writer]:
    """Each writer by name; the ones of the worker with its connection role."""
    ids, engine, low, high, transcript = scene.ids, ctx.engine, scene.low, scene.high, scene.transcript
    me = Principal(scene.owner, "session", ("*",))
    asked = SimpleNamespace(base_url="https://testserver/")
    agents = FakeAgents()
    job = {"engine": engine, "settings": ctx.settings, "redis": ctx.queue.pool, "provider_factory": agents}
    job |= {"storage": ctx.storage}

    def as_worker(function: Callable[..., Any], *args: Any, **kwargs: Any) -> Writer:  # noqa: ANN401
        async def go() -> None:
            async with system_tx(engine) as conn:
                await function(conn, *args, **kwargs)

        return go

    def patch(**body: Any) -> Writer:  # noqa: ANN401
        return lambda: recording_routes.update_recording(low, recording_routes.RecordingPatch(**body), me, ctx)

    def put_field(name: str, value: Any) -> Writer:  # noqa: ANN401
        body = field_routes.FieldValuePut(value=value)
        return lambda: field_routes.put_recording_field(low, ids[name], body, me, ctx)

    async def fill_new_tag() -> None:
        agents.replies["fields"] = ['{"titulo": "Filled", "tags": ["one", "found"]}']
        await fields.run_fill_fields(job, low, 1)

    async def ingest_into(recording: UUID, **changes: Any) -> None:  # noqa: ANN401
        result = {"transcript_key": "t", "embeddings_key": None, "engine_info": dict(ENGINE_INFO), "revision": 1}
        async with system_tx(engine) as conn:
            done = await transcripts.ingest(conn, ctx.storage, recording, **result | changes)
        assert done.persisted, done.message

    async def finish_upload() -> None:
        async with user_tx(engine, scene.owner) as conn:
            row = await upload_completion.upload_row(conn, ids["upload"], lock=True)
            await upload_completion._finish(conn, row, row["sha256"], "upload")  # noqa: SLF001

    async def commit_split() -> None:
        async with system_tx(engine) as conn:
            split = (
                (await conn.execute(select(t.recording_splits).where(t.recording_splits.c.id == ids["split"])))
                .mappings()
                .one()
            )
            await splits._commit_parts(conn, split, scene.split_parts)  # noqa: SLF001

    async def save_chat() -> None:
        async with system_tx(engine) as conn:
            m = t.summary_chat_messages
            reply = (await conn.execute(select(m).where(m.c.id == ids["reply"]))).mappings().one()
        base = {**reply, "base_summary_id": ids["edited"]}
        answer = ChatResult(message="x", summary_md="# new", reads=[], completion=Completion(text="x", model="m"))
        await summary_chat._save(engine, base, {"id": None, "name": "p", "kind": "k", "model": "m"}, answer)  # noqa: SLF001

    async def agent_tags() -> None:
        async with user_tx(engine, scene.owner) as conn:
            await operations.edit_tags(conn, scene.owner, low, add=["of the agent"], remove=[])

    async def answer_of_the_agent() -> None:
        m = t.agent_messages
        async with system_tx(engine) as conn:
            answer = (await conn.execute(select(m).where(m.c.id == ids["answer"]))).mappings().one()
        files = [(uuid4(), SimpleNamespace(name="a.txt", media_type="text/plain", data=b"x"))]
        result = SimpleNamespace(message="x", sources=[], calls=[], completion=None, proposals=[])
        async with user_tx(engine, scene.owner) as conn:
            await agent_sessions._deliver(conn, scene.owner, answer, files, result)  # noqa: SLF001

    async def ask_the_agent() -> None:
        async with user_tx(engine, scene.owner) as conn:
            await agent_sessions.send_message(conn, scene.owner, ids["chat"], "x", [])

    async def show_a_pairing_code() -> None:
        async with user_tx(engine, scene.owner) as conn:
            await devices.create_pairing_code(conn, scene.owner, "secret", {"url": "x", "ca_sha256": None})

    async def attach_a_file() -> None:
        file = await agent_sessions.prepare_input_file("a.txt", b"x")
        async with user_tx(engine, scene.owner) as conn:
            await agent_sessions.add_input_file(conn, ctx.storage, scene.owner, ids["chat"], file)

    async def new_summary() -> None:
        async with user_tx(engine, scene.owner) as conn:
            plan = await operations.prepare_regeneration(conn, scene.owner, low)
            await operations.create_regeneration(conn, scene.owner, low, plan)

    sam = meeting_tracks.NameAccept(speaker_id="S2", name="Sam Sample", person_id=ids["sam"])
    refused = meeting_tracks.NameChoice(speaker_id="S2", name="Sam Sample")
    marker = markers.MarkerBatch(markers=[{"client_id": uuid4(), "at_ms": 5, "note": "y"}])
    start = TrackStart(platform="meet", title="Other", started_at=_at(151))
    part = TrackPart(turns=[{"name": "Kim", "start_ms": 0, "end_ms": 10, "text": "x"}])
    end = TrackComplete(ended_at=_at(620), parts=1)
    return {
        # Several recordings, or a match.
        "close a track": lambda: meeting_tracks.complete_meeting_track(ids["track"], end, me, ctx),
        "finish an upload": finish_upload,
        "ingest": lambda: ingest_into(scene.arriving),
        "ingest again, with voices": lambda: ingest_into(
            scene.again, embeddings_key=VOICES_KEY, revision=scene.asked_again
        ),
        "ingest again, without voices": lambda: ingest_into(scene.again, revision=scene.asked_again),
        "split": commit_split,
        "change the date": patch(recorded_at=_at(30)),
        "delete a recording": lambda: recordings.delete_recording_of(ctx, scene.owner, low),
        "delete another recording": lambda: recordings.delete_recording_of(ctx, scene.owner, high),
        "delete the account": as_worker(purge_user, scene.owner),
        "delete a person": lambda: people.delete_person(ids["person"], me, ctx),
        "rename a person": lambda: people.update_person(ids["person"], people.PersonPatch(name="Two"), me, ctx),
        "rename a collection": lambda: collections.update_collection(
            ids["collection"], collections.CollectionPatch(name="1"), me, ctx
        ),
        "merge a collection": lambda: collections.merge_collection(
            ids["collection"], collections.CollectionMerge(into=ids["collection_2"]), me, ctx
        ),
        "delete a collection": lambda: collections.delete_collection(ids["collection"], me, ctx),
        "rename a tag": lambda: tags.update_tag(ids["tag"], tags.TagPatch(name="1"), me, ctx),
        "merge a tag": lambda: tags.merge_tag(ids["tag"], tags.TagMerge(into=ids["tag_2"]), me, ctx),
        "delete a tag": lambda: tags.delete_tag(ids["tag"], me, ctx),
        "delete an agenda type": lambda: type_routes.delete_agenda_type(ids["type"], me, ctx),
        "stop asking for names": lambda: speaker_naming.patch_speaker_naming(
            speaker_naming.SpeakerNamingPatch(required=False), me, ctx
        ),
        "stop keeping voices": lambda: voice.patch_voice_assignment(
            voice.VoiceAssignmentPatch(keep_samples=False), me, ctx
        ),
        "forget a voice": lambda: voice.delete_voiceprint(ids["person"], me, ctx),
        "change a field's kind": lambda: field_routes.update_field(
            ids["field"], fields.FieldPatch(kind="list"), me, ctx
        ),
        "delete a field": lambda: field_routes.delete_field(ids["field"], me, ctx),
        # One recording.
        "new tags": patch(tags=["one", "of the patch"]),
        "new collections": patch(collection_ids=[ids["collection_2"]]),
        "new title": patch(title="Mine"),
        "new type": patch(agenda_type_id=ids["type_2"]),
        "new tags field": put_field("field_tags", ["one", "of the field"]),
        "new field value": put_field("field", "y"),
        "accept the fields": lambda: field_routes.accept_recording_fields(low, me, ctx),
        "agent's tags": agent_tags,
        "fill the fields": fill_new_tag,
        "detect the type": lambda: agenda_types.run_detect(job, low, 1),
        "link a speaker": lambda: transcript_routes.update_speaker(
            transcript, "S1", transcript_routes.SpeakerPatch(person_id=ids["person"]), me, ctx
        ),
        "accept a meeting name": lambda: meeting_tracks.accept_meeting_name(low, sam, me, ctx),
        "refuse a meeting name": lambda: meeting_tracks.refuse_meeting_name(low, refused, me, ctx),
        "decline a voice suggestion": lambda: voice.reject_speaker_suggestion(transcript, "S1", ids["person"], me, ctx),
        "remove a voice sample": lambda: voice.delete_voice_sample(ids["person"], transcript, "S3", me, ctx),
        "merge speakers": lambda: transcript_routes.merge_speakers(
            transcript, transcript_routes.SpeakerMerge(source_speaker_ids=["S2"], target_speaker_id="S1"), me, ctx
        ),
        "edit a segment": lambda: transcript_routes.update_segment(
            transcript, segment_of(scene), transcript_routes.SegmentPatch(text="y"), me, ctx
        ),
        "continue without names": lambda: recording_routes.continue_without_names(low, me, ctx),
        "transcribe again": lambda: recording_routes.retranscribe(low, me, ctx),
        "fail the transcription": as_worker(transcripts.fail, scene.arriving, "x", "y", revision=1),
        "add a marker": lambda: markers.post_markers(low, marker, me, ctx),
        "edit a marker": lambda: markers.patch_marker(ids["marker"], markers.MarkerPatch(note="z"), me, ctx),
        "delete a marker": lambda: markers.delete_marker(ids["marker"], me, ctx),
        "ask for a summary": new_summary,
        "finish a summary": lambda: summaries.run_summary(job, ids["summary"]),
        "fail a summary": lambda: summaries.fail_summary(engine, ids["summary"], "x", "y", 1),
        "edit the summary": lambda: summary_routes.put_recording_summary(
            low, summary_routes.SummaryEdit(content_md="y", base_version=scene.version), me, ctx
        ),
        "delete a summary": lambda: summary_routes.delete_summary(ids["edited"], me, ctx),
        "delete the summaries": lambda: summary_routes.delete_recording_summary(low, me, ctx),
        "adjust the summary": save_chat,
        # The account, outside its recordings.
        "ask the agent": ask_the_agent,
        "answer of the agent": answer_of_the_agent,
        "attach a file": attach_a_file,
        "show a pairing code": show_a_pairing_code,
        "pair a device": lambda: device_routes.pair_device(
            device_routes.DevicePair(code=scene.pairing_code, device_name="x", platform="linux"), asked, ctx, None
        ),
        "send a reset link": lambda: admin_routes.create_user_password_reset(
            scene.owner, asked, SimpleNamespace(admin_id=None), ctx
        ),
        "reset the password": lambda: accounts.reset_password(engine, scene.reset_link, "x"),
        "choose how to tag": lambda: tags.patch_tag_assignment(
            tags.TagAssignmentPatch(mode="fixed", instructions="x"), me, ctx
        ),
        # The crons.
        "purge the expired rows": lambda: worker.purge_expired(job),
        "purge the audio": lambda: audio_retention._purge_one(engine, low, datetime.now(UTC)),  # noqa: SLF001
        "purge the pairing codes": as_worker(worker.purge_pairing_codes),
        "fail the abandoned replies": lambda: summary_chat.reap_stalled_chats(engine),
        # A track, before its close.
        "change a track": lambda: meeting_tracks.put_meeting_track(ids["track"], start, me, ctx, SimpleNamespace()),
        "write a part": lambda: meeting_tracks.put_meeting_track_part(ids["track"], 1, part, me, ctx),
        "delete a track": lambda: meeting_tracks.delete_meeting_track(ids["track"], me, ctx),
    }


async def _stored(key: str) -> dict[str, Any]:
    """What the bucket holds for the two ingests."""
    if key == VOICES_KEY:
        return {"speaker_embeddings": DEFAULT_VOICES, "embedding_model": EMBEDDING_MODEL}
    return raw_transcript()


def segment_of(_scene: Scene) -> str:
    """A segment of the fake transcript."""
    return raw_transcript()["segments"][0]["id"]


@pytest.mark.parametrize("half", [0, 1])
def test_no_two_writers_deadlock(  # noqa: PLR0913, PLR0917
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    admin: Api,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    half: int,
):
    account = make_user()
    scene = _scene(account, as_user(account), admin, services, tmp_path)
    install(monkeypatch)
    monkeypatch.setattr(recordings, "render", AsyncMock(return_value=[{}]))
    monkeypatch.setattr(recording_routes, "render", AsyncMock(return_value=[{}]))
    monkeypatch.setattr(accounts, "new_password_hash", AsyncMock(return_value="x"))  # slow, and locks nothing

    async def go() -> list[str]:
        # Without index scans Postgres reads rows as they are stored, which here is the descending order of their ids.
        stored = {"server_settings": {"enable_indexscan": "off", "enable_indexonlyscan": "off"}}
        engine = create_async_engine(services.settings.database_url, connect_args=stored)
        storage = AsyncMock()
        storage.read_json.side_effect = _stored
        ctx = AppContext(services.settings, engine, storage, AsyncMock())
        watch = await watching(engine)
        try:

            async def account() -> None:
                async with system_tx(engine) as conn:
                    await lock_account(conn, scene.owner)

            async def recording() -> None:
                async with system_tx(engine) as conn:
                    await lock_recording_rows(conn, t.recordings.c.id == scene.low)

            return await deadlocks(watch, _writers(scene, ctx), [account, recording], half=half)
        finally:
            await watch.close()
            await engine.dispose()

    assert run(go()) == []
