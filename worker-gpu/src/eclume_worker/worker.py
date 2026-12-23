"""arq `WorkerSettings` for the GPU worker: `eclume:gpu` queue, one job at a time.

Dictations arrive beside the queue (`dictation.py`), so they do not wait for the running job.

```bash
python -m eclume_worker
```

The `arq` command would start the same worker without the pause of `GpuWorker`: during a hold, it would
pick again the job it has just given back.

Importing this module loads neither torch nor WhisperX: the engine imports them on the first job.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import os
import signal
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from arq.connections import RedisSettings
from arq.worker import Worker, func

from eclume_engines.logs import configure_logs
from eclume_engines.queue_codec import deserialize
from eclume_engines.vram import VramMonitor
from eclume_worker.config import GPU_QUEUE, WorkerConfig
from eclume_worker.dictation import serve_dictations
from eclume_worker.health import GpuDeviceProbe, clear_restarting, heartbeat_loop, mark_restarting, withdraw
from eclume_worker.hold import STOP_WAIT_S, Enforcer, Hold, hold_loop
from eclume_worker.jobs import EngineRegistry, send_cancelled, transcribe
from eclume_worker.running import reap_loop
from eclume_worker.storage import ArtifactStore
from eclume_worker.workdirs import recording_of, sweep_orphans

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

CONFIG = WorkerConfig.from_env()
IDLE_CHECK_SECONDS = 30.0
# How long the shutdown waits for the dictation in flight: as long as the server waits for its text.
DICTATION_DRAIN_S = 300.0


def _rss_mb() -> float:
    """Process RSS in MiB (`VmRSS` from /proc); 0 where /proc does not exist."""
    try:
        with Path("/proc/self/status").open(encoding="ascii") as status:
            for line in status:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    return 0.0


def _terminate_process() -> None:
    """Ask for a clean shutdown: SIGTERM is the deploy path (it drains and withdraws the heartbeat)."""
    os.kill(os.getpid(), signal.SIGTERM)


async def _end_now(redis: Any) -> None:  # noqa: ANN401 — ArqRedis
    """End a process whose engine did not reach a checkpoint: nothing else gives the card back in time.

    Its job is marked in Redis, and the process the container starts next gives it back.
    """
    logger.warning("the engine did not stop within %.0f s; ending the process to free the card", STOP_WAIT_S)
    await mark_restarting(redis)
    await withdraw(redis)
    os._exit(0)


async def idle_unloader(
    registry: EngineRegistry,
    idle_seconds: float,
    every: float = IDLE_CHECK_SECONDS,
    *,
    recycle: bool = False,
    terminate: Callable[[], None] = _terminate_process,
) -> None:
    """Unload the models after `idle_seconds` without a job, giving the VRAM back to the host.

    With `recycle`, and if torch was imported in the process, exit the process afterwards (the
    `restart: unless-stopped` brings up a new one, without torch) to give the RAM back too.
    """
    while True:
        await asyncio.sleep(every)
        if await asyncio.to_thread(registry.unload_if_idle, idle_seconds):
            logger.info("idle models unloaded")
            if recycle and "torch" in sys.modules and not (registry.busy or registry.dictating):
                logger.info("recycling the process to give the memory back (RSS %.0f MiB)", _rss_mb())
                terminate()
                return


async def startup(ctx: dict[str, Any]) -> None:
    """Set up the log, S3, the engine, the idle unload and the heartbeat."""
    configure_logs()
    # Before the dictation task and the first job: what is left under `work_dir` belongs to a dead process.
    try:
        removed = await asyncio.to_thread(sweep_orphans, CONFIG.work_dir)
    except OSError:
        logger.exception("the sweep of %s failed; starting without it", CONFIG.work_dir)
        removed = []
    # A job that died with its process sent no message; one per recording tells the server, which queues what the
    # job uploaded only if the recording is gone.
    for recording_id in sorted({found for entry in removed if (found := recording_of(entry))}):
        await send_cancelled(ctx["redis"], recording_id, None)
    ctx["config"] = CONFIG
    ctx["store"] = ArtifactStore.from_config(CONFIG)
    ctx["engines"] = registry = EngineRegistry(CONFIG)
    # Before the first job is picked: a worker that starts under a game takes none.
    ctx["hold"] = hold = Hold(ctx["redis"])
    await hold.recover()
    if await hold.refresh():
        logger.info("a game holds the GPU; the queue waits")

    def recycle() -> None:
        ctx["recycling"] = True
        _terminate_process()

    enforcer = Enforcer(
        hold,
        registry,
        recycle=CONFIG.recycle_on_idle,
        terminate=recycle,
        end=functools.partial(_end_now, ctx["redis"]),
    )
    ctx["hold_task"] = asyncio.create_task(hold_loop(enforcer))
    ctx["idle_task"] = asyncio.create_task(
        idle_unloader(registry, CONFIG.model_idle_seconds, recycle=CONFIG.recycle_on_idle, terminate=recycle)
    )
    ctx["heartbeat_task"] = asyncio.create_task(
        heartbeat_loop(ctx["redis"], CONFIG, registry, VramMonitor(), device=GpuDeviceProbe(), terminate=recycle)
    )
    # Jobs a dead process left in Redis (a recreated container has no work directories to sweep); this also keeps
    # this process's `alive` key fresh.
    ctx["reap_task"] = asyncio.create_task(reap_loop(ctx["redis"], send_cancelled))
    ctx["dictation_stop"] = stop = asyncio.Event()
    ctx["dictation_task"] = asyncio.create_task(serve_dictations(ctx["redis"], CONFIG, registry, stop))


async def shutdown(ctx: dict[str, Any]) -> None:
    """Drain the dictations, stop the idle unload and the heartbeat, withdraw it and free the GPU.

    A process that ends to be started again says so before it stops listening, and once more after the
    drain: a dictation that finds nobody waits for the new one. Any other shutdown leaves no such sign.
    """
    announce = mark_restarting if ctx.get("recycling") else clear_restarting
    if "redis" in ctx:
        await announce(ctx["redis"])
    if "dictation_task" in ctx:
        ctx["dictation_stop"].set()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(ctx["dictation_task"], DICTATION_DRAIN_S)
    for name in ("hold_task", "idle_task", "heartbeat_task", "reap_task"):
        task = ctx.get(name)
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    if "redis" in ctx:
        await announce(ctx["redis"])
        await withdraw(ctx["redis"])
    registry = ctx.get("engines")
    if registry is not None:
        await asyncio.to_thread(registry.unload)


class GpuWorker(Worker):
    """arq's worker that picks no job while a game holds the GPU; arq itself cannot pause a queue."""

    async def start_jobs(self, job_ids: list[bytes]) -> None:
        """Start the jobs, unless the queue has to wait."""
        hold: Hold = self.ctx["hold"]
        if not hold.picks:
            return
        hold.picking = True
        try:
            await super().start_jobs(job_ids)
        finally:
            hold.picking = False


class WorkerSettings:
    """Configuration of the worker, read by `python -m eclume_worker` and by the tests."""

    functions = (func(transcribe, name="transcribe", max_tries=1, timeout=CONFIG.job_timeout_seconds),)
    queue_name = GPU_QUEUE
    max_jobs = 1
    max_tries = 1
    job_timeout = CONFIG.job_timeout_seconds
    # On SIGTERM (deploy), arq stops taking jobs and waits for the current one to finish up to the
    # job ceiling: the deploy drains the GPU worker without killing a transcription in progress. The
    # compose `stop_grace_period` covers the deploy's `stop -t`.
    job_completion_wait = CONFIG.job_timeout_seconds
    # A one-job-at-a-time queue with jobs of minutes: polling Redis every 2 s (default 0.5 s) is enough.
    poll_delay = 2.0
    # Phase A of the pickle-free queue (holetz/eclume#94): reads JSON and the old pickle with no globals.
    job_deserializer = deserialize
    redis_settings = RedisSettings.from_dsn(CONFIG.redis_url)
    on_startup = startup
    on_shutdown = shutdown
