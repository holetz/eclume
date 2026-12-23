"""The hold of the GPU while a game runs on the host: the lease, the job given back and what a kill leaves."""

from __future__ import annotations

import asyncio
import copy
from typing import Any, Self

import pytest

from eclume_worker import hold as holds
from eclume_worker.hold import HOLD_KEY, RETURNING_KEY, Hold, give_back, give_back_left, keep_waiting
from eclume_worker.progress import progress_key
from eclume_worker.running import RUNNING_KEY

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
