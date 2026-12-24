"""Talk to Redis with a limit on its silence, not on the conversation (holetz/eclume#846).

A limit on a whole exchange cannot tell a Redis that hangs from one that is slow: a new connection takes a reply
for each command of its handshake before the first of the request. `ask` waits up to the limit for each reply.
It also never cancels a `WATCH`: redis-py answers that with an `UNWATCH` that waits with no limit.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from redis.asyncio import Redis

# The limit around the current code and the task it ends: a task started inside the block inherits the variable and
# may outlive it, so only the block's own task touches the limit.
_limit: ContextVar[tuple[asyncio.Timeout, asyncio.Task[Any] | None] | None] = ContextVar("redis_silence", default=None)


@asynccontextmanager
async def silence_limit(limit_s: float) -> AsyncIterator[None]:
    """End the block with `TimeoutError` after `limit_s`, a time that does not run during an `ask`."""
    async with asyncio.timeout(limit_s) as limit:
        token = _limit.set((limit, asyncio.current_task()))
        try:
            yield
        finally:
            _limit.reset(token)


async def ask(redis: Redis, limit_s: float, *command: Any) -> Any:  # noqa: ANN401
    """Run one command and return its reply; each reply, the handshake's included, is awaited for at most `limit_s`.

    Raises `RedisError` when Redis fails or goes silent. The command may have run all the same, so one that writes
    must be safe to repeat or to lose the reply of.
    """
    outer, task = _limit.get() or (None, None)
    if outer is None or task is not asyncio.current_task():
        return await _converse(redis, limit_s, command)
    outer.reschedule(None)
    try:
        return await _converse(redis, limit_s, command)
    finally:
        outer.reschedule(asyncio.get_running_loop().time() + limit_s)


async def _converse(redis: Redis, limit_s: float, command: tuple[Any, ...]) -> Any:  # noqa: ANN401
    pool = redis.connection_pool
    # Not `get_connection`: it connects under the pool's lock, and everyone would queue behind a silent handshake.
    connection = pool.get_available_connection()
    own = connection.socket_timeout, connection.socket_connect_timeout
    connection.socket_timeout = limit_s  # redis-py's limit for each read and write
    connection.socket_connect_timeout = min(limit_s, own[1] or limit_s)
    try:
        await pool.ensure_connection(connection)
        await connection.send_command(*command)
        return await connection.read_response()
    except BaseException:
        await connection.disconnect(nowait=True)  # a reply still on its way would be read as the next command's
        raise
    finally:
        connection.socket_timeout, connection.socket_connect_timeout = own
        await pool.release(connection)


__all__ = ["ask", "silence_limit"]
