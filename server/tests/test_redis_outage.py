"""A Redis that stops answering: the quota never holds the API's database pool (holetz/eclume#719).

The silent Redis is a bound socket nobody accepts from: the kernel completes the handshake and nothing ever
answers, which is what a hung server looks like to the client. It replaces the queue's pool of the session app
for the test.
"""

from __future__ import annotations

import asyncio
import socket
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
from arq.connections import ArqRedis, RedisSettings, create_pool

from eclume_server.db import session
from eclume_server.problems import ApiProblemError
from eclume_server.quotas import agent_requests_used, refund_agent_request, take_agent_request

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from fastapi.testclient import TestClient

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

POOL = session.API_POOL[0] + session.API_POOL[1]
CALLS = POOL + 6  # more simultaneous calls than the API pool holds
ANSWERS_IN_S = 1.5  # what `/me` may take while the others hang: they hold nothing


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


# --- the take and the refund against a Redis that stops answering ---------------------------------


class _LostReply:
    """A Redis whose script runs for real and whose reply never arrives (a connection that dropped after the send)."""

    def __init__(self, real: ArqRedis) -> None:
        self.real = real

    def register_script(self, body: str) -> Any:  # noqa: ANN401
        script = self.real.register_script(body)

        async def call(**kwargs: Any) -> int:  # noqa: ANN401
            await script(**kwargs)
            await asyncio.sleep(60)
            return 0

        return call

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401
        return getattr(self.real, name)


def _redis_run(services: Services, work: Callable[[ArqRedis], Any]) -> Any:  # noqa: ANN401
    async def go() -> Any:  # noqa: ANN401
        redis = await create_pool(RedisSettings.from_dsn(services.settings.redis_url))
        try:
            return await work(redis)
        finally:
            await redis.aclose()

    return asyncio.run(go())


def test_a_take_whose_reply_is_lost_is_refused_and_not_left_charged(
    services: Services, make_user: Callable[..., Account]
):
    owner = make_user().user_id

    async def work(redis: ArqRedis) -> tuple[float, str, int]:
        started = time.monotonic()
        try:
            await asyncio.wait_for(take_agent_request(_LostReply(redis), owner, None), timeout=10)  # type: ignore[arg-type]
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
