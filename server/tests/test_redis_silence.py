"""No request waits with no limit for a silent Redis, and what a commit left undone comes back (holetz/eclume#863).

The app keeps the pool the server builds (`Queue.connect`), reached through a proxy that goes silent: at one
command, or for every command from the start on (a new connection is accepted and never answered).
"""

# ruff: noqa: F401, F811 — `transcribed_account` is a fixture imported from the outage tests
from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
from arq.connections import ArqRedis
from redis.exceptions import RedisError
from sqlalchemy import text

from eclume_engines import rpc
from eclume_server import agent_actions, dictation, quotas, upload_completion
from eclume_server.db import session
from eclume_server.problems import ApiProblemError
from eclume_server.queue import AGENT_QUEUE, DEFAULT_QUEUE, Queue, _limit_silence
from eclume_server.quotas import agent_requests_used, refund_agent_request, take_agent_request
from eclume_server.resume import resume
from eclume_server.storage_deletions import drain, reconcile
from eclume_server_testing.api import PASSWORD
from eclume_server_testing.fakes import run_cpu
from eclume_server_testing.tracks import captions, transcribed_call, unclosed_track
from test_agent_actions import _confirmed_regeneration
from test_dictation import TEMPLATES
from test_previews import CLIENT
from test_redis_outage import (
    CLAUDE,
    ENQUEUE,
    SLOW_LIMIT_S,
    SLOW_REPLY_S,
    _Account,
    _checked_out,
    _ends,
    _Proxy,
    _redis_run,
    transcribed_account,
)
from test_splits import AT_MS, _settled

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from fastapi.testclient import TestClient

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

BOUND_S = quotas.REDIS_TIMEOUT_S + 3
WAV = {"content-type": "audio/wav"}


def _come_back(proxy: _Proxy) -> None:
    """Redis answers again, on new connections."""
    proxy.trouble, proxy.troubled, proxy.at = "", False, b""


async def _settle_refunds() -> None:
    async with asyncio.timeout(3 * BOUND_S):
        await asyncio.gather(*list(quotas._late_refunds))  # noqa: SLF001


def _go_silent(client: TestClient, proxy: _Proxy) -> None:
    """From now on nothing is answered; new connections are accepted and stay mute."""
    proxy.trouble, proxy.troubled = "hangs", True
    client.portal.call(client.app.state.ctx.queue.pool.connection_pool.disconnect)  # type: ignore[attr-defined]


@contextmanager
def server_redis(client: TestClient, delay: float = 0.0, *, silent: bool = False, **point: Any) -> Iterator[_Proxy]:  # noqa: ANN401
    """The app talks to its own Redis through a `_Proxy`, on a pool built as at start-up.

    `silent`: nothing is answered. `at=`: silent from the command that carries these bytes on.
    """
    ctx = client.app.state.ctx  # type: ignore[attr-defined]
    real = ctx.queue.pool
    options = real.connection_pool.connection_kwargs
    proxy = _Proxy(options["port"], delay, "hangs" if point else "", **point)
    through = client.portal.call(Queue.connect, f"redis://127.0.0.1:{proxy.port}/{options['db']}")  # type: ignore[attr-defined]
    ctx.queue.pool = through.pool
    try:
        if silent:
            _go_silent(client, proxy)
        yield proxy
        _come_back(proxy)  # a refund still going on in the background lands now
        client.portal.call(_settle_refunds)  # type: ignore[attr-defined]
        assert not through.pool.connection_pool._in_use_connections, "a connection to Redis is still held"  # noqa: SLF001
    finally:
        ctx.queue.pool = real
        client.portal.call(through.close)  # type: ignore[attr-defined]
        proxy.close()


def _resume(services: Services) -> list[str]:
    """One pass of `resume_pipelines`, ten minutes from now."""

    async def go(redis: ArqRedis) -> list[str]:
        engine = session.make_engine(services.settings.database_url)
        try:
            return await resume(engine, redis, datetime.now(UTC) + timedelta(minutes=10), limit=10_000)
        finally:
            await engine.dispose()

    return _redis_run(services, go)


def _has_job(services: Services, job_id: str) -> bool:
    return bool(_redis_run(services, lambda redis: redis.exists(f"arq:job:{job_id}")))


def _value(services: Services, query: str, **params: Any) -> Any:  # noqa: ANN401
    async def go(conn: Any) -> Any:  # noqa: ANN401
        return (await conn.execute(text(query), params)).scalar()

    from eclume_server_testing.harness import run  # noqa: PLC0415

    return run(services.sql(go))


def _is_refused(response: Any) -> bool:  # noqa: ANN401
    return response.status_code == 500 and response.json()["code"] == "internal_error"


def _user(as_user: Callable[[Account], Api], make_user: Callable[..., Account]) -> Api:
    return as_user(make_user())


# --- after a committed change -------------------------------------------------------------------------


def test_a_split_is_answered_queued_and_the_resume_puts_its_job_back(
    client: TestClient, as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = _user(as_user, make_user)
    recording = _settled(services, api, seed=f"863-{uuid4()}")
    url = f"/api/v1/recordings/{recording['id']}/split"
    with server_redis(client, at=ENQUEUE):
        response = _ends(client, lambda: api.post(url, json={"at_ms": AT_MS}))
    assert (response.status_code, response.json()["state"]) == (202, "queued"), response.text
    split = response.json()
    assert not _has_job(services, f"split:{split['id']}")
    assert f"{split['id']}: split" in _resume(services)
    assert _redis_run(services, lambda redis: redis.zscore(DEFAULT_QUEUE, f"split:{split['id']}"))
    run_cpu(services.settings)
    assert api.get(f"/api/v1/recording-splits/{split['id']}").json()["state"] == "done"


@pytest.mark.parametrize("how", ["continue", "naming-off", "speakers", "track"])
def test_a_released_chain_is_answered_and_the_resume_puts_it_back(
    client: TestClient,
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    how: str,
):
    api = _user(as_user, make_user)
    names = {"S1": "Alex Example", "S2": "Sam Sample", "S3": "Kim Case"}
    turns = captions(api, services, names)
    people = {speaker: api.post("/api/v1/people", json={"name": name}).json()["id"] for speaker, name in names.items()}
    api.patch("/api/v1/me/speaker-naming", json={"required": True})
    recording = transcribed_call(api, services, seed=f"863-{how}-{uuid4()}")
    assert recording["awaiting"] == "speakers"
    rid, tid = recording["id"], recording["transcript_id"]
    link = f"/api/v1/transcripts/{tid}/speakers"
    if how == "speakers":  # the last name releases; the others are given with Redis up
        for speaker in ("S1", "S2"):
            assert api.patch(f"{link}/{speaker}", json={"person_id": people[speaker]}).status_code == 200
    requests = {
        "continue": lambda: api.post(f"/api/v1/recordings/{rid}/continue"),
        "naming-off": lambda: api.patch("/api/v1/me/speaker-naming", json={"required": False}),
        "speakers": lambda: api.patch(f"{link}/S3", json={"person_id": people["S3"]}),
        "track": unclosed_track(api, turns, title=None) if how == "track" else None,
    }
    job = f"detect_agenda_type:{rid}:1"
    with server_redis(client, at=ENQUEUE):
        response = _ends(client, requests[how])
    assert response.status_code == 200, response.text
    assert api.get(f"/api/v1/recordings/{rid}").json()["awaiting"] is None
    assert not _has_job(services, job)
    assert f"{rid}: detect_agenda_type" in _resume(services)
    assert _has_job(services, job)


def test_a_change_of_agenda_type_is_answered_and_the_resume_puts_the_summary_back(
    client: TestClient, transcribed_account: _Account, services: Services
):
    api, rid = transcribed_account.api, transcribed_account.recording_id
    current = api.get(f"/api/v1/recordings/{rid}").json()["agenda_type"]
    other = next(
        item["id"]
        for item in api.get("/api/v1/agenda-types").json()["items"]
        if item["id"] != (current or {}).get("id")
    )
    with server_redis(client, at=ENQUEUE):
        response = _ends(client, lambda: api.patch(f"/api/v1/recordings/{rid}", json={"agenda_type_id": other}))
    assert response.status_code == 200, response.text
    query = "SELECT id FROM summaries WHERE transcript_id = :t AND status = 'queued'"
    summary = _value(services, query, t=transcribed_account.transcript_id)
    assert summary is not None
    assert not _has_job(services, f"summarize:{summary}")
    assert f"{summary}: summarize" in _resume(services)
    assert _has_job(services, f"summarize:{summary}")


@pytest.mark.parametrize("who", ["account", "platform"])
def test_voice_switched_off_is_answered_and_the_reconciliation_removes_the_files(  # noqa: PLR0913, PLR0917
    client: TestClient,
    admin: Api,
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    who: str,
):
    api = _user(as_user, make_user)
    recording = _settled(services, api, seed=f"863-voice-{uuid4()}")
    ctx = client.app.state.ctx  # type: ignore[attr-defined]
    left = f"recordings/{recording['id']}/r1/speaker_embeddings.json"
    client.portal.call(ctx.storage.put_object, left, b"{}", "application/json")  # type: ignore[attr-defined]

    async def sweep() -> list[str]:
        engine = session.make_engine(services.settings.database_url)
        try:
            await reconcile(engine, ctx.storage)
            while await drain(engine, ctx.storage, datetime.now(UTC) + timedelta(hours=2)):
                pass
            return await ctx.storage.list_keys(f"recordings/{recording['id']}/")
        finally:
            await engine.dispose()

    assert admin.patch("/api/v1/admin/settings", json={"voice_identification": {"enabled": True}}).status_code == 200
    assert left in client.portal.call(sweep), "kept while the account keeps samples"  # type: ignore[attr-defined]
    requests = {
        "account": lambda: api.patch("/api/v1/me/voice-assignment", json={"keep_samples": False}),
        "platform": lambda: admin.patch("/api/v1/admin/settings", json={"voice_identification": {"enabled": False}}),
    }
    with server_redis(client, at=b"purge_embedding_objects"):
        response = _ends(client, requests[who])
    assert response.status_code == 200, response.text
    assert left not in client.portal.call(sweep)  # type: ignore[attr-defined]


def test_the_lock_of_a_complete_is_renewed_again_after_redis_went_silent_once(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    ctx = client.app.state.ctx  # type: ignore[attr-defined]
    monkeypatch.setattr(upload_completion, "COMPLETING_RENEW_S", 0.05)
    real = ctx.queue.pool.expire
    renewals: list[int] = []

    async def expire(*args: Any) -> Any:  # noqa: ANN401
        renewals.append(1)
        if len(renewals) == 1:
            raise RedisError("silent")
        return await real(*args)

    monkeypatch.setattr(ctx.queue.pool, "expire", expire)

    async def complete() -> None:
        async with upload_completion._completing(ctx.queue.pool, uuid4()):  # noqa: SLF001
            await asyncio.sleep(0.3)

    client.portal.call(complete)  # type: ignore[attr-defined]
    assert len(renewals) > 1


def test_a_refund_reaches_a_redis_that_comes_back_after_a_silence(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(quotas, "REFUND_TIMEOUT_S", 0.3)
    owner = uuid4()
    with server_redis(client) as proxy:
        pool = client.app.state.ctx.queue.pool  # type: ignore[attr-defined]
        token = client.portal.call(take_agent_request, pool, owner, None)  # type: ignore[attr-defined]
        _go_silent(client, proxy)
        client.portal.call(refund_agent_request, pool, owner, token)  # type: ignore[attr-defined]

        timer = threading.Timer(quotas.REDIS_TIMEOUT_S + 1, _come_back, [proxy])
        timer.start()
        client.portal.call(_settle_refunds)  # type: ignore[attr-defined]
        timer.join()
        assert client.portal.call(agent_requests_used, pool, owner) == 0  # type: ignore[attr-defined]


# --- before any change --------------------------------------------------------------------------------


@pytest.mark.parametrize("point", ["user_fail", "known"])
def test_the_login_failure_counters_refuse_or_let_the_right_password_in(
    client: TestClient, make_user: Callable[..., Account], point: str
):
    account = make_user()
    right = {"email": account.email, "password": PASSWORD}
    wrong = {"email": account.email, "password": "not the password"}

    def sign_in(body: dict[str, str]) -> Any:  # noqa: ANN401
        return client.post("/api/v1/auth/login", json=body)

    if point == "user_fail":  # the check before the password
        with server_redis(client, at=b"eclume:rl:user_fail"):
            assert _is_refused(_ends(client, lambda: sign_in(right)))
        return
    with server_redis(client, at=b"INCRBY"):  # the failure that cannot be counted
        assert _is_refused(_ends(client, lambda: sign_in(wrong)))
    with server_redis(client, at=b"ZADD"):  # the success that cannot be noted
        assert _ends(client, lambda: sign_in(right)).status_code == 204


def test_the_admin_login_counters_refuse_in_time(client: TestClient):
    body = {"email": "nobody@example.com", "password": PASSWORD}
    with server_redis(client, at=b"eclume:rl:admin_fail"):
        assert _is_refused(_ends(client, lambda: client.post("/api/v1/admin/auth/login", json=body)))


def _signup(client: TestClient, email: str) -> Any:  # noqa: ANN401
    from test_signup import _body  # noqa: PLC0415

    return client.post("/api/v1/auth/signup", json=_body(email=email))


@pytest.mark.parametrize("point", [b"eclume:rl:signup_day", b"ZADD"], ids=["ceiling", "count"])
def test_a_signup_whose_counter_does_not_answer_creates_no_account(
    client: TestClient, services: Services, point: bytes
):
    _redis_run(services, lambda redis: redis.delete("eclume:rl:signup_day:testclient"))
    email = f"{uuid4()}@example.com"
    with server_redis(client, at=point):
        assert _is_refused(_ends(client, lambda: _signup(client, email)))
    assert _value(services, "SELECT count(*) FROM users WHERE email = :e", e=email) == 0
    client.cookies.clear()


def test_a_signup_that_creates_no_account_does_not_count(client: TestClient, services: Services):
    key = "eclume:rl:signup_day:testclient"
    _redis_run(services, lambda redis: redis.delete(key))
    email = f"{uuid4()}@example.com"
    assert _signup(client, email).status_code == 204
    client.cookies.clear()
    assert _signup(client, email).status_code == 409
    assert _redis_run(services, lambda redis: redis.zcard(key)) == 1


@pytest.fixture
def agent_user(admin: Api, as_user: Callable[[Account], Api], make_user: Callable[..., Account]) -> Api:
    assert admin.post("/api/v1/admin/agent-providers", json=CLAUDE).status_code == 201
    return as_user(make_user())


QUESTIONS = {
    "preview": ("/api/v1/fields/preview", {"field": CLIENT}),
    "chat": ("/api/v1/base-chat", {"message": "O que foi combinado?"}),
}


@pytest.mark.parametrize("point", ["silent", "enqueue"])
@pytest.mark.parametrize("what", ["preview", "chat"])
def test_a_preview_or_a_library_question_is_refused_saving_and_charging_nothing(
    client: TestClient, agent_user: Api, services: Services, what: str, point: str
):
    if what == "preview":
        transcribed_call(agent_user, services)
    url, body = QUESTIONS[what]
    options: dict[str, Any] = {"silent": True} if point == "silent" else {"at": ENQUEUE}
    for _ in range(3):  # a refused one must not hold one of the account's open places
        with server_redis(client, **options):
            response = _ends(client, lambda: agent_user.post(url, json=body))
        assert _is_refused(response), response.text
    assert agent_user.get("/api/v1/me/usage").json()["usage"]["agent_requests_24h"] == 0
    assert agent_user.post(url, json=body).status_code == 202


def test_simultaneous_requests_against_a_silent_redis_end_together(
    client: TestClient, as_user: Callable[[Account], Api], make_user: Callable[..., Account]
):
    api = _user(as_user, make_user)
    with server_redis(client, silent=True), ThreadPoolExecutor(4) as threads:
        reads = [threads.submit(api.get, f"/api/v1/previews/{uuid4()}") for _ in range(4)]
        _, pending = wait(reads, timeout=BOUND_S)
        assert not pending, f"{len(pending)} requests still wait for Redis"
    assert all(_is_refused(f.result()) for f in reads)


def _template(api: Api) -> str:
    return api.get(TEMPLATES).json()["items"][0]["id"]


@pytest.fixture
def dictating(admin: Api, as_user: Callable[[Account], Api], make_user: Callable[..., Account]) -> Api:
    provider = {**CLAUDE, "used_for": ["dictation"]}
    assert admin.post("/api/v1/admin/agent-providers", json=provider).status_code == 201
    return as_user(make_user())


@pytest.mark.parametrize("what", ["clip", "rewrite", "warm-up"])
def test_a_dictation_against_a_redis_that_goes_silent_is_refused_and_not_charged(
    client: TestClient, dictating: Api, what: str
):
    api = dictating
    template = _template(api)
    requests = {
        "clip": (b"SUBSCRIBE", lambda: api.post("/api/v1/dictation/transcriptions", content=b"RIFF", headers=WAV)),
        "rewrite": (
            b"SUBSCRIBE",
            lambda: api.post("/api/v1/dictation/rewrite", json={"template_id": template, "text": "oi"}),
        ),
        "warm-up": (b"eclume:gpu:health", lambda: api.post("/api/v1/dictation/warm-up")),
    }
    at, request = requests[what]
    with server_redis(client, at=at):
        response = _ends(client, request)
    assert _is_refused(response), response.text
    assert api.get("/api/v1/me/usage").json()["usage"]["agent_requests_24h"] == 0


def test_a_transcribed_clip_is_answered_when_its_warm_up_mark_cannot_be_cleared(
    client: TestClient, dictating: Api, monkeypatch: pytest.MonkeyPatch
):
    async def call(*_args: Any, **_kwargs: Any) -> dict[str, Any]:  # noqa: ANN401
        return {"ok": True, "text": "oi", "language": "pt", "duration_ms": 100}

    monkeypatch.setattr(dictation.rpc, "call", call)
    with server_redis(client, at=b"eclume:dictation:warmed"):
        response = _ends(
            client, lambda: dictating.post("/api/v1/dictation/transcriptions", content=b"RIFF", headers=WAV)
        )
    assert (response.status_code, response.json()["text"]) == (200, "oi"), response.text


def test_the_health_screen_says_redis_is_down(client: TestClient, admin: Api):
    with server_redis(client, silent=True):
        response = _ends(client, lambda: admin.get("/api/v1/admin/health"), waits=3)
    assert response.status_code == 200, response.text
    health = response.json()
    assert next(s["status"] for s in health["services"] if s["name"] == "redis") == "down"
    assert (health["queues"], health["queue"]["queued"]) == ([], 0)
    assert [q["name"] for q in admin.get("/api/v1/admin/health").json()["queues"]] == [
        "eclume:gpu",
        "eclume:default",
        "eclume:agents",
    ]


# --- a slow Redis that answers ------------------------------------------------------------------------


def test_a_slow_redis_that_answers_serves_every_request(
    client: TestClient, transcribed_account: _Account, services: Services, monkeypatch: pytest.MonkeyPatch
):
    account, api = transcribed_account, transcribed_account.api
    recording = _settled(services, api, seed=f"863-slow-{uuid4()}")
    email = _value(services, "SELECT email FROM users WHERE id = :u", u=account.user_id)
    summaries = f"/api/v1/transcripts/{account.transcript_id}/summaries"
    requests = [
        (204, lambda: client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})),
        (202, lambda: api.post("/api/v1/base-chat", json={"message": "O que foi combinado?"})),
        (202, lambda: api.post("/api/v1/fields/preview", json={"field": CLIENT})),
        (202, lambda: api.post(summaries, json={})),
        (202, lambda: api.post(f"/api/v1/recordings/{recording['id']}/split", json={"at_ms": AT_MS})),
    ]
    monkeypatch.setattr(quotas, "REDIS_TIMEOUT_S", SLOW_LIMIT_S)
    for status, request in requests:
        with server_redis(client, SLOW_REPLY_S) as proxy:
            response = _ends(client, request, waits=20)
        assert response.status_code == status, response.text
        assert proxy.replies > 1, "the request did not go through the slow Redis"
    split = response.json()
    assert _has_job(services, f"split:{split['id']}")
    client.cookies.clear()


# --- the worker ---------------------------------------------------------------------------------------


def _run_action_through(client: TestClient, services: Services, action_id: str, back_after: float | None = None) -> str:
    """The `agent_action` job on a worker's pool that goes silent at its first enqueue."""
    options = client.app.state.ctx.queue.pool.connection_pool.connection_kwargs  # type: ignore[attr-defined]
    proxy = _Proxy(options["port"], trouble="hangs", at=ENQUEUE)

    async def go() -> str:
        engine = session.make_engine(services.settings.database_url)
        redis = ArqRedis(host="127.0.0.1", port=proxy.port, db=options["db"])
        try:
            async with asyncio.timeout(30):
                return await agent_actions.run_agent_action_job({"engine": engine, "redis": redis}, action_id)
        finally:
            await redis.aclose()
            await engine.dispose()

    timer = threading.Timer(back_after, _come_back, [proxy]) if back_after else None
    try:
        if timer:
            timer.start()
        return client.portal.call(go)  # type: ignore[attr-defined]
    finally:
        if timer:
            timer.cancel()
        proxy.close()


def test_an_agent_action_goes_on_when_the_enqueue_of_its_summary_is_lost(
    client: TestClient, transcribed_account: _Account, services: Services
):
    api = transcribed_account.api
    action_id = _confirmed_regeneration(api, services, transcribed_account.recording_id)
    assert _run_action_through(client, services, action_id) == "done"
    assert api.get(f"/api/v1/agent/actions/{action_id}").json()["status"] == "done"
    query = "SELECT id FROM summaries WHERE transcript_id = :t AND status = 'queued'"
    summary = _value(services, query, t=transcribed_account.transcript_id)
    assert not _has_job(services, f"summarize:{summary}")
    assert f"{summary}: summarize" in _resume(services)
    assert _has_job(services, f"summarize:{summary}")


def test_an_agent_action_reschedules_itself_once_redis_answers_again(
    client: TestClient, transcribed_account: _Account, services: Services, monkeypatch: pytest.MonkeyPatch
):
    api = transcribed_account.api
    action_id = _confirmed_regeneration(api, services, transcribed_account.recording_id)
    summaries = f"/api/v1/transcripts/{transcribed_account.transcript_id}/summaries"
    for _ in range(quotas.MAX_OPEN_SUMMARIES):
        assert api.post(summaries, json={}).status_code == 202
    monkeypatch.setattr(agent_actions, "RESCHEDULE_RETRY_S", 0.2, raising=False)
    outcome = _run_action_through(client, services, action_id, back_after=quotas.REDIS_TIMEOUT_S + 1)
    assert outcome == "reagendada: resumos em aberto no teto"
    job = f"agent_action:{action_id}:1"
    assert _redis_run(services, lambda redis: redis.zscore(AGENT_QUEUE, job))
    assert api.get(f"/api/v1/agent/actions/{action_id}").json()["status"] == "running"
    _redis_run(services, lambda redis: redis.zrem(AGENT_QUEUE, job))
    assert _checked_out(client) == 0


def test_a_rewrite_already_sent_ends_when_redis_goes_silent(
    client: TestClient, dictating: Api, monkeypatch: pytest.MonkeyPatch
):
    template = _template(dictating)
    monkeypatch.setattr(dictation, "rewrite_wait", lambda *_: 30)  # the silence ends it, not this deadline
    with server_redis(client) as proxy:

        async def heard(*_args: Any) -> None:  # noqa: ANN401 — the request is out, and Redis stops answering
            proxy.trouble, proxy.troubled = "hangs", True

        monkeypatch.setattr(rpc, "_deliver", heard)
        body = {"template_id": template, "text": "oi"}
        response = _ends(client, lambda: dictating.post("/api/v1/dictation/rewrite", json=body), waits=6)
    assert (response.status_code, response.json()["code"]) == (500, "internal_error"), response.text


@pytest.mark.parametrize("cut", ["silence-limit", "cancel"])
def test_a_write_redis_stops_reading_leaves_no_connection_open(cut: str, monkeypatch: pytest.MonkeyPatch):
    opened: list[asyncio.StreamWriter] = []
    real = asyncio.open_connection

    async def opening(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        reader, writer = await real(*args, **kwargs)
        opened.append(writer)
        return reader, writer

    async def work() -> list[int]:
        held: list[asyncio.StreamWriter] = []
        done = asyncio.Event()

        async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            held.append(writer)
            await reader.readuntil(b"LIB-VER")  # the handshake, and then nothing more is read
            writer.write(b"+OK\r\n+OK\r\n")
            writer.transport.pause_reading()
            await done.wait()
            writer.transport.abort()

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        redis = ArqRedis(host="127.0.0.1", port=server.sockets[0].getsockname()[1])
        await _limit_silence(redis, 2.0 if cut == "silence-limit" else 30.0)
        monkeypatch.setattr(asyncio, "open_connection", opening)
        with pytest.raises((RedisError, TimeoutError)):
            async with asyncio.timeout(None if cut == "silence-limit" else 1.0):
                await redis.publish("c", b"x" * (10 << 20))  # more than the kernel takes unread
        await asyncio.sleep(0.5)
        still_open = [w.get_extra_info("socket").fileno() for w in opened]
        done.set()
        await redis.connection_pool.disconnect()
        server.close()
        return still_open

    assert asyncio.run(work()) == [-1]


async def _transcribed(*_args: Any) -> dict[str, Any]:  # noqa: ANN401
    return {"text": "oi", "language": "pt", "duration_ms": 1000}


def test_a_clip_keeps_its_text_when_redis_goes_silent_during_the_rewrite(
    client: TestClient, dictating: Api, monkeypatch: pytest.MonkeyPatch
):
    template = _template(dictating)
    monkeypatch.setattr(dictation, "rewrite_wait", lambda *_: 30)
    monkeypatch.setattr(dictation, "transcribe", _transcribed)
    with server_redis(client) as proxy:

        async def heard(*_args: Any) -> None:  # noqa: ANN401
            proxy.trouble, proxy.troubled = "hangs", True

        monkeypatch.setattr(rpc, "_deliver", heard)
        url = f"/api/v1/dictation/transcriptions?template_id={template}"
        response = _ends(client, lambda: dictating.post(url, content=b"RIFF", headers=WAV), waits=6)
    assert response.status_code == 200, response.text
    assert (response.json()["text"], response.json()["rewrite_error"]) == ("oi", "rewrite_unavailable")


def test_a_clip_says_the_rewrite_is_unavailable_when_redis_goes_silent_at_its_quota(
    client: TestClient, dictating: Api, monkeypatch: pytest.MonkeyPatch
):
    url = f"/api/v1/dictation/transcriptions?template_id={_template(dictating)}"
    monkeypatch.setattr(dictation, "transcribe", _transcribed)
    with server_redis(client, at=b"eclume:quota:agent"):
        response = _ends(client, lambda: dictating.post(url, content=b"RIFF", headers=WAV), waits=3)
    assert response.status_code == 200, response.text
    assert (response.json()["text"], response.json()["rewrite_error"]) == ("oi", "rewrite_unavailable")
    assert dictating.get("/api/v1/me/usage").json()["usage"]["agent_requests_24h"] == 0


def test_a_clip_whose_rewrite_fails_for_another_reason_keeps_the_code_of_that_error(
    client: TestClient, dictating: Api, monkeypatch: pytest.MonkeyPatch
):
    async def broken(*_args: Any) -> str:  # noqa: ANN401
        raise ApiProblemError(500, "internal_error") from ValueError("not Redis")

    url = f"/api/v1/dictation/transcriptions?template_id={_template(dictating)}"
    monkeypatch.setattr(dictation, "transcribe", _transcribed)
    monkeypatch.setattr(dictation, "rewrite", broken)
    with server_redis(client):  # it answers: the error is not its own
        response = dictating.post(url, content=b"RIFF", headers=WAV)
    assert (response.status_code, response.json()["rewrite_error"]) == (200, "internal_error"), response.text
