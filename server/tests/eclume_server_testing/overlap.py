"""Two requests at once, ordered by events instead of sleeps: one is held at a point while the other runs."""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx
    import pytest

    from eclume_server_testing.harness import Services


class Gate:
    """Holds the first call of `target.name` that matches, until `release`; `reached` says it got there.

    Held before the call or, with `after`, once it ran.
    """

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        target: Any,  # noqa: ANN401
        name: str,
        matches: Callable[..., bool] = lambda *_, **__: True,
        *,
        after: bool = False,
    ) -> None:
        """Replace `target.name`, for the test, with the one that holds."""
        self.reached, self.release = threading.Event(), threading.Event()
        original = getattr(target, name)

        async def wait() -> None:
            self.reached.set()
            assert await asyncio.to_thread(self.release.wait, 30)

        async def held(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            hold = not self.reached.is_set() and matches(*args, **kwargs)
            if hold and not after:
                await wait()
            result = await original(*args, **kwargs)
            if hold and after:
                await wait()
            return result

        monkeypatch.setattr(target, name, held)


def _finished_or_blocked(services: Services, other: Future[httpx.Response]) -> None:
    """Return once the second request ended or a lock made it wait."""
    waiting: list[int] = []

    async def read(conn: Any) -> None:  # noqa: ANN401
        sql = (
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND cardinality(pg_blocking_pids(pid)) > 0"
        )
        waiting.append((await conn.execute(text(sql))).scalar_one())

    deadline = time.monotonic() + 30
    while not other.done():
        run(services.sql(read))
        if waiting[-1]:
            return
        assert time.monotonic() < deadline


def overlapping(
    services: Services,
    gate: Gate,
    held: Callable[[], httpx.Response],
    other: Callable[[], httpx.Response],
) -> tuple[httpx.Response, httpx.Response]:
    """Run `held` up to the gate, then `other` until it ends or waits, then let both finish."""
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(held)
        try:
            assert gate.reached.wait(30)
            second = pool.submit(other)
            _finished_or_blocked(services, second)
        finally:
            gate.release.set()
        return first.result(30), second.result(30)


def writes(kind: type, table: str) -> Callable[..., bool]:
    """Whether a call of `AsyncConnection.execute` writes `table` with this kind of statement."""
    return lambda _conn, statement, *_, **__: isinstance(statement, kind) and statement.table.name == table
