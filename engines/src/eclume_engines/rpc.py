"""Request/reply over Redis pub/sub, for payloads that must never reach disk.

The production Redis runs with `appendonly yes`: a key, a list or an arq job holding audio or text
would be written to the AOF. Published messages live only in memory. A request goes to `<channel>`
and its reply to `<channel>:reply:<id>`; nobody subscribed means `NoListenerError` at once, unless
the caller knows the listener is on its way back (`returning`). With more than one listener on a
channel, the `<channel>:claim:<id>` key (an id, no content) picks the one that answers.

A caller that waits long asks, on the same channel, whether the listeners still hold its request
(`HOLDS`). Messages arrive in the order they were published, so a listener that says no never
received the request or lost it with the process that did.

Both ends take a `redis.asyncio.Redis` (or arq's pool); this module does not import `redis`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
from typing import TYPE_CHECKING, Any, Self

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)

# A claim outlives the longest wait of a caller: a listener that reads the message late must still find
# it, or the request is answered twice.
CLAIM_TTL_S = 360
# How long a broken subscription waits to be redone, and a caller to publish again to a listener on its way back.
RETRY_S = 1.0
# How often a waiting caller checks that somebody can still answer, and holds its request.
ALIVE_EVERY_S = 5.0
_POLL_S = 1.0
_UNSUBSCRIBE_S = 5.0
_LENGTH = 4
# In a request's header, the question's round; in its reply, the round and the answer.
HOLDS = "holds"

type Handler = Callable[[dict[str, Any], bytes], Awaitable[dict[str, Any]]]
"""Answer one request: `(header, body)` to the reply header."""

type Check = Callable[[], Awaitable[bool]]
"""A question the caller answers about the process that listens."""


class NoListenerError(Exception):
    """Nobody answers the channel: the process that does is down, or died with the request."""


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


async def call(  # noqa: PLR0913 — the request and what the caller knows about the listener, all named
    redis: Any,  # noqa: ANN401 — redis.asyncio.Redis
    channel: str,
    header: dict[str, Any],
    body: bytes = b"",
    *,
    timeout: float,  # noqa: ASYNC109 — the reply is awaited by polling the subscription
    returning: Check | None = None,
    alive: Check | None = None,
    sending: asyncio.Semaphore | None = None,
) -> dict[str, Any]:
    """Publish the request and return the reply header, `timeout` covering the whole call.

    With nobody listening, `returning` says whether the listener is restarting: while it is, the request
    waits for it; otherwise it fails at once. While the reply is awaited, `alive` says whether the
    process still exists: with it gone and nobody listening, the wait ends early. It also ends when every
    listener says it does not hold the request; one too busy to say anything is waited for.

    `sending` bounds how many large requests wait in Redis: each is in its memory until the listener reads
    it, so the others wait for their turn here.
    """
    request_id = secrets.token_hex(16)
    reply_to = f"{channel}:reply:{request_id}"
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    async with redis.pubsub() as pubsub, _Turn(sending) as turn:
        await pubsub.subscribe(reply_to)

        async def send() -> int:
            return await redis.publish(channel, pack({**header, "id": request_id}, body))

        try:
            async with asyncio.timeout_at(deadline):
                await turn.take()
                await _deliver(redis, channel, send, deadline, returning)
                if sending is not None:
                    # Read after the request: any answer to it says that Redis no longer holds the request.
                    await redis.publish(channel, pack({"id": request_id, HOLDS: 0}))
        except TimeoutError as exc:
            msg = f"the request did not reach {channel} in {timeout:g} s"
            raise ReplyTimeoutError(msg) from exc
        reply = await _reply(redis, pubsub, channel, request_id, deadline=deadline, alive=alive, read=turn.give_back)
    if reply is None:
        msg = f"no reply on {channel} in {timeout:g} s"
        raise ReplyTimeoutError(msg)
    return reply


async def _reply(  # noqa: PLR0913 — what `call` knows about its request
    redis: Any,  # noqa: ANN401
    pubsub: Any,  # noqa: ANN401
    channel: str,
    request_id: str,
    *,
    deadline: float,
    alive: Check | None,
    read: Callable[[], None],
) -> dict[str, Any] | None:
    """Wait for the reply until `deadline`; `read` is told that the listener has read the request."""
    loop = asyncio.get_running_loop()
    check_at = loop.time() + ALIVE_EVERY_S
    asked = refused = listeners = 0
    while (left := deadline - loop.time()) > 0:
        message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=min(left, _POLL_S))
        if message is None and alive is not None and loop.time() >= check_at:
            check_at = loop.time() + ALIVE_EVERY_S
            asked, refused = asked + 1, 0
            listeners = await redis.publish(channel, pack({"id": request_id, HOLDS: asked}))
            if not listeners and not await alive():
                # A listener that answered and then left: its reply is already here.
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=_POLL_S)
                if message is None:
                    msg = f"the listener on {channel} died"
                    raise NoListenerError(msg)
        if message is None:
            continue
        read()
        reply = unpack(message["data"])[0]
        if HOLDS not in reply:
            return reply
        refused += reply[HOLDS] == [asked, False]
        if 0 < listeners <= refused:
            msg = f"the listener on {channel} lost the request"
            raise NoListenerError(msg)
    return None


class _Turn:
    """A place among the large requests that wait in Redis, given back once."""

    def __init__(self, places: asyncio.Semaphore | None) -> None:
        self._places = places
        self._taken = False

    async def take(self) -> None:
        if self._places is not None:
            await self._places.acquire()
            self._taken = True

    def give_back(self) -> None:
        if self._places is not None and self._taken:
            self._taken = False
            self._places.release()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self.give_back()


async def _deliver(
    redis: Any,  # noqa: ANN401
    channel: str,
    send: Callable[[], Awaitable[int]],
    deadline: float,
    returning: Check | None,
) -> None:
    """Send until somebody hears it; only a listener on its way back is worth another try.

    The message may be megabytes: while nobody listens, it is not sent again just to find that out.
    """
    loop = asyncio.get_running_loop()
    while not await send():
        if returning is not None and loop.time() + RETRY_S < deadline:
            if await returning():
                await _until_listening(redis, channel, deadline, returning)
                continue
            # It may have subscribed, and withdrawn the sign it was coming, between the two questions.
            if await send():
                return
        msg = f"no listener on {channel}"
        raise NoListenerError(msg)


async def _until_listening(redis: Any, channel: str, deadline: float, returning: Check) -> None:  # noqa: ANN401
    """Return once somebody listens, nobody is coming any more or the time is almost over.

    It never sleeps into the last `RETRY_S`: the send that follows, of megabytes, has that long to finish.
    """
    loop = asyncio.get_running_loop()
    last_try = deadline - RETRY_S
    while True:
        await asyncio.sleep(min(RETRY_S, last_try - loop.time()))
        almost_over = loop.time() >= last_try
        if almost_over or await _listening(redis, channel) or not await returning():
            return


async def _listening(redis: Any, channel: str) -> bool:  # noqa: ANN401
    return any(count for _channel, count in await redis.pubsub_numsub(channel))


async def notify(redis: Any, channel: str, header: dict[str, Any]) -> bool:  # noqa: ANN401 — redis.asyncio.Redis
    """Publish a request whose reply nobody awaits; return whether somebody was listening."""
    return bool(await redis.publish(channel, pack({**header, "id": secrets.token_hex(16)})))


async def serve(  # noqa: PLR0913 — the listener's knobs, all named
    redis: Any,  # noqa: ANN401 — redis.asyncio.Redis
    channel: str,
    handler: Handler,
    *,
    concurrency: int = 1,
    stop: asyncio.Event | None = None,
    ready: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Answer the requests of `channel` until `stop` is set, then finish the ones in flight.

    `ready` runs after each subscription. A lost connection is logged and the subscription redone.
    Cancelling the task drops the requests in flight.
    """
    stop = stop or asyncio.Event()
    slots = asyncio.Semaphore(concurrency)
    tasks: set[asyncio.Task[None]] = set()
    held: set[str] = set()

    async def take(pubsub: Any) -> None:  # noqa: ANN401
        message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=_POLL_S)
        if message is not None:
            task = asyncio.create_task(_answer(redis, channel, message["data"], handler, slots=slots, held=held))
            tasks.add(task)
            task.add_done_callback(tasks.discard)

    try:
        while not stop.is_set():
            try:
                async with redis.pubsub() as pubsub:
                    await pubsub.subscribe(channel)
                    if ready is not None:
                        await ready()
                    while not stop.is_set():
                        await take(pubsub)
                    # A request published before Redis confirms the unsubscribe was counted as heard.
                    await pubsub.unsubscribe(channel)
                    async with asyncio.timeout(_UNSUBSCRIBE_S):
                        while pubsub.subscribed:
                            await take(pubsub)
            except Exception:
                logger.exception("subscription to %s failed", channel)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), RETRY_S)
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()


async def _answer(  # noqa: PLR0913 — the listener's own state
    redis: Any,  # noqa: ANN401
    channel: str,
    message: bytes,
    handler: Handler,
    *,
    slots: asyncio.Semaphore,
    held: set[str],
) -> None:
    try:
        header, body = unpack(message)
        request_id = header["id"]
        reply_to = f"{channel}:reply:{request_id}"
        if HOLDS in header:
            # Beside the slots: the question is about a request that may be waiting for one.
            await redis.publish(reply_to, pack({HOLDS: [header[HOLDS], request_id in held]}))
            return
        # Before anything is awaited: a question read right after this request finds it.
        held.add(request_id)
        try:
            if not await redis.set(f"{channel}:claim:{request_id}", 1, nx=True, ex=CLAIM_TTL_S):
                return
            async with slots:
                reply = await handler(header, body)
            await redis.publish(reply_to, pack(reply))
        finally:
            held.discard(request_id)
    except Exception as exc:  # noqa: BLE001 — the message may carry user text: only the type goes to the log
        logger.error("request on %s failed: %s", channel, type(exc).__name__)  # noqa: TRY400
