"""Writers of one account two by two, one held after each statement that locks, to find the pairs that deadlock.

A writer is a coroutine that runs its own transactions. Every commit is turned into a rollback: the locks last
as long as in production and the scene stays the same for the next pair.

It does not see two later transactions that meet: the writer that is not held always runs from its start. Nor two
statements that lock the same rows in different orders: a writer is held between statements, never inside one. Nor what
a deleted thing does to who still refers to it, which ends in other errors.
"""

from __future__ import annotations

import asyncio
import re
from contextvars import ContextVar
from dataclasses import dataclass, field
from itertools import combinations_with_replacement
from typing import TYPE_CHECKING, Any

from sqlalchemy import Select, text
from sqlalchemy.dialects.postgresql.asyncpg import AsyncAdapt_asyncpg_connection
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.sql.dml import UpdateBase

from eclume_server_testing.statements import sql_of

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    import pytest
    from sqlalchemy.ext.asyncio import AsyncEngine

type Writer = Callable[[], Awaitable[Any]]

_LOCKS = re.compile(r"\b(INSERT|UPDATE|DELETE|FOR SHARE)\b|advisory_xact_lock")
_DEADLOCK = "40P01"


@dataclass(frozen=True)
class Step:
    """A statement that locks: what it is and the transaction it ran in, counted from 0."""

    sql: str
    transaction: int


class _OverError(Exception):
    """The answer about the pair is known: the writer goes no further."""


@dataclass
class _Run:
    """One run of a writer: what it locked so far and, with `stop_after`, the step after which it is held."""

    stop_after: int = 0
    steps: list[Step] = field(default_factory=list)
    transactions: list[Any] = field(default_factory=list)
    reached: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)
    over: bool = False
    # Whether the statement it is in may hold a lock while it waits for another.
    adds_up: bool = False

    def transaction_of(self, conn: AsyncConnection) -> int:
        current = conn.sync_connection.get_transaction()
        if not self.transactions or self.transactions[-1] is not current:
            self.transactions.append(current)
        return len(self.transactions) - 1


_RUN: ContextVar[_Run | None] = ContextVar("run", default=None)


def _takes_locks(statement: Any) -> bool:  # noqa: ANN401
    if isinstance(statement, UpdateBase):
        return True
    if isinstance(statement, Select):
        return statement._for_update_arg is not None or "advisory_xact_lock" in sql_of(statement)  # noqa: SLF001
    return _LOCKS.search(sql_of(statement)) is not None


def _adds_up(statement: Any) -> bool:  # noqa: ANN401
    """Whether the statement takes one lock after another: a `DELETE` holds its row while the cascade waits."""
    return not isinstance(statement, Select) and "advisory_xact_lock" not in sql_of(statement)


def install(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make writers holdable and their commits rollbacks."""
    original = AsyncConnection.execute

    async def execute(conn: AsyncConnection, statement: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        writer = _RUN.get()
        if writer is None or not _takes_locks(statement):
            return await original(conn, statement, *args, **kwargs)
        writer.adds_up = _adds_up(statement)
        result = await original(conn, statement, *args, **kwargs)
        writer.steps.append(Step(sql_of(statement)[:90], writer.transaction_of(conn)))
        if len(writer.steps) == writer.stop_after:
            writer.reached.set()
            await writer.release.wait()
        if writer.over:
            raise _OverError
        return result

    monkeypatch.setattr(AsyncConnection, "execute", execute)
    monkeypatch.setattr(AsyncAdapt_asyncpg_connection, "commit", AsyncAdapt_asyncpg_connection.rollback)


async def steps_of(writer: Writer) -> list[Step]:
    """The writer alone, which must succeed: its statements that lock, in order."""
    alone = _Run()
    await asyncio.create_task(_go(writer, alone))
    return alone.steps


async def _go(writer: Writer, this: _Run) -> None:
    _RUN.set(this)
    await writer()


async def _ended_or_waits(watch: AsyncConnection, other: asyncio.Task[None]) -> bool:
    """Whether the other writer ended, instead of waiting for a lock."""
    blocked = text(
        "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE datname = current_database() "
        "AND wait_event_type = 'Lock' AND cardinality(pg_blocking_pids(pid)) > 0)"
    )
    async with asyncio.timeout(30):
        while not other.done():
            if (await watch.execute(blocked)).scalar_one():
                return False
            await asyncio.wait([other], timeout=0.002)
    return True


def _deadlock(result: BaseException | None) -> bool:
    return isinstance(result, DBAPIError) and getattr(result.orig, "sqlstate", None) == _DEADLOCK


async def deadlocks(watch: AsyncConnection, writers: dict[str, Writer], doors: list[Writer], *, half: int) -> list[str]:
    """The pairs that deadlock, a writer with itself included, and the statement each one was held after.

    A door takes one exclusive lock and nothing else. Two writers of a single transaction that ask for it before
    anything else run one after the other, so they are not tried. `half`, 0 or 1, takes one pair in two.
    """
    steps = {name: await steps_of(writer) for name, writer in writers.items()}
    behind = [
        {
            name
            for name, writer in writers.items()
            if not steps[name][-1].transaction and (await _meet(watch, door, 1, writer))[0] == 0
        }
        for door in doors
    ]
    found = []
    for number, (one, two) in enumerate(combinations_with_replacement(writers, 2)):
        if number % 2 == half and not any({one, two} <= those for those in behind):
            for held, other in dict.fromkeys([(one, two), (two, one)]):
                meeting = await _held_with(watch, writers[held], steps[held], writers[other])
                found += [f"{held}, held after {step.sql!r}, and {other}" for step in meeting.stuck]
                if not meeting.waited or (meeting.at_the_door and not steps[other][-1].transaction):
                    # They want nothing of each other, or both ask first for the same lock.
                    break
    return found


@dataclass
class _Meeting:
    """What came of holding one writer and running another."""

    waited: bool = False
    # Waited for the first lock of the one held, with none of its own; the one held has a single transaction.
    at_the_door: bool = False
    stuck: list[Step] = field(default_factory=list)


async def _held_with(watch: AsyncConnection, held: Writer, steps: list[Step], other: Writer) -> _Meeting:
    """Hold a writer in each of its transactions after the first statement that makes `other` wait.

    Only that one has to be tried. Within a transaction locks add up: after a later one `other` stops sooner, so it
    holds less, and `held` has less left to ask for. Any other error (a thing the first writer deleted) is not what
    this looks for.
    """
    meeting = _Meeting()
    for transaction in range(steps[-1].transaction + 1):
        low, *more = [number for number, step in enumerate(steps, 1) if step.transaction == transaction]
        locks, stuck = await _meet(watch, held, low, other)
        meeting.at_the_door = locks == 0 and not steps[-1].transaction
        if locks is None and more:
            high = more[-1]
            locks, stuck = await _meet(watch, held, high, other)
            while locks is not None and high - low > 1:
                middle = (low + high) // 2
                at_middle = await _meet(watch, held, middle, other)
                if at_middle[0] is None:
                    low = middle
                else:
                    high, stuck = middle, at_middle[1]
            low = high
        meeting.waited |= locks is not None
        if stuck:
            meeting.stuck.append(steps[low - 1])
    return meeting


async def _meet(watch: AsyncConnection, held: Writer, number: int, other: Writer) -> tuple[int | None, bool]:
    """Hold one writer after its step `number` and run the other.

    How many statements of the other had locked when it waited, or `None` if it did not, and whether they deadlocked.
    The one it waits in counts when it is the first and may hold a lock already.
    """
    one, two = _Run(number), _Run()
    first = asyncio.create_task(_go(held, one))
    stop = asyncio.create_task(one.reached.wait())
    await asyncio.wait([first, stop], return_when=asyncio.FIRST_COMPLETED)
    stop.cancel()
    second = asyncio.create_task(_go(other, two))
    locks = None if await _ended_or_waits(watch, second) else len(two.steps) or int(two.adds_up)
    # Only a writer that waits with a lock of its own can deadlock.
    one.over = two.over = not locks
    one.release.set()
    async with asyncio.timeout(30):
        results = await asyncio.gather(first, second, return_exceptions=True)
    return locks, any(map(_deadlock, results))


async def watching(engine: AsyncEngine) -> AsyncConnection:
    """A connection that sees who waits, outside any transaction."""
    return await engine.execution_options(isolation_level="AUTOCOMMIT").connect()
