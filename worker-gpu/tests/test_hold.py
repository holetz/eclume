"""The hold of the GPU while a game runs on the host: the lease, the job given back and what a kill leaves."""

from __future__ import annotations

import asyncio
import copy
import sys
from typing import TYPE_CHECKING, Any, Self

import pytest

from eclume_worker import hold as holds
from eclume_worker.hold import (
    HOLD_KEY,
    RETURNING_KEY,
    STOP_WAIT_S,
    Enforcer,
    Hold,
    RunningJob,
    give_back,
    give_back_left,
    hold_loop,
    keep_running,
    keep_waiting,
)
from eclume_worker.progress import progress_key
from eclume_worker.running import RUNNING_KEY

if TYPE_CHECKING:
    from collections.abc import Callable

RECORDING = "01928f3a-1c00-7a00-8000-000000000401"
JOB = f"transcribe:{RECORDING}:2"
QUEUE = "eclume:gpu"


class Pipeline:
    """A `MULTI`: nothing is applied before `execute`, and all of it or nothing is."""

    def __init__(self, redis: Redis) -> None:
        self.redis = redis
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        def queue(*args: Any, **kwargs: Any) -> Pipeline:
            self.calls.append((name, args, kwargs))
            return self

        return queue

    async def execute(self) -> None:
        if self.redis.down:
            raise ConnectionError
        for name, args, kwargs in self.calls:
            await getattr(self.redis, name)(*args, **kwargs)


class Redis:
    """The keys the hold touches; `ttl` keeps the milliseconds of `pexpire`."""

    def __init__(self) -> None:
        self.keys: dict[str, Any] = {}
        self.zset: dict[str, float] = {}
        self.ttl: dict[str, int] = {}
        self.down = False
        self.on_sadd: Callable[[], None] = lambda: None

    def _up(self) -> None:
        if self.down:
            raise ConnectionError

    def pipeline(self, *, transaction: bool) -> Pipeline:
        assert transaction
        return Pipeline(self)

    async def exists(self, key: str) -> int:
        self._up()
        return int(key in self.keys)

    async def delete(self, *keys: str) -> None:
        self._up()
        for key in keys:
            self.keys.pop(key, None)

    async def hdel(self, key: str, field: str) -> None:
        self.keys.get(key, {}).pop(field, None)

    async def sadd(self, key: str, member: str) -> None:
        self._up()
        self.on_sadd()
        self.keys.setdefault(key, set()).add(member.encode())

    async def srem(self, key: str, member: str) -> None:
        self._up()
        self.keys.get(key, set()).discard(member.encode())

    async def smembers(self, key: str) -> set[bytes]:
        self._up()
        return set(self.keys.get(key, set()))

    async def zscore(self, key: str, member: str) -> float | None:
        assert key == QUEUE
        return self.zset.get(member)

    async def zrange(self, key: str, start: int, end: int) -> list[bytes]:
        assert (key, start, end) == (QUEUE, 0, -1)
        return [member.encode() for member in sorted(self.zset, key=self.zset.__getitem__)]

    async def pexpire(self, key: str, ms: int, *, gt: bool) -> None:
        assert gt
        self._up()
        self.ttl[key] = max(ms, self.ttl.get(key, 0))


@pytest.fixture
def redis() -> Redis:
    """A job in progress as arq leaves it, with a day-old payload and the progress on screen."""
    found = Redis()
    found.zset = {JOB: 1.0, "transcribe:other:1": 2.0}
    found.keys = {
        f"arq:job:{JOB}": b"payload",
        f"arq:retry:{JOB}": b"1",
        f"arq:in-progress:{JOB}": b"1",
        progress_key(RECORDING): {"pct": 40},
        RUNNING_KEY: {f"{RECORDING}:2": "token", "another:1": "token"},
        RETURNING_KEY: {JOB.encode()},
    }
    found.ttl = {f"arq:job:{JOB}": 60_000}
    return found


def _is_queued(redis: Redis) -> bool:
    left = {f"arq:retry:{JOB}", f"arq:in-progress:{JOB}", progress_key(RECORDING)} & redis.keys.keys()
    return not left and redis.zset[JOB] == 1.0


def test_the_lease_is_the_hold_whatever_it_says(redis: Redis):
    hold = Hold(redis)
    assert not asyncio.run(hold.refresh())
    redis.keys[HOLD_KEY] = b"not even json"
    assert asyncio.run(hold.refresh())
    assert hold.active
    del redis.keys[HOLD_KEY]
    assert not asyncio.run(hold.refresh())


def test_a_redis_that_does_not_answer_keeps_the_last_state(redis: Redis):
    hold = Hold(redis)
    redis.keys[HOLD_KEY] = b"{}"
    asyncio.run(hold.refresh())
    redis.down = True
    assert asyncio.run(hold.refresh())
    redis.down = False
    del redis.keys[HOLD_KEY]
    assert not asyncio.run(hold.refresh())


def test_a_job_given_back_is_queued_in_its_place_with_no_attempt_spent(redis: Redis):
    asyncio.run(give_back(redis, JOB, RECORDING, 2))
    assert _is_queued(redis)
    assert redis.keys[f"arq:job:{JOB}"] == b"payload"
    assert redis.keys[RUNNING_KEY] == {"another:1": "token"}
    assert redis.keys[RETURNING_KEY] == set()
    # A day from now, not from when it was queued.
    assert redis.ttl[f"arq:job:{JOB}"] == holds.JOB_TTL_MS


def test_the_return_is_whole_or_nothing(redis: Redis):
    before = copy.deepcopy(redis.keys)
    redis.down = True
    with pytest.raises(ConnectionError):
        asyncio.run(give_back(redis, JOB, RECORDING, 2))
    assert redis.keys == before


def test_a_new_process_gives_back_what_a_kill_left_between_the_stop_and_the_return(redis: Redis):
    assert asyncio.run(give_back_left(redis)) == [JOB]
    assert _is_queued(redis)
    assert asyncio.run(give_back_left(redis)) == []


def test_a_marker_of_a_job_that_is_no_longer_queued_is_only_cleared(redis: Redis):
    del redis.zset[JOB]
    assert asyncio.run(give_back_left(redis)) == []
    assert redis.keys[RETURNING_KEY] == set()
    # Nothing else of a finished job is touched: the server reads its result.
    assert f"arq:job:{JOB}" in redis.keys


def test_every_waiting_job_keeps_a_whole_day(redis: Redis):
    asyncio.run(keep_waiting(redis))
    assert redis.ttl == {f"arq:job:{JOB}": holds.JOB_TTL_MS, "arq:job:transcribe:other:1": holds.JOB_TTL_MS}


def test_the_running_job_keeps_a_whole_day_and_a_redis_that_fails_does_not_stop_it(redis: Redis):
    redis.down = True
    asyncio.run(keep_running(redis, JOB))
    assert redis.ttl == {f"arq:job:{JOB}": 60_000}
    redis.down = False
    asyncio.run(keep_running(redis, JOB))
    assert redis.ttl == {f"arq:job:{JOB}": holds.JOB_TTL_MS}


def test_no_job_is_picked_before_what_a_kill_left_is_back(redis: Redis):
    hold = Hold(redis)
    redis.down = True
    asyncio.run(hold.recover())
    assert hold.picks is False
    redis.down = False
    asyncio.run(hold.recover())
    assert hold.picks is True
    assert _is_queued(redis)
    # Once per process: what this one stops later is its own to give back.
    redis.keys[RETURNING_KEY] = {JOB.encode()}
    asyncio.run(hold.recover())
    assert redis.keys[RETURNING_KEY] == {JOB.encode()}


def test_a_hold_picks_no_job(redis: Redis):
    hold = Hold(redis)
    asyncio.run(hold.recover())
    redis.keys[HOLD_KEY] = b"{}"
    asyncio.run(hold.refresh())
    assert hold.picks is False


class Registry:
    """The engine as the hold sees it: `free` answers whether something still uses it."""

    def __init__(self) -> None:
        self.on_hold = False
        self.in_use = False
        self.frees = 0

    def free(self) -> bool:
        assert self.on_hold
        self.frees += 1
        return not self.in_use


class Process:
    """A worker on hold, a round at a time, on a clock of its own."""

    def __init__(self, redis: Redis, *, recycle: bool = True) -> None:
        self.now = 1000.0
        self.ended: list[str] = []
        self.registry = Registry()
        self.hold = Hold(redis)
        self.enforcer = Enforcer(
            self.hold,
            self.registry,
            recycle=recycle,
            terminate=lambda: self.ended.append("clean"),
            end=self._end,
            clock=lambda: self.now,
        )

    async def _end(self) -> None:
        self.ended.append("at once")

    def round(self) -> bool:
        """One look at the lease and what it asks for; whether that was the end of the process."""
        before = len(self.ended)

        async def refreshed() -> None:
            await self.hold.refresh()
            await self.enforcer.round()

        asyncio.run(refreshed())
        return len(self.ended) > before


@pytest.fixture
def torch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "torch", object())


@pytest.fixture
def held(redis: Redis) -> Redis:
    redis.keys[HOLD_KEY] = b"{}"
    redis.keys[RETURNING_KEY] = set()
    return redis


@pytest.mark.usefixtures("torch")
def test_without_a_hold_nothing_is_touched(redis: Redis):
    process = Process(redis)
    process.hold.job = job = RunningJob(JOB, RECORDING, 2)
    assert process.round() is False
    assert (process.registry.on_hold, process.registry.frees, process.ended) == (False, 0, [])
    assert (job.held, job.stop.is_set()) == (False, False)
    assert redis.ttl == {f"arq:job:{JOB}": 60_000}


@pytest.mark.usefixtures("torch")
def test_an_idle_worker_unloads_and_starts_again_without_the_card(held: Redis):
    process = Process(held)
    assert process.round() is True
    assert (process.registry.frees, process.ended) == (1, ["clean"])


@pytest.mark.usefixtures("torch")
def test_a_job_picked_while_the_process_was_being_ended_is_stopped_too(held: Redis):
    """The drain waits for the job arq has, for up to its timeout: the hold goes on until the process is gone."""
    process = Process(held)
    process.round()
    assert process.ended == ["clean"]
    process.registry.in_use = True
    process.hold.job = job = RunningJob(JOB, RECORDING, 2)
    process.round()
    assert (job.held, job.stop.is_set()) == (True, True)
    process.now += STOP_WAIT_S
    process.round()
    assert process.ended == ["clean", "at once"]


@pytest.mark.usefixtures("torch")
def test_a_process_being_ended_is_asked_only_once(held: Redis):
    process = Process(held)
    for _ in range(3):
        process.round()
    assert process.ended == ["clean"]


@pytest.mark.usefixtures("torch")
def test_the_process_does_not_end_while_arq_is_taking_a_job(held: Redis):
    """Cut in the middle, arq leaves the job marked as taken, and nobody picks it before that expires."""
    process = Process(held)
    process.hold.picking = True
    assert process.round() is False
    process.hold.picking = False
    assert process.round() is True


@pytest.mark.usefixtures("torch")
def test_the_loop_goes_on_after_it_asked_the_process_to_end(held: Redis):
    process = Process(held)

    async def scenario() -> None:
        await process.hold.refresh()
        loop = asyncio.create_task(hold_loop(process.enforcer, every=0))
        await asyncio.sleep(0.02)
        assert process.ended == ["clean"]
        process.hold.job = job = RunningJob(JOB, RECORDING, 2)
        await asyncio.sleep(0.02)
        assert job.held
        loop.cancel()

    asyncio.run(scenario())


def test_a_worker_with_nothing_loaded_waits_where_it_is(held: Redis, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    process = Process(held)
    assert [process.round(), process.round()] == [False, False]
    assert process.ended == []


@pytest.mark.usefixtures("torch")
def test_the_running_job_is_marked_in_redis_and_then_asked_to_stop(held: Redis):
    process = Process(held)
    process.registry.in_use = True
    process.hold.job = job = RunningJob(JOB, RECORDING, 2)
    held.on_sadd = lambda: seen.append(job.stop.is_set())
    seen: list[bool] = []
    assert process.round() is False
    assert seen == [False]
    assert (job.held, job.stop.is_set()) == (True, True)
    assert held.keys[RETURNING_KEY] == {JOB.encode()}


@pytest.mark.usefixtures("torch")
def test_a_job_that_cannot_be_marked_is_not_stopped_nor_killed(held: Redis):
    """Without the mark in Redis, its death would be a lost job."""
    process = Process(held)
    process.registry.in_use = True
    process.round()
    process.hold.job = job = RunningJob(JOB, RECORDING, 2)
    held.down = True
    process.now += STOP_WAIT_S * 2
    with pytest.raises(ConnectionError):
        process.round()
    assert (job.stop.is_set(), process.ended) == (False, [])


@pytest.mark.usefixtures("torch")
def test_an_engine_that_does_not_stop_in_time_ends_with_its_process(held: Redis):
    process = Process(held)
    process.registry.in_use = True
    process.hold.job = RunningJob(JOB, RECORDING, 2)
    process.round()
    process.now += STOP_WAIT_S - 1
    assert process.round() is False
    process.now += 1
    assert process.round() is True
    assert process.ended == ["at once"]
    # The next process gives the job back.
    assert held.keys[RETURNING_KEY] == {JOB.encode()}


@pytest.mark.usefixtures("torch")
def test_the_wait_is_counted_for_each_thing_that_uses_the_card(held: Redis):
    """A job picked in the instant the game opened has its own 15 s."""
    process = Process(held, recycle=True)
    process.registry.in_use = True
    process.round()
    process.now += STOP_WAIT_S - 1
    del held.keys[HOLD_KEY]
    process.round()
    held.keys[HOLD_KEY] = b"{}"
    process.now += 2
    assert process.round() is False
    process.now += STOP_WAIT_S
    assert process.round() is True


@pytest.mark.usefixtures("torch")
def test_a_job_handing_its_result_over_is_left_to_finish(held: Redis):
    process = Process(held)
    process.registry.in_use = True
    process.hold.job = job = RunningJob(JOB, RECORDING, 2, closing=True)
    process.round()
    process.now += STOP_WAIT_S * 2
    assert process.round() is False
    assert (job.held, held.keys[RETURNING_KEY], process.ended) == (False, set(), [])


@pytest.mark.usefixtures("torch")
def test_a_job_that_ends_while_it_is_being_marked_leaves_no_mark(held: Redis):
    process = Process(held)
    process.registry.in_use = True
    process.hold.job = job = RunningJob(JOB, RECORDING, 2)
    held.on_sadd = lambda: setattr(job, "closing", True)
    process.round()
    assert (job.held, held.keys[RETURNING_KEY]) == (False, set())


@pytest.mark.usefixtures("torch")
def test_a_development_worker_never_ends_its_process(held: Redis):
    process = Process(held, recycle=False)
    process.registry.in_use = True
    process.round()
    process.now += STOP_WAIT_S * 10
    assert process.round() is False
    process.registry.in_use = False
    assert process.round() is False
    assert process.ended == []


def test_the_queue_is_kept_alive_every_ten_minutes_of_a_hold(held: Redis):
    process = Process(held)
    process.round()
    assert held.ttl[f"arq:job:{JOB}"] == holds.JOB_TTL_MS
    held.ttl.clear()
    process.now += holds.KEEP_WAITING_EVERY_S - 1
    process.round()
    assert held.ttl == {}
    process.now += 1
    process.round()
    assert held.ttl[f"arq:job:{JOB}"] == holds.JOB_TTL_MS


def test_the_loop_outlives_a_redis_that_fails_and_sees_the_end_of_the_hold(held: Redis):
    process = Process(held)

    async def scenario() -> None:
        await process.hold.refresh()
        held.down = True
        loop = asyncio.create_task(hold_loop(process.enforcer, every=0))
        await asyncio.sleep(0.02)
        assert process.registry.on_hold is True
        held.down = False
        del held.keys[HOLD_KEY]
        await asyncio.sleep(0.02)
        assert process.registry.on_hold is False
        assert process.hold.picks is True
        loop.cancel()

    asyncio.run(scenario())
