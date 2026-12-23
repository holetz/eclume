"""Request/reply over pub/sub, over an in-memory fake (server/tests runs it through the real Redis)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Self

import pytest

from eclume_engines import rpc

if TYPE_CHECKING:
    from collections.abc import Callable


class FakePubSub:
    def __init__(self, bus: FakeRedis) -> None:
        self.bus = bus
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.channels: set[str] = set()
        self.leaving: str | None = None

    async def __aenter__(self) -> Self:
        self.bus.subscribers.append(self)
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self.bus.subscribers.remove(self)

    async def subscribe(self, channel: str) -> None:
        self.channels.add(channel)

    async def unsubscribe(self, channel: str) -> None:
        # What was published until now is still delivered, as in Redis.
        self.bus.on_unsubscribe()
        self.leaving = channel

    @property
    def subscribed(self) -> bool:
        return bool(self.channels)

    async def get_message(self, *, ignore_subscribe_messages: bool, timeout: float) -> dict[str, Any] | None:  # noqa: ASYNC109
        try:
            return await asyncio.wait_for(self.queue.get(), min(timeout, 0.01))
        except TimeoutError:
            if self.leaving is not None:
                self.channels.discard(self.leaving)
            return None


class FakeRedis:
    def __init__(self) -> None:
        self.subscribers: list[FakePubSub] = []
        self.keys: dict[str, Any] = {}
        self.on_unsubscribe: Callable[[], None] = lambda: None

    def pubsub(self) -> FakePubSub:
        return FakePubSub(self)

    async def publish(self, channel: str, message: bytes) -> int:
        listening = [s for s in self.subscribers if channel in s.channels]
        for subscriber in listening:
            subscriber.queue.put_nowait({"data": message})
        return len(listening)

    async def pubsub_numsub(self, channel: str) -> list[tuple[str, int]]:
        return [(channel, sum(channel in s.channels for s in self.subscribers))]

    async def set(self, key: str, value: Any, *, nx: bool, ex: int) -> bool:
        if nx and key in self.keys:
            return False
        self.keys[key] = value
        return True


async def _subscribed(redis: FakeRedis, count: int) -> None:
    async with asyncio.timeout(5):
        while sum("work" in s.channels for s in redis.subscribers) < count:  # noqa: ASYNC110 — the fake has no event
            await asyncio.sleep(0)


async def _until(condition: Callable[[], bool]) -> None:
    """Wait for what the test needs next, however busy the host is."""
    async with asyncio.timeout(10):
        while not condition():  # noqa: ASYNC110 — plain lists, no event
            await asyncio.sleep(0.001)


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


async def _echo(header: dict[str, Any], _body: bytes) -> dict[str, Any]:
    return {"heard": header["say"]}


async def _yes() -> bool:
    return True


async def _no() -> bool:
    return False


def test_a_call_waits_for_a_listener_on_its_way_back(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(rpc, "RETRY_S", 0.01)

    async def scenario() -> None:
        redis, stop, asked = FakeRedis(), asyncio.Event(), []
        servers: list[asyncio.Task[None]] = []

        async def returning() -> bool:
            asked.append(1)
            if len(asked) == 3:
                servers.append(asyncio.create_task(rpc.serve(redis, "work", _echo, stop=stop)))
            return True

        assert await rpc.call(redis, "work", {"say": "oi"}, timeout=5, returning=returning) == {"heard": "oi"}
        assert len(asked) >= 3
        stop.set()
        await servers[0]

    asyncio.run(scenario())


def test_a_listener_that_is_down_fails_at_once_even_when_the_caller_would_wait():
    async def scenario() -> None:
        async with asyncio.timeout(1):
            with pytest.raises(rpc.NoListenerError):
                await rpc.call(FakeRedis(), "work", {}, timeout=30, returning=_no)

    asyncio.run(scenario())


def test_a_listener_that_subscribed_between_the_two_questions_is_heard():
    async def scenario() -> None:
        redis, stop = FakeRedis(), asyncio.Event()
        servers: list[asyncio.Task[None]] = []

        async def returning() -> bool:
            servers.append(asyncio.create_task(rpc.serve(redis, "work", _echo, stop=stop)))
            await _subscribed(redis, 1)
            return False

        assert await rpc.call(redis, "work", {"say": "oi"}, timeout=5, returning=returning) == {"heard": "oi"}
        stop.set()
        await servers[0]

    asyncio.run(scenario())


def test_the_wait_for_a_listener_on_its_way_back_is_bounded(monkeypatch: pytest.MonkeyPatch):
    """The last try is sent whole: it starts `RETRY_S` before the deadline, not in what a pause left of it."""

    async def scenario() -> None:
        redis, tries = FakeRedis(), []

        async def unheard(channel: str, _message: bytes) -> int:
            tries.append(channel)
            if len(tries) == 2:
                await asyncio.sleep(0.5)  # longer than the 0.3 s that a whole pause would leave
            return 0

        monkeypatch.setattr(redis, "publish", unheard)
        with pytest.raises(rpc.NoListenerError):
            await rpc.call(redis, "work", {}, timeout=rpc.RETRY_S + 0.3, returning=_yes)
        assert tries == ["work", "work"]

    asyncio.run(scenario())


def test_a_listener_that_dies_with_the_request_ends_the_wait(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(rpc, "ALIVE_EVERY_S", 0.02)

    async def scenario() -> None:
        redis, entered = FakeRedis(), asyncio.Event()

        async def handler(_header: dict[str, Any], _body: bytes) -> dict[str, Any]:
            entered.set()
            await asyncio.sleep(30)
            return {}

        server = asyncio.create_task(rpc.serve(redis, "work", handler))
        await _subscribed(redis, 1)
        call = asyncio.create_task(rpc.call(redis, "work", {}, timeout=30, alive=_no))
        await entered.wait()
        await asyncio.sleep(0.1)
        assert not call.done(), "it still listens, so it is not dead"
        server.cancel()
        async with asyncio.timeout(2):
            with pytest.raises(rpc.NoListenerError):
                await call

    asyncio.run(scenario())


def test_a_listener_that_stopped_listening_but_still_works_is_waited_for(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(rpc, "ALIVE_EVERY_S", 0.02)

    async def scenario() -> None:
        redis, stop, entered = FakeRedis(), asyncio.Event(), asyncio.Event()

        async def handler(_header: dict[str, Any], _body: bytes) -> dict[str, Any]:
            entered.set()
            await asyncio.sleep(0.2)
            return {"done": True}

        server = asyncio.create_task(rpc.serve(redis, "work", handler, stop=stop))
        await _subscribed(redis, 1)
        call = asyncio.create_task(rpc.call(redis, "work", {}, timeout=5, alive=_yes))
        await entered.wait()
        stop.set()
        assert await call == {"done": True}
        await server

    asyncio.run(scenario())


def test_a_request_that_lands_while_the_listener_leaves_is_answered():
    async def scenario() -> None:
        redis, stop = FakeRedis(), asyncio.Event()
        calls: list[asyncio.Task[dict[str, Any]]] = []
        message = rpc.pack({"say": "last", "id": "x"})
        redis.on_unsubscribe = lambda: calls.append(asyncio.ensure_future(redis.publish("work", message)))
        answered: list[str] = []

        async def handler(header: dict[str, Any], _body: bytes) -> dict[str, Any]:
            answered.append(header["say"])
            return {}

        server = asyncio.create_task(rpc.serve(redis, "work", handler, stop=stop))
        await _subscribed(redis, 1)
        stop.set()
        await server
        assert await calls[0] == 1
        assert answered == ["last"]

    asyncio.run(scenario())


def test_notify_says_whether_somebody_listened_and_awaits_no_reply():
    async def scenario() -> None:
        redis, stop, heard, ready = FakeRedis(), asyncio.Event(), [], asyncio.Event()

        async def handler(header: dict[str, Any], _body: bytes) -> dict[str, Any]:
            heard.append(header["say"])
            return {}

        async def subscribed() -> None:
            ready.set()

        assert await rpc.notify(redis, "work", {"say": "nobody"}) is False
        server = asyncio.create_task(rpc.serve(redis, "work", handler, stop=stop, ready=subscribed))
        await ready.wait()
        assert await rpc.notify(redis, "work", {"say": "oi"}) is True
        stop.set()
        await server
        assert heard == ["oi"]

    asyncio.run(scenario())


def test_a_request_its_listener_lost_ends_the_wait_even_with_a_new_one_listening(monkeypatch: pytest.MonkeyPatch):
    """The process died with the request and is back before anybody noticed: its sign of life says nothing."""
    monkeypatch.setattr(rpc, "ALIVE_EVERY_S", 0.02)

    async def scenario() -> None:
        redis, entered, stop = FakeRedis(), asyncio.Event(), asyncio.Event()

        async def handler(_header: dict[str, Any], _body: bytes) -> dict[str, Any]:
            entered.set()
            await asyncio.sleep(30)
            return {}

        first = asyncio.create_task(rpc.serve(redis, "work", handler))
        await _subscribed(redis, 1)
        call = asyncio.create_task(rpc.call(redis, "work", {}, timeout=30, alive=_yes))
        await entered.wait()
        await asyncio.sleep(0.1)
        assert not call.done(), "it says it holds the request"
        first.cancel()
        second = asyncio.create_task(rpc.serve(redis, "work", handler, stop=stop))
        async with asyncio.timeout(2):
            with pytest.raises(rpc.NoListenerError):
                await call
        stop.set()
        await second

    asyncio.run(scenario())


def test_a_request_waiting_for_its_turn_is_held_and_one_of_two_listeners_is_enough(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(rpc, "ALIVE_EVERY_S", 0.02)

    async def scenario() -> None:
        redis, stop, release = FakeRedis(), asyncio.Event(), asyncio.Event()

        async def handler(header: dict[str, Any], _body: bytes) -> dict[str, Any]:
            await release.wait()
            return {"heard": header["say"]}

        servers = [asyncio.create_task(rpc.serve(redis, "work", handler, stop=stop)) for _ in range(2)]
        await _subscribed(redis, 2)
        calls = [asyncio.create_task(rpc.call(redis, "work", {"say": n}, timeout=5, alive=_yes)) for n in range(4)]
        await asyncio.sleep(0.2)
        assert not any(call.done() for call in calls)
        release.set()
        assert [await call for call in calls] == [{"heard": n} for n in range(4)]
        stop.set()
        await asyncio.gather(*servers)

    asyncio.run(scenario())


def test_a_listener_too_busy_to_say_anything_is_waited_for(monkeypatch: pytest.MonkeyPatch):
    """An import that holds the interpreter reads nothing; one from before the question ignores it."""
    monkeypatch.setattr(rpc, "ALIVE_EVERY_S", 0.02)

    async def scenario() -> None:
        redis = FakeRedis()
        async with redis.pubsub() as silent:
            await silent.subscribe("work")
            call = asyncio.create_task(rpc.call(redis, "work", {}, timeout=0.3, alive=_no))
            with pytest.raises(rpc.ReplyTimeoutError):
                await call

    asyncio.run(scenario())


def test_the_request_is_not_sent_again_while_nobody_listens(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(rpc, "RETRY_S", 0.01)

    async def scenario() -> None:
        redis, stop, sent, asked = FakeRedis(), asyncio.Event(), [], []
        publish = redis.publish

        async def returning() -> bool:
            asked.append(1)
            return True

        async def counted(channel: str, message: bytes) -> int:
            sent.append(channel)
            return await publish(channel, message)

        monkeypatch.setattr(redis, "publish", counted)
        call = asyncio.create_task(rpc.call(redis, "work", {"say": "oi"}, timeout=5, returning=returning))
        await _until(lambda: len(asked) >= 10)
        assert sent == ["work"]
        server = asyncio.create_task(rpc.serve(redis, "work", _echo, stop=stop))
        assert await call == {"heard": "oi"}
        assert sent.count("work") == 2
        stop.set()
        await server

    asyncio.run(scenario())


def test_large_requests_wait_for_the_listener_to_read_the_ones_before(monkeypatch: pytest.MonkeyPatch):
    """A publish returns before anybody reads: a listener held by an import would leave them all in Redis."""

    async def scenario() -> None:
        redis, stop, sending = FakeRedis(), asyncio.Event(), asyncio.Semaphore(2)
        sent: list[str] = []
        publish = redis.publish

        async def recorded(channel: str, message: bytes) -> int:
            if channel == "work" and rpc.HOLDS not in rpc.unpack(message)[0]:
                sent.append(channel)
            return await publish(channel, message)

        monkeypatch.setattr(redis, "publish", recorded)
        release = asyncio.Event()

        async def handler(header: dict[str, Any], _body: bytes) -> dict[str, Any]:
            await release.wait()
            return {"heard": header["say"]}

        server = asyncio.create_task(rpc.serve(redis, "work", handler, stop=stop))
        await _subscribed(redis, 1)
        [listener] = redis.subscribers
        reads = listener.get_message

        held = asyncio.Event()

        async def reads_nothing(**_kwargs: Any) -> None:
            held.set()
            await asyncio.sleep(0.01)

        monkeypatch.setattr(listener, "get_message", reads_nothing)
        await held.wait()
        calls = [asyncio.create_task(rpc.call(redis, "work", {"say": n}, timeout=5, sending=sending)) for n in range(8)]
        # All eight listen for their reply, which is what a call does before it waits for its turn.
        await _until(lambda: len(redis.subscribers) == 9 and len(sent) >= 2)
        await asyncio.sleep(0.1)
        assert len(sent) == 2, "nobody read the first two"
        monkeypatch.setattr(listener, "get_message", reads)
        await _until(lambda: len(sent) >= 8)
        assert len(sent) == 8
        assert not any(call.done() for call in calls), "read is enough: none of them was answered yet"
        release.set()
        assert await asyncio.gather(*calls) == [{"heard": n} for n in range(8)]
        stop.set()
        await server

    asyncio.run(scenario())


def test_a_hung_send_ends_with_the_callers_time_and_gives_its_turn_back(monkeypatch: pytest.MonkeyPatch):
    async def scenario() -> None:
        redis, sending = FakeRedis(), asyncio.Semaphore(2)
        with pytest.raises(rpc.NoListenerError):
            await rpc.call(redis, "work", {}, timeout=1, sending=sending)

        async def hung(_channel: str, _message: bytes) -> int:
            await asyncio.sleep(30)
            return 1

        monkeypatch.setattr(redis, "publish", hung)
        calls = [rpc.call(redis, "work", {}, timeout=0.1, sending=sending) for _ in range(3)]
        async with asyncio.timeout(2):
            results = await asyncio.gather(*calls, return_exceptions=True)
        assert [type(result) for result in results] == [rpc.ReplyTimeoutError] * 3
        async with asyncio.timeout(1):
            await sending.acquire()
            await sending.acquire()

    asyncio.run(scenario())
