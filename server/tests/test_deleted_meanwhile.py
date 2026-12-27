"""Every write route, with what it writes deleted after each of its statements: no 500, and no refusal about something else.

A refusal is the one the same request gets a moment later: 404 for the recording or the object, 401 for the account.
A new write route goes into `CASES`, or into `NOT_HERE` with the reason.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import text, update

from eclume_server import recordings
from eclume_server.accounts import NOTICE_VERSION, purge_user
from eclume_server.auth import Principal
from eclume_server.db import tables as t
from eclume_server.db.session import system_tx
from eclume_server.routes import (
    agenda_types,
    agent,
    agent_skills,
    collections,
    dictation,
    fields,
    markers,
    meeting_tracks,
    people,
    summaries,
    tags,
    tokens,
    uploads,
)
from eclume_server_testing.api import (
    PASSWORD,
    Api,
    admin_login,
    audio_bytes,
    login,
    new_admin,
    new_user,
    override_quotas,
    put_parts,
)
from eclume_server_testing.deletions import Kept, Sweep, said
from eclume_server_testing.fakes import FakeAgents, run_cpu
from eclume_server_testing.harness import run
from eclume_server_testing.tracks import RECORDED_AT, captions, send_track, track_url, transcribed_call

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    import httpx
    from fastapi.testclient import TestClient

    from eclume_server.context import AppContext
    from eclume_server_testing.api import Account
    from eclume_server_testing.harness import Services

CALL_MS = 166_000
DEVICE = {"device_name": "Notebook", "platform": "linux"}
TYPE = {"name": "Nova", "identify": "x", "summary_instructions": "x"}
SKILL = {"name": "nova", "description": "x", "instructions": "x"}


@dataclass
class Scene:
    """An account with one of everything the routes write."""

    account: Account
    ids: dict[str, Any]
    apis: dict[str, Api]
    kept: Kept
    before: dict[str, Callable[[], object]] = field(default_factory=dict)


@dataclass(frozen=True)
class Case:
    """A request that succeeds alone, and what is deleted while it runs; the account always is, in a case of its own.

    `{name}` in the route and in the body is an id of the scene; `by` is who asks.
    """

    route: str
    body: Any = None
    deleted: tuple[str, ...] = ()
    by: str = "session"


R, TR = "/recordings/{recording}", "/transcripts/{transcript}"
SEGMENT = f"{TR}/segments/{{segment}}"
CASES = [
    Case("POST /auth/login", {"email": "{email}", "password": PASSWORD}, by="nobody"),
    Case("POST /auth/password-reset", {"token": "{reset}", "new_password": f"{PASSWORD}-2"}, by="nobody"),
    Case("POST /auth/logout"),
    Case("POST /devices/login", {"email": "{email}", "password": PASSWORD, **DEVICE}, by="nobody"),
    Case("POST /devices/pair", {"code": "{code}", **DEVICE}, by="nobody"),
    Case("POST /devices/pairing-codes"),
    Case("POST /tokens", {"name": "x", "scopes": ["recordings:read"]}),
    Case("DELETE /tokens/{token}", None, ("token",)),
    Case("POST /me/password", {"current_password": PASSWORD, "new_password": f"{PASSWORD}-2"}),
    Case("POST /me/delete", {"password": PASSWORD}),
    Case("POST /me/notice", {"notice_version": NOTICE_VERSION}),
    Case("PATCH /me/voice-assignment", {"keep_samples": False}),
    Case("PATCH /me/transcription", {"language": "en"}),
    Case("PATCH /me/locale", {"locale": "pt-BR"}),
    Case("PATCH /me/audio-retention", {"days": 30}),
    Case("PATCH /me/speaker-naming", {"required": False}, ("waiting",)),
    Case("PATCH /me/tag-assignment", {"instructions": "x", "mode": "auto"}),
    Case("PATCH /admin/users/{account}", {"active": False}, by="admin"),
    Case("POST /admin/users/{account}/password-reset", by="admin"),
    Case("DELETE /admin/users/{account}", by="admin"),
    Case("POST /uploads", "{new_file}", ("type", "collection")),
    Case("POST /uploads", "{same_file}", ("recording",)),
    Case("DELETE /uploads/{open_upload}", None, ("open_upload",)),
    Case("POST /uploads/{open_upload}/part-urls", {"part_numbers": [1]}, ("open_upload",)),
    Case("PUT /uploads/{open_upload}/parts/{signed_part}", b"x" * 300, ("open_upload",)),
    Case("POST /uploads/{upload}/complete", {"parts": "{parts}"}, ("type", "collection")),
    Case("POST /uploads/{upload_of_queued}/complete", {"parts": "{parts_of_queued}"}, ("queued",)),
    Case(f"PATCH {R}", {"title": "x"}, ("recording",)),
    Case(f"PATCH {R}", {"tags": ["novo"]}, ("recording",)),
    Case(f"PATCH {R}", {"recorded_at": "2026-02-01T10:00:00Z"}, ("recording", "track")),
    Case(f"PATCH {R}", {"agenda_type_id": "{type_2}"}, ("recording", "type", "type_2")),
    Case(f"PATCH {R}", {"collection_ids": ["{collection}"]}, ("recording", "collection")),
    Case(f"DELETE {R}", None, ("recording",)),
    Case(f"POST {R}/retranscribe", {"language": "en"}, ("recording",)),
    Case("POST /recordings/{queued}/cancel", None, ("queued",)),
    Case("POST /recordings/{waiting}/continue", None, ("waiting",)),
    Case(f"POST {R}/split", {"at_ms": 60_000}, ("recording",)),
    Case("PUT /meeting-tracks/{new}", {"platform": "meet", "title": "x", "started_at": RECORDED_AT}),
    Case(
        "PUT /meeting-tracks/{open_track}",
        {"platform": "meet", "title": "x", "started_at": RECORDED_AT},
        ("open_track",),
    ),
    Case("PUT /meeting-tracks/{open_track}/parts/1", {"turns": []}, ("open_track",)),
    Case("POST /meeting-tracks/{open_track}/complete", "{end}", ("open_track", "recording")),
    Case("DELETE /meeting-tracks/{open_track}", None, ("open_track",)),
    Case(
        f"POST {R}/meeting-names/accept",
        {"speaker_id": "S1", "name": "Alex Example", "person_id": "{person_2}"},
        ("recording", "person_2", "track"),
    ),
    Case(f"POST {R}/meeting-names/refuse", {"speaker_id": "S1", "name": "Alex Example"}, ("recording", "track")),
    Case(f"PUT {R}/summary", {"content_md": "x", "base_version": "{version}"}, ("recording", "summary")),
    Case(f"DELETE {R}/summary", None, ("recording", "summary")),
    Case(f"POST {R}/summary/revert", None, ("recording",)),
    Case(f"POST {R}/summary/chat", {"message": "x"}, ("recording",)),
    Case(f"POST {R}/markers", {"markers": [{"client_id": "{new}", "at_ms": 1}]}, ("recording",)),
    Case("PATCH /markers/{marker}", {"note": "x"}, ("recording", "marker")),
    Case("DELETE /markers/{marker}", None, ("recording", "marker")),
    Case(f"POST {R}/fields/accept", None, ("recording", "field")),
    Case(f"PUT {R}/fields/{{field}}", {"value": "x"}, ("recording", "field")),
    Case(f"PUT {R}/fields/{{field_title}}", {"value": "x"}, ("recording",)),
    Case(f"PUT {R}/fields/{{field_tags}}", {"value": ["novo"]}, ("recording",)),
    Case(f"PUT {R}/fields/{{field_tags}}", {"value": ["one"]}, ("recording",)),
    Case(f"POST {R}/fields/{{field}}/accept", None, ("recording", "field")),
    Case(f"PATCH {TR}/speakers/S2", {"person_id": "{person_2}"}, ("recording", "person_2")),
    Case(f"PATCH {TR}/speakers/S2", {"label": "x"}, ("recording",)),
    Case(f"DELETE {TR}/speakers/S2/suggestions/{{person}}", None, ("recording", "person")),
    Case(f"POST {TR}/speakers/merge", {"source_speaker_ids": ["S2"], "target_speaker_id": "S1"}, ("recording",)),
    Case(f"POST {TR}/speakers/merge", {"source_speaker_ids": ["S3"], "target_speaker_id": "S2"}, ("person",)),
    Case(f"PATCH {SEGMENT}", {"text": "x", "speaker_id": "S3"}, ("recording",)),
    Case(f"POST {SEGMENT}/split", {"base_revision": "{revision}", "at_word": 1}, ("recording",)),
    Case(f"POST {TR}/summaries", {"agenda_type_id": "{type}"}, ("recording", "type")),
    Case("DELETE /summaries/{summary}", None, ("recording", "summary")),
    Case("POST /agenda-types", {**TYPE, "default_tags": ["novo"]}),
    Case("POST /agenda-types", TYPE),
    Case("POST /agenda-types/preview", {"agenda_type": TYPE, "recording_id": "{recording}"}, ("recording",)),
    Case("PATCH /agenda-types/{type}", {"default_tags": ["novo"]}, ("type",)),
    Case("PATCH /agenda-types/{type}", {"name": "x"}, ("type",)),
    Case("DELETE /agenda-types/{type}", None, ("type", "recording")),
    Case("POST /fields", {"name": "x", "kind": "text"}),
    Case(
        "POST /fields/preview",
        {"field": {"name": "x", "kind": "text", "instructions": "x"}, "recording_ids": ["{recording}"]},
        ("recording",),
    ),
    Case("PATCH /fields/{field}", {"name": "x"}, ("field",)),
    Case("PATCH /fields/{field}", {"kind": "list"}, ("field", "recording")),
    Case("DELETE /fields/{field}", None, ("field", "recording")),
    Case("POST /base-chat", {"message": "x"}),
    Case("POST /agent/sessions", {"title": "x"}),
    Case("PATCH /agent/sessions/{chat}", {"title": "x"}, ("chat",)),
    Case("DELETE /agent/sessions/{chat}", None, ("chat",)),
    Case("POST /agent/sessions/{chat}/files", "file", ("chat",)),
    Case("DELETE /agent/sessions/{chat}/files/{file}", None, ("chat", "file")),
    Case(
        "POST /agent/sessions/{chat}/messages",
        {"message": "x", "attachments": ["{file}"], "skill": "ata"},
        ("chat", "file", "skill"),
    ),
    Case("POST /agent/skills", SKILL),
    Case("PATCH /agent/skills/{skill}", {"description": "x"}, ("skill",)),
    Case("DELETE /agent/skills/{skill}", None, ("skill",)),
    Case("POST /agent/actions/{action}/confirm", None, ("chat", "recording")),
    Case("POST /agent/actions/{action}/cancel", None, ("chat",)),
    Case("POST /people", {"name": "x", "email": "x@example.com"}),
    Case("PATCH /people/{person}", {"name": "x", "email": "x@example.com"}, ("person", "recording")),
    Case("DELETE /people/{person}", None, ("person", "recording")),
    Case("DELETE /people/{person}/voiceprint", None, ("person", "recording")),
    Case("DELETE /people/{person}/voice-samples/{transcript}/S3", None, ("person", "recording")),
    Case("POST /collections", {"name": "x"}),
    Case("PATCH /collections/{collection}", {"name": "x"}, ("collection", "recording")),
    Case("DELETE /collections/{collection}", None, ("collection", "recording")),
    Case(
        "POST /collections/{collection}/merge", {"into": "{collection_2}"}, ("collection", "collection_2", "recording")
    ),
    Case("POST /tags", {"name": "novo"}),
    Case("PATCH /tags/{tag}", {"name": "x"}, ("tag", "recording")),
    Case("DELETE /tags/{tag}", None, ("tag", "recording")),
    Case("POST /tags/{tag}/merge", {"into": "{tag_2}"}, ("tag", "tag_2", "recording")),
    Case("POST /dictation/templates", {"name": "x", "instruction": "x", "shortcut": 9}),
    Case("PATCH /dictation/templates/{template}", {"name": "x"}, ("template",)),
    Case("DELETE /dictation/templates/{template}", None, ("template",)),
]
NOT_HERE = {
    "POST /auth/signup": "no account yet",
    "POST /auth/password-reset/check": "only reads",
    "POST /dictation/warm-up": "writes no row",
    "POST /dictation/transcriptions": "writes no row",
    "POST /dictation/rewrite": "writes no row",
    "POST /admin/auth/login": "no person deletes an admin",
    "POST /admin/auth/logout": "no person deletes an admin",
    "PATCH /admin/settings": "one row, never deleted",
    "PUT /admin/secrets/{}": "belongs to no account",
    "DELETE /admin/secrets/{}": "belongs to no account",
    "POST /admin/default-agenda-types": "belongs to no account",
    "PATCH /admin/default-agenda-types/{}": "belongs to no account",
    "DELETE /admin/default-agenda-types/{}": "belongs to no account",
    "POST /admin/agent-providers": "belongs to no account",
    "PATCH /admin/agent-providers/{}": "belongs to no account",
    "DELETE /admin/agent-providers/{}": "belongs to no account",
}
PAIRS = [(case, what) for case in CASES for what in ("account", *case.deleted)]


def _deletion(scene: Scene, what: str) -> Callable[[AppContext], Awaitable[object]]:
    """What a person does to delete it, as the product does it."""
    ids, owner = scene.ids, scene.account.user_id
    me = Principal(owner, "session", ("*",))

    async def account(ctx: AppContext) -> None:
        async with system_tx(ctx.engine) as conn:
            await purge_user(conn, owner)

    if what in {"recording", "waiting", "queued"}:
        return lambda ctx: recordings.delete_recording_of(ctx, owner, ids[what])
    return {
        "account": account,
        "open_upload": lambda ctx: uploads.abort_upload(ids["open_upload"], me, ctx),
        "type": lambda ctx: agenda_types.delete_agenda_type(ids["type"], me, ctx),
        "type_2": lambda ctx: agenda_types.delete_agenda_type(ids["type_2"], me, ctx),
        "chat": lambda ctx: agent.remove_session(ids["chat"], me, ctx),
        "file": lambda ctx: agent.remove_file(ids["chat"], ids["file"], me, ctx),
        "skill": lambda ctx: agent_skills.remove_skill(ids["skill"], me, ctx),
        "collection": lambda ctx: collections.delete_collection(ids["collection"], me, ctx),
        "collection_2": lambda ctx: collections.delete_collection(ids["collection_2"], me, ctx),
        "template": lambda ctx: dictation.delete_dictation_template(ids["template"], me, ctx),
        "field": lambda ctx: fields.delete_field(ids["field"], me, ctx),
        "marker": lambda ctx: markers.delete_marker(ids["marker"], me, ctx),
        "track": lambda ctx: meeting_tracks.delete_meeting_track(ids["track"], me, ctx),
        "open_track": lambda ctx: meeting_tracks.delete_meeting_track(ids["open_track"], me, ctx),
        "person": lambda ctx: people.delete_person(ids["person"], me, ctx),
        "person_2": lambda ctx: people.delete_person(ids["person_2"], me, ctx),
        "summary": lambda ctx: summaries.delete_summary(ids["summary"], me, ctx),
        "tag": lambda ctx: tags.delete_tag(ids["tag"], me, ctx),
        "tag_2": lambda ctx: tags.delete_tag(ids["tag_2"], me, ctx),
        "token": lambda ctx: tokens.revoke_token(ids["token"], me, ctx),
    }[what]


def _filled(value: Any, ids: dict[str, Any]) -> Any:  # noqa: ANN401
    """The body with the scene's ids in it."""
    if isinstance(value, dict):
        return {key: _filled(item, ids) for key, item in value.items()}
    if isinstance(value, list):
        return [_filled(item, ids) for item in value]
    if isinstance(value, str) and value.startswith("{"):
        found = ids[value[1:-1]]
        return str(found) if isinstance(found, UUID) else found
    return value


def _request(scene: Scene, case: Case) -> Callable[[], httpx.Response]:
    method, path = case.route.split(" ")
    url = f"/api/v1{path.format(**scene.ids)}"
    if case.body == "file":
        content = {"files": {"file": ("a.txt", b"x", "text/plain")}}
    elif isinstance(case.body, bytes):
        content = {"content": case.body}
    else:
        content = {} if case.body is None else {"json": _filled(case.body, scene.ids)}
    return lambda: scene.apis[case.by].request(method, url, **content)


def _file(seed: str, **fields: Any) -> tuple[bytes, dict[str, Any]]:  # noqa: ANN401
    data = audio_bytes(300, seed)
    declared = {"filename": f"{seed}.ogg", "content_type": "audio/ogg", "size_bytes": len(data)}
    return data, {**declared, "sha256": hashlib.sha256(data).hexdigest(), **fields}


@pytest.fixture(scope="module")
def scene(services: Services, client: TestClient) -> Iterator[Scene]:
    """One of everything, with rows that a deletion takes from under each write."""
    admin = admin_login(client, new_admin(services).email)
    purposes = ["summaries", "fields", "agenda_detection"]
    provider = {"name": "p", "kind": "claude-cli", "model": "m", "used_for": purposes}
    created = admin.post("/api/v1/admin/agent-providers", json=provider).json()
    before = admin.get("/api/v1/admin/settings").json()["voice_identification"]
    admin.patch("/api/v1/admin/settings", json={"voice_identification": {"enabled": True}})
    account = new_user(services)
    api = login(client, account.email)
    try:
        built = _scene(services, account, api, admin)
        yield built
        built.kept.forget()
    finally:
        admin.patch("/api/v1/admin/settings", json={"voice_identification": before})
        admin.delete(f"/api/v1/admin/agent-providers/{created['id']}")


def _scene(services: Services, account: Account, api: Api, admin: Api) -> Scene:  # noqa: PLR0915
    def new(path: str, **body: Any) -> Any:  # noqa: ANN401
        response = api.post(f"/api/v1/{path}", json=body)
        assert response.is_success, response.text
        return response.json()

    def id_of(path: str, **body: Any) -> UUID:  # noqa: ANN401
        return UUID(new(path, **body)["id"])

    override_quotas(services, api, {"open_uploads": None})
    turns = captions(api, services, {"S1": "Alex Example"})
    call = transcribed_call(api, services, duration_ms=CALL_MS)
    recording, transcript = UUID(call["id"]), UUID(call["transcript_id"])
    ids: dict[str, Any] = {
        "account": account.user_id,
        "email": account.email,
        "new": uuid4(),
        "recording": recording,
        "transcript": transcript,
        "segment": api.get(f"/api/v1/transcripts/{transcript}").json()["segments"][0]["id"],
        "track": UUID(send_track(api, turns).rsplit("/", 1)[1]),
        "person": id_of("people", name="Kim"),
        "person_2": id_of("people", name="Alex Example"),
        "type": id_of("agenda-types", **{**TYPE, "name": "One"}, default_tags=["one"]),
        "type_2": id_of("agenda-types", **{**TYPE, "name": "Two"}),
        "collection": id_of("collections", name="one"),
        "collection_2": id_of("collections", name="two"),
        "field": id_of("fields", name="Client", kind="text", instructions="x"),
        "chat": id_of("agent/sessions", title="x"),
        "skill": id_of("agent/skills", **{**SKILL, "name": "ata"}),
        "template": id_of("dictation/templates", name="x", instruction="x"),
    }
    listed = {tag["name"]: UUID(tag["id"]) for tag in api.get("/api/v1/tags").json()["items"]}
    ids |= {"tag": listed["one"], "tag_2": id_of("tags", name="two")}
    items = api.get("/api/v1/fields").json()["items"]
    ids |= {f"field_{item['builtin']}": UUID(item["id"]) for item in items if item["builtin"]}
    url = f"/api/v1/recordings/{recording}"
    of_all = {"collection_ids": [str(ids["collection"])], "agenda_type_id": str(ids["type"]), "tags": ["one"]}
    assert api.patch(url, json=of_all).status_code == 200
    assert api.put(f"{url}/fields/{ids['field']}", json={"value": "x"}).status_code == 200
    marked = api.post(f"{url}/markers", json={"markers": [{"client_id": str(uuid4()), "at_ms": 1, "note": "x"}]})
    ids["marker"] = UUID(marked.json()["items"][0]["id"])
    run_cpu(services.settings, FakeAgents())  # the summary to go back to
    state = api.get(f"{url}/summary").json()["current"]
    edited = api.put(f"{url}/summary", json={"content_md": "x", "base_version": state["version"]}).json()
    ids |= {"summary": UUID(edited["id"]), "version": edited["version"]}
    sent = api.post(f"/api/v1/agent/sessions/{ids['chat']}/files", files={"file": ("a.txt", b"x", "text/plain")})
    ids["file"] = UUID(sent.json()["id"])

    open_track = track_url()
    ids["open_track"] = UUID(open_track.rsplit("/", 1)[1])
    api.put(open_track, json={"platform": "teams", "title": None, "started_at": RECORDED_AT})
    api.put(f"{open_track}/parts/1", json={"turns": turns[:1]})
    end = datetime.fromisoformat(RECORDED_AT) + timedelta(milliseconds=CALL_MS)
    ids["end"] = {"ended_at": end.isoformat(), "parts": 1}

    assert api.patch("/api/v1/me/speaker-naming", json={"required": True}).status_code == 200
    ids["waiting"] = UUID(
        transcribed_call(api, services, seed="waiting", recorded_at="2026-03-01T10:00:00Z", duration_ms=CALL_MS)["id"]
    )
    asked = {"tags": ["novo"], "agenda_type_id": str(ids["type"]), "collection_ids": [str(ids["collection"])]}
    data, declared = _file("open", **asked)
    opened = new("uploads", **declared)
    ids |= {"upload": UUID(opened["id"]), "parts": put_parts(api, opened, data)}
    data, declared = _file("unsent")
    unsent = new("uploads", **declared)
    ids |= {"open_upload": UUID(unsent["id"]), "signed_part": unsent["parts"][0]["url"].rsplit("/", 1)[1]}
    ids["new_file"] = _file("new", **asked)[1]
    # The content of the recording still in the queue, which was sent under another hash.
    twin, declared = _file("twin")
    other = new("uploads", **declared)
    ids |= {"upload_of_queued": UUID(other["id"]), "parts_of_queued": put_parts(api, other, twin)}
    data, first = _file("queued")
    queued = new("uploads", **first)
    parts = put_parts(api, queued, data)
    ids["queued"] = UUID(new(f"uploads/{queued['id']}/complete", parts=parts)["id"])
    ids["token"] = UUID(new("tokens", name="x", scopes=["recordings:read"])["token"]["id"])
    ids["code"] = new("devices/pairing-codes")["code"]
    link = admin.post(f"/api/v1/admin/users/{account.user_id}/password-reset").json()["url"]
    ids["reset"] = link.rsplit("#", 1)[1]
    ids["revision"] = api.get(f"/api/v1/transcripts/{transcript}").json()["revision"]
    keys: list[str] = []

    async def rest(conn: Any) -> None:  # noqa: ANN401
        values = {"owner": account.user_id, **{key: ids[key] for key in ("transcript", "person", "chat", "recording")}}
        for statement in (
            "UPDATE speakers SET person_id = :person WHERE transcript_id = :transcript AND speaker_id = 'S3'",
            (
                "INSERT INTO voice_samples (transcript_id, speaker_id, owner_id, person_id, model, embedding, talk_ms) "
                "SELECT transcript_id, 'S3', owner_id, :person, model, embedding, 1 FROM speaker_embeddings "
                "WHERE transcript_id = :transcript AND speaker_id = 'S3'"
            ),
            (
                "INSERT INTO speaker_suggestions (transcript_id, speaker_id, owner_id, person_id, score) "
                "VALUES (:transcript, 'S2', :owner, :person, 0.6)"
            ),
            "UPDATE field_values SET origin = 'auto' WHERE recording_id = :recording",
        ):
            wanted = {key: value for key, value in values.items() if f":{key}" in statement}
            assert (await conn.execute(text(statement), wanted)).rowcount, statement
        params = {"add": ["one"], "remove": []}
        action = {"tool": "tag_recordings", "params": params, "summary": "x", "owner_id": account.user_id}
        target = {"recording_id": str(recording), "title": "x"}
        added = t.agent_actions.insert().values(**action, session_id=ids["chat"], targets=[target])
        ids["action"] = (await conn.execute(added.returning(t.agent_actions.c.id))).scalar_one()
        same = f"sha256:{hashlib.sha256(twin).hexdigest()}"
        r, u = t.recordings, t.uploads.c
        await conn.execute(update(r).where(r.c.id == ids["queued"]).values(content_hash=same))
        found = await conn.execute(r.select().where(r.c.id == recording))
        content = found.mappings().one()["content_hash"].removeprefix("sha256:")
        ids["same_file"] = {**ids["new_file"], "sha256": content, "markers": [{"client_id": str(uuid4()), "at_ms": 1}]}
        keys.append(
            (await conn.execute(t.uploads.select().where(u.id == ids["upload_of_queued"])))
            .mappings()
            .one()["audio_key"]
        )

    run(services.sql(rest))
    bucket = services.settings.s3_bucket
    again = {
        # Completing it finds the object assembled; the request deletes it, as a duplicate.
        "POST /uploads/{upload_of_queued}/complete": lambda: services.s3().put_object(
            Bucket=bucket, Key=keys[0], Body=twin
        )
    }
    scopes = ("recordings:read", "recordings:write", "recordings:delete", "transcripts:read", "summaries:read")
    token = api.pat(*scopes, "summaries:write")
    apis = {"session": api, "token": token, "admin": admin, "nobody": Api(api.client)}
    return Scene(account, ids, apis, Kept(services, account.user_id), again)


@pytest.mark.parametrize("pair", PAIRS, ids=[f"{n}-{case.route}-{what}" for n, (case, what) in enumerate(PAIRS)])
def test_the_answer_is_the_one_of_a_moment_later(
    scene: Scene, services: Services, client: TestClient, monkeypatch: pytest.MonkeyPatch, pair: tuple[Case, str]
):
    case, what = pair
    monkeypatch.setattr(recordings, "_live_data", AsyncMock(return_value=({}, {})))
    ctx = client.app.state.ctx
    # Only the rows are put back between runs: what the bucket holds stays.
    monkeypatch.setattr(ctx.storage, "abort_multipart", AsyncMock())
    sweep = Sweep(services, ctx, scene.kept, monkeypatch)
    before = scene.before.get(case.route, lambda: None)
    request = _request(scene, case)
    outcomes = sweep.outcomes(lambda: said(request), _deletion(scene, what), before)
    sweep.restore()
    wrong = [outcome.wrong for outcome in outcomes if outcome.wrong]
    assert not wrong, "\n".join(wrong)


TOOLS = {
    "update_summary": {"content_md": "x"},
    "update_fields": {"title": "x", "tags": ["novo"]},
    "request_summary": {"instruction": "x"},
    "delete_recording": {},
}


@pytest.mark.parametrize("what", ["account", "recording"])
@pytest.mark.parametrize("tool", TOOLS)
def test_a_tool_says_what_is_gone(  # noqa: PLR0913, PLR0917
    scene: Scene, services: Services, client: TestClient, monkeypatch: pytest.MonkeyPatch, tool: str, what: str
):
    params = {"name": tool, "arguments": {"recording_id": str(scene.ids["recording"]), **TOOLS[tool]}}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    headers = {"Accept": "application/json, text/event-stream"}

    def call() -> tuple[int, str | None]:
        answer = scene.apis["token"].post("/mcp", json=body, headers=headers)
        if not answer.is_success:
            return answer.status_code, answer.json()["detail"]
        result = answer.json()["result"]
        return 200, result["content"][0]["text"] if result["isError"] else None

    sweep = Sweep(services, client.app.state.ctx, scene.kept, monkeypatch)
    outcomes = sweep.outcomes(call, _deletion(scene, what))
    sweep.restore()
    said_of = {
        "account": ("no longer exists", "Invalid, expired or revoked PAT"),
        "recording": ("does not exist", "was deleted meanwhile"),
    }[what]
    refused = [outcome.answer[1] for outcome in outcomes if outcome.answer[1] is not None]
    assert refused
    assert [text for text in refused if not any(part in text for part in said_of)] == []


def test_every_write_route_is_here(client: TestClient):
    def bare(route: str) -> str:
        return "{}".join(part.split("}")[-1] for part in route.split("{"))

    routes = {
        f"{method} {bare(route.path.removeprefix('/api/v1'))}"
        for route in client.app.routes
        if isinstance(route, APIRoute)
        for method in route.methods & {"POST", "PUT", "PATCH", "DELETE"}
    }
    known = {bare(case.route).replace("/speakers/S2", "/speakers/{}").replace("/S3", "/{}") for case in CASES}
    assert routes - known - NOT_HERE.keys() == set()
