"""Request/reply over Redis pub/sub, for payloads that must never reach disk.

The production Redis runs with `appendonly yes`: a key, a list or an arq job holding audio or text
would be written to the AOF. Published messages live only in memory. A request goes to `<channel>`
and its reply to `<channel>:reply:<id>`; nobody subscribed means `NoListenerError` at once. With
more than one listener on a channel, the `<channel>:claim:<id>` key (an id, no content) picks the
one that answers.

Both ends take a `redis.asyncio.Redis` (or arq's pool); this module does not import `redis`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)

# How long a claim outlives the request, and how long a broken subscription waits to be redone.
CLAIM_TTL_S = 60
RETRY_S = 1.0
_POLL_S = 1.0
_LENGTH = 4

type Handler = Callable[[dict[str, Any], bytes], Awaitable[dict[str, Any]]]
"""Answer one request: `(header, body)` to the reply header."""


class NoListenerError(Exception):
    """Nobody is subscribed to the channel: the process that answers it is down."""


class ReplyTimeoutError(Exception):
    """The request was delivered and no reply came in time."""


def pack(header: dict[str, Any], body: bytes = b"") -> bytes:
    """One message: the header's length, the header in JSON and the raw body."""
    encoded = json.dumps(header).encode()
    return len(encoded).to_bytes(_LENGTH, "big") + encoded + body


def unpack(message: bytes) -> tuple[dict[str, Any], bytes]:
    """The inverse of `pack`."""
    end = _LENGTH + int.from_bytes(message[:_LENGTH], "big")
    return json.loads(message[_LENGTH:end]), message[end:]


async def call(
    redis: Any,  # noqa: ANN401 — redis.asyncio.Redis
    channel: str,
    header: dict[str, Any],
    body: bytes = b"",
    *,
    timeout: float,  # noqa: ASYNC109 — the reply is awaited by polling the subscription
) -> dict[str, Any]:
    """Publish the request and return the reply header."""
    request_id = secrets.token_hex(16)
    reply_to = f"{channel}:reply:{request_id}"
    async with redis.pubsub() as pubsub:
        await pubsub.subscribe(reply_to)
        if not await redis.publish(channel, pack({**header, "id": request_id}, body)):
            msg = f"no listener on {channel}"
            raise NoListenerError(msg)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while (left := deadline - loop.time()) > 0:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=min(left, _POLL_S))
            if message is not None:
                return unpack(message["data"])[0]
    msg = f"no reply on {channel} in {timeout:g} s"
    raise ReplyTimeoutError(msg)


async def serve(
    redis: Any,  # noqa: ANN401 — redis.asyncio.Redis
    channel: str,
    handler: Handler,
    *,
    concurrency: int = 1,
    stop: asyncio.Event | None = None,
) -> None:
    """Answer the requests of `channel` until `stop` is set, then finish the ones in flight.

    A lost connection is logged and the subscription redone. Cancelling the task drops the requests
    in flight.
    """
    stop = stop or asyncio.Event()
    slots = asyncio.Semaphore(concurrency)
    tasks: set[asyncio.Task[None]] = set()
    try:
        while not stop.is_set():
            try:
                async with redis.pubsub() as pubsub:
                    await pubsub.subscribe(channel)
                    while not stop.is_set():
                        message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=_POLL_S)
                        if message is not None:
                            task = asyncio.create_task(_answer(redis, channel, message["data"], handler, slots))
                            tasks.add(task)
                            task.add_done_callback(tasks.discard)
            except Exception:
                logger.exception("subscription to %s failed", channel)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), RETRY_S)
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()


async def _answer(redis: Any, channel: str, message: bytes, handler: Handler, slots: asyncio.Semaphore) -> None:  # noqa: ANN401
    try:
        header, body = unpack(message)
        request_id = header["id"]
        if not await redis.set(f"{channel}:claim:{request_id}", 1, nx=True, ex=CLAIM_TTL_S):
            return
        async with slots:
            reply = await handler(header, body)
        await redis.publish(f"{channel}:reply:{request_id}", pack(reply))
    except Exception as exc:  # noqa: BLE001 — the message may carry user text: only the type goes to the log
        logger.error("request on %s failed: %s", channel, type(exc).__name__)  # noqa: TRY400
