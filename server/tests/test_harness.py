"""Tests of the harness itself: what two test sessions on the same services must not share."""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import pytest
import redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from eclume_server import dictation
from eclume_server_testing import harness

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    from eclume_server_testing.harness import Services


@pytest.fixture
def claims(services: Services, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[harness.RedisClaim]]:
    """Claims under keys of this test only, so that it never takes the database of a live session."""
    monkeypatch.setattr(harness, "REDIS_CLAIM_KEY", f"{services.database}:claim:{{}}")
    taken: list[harness.RedisClaim] = []
    yield taken
    for claim in taken:
        claim.release()


@pytest.mark.parametrize(("worker", "expected"), [(None, 1), ("gw0", 1), ("gw3", 4), ("gw14", 15), ("gw15", 1)])
def test_the_worker_decides_the_redis_database(
    worker: str | None, expected: int, claims: list[harness.RedisClaim], monkeypatch: pytest.MonkeyPatch
):
    if worker is None:
        monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    else:
        monkeypatch.setenv("PYTEST_XDIST_WORKER", worker)
    claims.append(harness.claim_redis_database())
    assert claims[0].database == expected


def test_a_database_held_by_a_live_session_is_left_alone(
    claims: list[harness.RedisClaim], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw1")
    claims.extend(harness.claim_redis_database() for _ in range(3))
    assert [claim.database for claim in claims] == [2, 3, 4]
    claims.pop(0).release()
    claims.append(harness.claim_redis_database())
    assert claims[-1].database == 2


def test_the_claim_of_a_dead_session_is_taken_over(claims: list[harness.RedisClaim], monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    dead = harness.claim_redis_database()
    dead.holder.close()  # a killed process leaves its key behind, never its connection
    claims.append(harness.claim_redis_database())
    assert claims[0].database == dead.database == 1


def test_no_free_database_is_a_clear_failure(claims: list[harness.RedisClaim]):
    claims.extend(harness.claim_redis_database() for _ in range(harness.REDIS_DATABASES))
    with pytest.raises(RuntimeError, match="every Redis database is held"):
        harness.claim_redis_database()


def test_the_session_holds_the_database_it_uses(services: Services):
    database = services.settings.redis_url.rsplit("/", 1)[1]
    assert int(database) == services.redis_claim.database
    with redis.Redis.from_url(harness.REDIS_URL) as client:
        assert client.get(harness.REDIS_CLAIM_KEY.format(database)) == str(services.redis_claim.client_id).encode()


def test_migrations_of_two_sessions_take_turns(services: Services):
    """The roles belong to the cluster, and Postgres refuses two sessions writing the same one at once."""

    async def go() -> list[str]:
        engine = create_async_engine(services.settings.database_url)
        try:
            async with harness.cluster_lock():
                waiting = asyncio.create_task(harness.migrate(engine))
                done, _ = await asyncio.wait({waiting}, timeout=1)
                assert not done
            return await waiting
        finally:
            await engine.dispose()

    assert harness.run(go()) == []


def test_no_test_calls_the_products_migrate_directly():
    """It would write the roles of the cluster outside the turn of `harness.migrate`."""
    direct = [
        path.name
        for path in sorted(Path(__file__).parent.glob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.ImportFrom)
        and node.module == "eclume_server.db.migrate"
        and {"migrate", "enable_runtime_login"} & {alias.name for alias in node.names}
    ]
    assert direct == []


def test_the_dictation_channels_belong_to_the_session(services: Services):
    """Redis pub/sub reaches every database of the server: a shared name would answer another session's request."""
    # Every one of the module: a new channel fails here until conftest.py names it too.
    channels = {name: value for name, value in vars(dictation).items() if name.endswith("_CHANNEL")}
    assert channels == {
        "ASR_CHANNEL": f"eclume:gpu:dictation:{services.database}",
        "WARM_UP_CHANNEL": f"eclume:gpu:dictation:warm-up:{services.database}",
        "REWRITE_CHANNEL": f"eclume:rewrite:{services.database}",
    }


def test_a_connection_of_the_suite_pays_one_scram_iteration(services: Services):
    del services  # it stored the password of the role

    async def go() -> str:
        engine = create_async_engine(harness.DATABASE_URL)
        try:
            async with engine.connect() as conn:
                query = text("SELECT rolpassword FROM pg_authid WHERE rolname = 'eclume_server'")
                return (await conn.execute(query)).scalar_one()
        finally:
            await engine.dispose()

    assert harness.run(go()).startswith("SCRAM-SHA-256$1:")


@pytest.mark.parametrize("already", [False, True])
def test_the_rows_of_one_key_are_stored_after_the_others(services: Services, *, already: bool):
    keys = [uuid4(), uuid4()]
    first, last = keys if already else reversed(keys)

    async def create(conn: Any) -> None:  # noqa: ANN401
        await conn.execute(text("CREATE TABLE stored (id uuid)"))
        for key in keys:
            await conn.execute(text("INSERT INTO stored VALUES (:key)"), {"key": key})

    async def read(conn: Any) -> list[UUID]:  # noqa: ANN401
        return list((await conn.execute(text("SELECT id FROM stored ORDER BY ctid"))).scalars())

    owner_url = harness.DATABASE_URL.rsplit("/", 1)[0] + f"/{services.database}"

    async def as_owner(fn: Callable[[Any], Awaitable[Any]]) -> Any:  # noqa: ANN401
        engine = create_async_engine(owner_url)
        try:
            async with engine.begin() as conn:
                return await fn(conn)
        finally:
            await engine.dispose()

    harness.run(as_owner(create))
    try:
        assert harness.run(as_owner(read)) == keys
        harness.store_last(services, "stored", "id", last)
        assert harness.run(as_owner(read)) == [first, last]
    finally:
        harness.run(as_owner(lambda conn: conn.execute(text("DROP TABLE stored"))))
