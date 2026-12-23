"""GPU worker heartbeat on `eclume:gpu:health`."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import threading
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from eclume_engines import EngineOptions
from eclume_worker import __version__, health
from eclume_worker.config import WorkerConfig
from eclume_worker.health import (
    HEALTH_KEY,
    HEALTH_TTL_SECONDS,
    GpuDeviceProbe,
    clear_restarting,
    heartbeat_fields,
    heartbeat_loop,
    mark_restarting,
    publish,
    withdraw,
)
from eclume_worker.jobs import EngineRegistry

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

GPU = {
    "gpu_name": "NVIDIA GeForce GTX 1660 SUPER",
    "vram_total_mb": 6144,
    "vram_used_mb": 3120,
    "utilization_pct": 87.0,
}
MODEL = {"name": "large-v3-turbo", "kind": "asr", "loaded_at": "2026-09-25T12:00:00Z", "vram_mb": 2210}


class ResidentEngine:
    name = "whisperx-local"
    hf_token = None

    def transcribe(self, *_args: Any) -> None:
        return None

    def loaded_models(self) -> list[dict[str, Any]]:
        return [MODEL]

    def unload(self) -> None:
        return None


class FakeVram:
    def __init__(self, snapshot: dict[str, Any] | None) -> None:
        self.value = snapshot

    def snapshot(self) -> dict[str, Any] | None:
        return self.value


class Pipeline:
    def __init__(self, redis: FakeRedis) -> None:
        self.redis = redis
        self.ops: list[tuple[str, Any]] = []

    def delete(self, key: str) -> None:
        self.ops.append(("delete", key))

    def hset(self, key: str, mapping: dict[str, str]) -> None:
        self.ops.append(("hset", (key, mapping)))

    def expire(self, key: str, seconds: int) -> None:
        self.ops.append(("expire", (key, seconds)))

    async def execute(self) -> None:
        for op, args in self.ops:
            if op == "delete":
                self.redis.hashes.pop(args, None)
            elif op == "hset":
                self.redis.hashes[args[0]] = dict(args[1])
            else:
                self.redis.ttl[args[0]] = args[1]


class FakeRedis:
    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.ttl: dict[str, int] = {}

    def pipeline(self, *, transaction: bool) -> Pipeline:
        assert transaction
        return Pipeline(self)

    async def delete(self, key: str) -> None:
        self.hashes.pop(key, None)


def _registry(tmp_path: Path) -> EngineRegistry:
    registry = EngineRegistry(WorkerConfig(), factory=lambda _name, **_kw: ResidentEngine(), hf_token=lambda: None)
    audio = tmp_path / "a.ogg"
    audio.write_bytes(b"x")
    registry.run("whisperx-local", audio, EngineOptions(), lambda _s, _p: None)
    return registry


def test_fields_with_gpu_and_resident_model(tmp_path: Path):
    registry = _registry(tmp_path)
    fields = heartbeat_fields(WorkerConfig(), registry, GPU, datetime(2026, 9, 25, 12, 0, 5, tzinfo=UTC))
    assert fields == {
        "updated_at": "2026-09-25T12:00:05Z",
        "worker_version": __version__,
        "engine": "whisperx-local",
        "device": "cuda",
        "busy": "0",
        "models": json.dumps([MODEL]),
        "gpu_name": "NVIDIA GeForce GTX 1660 SUPER",
        "vram_total_mb": "6144",
        "vram_used_mb": "3120",
        "utilization_pct": "87.0",
    }


def test_running_job_publishes_busy_and_job_id(tmp_path: Path):
    registry = _registry(tmp_path)
    registry.current_job = "transcribe:rec-1:2"
    fields = heartbeat_fields(WorkerConfig(), registry, None, datetime(2026, 9, 25, 12, 0, 5, tzinfo=UTC))
    assert (fields["busy"], fields["job_id"]) == ("1", "transcribe:rec-1:2")
    registry.current_job = None
    fields = heartbeat_fields(WorkerConfig(), registry, None, datetime(2026, 9, 25, 12, 0, 5, tzinfo=UTC))
    assert fields["busy"] == "0"
    assert "job_id" not in fields


def test_the_heartbeat_says_that_the_worker_obeys_a_hold(tmp_path: Path):
    registry = _registry(tmp_path)
    registry.on_hold = True
    assert heartbeat_fields(WorkerConfig(), registry, None, datetime.now(UTC))["hold"] == "1"
    registry.on_hold = False
    assert "hold" not in heartbeat_fields(WorkerConfig(), registry, None, datetime.now(UTC))


def test_without_nvml_leaves_out_the_gpu_and_the_environment_engine_wins():
    registry = EngineRegistry(WorkerConfig(), hf_token=lambda: None)
    fields = heartbeat_fields(WorkerConfig(engine="cpu", device="cpu"), registry, None, datetime.now(UTC))
    assert "gpu_name" not in fields
    assert (fields["engine"], fields["device"], fields["models"]) == ("cpu", "cpu", "[]")


def test_publishes_with_ttl_and_withdraws_on_shutdown(tmp_path: Path):
    redis = FakeRedis()
    registry = _registry(tmp_path)
    asyncio.run(publish(redis, WorkerConfig(), registry, FakeVram(GPU)))
    assert redis.hashes[HEALTH_KEY]["gpu_name"] == GPU["gpu_name"]
    assert redis.ttl[HEALTH_KEY] == HEALTH_TTL_SECONDS
    # A GPU that disappears (NVML failed) leaves no stale field behind.
    asyncio.run(publish(redis, WorkerConfig(), registry, FakeVram(None)))
    assert "gpu_name" not in redis.hashes[HEALTH_KEY]
    asyncio.run(withdraw(redis))
    assert HEALTH_KEY not in redis.hashes


def test_loop_survives_a_failure(tmp_path: Path):
    redis = FakeRedis()
    registry = _registry(tmp_path)

    # The third reading only happens after the second has published.
    third = threading.Event()

    class Flaky:
        calls = 0

        def snapshot(self) -> dict[str, Any] | None:
            Flaky.calls += 1
            if Flaky.calls == 1:
                msg = "NVML_ERROR_UNKNOWN"
                raise RuntimeError(msg)
            if Flaky.calls >= 3:
                third.set()
            return GPU

    async def go() -> None:
        task = asyncio.create_task(heartbeat_loop(redis, WorkerConfig(), registry, Flaky(), every=0.01))
        # Wait with a deadline, not a fixed time: each round goes through `asyncio.to_thread`, and on a
        # loaded runner 0.1 s was not enough for the second round to happen.
        await asyncio.to_thread(third.wait, 5)
        task.cancel()

    asyncio.run(go())
    assert Flaky.calls >= 2  # the first failed and the second published
    assert HEALTH_KEY in redis.hashes


def _opens(monkeypatch: pytest.MonkeyPatch, outcomes: list[OSError | None]) -> list[int]:
    """`os.open` follows `outcomes` in order (None opens); returns the descriptors closed."""
    closed: list[int] = []

    def fake_open(path: str, flags: int) -> int:
        assert (path, flags) == ("/dev/nvidiactl", os.O_RDWR)
        outcome = outcomes.pop(0)
        if outcome is not None:
            raise outcome
        return 99

    monkeypatch.setattr(health.os, "open", fake_open)
    monkeypatch.setattr(health.os, "close", closed.append)
    return closed


def test_device_probe_sees_a_device_the_cgroup_took_away(monkeypatch: pytest.MonkeyPatch):
    denied = PermissionError(errno.EPERM, "Operation not permitted")
    closed = _opens(monkeypatch, [None, None, denied])
    probe = GpuDeviceProbe()
    assert probe.lost() is False
    assert probe.lost() is True
    assert closed == [99, 99]  # every successful open is closed again


def test_device_probe_never_reports_lost_without_a_device_at_startup(monkeypatch: pytest.MonkeyPatch):
    # A CPU host has no node; a node that never opened is not a loss either.
    denied = PermissionError(errno.EPERM, "Operation not permitted")
    for first in (FileNotFoundError(errno.ENOENT, "No such file"), denied):
        _opens(monkeypatch, [first])
        assert GpuDeviceProbe().lost() is False


def test_device_probe_only_counts_permission_errors(monkeypatch: pytest.MonkeyPatch):
    _opens(monkeypatch, [None, OSError(errno.EBUSY, "Device or resource busy")])
    assert GpuDeviceProbe().lost() is False


class LostDevice:
    def __init__(self) -> None:
        self.checks = 0

    def lost(self) -> bool:
        self.checks += 1
        return True


def test_lost_device_while_idle_recycles_the_process(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    redis = FakeRedis()
    registry = _registry(tmp_path)
    terminated: list[bool] = []

    async def go() -> None:
        await asyncio.wait_for(
            heartbeat_loop(
                redis,
                WorkerConfig(),
                registry,
                FakeVram(GPU),
                every=0.01,
                device=LostDevice(),
                terminate=lambda: terminated.append(True),
            ),
            5,
        )

    asyncio.run(go())  # the loop returns on its own after terminating
    assert terminated == [True]
    assert HEALTH_KEY in redis.hashes  # the round still published before recycling
    assert "GPU device access lost" in caplog.text


def test_lost_device_waits_for_the_running_job_and_dictation(tmp_path: Path):
    redis = FakeRedis()
    registry = _registry(tmp_path)
    registry.current_job = "transcribe:rec-1:2"
    registry._dictating = 1
    device = LostDevice()
    terminated = threading.Event()
    rounds = threading.Event()

    class Counting:
        calls = 0

        def snapshot(self) -> dict[str, Any] | None:
            Counting.calls += 1
            if Counting.calls == 3:
                rounds.set()
            return GPU

    async def go() -> None:
        task = asyncio.create_task(
            heartbeat_loop(
                redis, WorkerConfig(), registry, Counting(), every=0.01, device=device, terminate=terminated.set
            )
        )
        await asyncio.to_thread(rounds.wait, 5)
        assert not terminated.is_set()
        assert device.checks == 0  # never probed while work runs
        registry.current_job = None
        await asyncio.sleep(0.05)
        assert not terminated.is_set()  # the dictation still holds it
        registry._dictating = 0
        await asyncio.wait_for(task, 5)

    asyncio.run(go())
    assert terminated.is_set()


class _ProbeRedis:
    def __init__(self, keys: set[str]) -> None:
        self.keys = keys

    async def exists(self, key: str) -> int:
        return int(key in self.keys)

    async def aclose(self) -> None:
        pass


def test_probe_exits_0_with_heartbeat_and_1_without(monkeypatch: pytest.MonkeyPatch):
    keys: set[str] = set()
    monkeypatch.setattr(health.Redis, "from_url", staticmethod(lambda _url: _ProbeRedis(keys)))
    assert health.main(["--probe"]) == 1
    keys.add(HEALTH_KEY)
    assert health.main(["--probe"]) == 0
    assert health.main(["--sonda"]) == 0  # the former flag name, still used by the compose file


def test_probe_exits_1_without_redis(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ECLUME_REDIS_URL", "redis://127.0.0.1:1/0")
    assert health.main(["--probe"]) == 1


def test_a_redis_that_is_down_never_holds_the_restart():
    class Down:
        async def set(self, *_args: Any, **_kwargs: Any) -> None:
            raise ConnectionError("redis down")

        async def delete(self, *_args: Any) -> None:
            raise ConnectionError("redis down")

    asyncio.run(mark_restarting(Down()))
    asyncio.run(clear_restarting(Down()))
