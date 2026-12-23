import asyncio
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from arq.worker import Worker

import eclume_engines
import eclume_worker
from eclume_worker import worker
from eclume_worker.config import WorkerConfig
from eclume_worker.health import HEALTH_KEY, RESTARTING_KEY, RESTARTING_TTL_SECONDS


def test_package_imports_and_sees_the_engine_interface():
    # The three Python parts are the "product" line and move together (deploy/versao.py).
    assert eclume_worker.__version__ == eclume_engines.__version__


def test_importing_the_worker_loads_neither_torch_nor_whisperx():
    code = (
        "import sys, eclume_worker.worker\n"
        "heavy = [m for m in ('torch', 'whisperx', 'faster_whisper', 'ctranslate2', 'pyannote') if m in sys.modules]\n"
        "assert not heavy, heavy\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)  # noqa: S603 — the test's own interpreter


def test_worker_settings_of_the_contract():
    from eclume_worker.worker import WorkerSettings  # noqa: PLC0415 — reads the environment on import

    assert WorkerSettings.queue_name == "eclume:gpu"
    assert WorkerSettings.max_jobs == 1
    assert WorkerSettings.max_tries == 1
    [job] = WorkerSettings.functions
    assert job.name == "transcribe"
    assert job.max_tries == 1
    # Phase A of the pickle-free queue: the worker reads JSON and the old pickle with no globals.
    from eclume_engines.queue_codec import deserialize  # noqa: PLC0415

    assert WorkerSettings.job_deserializer is deserialize
    # SIGTERM drains: it finishes the running job, up to its ceiling, before stopping.
    assert WorkerSettings.job_completion_wait == WorkerSettings.job_timeout > 0
    assert WorkerSettings.poll_delay == 2.0


class _Registry:
    """Minimal registry: `unload_if_idle` returns the agreed value and `busy` is fixed."""

    def __init__(self, *, unloads: bool = True, busy: bool = False, dictating: bool = False) -> None:
        self.unloads = unloads
        self.busy = busy
        self.dictating = dictating

    def unload_if_idle(self, _idle_seconds: float) -> bool:
        return self.unloads


def _idleness(registry: _Registry, *, recycle: bool) -> list[int]:
    import asyncio  # noqa: PLC0415

    from eclume_worker.worker import idle_unloader  # noqa: PLC0415

    signals: list[int] = []

    async def run() -> None:
        task = asyncio.create_task(
            idle_unloader(registry, 1.0, 0.0, recycle=recycle, terminate=lambda: signals.append(1))
        )
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())
    return signals


def test_idle_recycle_exits_once_when_torch_was_imported(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setitem(sys.modules, "torch", object())

    assert _idleness(_Registry(), recycle=True) == [1]


def test_idle_recycle_does_not_fire_without_torch_when_off_with_a_job_or_without_unload(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    assert _idleness(_Registry(), recycle=True) == []  # light process: does not restart on every window

    monkeypatch.setitem(sys.modules, "torch", object())
    assert _idleness(_Registry(), recycle=False) == []  # ECLUME_RECYCLE_ON_IDLE=0
    assert _idleness(_Registry(busy=True), recycle=True) == []  # running job
    assert _idleness(_Registry(dictating=True), recycle=True) == []  # dictation in flight
    assert _idleness(_Registry(unloads=False), recycle=True) == []  # nothing was unloaded


def test_terminate_process_envia_sigterm_ao_proprio_processo(monkeypatch: pytest.MonkeyPatch):
    import os  # noqa: PLC0415
    import signal  # noqa: PLC0415

    from eclume_worker.worker import _terminate_process  # noqa: PLC0415

    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: calls.append((pid, sig)))

    _terminate_process()

    assert calls == [(os.getpid(), signal.SIGTERM)]


def test_idle_recycle_is_on_and_turns_off_through_the_environment():
    from eclume_worker.config import WorkerConfig  # noqa: PLC0415

    assert WorkerConfig.from_env({}).recycle_on_idle is True
    assert WorkerConfig.from_env({"ECLUME_RECYCLE_ON_IDLE": "0"}).recycle_on_idle is False


class _Redis:
    def __init__(self) -> None:
        self.jobs: list[tuple[str, tuple, str | None]] = []

    async def enqueue_job(self, name: str, *args: object, _queue_name: str | None = None, **_kwargs: object) -> None:
        self.jobs.append((name, args, _queue_name))


def _patch_startup(monkeypatch: pytest.MonkeyPatch, work: Path) -> None:
    async def forever(*_args: object, **_kwargs: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(worker, "CONFIG", WorkerConfig(work_dir=work))
    monkeypatch.setattr(worker.ArtifactStore, "from_config", staticmethod(lambda _config: object()))
    monkeypatch.setattr(worker, "EngineRegistry", lambda _config: object())
    monkeypatch.setattr(worker, "idle_unloader", forever)
    monkeypatch.setattr(worker, "heartbeat_loop", forever)
    monkeypatch.setattr(worker, "serve_dictations", forever)


def test_startup_sweeps_the_job_directories_a_dead_process_left(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    work = tmp_path / "work"
    leftover = work / "01928f3a-1c00-7a00-8000-000000000401-abc123xy"
    leftover.mkdir(parents=True)
    (leftover / "source.ogg").write_bytes(b"audio of a deleted recording")
    bystander = work / "notes.txt"
    bystander.write_text("not a job directory")

    async def forever(*_args: object, **_kwargs: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(worker, "CONFIG", WorkerConfig(work_dir=work))
    monkeypatch.setattr(worker.ArtifactStore, "from_config", staticmethod(lambda _config: object()))
    monkeypatch.setattr(worker, "EngineRegistry", lambda _config: object())
    monkeypatch.setattr(worker, "idle_unloader", forever)
    monkeypatch.setattr(worker, "heartbeat_loop", forever)
    monkeypatch.setattr(worker, "serve_dictations", forever)
    redis = _Redis()
    ctx: dict = {"redis": redis}

    async def run() -> None:
        await worker.startup(ctx)
        for name in ("idle_task", "heartbeat_task", "dictation_task"):
            ctx[name].cancel()

    asyncio.run(run())
    assert not leftover.exists()
    assert bystander.read_text() == "not a job directory"
    # A killed job sent no message: the server learns of it now and queues what it uploaded if the recording is gone.
    assert redis.jobs == [("transcription_cancelled", ("01928f3a-1c00-7a00-8000-000000000401",), "eclume:default")]


def test_startup_tells_the_server_once_per_recording_and_never_for_a_dictation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    work = tmp_path / "work"
    rid = "01928f3a-1c00-7a00-8000-000000000402"
    for name in (f"{rid}-aaaaaaaa", f"{rid}-bbbbbbbb", "eclume-dictation-cccccccc"):
        (work / name).mkdir(parents=True)
    redis = _Redis()
    ctx: dict = {"redis": redis}
    _patch_startup(monkeypatch, work)

    async def run() -> None:
        await worker.startup(ctx)
        for name in ("idle_task", "heartbeat_task", "dictation_task"):
            ctx[name].cancel()

    asyncio.run(run())
    assert redis.jobs == [("transcription_cancelled", (rid,), "eclume:default")]


def test_startup_goes_on_when_the_message_for_a_dead_job_cannot_be_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    work = tmp_path / "work"
    (work / "01928f3a-1c00-7a00-8000-000000000403-aaaaaaaa").mkdir(parents=True)
    redis = _Redis()

    async def broken(*_args: object, **_kwargs: object) -> None:
        raise ConnectionError("redis down")

    redis.enqueue_job = broken
    ctx: dict = {"redis": redis}
    _patch_startup(monkeypatch, work)

    async def run() -> None:
        await worker.startup(ctx)
        for name in ("idle_task", "heartbeat_task", "dictation_task"):
            ctx[name].cancel()

    asyncio.run(run())
    assert "engines" in ctx


def test_startup_goes_on_when_the_sweep_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def boom(_root: Path) -> list[Path]:
        raise PermissionError("work dir is read-only")

    async def forever(*_args: object, **_kwargs: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(worker, "CONFIG", WorkerConfig(work_dir=tmp_path / "work"))
    monkeypatch.setattr(worker, "sweep_orphans", boom)
    monkeypatch.setattr(worker.ArtifactStore, "from_config", staticmethod(lambda _config: object()))
    monkeypatch.setattr(worker, "EngineRegistry", lambda _config: object())
    monkeypatch.setattr(worker, "idle_unloader", forever)
    monkeypatch.setattr(worker, "heartbeat_loop", forever)
    monkeypatch.setattr(worker, "serve_dictations", forever)
    ctx: dict = {"redis": object()}

    async def run() -> None:
        await worker.startup(ctx)
        for name in ("idle_task", "heartbeat_task", "dictation_task"):
            ctx[name].cancel()

    asyncio.run(run())
    assert "engines" in ctx


class _Keys:
    """Redis keys, with what was written while the worker still listened."""

    def __init__(self) -> None:
        self.keys: dict[str, int | None] = {HEALTH_KEY: None, RESTARTING_KEY: None}
        self.while_listening: list[bool] = []

    async def set(self, key: str, _value: object, *, ex: int) -> None:
        self.keys[key] = ex

    async def delete(self, key: str) -> None:
        self.keys.pop(key, None)


def _shut_down(redis: _Keys, *, recycling: bool) -> None:
    async def run() -> None:
        stop = asyncio.Event()

        async def dictations() -> None:
            await stop.wait()
            redis.while_listening.append(redis.keys.get(RESTARTING_KEY) == RESTARTING_TTL_SECONDS)
            # The marker expired during a long drain: it is written again before the exit.
            redis.keys.pop(RESTARTING_KEY, None)

        task = asyncio.create_task(dictations())
        await asyncio.sleep(0)
        await worker.shutdown(
            {
                "redis": redis,
                "dictation_task": task,
                "dictation_stop": stop,
                **({"recycling": True} if recycling else {}),
            }
        )

    asyncio.run(run())


def test_a_recycle_says_it_comes_back_before_it_stops_listening():
    redis = _Keys()
    _shut_down(redis, recycling=True)

    assert redis.while_listening == [True]
    assert redis.keys == {RESTARTING_KEY: RESTARTING_TTL_SECONDS}


def test_a_stop_that_is_not_a_recycle_leaves_no_sign_of_a_restart():
    redis = _Keys()
    _shut_down(redis, recycling=False)

    assert redis.while_listening == [False]
    assert redis.keys == {}


def test_the_idle_unload_and_the_lost_gpu_end_the_process_as_a_recycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    terminates: list = []

    async def forever(*_args: object, terminate: object = None, **_kwargs: object) -> None:
        terminates.append(terminate)
        await asyncio.Event().wait()

    _patch_startup(monkeypatch, tmp_path / "work")
    monkeypatch.setattr(worker, "idle_unloader", forever)
    monkeypatch.setattr(worker, "heartbeat_loop", forever)
    signals: list[int] = []
    monkeypatch.setattr(worker, "_terminate_process", lambda: signals.append(1))
    ctx: dict = {"redis": _Redis()}

    async def run() -> None:
        await worker.startup(ctx)
        await asyncio.sleep(0)
        for name in ("idle_task", "heartbeat_task", "dictation_task"):
            ctx[name].cancel()

    asyncio.run(run())
    assert "recycling" not in ctx
    assert len(terminates) == 2
    for terminate in terminates:
        ctx.pop("recycling", None)
        terminate()
        assert ctx["recycling"] is True
    assert signals == [1, 1]


def test_the_shutdown_waits_for_a_dictation_as_long_as_the_server_does():
    from eclume_engines import rpc  # noqa: PLC0415

    assert worker.DICTATION_DRAIN_S == 300.0 < rpc.CLAIM_TTL_S


@pytest.mark.parametrize(("picks", "started"), [(True, [[b"transcribe:r:1"]]), (False, [])])
def test_the_queue_is_read_and_left_alone_while_a_game_holds_the_gpu(
    monkeypatch: pytest.MonkeyPatch, *, picks: bool, started: list
):
    calls: list = []

    async def start_jobs(_self: object, job_ids: list[bytes]) -> None:
        calls.append(job_ids)

    monkeypatch.setattr(Worker, "start_jobs", start_jobs)
    gpu_worker = worker.GpuWorker.__new__(worker.GpuWorker)
    gpu_worker.ctx = {"hold": SimpleNamespace(picks=picks)}
    asyncio.run(gpu_worker.start_jobs([b"transcribe:r:1"]))
    assert calls == started


def test_the_image_starts_the_worker_that_knows_the_hold():
    """Under the `arq` command, a job given back would be picked again at once."""
    dockerfile = (Path(__file__).parents[1] / "Dockerfile").read_text()
    assert dockerfile.splitlines()[-1] == 'CMD ["python", "-m", "eclume_worker"]'


def test_a_forced_end_says_it_comes_back_and_leaves_no_heartbeat(monkeypatch: pytest.MonkeyPatch):
    exits: list[int] = []
    monkeypatch.setattr(worker.os, "_exit", exits.append)
    redis = _Keys()
    asyncio.run(worker._end_now(redis))
    assert exits == [0]
    assert redis.keys == {RESTARTING_KEY: RESTARTING_TTL_SECONDS}
