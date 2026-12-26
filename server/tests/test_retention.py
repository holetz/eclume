"""Minimal retention: expired sessions and old terminal uploads disappear in the `purge_expired` cron."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text

from eclume_server import worker
from eclume_server.db.session import make_engine
from eclume_server.worker import purge_stale_rows
from eclume_server_testing.api import audio_bytes, upload_file
from eclume_server_testing.harness import run, store_last

if TYPE_CHECKING:
    from collections.abc import Callable

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services


def _sql(services: Services, statement: str, **params: Any) -> Any:  # noqa: ANN401
    async def go(conn: Any) -> Any:  # noqa: ANN401
        result = await conn.execute(text(statement), params)
        return result.all() if result.returns_rows else None

    return run(services.sql(go))


def _purge(services: Services, now: datetime) -> dict[str, int]:
    async def go() -> dict[str, int]:
        engine = make_engine(services.settings.database_url)
        try:
            return await purge_stale_rows(engine, now)
        finally:
            await engine.dispose()

    return run(go())


def _expired_session(services: Services, account: Account) -> None:
    sql = (
        "INSERT INTO sessions (token_hash, csrf_token, user_id, expires_at) "
        "VALUES ('expired of ' || :u, 'x', CAST(:u AS uuid), now() - interval '3 days')"
    )
    _sql(services, sql, u=str(account.user_id))


def _expired_sessions(services: Services, account: Account) -> int:
    sql = "SELECT count(*) FROM sessions WHERE user_id = :u AND expires_at < now()"
    return _sql(services, sql, u=account.user_id)[0][0]


def test_expired_sessions_and_old_terminal_uploads_disappear(
    admin: Api, as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    account = make_user()
    api = as_user(account)
    recording = upload_file(api, audio_bytes(4400))
    data = audio_bytes(4500)
    body = {"filename": "a.opus", "content_type": "audio/ogg; codecs=opus", "size_bytes": len(data)}
    open_upload = api.post("/api/v1/uploads", json=body | {"sha256": hashlib.sha256(data).hexdigest()}).json()
    sessions = _sql(services, "SELECT count(*) FROM sessions WHERE user_id = :u", u=account.user_id)[0][0]
    assert sessions >= 1

    # Today: nothing expires.
    _purge(services, datetime.now(UTC))
    assert api.get("/api/v1/me").status_code == 200
    assert admin.get("/api/v1/admin/me").status_code == 200

    # 40 days from now: the sessions expired more than 1 day ago, and the completed upload is past 30.
    removed = _purge(services, datetime.now(UTC) + timedelta(days=40))
    assert removed["sessions"] >= 1
    assert removed["admin_sessions"] >= 1
    assert _sql(services, "SELECT count(*) FROM sessions WHERE user_id = :u", u=account.user_id) == [(0,)]
    statuses = dict(
        _sql(services, "SELECT status, count(*) FROM uploads WHERE owner_id = :u GROUP BY status", u=account.user_id)
    )
    # The in-progress one stays (the `expire_uploads` cron ends it first); the completed one left, the recording did not.
    assert statuses == {"in_progress": 1}
    assert open_upload["status"] == "in_progress"
    assert _sql(services, "SELECT count(*) FROM recordings WHERE id = :r", r=recording["id"]) == [(1,)]


def test_an_account_that_fails_keeps_its_rows_and_does_not_stop_the_others(
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    _purge(services, datetime.now(UTC))  # what other tests left
    accounts = [make_user() for _ in range(3)]
    for account in accounts:
        _expired_session(services, account)
    lock, seen = worker.lock_account, []

    async def second_fails(conn: Any, owner_id: Any) -> None:  # noqa: ANN401
        seen.append(owner_id)
        if len(seen) == 2:
            raise ConnectionError("gone")
        await lock(conn, owner_id)

    monkeypatch.setattr(worker, "lock_account", second_fails)
    caplog.clear()
    with caplog.at_level(logging.INFO, "eclume_server.worker"), pytest.raises(ConnectionError):
        _purge(services, datetime.now(UTC))
    assert len(seen) == 3
    left = {str(account.user_id): _expired_sessions(services, account) for account in accounts}
    assert left == {str(owner): int(owner == seen[1]) for owner in seen}
    # The log counts what was committed, and names the account that stayed.
    messages = [record.getMessage() for record in caplog.records if record.name == "eclume_server.worker"]
    assert messages == [
        f"purge_expired: account {seen[1]} left for the next run",
        "purge_expired: {'uploads': 0, 'meeting_tracks': 0, 'sessions': 2, 'admin_sessions': 0}",
    ]
    monkeypatch.undo()
    assert _purge(services, datetime.now(UTC))["sessions"] == 1


def test_the_uploads_are_locked_by_id_as_the_deletion_of_the_account_locks_them(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    account = make_user()
    api = as_user(account)
    for seed in "ab":
        upload_file(api, audio_bytes(300, f"lock order {seed}"))
    ids = [
        row[0] for row in _sql(services, "SELECT id FROM uploads WHERE owner_id = :u ORDER BY id", u=account.user_id)
    ]
    low, high = ids
    _sql(services, "UPDATE uploads SET created_at = now() - interval '40 days' WHERE owner_id = :u", u=account.user_id)
    # A statement with no order of its own would lock the higher one first.
    store_last(services, "uploads", "id", low)

    async def go() -> tuple[list[Any], int]:
        engine = make_engine(services.settings.database_url)
        lock = text("SELECT id FROM uploads WHERE id = :id FOR UPDATE SKIP LOCKED")
        waiting = text("SELECT count(*) FROM pg_stat_activity WHERE :pid = ANY(pg_blocking_pids(pid))")
        try:
            watcher = engine.execution_options(isolation_level="AUTOCOMMIT")
            async with engine.connect() as holder, watcher.connect() as other:
                assert (await holder.execute(lock, {"id": low})).scalar_one() == low
                pid = (await holder.execute(text("SELECT pg_backend_pid()"))).scalar_one()
                purge = asyncio.create_task(purge_stale_rows(engine, datetime.now(UTC)))
                async with asyncio.timeout(30):
                    while not (await other.execute(waiting, {"pid": pid})).scalar_one():
                        assert not purge.done()
                        await asyncio.sleep(0.01)
                free = list((await other.execute(lock, {"id": high})).scalars())
                await holder.rollback()
                return free, (await purge)["uploads"]
        finally:
            await engine.dispose()

    free, removed = run(go())
    assert free == [high]
    assert removed >= 2
