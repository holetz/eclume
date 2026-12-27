"""A Redis that stops answering: the quota never holds the API's database pool (holetz/eclume#719).

The silent Redis is a bound socket nobody accepts from: the kernel completes the handshake and nothing ever
answers, which is what a hung server looks like to the client. It replaces the queue's pool of the session app
for the test.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import selectors
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib import import_module
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import pytest
from arq.connections import ArqRedis, RedisSettings, create_pool
from arq.jobs import Job
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy import text

from eclume_server import agent_actions, quotas
from eclume_server.auth import Principal
from eclume_server.db import session
from eclume_server.dictation import rewrite
from eclume_server.dispatch import dispatch_waiting
from eclume_server.problems import ApiProblemError, not_found
from eclume_server.queue import (
    AGENT_QUEUE,
    GPU_HEALTH_KEY,
    GPU_QUEUE,
    cancel_key,
    enqueue,
    progress_key,
    transcribe_job_id,
)
from eclume_server.queue_status import PACE_KEY
from eclume_server.quotas import agent_requests_used, refund_agent_request, take_agent_request
from eclume_server.stalled import reap
from eclume_server_testing.api import PASSWORD, audio_bytes, override_quotas, put_parts, upload_file
from eclume_server_testing.fakes import run_cpu, run_gpu, transcribed
from eclume_server_testing.harness import run
from eclume_server_testing.tracks import captions, transcribed_call, unclosed_track

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from fastapi.testclient import TestClient

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

POOL = session.API_POOL[0] + session.API_POOL[1]
CALLS = POOL + 6  # more simultaneous calls than the API pool holds
# What `/me` may take while the others hang: they hold nothing, so it only queues behind other DB work (a loaded
# machine, the admin list's queries) and never reads Redis. A full pool is far beyond it: the base keeps its
# connections for as long as Redis stays silent (`/me` never answers) and the pool's own wait is 30 s.
ANSWERS_IN_S = 5.0
REDIS_BOUND_S = quotas.REDIS_TIMEOUT_S  # what a request may wait for a Redis that does not answer


class _Silent:
    """A TCP port that completes the handshake and never answers."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(512)
        self.port = self.sock.getsockname()[1]

    def close(self) -> None:
        self.sock.close()


@contextmanager
def hung_redis(client: TestClient) -> Iterator[ArqRedis]:
    """The session app talks to a Redis that never answers, until the block ends (log in first: login uses Redis)."""
    ctx = client.app.state.ctx  # type: ignore[attr-defined]
    silent = _Silent()
    hung = ArqRedis(host="127.0.0.1", port=silent.port)
    real = ctx.queue.pool
    ctx.queue.pool = hung
    try:
        yield hung
    finally:
        ctx.queue.pool = real
        # Closing the clients ends the requests still waiting on the base, so the suite never hangs on them.
        client.portal.call(hung.aclose)  # type: ignore[attr-defined]
        silent.close()


def _checked_out(client: TestClient) -> int:
    return client.app.state.ctx.engine.pool.checkedout()  # type: ignore[attr-defined,no-any-return]


def _run_hung(client: TestClient, bystander: Api, request: Callable[[], Any]) -> list[Any]:
    """`CALLS` simultaneous `request()`s against the silent Redis; `/me` and the list must still answer at once.

    Returns the responses of the hung requests, every one of which must end on its own.
    """
    threads = ThreadPoolExecutor(CALLS + 4)
    try:
        hung = [threads.submit(request) for _ in range(CALLS)]
        time.sleep(0.5)  # let them reach Redis
        started = time.monotonic()
        probes = [threads.submit(bystander.get, "/api/v1/me"), threads.submit(bystander.get, "/api/v1/recordings")]
        _, pending = wait(probes, timeout=ANSWERS_IN_S + 3)
        assert not pending, "/me and the list are stuck behind the hung calls (the pool is full)"
        assert time.monotonic() - started < ANSWERS_IN_S
        assert [f.result().status_code for f in probes] == [200, 200]
        done, pending = wait(hung, timeout=8)
        assert not pending, f"{len(pending)} calls still hung after 8 s"
        results = [f.result() for f in done]
    finally:
        threads.shutdown(wait=False)  # a failing run must reach the fixture that closes the silent Redis
    assert _checked_out(client) == 0
    return results


def _is_counter_error(response: Any) -> bool:  # noqa: ANN401
    return response.status_code == 500 and response.json()["code"] == "internal_error"


def test_usage_of_an_account_ends_in_bounded_time_and_holds_no_connection(
    client: TestClient, as_user: Callable[[Account], Api], make_user: Callable[..., Account]
):
    api = as_user(make_user())
    with hung_redis(client):
        results = _run_hung(client, api, lambda: api.get("/api/v1/me/usage"))
    assert all(_is_counter_error(r) for r in results), [r.status_code for r in results]


def test_the_admin_user_list_ends_in_bounded_time_and_holds_no_connection(
    client: TestClient, admin: Api, as_user: Callable[[Account], Api], make_user: Callable[..., Account]
):
    bystander = as_user(make_user())
    with hung_redis(client):
        results = _run_hung(client, bystander, lambda: admin.get("/api/v1/admin/users"))
    assert all(_is_counter_error(r) for r in results), [r.status_code for r in results]


def test_the_admin_user_list_still_reports_the_usage_with_redis_up(
    admin: Api, as_user: Callable[[Account], Api], make_user: Callable[..., Account]
):
    account = make_user()
    assert as_user(account).get("/api/v1/me/usage").status_code == 200
    items = admin.get("/api/v1/admin/users").json()["items"]
    mine = next(item for item in items if item["id"] == str(account.user_id))
    assert mine["usage"] == {"storage_bytes": 0, "open_uploads": 0, "gpu_minutes_24h": 0, "agent_requests_24h": 0}


# --- the library while a recording is transcribed (holetz/eclume#738) --------------------------------


class _Proxy:
    """A TCP proxy to the real Redis that delays every reply by `delay` s, and gets into `trouble` at one point.

    The point is after `after` replies, or at the command that carries `at` after `skip` others did. From then on:
    `hangs`: commands do not reach Redis; `lost-reply`: they do, and no reply comes back; `fails`: the connection
    drops and none is accepted. `replies` counts the replies, `asked` the commands that carry `at`.
    """

    def __init__(  # noqa: PLR0913
        self,
        port: int,
        delay: float = 0.0,
        trouble: str = "",
        *,
        after: int | None = None,
        at: bytes = b"",
        skip: int = 0,
    ) -> None:
        self.target, self.delay, self.trouble = port, delay, trouble
        self.after, self.at, self.skip = after, at, skip
        self.replies = self.asked = 0
        self.troubled = after == 0
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.open: list[socket.socket] = [self.sock]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        with suppress(OSError):
            while True:
                client, _ = self.sock.accept()
                server = socket.create_connection(("127.0.0.1", self.target))
                self.open += [client, server]
                threading.Thread(target=self._commands, args=(client, server), daemon=True).start()
                threading.Thread(target=self._replies, args=(server, client), daemon=True).start()

    def _commands(self, client: socket.socket, server: socket.socket) -> None:
        with suppress(OSError):
            while data := client.recv(65536):
                if self.at and self.at in data:
                    self.asked += 1
                    self.troubled = self.troubled or self.asked > self.skip
                if self.troubled and self.trouble == "fails":
                    self.close()
                elif not (self.troubled and self.trouble == "hangs"):
                    server.sendall(data)

    def _replies(self, server: socket.socket, client: socket.socket) -> None:
        with suppress(OSError):
            while data := server.recv(65536):
                if self.troubled:
                    continue
                if self.delay:
                    time.sleep(self.delay)
                self.replies += 1
                self.troubled = self.troubled or self.replies == self.after
                client.sendall(data)

    def close(self) -> None:
        for sock in self.open:
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)  # wakes the thread blocked on it
            sock.close()


@contextmanager
def proxied_redis(client: TestClient, delay: float = 0.0, trouble: str = "", **point: Any) -> Iterator[_Proxy]:  # noqa: ANN401
    """The session app talks to its own Redis through a new `_Proxy`, on new connections, until the block ends."""
    ctx = client.app.state.ctx  # type: ignore[attr-defined]
    real = ctx.queue.pool
    options = real.connection_pool.connection_kwargs
    proxy = _Proxy(options["port"], delay, trouble, **point)
    through = ArqRedis(host="127.0.0.1", port=proxy.port, db=options["db"])
    ctx.queue.pool = through
    try:
        yield proxy
        assert not through.connection_pool._in_use_connections, "a connection to Redis is still held"  # noqa: SLF001
    finally:
        ctx.queue.pool = real
        client.portal.call(through.aclose)  # type: ignore[attr-defined]
        proxy.close()


@dataclass
class _Library:
    api: Api
    running: str  # the recording the GPU worker reports progress for
    queued: str


@pytest.fixture
def busy_library(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
) -> Iterator[_Library]:
    """An account with one recording being transcribed (progress in Redis) and one waiting its turn."""
    api = as_user(make_user())
    running, queued = (upload_file(api, audio_bytes(2000, seed=f"738-{n}-{uuid4()}"))["id"] for n in range(2))
    progress = {"revision": "1", "stage": "asr", "pct": "40"}

    async def start(redis: ArqRedis) -> None:
        await redis.hset(progress_key(running), mapping=progress)
        await redis.hset(GPU_HEALTH_KEY, "updated_at", "2026-12-24T12:00:00+00:00")
        await redis.delete(PACE_KEY)

    _redis_run(services, start)
    yield _Library(api, running, queued)
    for recording in (running, queued):
        assert api.delete(f"/api/v1/recordings/{recording}").status_code == 204
    _redis_run(services, lambda redis: redis.delete(progress_key(running), GPU_HEALTH_KEY, PACE_KEY, GPU_QUEUE))


def _jobs(library: _Library) -> dict[str, tuple[str, str, float, bool]]:
    """`(recording status, job state, progress, has a queue wait)` of each recording of the list."""
    response = library.api.get("/api/v1/recordings")
    assert response.status_code == 200, response.text
    return {
        item["id"]: (item["status"], item["job"]["state"], item["job"]["progress"], item["job"]["queue"] is not None)
        for item in response.json()["items"]
    }


def test_the_library_against_a_hung_redis_shows_the_recordings_without_live_progress(
    client: TestClient, busy_library: _Library
):
    library = busy_library
    live = {library.running: ("processing", "running", 0.4, False), library.queued: ("queued", "queued", 0.0, True)}
    stored = {library.running: ("queued", "queued", 0.0, False), library.queued: ("queued", "queued", 0.0, False)}
    assert _jobs(library) == live
    with hung_redis(client):
        # `_run_hung` ends the wait of a base that never answers, and proves that nobody else waits.
        started = time.monotonic()
        results = _run_hung(client, library.api, lambda: library.api.get("/api/v1/recordings"))
        assert time.monotonic() - started < REDIS_BOUND_S + 3
        assert [r.status_code for r in results] == [200] * CALLS
        assert _jobs(library) == stored
        one = library.api.get(f"/api/v1/recordings/{library.running}")
        assert (one.status_code, one.json()["job"]["stage"]) == (200, None)
    assert _jobs(library) == live, "the live progress comes back with Redis"


def test_one_limit_covers_every_redis_read_of_the_library(
    client: TestClient, busy_library: _Library, services: Services
):
    library = busy_library
    # Dispatched and not started yet: its wait takes every read (progress, queue, pace read and written, estimates).
    _redis_run(services, lambda redis: redis.delete(progress_key(library.running)))
    with proxied_redis(client, 0.7) as proxy:
        started = time.monotonic()
        jobs = _jobs(library)
        took = time.monotonic() - started
    assert set(jobs) == {library.running, library.queued}
    assert proxy.replies > 1, "the reads did not go through the slow Redis"
    assert took < REDIS_BOUND_S + 0.9, f"the waits add up: {took:.1f} s"


# --- requests that write to Redis or enqueue (holetz/eclume#846) ----------------------------------------
#
# After a commit the answer says what the database holds, whatever Redis does; before one, the request is refused.


def _ends(client: TestClient, request: Callable[[], Any], waits: int = 1) -> Any:  # noqa: ANN401
    """The response of `request()`, which may wait for Redis `waits` limits in a row and holds no connection meanwhile."""
    limit = waits * quotas.REDIS_TIMEOUT_S + 3
    threads = ThreadPoolExecutor(1)
    try:
        future = threads.submit(request)
        held = []
        while len(held) < 10 and not future.done():
            held.append(_checked_out(client))
            time.sleep(0.1)
        assert future.done() or min(held) == 0, "a database connection is held while Redis is awaited"
        done, _ = wait([future], timeout=limit)
        assert done, f"the request still waits for Redis after {limit:.0f} s"
        return future.result()
    finally:
        threads.shutdown(wait=False)


TROUBLES = ["hangs", "fails", "lost-reply"]
ENQUEUE = b"arq:job:"  # what a command that enqueues carries


def _job_states(services: Services, recording_id: str) -> list[tuple[int, str]]:
    query = "SELECT revision, state FROM transcription_jobs WHERE recording_id = :r ORDER BY revision"

    async def read(conn: Any) -> list[tuple[int, str]]:  # noqa: ANN401
        return [(revision, state) for revision, state in await conn.execute(text(query), {"r": recording_id})]

    return list(run(services.sql(read)))


def test_cancelling_against_a_hung_redis_cancels_in_the_database(
    client: TestClient, busy_library: _Library, services: Services
):
    api, url = busy_library.api, f"/api/v1/recordings/{busy_library.running}/cancel"
    with hung_redis(client):
        response = _ends(client, lambda: api.post(url), waits=2)
        assert response.status_code == 202, response.text
        body = response.json()
        assert (body["status"], body["job"]["state"], body["job"]["error"]["code"]) == (
            "failed",
            "cancelled",
            "cancelled",
        )
        assert _job_states(services, busy_library.running) == [(1, "cancelled")]
        assert _ends(client, lambda: api.post(url)).status_code == 409, "asking again finds nothing to cancel"


def test_a_track_that_names_the_speakers_is_applied_and_answers_against_a_hung_redis(
    client: TestClient, as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    names = {"S1": "Alex Example", "S2": "Sam Sample", "S3": "Kim Case"}
    turns = captions(api, services, names)
    for name in names.values():
        api.post("/api/v1/people", json={"name": name})
    api.patch("/api/v1/me/speaker-naming", json={"required": True})
    recording = transcribed_call(api, services)
    assert recording["awaiting"] == "speakers"
    close = unclosed_track(api, turns, title=None)
    with hung_redis(client):
        closed = _ends(client, close)
    assert (closed.status_code, closed.json()["recording_id"]) == (200, recording["id"])
    released = api.get(f"/api/v1/recordings/{recording['id']}").json()
    assert released["awaiting"] is None  # its chain, lost here, is put back by the `resume_pipelines` cron


def test_cancelling_without_the_progress_still_asks_the_gpu_worker_to_stop(
    client: TestClient, busy_library: _Library, services: Services, monkeypatch: pytest.MonkeyPatch
):
    async def silent(_recording_ids: list[UUID]) -> dict[UUID, dict[str, str]]:
        await asyncio.sleep(12)
        return {}

    monkeypatch.setattr(client.app.state.ctx.queue, "raw_progress", silent)  # type: ignore[attr-defined]
    url = f"/api/v1/recordings/{busy_library.running}/cancel"
    assert _ends(client, lambda: busy_library.api.post(url)).status_code == 202
    assert _redis_run(services, lambda redis: redis.exists(cancel_key(busy_library.running, 1))) == 1


@pytest.mark.parametrize("trouble", TROUBLES)
@pytest.mark.parametrize("who", ["recording", "own-account", "admin"])
def test_a_deletion_answers_once_committed_whatever_redis_does_with_the_cancel_request(  # noqa: PLR0913, PLR0917
    client: TestClient,
    admin: Api,
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    who: str,
    trouble: str,
):
    account = make_user()
    api = as_user(account)
    # Several open jobs: the cancel requests of all of them share one limit.
    recordings = [upload_file(api, audio_bytes(1000, seed=f"846-{n}"))["id"] for n in range(3)]
    requests = {
        "recording": lambda: api.delete(f"/api/v1/recordings/{recordings[0]}"),
        "own-account": lambda: api.post("/api/v1/me/delete", json={"password": PASSWORD}),
        "admin": lambda: admin.delete(f"/api/v1/admin/users/{account.user_id}"),
    }
    with proxied_redis(client, trouble=trouble, at=b"eclume:cancel:") as redis:  # the attempt counters still answer
        response = _ends(client, requests[who])
    assert redis.asked == 1
    assert response.status_code == 204, response.text
    left = _count(services, "SELECT count(*) FROM recordings WHERE owner_id = :u", u=str(account.user_id))
    assert left == (2 if who == "recording" else 0)


def test_the_attempt_counter_that_does_not_answer_refuses_the_account_deletion(
    client: TestClient, as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    account = make_user()
    api = as_user(account)
    with hung_redis(client):
        response = _ends(client, lambda: api.post("/api/v1/me/delete", json={"password": PASSWORD}))
    assert _is_counter_error(response), response.text
    assert _count(services, "SELECT count(*) FROM users WHERE id = :u", u=str(account.user_id)) == 1


@pytest.mark.parametrize(
    "point", [{"after": 0}, {"after": 1}, {"at": b"eclume:rl:auth_login"}], ids=["connect", "handshake", "count"]
)
def test_simultaneous_sign_ins_are_refused_in_time_whatever_the_step_redis_goes_silent_at(
    client: TestClient, make_user: Callable[..., Account], point: dict[str, Any]
):
    account = make_user()
    body = {"email": account.email, "password": PASSWORD}

    def sign_in() -> Any:  # noqa: ANN401
        return client.post("/api/v1/auth/login", json=body)

    # The proxy closes first: it ends the sign-ins that still wait, which the pool then joins.
    with ThreadPoolExecutor(4) as threads, proxied_redis(client, trouble="hangs", **point):
        # Together: one that waits for its connection must not make the others wait their limits in a row.
        attempts = [threads.submit(sign_in) for _ in range(4)]
        _, pending = wait(attempts, timeout=REDIS_BOUND_S + 3)
        assert not pending, f"{len(pending)} sign-ins still wait for Redis"
    assert all(_is_counter_error(f.result()) for f in attempts), [f.result().text for f in attempts]


def _failed_recording(api: Api, services: Services) -> dict[str, Any]:
    recording = upload_file(api, audio_bytes(1000, seed="846-failed"))
    run_gpu(services.settings, fail=True)
    run_cpu(services.settings)
    body = api.get(f"/api/v1/recordings/{recording['id']}").json()
    assert body["job"]["state"] == "failed", body
    return body


def _reap_after(services: Services, minutes: int) -> None:
    async def go(redis: ArqRedis) -> None:
        engine = session.make_engine(services.settings.database_url)
        try:
            await reap(engine, redis, services.settings, now=datetime.now(UTC) + timedelta(minutes=minutes))
        finally:
            await engine.dispose()

    _redis_run(services, go)


def _queued(services: Services, recording_id: str) -> list[str]:
    async def read(redis: ArqRedis) -> list[str]:
        return [job_id.decode() for job_id in await redis.zrange(GPU_QUEUE, 0, -1)]

    return [job_id for job_id in _redis_run(services, read) if recording_id in job_id]


@pytest.mark.parametrize("trouble", TROUBLES)
@pytest.mark.parametrize("path", ["upload", "retranscribe", "retry"])
def test_a_dispatch_that_does_not_reach_the_queue_answers_queued_and_the_reaper_puts_it_back_once(  # noqa: PLR0913, PLR0917
    client: TestClient,
    admin: Api,
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    path: str,
    trouble: str,
):
    api = as_user(make_user())
    if path == "upload":
        recording_id, revision = None, 1

        def request() -> Any:  # noqa: ANN401
            return upload_file(api, audio_bytes(1000, seed="846-upload"))
    else:
        failed = _failed_recording(api, services)
        recording_id, revision = failed["id"], 2
        url = {
            "retranscribe": f"/api/v1/recordings/{recording_id}/retranscribe",
            "retry": f"/api/v1/admin/jobs/{failed['job']['id']}/retry",
        }[path]
        caller = admin if path == "retry" else api

        def request() -> Any:  # noqa: ANN401
            response = caller.post(url)
            assert response.status_code == 202, response.text
            return response.json()

    with proxied_redis(client, trouble=trouble, at=ENQUEUE) as redis:
        body = _ends(client, request)
    assert redis.asked == 1
    recording_id = recording_id or body["id"]
    assert body["state" if path == "retry" else "status"] == "queued"
    assert _job_states(services, recording_id)[-1] == (revision, "queued")
    job_id = transcribe_job_id(recording_id, revision)
    assert _queued(services, recording_id) == ([job_id] if trouble == "lost-reply" else [])
    # Asking again starts no second transcription.
    if path != "upload":
        assert caller.post(url).status_code == 409
    # The first sweep suspects, the second acts, the others must not act again.
    for minutes in (10, 23, 36, 49):
        _reap_after(services, minutes)
    assert _queued(services, recording_id) == [job_id]
    assert _job_states(services, recording_id)[-1] == (revision, "queued")
    run_gpu(services.settings)
    run_cpu(services.settings)
    assert api.get(f"/api/v1/recordings/{recording_id}").json()["status"] == "transcribed"


# The silence begins after so many replies of a new connection: in its handshake, then at each command of an enqueue
# (arq's own takes three replies more, WATCH, EXISTS and EXEC); the last ones let the whole enqueue through.
STEPS = range(7)


@pytest.mark.parametrize("trouble", ["hangs", "lost-reply"])
@pytest.mark.parametrize("replies", STEPS)
def test_a_retranscription_ends_whatever_the_step_redis_goes_silent_at_and_its_job_is_queued_once(  # noqa: PLR0913, PLR0917
    client: TestClient,
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    replies: int,
    trouble: str,
):
    api = as_user(make_user())
    recording_id = _failed_recording(api, services)["id"]
    with proxied_redis(client, trouble=trouble, after=replies):
        # The dispatch, then the live data of the answer: a limit each, whatever the step.
        response = _ends(client, lambda: api.post(f"/api/v1/recordings/{recording_id}/retranscribe"), waits=2)
    assert (response.status_code, response.json()["status"]) == (202, "queued")
    assert _job_states(services, recording_id)[-1] == (2, "queued")
    for minutes in (10, 23, 36):
        _reap_after(services, minutes)
    assert _queued(services, recording_id) == [transcribe_job_id(recording_id, 2)]
    assert api.delete(f"/api/v1/recordings/{recording_id}").status_code == 204


# A Redis that answers, slowly: over half of the limit for each reply, so two of them already pass it.
SLOW_LIMIT_S, SLOW_REPLY_S = 1.0, 0.55


@contextmanager
def slow_redis(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The session app talks to a Redis whose every reply takes most of the limit, until the block ends."""
    monkeypatch.setattr(quotas, "REDIS_TIMEOUT_S", SLOW_LIMIT_S)
    with proxied_redis(client, SLOW_REPLY_S) as proxy:
        yield
    assert proxy.replies > 1, "the request did not go through the slow Redis"


def test_a_slow_redis_that_answers_signs_in(
    client: TestClient, make_user: Callable[..., Account], monkeypatch: pytest.MonkeyPatch
):
    body = {"email": make_user().email, "password": PASSWORD}
    with slow_redis(client, monkeypatch):
        response = _ends(client, lambda: client.post("/api/v1/auth/login", json=body), waits=20)
    assert response.status_code == 204, response.text


def test_a_slow_redis_that_answers_takes_the_job_of_an_upload_and_of_a_retranscription(
    client: TestClient,
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    api = as_user(make_user())
    failed = _failed_recording(api, services)["id"]
    with slow_redis(client, monkeypatch):
        response = _ends(client, lambda: api.post(f"/api/v1/recordings/{failed}/retranscribe"), waits=10)
    assert (response.status_code, response.json()["status"]) == (202, "queued")
    assert _queued(services, failed) == [transcribe_job_id(failed, 2)], "queued with nothing enqueued"
    run_gpu(services.settings)
    run_cpu(services.settings)

    url, body = _open_upload(api, "846-slow")
    with slow_redis(client, monkeypatch):
        response = _ends(client, lambda: api.post(url, json=body), waits=15)
    assert response.status_code == 201, response.text
    recording_id = response.json()["id"]
    assert _queued(services, recording_id) == [transcribe_job_id(recording_id, 1)]
    locks = _redis_run(services, lambda redis: redis.keys("eclume:upload:completing:*"))
    assert locks == [], "the lock of the complete was left behind"


def test_a_slow_redis_that_answers_takes_the_cancel_request(
    client: TestClient, busy_library: _Library, services: Services, monkeypatch: pytest.MonkeyPatch
):
    url = f"/api/v1/recordings/{busy_library.running}/cancel"
    with slow_redis(client, monkeypatch):
        assert _ends(client, lambda: busy_library.api.post(url), waits=10).status_code == 202
    assert _redis_run(services, lambda redis: redis.exists(cancel_key(busy_library.running, 1))) == 1


def test_a_sweep_of_held_jobs_stops_at_the_first_dispatch_that_redis_does_not_answer(
    client: TestClient, as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    """Going on would mark every account's job as dispatched with none on the queue; the reaper returns each only once."""
    apis = [as_user(make_user()) for _ in range(2)]
    recordings = [upload_file(api, audio_bytes(1000, seed="846-held"))["id"] for api in apis]
    ids = "', '".join(recordings)

    async def hold(conn: Any) -> None:  # noqa: ANN401
        await conn.execute(
            text(f"UPDATE transcription_jobs SET dispatched_at = NULL WHERE recording_id IN ('{ids}')")  # noqa: S608
        )

    run(services.sql(hold))
    ctx = client.app.state.ctx  # type: ignore[attr-defined]

    async def sweep(redis: Any) -> str:  # noqa: ANN401
        try:
            await asyncio.wait_for(dispatch_waiting(ctx.engine, redis), timeout=8)
        except (TimeoutError, OSError, RedisError) as exc:
            return type(exc).__name__
        return "finished"

    with proxied_redis(client, trouble="hangs", at=ENQUEUE) as redis:
        started = time.monotonic()
        assert client.portal.call(sweep, ctx.queue.pool) == "TimeoutError"  # type: ignore[attr-defined]
        assert time.monotonic() - started < REDIS_BOUND_S + 3
    assert redis.asked == 1
    held = f"SELECT count(*) FROM transcription_jobs WHERE dispatched_at IS NULL AND recording_id IN ('{ids}')"  # noqa: S608
    assert _count(services, held) >= 1
    for api, recording in zip(apis, recordings, strict=True):
        assert api.delete(f"/api/v1/recordings/{recording}").status_code == 204


def _open_upload(api: Api, seed: str) -> tuple[str, dict[str, Any]]:
    """An upload with every part sent: the path of its `complete` and the body."""
    data = audio_bytes(1000, seed=seed)
    fields = {"filename": "a.opus", "content_type": "audio/ogg; codecs=opus", "size_bytes": len(data)}
    created = api.post("/api/v1/uploads", json=fields | {"sha256": hashlib.sha256(data).hexdigest()})
    assert created.status_code == 201, created.text
    upload = created.json()
    return f"/api/v1/uploads/{upload['id']}/complete", {"parts": put_parts(api, upload, data)}


def test_a_complete_against_a_hung_redis_is_refused_and_completes_afterwards(
    client: TestClient, as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    account = make_user()
    api = as_user(account)
    url, body = _open_upload(api, "846-lock")
    with hung_redis(client):
        response = _ends(client, lambda: api.post(url, json=body))
    assert _is_counter_error(response), response.text
    assert _count(services, "SELECT count(*) FROM recordings WHERE owner_id = :u", u=str(account.user_id)) == 0
    assert api.post(url, json=body).status_code == 201


@pytest.mark.parametrize("trouble", TROUBLES)
def test_a_complete_answers_its_recording_when_the_lock_cannot_be_released(
    client: TestClient, as_user: Callable[[Account], Api], make_user: Callable[..., Account], trouble: str
):
    api = as_user(make_user())
    url, body = _open_upload(api, f"846-release-{trouble}")
    with proxied_redis(client, trouble=trouble, at=b"eclume:upload:completing:", skip=1):  # the lock was taken
        # The release, the dispatch and the live data of the answer: a limit each.
        response = _ends(client, lambda: api.post(url, json=body), waits=3)
    assert response.status_code == 201, response.text
    again = api.post(url, json=body)  # with the lock still held
    assert (again.status_code, again.json()["id"]) == (201, response.json()["id"])


@pytest.mark.parametrize("defer_s", [0, 30])
def test_the_enqueue_leaves_in_redis_what_arq_does_and_adds_a_job_only_once(services: Services, defer_s: int):
    async def work(redis: ArqRedis) -> None:
        queue, ours, arqs = f"test:{uuid4()}", f"ours:{uuid4()}", f"arq:{uuid4()}"
        assert await enqueue(redis, "job", "a", 1, job_id=ours, queue=queue, defer_s=defer_s) is True
        await redis.enqueue_job("job", "a", 1, _job_id=arqs, _queue_name=queue, _defer_by=defer_s or None)
        left = []
        for job_id in (ours, arqs):
            info = await Job(job_id, redis, _queue_name=queue).info()
            assert info is not None
            ttl = await redis.pttl(f"arq:job:{job_id}")
            left.append(((info.function, info.args, info.kwargs, info.job_try), info.score, ttl))
        assert left[0][0] == left[1][0]
        assert left[0][1:] == pytest.approx(left[1][1:], abs=2000)
        assert await enqueue(redis, "job", "b", job_id=ours, queue=queue) is False, "the job is already there"
        await redis.delete(f"arq:job:{ours}", f"arq:job:{arqs}", queue)
        await redis.set(f"arq:result:{ours}", "kept", ex=60)
        assert await enqueue(redis, "job", "b", job_id=ours, queue=queue) is False, "its result is still kept"
        assert await redis.exists(queue) == 0

    _redis_run(services, work)


# --- the take and the refund against a Redis that stops answering ---------------------------------


def _lose_reply(monkeypatch: pytest.MonkeyPatch, lost: asyncio.Event | None = None) -> None:
    """The take's script runs for real and its reply never arrives: the wait for it ends as redis-py's does."""
    real = quotas.ask

    async def ask(redis: ArqRedis, limit_s: float, *command: Any) -> Any:  # noqa: ANN401
        await real(redis, limit_s, *command)
        if lost is not None:
            lost.set()  # the script ran and the wait for its reply begins
        await asyncio.sleep(limit_s)
        raise RedisTimeoutError("the reply was lost")

    monkeypatch.setattr(quotas, "ask", ask)


def _redis_run(services: Services, work: Callable[[ArqRedis], Any]) -> Any:  # noqa: ANN401
    async def go() -> Any:  # noqa: ANN401
        redis = await create_pool(RedisSettings.from_dsn(services.settings.redis_url))
        try:
            return await work(redis)
        finally:
            await redis.aclose()

    return asyncio.run(go())


def test_a_take_whose_reply_is_lost_is_refused_and_not_left_charged(
    services: Services, make_user: Callable[..., Account], monkeypatch: pytest.MonkeyPatch
):
    owner = make_user().user_id
    _lose_reply(monkeypatch)

    async def work(redis: ArqRedis) -> tuple[float, str, int]:
        started = time.monotonic()
        try:
            await asyncio.wait_for(take_agent_request(redis, owner, None), timeout=10)
        except ApiProblemError as exc:
            return time.monotonic() - started, exc.code, await agent_requests_used(redis, owner)
        raise AssertionError("the request went through with no answer from the counter")

    took, code, used = _redis_run(services, work)
    assert code == "internal_error"
    assert took < 5
    assert used == 0, "the take ran in Redis and the refusal left it charged"


def test_take_and_refund_against_a_silent_redis_end_in_bounded_time(client: TestClient):
    owner = uuid4()

    async def work(redis: ArqRedis) -> tuple[float, float]:
        started = time.monotonic()
        with pytest.raises(ApiProblemError) as refused:
            await take_agent_request(redis, owner, 5)  # type: ignore[arg-type]
        assert (refused.value.status_code, refused.value.code) == (500, "internal_error")
        taken = time.monotonic() - started
        started = time.monotonic()
        await refund_agent_request(redis, owner, "token")  # type: ignore[arg-type]  # never raises
        return taken, time.monotonic() - started

    with hung_redis(client) as redis:
        # The outer limit only turns a hang into a failure; both calls must end well inside it.
        taken, refunded = client.portal.call(asyncio.wait_for, work(redis), 20)  # type: ignore[attr-defined]
    assert taken < 5
    assert refunded < 3


# --- the paths that charge the agent quota --------------------------------------------------------

CLAUDE = {"name": "Claude (servidor)", "kind": "claude-cli", "model": "sonnet"}
ALL = ("recordings:read", "transcripts:read", "summaries:read", "summaries:write", "recordings:write")


@dataclass
class _Account:
    user_id: UUID
    api: Api
    token: str
    recording_id: str
    transcript_id: str


@pytest.fixture
def transcribed_account(
    admin: Api, as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
) -> Iterator[_Account]:
    """A user with a transcribed recording on a platform that has a summary provider.

    The chat is deleted at the end: many of these tests leave a reply open on purpose, and the sweep of stalled
    replies, which other tests count, covers every account of the session database.
    """
    assert admin.post("/api/v1/admin/agent-providers", json=CLAUDE).status_code == 201
    user = make_user()
    api = as_user(user)
    recording = transcribed(api, services.settings)

    async def transcript_of(conn: Any) -> str:  # noqa: ANN401
        query = text("SELECT id FROM transcripts WHERE recording_id = :r")
        return str((await conn.execute(query, {"r": recording["id"]})).scalar_one())

    token = api.pat(*ALL).token
    yield _Account(user.user_id, api, token, recording["id"], run(services.sql(transcript_of)))

    async def delete_chat(conn: Any) -> None:  # noqa: ANN401
        await conn.execute(text("DELETE FROM summary_chat_messages WHERE recording_id = :r"), {"r": recording["id"]})

    run(services.sql(delete_chat))


def _count(services: Services, query: str, **params: str) -> int:
    async def scalar(conn: Any) -> int:  # noqa: ANN401
        return int((await conn.execute(text(query), params)).scalar_one())

    return int(run(services.sql(scalar)))


def _slow_create(monkeypatch: pytest.MonkeyPatch, module: str) -> None:
    """`create_summary` of `module` takes 0.3 s before it inserts: requests in the same instant all count first."""
    create = import_module(module).create_summary

    async def slow(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        await asyncio.sleep(0.3)
        return await create(*args, **kwargs)

    monkeypatch.setattr(f"{module}.create_summary", slow)


def _summaries(services: Services, account: _Account) -> int:
    return _count(services, "SELECT count(*) FROM summaries WHERE transcript_id = :t", t=account.transcript_id)


def _chat_messages(services: Services, account: _Account) -> int:
    return _count(
        services, "SELECT count(*) FROM summary_chat_messages WHERE recording_id = :r", r=account.recording_id
    )


def _charged(api: Api) -> int:
    return int(api.get("/api/v1/me/usage").json()["usage"]["agent_requests_24h"])


def _mcp(client: TestClient, account: _Account, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "request_summary", "arguments": {"recording_id": account.recording_id, **arguments}},
    }
    headers = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {account.token}"}
    client.cookies.clear()
    response = client.post("/mcp", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["result"]  # type: ignore[no-any-return]


def test_summary_post_against_a_hung_redis_holds_no_connection_saves_nothing_and_charges_nothing(
    client: TestClient, transcribed_account: _Account, services: Services
):
    account = transcribed_account
    before = _summaries(services, account)
    url = f"/api/v1/transcripts/{account.transcript_id}/summaries"
    with hung_redis(client):
        results = _run_hung(client, account.api, lambda: account.api.post(url, json={}))
    assert all(_is_counter_error(r) for r in results), [(r.status_code, r.text[:80]) for r in results]
    assert _summaries(services, account) == before, "a summary was saved without its charge"
    assert _charged(account.api) == 0


def test_summary_chat_post_against_a_hung_redis_holds_no_connection_saves_nothing_and_charges_nothing(
    client: TestClient, transcribed_account: _Account, services: Services
):
    account = transcribed_account
    before = _chat_messages(services, account)
    url = f"/api/v1/recordings/{account.recording_id}/summary/chat"
    with hung_redis(client):
        results = _run_hung(client, account.api, lambda: account.api.post(url, json={"message": "Mais curto."}))
    assert all(_is_counter_error(r) for r in results), [(r.status_code, r.text[:80]) for r in results]
    assert _chat_messages(services, account) == before, "a request was saved without its charge"
    assert _charged(account.api) == 0


@pytest.mark.parametrize("arguments", [{}, {"instruction": "Mais curto."}], ids=["generate", "chat"])
def test_the_mcp_summary_tool_against_a_hung_redis_holds_no_connection_and_saves_nothing(
    client: TestClient, transcribed_account: _Account, services: Services, arguments: dict[str, str]
):
    account = transcribed_account
    before = (_summaries(services, account), _chat_messages(services, account))
    with hung_redis(client):
        results = _run_hung(client, account.api, lambda: _mcp(client, account, **arguments))
    assert all(r["isError"] is True for r in results), results[:2]
    assert (_summaries(services, account), _chat_messages(services, account)) == before
    assert _charged(account.api) == 0


def test_the_dictation_rewrite_against_a_hung_redis_holds_no_connection_and_charges_nothing(
    client: TestClient, admin: Api, as_user: Callable[[Account], Api], make_user: Callable[..., Account]
):
    # The route's own rate limiter also awaits Redis (before any transaction, holding no connection), so the
    # rewrite is called as the route does, past that dependency.
    assert admin.post("/api/v1/admin/agent-providers", json={**CLAUDE, "used_for": ["dictation"]}).status_code == 201
    account = make_user()
    api = as_user(account)
    ctx = client.app.state.ctx  # type: ignore[attr-defined]

    async def probe() -> None:
        async with session.system_tx(ctx.engine) as conn:
            await conn.execute(text("SELECT 1"))

    async def go() -> list[BaseException | None]:
        calls = [asyncio.ensure_future(rewrite(ctx, account.user_id, "Mais formal.", "oi")) for _ in range(CALLS)]
        try:
            await asyncio.sleep(0.5)  # let them reach Redis
            await asyncio.wait_for(probe(), timeout=ANSWERS_IN_S)  # the pool still serves others
            _, pending = await asyncio.wait(calls, timeout=8)
            assert not pending, f"{len(pending)} rewrites still hung after 8 s"
            return [call.exception() for call in calls]
        finally:
            for call in calls:
                call.cancel()

    with hung_redis(client):
        errors = client.portal.call(go)  # type: ignore[attr-defined]
    assert all(isinstance(e, ApiProblemError) and e.code == "internal_error" for e in errors), errors[:2]
    assert _checked_out(client) == 0
    assert _charged(api) == 0


# --- the quota stays right with Redis up ----------------------------------------------------------


def test_one_summary_request_is_charged_once_and_saved_once(transcribed_account: _Account, services: Services):
    account = transcribed_account
    before = _summaries(services, account)
    response = account.api.post(f"/api/v1/transcripts/{account.transcript_id}/summaries", json={})
    assert response.status_code == 202, response.text
    assert _summaries(services, account) == before + 1
    assert _charged(account.api) == 1


@pytest.mark.parametrize("via", ["http", "mcp", "mixed"])
def test_concurrent_summary_requests_never_pass_the_open_limit_and_the_refused_are_not_charged(
    client: TestClient,
    transcribed_account: _Account,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    via: str,
):
    account = transcribed_account
    # The automatic summary of the transcription, if it left one open, would count.
    open_now = "SELECT count(*) FROM summaries WHERE owner_id = :o AND status IN ('queued', 'running')"
    assert _count(services, open_now, o=str(account.user_id)) == 0
    for module in ("eclume_server.routes.summaries", "eclume_server.operations"):
        _slow_create(monkeypatch, module)

    def by_http() -> bool:
        response = account.api.post(f"/api/v1/transcripts/{account.transcript_id}/summaries", json={})
        assert response.status_code in {202, 429}, response.text
        return bool(response.status_code == 202)

    def by_mcp() -> bool:
        return _mcp(client, account)["isError"] is False

    requests = {"http": [by_http] * 8, "mcp": [by_mcp] * 8, "mixed": [by_http, by_mcp] * 4}[via]
    with ThreadPoolExecutor(8) as threads:
        accepted = [future.result() for future in [threads.submit(request) for request in requests]]
    assert _count(services, open_now, o=str(account.user_id)) == quotas.MAX_OPEN_SUMMARIES
    assert accepted.count(True) == quotas.MAX_OPEN_SUMMARIES
    assert _charged(account.api) == quotas.MAX_OPEN_SUMMARIES
    assert _checked_out(client) == 0


def test_a_summary_over_the_quota_is_refused_unsaved_and_not_charged(transcribed_account: _Account, services: Services):
    account = transcribed_account
    override_quotas(services, account.api, {"agent_requests_24h": 0})
    before = _summaries(services, account)
    refused = account.api.post(f"/api/v1/transcripts/{account.transcript_id}/summaries", json={})
    assert (refused.status_code, refused.json()["quota"]) == (403, "agent_requests_24h")
    assert _summaries(services, account) == before
    assert _charged(account.api) == 0


def test_a_summary_that_cannot_be_saved_after_the_charge_gets_the_charge_back(
    transcribed_account: _Account, services: Services, monkeypatch: pytest.MonkeyPatch
):
    account = transcribed_account
    before = _summaries(services, account)

    async def broken(*_args: Any, **_kwargs: Any) -> None:  # noqa: ANN401
        raise not_found("the transcript went away")

    monkeypatch.setattr("eclume_server.routes.summaries.create_summary", broken)
    failed = account.api.post(f"/api/v1/transcripts/{account.transcript_id}/summaries", json={})
    assert failed.status_code == 404
    assert _summaries(services, account) == before
    assert _charged(account.api) == 0, "charged without being saved"


def test_a_refused_chat_request_is_not_charged_and_the_accepted_one_once(transcribed_account: _Account):
    account = transcribed_account
    url = f"/api/v1/recordings/{account.recording_id}/summary/chat"
    assert account.api.post(url, json={"message": "Mais curto."}).status_code == 202
    assert _charged(account.api) == 1
    busy = account.api.post(url, json={"message": "De novo."})
    assert (busy.status_code, busy.json()["code"]) == (409, "chat_busy")
    assert _charged(account.api) == 1


def test_the_mcp_tool_charges_each_request_once(client: TestClient, transcribed_account: _Account):
    account = transcribed_account
    assert _mcp(client, account)["isError"] is False
    assert _charged(account.api) == 1
    assert _mcp(client, account, instruction="Mais curto.")["isError"] is False
    assert _charged(account.api) == 2


# --- a cancellation never leaves the quota wrong ---------------------------------------------------
#
# The request is cancelled (the client gave up, an MCP `notifications/cancelled`, a cancel scope around the call)
# at each point where the quota is charged: while the take is in flight, while the save runs, and after the save
# committed. A request that was not saved gets its charge back; one that was saved keeps it (its work may be on
# the queue). The cancellation always goes on.


@dataclass(frozen=True)
class _Path:
    name: str
    module: str  # where the save's function is looked up
    save: str  # the function the save calls inside its transaction
    enqueue: str  # the `Queue` method that follows the save
    rows: Callable[[Services, _Account], int]
    per_request: int = 1  # rows one request saves
    open_states: str = ""  # SQL listing the status of what the request leaves behind


PATHS = [
    _Path(
        "http-summary",
        "eclume_server.routes.summaries",
        "create_summary",
        "enqueue_summarize",
        _summaries,
        open_states="SELECT status FROM summaries WHERE transcript_id = :t",
    ),
    _Path(
        "http-chat",
        "eclume_server.routes.summary_chat",
        "open_request",
        "enqueue_summary_chat",
        _chat_messages,
        2,
        open_states="SELECT status FROM summary_chat_messages WHERE recording_id = :r AND role = 'assistant'",
    ),
    _Path(
        "mcp-chat",
        "eclume_server.mcp_server.tools",
        "open_request",
        "enqueue_summary_chat",
        _chat_messages,
        2,
        open_states="SELECT status FROM summary_chat_messages WHERE recording_id = :r AND role = 'assistant'",
    ),
    _Path(
        "mcp-generate",
        "eclume_server.mcp_server.tools",
        "create_regeneration",
        "enqueue_summarize",
        _summaries,
        open_states="SELECT status FROM summaries WHERE transcript_id = :t",
    ),
]


def _request_of(path: _Path, ctx: Any, account: _Account) -> Callable[[], Any]:  # noqa: ANN401
    from eclume_server.mcp_server import tools  # noqa: PLC0415
    from eclume_server.routes import summaries, summary_chat  # noqa: PLC0415

    principal = Principal(account.user_id, "pat", ALL)
    if path.name == "http-summary":
        return lambda: summaries.create_transcript_summary(
            UUID(account.transcript_id), summaries.SummaryCreate(), principal, ctx
        )
    if path.name == "http-chat":
        body = summary_chat.SummaryChatRequest(message="Mais curto.")
        return lambda: summary_chat.send_summary_chat(UUID(account.recording_id), body, principal, ctx)
    request = "Mais curto." if path.name == "mcp-chat" else ""
    return lambda: tools._request_summary(  # noqa: SLF001
        ctx, principal, account.recording_id, UUID(account.recording_id), request
    )


async def _cancelled(request: Callable[[], Any], how: str, at: float | asyncio.Event) -> bool:
    """Run `request()` and cancel it; True if it ended cancelled.

    `at`: so many seconds in, or when the request sets the event, whatever the host's load. `how`: asyncio task
    cancel or anyio scope.
    """
    import anyio  # noqa: PLC0415

    async def moment() -> None:
        if isinstance(at, asyncio.Event):
            await asyncio.wait_for(at.wait(), timeout=10)
        else:
            await asyncio.sleep(at)

    if how == "none":  # not cancelled at all: the request ends by itself, with its own error
        try:
            await asyncio.wait_for(request(), timeout=10)
        except Exception:  # noqa: BLE001
            return False
        return False
    if how == "asyncio":
        task = asyncio.ensure_future(request())
        await moment()
        task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=10)
        except asyncio.CancelledError:
            return True
        return False
    with anyio.CancelScope() as scope:

        async def cancel() -> None:
            await moment()
            scope.cancel()

        canceller = asyncio.ensure_future(cancel())
        try:
            await asyncio.wait_for(request(), timeout=10)
        finally:
            canceller.cancel()
    return scope.cancelled_caught


def _cancel_at(  # noqa: C901, PLR0913, PLR0917
    client: TestClient, path: _Path, account: _Account, how: str, point: str, monkeypatch: pytest.MonkeyPatch
) -> tuple[bool, list[str]]:
    """Cancel (or not) the request at `point`; whether it ended cancelled, and the jobs that landed on the queue."""
    import importlib  # noqa: PLC0415

    landed: list[str] = []
    if point in {"enqueue-hangs", "enqueue-lost-reply"}:
        # The limit of the enqueue, short for the tests that wait for it. The others keep the real one: an enqueue
        # that takes 0.4 s would pass a limit of 0.5 s on a loaded host.
        monkeypatch.setattr(quotas, "REDIS_TIMEOUT_S", 0.5)

    ctx = client.app.state.ctx  # type: ignore[attr-defined]
    reached = asyncio.Event()  # the request got to `point`: the cancellation goes out now
    if point == "take":
        # The take runs in Redis and its reply never comes back; the cancellation arrives while it waits.
        _lose_reply(monkeypatch, reached)
    if point in {"save", "failed-save"}:
        module = importlib.import_module(path.module)
        original = getattr(module, path.save)

        async def slow(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            reached.set()
            await asyncio.sleep(0.4)  # the cancellation arrives meanwhile
            if point == "failed-save":
                raise not_found("the transcript went away")
            return await original(*args, **kwargs)

        monkeypatch.setattr(module, path.save, slow)
    if point not in {"take", "failed-save"}:
        # "enqueue" / "enqueue-fails" / "enqueue-hangs": the row is committed; the job lands (after 0.4 s) or the
        # enqueue fails. "save": the enqueue is the real one, only watched for the job that lands.
        original_enqueue = getattr(ctx.queue, path.enqueue)

        async def enqueue(*args: Any, **kwargs: Any) -> None:  # noqa: ANN401
            reached.set()
            if point == "enqueue-hangs":
                await asyncio.sleep(12)  # Redis accepted the connection and does not answer (past every bound here)
            if point == "enqueue-lost-reply":
                await original_enqueue(*args, **kwargs)  # the job is on the queue, but its reply never comes back
                landed.append(path.enqueue)
                await asyncio.sleep(12)
            if point != "save":
                await asyncio.sleep(0.4)  # the cancellation arrives meanwhile
            if point == "enqueue-fails":
                raise ConnectionError("the queue went away")
            await original_enqueue(*args, **kwargs)
            landed.append(path.enqueue)

        monkeypatch.setattr(ctx.queue, path.enqueue, enqueue)
    cancelled = client.portal.call(_cancelled, _request_of(path, ctx, account), how, reached)  # type: ignore[attr-defined]
    return bool(cancelled), landed


@pytest.mark.parametrize("how", ["asyncio", "anyio"])
@pytest.mark.parametrize("point", ["take", "failed-save", "save", "enqueue", "enqueue-fails"])
@pytest.mark.parametrize("path", PATHS, ids=lambda p: p.name)
def test_a_cancelled_request_is_charged_only_if_it_was_saved(  # noqa: PLR0913, PLR0917
    client: TestClient,
    transcribed_account: _Account,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    path: _Path,
    point: str,
    how: str,
):
    account = transcribed_account
    before = path.rows(services, account)
    cancelled, landed = _cancel_at(client, path, account, how, point, monkeypatch)
    assert cancelled, "the cancellation was swallowed"
    assert path.rows(services, account) == before + (path.per_request if point.startswith(("save", "enqueue")) else 0)
    # A saved request with its job on the queue stays charged; one with no job, or not saved, is refunded.
    assert _charged(account.api) == (1 if point in {"save", "enqueue"} else 0)
    assert landed == ([path.enqueue] if point in {"save", "enqueue"} else []), "a charged row was left with no job"
    if point == "enqueue-fails":
        assert _states(services, account, path) - {"done"} == {"failed"}, "a request with no job was left open"
    elif point in {"save", "enqueue"}:
        assert "failed" not in _states(services, account, path)
    assert _checked_out(client) == 0


def _states(services: Services, account: _Account, path: _Path) -> set[str]:
    async def rows(conn: Any) -> set[str]:  # noqa: ANN401
        result = await conn.execute(text(path.open_states), {"t": account.transcript_id, "r": account.recording_id})
        return {row[0] for row in result}

    return set(run(services.sql(rows)))


@pytest.mark.parametrize("path", PATHS, ids=lambda p: p.name)
def test_an_enqueue_that_fails_marks_the_request_failed_and_refunds_it_once(
    client: TestClient,
    transcribed_account: _Account,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    path: _Path,
):
    account = transcribed_account
    cancelled, landed = _cancel_at(client, path, account, "none", "enqueue-fails", monkeypatch)
    assert (cancelled, landed) == (False, [])
    assert _states(services, account, path) - {"done"} == {"failed"}
    assert _charged(account.api) == 0, "a request with no job stays charged (or was refunded twice)"


class _RefundsSlowly:
    """A Redis whose refund (`zrem`) takes 0.5 s."""

    def __init__(self, real: ArqRedis) -> None:
        self.real = real

    async def zrem(self, *args: Any) -> int:  # noqa: ANN401
        await asyncio.sleep(0.5)
        return int(await self.real.zrem(*args))

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401
        return getattr(self.real, name)


def _break_after_take(monkeypatch: pytest.MonkeyPatch) -> None:
    """The take's script runs and then the connection breaks."""
    real = quotas.ask

    async def ask(redis: ArqRedis, limit_s: float, *command: Any) -> Any:  # noqa: ANN401
        await real(redis, limit_s, *command)
        raise RedisConnectionError("the reply was lost")

    monkeypatch.setattr(quotas, "ask", ask)


@pytest.mark.parametrize("how", ["asyncio", "anyio"])
def test_a_cancel_during_the_refund_of_a_failed_take_does_not_lose_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, how: str
):
    owner = uuid4()
    real = client.app.state.ctx.queue.pool  # type: ignore[attr-defined]

    _break_after_take(monkeypatch)

    async def work() -> tuple[bool, int]:
        cancelled = await _cancelled(lambda: take_agent_request(_RefundsSlowly(real), owner, None), how, 0.2)
        return cancelled, await agent_requests_used(real, owner)

    cancelled, used = client.portal.call(work)  # type: ignore[attr-defined]
    assert cancelled, "the cancellation was swallowed by the counter error"
    assert used == 0, "the refund was cancelled with the request and the take stayed charged"


class _SlowZrem:
    """A Redis whose refund (`zrem`) takes `delay` seconds to arrive; it counts the refunds that were sent."""

    def __init__(self, real: ArqRedis, delay: float) -> None:
        self.real = real
        self.delay = delay
        self.sent = 0

    async def zrem(self, *args: Any) -> int:  # noqa: ANN401
        self.sent += 1
        await asyncio.sleep(self.delay)
        return int(await self.real.zrem(*args))

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401
        return getattr(self.real, name)


async def _settle_late_refunds() -> None:
    await asyncio.gather(*list(getattr(quotas, "_late_refunds", ())))


def test_a_refund_slower_than_its_limit_answers_in_time_and_finishes_in_the_background(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(quotas, "REFUND_TIMEOUT_S", 0.3)
    owner = uuid4()
    real = client.app.state.ctx.queue.pool  # type: ignore[attr-defined]
    slow = _SlowZrem(real, 1.0)

    async def work() -> tuple[float, int, int, int]:
        token = await take_agent_request(real, owner, None)
        started = time.monotonic()
        await refund_agent_request(slow, owner, token)  # type: ignore[arg-type]
        answered = time.monotonic() - started
        held = len(quotas._late_refunds)  # noqa: SLF001
        before = await agent_requests_used(real, owner)
        await _settle_late_refunds()
        return answered, held, before, await agent_requests_used(real, owner)

    answered, held, before, after = client.portal.call(work)  # type: ignore[attr-defined]
    assert answered < 0.8, "the refund held the request past its limit"
    assert held == 1, "the background refund is not held by a reference"
    assert (before, after) == (1, 0), "the late refund never reached Redis"
    assert slow.sent == 1, "the refund must be sent once"
    assert not quotas._late_refunds  # noqa: SLF001


class _RefusesZrem:
    """A Redis that refuses every refund (`zrem`); it counts the tries."""

    def __init__(self) -> None:
        self.tries = 0

    async def zrem(self, *_args: Any) -> int:  # noqa: ANN401
        self.tries += 1
        raise RedisConnectionError("refused")


class _JumpingClock(selectors.DefaultSelector):
    """The clock of a loop that only waits for timers: instead of sleeping until the next one, it jumps to it.

    The order of the timers is the one of their delays, whatever the machine does meanwhile.
    """

    now = 0.0

    def select(self, timeout: float | None = None) -> list[Any]:
        if not timeout:
            return super().select(timeout)
        self.now += timeout
        return super().select(0)

    def loop(self) -> asyncio.AbstractEventLoop:
        loop = asyncio.SelectorEventLoop(self)
        loop.time = lambda: self.now  # type: ignore[method-assign]
        return loop


def test_a_refund_that_never_reaches_redis_stops_trying_at_its_ceiling():
    refuses = _RefusesZrem()
    clock = _JumpingClock()

    async def work() -> tuple[float, int, bool, float]:
        others = set(quotas._late_refunds)  # noqa: SLF001
        await refund_agent_request(refuses, uuid4(), "token")  # type: ignore[arg-type]
        [late] = quotas._late_refunds - others  # noqa: SLF001
        answered, tries = clock.now, refuses.tries
        done, _ = await asyncio.wait({late}, timeout=2 * quotas.LATE_REFUND_TIMEOUT_S)
        return answered, tries, bool(done), clock.now

    with asyncio.Runner(loop_factory=clock.loop) as runner:
        answered, tries, ended, stopped = runner.run(work())
    assert answered == pytest.approx(quotas.REFUND_TIMEOUT_S), "the caller waits for the refund past its limit"
    assert ended, "the refund goes on past its ceiling"
    assert stopped == pytest.approx(quotas.LATE_REFUND_TIMEOUT_S), "the refund did not stop at its ceiling"
    assert refuses.tries > tries, "the refund did not go on in the background"


def test_a_late_refund_is_ended_cleanly_at_shutdown(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(quotas, "REFUND_TIMEOUT_S", 0.1)
    real = client.app.state.ctx.queue.pool  # type: ignore[attr-defined]
    slow = _SlowZrem(real, 60)

    async def work() -> tuple[int, float, int]:
        await refund_agent_request(slow, uuid4(), "token")  # type: ignore[arg-type]
        held = len(quotas._late_refunds)  # noqa: SLF001
        started = time.monotonic()
        await quotas.cancel_late_refunds()
        return held, time.monotonic() - started, len(quotas._late_refunds)  # noqa: SLF001

    held, took, left = client.portal.call(work)  # type: ignore[attr-defined]
    assert (held, left) == (1, 0)
    assert took < 1


@pytest.mark.parametrize("path", PATHS, ids=lambda p: p.name)
def test_a_request_refunded_by_a_slow_redis_gets_its_charge_back_in_the_background(
    client: TestClient,
    transcribed_account: _Account,
    monkeypatch: pytest.MonkeyPatch,
    path: _Path,
):
    """Redis answers in more than the refund limit: the response stays bounded and the refund still lands."""
    monkeypatch.setattr(quotas, "REFUND_TIMEOUT_S", 0.3)
    ctx = client.app.state.ctx  # type: ignore[attr-defined]
    slow = _SlowZrem(ctx.queue.pool, 1.0)
    monkeypatch.setattr(ctx.queue, "pool", slow)
    started = time.monotonic()
    cancelled, _ = _cancel_at(client, path, transcribed_account, "none", "enqueue-fails", monkeypatch)
    assert not cancelled
    assert time.monotonic() - started < 2.5
    client.portal.call(_settle_late_refunds)  # type: ignore[attr-defined]
    assert _charged(transcribed_account.api) == 0, "the refund that outlived its limit never reached Redis"
    assert slow.sent == 1


@pytest.mark.parametrize("how", ["none", "asyncio", "anyio"])
@pytest.mark.parametrize("path", PATHS, ids=lambda p: p.name)
def test_an_enqueue_that_hangs_ends_in_bounded_time_marks_the_request_failed_and_refunds_it(  # noqa: PLR0913, PLR0917
    client: TestClient,
    transcribed_account: _Account,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    path: _Path,
    how: str,
):
    account = transcribed_account
    before = path.rows(services, account)
    started = time.monotonic()
    cancelled, landed = _cancel_at(client, path, account, how, "enqueue-hangs", monkeypatch)
    assert time.monotonic() - started < 5, "the request is pinned by an enqueue that never answers"
    assert cancelled is (how != "none"), "a cancellation must go on; an uncancelled request ends with its own error"
    assert landed == []
    assert path.rows(services, account) == before + path.per_request
    assert _states(services, account, path) - {"done"} == {"failed"}
    assert _charged(account.api) == 0
    assert _checked_out(client) == 0


@pytest.mark.parametrize("point", ["enqueue-hangs", "enqueue-lost-reply"])
@pytest.mark.parametrize("path", PATHS, ids=lambda p: p.name)
def test_a_job_that_reaches_redis_after_the_request_was_failed_is_skipped_by_the_worker(  # noqa: PLR0913, PLR0917
    client: TestClient,
    transcribed_account: _Account,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    path: _Path,
    point: str,
):
    """The enqueue timed out (the job never arrived, or arrived and its reply was lost); the real worker skips it."""
    from eclume_server.db.session import make_engine  # noqa: PLC0415
    from eclume_server.summaries import run_summary  # noqa: PLC0415
    from eclume_server.summary_chat import run_summary_chat  # noqa: PLC0415

    account = transcribed_account
    _, landed = _cancel_at(client, path, account, "none", point, monkeypatch)
    assert landed == ([path.enqueue] if point == "enqueue-lost-reply" else [])
    summaries = path.enqueue == "enqueue_summarize"
    query = (
        "SELECT id FROM summaries WHERE transcript_id = :k AND status = 'failed'"
        if summaries
        else "SELECT id FROM summary_chat_messages WHERE recording_id = :k AND role = 'assistant'"
    )

    async def failed_id(conn: Any) -> str:  # noqa: ANN401
        key = account.transcript_id if summaries else account.recording_id
        return str((await conn.execute(text(query), {"k": key})).scalars().first())

    async def late_job(message_id: str) -> str:
        engine = make_engine(services.settings.database_url)
        try:
            job = run_summary if summaries else run_summary_chat
            return str(await job({"engine": engine, "settings": services.settings}, UUID(message_id)))
        finally:
            await engine.dispose()

    assert _states(services, account, path) - {"done"} == {"failed"}
    outcome = run(late_job(run(services.sql(failed_id))))
    assert " já failed" in outcome, outcome
    assert _states(services, account, path) - {"done"} == {"failed"}, "the late job ran for a failed request"
    assert _charged(account.api) == 0


def test_the_server_stops_promptly_while_an_enqueue_hangs(
    services: Services, admin: Api, make_user: Callable[..., Account], monkeypatch: pytest.MonkeyPatch
):
    """Shutdown waits for the requests in flight: one pinned on a Redis that never answers must end in `REDIS_TIMEOUT_S`."""
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from eclume_server.app import create_app  # noqa: PLC0415
    from eclume_server_testing.api import login  # noqa: PLC0415

    assert admin.post("/api/v1/admin/agent-providers", json=CLAUDE).status_code == 201
    user = make_user()
    threads = ThreadPoolExecutor(1)
    with TestClient(create_app(services.settings), base_url="https://testserver") as own:
        api = login(own, user.email)
        recording = transcribed(api, services.settings)
        ctx = own.app.state.ctx  # type: ignore[attr-defined]

        async def hang(*_args: Any, **_kwargs: Any) -> None:  # noqa: ANN401
            await asyncio.sleep(30)  # a Redis that accepted the job and never answers (past every bound here)

        monkeypatch.setattr(ctx.queue, "enqueue_summary_chat", hang)
        pinned = threads.submit(api.post, f"/api/v1/recordings/{recording['id']}/summary/chat", json={"message": "x"})
        time.sleep(0.7)  # the request is saved and waiting on its enqueue
        assert not pinned.done()
        stopping = time.monotonic()
    stopped_in = time.monotonic() - stopping
    threads.shutdown()
    print(f"\nSHUTDOWN with a hung enqueue took {stopped_in:.1f}s")  # noqa: T201
    assert stopped_in < REDIS_BOUND_S + 3, f"the shutdown waited {stopped_in:.1f}s for a pinned request"


def _answers(services: Services, session_id: str, status: str) -> int:
    query = "SELECT count(*) FROM agent_messages WHERE session_id = :s AND role = 'assistant' AND status = :st"
    return _count(services, query, s=session_id, st=status)


@pytest.mark.parametrize("how", ["none", "asyncio", "anyio"])
@pytest.mark.parametrize("point", ["fails", "hangs", "lost-reply", "late"])
def test_a_failed_agent_enqueue_fails_the_answer_refunds_once_frees_the_conversation_and_the_late_job_is_skipped(  # noqa: PLR0913, PLR0915, PLR0917
    client: TestClient,
    transcribed_account: _Account,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    point: str,
    how: str,
):
    """`post_message`: the enqueue errors, hangs, or lands with its reply lost or 2.5 s late, cancelled or not."""
    from eclume_server.agent_sessions import run_agent_turn_job  # noqa: PLC0415
    from eclume_server.db.session import make_engine  # noqa: PLC0415
    from eclume_server.routes import agent as agent_route  # noqa: PLC0415

    account = transcribed_account
    session_id = account.api.post("/api/v1/agent/sessions", json={"title": ""}).json()["id"]
    ctx = client.app.state.ctx  # type: ignore[attr-defined]
    monkeypatch.setattr(quotas, "REDIS_TIMEOUT_S", 0.5)
    real_enqueue = agent_route.enqueue_turn
    landed: list[str] = []
    tasks: list[asyncio.Future[None]] = []

    async def land(*args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        await real_enqueue(*args, **kwargs)
        landed.append(str(args[1]))

    async def enqueue(*args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        if point == "fails":
            await asyncio.sleep(0.3)
            raise ConnectionError("the queue went away")
        if point == "lost-reply":
            await land(*args, **kwargs)
        if point == "late":  # the job is in flight and reaches Redis 2.5 s later, long after the timeout

            async def later() -> None:
                await asyncio.sleep(2.5)
                await land(*args, **kwargs)

            tasks.append(asyncio.ensure_future(later()))
        await asyncio.sleep(12)  # past every bound here

    monkeypatch.setattr(agent_route, "enqueue_turn", enqueue)
    principal = Principal(account.user_id, "pat", ALL)
    body = agent_route.AgentMessageCreate(message="O que foi combinado?")
    started = time.monotonic()
    cancelled = client.portal.call(  # type: ignore[attr-defined]
        _cancelled, lambda: agent_route.post_message(UUID(session_id), body, principal, ctx), how, 0.15
    )
    assert time.monotonic() - started < 5, "the request is pinned by an enqueue that does not answer"
    assert cancelled is (how != "none")
    assert (_answers(services, session_id, "failed"), _answers(services, session_id, "queued")) == (1, 0)
    assert _charged(account.api) == 0, "the failed request stays charged (or was refunded twice)"
    assert _checked_out(client) == 0

    async def finish_late() -> None:
        await asyncio.gather(*tasks)

    client.portal.call(finish_late)  # type: ignore[attr-defined]
    assert len(landed) == (1 if point in {"lost-reply", "late"} else 0)
    # The conversation is free: a new question is accepted (this time the real enqueue).
    monkeypatch.setattr(agent_route, "enqueue_turn", real_enqueue)
    assert (
        account.api.post(f"/api/v1/agent/sessions/{session_id}/messages", json={"message": "De novo."}).status_code
        == 202
    )
    # The job that landed late finds the answer failed and does nothing.
    if landed:

        async def late_job() -> str:
            engine = make_engine(services.settings.database_url)
            try:
                return str(await run_agent_turn_job({"engine": engine, "settings": services.settings}, landed[0]))
            finally:
                await engine.dispose()

        assert run(late_job()) == "resposta fora da fila"
        assert _answers(services, session_id, "failed") == 1


def test_an_agent_job_that_started_before_the_mark_drops_its_result(
    client: TestClient, transcribed_account: _Account, services: Services, monkeypatch: pytest.MonkeyPatch
):
    """Accepted: it still runs, the answer is already failed, so the result is dropped (the user was refunded)."""
    from types import SimpleNamespace  # noqa: PLC0415

    from eclume_server import agent_sessions  # noqa: PLC0415
    from eclume_server.db.session import make_engine  # noqa: PLC0415

    account = transcribed_account
    session_id = account.api.post("/api/v1/agent/sessions", json={"title": ""}).json()["id"]
    answer = account.api.post(f"/api/v1/agent/sessions/{session_id}/messages", json={"message": "Olá"}).json()["answer"]

    async def provider(_ctx: Any) -> None:  # noqa: ANN401
        return None

    async def run_agent(*_args: Any) -> Any:  # noqa: ANN401
        # The job is running when the enqueue of the request is given up: the mark comes in the middle.
        await agent_sessions.abandon_answer(engine, UUID(str(account.user_id)), UUID(answer["id"]))
        return SimpleNamespace(files=[], proposals=[], message="tarde demais", calls=[], completion=None, sources=[])

    monkeypatch.setattr(agent_sessions, "chat_provider", provider)
    monkeypatch.setattr(agent_sessions, "run_agent", run_agent)

    async def job() -> str:
        nonlocal engine
        engine = make_engine(services.settings.database_url)
        try:
            ctx = {"engine": engine, "settings": services.settings, "storage": client.app.state.ctx.storage}  # type: ignore[attr-defined]
            return str(await agent_sessions.run_agent_turn_job(ctx, answer["id"]))
        finally:
            await engine.dispose()

    engine: Any = None
    assert run(job()) == "resposta abandonada"
    assert _answers(services, session_id, "failed") == 1
    assert _answers(services, session_id, "done") == 0


class _FakeBucket:
    """The bucket of the reply's files: `put_object` can be held, and it records what was put and removed."""

    def __init__(self, *, hold: bool = False) -> None:
        self.hold = hold
        self.put: list[str] = []
        self.deleted: list[str] = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        if not hold:
            self.release.set()

    async def put_object(self, key: str, _body: bytes, _content_type: str) -> None:
        self.put.append(key)
        self.entered.set()
        await self.release.wait()

    async def delete_keys(self, keys: list[str]) -> None:
        self.deleted.extend(keys)


def _agent_reply(
    account: _Account, monkeypatch: pytest.MonkeyPatch, *, files: int = 0, before: Callable[[], Any] | None = None
) -> tuple[str, str]:
    """An open answer (its job not run), with the agent and its provider replaced; returns the session and answer ids."""
    from types import SimpleNamespace  # noqa: PLC0415

    from eclume_server import agent_sessions  # noqa: PLC0415
    from eclume_server.agents.agent_tools import ProducedFile  # noqa: PLC0415

    session_id = account.api.post("/api/v1/agent/sessions", json={"title": ""}).json()["id"]
    answer = account.api.post(f"/api/v1/agent/sessions/{session_id}/messages", json={"message": "Olá"}).json()["answer"]

    async def provider(_ctx: Any) -> None:  # noqa: ANN401
        return None

    async def run_agent(*_args: Any) -> Any:  # noqa: ANN401
        if before is not None:
            await before()
        produced = [ProducedFile(f"nota{n}.md", "md", "conteúdo") for n in range(files)]
        return SimpleNamespace(files=produced, proposals=[], message="pronto", calls=[], completion=None, sources=[])

    monkeypatch.setattr(agent_sessions, "chat_provider", provider)
    monkeypatch.setattr(agent_sessions, "run_agent", run_agent)
    return session_id, answer["id"]


def test_a_reply_does_not_hold_a_lock_or_a_connection_while_its_files_upload(
    services: Services, transcribed_account: _Account, monkeypatch: pytest.MonkeyPatch
):
    """The upload may take minutes: with it in flight, the answer is free (an abandon goes through) and no connection is held."""
    from eclume_server import agent_sessions  # noqa: PLC0415
    from eclume_server.db.session import make_engine  # noqa: PLC0415

    account = transcribed_account
    session_id, answer_id = _agent_reply(account, monkeypatch, files=1)
    owner = UUID(str(account.user_id))

    async def scenario() -> tuple[int, str, _FakeBucket]:
        engine = make_engine(services.settings.database_url)
        bucket = _FakeBucket(hold=True)
        ctx = {"engine": engine, "settings": services.settings, "storage": bucket}
        task = asyncio.ensure_future(agent_sessions.run_agent_turn_job(ctx, answer_id))
        try:
            await asyncio.wait_for(bucket.entered.wait(), 10)
            held = engine.pool.checkedout()
            await asyncio.wait_for(agent_sessions.abandon_answer(engine, owner, UUID(answer_id)), 2)
        finally:
            bucket.release.set()
        try:
            return held, str(await task), bucket
        finally:
            await engine.dispose()

    held, outcome, bucket = run(scenario())
    assert held == 0, "a connection was held while the files uploaded"
    assert outcome == "resposta abandonada"
    assert bucket.deleted == bucket.put != [], "the files of a refused reply were left in the bucket"
    assert _answers(services, session_id, "failed") == 1


def test_a_finished_answer_that_a_poll_marked_expired_is_still_delivered(
    services: Services, transcribed_account: _Account, monkeypatch: pytest.MonkeyPatch
):
    """The work finished and the user was charged: the reply is delivered, unlike one failed because its enqueue failed."""
    from eclume_server import agent_sessions  # noqa: PLC0415
    from eclume_server.db.session import make_engine, user_tx  # noqa: PLC0415

    account = transcribed_account
    owner = UUID(str(account.user_id))
    engine_box: list[Any] = []

    async def poll_expires() -> None:  # the 15 min poll: marks the open reply failed while the job still runs
        monkeypatch.setattr(agent_sessions, "STALE_AFTER", timedelta(0))
        async with user_tx(engine_box[0], owner) as conn:
            await agent_sessions.expire_stale(conn)

    session_id, answer_id = _agent_reply(account, monkeypatch, before=poll_expires)

    async def scenario() -> str:
        engine = make_engine(services.settings.database_url)
        engine_box.append(engine)
        try:
            ctx = {"engine": engine, "settings": services.settings, "storage": _FakeBucket()}
            return str(await agent_sessions.run_agent_turn_job(ctx, answer_id))
        finally:
            await engine.dispose()

    assert run(scenario()) == "done"
    assert _answers(services, session_id, "done") == 1
    query = "SELECT count(*) FROM agent_messages WHERE id = :m AND content = 'pronto' AND error IS NULL"
    assert _count(services, query, m=answer_id) == 1


def test_deleting_the_conversation_while_its_reply_is_written_does_not_deadlock(
    services: Services, transcribed_account: _Account, monkeypatch: pytest.MonkeyPatch
):
    """The delete arrives between the reply's first write and its file row, the interleaving that deadlocked."""
    import threading  # noqa: PLC0415

    from sqlalchemy import event  # noqa: PLC0415

    from eclume_server import agent_sessions  # noqa: PLC0415
    from eclume_server.db.session import make_engine, user_tx  # noqa: PLC0415

    account = transcribed_account
    owner = UUID(str(account.user_id))
    session_id, answer_id = _agent_reply(account, monkeypatch, files=1)
    errors: list[BaseException] = []

    def delete_conversation() -> None:
        async def go() -> None:
            engine = make_engine(services.settings.database_url)
            try:
                async with user_tx(engine, owner) as conn:
                    await agent_sessions.delete_session(conn, UUID(session_id))
            finally:
                await engine.dispose()

        try:
            asyncio.run(go())
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    deleter = threading.Thread(target=delete_conversation)
    fired: list[bool] = []

    def before_execute(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:  # noqa: ANN401
        if "INSERT INTO agent_files" in statement and not fired:
            fired.append(True)
            deleter.start()
            time.sleep(1.5)  # the delete takes the conversation and reaches for the answer, which the reply holds

    async def scenario() -> str:
        engine = make_engine(services.settings.database_url)
        event.listen(engine.sync_engine, "before_cursor_execute", before_execute)
        try:
            ctx = {"engine": engine, "settings": services.settings, "storage": _FakeBucket()}
            return str(await agent_sessions.run_agent_turn_job(ctx, answer_id))
        finally:
            await engine.dispose()

    outcome = run(scenario())
    deleter.join(30)
    assert errors == [], f"the delete failed: {errors}"
    assert outcome == "done", outcome
    assert _count(services, "SELECT count(*) FROM agent_sessions WHERE id = :s", s=session_id) == 0


def _lost_commit_reply(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> None:
    """The reply's transaction commits, then `error` is raised as if the commit's answer never came back."""
    from contextlib import asynccontextmanager  # noqa: PLC0415

    from eclume_server import agent_sessions  # noqa: PLC0415

    real_tx, real_deliver = agent_sessions.user_tx, agent_sessions._deliver  # noqa: SLF001
    delivering: list[bool] = []

    async def deliver(*args: Any) -> None:  # noqa: ANN401
        delivering.append(True)
        await real_deliver(*args)

    @asynccontextmanager
    async def tx(engine: Any, owner: UUID) -> Any:  # noqa: ANN401
        async with real_tx(engine, owner) as conn:
            yield conn
        if delivering:
            delivering.clear()
            raise error

    monkeypatch.setattr(agent_sessions, "_deliver", deliver)
    monkeypatch.setattr(agent_sessions, "user_tx", tx)


@pytest.mark.parametrize("error", [TimeoutError(), asyncio.CancelledError(), ConnectionError("reset")], ids=type)
def test_a_delivered_reply_keeps_its_files_when_its_commit_lands_and_the_reply_is_lost(
    services: Services, transcribed_account: _Account, monkeypatch: pytest.MonkeyPatch, error: BaseException
):
    from eclume_server import agent_sessions  # noqa: PLC0415
    from eclume_server.db.session import make_engine  # noqa: PLC0415

    account = transcribed_account
    session_id, answer_id = _agent_reply(account, monkeypatch, files=1)
    _lost_commit_reply(monkeypatch, error)

    async def scenario() -> tuple[str, _FakeBucket]:
        engine = make_engine(services.settings.database_url)
        bucket = _FakeBucket()
        try:
            ctx = {"engine": engine, "settings": services.settings, "storage": bucket}
            try:
                return str(await agent_sessions.run_agent_turn_job(ctx, answer_id)), bucket
            except asyncio.CancelledError:
                return "cancelled", bucket
        finally:
            await engine.dispose()

    _, bucket = run(scenario())
    assert _answers(services, session_id, "done") == 1, "the commit landed, the reply is delivered"
    assert len(bucket.put) == 1
    assert bucket.deleted == [], "a delivered reply lost its files"
    owned = _count(
        services,
        "SELECT count(*) FROM agent_files WHERE message_id = :m AND storage_key = :k",
        m=answer_id,
        k=bucket.put[0],
    )
    assert owned == 1


def test_files_left_by_a_failure_before_the_commit_are_queued_by_the_reconciliation_once_and_only_when_unowned(
    services: Services, transcribed_account: _Account, monkeypatch: pytest.MonkeyPatch
):
    from datetime import UTC, datetime  # noqa: PLC0415

    from eclume_server import agent_sessions  # noqa: PLC0415
    from eclume_server.db.session import make_engine  # noqa: PLC0415
    from eclume_server.storage import Storage  # noqa: PLC0415
    from eclume_server.storage_deletions import reconcile  # noqa: PLC0415

    account = transcribed_account
    storage = Storage(services.settings)
    failed_session, failed_answer = _agent_reply(account, monkeypatch, files=1)
    real_deliver = agent_sessions._deliver  # noqa: SLF001
    calls: list[bool] = []

    async def deliver(*args: Any) -> None:  # noqa: ANN401
        calls.append(True)
        if len(calls) == 1:
            raise ConnectionError("the connection dropped before the commit")
        await real_deliver(*args)

    monkeypatch.setattr(agent_sessions, "_deliver", deliver)

    async def job(answer_id: str) -> str:
        engine = make_engine(services.settings.database_url)
        try:
            ctx = {"engine": engine, "settings": services.settings, "storage": storage}
            return str(await agent_sessions.run_agent_turn_job(ctx, answer_id))
        finally:
            await engine.dispose()

    assert run(job(failed_answer)).startswith("falhou")
    kept_session, kept_answer = _agent_reply(account, monkeypatch, files=1)
    monkeypatch.setattr(agent_sessions, "_deliver", deliver)
    assert run(job(kept_answer)) == "done"

    def keys(session_id: str) -> set[str]:
        return set(run(storage.list_keys(f"users/{account.user_id}/agent/{session_id}/")))

    [left] = keys(failed_session)  # failed before the commit: the file stays in the bucket, no row owns it
    [owned] = keys(kept_session)
    assert _count(services, "SELECT count(*) FROM agent_files WHERE storage_key = :k", k=left) == 0
    assert _count(services, "SELECT count(*) FROM agent_files WHERE storage_key = :k", k=owned) == 1

    def reconciled(now: datetime) -> None:
        async def go() -> int:
            engine = make_engine(services.settings.database_url)
            try:
                return await reconcile(engine, storage, now=now)
            finally:
                await engine.dispose()

        run(go())

    queued = "SELECT count(*) FROM storage_deletions WHERE key = :k"
    reconciled(datetime.now(UTC))
    assert _count(services, queued, k=left) == 0, "queued before ORPHAN_AGE"
    later = datetime.now(UTC) + timedelta(days=2)
    reconciled(later)
    reconciled(later)
    assert _count(services, queued, k=left) == 1, "the orphan is queued once"
    assert _count(services, queued, k=owned) == 0, "a file a row owns was queued"


def test_a_reply_for_a_deleted_conversation_removes_its_files_at_once(
    services: Services, transcribed_account: _Account, monkeypatch: pytest.MonkeyPatch
):
    from eclume_server import agent_sessions  # noqa: PLC0415
    from eclume_server.db.session import make_engine, user_tx  # noqa: PLC0415

    account = transcribed_account
    owner = UUID(str(account.user_id))
    engine_box: list[Any] = []
    box: dict[str, str] = {}

    async def delete_conversation() -> None:  # the conversation goes while the agent works
        async with user_tx(engine_box[0], owner) as conn:
            await agent_sessions.delete_session(conn, UUID(box["session"]))

    session_id, answer_id = _agent_reply(account, monkeypatch, files=1, before=delete_conversation)
    box["session"] = session_id

    async def scenario() -> tuple[str, _FakeBucket]:
        engine = make_engine(services.settings.database_url)
        engine_box.append(engine)
        bucket = _FakeBucket()
        try:
            ctx = {"engine": engine, "settings": services.settings, "storage": bucket}
            return str(await agent_sessions.run_agent_turn_job(ctx, answer_id)), bucket
        finally:
            await engine.dispose()

    outcome, bucket = run(scenario())
    assert outcome == "resposta abandonada"
    assert bucket.deleted == bucket.put != [], "the files of a refused reply were left"


# --- a confirmed Agent action whose job cannot be enqueued (holetz/eclume#846) ----------------------------


def _proposal(services: Services, account: _Account) -> str:
    """A proposal of the Agent to put the tag `auditoria` on the account's recording."""
    values = {
        "u": str(account.user_id),
        "p": json.dumps({"add": ["auditoria"], "remove": []}),
        "t": json.dumps([{"recording_id": account.recording_id, "title": "Reunião"}]),
    }

    async def insert(conn: Any) -> str:  # noqa: ANN401
        query = (
            "INSERT INTO agent_actions (owner_id, tool, params, summary, targets) "
            "VALUES (:u, 'tag_recordings', CAST(:p AS jsonb), 'Tags', CAST(:t AS jsonb)) RETURNING id"
        )
        return str((await conn.execute(text(query), values)).scalar_one())

    return str(run(services.sql(insert)))


def _run_action(services: Services, action_id: str) -> str:
    async def go(redis: ArqRedis) -> str:
        engine = session.make_engine(services.settings.database_url)
        try:
            return await agent_actions.run_agent_action_job({"engine": engine, "redis": redis}, action_id)
        finally:
            await engine.dispose()

    return str(_redis_run(services, go))


@pytest.mark.parametrize("trouble", TROUBLES)
def test_a_confirmed_action_that_is_not_enqueued_fails_with_nothing_changed_and_its_late_job_is_skipped(
    client: TestClient, transcribed_account: _Account, services: Services, trouble: str
):
    account = transcribed_account
    action_id = _proposal(services, account)
    url = f"/api/v1/agent/actions/{action_id}/confirm"
    with proxied_redis(client, trouble=trouble, at=ENQUEUE) as redis:
        response = _ends(client, lambda: account.api.post(url))
        assert response.status_code == 202, response.text
        body = response.json()
        assert (body["status"], body["error"]["code"]) == ("failed", "action_not_started")
        again = account.api.post(url)
        assert (again.status_code, again.json()["status"]) == (202, "failed")
        assert redis.asked == 1, "confirming again must not enqueue"
    # The job that landed with its reply lost (or lands now) finds the action failed.
    assert _run_action(services, action_id) == "ação fora da fila"
    assert account.api.get(f"/api/v1/agent/actions/{action_id}").json()["status"] == "failed"
    assert "auditoria" not in account.api.get(f"/api/v1/recordings/{account.recording_id}").json()["tags"]


def test_a_confirmed_action_that_started_before_the_mark_goes_on(
    client: TestClient, transcribed_account: _Account, services: Services, monkeypatch: pytest.MonkeyPatch
):
    account = transcribed_account
    action_id = _proposal(services, account)
    ctx = client.app.state.ctx  # type: ignore[attr-defined]

    async def starts_and_hangs(*_args: Any, **_kwargs: Any) -> None:  # noqa: ANN401
        async with session.system_tx(ctx.engine) as conn:
            await conn.execute(text("UPDATE agent_actions SET status = 'running' WHERE id = :a"), {"a": action_id})
        await asyncio.sleep(12)

    monkeypatch.setattr(agent_actions, "enqueue_action", starts_and_hangs)
    monkeypatch.setattr("eclume_server.routes.agent.enqueue_action", starts_and_hangs, raising=False)
    response = _ends(client, lambda: account.api.post(f"/api/v1/agent/actions/{action_id}/confirm"))
    assert (response.status_code, response.json()["status"]) == (202, "running")
    assert _run_action(services, action_id) == "done"


def test_a_confirmed_action_whose_client_leaves_is_not_left_queued_with_no_job(
    client: TestClient, transcribed_account: _Account, services: Services
):
    from eclume_server.routes import agent as agent_route  # noqa: PLC0415

    account = transcribed_account
    action_id = _proposal(services, account)
    principal = Principal(account.user_id, "pat", ALL)
    with proxied_redis(client, trouble="hangs", at=ENQUEUE):
        ctx = client.app.state.ctx  # type: ignore[attr-defined]
        request = lambda: agent_route.post_confirm(UUID(action_id), principal, ctx)  # noqa: E731
        assert client.portal.call(_cancelled, request, "asyncio", 0.5)  # type: ignore[attr-defined]
    assert account.api.get(f"/api/v1/agent/actions/{action_id}").json()["status"] == "failed"


@pytest.mark.parametrize("trouble", ["hangs", "lost-reply"])
@pytest.mark.parametrize("replies", STEPS)
def test_a_confirmed_action_ends_whatever_the_step_redis_goes_silent_at_and_runs_once_or_never(
    client: TestClient, transcribed_account: _Account, services: Services, replies: int, trouble: str
):
    account = transcribed_account
    action_id = _proposal(services, account)
    with proxied_redis(client, trouble=trouble, after=replies):
        response = _ends(client, lambda: account.api.post(f"/api/v1/agent/actions/{action_id}/confirm"))
    status = response.json()["status"]
    assert (response.status_code, status in {"queued", "failed"}) == (202, True), response.text
    jobs = _take_action_jobs(services, action_id)
    if status == "queued":  # the answer says it is on its way: the job is there
        assert jobs == [f"agent_action:{action_id}"]
    assert _run_action(services, action_id) == ("done" if status == "queued" else "ação fora da fila")
    assert _run_action(services, action_id) != "done"
    tags = account.api.get(f"/api/v1/recordings/{account.recording_id}").json()["tags"]
    assert ("auditoria" in tags) is (status == "queued")


def test_a_slow_redis_that_answers_starts_the_confirmed_action(
    client: TestClient, transcribed_account: _Account, services: Services, monkeypatch: pytest.MonkeyPatch
):
    account = transcribed_account
    action_id = _proposal(services, account)
    with slow_redis(client, monkeypatch):
        url = f"/api/v1/agent/actions/{action_id}/confirm"
        response = _ends(client, lambda: account.api.post(url), waits=10)
    assert (response.status_code, response.json()["status"]) == (202, "queued")
    assert _take_action_jobs(services, action_id) == [f"agent_action:{action_id}"]
    assert _run_action(services, action_id) == "done"


def _take_action_jobs(services: Services, action_id: str) -> list[str]:
    """The jobs of the action, taken off the queue (these tests run the action by themselves)."""

    async def take(redis: ArqRedis) -> list[str]:
        jobs = [job_id for job_id in await redis.zrange(AGENT_QUEUE, 0, -1) if action_id.encode() in job_id]
        if jobs:
            await redis.zrem(AGENT_QUEUE, *jobs)
        return [job_id.decode() for job_id in jobs]

    return list(_redis_run(services, take))
