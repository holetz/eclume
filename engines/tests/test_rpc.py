"""Request/reply over pub/sub, over an in-memory fake (server/tests runs it through the real Redis)."""

from __future__ import annotations

import asyncio
from typing import Any, Self

import pytest

from eclume_engines import rpc


class FakePubSub:
    def __init__(self, bus: FakeRedis) -> None:
        self.bus = bus
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.channels: set[str] = set()

    async def __aenter__(self) -> Self:
        self.bus.subscribers.append(self)
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self.bus.subscribers.remove(self)

    async def subscribe(self, channel: str) -> None:
        self.channels.add(channel)

    async def get_message(self, *, ignore_subscribe_messages: bool, timeout: float) -> dict[str, Any] | None:  # noqa: ASYNC109
        try:
            return await asyncio.wait_for(self.queue.get(), min(timeout, 0.01))
        except TimeoutError:
            return None


class FakeRedis:
    def __init__(self) -> None:
        self.subscribers: list[FakePubSub] = []
        self.keys: dict[str, Any] = {}

    def pubsub(self) -> FakePubSub:
        return FakePubSub(self)

    async def publish(self, channel: str, message: bytes) -> int:
        listening = [s for s in self.subscribers if channel in s.channels]
        for subscriber in listening:
            subscriber.queue.put_nowait({"data": message})
        return len(listening)

    async def set(self, key: str, value: Any, *, nx: bool, ex: int) -> bool:
        if nx and key in self.keys:
            return False
        self.keys[key] = value
        return True


async def _subscribed(redis: FakeRedis, count: int) -> None:
    async with asyncio.timeout(5):
        while sum("work" in s.channels for s in redis.subscribers) < count:  # noqa: ASYNC110 — the fake has no event
            await asyncio.sleep(0)


def test_header_and_binary_body_round_trip():
    assert rpc.unpack(rpc.pack({"a": 1}, b"\x00\xff")) == ({"a": 1}, b"\x00\xff")


def test_call_gets_the_reply_and_stores_nothing_but_the_claim():
    async def scenario() -> None:
        redis, stop = FakeRedis(), asyncio.Event()

        async def handler(header: dict[str, Any], body: bytes) -> dict[str, Any]:
            return {"text": f"{header['say']} {body.decode()}"}

        server = asyncio.create_task(rpc.serve(redis, "work", handler, stop=stop))
        await _subscribed(redis, 1)
        assert await rpc.call(redis, "work", {"say": "olá"}, b"mundo", timeout=5) == {"text": "olá mundo"}
        stop.set()
        await server
        assert list(redis.keys.values()) == [1]

    asyncio.run(scenario())


def test_two_listeners_answer_a_request_once():
    async def scenario() -> None:
        redis, stop, handled = FakeRedis(), asyncio.Event(), []

        async def handler(header: dict[str, Any], _body: bytes) -> dict[str, Any]:
            handled.append(header["id"])
            return {}

        servers = [asyncio.create_task(rpc.serve(redis, "work", handler, stop=stop)) for _ in range(2)]
        await _subscribed(redis, 2)
        await rpc.call(redis, "work", {}, timeout=5)
        stop.set()
        await asyncio.gather(*servers)
        assert len(handled) == 1

    asyncio.run(scenario())


def test_no_listener_fails_at_once():
    async def scenario() -> None:
        with pytest.raises(rpc.NoListenerError):
            await rpc.call(FakeRedis(), "work", {}, timeout=30)

    asyncio.run(scenario())


def test_a_failing_handler_times_out_without_logging_the_message(caplog: pytest.LogCaptureFixture):
    async def scenario() -> None:
        redis, stop = FakeRedis(), asyncio.Event()

        async def handler(header: dict[str, Any], _body: bytes) -> dict[str, Any]:
            raise ValueError(header["text"])

        server = asyncio.create_task(rpc.serve(redis, "work", handler, stop=stop))
        await _subscribed(redis, 1)
        with pytest.raises(rpc.ReplyTimeoutError):
            await rpc.call(redis, "work", {"text": "segredo"}, timeout=0.2)
        stop.set()
        await server

    asyncio.run(scenario())
    assert "ValueError" in caplog.text
    assert "segredo" not in caplog.text


def test_stop_finishes_the_request_in_flight():
    async def scenario() -> None:
        redis, stop, entered = FakeRedis(), asyncio.Event(), asyncio.Event()

        async def handler(_header: dict[str, Any], _body: bytes) -> dict[str, Any]:
            entered.set()
            await asyncio.sleep(0.05)
            return {"done": True}

        server = asyncio.create_task(rpc.serve(redis, "work", handler, stop=stop))
        await _subscribed(redis, 1)
        reply = asyncio.create_task(rpc.call(redis, "work", {}, timeout=5))
        await entered.wait()
        stop.set()
        await server
        assert await reply == {"done": True}

    asyncio.run(scenario())
