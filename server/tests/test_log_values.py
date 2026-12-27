"""No value of a statement reaches the log, whoever quotes it: SQLAlchemy, asyncpg, Postgres, a library or Python.

Each test drives a real process entry point (API, arq worker, CLI) and looks for a known text in all it wrote.
"""

from __future__ import annotations

import asyncio
import errno
import gc
import io
import json
import sys
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
from arq.connections import RedisSettings, create_pool
from arq.worker import Worker, func
from fastapi.testclient import TestClient
from sqlalchemy import text
from uvicorn import Config
from uvicorn.lifespan.on import LifespanOn

from eclume_engines.registro import configurar_logs
from eclume_server import app as app_module
from eclume_server import cli
from eclume_server.app import create_app
from eclume_server.db import migrate
from eclume_server.db.session import system_tx
from eclume_server.worker import job_start, shutdown, startup
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from eclume_server_testing.harness import Services

# In two pieces: the traceback shows the lines of this file.
SECRET = "dismiss-" + "somebody"
EMAIL = "somebody" + "@example.com"
_USER = "INSERT INTO users (id, email, name, password_hash) VALUES (:id, :email, :name, 'x')"


@pytest.fixture(autouse=True)
def _release_the_streams(capsys: pytest.CaptureFixture[str]) -> Iterator[None]:  # noqa: ARG001 — torn down after
    """The handler must not outlive the captured stdout it writes to."""
    yield
    configurar_logs(stream=io.StringIO())


async def _unique(conn: Any) -> None:  # noqa: ANN401
    for _ in range(2):  # the DETAIL of Postgres quotes the e-mail
        await conn.execute(text(_USER), {"id": uuid4(), "email": EMAIL, "name": SECRET})


async def _argument(conn: Any) -> None:  # noqa: ANN401
    await conn.execute(text("SELECT CAST(:number AS integer)"), {"number": SECRET})


async def _message(conn: Any) -> None:  # noqa: ANN401
    await conn.execute(text("SELECT CAST(CAST(:value AS text) AS uuid)"), {"value": SECRET})


async def _literal(conn: Any) -> None:  # noqa: ANN401
    await conn.execute(text(f"SELECT '{SECRET}' FROM missing_table"))  # noqa: S608 — what must not be logged


KINDS = {"unique": _unique, "argument": _argument, "message": _message, "literal": _literal}
EXPECTED = {
    "unique": ("sqlstate=23505", "constraint=", "INSERT INTO users", "$2"),
    "argument": ("argument=$1", "SELECT CAST($1"),
    "message": ("sqlstate=22P02", "SELECT CAST(CAST($1"),
    "literal": ("sqlstate=42P01", "FROM missing_table"),
}


async def _fail(engine: Any, kind: str) -> None:  # noqa: ANN401
    async with system_tx(engine) as conn:
        await KINDS[kind](conn)


def _logged(capsys: pytest.CaptureFixture[str]) -> str:
    out, err = capsys.readouterr()
    everything = out + err
    assert SECRET not in everything
    assert EMAIL not in everything
    return everything


def test_worker_logs_a_failed_job_without_its_values(services: Services, capsys: pytest.CaptureFixture[str]):
    async def broken(ctx: dict[str, Any], kind: str, _content: str) -> None:
        await _fail(ctx["engine"], kind)

    async def grouped(ctx: dict[str, Any], _content: str) -> None:
        try:
            await _fail(ctx["engine"], "message")
        except Exception as exc:  # noqa: BLE001 — whatever failed goes into the group
            group = ExceptionGroup(SECRET, [ValueError(SECRET), exc])
            raise RuntimeError(SECRET) from group

    async def done(_ctx: dict[str, Any], _content: str) -> str:
        return SECRET

    async def go() -> None:
        queue = f"eclume:test-log:{uuid4().hex}"
        pool = await create_pool(RedisSettings.from_dsn(services.settings.redis_url))
        for kind in KINDS:
            await pool.enqueue_job("broken", kind, SECRET, _job_id=f"broken:{kind}", _queue_name=queue)
        for name in ("grouped", "done"):
            await pool.enqueue_job(name, SECRET, _job_id=f"{name}:1", _queue_name=queue)
        worker = Worker(
            [func(job, name=job.__name__, keep_result=0) for job in (broken, grouped, done)],
            redis_pool=pool,
            queue_name=queue,
            burst=True,
            poll_delay=0.05,
            handle_signals=False,
            on_startup=startup,
            on_shutdown=shutdown,
            on_job_start=job_start,
            ctx={"settings": services.settings},
        )
        await worker.main()
        await worker.close()

    run(go())
    everything = _logged(capsys)
    failed = {line["job_id"]: line for raw in everything.splitlines() if "exc" in (line := json.loads(raw))}
    for kind, facts in EXPECTED.items():
        line = failed[f"broken:{kind}"]
        assert all(fact in line["exc"] and fact in line["msg"] for fact in facts), line
        assert "test_log_values.py" in line["exc"]
    assert "1 of 2 in the group" in failed["grouped:1"]["exc"]
    assert "sqlstate=22P02" in failed["grouped:1"]["exc"]
    assert "done:1:done(…)" in everything


def test_api_logs_a_failed_request_and_a_lost_task_without_values(
    services: Services, capsys: pytest.CaptureFixture[str]
):
    app = create_app(services.settings)

    @app.get("/boom")
    async def boom() -> None:
        engine = app.state.ctx.engine
        task = asyncio.create_task(_fail(engine, "unique"))
        await asyncio.wait([task])
        del task
        gc.collect()  # asyncio logs the exception nobody read, with its `repr` in the message
        await _fail(engine, "unique")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/boom", headers={"X-Request-ID": "request-927"})
    assert (response.status_code, response.headers["X-Request-ID"]) == (500, "request-927")
    lines = [json.loads(raw) for raw in _logged(capsys).splitlines()]
    [unhandled] = [line for line in lines if line["logger"] == "eclume_server.problems"]
    assert unhandled["request_id"] == "request-927"
    assert "sqlstate=23505" in unhandled["exc"]
    [lost] = [line for line in lines if line["logger"] == "asyncio"]
    assert "sqlstate=23505" in lost["exc"]


def test_api_that_does_not_start_or_stop_says_why(
    services: Services, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    async def refused(_url: str) -> None:
        raise ConnectionRefusedError(errno.ECONNREFUSED, SECRET)

    async def broken() -> None:
        raise RuntimeError(SECRET)

    async def uvicorn_lifespan() -> bool:
        lifespan = LifespanOn(Config(create_app(services.settings), lifespan="on", log_config=None))
        await lifespan.startup()
        if not lifespan.should_exit:
            await lifespan.shutdown()
        return lifespan.should_exit

    for owner, name, fake, fact in (
        (app_module.Queue, "connect", refused, "ConnectionRefusedError: errno=ECONNREFUSED"),
        (app_module, "cancel_late_refunds", broken, "RuntimeError"),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(owner, name, fake)
            assert run(uvicorn_lifespan())
        [line] = [line for raw in _logged(capsys).splitlines() if "exc" in (line := json.loads(raw))]
        assert "app.py" in line["exc"]
        assert line["exc"].endswith(fact)


def test_cli_logs_a_failed_migration_without_its_literals(
    services: Services, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    (tmp_path / "998_broken.sql").write_text(f"SELECT CAST('{SECRET}' AS uuid)")
    monkeypatch.setattr(migrate, "MIGRATIONS", tmp_path)
    monkeypatch.setenv("ECLUME_DATABASE_URL", services.settings.database_url)
    monkeypatch.setattr(sys, "excepthook", sys.__excepthook__)
    cli.get_settings.cache_clear()
    with pytest.raises(Exception, match="uuid") as caught:
        cli.main(["migrate"])
    sys.excepthook(caught.type, caught.value, caught.tb)  # what the interpreter does with it
    [line] = [json.loads(raw) for raw in _logged(capsys).splitlines()]
    assert "sqlstate=22P02" in line["exc"]
    assert "migrate.py" in line["exc"]
