"""The jobs a dead GPU worker left in Redis: a live worker sends the cancellation for them, once and only for the dead."""

from __future__ import annotations

import asyncio
from typing import Any

from eclume_worker import running, worker
from eclume_worker.config import WorkerConfig
from eclume_worker.jobs import send_cancelled

RID_A = "01928f3a-1c00-7a00-8000-000000000501"
RID_B = "01928f3a-1c00-7a00-8000-000000000502"
RID_C = "01928f3a-1c00-7a00-8000-000000000503"


class Redis:
    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.keys: set[str] = set()
        self.jobs: list[tuple[str, tuple, str | None]] = []

    async def hgetall(self, key: str) -> dict:
        return dict(self.hashes.get(key, {}))

    async def hdel(self, key: str, field: str) -> int:
        return int(self.hashes.get(key, {}).pop(field, None) is not None)

    async def hset(self, key: str, mapping: dict) -> None:
        self.hashes.setdefault(key, {}).update(mapping)

    async def set(self, key: str, _value: str, ex: int | None = None) -> None:
        self.keys.add(key)

    async def exists(self, key: str) -> int:
        return int(key in self.keys)

    async def enqueue_job(self, name: str, *args: Any, _queue_name: str | None = None, **_kwargs: Any) -> None:
        self.jobs.append((name, args, _queue_name))


def _two_workers_one_dead() -> Redis:
    redis = Redis()
    redis.hashes[running.RUNNING_KEY] = {
        f"{RID_A}:1": "dead-token",  # killed with its container: no `alive` key
        f"{RID_B}:4": "other-live-token",  # another worker, still running its job
        f"{RID_C}:2": running.PROCESS_TOKEN,  # this process's own
    }
    redis.keys.add(running.ALIVE_PREFIX + "other-live-token")
    return redis


def test_a_live_worker_sends_the_cancellation_only_for_a_dead_workers_jobs():
    redis = _two_workers_one_dead()
    sent = asyncio.run(running.reap_dead(redis, send_cancelled))
    assert sent == [RID_A]
    assert redis.jobs == [("transcription_cancelled", (RID_A,), "eclume:default")]
    assert sorted(redis.hashes[running.RUNNING_KEY]) == [f"{RID_B}:4", f"{RID_C}:2"]
    assert running.ALIVE_PREFIX + running.PROCESS_TOKEN in redis.keys


def test_two_workers_reaping_the_same_dead_entry_send_it_once():
    redis = _two_workers_one_dead()

    async def both() -> None:
        await asyncio.gather(running.reap_dead(redis, send_cancelled), running.reap_dead(redis, send_cancelled))

    asyncio.run(both())
    assert redis.jobs == [("transcription_cancelled", (RID_A,), "eclume:default")]


def test_the_startup_of_a_recreated_container_sends_for_the_jobs_the_killed_one_left(tmp_path: Any, monkeypatch: Any):
    """No work directory survives the recreation; the entry in Redis is what is left."""

    async def forever(*_args: object, **_kwargs: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(worker, "CONFIG", WorkerConfig(work_dir=tmp_path / "work"))
    monkeypatch.setattr(worker.ArtifactStore, "from_config", staticmethod(lambda _config: object()))
    monkeypatch.setattr(worker, "EngineRegistry", lambda _config: object())
    monkeypatch.setattr(worker, "idle_unloader", forever)
    monkeypatch.setattr(worker, "heartbeat_loop", forever)
    monkeypatch.setattr(worker, "serve_dictations", forever)
    redis = Redis()
    redis.hashes[running.RUNNING_KEY] = {f"{RID_A}:1": "dead-token"}
    ctx: dict = {"redis": redis}

    async def run() -> None:
        await worker.startup(ctx)
        await asyncio.sleep(0.05)
        for name in ("idle_task", "heartbeat_task", "dictation_task", "reap_task"):
            ctx[name].cancel()

    asyncio.run(run())
    assert redis.jobs == [("transcription_cancelled", (RID_A,), "eclume:default")]
    assert redis.hashes[running.RUNNING_KEY] == {}


def test_a_failure_of_redis_in_the_reaping_does_not_end_the_loop():
    second_round = asyncio.Event()

    class Broken(Redis):
        calls = 0

        async def hgetall(self, key: str) -> dict:
            Broken.calls += 1
            if Broken.calls > 1:
                second_round.set()
            msg = "redis down"
            raise ConnectionError(msg)

    async def go() -> None:
        task = asyncio.create_task(running.reap_loop(Broken(), send_cancelled, every=0.01))
        await asyncio.wait_for(second_round.wait(), timeout=10)
        assert not task.done()
        task.cancel()

    asyncio.run(go())
    assert Broken.calls > 1
