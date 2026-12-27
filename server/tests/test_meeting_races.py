"""What happens around a meeting track: neighbouring recordings, dates, deletions and requests at the same time.

Each test failed before its fix (holetz/eclume#809). The two requests of a race are ordered by events, and a
deadlock shows as the server error of the request that Postgres ends.
"""

from __future__ import annotations

import asyncio
import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

import pytest
from sqlalchemy import Delete, Insert, Update, text
from sqlalchemy.ext.asyncio import AsyncConnection

from eclume_server import fields, meeting_tracks, operations, tags, worker
from eclume_server.db.session import make_engine, user_tx
from eclume_server.operations import edit_collections, edit_tags
from eclume_server.routes import recordings as recording_routes
from eclume_server.routes import uploads as upload_routes
from eclume_server.storage import Storage
from eclume_server.tags import adopt
from eclume_server_testing.api import PASSWORD, audio_bytes, upload_file
from eclume_server_testing.fakes import FakeAgents, run_cpu, run_gpu
from eclume_server_testing.harness import run, store_last
from eclume_server_testing.overlap import Gate, finished_or_blocked, overlapping, writes
from eclume_server_testing.tracks import (
    RECORDED_AT,
    captions,
    complete,
    execute_sql,
    send_track,
    speakers_of,
    track_url,
    transcribed_call,
    turn_of,
    two_known_people,
    unclosed_track,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx
    from fastapi.testclient import TestClient

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

EVERYONE = {"S1": "Alex Example", "S2": "Sam Sample", "S3": "Kim Case"}
CALL_MS = 166_000


def _at(seconds: float) -> str:
    return (datetime.fromisoformat(RECORDED_AT) + timedelta(seconds=seconds)).isoformat()


def _recording(api: Api, recording: dict[str, Any]) -> dict[str, Any]:
    return api.get(f"/api/v1/recordings/{recording['id']}").json()


def _state(api: Api, recording: dict[str, Any], step: str) -> str:
    return next(item["state"] for item in _recording(api, recording)["pipeline"] if item["step"] == step)


def _upload(api: Api, at: float = 0, seconds: int = 60, seed: str = "", **more: Any) -> dict[str, Any]:  # noqa: ANN401
    """An upload that nobody transcribes, `at` seconds after `RECORDED_AT`."""
    body = {"recorded_at": _at(at), "source": "desktop", "duration_ms": seconds * 1000, **more}
    return upload_file(api, audio_bytes(300, seed or f"{at}"), **body)


# --- a neighbouring recording ---------------------------------------------------------------------------


def _held_by_an_ambiguity(
    api: Api, services: Services, before: Callable[[], object] = lambda: None
) -> tuple[dict[str, Any], dict[str, Any], str]:
    """A recording waiting for the names that a track has, the one that makes the track ambiguous, and the track."""
    turns = captions(api, services, EVERYONE)
    for name in EVERYONE.values():
        api.post("/api/v1/people", json={"name": name})
    api.patch("/api/v1/me/speaker-naming", json={"required": True})
    waiting = transcribed_call(api, services)
    assert waiting["awaiting"] == "speakers"
    before()
    other = _upload(api, 1, CALL_MS // 1000, "other")
    url = send_track(api, turns)
    assert api.get(url).json()["recording_id"] is None
    return waiting, other, url


def _assert_named_and_released(api: Api, services: Services, waiting: dict[str, Any], url: str, revision: int) -> None:
    assert api.get(url).json()["recording_id"] == waiting["id"]
    assert all(speaker["person"] for speaker in speakers_of(api, waiting))
    transcript = api.get(f"/api/v1/transcripts/{waiting['transcript_id']}").json()
    assert transcript["revision"] == revision + 1  # `?since=` clients see the names
    assert _state(api, waiting, "speakers") == "done"
    run_cpu(services.settings)
    assert _state(api, waiting, "agenda_type") != "pending"  # the chain went on by itself


@pytest.mark.parametrize("event", ["upload", "ingest", "split"])
def test_a_neighbour_named_by_another_recording_goes_on(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, event: str
):
    api = as_user(make_user())
    # A recording that starts 30 s after the call: its period reaches the track, which is not its own.
    near = CALL_MS / 1000 + 30
    first = (lambda: _upload(api, near)) if event == "ingest" else (lambda: None)
    waiting, other, url = _held_by_an_ambiguity(api, services, first)
    revision = api.get(f"/api/v1/transcripts/{waiting['transcript_id']}").json()["revision"]
    if event == "split":  # neither half shares enough with the track to leave it ambiguous
        execute_sql(
            services, "UPDATE transcription_jobs SET state = 'succeeded' WHERE recording_id = :id", id=other["id"]
        )
        execute_sql(services, "UPDATE recordings SET status = 'transcribed' WHERE id = :id", id=other["id"])
        answer = api.post(f"/api/v1/recordings/{other['id']}/split", json={"at_ms": CALL_MS // 2000 * 1000})
        assert answer.status_code == 202, answer.text
    else:
        execute_sql(services, "DELETE FROM recordings WHERE id = :id", id=other["id"])
        if event == "upload":
            _upload(api, near)
    run_gpu(services.settings)
    run_cpu(services.settings)
    _assert_named_and_released(api, services, waiting, url, revision)


def test_an_upload_that_failed_its_hash_check_receives_no_track(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    before = send_track(api, [turn_of(end=59_000)])
    broken = _upload(api, sha256=hashlib.sha256(b"something else").hexdigest())
    assert broken["job"]["error"]["code"] == "hash_mismatch"
    assert api.get(before).json()["recording_id"] is None
    after = send_track(api, [turn_of(end=59_000)])
    assert api.get(after).json()["recording_id"] is None
    # Nor does it make the match of the good one ambiguous.
    good = _upload(api, 1, seed="again")
    assert [api.get(url).json()["recording_id"] for url in (before, after)] == [good["id"]] * 2
    # Transcribed all the same, on the person's word, it is a recording like any other.
    api.delete(f"/api/v1/recordings/{good['id']}")
    url = send_track(api, [turn_of(end=59_000)])
    assert api.post(f"/api/v1/recordings/{broken['id']}/retranscribe").status_code == 202
    run_gpu(services.settings)
    run_cpu(services.settings)
    assert api.get(url).json()["recording_id"] == broken["id"]


# --- dates and deletions --------------------------------------------------------------------------------


@pytest.mark.parametrize("event", ["date", "deletion"])
def test_the_end_of_an_ambiguity_matches_the_track_and_releases_the_chain(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services, event: str
):
    api = as_user(make_user())
    waiting, other, url = _held_by_an_ambiguity(api, services)
    revision = api.get(f"/api/v1/transcripts/{waiting['transcript_id']}").json()["revision"]
    address = f"/api/v1/recordings/{other['id']}"
    if event == "date":
        assert api.patch(address, json={"recorded_at": "2026-02-20T09:00:00Z"}).status_code == 200
    else:
        assert api.delete(address).status_code == 204
    _assert_named_and_released(api, services, waiting, url, revision)


def test_a_recording_gains_the_track_of_its_new_date(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    turns, _ = two_known_people(api, services)
    recording = transcribed_call(api, services, recorded_at="2026-02-20T09:00:00Z")
    url = send_track(api, turns)
    assert api.get(url).json()["recording_id"] is None
    answer = api.patch(f"/api/v1/recordings/{recording['id']}", json={"recorded_at": RECORDED_AT}).json()
    assert (answer["title"], answer["id"]) == ("Project weekly", api.get(url).json()["recording_id"])
    assert [speaker["person"] is not None for speaker in speakers_of(api, recording)[:2]] == [True, True]
    # And loses it when the date leaves the call: the track waits for another recording.
    api.patch(f"/api/v1/recordings/{recording['id']}", json={"recorded_at": "2026-02-20T09:00:00Z"})
    assert api.get(url).json()["recording_id"] is None


@pytest.mark.parametrize("moved", ["closed", "moved"])
def test_a_track_that_meets_a_recording_being_deleted(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    moved: str,
):
    api = as_user(make_user())
    leaving = _upload(api)
    if moved == "closed":
        close = unclosed_track(api, [turn_of(end=59_000)], title="Project weekly")
    else:  # matched to nobody, and only the close of another track looks at it again
        url = send_track(api, [turn_of(end=59_000)])
        execute_sql(services, "UPDATE meeting_tracks SET recording_id = NULL WHERE id = :id", id=url.rsplit("/", 1)[1])
        close = unclosed_track(api, [turn_of(end=5_000)], title=None)
    gate = Gate(monkeypatch, AsyncConnection, "execute", writes(Delete, "recordings"), after=True)
    deleted, closed = overlapping(services, gate, lambda: api.delete(f"/api/v1/recordings/{leaving['id']}"), close)
    assert (deleted.status_code, closed.status_code) == (204, 200), closed.text
    assert closed.json()["recording_id"] is None


@pytest.mark.parametrize(
    ("date", "accepted"),
    [
        ("0001-01-01T00:00:00Z", False),
        ("0001-01-01T00:00:00+14:00", False),  # in UTC, before the first date there is
        ("0001-01-02T12:00:00Z", True),
        ("9999-12-30T11:00:00Z", True),
        ("9999-12-31T23:50:00Z", False),
        ("9999-12-31T23:50:00-12:00", False),
    ],
)
def test_extreme_dates_are_no_server_error(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], date: str, *, accepted: bool
):
    api = as_user(make_user())
    url = track_url()
    opened = api.put(url, json={"platform": "teams", "title": "Project weekly", "started_at": date})
    assert opened.status_code == (201 if accepted else 422), opened.text
    recording = _upload(api)
    changed = api.patch(f"/api/v1/recordings/{recording['id']}", json={"recorded_at": date})
    assert changed.status_code == (200 if accepted else 422), changed.text
    data = audio_bytes(300, "extreme")
    # A duration is what the client says: this one ends after the last date there is.
    fields = {"recorded_at": date, "source": "desktop", "duration_ms": 10**15}
    if not accepted:
        body = {"filename": "a.ogg", "content_type": "audio/ogg", "size_bytes": 300, "sha256": "0" * 64, **fields}
        assert api.post("/api/v1/uploads", json=body).status_code == 422
        return
    ended_at = (datetime.fromisoformat(date) + timedelta(minutes=9)).isoformat()
    assert complete(api, url, 0, ended_at).status_code == 200
    assert upload_file(api, data, **fields)["title"] == "Project weekly"


def test_a_first_put_that_meets_a_deletion_opens_the_track(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    """Another first `PUT` lands just before this one's insert, and its track is deleted right after it."""
    account = make_user()
    api = as_user(account)
    url = track_url()
    track = {"owner": account.user_id, "id": UUID(url.rsplit("/", 1)[1])}
    original, inserts = AsyncConnection.execute, writes(Insert, "meeting_tracks")
    seen: list[bool] = []

    async def elsewhere(sql: str) -> None:
        engine = make_engine(services.settings.database_url)
        try:
            async with engine.connect() as conn:
                await original(conn, text(sql), track)
                await conn.commit()
        finally:
            await engine.dispose()

    async def execute(conn: AsyncConnection, statement: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        if seen or not inserts(conn, statement):
            return await original(conn, statement, *args, **kwargs)
        seen.append(True)
        await elsewhere(
            "INSERT INTO meeting_tracks (owner_id, id, platform, started_at) VALUES (:owner, :id, 'teams', now())"
        )
        result = await original(conn, statement, *args, **kwargs)
        await elsewhere("DELETE FROM meeting_tracks WHERE owner_id = :owner AND id = :id")
        return result

    monkeypatch.setattr(AsyncConnection, "execute", execute)
    opened = api.put(url, json={"platform": "meet", "title": "Mine", "started_at": RECORDED_AT})
    assert (opened.status_code, opened.json().get("title")) == (201, "Mine"), opened.text
    assert seen


# --- one lock order ------------------------------------------------------------------------------------


def _two_calls(
    api: Api, services: Services, title: str | None
) -> tuple[dict[str, Any], dict[str, Any], Callable[[], httpx.Response]]:
    """Two transcribed recordings with a track each, in ascending id, and a close that names people in both.

    In the table and in its indexes the higher id comes first, so an update that locks in the order it reads takes
    them the other way.
    """
    turns = captions(api, services, {"S1": "Alex Example"})
    pair = [transcribed_call(api, services, seed=f"{at}", recorded_at=_at(at), duration_ms=CALL_MS) for at in (0, 600)]
    low, high = sorted(pair, key=lambda recording: UUID(recording["id"]))
    for recording, at in ((high, 0), (low, 600)):
        execute_sql(
            services,
            "UPDATE recordings SET recorded_at = :at, created_at = CAST(:at AS timestamptz) - make_interval(secs => 2 * :s) "
            "WHERE id = :id",
            at=datetime.fromisoformat(_at(at)),
            s=at,
            id=recording["id"],
        )
        send_track(api, turns, title=title, at=at)
    api.post("/api/v1/people", json={"name": "Alex Example"})
    # The close below applies both tracks again, as the tracks of a new transcription.
    for recording in (low, high):
        execute_sql(
            services,
            "UPDATE meeting_tracks SET title_applied = false, applied_revision = NULL WHERE recording_id = :id",
            id=recording["id"],
        )
    url = track_url()
    api.put(url, json={"platform": "teams", "title": None, "started_at": _at(150)})
    api.put(f"{url}/parts/1", json={"turns": []})
    return low, high, lambda: complete(api, url, 1, _at(620))


def _touch_both(api: Api, services: Services, pair: list[dict[str, Any]], what: str) -> Callable[[], httpx.Response]:
    """One request that updates both recordings, or what hangs from them."""
    action, _, kind = what.partition("-")
    if kind == "account":
        return lambda: api.post("/api/v1/me/delete", json={"password": PASSWORD})
    if kind == "person":
        person = api.post("/api/v1/people", json={"name": "One"}).json()["id"]
        for recording in pair:  # not through the API: a track only suggests where a person linked someone
            execute_sql(
                services,
                "UPDATE speakers SET person_id = :person WHERE transcript_id = :id AND speaker_id = 'S3'",
                person=person,
                id=recording["transcript_id"],
            )
        return lambda: api.patch(f"/api/v1/people/{person}", json={"name": "Renamed"})
    body = {"identify": "x", "summary_instructions": "x"} if kind == "agenda-type" else {}
    first, second = (api.post(f"/api/v1/{kind}s", json={"name": name, **body}).json()["id"] for name in ("one", "two"))
    used = {
        "collection": {"collection_ids": [first]},
        "agenda-type": {"agenda_type_id": first},
        "tag": {"tags": ["one"]},
    }
    for recording in pair:
        assert api.patch(f"/api/v1/recordings/{recording['id']}", json=used[kind]).status_code == 200
    address = f"/api/v1/{kind}s/{first}"
    return {
        "rename": lambda: api.patch(address, json={"name": "Renamed"}),
        "merge": lambda: api.post(f"{address}/merge", json={"into": second}),
        "delete": lambda: api.delete(address),
    }[action]


@pytest.mark.parametrize(
    ("what", "times"),
    [
        ("rename-collection", 1),
        ("delete-collection", 1),
        ("merge-collection", 1),
        ("delete-agenda-type", 1),
        ("rename-tag", 1),
        ("merge-tag", 1),
        ("delete-tag", 1),
        # Its transcripts come in the order of a hash of their ids: each time is an even chance of the wrong one.
        ("rename-person", 6),
        ("delete-account", 1),
    ],
)
def test_an_update_of_many_recordings_and_a_track_do_not_deadlock(  # noqa: PLR0913, PLR0917
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    what: str,
    times: int,
):
    for _ in range(times):
        api = as_user(make_user())
        # A title is a new value of the account, which holds its row: only without one does a deletion get past it.
        low, high, close = _two_calls(api, services, None if what == "delete-account" else "Project weekly")
        update_both = _touch_both(api, services, [low, high], what)
        store_last(services, "recordings", "id", low["id"])
        # The track holds the first recording and wants the second.
        wanted = UUID(high["id"])
        gate = Gate(monkeypatch, meeting_tracks, "apply_tracks", lambda _c, _o, rid, _h, wanted=wanted: rid == wanted)
        closed, updated = overlapping(services, gate, close, update_both)
        assert closed.status_code == 200, closed.text
        assert updated.status_code in {200, 204}, updated.text


def _tag_id(api: Api, name: str) -> str:
    return next(item["id"] for item in api.get("/api/v1/tags").json()["items"] if item["name"] == name)


def _assert_gone(api: Api, recording: dict[str, Any], *left: str) -> None:
    """The tag "gone" is nowhere, the recording has the tags in `left`, and each of its tags is registered."""
    registered = {item["name"] for item in api.get("/api/v1/tags").json()["items"]}
    assert "gone" not in registered
    assert {*left} <= {*_recording(api, recording)["tags"]} <= registered


def _mcp_update(client: TestClient, token: str, **arguments: Any) -> httpx.Response:  # noqa: ANN401
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "update_fields", "arguments": arguments},
    }
    headers = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {token}"}
    client.cookies.clear()
    return client.post("/mcp", json=body, headers=headers)


@pytest.mark.parametrize("edit", ["patch", "mcp", "merge", "delete"])
def test_a_tag_rename_and_an_edit_of_its_recording_do_not_deadlock(  # noqa: PLR0913, PLR0917
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    edit: str,
):
    api = as_user(make_user())
    token = api.pat("recordings:write").token
    assert token is not None
    recording = _upload(api, tags=["one"])
    url = f"/api/v1/recordings/{recording['id']}"
    one = _tag_id(api, "one")
    into = api.post("/api/v1/tags", json={"name": "other"}).json()["id"]
    edits = {
        "patch": lambda: api.patch(url, json={"title": "Mine", "tags": ["new"]}),
        "mcp": lambda: _mcp_update(client, token, recording_id=recording["id"], title="Mine", tags=["new"]),
        "merge": lambda: api.post(f"/api/v1/tags/{one}/merge", json={"into": into}),
        "delete": lambda: api.delete(f"/api/v1/tags/{one}"),
    }
    gate = Gate(monkeypatch, AsyncConnection, "execute", writes(Update, "tags"), after=True)
    renamed, edited = overlapping(
        services, gate, lambda: api.patch(f"/api/v1/tags/{one}", json={"name": "new"}), edits[edit]
    )
    assert renamed.status_code == 200, renamed.text
    assert edited.status_code in {200, 204}, edited.text
    if edit == "mcp":
        assert edited.json()["result"]["isError"] is False, edited.text
    expected = {"patch": ["new"], "mcp": ["new"], "merge": ["other"], "delete": []}[edit]
    assert api.get(url).json()["tags"] == expected
    left = {tag["name"] for tag in api.get("/api/v1/tags").json()["items"]} & {"one", "new", "other"}
    assert left == ({"new", "other"} if edit in {"patch", "mcp"} else {"other"})


NEW_TAG = {"tags": ["new"]}


@pytest.mark.parametrize("edit", ["tags", "tags-and-date", "field", "mcp"])
def test_a_new_tag_during_the_deletion_of_the_account_finds_no_account(  # noqa: PLR0913, PLR0917
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    edit: str,
):
    api = as_user(make_user())
    token = api.pat("recordings:write").token
    assert token is not None
    recording = _upload(api)
    url = f"/api/v1/recordings/{recording['id']}"
    field = next(item["id"] for item in api.get("/api/v1/fields").json()["items"] if item["builtin"] == "tags")
    edits = {
        "tags": lambda: api.patch(url, json=NEW_TAG),
        "tags-and-date": lambda: api.patch(url, json={**NEW_TAG, "recorded_at": _at(7)}),
        "field": lambda: api.put(f"{url}/fields/{field}", json={"value": ["new"]}),
        "mcp": lambda: _mcp_update(client, token, recording_id=recording["id"], **NEW_TAG),
    }
    # The deletion holds the account and its recordings, and the edit has already been let in.
    gate = Gate(monkeypatch, AsyncConnection, "execute", writes(Delete, "users"))
    deleted, edited = overlapping(
        services, gate, lambda: api.post("/api/v1/me/delete", json={"password": PASSWORD}), edits[edit]
    )
    assert deleted.status_code == 204, deleted.text
    if edit == "mcp":
        answer = edited.json()["result"]
        assert answer["isError"] is True
        assert "account of this credential no longer exists" in answer["content"][0]["text"]
    else:
        assert (edited.status_code, edited.json()["code"]) == (401, "unauthorized")


@pytest.mark.usefixtures("platform")
def test_a_new_tag_of_the_agent_after_the_deletion_of_the_account_is_no_failure(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    admin: Api,
    monkeypatch: pytest.MonkeyPatch,
):
    provider = {"name": "Claude", "kind": "claude-cli", "model": "sonnet"}
    assert admin.post("/api/v1/admin/agent-providers", json=provider).status_code == 201
    account = make_user()
    api = as_user(account)
    _upload(api)
    execute_sql(services, "UPDATE users SET tag_mode = 'auto', tag_new_limit = 3 WHERE id = :id", id=account.user_id)
    run_gpu(services.settings)
    broken: list[str] = []  # the worker's loggers do not reach `caplog`
    monkeypatch.setattr(worker.log, "exception", lambda message, *_: broken.append(message))
    gate = Gate(monkeypatch, fields, "call_agent_step", after=True)
    agents = FakeAgents(replies={"fields": ['{"tags": ["new"]}']})
    _, deleted = overlapping(
        services,
        gate,
        lambda: run_cpu(services.settings, agents),
        lambda: api.post("/api/v1/me/delete", json={"password": PASSWORD}),
    )
    assert deleted.status_code == 204, deleted.text
    assert agents.of("fields")
    assert broken == []


@pytest.mark.parametrize("edit", ["field", "mcp", "agent"])
def test_a_tag_deleted_while_an_edit_adopts_it_does_not_come_back(  # noqa: PLR0913, PLR0917
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    edit: str,
):
    account = make_user()
    api = as_user(account)
    token = api.pat("recordings:write").token
    assert token is not None
    recording = _upload(api, tags=["gone"])
    rid = recording["id"]
    field = next(item["id"] for item in api.get("/api/v1/fields").json()["items"] if item["builtin"] == "tags")

    async def add_a_tag() -> None:
        engine = make_engine(services.settings.database_url)
        try:
            async with user_tx(engine, account.user_id) as conn:
                assert await edit_tags(conn, account.user_id, UUID(rid), add=["kept"], remove=[])
        finally:
            await engine.dispose()

    edits = {
        "field": lambda: api.put(f"/api/v1/recordings/{rid}/fields/{field}", json={"value": ["gone"]}),
        # The same field twice: by its name and by its id.
        "mcp": lambda: _mcp_update(client, token, recording_id=rid, tags=["gone"], fields={field: ["gone"]}),
        "agent": lambda: run(add_a_tag()),
    }
    delete = f"/api/v1/tags/{_tag_id(api, 'gone')}"
    gate = Gate(monkeypatch, tags, "catalog", after=True)
    _, deleted = overlapping(services, gate, edits[edit], lambda: api.delete(delete))
    assert deleted.status_code == 204, deleted.text
    _assert_gone(api, recording, *(["kept"] if edit == "agent" else []))


def test_an_edit_of_tags_and_the_deletions_of_the_tag_and_of_the_recording_do_not_deadlock(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    api = as_user(make_user())
    url = f"/api/v1/recordings/{_upload(api, tags=['gone'])['id']}"
    delete = f"/api/v1/tags/{_tag_id(api, 'gone')}"
    adopting = Gate(monkeypatch, tags, "catalog", after=True)
    locked = Gate(monkeypatch, recording_routes, "get_visible")
    with ThreadPoolExecutor(3) as pool:
        requests = [pool.submit(api.patch, url, json={"tags": ["gone"]})]
        try:
            for gate, path in ((adopting, delete), (locked, url)):
                assert gate.reached.wait(30)
                requests.append(pool.submit(api.delete, path))
                finished_or_blocked(services, requests[-1])
                gate.release.set()
        finally:
            adopting.release.set()
            locked.release.set()
        assert [request.result(30).status_code for request in requests] == [200, 204, 204]
    assert "gone" not in {item["name"] for item in api.get("/api/v1/tags").json()["items"]}


@pytest.mark.usefixtures("platform")
def test_a_tag_deleted_while_the_agent_works_does_not_come_back(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    admin: Api,
    monkeypatch: pytest.MonkeyPatch,
):
    provider = {"name": "Claude", "kind": "claude-cli", "model": "sonnet"}
    assert admin.post("/api/v1/admin/agent-providers", json=provider).status_code == 201
    account = make_user()
    api = as_user(account)
    recording = _upload(api)
    ids = {name: api.post("/api/v1/tags", json={"name": name}).json()["id"] for name in ("gone", "Stays")}
    execute_sql(services, "UPDATE users SET tag_mode = 'auto', tag_new_limit = 3 WHERE id = :id", id=account.user_id)
    run_gpu(services.settings)
    gate = Gate(monkeypatch, fields, "call_agent_step", after=True)
    agents = FakeAgents(replies={"fields": ['{"tags": ["gone", "stays", "new"]}']})
    _, deleted = overlapping(
        services,
        gate,
        lambda: run_cpu(services.settings, agents),
        lambda: api.delete(f"/api/v1/tags/{ids['gone']}"),
    )
    assert deleted.status_code == 204, deleted.text
    _assert_gone(api, recording, "Stays", "new")


def _collections_left(api: Api) -> set[str]:
    return {cid for item in api.get("/api/v1/recordings").json()["items"] for cid in item["collection_ids"]}


@pytest.mark.parametrize("edit", ["patch", "agent-adds", "agent-removes", "upload"])
def test_a_collection_deleted_during_an_edit_is_left_on_no_recording(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    edit: str,
):
    account = make_user()
    api = as_user(account)
    gone, kept = (api.post("/api/v1/collections", json={"name": name}).json()["id"] for name in ("gone", "kept"))
    rid = _upload(api, collection_ids=[gone, kept] if edit == "agent-removes" else [kept])["id"]

    async def by_the_agent(**changes: list[UUID]) -> None:
        engine = make_engine(services.settings.database_url)
        try:
            async with user_tx(engine, account.user_id) as conn:
                assert await edit_collections(conn, account.user_id, UUID(rid), **{"add": [], "remove": [], **changes})
        finally:
            await engine.dispose()

    # Each is held after its last read of the collections or of the recording, before it writes.
    edits = {
        "patch": lambda: api.patch(f"/api/v1/recordings/{rid}", json={"collection_ids": [gone, kept]}),
        "agent-adds": lambda: run(by_the_agent(add=[UUID(gone)])),
        "agent-removes": lambda: run(by_the_agent(remove=[UUID(kept)])),
        "upload": lambda: _upload(api, 600, collection_ids=[gone]),
    }
    held = {"patch": (recording_routes, "recording_period"), "upload": (upload_routes, "lock_owner_uploads")}
    gate = Gate(monkeypatch, *held.get(edit, (operations, "get_visible")), after=True)
    _, deleted = overlapping(services, gate, edits[edit], lambda: api.delete(f"/api/v1/collections/{gone}"))
    assert deleted.status_code == 204, deleted.text
    assert _collections_left(api) == (set() if edit == "agent-removes" else {kept})


@pytest.mark.usefixtures("platform")
def test_a_collection_deleted_while_the_agent_works_is_left_on_no_recording(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    admin: Api,
    monkeypatch: pytest.MonkeyPatch,
):
    provider = {"name": "Claude", "kind": "claude-cli", "model": "sonnet"}
    assert admin.post("/api/v1/admin/agent-providers", json=provider).status_code == 201
    api = as_user(make_user())
    rule = {"instructions": "All of them.", "auto_assign": True}
    gone, kept = (
        api.post("/api/v1/collections", json={"name": name, **rule}).json()["id"] for name in ("gone", "kept")
    )
    _upload(api)
    run_gpu(services.settings)
    gate = Gate(monkeypatch, fields, "call_agent_step", after=True)
    agents = FakeAgents(replies={"fields": ['{"colecoes": ["C1", "C2"]}']})
    _, deleted = overlapping(
        services,
        gate,
        lambda: run_cpu(services.settings, agents),
        lambda: api.delete(f"/api/v1/collections/{gone}"),
    )
    assert deleted.status_code == 204, deleted.text
    assert _collections_left(api) == {kept}


def test_two_requests_that_register_the_same_tags_do_not_deadlock(
    make_user: Callable[..., Account], services: Services
):
    owner = make_user().user_id

    async def register(conn: AsyncConnection, names: list[str]) -> None:
        await adopt(conn, owner, names)
        await conn.commit()

    async def go() -> None:
        engine = make_engine(services.settings.database_url)
        try:
            async with engine.connect() as first, engine.connect() as second, engine.connect() as holder:
                # Both wait at the tag in the middle, each past the one the other wants next.
                await adopt(holder, owner, ["middle"])
                pids = [(await conn.execute(text("SELECT pg_backend_pid()"))).scalar_one() for conn in (first, second)]
                both = asyncio.gather(
                    register(first, ["one", "middle", "two"]),
                    register(second, ["two", "middle", "one"]),
                    return_exceptions=True,
                )
                waiting = text("SELECT count(DISTINCT pid) FROM pg_locks WHERE NOT granted AND pid = ANY(:pids)")
                async with engine.connect() as watch, asyncio.timeout(20):
                    while (await watch.execute(waiting, {"pids": pids})).scalar_one() < len(pids):  # noqa: ASYNC110
                        await asyncio.sleep(0.01)
                await holder.rollback()
                assert await both == [None, None]
        finally:
            await engine.dispose()

    run(go())


# --- what changes while the server works -----------------------------------------------------------------


@pytest.mark.parametrize("artifact", ["transcript.raw.json", "speaker_embeddings.json"])
def test_a_slow_bucket_does_not_hold_the_other_writes_of_the_account(  # noqa: PLR0913, PLR0917
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    admin: Api,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    artifact: str,
):
    api = as_user(make_user())
    admin.patch("/api/v1/admin/settings", json={"voice_identification": {"enabled": True}})
    arriving = _upload(api, seconds=CALL_MS // 1000)
    run_gpu(services.settings)
    dated, deleted = _upload(api, 1000), _upload(api, 2000)
    named = {kind: api.post(f"/api/v1/{kind}", json={"name": "one"}).json()["id"] for kind in ("collections", "tags")}
    named["people"] = api.post("/api/v1/people", json={"name": "One"}).json()["id"]
    requests = {
        "date": lambda: api.patch(f"/api/v1/recordings/{dated['id']}", json={"recorded_at": _at(3000)}),
        "deletion": lambda: api.delete(f"/api/v1/recordings/{deleted['id']}"),
    } | {
        kind: lambda url=f"/api/v1/{kind}/{which}": api.patch(url, json={"name": "Renamed"})
        for kind, which in named.items()
    }
    gate = Gate(monkeypatch, Storage, "read_json", lambda _storage, key: key.endswith(artifact))
    waited = []
    with ThreadPoolExecutor(len(requests) + 1) as pool:
        ingest = pool.submit(run_cpu, services.settings)
        try:
            assert gate.reached.wait(30)
            for name, request in requests.items():
                answer = pool.submit(request)
                finished_or_blocked(services, answer)
                if not answer.done():
                    waited.append(name)
        finally:
            gate.release.set()
        ingest.result(60)
    assert waited == []
    assert _recording(api, arriving)["status"] == "transcribed"


def test_the_suggestions_follow_an_edit_made_during_the_matching(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    api = as_user(make_user())
    turns = captions(api, services, EVERYONE)
    recording = transcribed_call(api, services)
    talk = {speaker["id"]: speaker["talk_ms"] for speaker in speakers_of(api, recording)}
    most, *_, least = sorted(talk, key=lambda speaker: -talk[speaker])
    merge = f"/api/v1/transcripts/{recording['transcript_id']}/speakers/merge"
    gate = Gate(monkeypatch, meeting_tracks, "_hear", after=True)
    applied, edited = overlapping(
        services,
        gate,
        unclosed_track(api, turns, title=None),
        lambda: api.post(merge, json={"source_speaker_ids": [most], "target_speaker_id": least}),
    )
    assert (applied.status_code, edited.status_code) == (200, 200), (applied.text, edited.text)
    fresh = api.get(send_track(api, turns, title=None)).json()["speakers"]
    assert {item["speaker_id"]: item["name"] for item in fresh}[least] == EVERYONE[most]
    assert applied.json()["speakers"] == fresh


@pytest.mark.usefixtures("platform")
def test_the_title_of_a_meeting_applied_while_the_agent_writes_stays(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    admin: Api,
    monkeypatch: pytest.MonkeyPatch,
):
    provider = {"name": "Claude", "kind": "claude-cli", "model": "sonnet"}
    assert admin.post("/api/v1/admin/agent-providers", json=provider).status_code == 201
    api = as_user(make_user())
    recording = upload_file(api, audio_bytes(900), recorded_at=RECORDED_AT, source="desktop", duration_ms=60_000)
    run_gpu(services.settings)
    reads: list[int] = []

    def last_read(*_: Any) -> bool:  # noqa: ANN401
        reads.append(1)
        return len(reads) == 2

    gate = Gate(monkeypatch, fields, "eligible_fields", last_read, after=True)
    agents = FakeAgents(replies={"fields": ['{"titulo": "Written by the agent"}']})
    close = unclosed_track(api, [turn_of("Nobody Known", 0, 59_000)], title="Project weekly")
    _, closed = overlapping(services, gate, lambda: run_cpu(services.settings, agents), close)
    assert closed.status_code == 200, closed.text
    # The subject in the pattern of the agenda type, which the agent chose too.
    assert _recording(api, recording)["title"].endswith("Project weekly")
