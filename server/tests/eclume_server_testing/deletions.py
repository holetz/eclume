"""Something deleted while a request runs: after each of its statements in turn, one run for each.

The deletion runs on another connection. Either it ends before the request goes on, or a lock makes it wait and it
ends after the request: the two orders. What a run changed is put back from a copy of the account's rows.
"""

from __future__ import annotations

import asyncio
import threading
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from eclume_server.problems import ApiProblemError
from eclume_server_testing.harness import DATABASE_URL, run
from eclume_server_testing.statements import sql_of

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from uuid import UUID

    import httpx
    import pytest

    from eclume_server.context import AppContext
    from eclume_server_testing.harness import Services

type Deletion = Callable[[AppContext], Awaitable[object]]

_BLOCKED = text(
    "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE datname = current_database() "
    "AND wait_event_type = 'Lock' AND cardinality(pg_blocking_pids(pid)) > 0)"
)
_deleting: ContextVar[bool] = ContextVar("deleting", default=False)


@dataclass
class _Run:
    """One request, and the deletion that starts after its statement number `after`; 0 is never."""

    ctx: AppContext
    deletion: Deletion
    after: int
    # What it ran, each with the number of its transaction.
    statements: list[tuple[str, int]] = field(default_factory=list)
    transactions: list[Any] = field(default_factory=list)
    waited: bool = False
    ended: threading.Event = field(default_factory=threading.Event)
    error: BaseException | None = None
    task: asyncio.Task[None] | None = None

    def ran(self, conn: AsyncConnection, statement: object) -> int:
        """Note the statement; return its number, from 1."""
        current = conn.sync_connection.get_transaction()
        if not self.transactions or self.transactions[-1] is not current:
            self.transactions.append(current)
        self.statements.append((sql_of(statement)[:70], len(self.transactions)))
        assert len(self.statements) < _MOST_STATEMENTS, "the request does not end"
        return len(self.statements)

    async def delete(self) -> None:
        _deleting.set(True)
        try:
            await self.deletion(self.ctx)
        except BaseException as exc:  # noqa: BLE001 — told by the test, not by a task nobody awaits
            self.error = exc
        finally:
            self.ended.set()

    async def start(self) -> None:
        """Start the deletion; return once it ended or a lock made it wait."""
        self.task = asyncio.create_task(self.delete())
        async with asyncio.timeout(30), self.ctx.engine.connect() as watch:
            await watch.execution_options(isolation_level="AUTOCOMMIT")
            while not self.task.done():
                if (await _execute(watch, _BLOCKED)).scalar_one():
                    self.waited = True
                    return
                await asyncio.wait([self.task], timeout=0.002)


_execute = AsyncConnection.execute


type Said = tuple[int, str | None]
# A request that asks again and again for what is gone would never end.
_MOST_STATEMENTS = 300


@dataclass(frozen=True)
class Outcome:
    """What a request answered when the deletion came after its `statement`."""

    statement: str
    # The deletion waited for the request, or ended before its next statement.
    waited: bool
    answer: Said
    # What the same request gets once the deletion ended; not asked after a success.
    later: Said | None

    @property
    def wrong(self) -> str | None:
        """What is wrong with the answer: neither a success nor what the same request gets a moment later."""
        if self.later is None or (self.answer == self.later and self.answer[0] < 500):
            return None
        order = "waiting" if self.waited else "ended"
        return f"{self.answer} instead of {self.later}, the deletion {order} after {self.statement!r}"


def said(request: Callable[[], httpx.Response]) -> Said:
    """The status of the answer and, of a refusal, its code; the test client raises what became a 500."""
    try:
        response = request()
    except Exception as exc:  # noqa: BLE001 — whatever it is, the client saw a 500
        return 500, " ".join(repr(exc).split())[:200]
    return response.status_code, None if response.is_success else response.json()["code"]


class Sweep:
    """Runs a request once for each of its statements, with a deletion right after that statement."""

    def __init__(self, services: Services, ctx: AppContext, kept: Kept, monkeypatch: pytest.MonkeyPatch) -> None:
        """Every run starts from the rows of `kept`."""
        self.services, self.ctx, self.kept = services, ctx, kept
        self._run: _Run | None = None
        sweep = self

        async def execute(conn: AsyncConnection, statement: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            result = await _execute(conn, statement, *args, **kwargs)
            now = sweep._run
            if now is not None and not _deleting.get() and now.ran(conn, statement) == now.after:
                await now.start()
            return result

        monkeypatch.setattr(AsyncConnection, "execute", execute)

    def restore(self) -> None:
        """Put the account's rows back, and forget what it asked of Redis."""
        self.kept.restore()
        client = redis.Redis.from_url(self.services.settings.redis_url)
        try:
            if keys := list(client.scan_iter(f"*{self.kept.owner}*")):
                client.delete(*keys)
        finally:
            client.close()

    def outcomes(
        self, request: Callable[[], Said], deletion: Deletion, before: Callable[[], object] = lambda: None
    ) -> list[Outcome]:
        """An outcome for each statement of the request, the ones of its authentication included.

        Once the deletion waits, the later statements of that transaction are not tried: locks add up, so it would wait
        there too, with less left for the request to ask for. `before` prepares each run with what the rows do not hold.
        """

        def ask(after: int) -> tuple[_Run, Said]:
            self.restore()
            before()
            self._run = _Run(self.ctx, deletion, after)
            try:
                return self._run, request()
            finally:
                self._run = None

        alone, answer = ask(0)
        assert answer[1] is None, answer  # alone, the request does what it is here for
        found: list[Outcome] = []
        waited_in = 0
        for number, (statement, transaction) in enumerate(alone.statements, 1):
            if transaction == waited_in:
                continue
            now, answer = ask(number)
            assert now.ended.wait(30), statement
            # The request may have deleted it first.
            if now.error is not None and not isinstance(now.error, ApiProblemError):
                msg = f"the deletion failed after {statement!r}"
                raise AssertionError(msg) from now.error
            if now.waited:
                waited_in = transaction
            later = request() if answer[1] is not None else None
            found.append(Outcome(statement, now.waited, answer, later))
        return found


class Kept:
    """The rows of an account, copied to a schema of their own, and one connection that puts them back.

    It connects as the owner of the tables, with no trigger and no foreign key in the way. Every restore goes through
    the same connection, which keeps the plans of its statements.
    """

    def __init__(self, services: Services, owner: UUID) -> None:
        """Copy the account as it is now."""
        self.owner = owner
        self._loop = asyncio.Runner()
        self._engine = create_async_engine(
            DATABASE_URL.rsplit("/", 1)[0] + f"/{services.database}",
            connect_args={"server_settings": {"session_replication_role": "replica"}},
        )
        self._execute(*run(_copy(services, owner)))

    def _execute(self, *statements: str) -> None:
        async def go() -> None:
            async with self._engine.begin() as conn:
                for statement in statements:
                    await conn.exec_driver_sql(statement)

        self._loop.run(go())

    def restore(self) -> None:
        """Put the rows back as they were copied."""
        self._execute("SELECT kept.restore()")

    def forget(self) -> None:
        """Drop the copy and the connection."""
        self._execute("DROP SCHEMA IF EXISTS kept CASCADE")
        self._loop.run(self._engine.dispose())
        self._loop.close()


async def _copy(services: Services, owner: UUID) -> list[str]:
    """The statements that copy the rows of the account and define `kept.restore()`, which puts them back."""

    async def columns(conn: Any) -> list[Any]:  # noqa: ANN401
        query = text(
            "SELECT c.table_name, string_agg(quote_ident(c.column_name), ', ') AS names, "
            "min(c.column_name) FILTER (WHERE c.column_name IN ('owner_id', 'user_id')) AS owner "
            "FROM information_schema.columns c JOIN information_schema.tables USING (table_schema, table_name) "
            "WHERE c.table_schema = 'public' AND table_type = 'BASE TABLE' AND c.is_generated = 'NEVER' "
            "GROUP BY c.table_name"
        )
        return list(await conn.execute(query))

    keys = {
        row.table_name: (row.names, "id" if row.table_name == "users" else row.owner)
        for row in await services.sql(columns)
    }
    owned = {table: (names, f"{key} = '{owner}'") for table, (names, key) in keys.items() if key}
    copies = [
        f"CREATE TABLE kept.{table} AS SELECT {names} FROM {table} WHERE {mine}"  # noqa: S608 — the names come from the catalog
        for table, (names, mine) in owned.items()
    ]
    back = [
        f"DELETE FROM {table} WHERE {mine}; INSERT INTO {table} ({names}) SELECT {names} FROM kept.{table};"  # noqa: S608
        for table, (names, mine) in owned.items()
    ]
    restore = f"CREATE FUNCTION kept.restore() RETURNS void LANGUAGE plpgsql AS $$ BEGIN {' '.join(back)} END $$"
    return ["DROP SCHEMA IF EXISTS kept CASCADE", "CREATE SCHEMA kept", *copies, restore]
