"""The hold on a real arq worker and a real Redis: what a game does to the queue, and what a kill leaves of it.

Run as a script, this file is the worker process the tests kill (`_main`).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from arq.connections import RedisSettings, create_pool
from arq.worker import get_kwargs
from redis.asyncio.client import Pipeline

from eclume_engines import EngineOptions, EngineResult, Segment
from eclume_engines.queue_codec import deserialize, serialize
from eclume_worker import hold as holds
from eclume_worker import jobs, worker
from eclume_worker.config import DEFAULT_QUEUE, GPU_QUEUE, WorkerConfig
from eclume_worker.health import HEALTH_KEY
from eclume_worker.hold import HOLD_KEY, RETURNING_KEY
from eclume_worker.jobs import EngineRegistry, cancel_key
from eclume_worker.preprocess import PreprocessResult
from eclume_worker.progress import progress_key
from eclume_worker.running import RUNNING_KEY

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Iterator

    from arq.connections import ArqRedis

FIRST = "01928f3a-1c00-7a00-8000-000000000701"
SECOND = "01928f3a-1c00-7a00-8000-000000000702"
WAIT_S = 20.0


@pytest.fixture
def redis_url() -> Iterator[str]:
    from eclume_server_testing import harness  # noqa: PLC0415 — the killed process does not have it on its path

    if "redis" in harness.unreachable_services():
        if harness.REQUIRE_SERVICES:
            pytest.fail("the test Redis is down")
        pytest.skip("the test Redis is down")
    claim = harness.claim_redis_database()
    url = f"{harness.REDIS_URL.rstrip('/')}/{claim.database}"
    with harness.redis.Redis.from_url(url) as client:
        client.flushdb()
        yield url
        client.flushdb()
    claim.release()


class Store:
    """The bucket: every download is some audio, and an upload is kept."""

    def __init__(self) -> None:
        self.saved: list[str] = []

    def download(self, _key: str, dest: Path) -> None:
        dest.write_bytes(b"OggS-audio")

    def put_json(self, key: str, _document: dict) -> None:
        self.saved.append(key)


class Engine:
    """An ASR that goes on until `release`, a batch every 10 ms; a `deaf` one never reaches a checkpoint."""

    name = "whisperx-local"

    def __init__(self, *, deaf: bool = False) -> None:
        self.deaf = deaf
        self.release = threading.Event()
        self.started: list[str] = []

    def transcribe(self, audio_path: Path, _options: EngineOptions, progress: Callable[[str, float], None]) -> Any:
        self.started.append(audio_path.stem)
        while not self.release.is_set():
            if not self.deaf:
                progress("asr", 40)
            time.sleep(0.01)
        return EngineResult(
            engine=self.name,
            model="large-v3-turbo",
            compute_type="int8",
            language="pt",
            duration_s=1.0,
            segments=[Segment(0.0, 1.0, "Olá.", "SPEAKER_00", [], 0.9)],
        )

    def unload(self) -> None:
        return None


def _preprocess(src: Path, *_args: Any) -> PreprocessResult:
    return PreprocessResult(
        paths=[src],
        full_paths=[],
        offset_ms=0,
        channels=1,
        split=False,
        fallback=True,
        steps=[],
        ffmpeg_version="6.1",
        duration_ms=1000,
        time_map=[],
        processed_ms=1000,
    )


def make_worker(patch: pytest.MonkeyPatch, url: str, work: Path, engine: Engine) -> worker.GpuWorker:
    """The product's worker, with a fast poll and with the engine, the bucket and ffmpeg replaced."""

    async def no_dictations(_redis: Any, _config: Any, _registry: Any, stop: asyncio.Event) -> None:
        await stop.wait()

    config = WorkerConfig(redis_url=url, work_dir=work)
    patch.setattr(worker, "CONFIG", config)
    patch.setattr(worker.ArtifactStore, "from_config", staticmethod(lambda _config: Store()))
    patch.setattr(
        worker,
        "EngineRegistry",
        lambda found: EngineRegistry(found, factory=lambda _name, **_kw: engine, hf_token=lambda: None),
    )
    # Pub/sub ignores the database number: this worker would answer the dictations of another session.
    patch.setattr(worker, "serve_dictations", no_dictations)
    patch.setattr(worker, "hold_loop", functools.partial(holds.hold_loop, every=0.02))
    patch.setattr(jobs, "preprocess", _preprocess)
    settings = get_kwargs(worker.WorkerSettings)
    settings |= {"redis_settings": RedisSettings.from_dsn(url), "poll_delay": 0.02, "handle_signals": False}
    return worker.GpuWorker(**settings)


@contextlib.asynccontextmanager
async def running(patch: pytest.MonkeyPatch, url: str, work: Path, engine: Engine) -> AsyncIterator[None]:
    found = make_worker(patch, url, work, engine)
    task = asyncio.create_task(found.async_run())
    try:
        yield
        assert not task.done()
    finally:
        engine.release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await found.close()


@contextlib.asynccontextmanager
async def queue(url: str) -> AsyncIterator[ArqRedis]:
    pool = await create_pool(
        RedisSettings.from_dsn(url),
        job_serializer=serialize,
        job_deserializer=deserialize,
        default_queue_name=GPU_QUEUE,
    )
    try:
        yield pool
    finally:
        await pool.aclose()


async def enqueue(pool: ArqRedis, recording_id: str) -> None:
    await pool.enqueue_job("transcribe", recording_id, f"u/{recording_id}.ogg", {}, _job_id=job_of(recording_id))
    # The score has a resolution of 1 ms.
    await asyncio.sleep(0.005)


def job_of(recording_id: str) -> str:
    return f"transcribe:{recording_id}:1"


async def until(what: str, found: Callable[[], Awaitable[Any]]) -> None:
    deadline = time.monotonic() + WAIT_S
    while not await found():
        assert time.monotonic() < deadline, f"never happened: {what}"
        await asyncio.sleep(0.01)


async def waiting(pool: ArqRedis) -> list[str]:
    return [member.decode() for member in await pool.zrange(GPU_QUEUE, 0, -1)]


async def sent(pool: ArqRedis) -> list[str]:
    """What the worker told the server, by job name."""
    return [member.decode().split(":")[0] for member in await pool.zrange(DEFAULT_QUEUE, 0, -1)]


async def is_back(pool: ArqRedis, recording_id: str) -> bool:
    """Queued as if it had never been picked: no attempt counted, no progress, no mark."""
    job = job_of(recording_id)
    left = await pool.exists(f"arq:retry:{job}", f"arq:in-progress:{job}", progress_key(recording_id))
    marks = await pool.scard(RETURNING_KEY) + await pool.hlen(RUNNING_KEY)
    return not left and not marks and await pool.exists(f"arq:job:{job}") == 1 and job in await waiting(pool)


async def started(engine: Engine, *recordings: str) -> None:
    async def found() -> bool:
        return engine.started == list(recordings)

    await until(f"the engine ran {recordings}, not {engine.started}", found)


@pytest.mark.parametrize("games", [1, 2])
def test_an_interrupted_job_is_the_next_one_however_many_games(
    redis_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, games: int
):
    engine = Engine()

    async def scenario() -> None:
        async with queue(redis_url) as pool, running(monkeypatch, redis_url, tmp_path, engine):
            await enqueue(pool, FIRST)
            await enqueue(pool, SECOND)
            for game in range(games):
                await started(engine, *[FIRST] * (game + 1))
                await pool.set(HOLD_KEY, "{}", ex=90)
                await until("the job is back", functools.partial(is_back, pool, FIRST))
                assert await waiting(pool) == [job_of(FIRST), job_of(SECOND)]
                # Several polls of the queue later, nobody was picked.
                await asyncio.sleep(0.3)
                assert engine.started == [FIRST] * (game + 1)
                await pool.delete(HOLD_KEY)
            await started(engine, *[FIRST] * (games + 1))
            assert await sent(pool) == []
            engine.release.set()

            async def empty() -> bool:
                return await waiting(pool) == []

            await until("the queue ran", empty)
            assert engine.started == [*[FIRST] * (games + 1), SECOND]
            assert await sent(pool) == ["ingest_transcript"] * 2

    asyncio.run(scenario())


def test_a_job_arq_picked_before_it_heard_of_the_game_goes_back_untouched(
    redis_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The lease lands between the last look at it and the pick."""
    engine = Engine()
    pick = worker.Worker.start_jobs
    looked: list[bool] = []

    async def scenario() -> None:
        async with queue(redis_url) as pool:

            async def game_opens(self: Any, job_ids: list[bytes]) -> None:
                if job_ids and not looked:
                    looked.append(self.ctx["hold"].active)
                    await pool.set(HOLD_KEY, "{}", ex=90)
                await pick(self, job_ids)

            monkeypatch.setattr(worker.Worker, "start_jobs", game_opens)
            async with running(monkeypatch, redis_url, tmp_path, engine):
                await enqueue(pool, FIRST)

                async def picked() -> bool:
                    return bool(looked)

                await until("arq picked the job", picked)
                await until("the job is back", functools.partial(is_back, pool, FIRST))
                await asyncio.sleep(0.3)
                assert (looked, engine.started) == ([False], [])
                await pool.delete(HOLD_KEY)
                await started(engine, FIRST)
                assert await sent(pool) == []

    asyncio.run(scenario())


@pytest.mark.parametrize("step", ["marking it as taken", "starting it"])
def test_a_job_arq_was_picking_as_the_game_opened_does_not_run_through_it(
    redis_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
):
    """The hold finds no job and ends the process, and arq's clean end waits for the one it had just picked.

    Ended while arq marks a job as taken, the process would leave it so until the mark expires, hours later.
    """
    engine = Engine()
    run_job = worker.Worker.run_job
    execute = Pipeline.execute

    async def scenario() -> None:
        picked, begin = asyncio.Event(), asyncio.Event()

        async def wait_here() -> None:
            picked.set()
            await begin.wait()

        async def slow_run_job(self: Any, job_id: str, score: int) -> None:
            await wait_here()
            await run_job(self, job_id, score)

        async def slow_execute(self: Pipeline, *args: Any, **kwargs: Any) -> Any:
            marks = any(command[0][0] == "PSETEX" and "in-progress" in command[0][1] for command in self.command_stack)
            found = await execute(self, *args, **kwargs)
            if marks:
                await wait_here()
            return found

        if step == "starting it":
            monkeypatch.setattr(worker.Worker, "run_job", slow_run_job)
        else:
            monkeypatch.setattr(Pipeline, "execute", slow_execute)
        monkeypatch.setitem(sys.modules, "torch", object())
        async with queue(redis_url) as pool:
            found = make_worker(monkeypatch, redis_url, tmp_path, engine)
            # What the SIGTERM does in the product.
            monkeypatch.setattr(
                worker, "_terminate_process", lambda: found.handle_sig_wait_for_completion(signal.SIGTERM)
            )
            process = asyncio.create_task(found.async_run())
            try:
                await enqueue(pool, FIRST)
                await asyncio.wait_for(picked.wait(), WAIT_S)
                await pool.set(HOLD_KEY, "{}", ex=90)

                async def ending() -> bool:
                    return not found.allow_pick_jobs

                if step == "starting it":
                    await until("the process is told to end", ending)
                else:
                    await asyncio.sleep(0.3)
                    assert not await ending()
                begin.set()
                await asyncio.wait([process], timeout=WAIT_S)
                assert (process.done(), engine.started) == (True, [])
                assert await is_back(pool, FIRST)
            finally:
                engine.release.set()
                process.cancel()
                await asyncio.gather(process, return_exceptions=True)
                await found.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("ending", ["killed", "by itself"])
def test_a_process_that_ends_before_the_return_leaves_the_job_to_the_next_one(
    redis_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: str
):
    async def scenario() -> None:
        async with queue(redis_url) as pool:
            await enqueue(pool, FIRST)
            await enqueue(pool, SECOND)
            stop_wait = "0.2" if ending == "by itself" else "60"
            process = subprocess.Popen([sys.executable, __file__, redis_url, str(tmp_path), stop_wait])  # noqa: S603, ASYNC220
            try:

                async def transcribing() -> bool:
                    return await pool.hget(progress_key(FIRST), "stage") == b"asr"

                await until("the process transcribes", transcribing)
                await pool.set(HOLD_KEY, "{}", ex=90)

                async def marked() -> bool:
                    return await pool.sismember(RETURNING_KEY, job_of(FIRST)) == 1

                await until("the job is marked", marked)
                if ending == "killed":
                    process.kill()
                code = await asyncio.to_thread(process.wait, WAIT_S)
            finally:
                process.kill()
            assert code == (-9 if ending == "killed" else 0)
            # As arq leaves it: taken by nobody that lives, and with its only attempt spent.
            assert await pool.exists(f"arq:in-progress:{job_of(FIRST)}", f"arq:retry:{job_of(FIRST)}") == 2

            engine = Engine()
            async with running(monkeypatch, redis_url, tmp_path, engine):
                await until("the job is back", functools.partial(is_back, pool, FIRST))
                await asyncio.sleep(0.3)
                assert engine.started == []
                await pool.delete(HOLD_KEY)
                await started(engine, FIRST)
                assert "transcription_failed" not in await sent(pool)

    asyncio.run(scenario())


def test_a_job_cancelled_while_it_waits_for_the_game_never_runs_again(
    redis_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    engine = Engine()

    async def scenario() -> None:
        async with queue(redis_url) as pool, running(monkeypatch, redis_url, tmp_path, engine):
            await enqueue(pool, FIRST)
            await enqueue(pool, SECOND)
            await started(engine, FIRST)
            await pool.set(HOLD_KEY, "{}", ex=90)
            await until("the job is back", functools.partial(is_back, pool, FIRST))
            await pool.set(cancel_key(FIRST, 1), 1)
            await pool.delete(HOLD_KEY)
            await started(engine, FIRST, SECOND)
            assert await waiting(pool) == [job_of(SECOND)]

    asyncio.run(scenario())


def test_a_cancellation_that_meets_the_game_ends_the_job(
    redis_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    engine = Engine()

    async def scenario() -> None:
        async with queue(redis_url) as pool, running(monkeypatch, redis_url, tmp_path, engine):
            await enqueue(pool, FIRST)
            await started(engine, FIRST)
            await pool.mset({HOLD_KEY: "{}", cancel_key(FIRST, 1): 1})

            async def empty() -> bool:
                return await waiting(pool) == []

            await until("the job left the queue", empty)
            assert await sent(pool) == ["transcription_cancelled"]
            assert await pool.exists(RETURNING_KEY, progress_key(FIRST)) == 0

    asyncio.run(scenario())


def test_a_job_does_not_expire_while_it_waits_for_the_game(
    redis_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A queued job lives 24 h in arq, counted from the enqueueing; a hold may take the last of them."""
    engine = Engine()

    async def scenario() -> None:
        async with queue(redis_url) as pool:
            await enqueue(pool, FIRST)
            await pool.set(HOLD_KEY, "{}", ex=90)
            await pool.expire(f"arq:job:{job_of(FIRST)}", 60)
            async with running(monkeypatch, redis_url, tmp_path, engine):

                async def kept() -> bool:
                    return await pool.ttl(f"arq:job:{job_of(FIRST)}") > 86_000

                await until("the job has a whole day", kept)
                assert engine.started == []

    asyncio.run(scenario())


def test_a_job_that_waited_almost_a_day_does_not_expire_while_it_runs(
    redis_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Its payload gone, a game would give back a job that arq can only call expired."""
    engine = Engine()

    async def scenario() -> None:
        async with queue(redis_url) as pool:
            await enqueue(pool, FIRST)
            await pool.expire(f"arq:job:{job_of(FIRST)}", 60)
            async with running(monkeypatch, redis_url, tmp_path, engine):
                await started(engine, FIRST)
                assert await pool.ttl(f"arq:job:{job_of(FIRST)}") > 86_000

    asyncio.run(scenario())


def test_the_command_of_the_image_runs_the_worker_and_drains_on_sigterm(redis_url: str, tmp_path: Path):
    env = os.environ | {"ECLUME_REDIS_URL": redis_url, "ECLUME_WORK_DIR": str(tmp_path), "ECLUME_ENGINE": "cpu"}

    async def scenario() -> None:
        async with queue(redis_url) as pool:
            process = subprocess.Popen([sys.executable, "-m", "eclume_worker"], env=env)  # noqa: ASYNC220
            try:

                async def alive() -> bool:
                    return await pool.exists(HEALTH_KEY) == 1

                await until("the worker is alive", alive)
                process.terminate()
                assert await asyncio.to_thread(process.wait, WAIT_S) == 0
            finally:
                process.kill()
            assert await pool.exists(HEALTH_KEY) == 0

    asyncio.run(scenario())


async def _main(url: str, work: str, stop_wait: str) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(holds, "STOP_WAIT_S", float(stop_wait))
        await make_worker(patch, url, Path(work), Engine(deaf=True)).async_run()


if __name__ == "__main__":
    asyncio.run(_main(*sys.argv[1:]))
