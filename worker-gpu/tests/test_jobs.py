"""The `transcribe` job with fake Redis, S3 and engine."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import signal
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from arq.worker import Retry
from jsonschema import Draft202012Validator, FormatChecker
from redis.exceptions import ConnectionError as RedisConnectionError

from eclume_engines import EngineError, EngineOptions, EngineResult, Segment, Turn, Word, logs
from eclume_worker import jobs
from eclume_worker.config import WorkerConfig
from eclume_worker.hold import HOLD_KEY, RETURNING_KEY, Hold
from eclume_worker.jobs import EngineRegistry, parse_revision, transcribe
from eclume_worker.preprocess import PreprocessError, PreprocessResult
from eclume_worker.progress import ProgressReporter

SCHEMA = json.loads((Path(__file__).parents[2] / "contracts" / "transcript.schema.json").read_text())
RECORDING = "01928f3a-1c00-7a00-8000-000000000401"


@dataclass
class FakePreprocess:
    """`preprocess` without ffmpeg: return the file itself (or one per channel) and record the request."""

    offset_ms: int = 0
    duration_ms: int | None = None
    time_map: list[tuple[int, int]] = field(default_factory=list)
    split: bool = False
    fallback: bool = False
    error: Exception | None = None
    calls: list[tuple[dict[str, Any] | None, str | None]] = field(default_factory=list)

    def __call__(self, src: Path, workdir: Path, config: dict[str, Any] | None, model: str | None) -> PreprocessResult:
        self.calls.append((config, model))
        if self.error is not None:
            raise self.error
        paths = [src]
        if self.split:
            copy = workdir / "channel-1.wav"
            copy.write_bytes(src.read_bytes())
            paths.append(copy)
        return PreprocessResult(
            paths=paths,
            full_paths=[] if self.fallback else [workdir / f"full.{n}.wav" for n in range(len(paths))],
            offset_ms=self.offset_ms,
            channels=2 if self.split else 1,
            split=self.split,
            fallback=self.fallback,
            steps=[{"step": "resample", "state": "done"}],
            ffmpeg_version="6.1",
            duration_ms=self.duration_ms,
            time_map=self.time_map,
            processed_ms=4000,
        )


@pytest.fixture(autouse=True)
def pre(monkeypatch: pytest.MonkeyPatch) -> FakePreprocess:
    fake = FakePreprocess()
    monkeypatch.setattr(jobs, "preprocess", fake)
    return fake


RENDITION = {
    "ms": 1200,
    "duration_ms": 15_000,
    "lufs": -16.1,
    "true_peak_db": -2.0,
    "bitrate_kbps": 32,
    "turns": 2,
    "gained_turns": 1,
    "max_gain_db": 6.5,
    "split": False,
    "highpass": "shared",
}


@dataclass
class FakeRender:
    """`listening.render` without ffmpeg: write a stand-in file and record the request."""

    error: Exception | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    def __call__(
        self, full_paths: list[Path], turns: list[Turn], pieces: Any, steps: Any, target: Path, **kw: Any
    ) -> dict:
        self.calls.append({"full_paths": full_paths, "turns": turns, "pieces": pieces, "target": target, **kw})
        if self.error is not None:
            raise self.error
        target.write_bytes(b"OggS-listening")
        return dict(RENDITION)


@pytest.fixture(autouse=True)
def renderer(monkeypatch: pytest.MonkeyPatch) -> FakeRender:
    fake = FakeRender()
    monkeypatch.setattr(jobs, "render", fake)
    return fake


class FakeRedis:
    def __init__(self) -> None:
        self.hashes: dict[str, dict] = {}
        self.history: list[tuple[str, int]] = []
        self.jobs: list[tuple[str, tuple, dict]] = []
        self.keys: set[str] = set()
        self.marked: list[tuple[str, str]] = []

    async def sadd(self, key: str, member: str) -> None:
        self.marked.append((key, member))

    async def pexpire(self, _key: str, _ms: int, *, gt: bool) -> None:
        assert gt

    async def exists(self, key: str) -> int:
        return int(key in self.keys)

    async def delete(self, key: str) -> None:
        self.hashes.pop(key, None)
        self.keys.discard(key)

    async def hset(self, key: str, mapping: dict) -> None:
        self.hashes.setdefault(key, {}).update(mapping)
        if "stage" in mapping:
            self.history.append((mapping["stage"], mapping["pct"]))

    async def hdel(self, key: str, field: str) -> int:
        return int(self.hashes.get(key, {}).pop(field, None) is not None)

    async def hgetall(self, key: str) -> dict:
        return dict(self.hashes.get(key, {}))

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.keys.add(key)

    async def expire(self, key: str, seconds: int) -> None:
        pass

    async def enqueue_job(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.jobs.append((name, args, kwargs))


class FakeStore:
    def __init__(self, *, fail_download: bool = False, fail_upload: bool = False, fail_file: bool = False) -> None:
        self.fail_download = fail_download
        self.fail_upload = fail_upload
        self.fail_file = fail_file
        self.saved: dict[str, dict] = {}
        self.files: dict[str, tuple[bytes, str]] = {}

    def download(self, key: str, dest: Path) -> None:
        if self.fail_download:
            msg = "NoSuchKey"
            raise RuntimeError(msg)
        dest.write_bytes(b"OggS-audio")

    def put_json(self, key: str, document: dict) -> None:
        if self.fail_upload:
            msg = "AccessDenied"
            raise RuntimeError(msg)
        self.saved[key] = document

    def put_file(self, key: str, path: Path, content_type: str) -> None:
        if self.fail_upload or self.fail_file:
            msg = "AccessDenied"
            raise RuntimeError(msg)
        self.files[key] = (path.read_bytes(), content_type)


class FakeEngine:
    def __init__(self, name: str, *, error: Exception | None = None, **kwargs: Any) -> None:
        self.name = name
        self.kwargs = kwargs
        self.error = error
        self.hf_token: str | None = None
        self.calls: list[tuple[Path, EngineOptions, str | None]] = []
        self.unloads = 0

    def transcribe(self, audio_path: Path, options: EngineOptions, progress: Any) -> EngineResult:
        self.calls.append((audio_path, options, self.hf_token))
        assert audio_path.read_bytes() == b"OggS-audio"
        if self.error is not None:
            raise self.error
        for stage in ("asr", "align", "diarize", "embed"):
            progress(stage, 50)
            progress(stage, 100)
        return EngineResult(
            engine=self.name,
            model="large-v3-turbo",
            compute_type="int8_float16",
            # With no requested language, the engine returns the detected one.
            language=options.language or "en",
            duration_s=10.0,
            segments=[
                Segment(0.0, 2.0, "Olá.", "SPEAKER_00", [Word("Olá.", 0.0, 1.0, 0.9)], 0.9),
                Segment(2.0, 4.0, "Oi.", "SPEAKER_01", [], 0.8),
            ],
            speaker_embeddings={"SPEAKER_00": [1.0, 0.0], "SPEAKER_01": [0.0, 1.0]},
            diarization_model="pyannote/speaker-diarization-community-1",
            embedding_model="pyannote/wespeaker-voxceleb-resnet34-LM",
            batch_size=16,
            # Only whisperx-local has a decoding mode to choose.
            decoding=options.decoding if self.name == "whisperx-local" else None,
            peak_vram_mb=2500,
            warnings=["example"],
            turns=[Turn(0.0, 2.0, "SPEAKER_00"), Turn(2.0, 4.0, "SPEAKER_01")],
        )

    def unload(self) -> None:
        self.unloads += 1


class Factory:
    def __init__(self, **engine_kwargs: Any) -> None:
        self.engine_kwargs = engine_kwargs
        self.created: list[FakeEngine] = []

    def __call__(self, name: str, **kwargs: Any) -> FakeEngine:
        engine = FakeEngine(name, **self.engine_kwargs, **kwargs)
        self.created.append(engine)
        return engine


def make_ctx(tmp_path: Path, *, store: FakeStore | None = None, factory: Factory | None = None, **cfg: Any) -> dict:
    config = WorkerConfig(work_dir=tmp_path / "work", **cfg)
    return {
        "redis": FakeRedis(),
        "config": config,
        "store": store or FakeStore(),
        "engines": EngineRegistry(config, factory=factory or Factory(), hf_token=lambda: "hf_x"),
        "job_id": f"transcribe:{RECORDING}:3",
    }


def run_job(ctx: dict, options: dict | None = None) -> dict:
    return asyncio.run(transcribe(ctx, RECORDING, f"orgs/o/users/u/{RECORDING}.ogg", options))


def test_success_writes_artifacts_and_enqueues_ingest(tmp_path: Path):
    factory = Factory()
    ctx = make_ctx(tmp_path, factory=factory)
    out = run_job(ctx, {"language": "pt-BR", "min_speakers": 2, "diarize": True, "embeddings": True})

    t_key = f"recordings/{RECORDING}/r3/transcript.raw.json"
    e_key = f"recordings/{RECORDING}/r3/speaker_embeddings.json"
    assert out["status"] == "done"
    transcript = ctx["store"].saved[t_key]
    Draft202012Validator(SCHEMA, format_checker=FormatChecker()).validate(transcript)
    assert transcript["language"] == "pt-BR"
    assert transcript["revision"] == 3
    assert transcript["content_hash"].startswith("sha256:")
    assert ctx["store"].saved[e_key]["speaker_embeddings"] == {"S1": [1.0, 0.0], "S2": [0.0, 1.0]}

    [engine] = factory.created
    [(_, options, token)] = engine.calls
    assert options.language == "pt"
    assert options.min_speakers == 2
    assert token == "hf_x"
    assert engine.name == "whisperx-local"
    assert engine.kwargs == {
        "device": "cuda",
        "batch_size": None,
        "keep_asr_resident": True,
        "resident_min_free_mb": 2500,
    }

    [(name, args, kwargs)] = ctx["redis"].jobs
    assert name == "ingest_transcript"
    assert kwargs == {"_job_id": f"ingest_transcript:{RECORDING}:3", "_queue_name": "eclume:default"}
    assert args[:3] == (RECORDING, t_key, e_key)
    info = args[3]
    assert info["engine"] == "whisperx-local"
    assert info["model"] == "large-v3-turbo"
    assert info["compute_type"] == "int8_float16"
    assert info["duration_ms"] == 10000
    assert info["peak_vram_mb"] == 2500
    assert info["warnings"] == ["example"]
    assert info["realtime_factor"] is not None
    assert info["started_at"] == ctx["redis"].hashes[f"eclume:progress:{RECORDING}"]["started_at"]
    assert info["started_at"].endswith("Z")
    # The listening rendition sits beside the revision's other artifacts.
    l_key = f"recordings/{RECORDING}/r3/listening.ogg"
    assert info["rendition"] == {"state": "done", "key": l_key, **RENDITION}
    assert ctx["store"].files == {l_key: (b"OggS-listening", "audio/ogg; codecs=opus")}

    history = ctx["redis"].history
    assert history[-1] == ("upload", 100)
    pcts = [p for _, p in history]
    assert pcts == sorted(pcts)
    stages = [s for s, _ in history]
    assert stages.index("download") < stages.index("asr") < stages.index("diarize") < stages.index("upload")
    assert not [entry for entry in (tmp_path / "work").iterdir() if entry.is_dir()]  # `.claim.lock` stays


def test_download_failure(tmp_path: Path):
    ctx = make_ctx(tmp_path, store=FakeStore(fail_download=True))
    out = run_job(ctx)
    assert out["error_code"] == "audio_download_failed"
    [(name, args, kwargs)] = ctx["redis"].jobs
    assert name == "transcription_failed"
    assert args[:2] == (RECORDING, "audio_download_failed")
    assert "NoSuchKey" in args[2]
    assert kwargs == {"_job_id": f"transcription_failed:{RECORDING}:3", "_queue_name": "eclume:default"}
    assert ctx["store"].saved == {}


@pytest.mark.parametrize("failure", [None, "download", "engine"])
def test_return_jobs_carry_the_revision(tmp_path: Path, failure: str | None):
    store = FakeStore(fail_download=failure == "download")
    factory = Factory(error=EngineError("out_of_memory", "VRAM") if failure == "engine" else None)
    ctx = make_ctx(tmp_path, store=store, factory=factory) | {"job_id": f"transcribe:{RECORDING}:7"}
    run_job(ctx)
    [(name, args, kwargs)] = ctx["redis"].jobs
    expected = "ingest_transcript" if failure is None else "transcription_failed"
    assert name == expected
    assert kwargs["_job_id"] == f"{expected}:{RECORDING}:7"
    assert len(args) == 4  # the contract's positionals do not change
    assert ctx["redis"].hashes[f"eclume:progress:{RECORDING}"]["revision"] == 7
    if failure is None:
        assert args[1:3] == (
            f"recordings/{RECORDING}/r7/transcript.raw.json",
            f"recordings/{RECORDING}/r7/speaker_embeddings.json",
        )
        assert set(ctx["store"].saved) == set(args[1:3])


class SpyStore(FakeStore):
    """Record, at each step of the job, what the heartbeat would publish."""

    def __init__(self, registry: list[EngineRegistry], seen: list[tuple[str, bool, str | None]], **kw: Any) -> None:
        super().__init__(**kw)
        self.registry = registry
        self.seen = seen

    def download(self, key: str, dest: Path) -> None:
        self.seen.append(("download", self.registry[0].busy, self.registry[0].current_job))
        super().download(key, dest)


@pytest.mark.parametrize("outcome", ["success", "download", "preprocess", "engine", "unexpected"])
def test_busy_from_the_start_to_the_end_of_the_job(
    tmp_path: Path, pre: FakePreprocess, monkeypatch: pytest.MonkeyPatch, outcome: str
):
    seen: list[tuple[str, bool, str | None]] = []
    holder: list[EngineRegistry] = []
    store = SpyStore(holder, seen, fail_download=outcome == "download")
    error = {"engine": EngineError("out_of_memory", "VRAM"), "unexpected": KeyError("x")}.get(outcome)
    ctx = make_ctx(tmp_path, store=store, factory=Factory(error=error))
    registry: EngineRegistry = ctx["engines"]
    holder.append(registry)
    if outcome == "preprocess":
        pre.error = PreprocessError("does not open")

    def spy_pre(*args: Any) -> PreprocessResult:
        seen.append(("preprocess", registry.busy, registry.current_job))
        return pre(*args)

    monkeypatch.setattr(jobs, "preprocess", spy_pre)
    redis = ctx["redis"]
    enqueue = redis.enqueue_job

    async def spy_enqueue(name: str, *args: Any, **kwargs: Any) -> None:
        seen.append((name, registry.busy, registry.current_job))
        await enqueue(name, *args, **kwargs)

    redis.enqueue_job = spy_enqueue
    run_job(ctx)

    job_id = f"transcribe:{RECORDING}:3"
    return_name = "ingest_transcript" if outcome == "success" else "transcription_failed"
    assert seen[0] == ("download", True, job_id)
    assert seen[-1] == (return_name, True, job_id)
    assert all(busy and current == job_id for _, busy, current in seen)
    if outcome != "download":
        assert ("preprocess", True, job_id) in seen
    assert (registry.busy, registry.current_job) == (False, None)


CANCEL = f"eclume:cancel:{RECORDING}:3"
# `transcription_cancelled` goes after the worker's last upload, so a recording deleted meanwhile loses what it left.
CANCELLED_MESSAGE = (
    "transcription_cancelled",
    (RECORDING,),
    {"_job_id": f"transcription_cancelled:{RECORDING}:3", "_queue_name": "eclume:default"},
)


def test_cancelled_before_starting_does_not_even_download(tmp_path: Path):
    store = SpyStore([], [])
    ctx = make_ctx(tmp_path, store=store)
    holder: list[EngineRegistry] = [ctx["engines"]]
    store.registry = holder
    ctx["redis"].keys.add(CANCEL)
    assert run_job(ctx) == {"status": "cancelled"}
    assert store.seen == []
    assert ctx["redis"].jobs == []
    assert ctx["engines"].busy is False


class SlowEngine(FakeEngine):
    """Long ASR: request cancellation on the first batch and keep calling the callback per batch."""

    def __init__(self, name: str, redis: FakeRedis, **kwargs: Any) -> None:
        super().__init__(name, **kwargs)
        self.redis = redis
        self.batches = 0

    def transcribe(self, audio_path: Path, options: EngineOptions, progress: Any) -> EngineResult:
        self.redis.keys.add(CANCEL)
        for batch in range(500):
            self.batches += 1
            progress("asr", batch / 5)
            time.sleep(0.01)
        return super().transcribe(audio_path, options, progress)


def test_cancelled_mid_asr_stops_and_tells_the_server_only_to_clean_up(tmp_path: Path):
    ctx = make_ctx(tmp_path) | {"cancel_poll_s": 0.01}
    engines: list[SlowEngine] = []

    def factory(name: str, **kwargs: Any) -> SlowEngine:
        engines.append(SlowEngine(name, ctx["redis"], **kwargs))
        return engines[0]

    ctx["engines"] = EngineRegistry(ctx["config"], factory=factory, hf_token=lambda: None)
    assert run_job(ctx) == {"status": "cancelled"}
    # It stopped on an ASR batch, far from the end, with no hash and no working directory; the only message
    # is the cleanup one (the database already holds the cancelled job).
    assert engines[0].batches < 500
    assert ctx["redis"].jobs == [CANCELLED_MESSAGE]
    assert f"eclume:progress:{RECORDING}" not in ctx["redis"].hashes
    assert ctx["store"].saved == {}
    assert not [entry for entry in (tmp_path / "work").iterdir() if entry.is_dir()]  # `.claim.lock` stays
    assert (ctx["engines"].busy, ctx["engines"].current_job) == (False, None)


def test_cancelled_after_the_uploads_tells_the_server_so_the_files_are_cleaned_if_the_recording_is_gone(
    tmp_path: Path, renderer: FakeRender
):
    # The cancellation lands while the listening copy renders: the transcript and the embeddings are already stored.
    renderer.error = jobs.JobCancelledError()
    ctx = make_ctx(tmp_path)
    assert run_job(ctx) == {"status": "cancelled"}
    assert len(ctx["store"].saved) == 2
    assert ctx["redis"].jobs == [CANCELLED_MESSAGE]
    assert f"eclume:progress:{RECORDING}" not in ctx["redis"].hashes


def test_a_failure_to_send_the_cancellation_message_does_not_change_the_outcome(tmp_path: Path, renderer: FakeRender):
    renderer.error = jobs.JobCancelledError()
    ctx = make_ctx(tmp_path)

    async def broken(*_args: Any, **_kwargs: Any) -> None:
        msg = "redis down"
        raise ConnectionError(msg)

    ctx["redis"].enqueue_job = broken
    assert run_job(ctx) == {"status": "cancelled"}


class TimeoutEngine(FakeEngine):
    """Long ASR that tells the test it started and records how the callback ended it."""

    def __init__(self, name: str, started: threading.Event, **kwargs: Any) -> None:
        super().__init__(name, **kwargs)
        self.started = started
        self.finished = threading.Event()
        self.stopped_by: BaseException | None = None

    def transcribe(self, audio_path: Path, options: EngineOptions, progress: Any) -> EngineResult:
        self.started.set()
        try:
            for batch in range(300):
                progress("asr", batch / 3)
                time.sleep(0.01)
        except BaseException as exc:
            self.stopped_by = exc
            raise
        finally:
            self.finished.set()
        return super().transcribe(audio_path, options, progress)


def test_job_timeout_stops_the_engine_thread_and_frees_the_lock(tmp_path: Path):
    ctx = make_ctx(tmp_path) | {"cancel_poll_s": 60}
    engines: list[TimeoutEngine] = []
    started = threading.Event()

    def factory(name: str, **kwargs: Any) -> TimeoutEngine:
        engines.append(TimeoutEngine(name, started, **kwargs))
        return engines[0]

    registry = EngineRegistry(ctx["config"], factory=factory, hf_token=lambda: None)
    ctx["engines"] = registry

    async def scenario() -> None:
        job = asyncio.ensure_future(transcribe(ctx, RECORDING, f"orgs/o/users/u/{RECORDING}.ogg", None))
        assert await asyncio.to_thread(started.wait, 5)
        # arq's `job_timeout` cancels the coroutine; the cancellation key was never written.
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert await asyncio.to_thread(engines[0].finished.wait, 5)

    asyncio.run(scenario())
    # The stop sends no message of its own: this one tells the server to clean up if the recording is gone.
    assert ctx["redis"].jobs == [CANCELLED_MESSAGE]
    # The engine thread stopped on the next batch through the progress callback, far from the end.
    assert isinstance(engines[0].stopped_by, jobs.JobCancelledError)
    assert registry._lock.acquire(blocking=False)
    registry._lock.release()
    assert (registry.busy, registry.current_job) == (False, None)


def test_a_stop_during_the_uploads_tells_the_server_and_still_stops(tmp_path: Path, renderer: FakeRender):
    """`deploy.sh --interrupt-gpu` or the job timeout cancels the coroutine after the transcript was uploaded."""
    renderer.error = asyncio.CancelledError()
    ctx = make_ctx(tmp_path)
    with pytest.raises(asyncio.CancelledError):
        run_job(ctx)
    assert len(ctx["store"].saved) == 2
    assert ctx["redis"].jobs == [CANCELLED_MESSAGE]


class BlockingStore(FakeStore):
    """The upload of `blocked` (`put_json` or `put_file`) keeps its thread busy until `release` is set."""

    def __init__(self, blocked: str) -> None:
        super().__init__()
        self.blocked = blocked
        self.started = threading.Event()
        self.release = threading.Event()

    def _wait(self) -> None:
        self.started.set()
        assert self.release.wait(10)

    def put_json(self, key: str, document: dict) -> None:
        if self.blocked == "put_json":
            self._wait()
        super().put_json(key, document)

    def put_file(self, key: str, path: Path, content_type: str) -> None:
        if self.blocked == "put_file":
            self._wait()
        super().put_file(key, path, content_type)


@pytest.mark.parametrize("blocked", ["put_json", "put_file"])
def test_the_message_of_a_stop_waits_for_the_upload_thread_still_running(tmp_path: Path, blocked: str):
    """Cancelling the coroutine leaves the thread uploading: a message sent now would reach the server before the file."""
    store = BlockingStore(blocked)
    ctx = make_ctx(tmp_path, store=store)
    seen: dict[str, Any] = {}

    async def scenario() -> None:
        job = asyncio.ensure_future(transcribe(ctx, RECORDING, f"orgs/o/users/u/{RECORDING}.ogg", None))
        assert await asyncio.to_thread(store.started.wait, 5)
        job.cancel()
        await asyncio.sleep(0.3)
        seen["jobs_while_uploading"] = list(ctx["redis"].jobs)
        seen["done_while_uploading"] = job.done()
        store.release.set()
        with pytest.raises(asyncio.CancelledError):
            await job
        seen["upload_ended"] = True

    asyncio.run(scenario())
    assert seen["jobs_while_uploading"] == []
    assert seen["done_while_uploading"] is False
    assert ctx["redis"].jobs == [CANCELLED_MESSAGE]
    assert len(store.saved) == (1 if blocked == "put_json" else 2)  # the blocked upload still landed


def test_a_running_job_is_noted_in_redis_until_its_last_message(tmp_path: Path):
    store = BlockingStore("put_json")
    store.release.set()
    ctx = make_ctx(tmp_path, store=store)
    seen: list[dict] = []
    original = store.put_json

    def spy(key: str, document: dict) -> None:
        seen.append(dict(ctx["redis"].hashes.get("eclume:gpu:running", {})))
        original(key, document)

    store.put_json = spy
    assert run_job(ctx)["status"] == "done"
    assert list(seen[0]) == [f"{RECORDING}:3"]
    assert ctx["redis"].hashes["eclume:gpu:running"] == {}


def test_a_stop_clears_the_running_note_after_the_message(tmp_path: Path, renderer: FakeRender):
    renderer.error = asyncio.CancelledError()
    ctx = make_ctx(tmp_path)
    with pytest.raises(asyncio.CancelledError):
        run_job(ctx)
    assert ctx["redis"].hashes["eclume:gpu:running"] == {}


def test_a_failure_to_send_the_message_of_a_stop_does_not_hide_the_stop(tmp_path: Path, renderer: FakeRender):
    renderer.error = asyncio.CancelledError()
    ctx = make_ctx(tmp_path)

    async def broken(*_args: Any, **_kwargs: Any) -> None:
        msg = "redis down"
        raise ConnectionError(msg)

    ctx["redis"].enqueue_job = broken
    with pytest.raises(asyncio.CancelledError):
        run_job(ctx)


class HeldEngine(FakeEngine):
    """Long ASR during which a game opens: on the first batch, what the hold loop does to the job."""

    def __init__(
        self, name: str, hold: Hold, redis: FakeRedis, *, cancelled: bool, wrapped: bool, **kwargs: Any
    ) -> None:
        super().__init__(name, **kwargs)
        self.wrapped = wrapped
        self.hold = hold
        self.redis = redis
        self.cancelled = cancelled
        self.batches = 0

    def transcribe(self, audio_path: Path, options: EngineOptions, progress: Any) -> EngineResult:
        if self.cancelled:
            self.redis.keys.add(CANCEL)
        self.hold.job.held = True
        self.hold.job.stop.set()
        for batch in range(500):
            self.batches += 1
            try:
                progress("asr", batch / 5)
            except jobs.JobCancelledError as exc:
                if self.wrapped:
                    msg = "engine"
                    raise EngineError(msg, "interrupted") from exc
                raise
        return super().transcribe(audio_path, options, progress)


class GameThenOom(FakeEngine):
    """A game opens during the ASR and takes the VRAM."""

    SAID = "no memory for the segment 'the patient said'"

    def __init__(self, name: str, redis: FakeRedis) -> None:
        super().__init__(name, error=EngineError("out_of_memory", self.SAID))
        self.error.__cause__ = RuntimeError(self.SAID)
        self.redis = redis

    def transcribe(self, audio_path: Path, options: EngineOptions, progress: Any) -> EngineResult:
        self.redis.keys.add(HOLD_KEY)
        return super().transcribe(audio_path, options, progress)


@pytest.fixture
def given_back(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, int]]:
    """The jobs given back to the queue; the transaction itself is in `test_hold.py`."""
    calls: list[tuple[str, str, int]] = []

    async def give_back(_redis: FakeRedis, job_id: str, recording_id: str, revision: int) -> None:
        calls.append((job_id, recording_id, revision))

    monkeypatch.setattr(jobs, "give_back", give_back)
    return calls


def held_ctx(tmp_path: Path, *, cancelled: bool = False, wrapped: bool = False) -> tuple[dict, list[HeldEngine]]:
    ctx = make_ctx(tmp_path) | {"cancel_poll_s": 60}
    ctx["hold"] = Hold(ctx["redis"])
    engines: list[HeldEngine] = []

    def factory(name: str, **kwargs: Any) -> HeldEngine:
        engines.append(HeldEngine(name, ctx["hold"], ctx["redis"], cancelled=cancelled, wrapped=wrapped, **kwargs))
        return engines[0]

    ctx["engines"] = EngineRegistry(ctx["config"], factory=factory, hf_token=lambda: None)
    return ctx, engines


def test_a_game_gives_the_job_back_to_the_queue_and_tells_the_server_nothing(tmp_path: Path, given_back: list):
    ctx, engines = held_ctx(tmp_path)
    with pytest.raises(Retry) as retry:
        run_job(ctx)
    # No delay: the score in the queue, and with it the place, stays the one of the enqueueing.
    assert retry.value.defer_score is None
    assert engines[0].batches == 1
    assert given_back == [(f"transcribe:{RECORDING}:3", RECORDING, 3)]
    # Neither failed nor cancelled.
    assert ctx["redis"].jobs == []
    assert not [entry for entry in (tmp_path / "work").iterdir() if entry.is_dir()]
    assert (ctx["engines"].busy, ctx["hold"].job) == (False, None)


def test_the_cancellation_of_the_owner_wins_over_the_game(tmp_path: Path, given_back: list):
    ctx, _ = held_ctx(tmp_path, cancelled=True)
    unmarked: list[tuple[str, str]] = []

    async def srem(key: str, member: str) -> None:
        unmarked.append((key, member))

    ctx["redis"].srem = srem
    assert run_job(ctx) == {"status": "cancelled"}
    assert given_back == []
    assert unmarked == [(RETURNING_KEY, f"transcribe:{RECORDING}:3")]
    assert ctx["redis"].jobs == [CANCELLED_MESSAGE]


def test_a_failure_while_a_game_runs_goes_back_to_the_queue(tmp_path: Path, given_back: list):
    """The game takes the VRAM before the worker sees the hold: the job did nothing wrong."""
    ctx = make_ctx(tmp_path)
    ctx["hold"] = Hold(ctx["redis"])
    ctx["engines"] = EngineRegistry(
        ctx["config"], factory=lambda name, **_kw: GameThenOom(name, ctx["redis"]), hf_token=lambda: None
    )
    with pytest.raises(Retry):
        run_job(ctx)
    assert given_back == [(f"transcribe:{RECORDING}:3", RECORDING, 3)]
    assert ctx["redis"].jobs == []


def test_a_failure_that_goes_back_to_the_queue_says_what_it_was_and_not_what_was_said(
    tmp_path: Path, given_back: list, caplog: pytest.LogCaptureFixture
):
    ctx = make_ctx(tmp_path)
    ctx["hold"] = Hold(ctx["redis"])
    ctx["engines"] = EngineRegistry(
        ctx["config"], factory=lambda name, **_kw: GameThenOom(name, ctx["redis"]), hf_token=lambda: None
    )
    with caplog.at_level("INFO"), pytest.raises(Retry):
        run_job(ctx)
    assert len(given_back) == 1
    [failure] = [record for record in caplog.records if record.levelname == "WARNING"]
    message = failure.getMessage()
    assert RECORDING in message
    assert "failed at asr" in message
    assert "JobFailedError(out_of_memory) from EngineError(out_of_memory) from RuntimeError" in message
    # The message of an exception may quote the recording or a path of it.
    assert GameThenOom.SAID not in caplog.text
    assert failure.exc_info is None


@pytest.mark.parametrize("call", ["the look at the hold", "the return to the queue", "the note of the running job"])
def test_a_redis_that_fails_while_the_job_is_failing_does_not_bring_its_message_to_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, call: str
):
    """An error logged while another one is handled takes that one along, message included."""
    ctx = make_ctx(tmp_path)
    ctx["hold"] = hold = Hold(ctx["redis"])
    ctx["engines"] = EngineRegistry(
        ctx["config"], factory=lambda name, **_kw: GameThenOom(name, ctx["redis"]), hf_token=lambda: None
    )
    monkeypatch.setattr(jobs, "RETURN_RETRY_S", 0)
    failures = [RedisConnectionError("redis is restarting")]
    exists, hdel = ctx["redis"].exists, ctx["redis"].hdel

    async def give_back(*_args: Any) -> None:
        if call == "the return to the queue" and failures:
            raise failures.pop()

    async def failing_exists(key: str) -> int:
        # The one before the job began went well; the hold loop had seen the game since.
        if call == "the look at the hold" and HOLD_KEY in ctx["redis"].keys and key == HOLD_KEY and failures:
            hold.active = True
            raise failures.pop()
        return await exists(key)

    async def failing_hdel(key: str, field: str) -> int:
        if call == "the note of the running job" and failures:
            raise failures.pop()
        return await hdel(key, field)

    monkeypatch.setattr(jobs, "give_back", give_back)
    ctx["redis"].exists, ctx["redis"].hdel = failing_exists, failing_hdel
    with caplog.at_level("INFO"), pytest.raises(Retry):
        run_job(ctx)
    assert failures == []
    assert "ConnectionError" in caplog.text
    assert GameThenOom.SAID not in caplog.text


@pytest.mark.parametrize("loop", ["its own cause", "two that cause each other"])
def test_a_failure_whose_causes_go_round_is_told_once(loop: str, caplog: pytest.LogCaptureFixture):
    """Followed to the end, it would hang the worker and fill its memory."""
    failure = RuntimeError("first")
    failure.__cause__ = failure
    kinds = "RuntimeError"
    if loop != "its own cause":
        failure.__cause__ = other = ValueError("second")
        other.__cause__ = failure
        kinds = "RuntimeError from ValueError"

    def too_long(*_args: Any) -> None:
        pytest.fail("the causes were followed for ever")

    before = signal.signal(signal.SIGALRM, too_long)
    signal.setitimer(signal.ITIMER_REAL, 0.2)
    try:
        jobs._note_failure(ProgressReporter(None, RECORDING, 1), failure)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)
    assert caplog.messages == [f"recording {RECORDING}: failed at None during a game: {kinds}"]


@pytest.mark.parametrize("wrapped", [False, True])
def test_a_job_stopped_for_a_game_did_not_fail(
    tmp_path: Path, given_back: list, caplog: pytest.LogCaptureFixture, *, wrapped: bool
):
    ctx, engines = held_ctx(tmp_path, wrapped=wrapped)
    with caplog.at_level("INFO"), pytest.raises(Retry):
        run_job(ctx)
    assert (len(given_back), engines[0].batches) == (1, 1)
    assert "back in the queue at asr" in caplog.text
    assert not [record for record in caplog.records if record.levelname != "INFO"]


def test_a_job_picked_in_the_instant_a_game_opens_does_nothing(
    tmp_path: Path, given_back: list, caplog: pytest.LogCaptureFixture
):
    """The pick goes by what the worker last read of the lease: the job reads it again before it starts."""
    ctx = make_ctx(tmp_path)
    ctx["hold"] = Hold(ctx["redis"])
    ctx["redis"].keys.add(HOLD_KEY)
    downloads: list[str] = []
    ctx["store"].download = lambda key, _dest: downloads.append(key)
    with caplog.at_level("INFO"), pytest.raises(Retry):
        run_job(ctx)
    assert "back in the queue at the start" in caplog.text
    assert downloads == []
    # Marked before anything else: a kill from here on leaves it to the next process.
    assert ctx["redis"].marked == [(RETURNING_KEY, f"transcribe:{RECORDING}:3")]
    assert given_back == [(f"transcribe:{RECORDING}:3", RECORDING, 3)]
    assert ctx["redis"].jobs == []


def test_a_job_picked_in_the_instant_a_game_opens_and_cancelled_ends(tmp_path: Path, given_back: list):
    ctx = make_ctx(tmp_path)
    ctx["hold"] = Hold(ctx["redis"])
    ctx["redis"].keys |= {HOLD_KEY, CANCEL}
    assert run_job(ctx) == {"status": "cancelled"}
    assert given_back == []


def test_the_return_waits_for_a_redis_that_is_restarting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ctx, _ = held_ctx(tmp_path)
    monkeypatch.setattr(jobs, "RETURN_RETRY_S", 0)
    outcomes = [RedisConnectionError(), RedisConnectionError(), None]

    async def give_back(*_args: Any) -> None:
        if (outcome := outcomes.pop(0)) is not None:
            raise outcome

    monkeypatch.setattr(jobs, "give_back", give_back)
    with pytest.raises(Retry):
        run_job(ctx)
    assert outcomes == []


def test_a_job_past_its_last_checkpoint_hands_its_result_over(tmp_path: Path):
    ctx = make_ctx(tmp_path)
    ctx["hold"] = hold = Hold(ctx["redis"])
    seen: list[tuple[int, bool]] = []
    hset = ctx["redis"].hset

    async def spy(key: str, mapping: dict) -> None:
        if hold.job is not None and "pct" in mapping:
            seen.append((mapping["pct"], hold.job.closing))
        await hset(key, mapping)

    ctx["redis"].hset = spy
    assert run_job(ctx)["status"] == "done"
    assert [pct for pct, closing in seen if closing] == [100]


def test_engine_failure_carries_the_code(tmp_path: Path):
    ctx = make_ctx(tmp_path, factory=Factory(error=EngineError("out_of_memory", "VRAM insuficiente")))
    run_job(ctx)
    [(name, args, _)] = ctx["redis"].jobs
    assert (name, args) == ("transcription_failed", (RECORDING, "out_of_memory", "VRAM insuficiente", "asr"))


def test_unexpected_error_becomes_internal_error(tmp_path: Path):
    ctx = make_ctx(tmp_path, factory=Factory(error=KeyError("x")))
    out = run_job(ctx)
    assert out["error_code"] == "internal_error"
    assert ctx["redis"].jobs[0][0] == "transcription_failed"


def test_upload_failure(tmp_path: Path, renderer: FakeRender):
    ctx = make_ctx(tmp_path, store=FakeStore(fail_upload=True))
    assert run_job(ctx)["error_code"] == "upload_failed"
    # The transcript failed first: no rendition is rendered or stored.
    assert renderer.calls == []
    assert ctx["store"].files == {}


def test_the_rendition_starts_from_the_whole_processed_audio_and_the_turns(
    tmp_path: Path, pre: FakePreprocess, renderer: FakeRender
):
    pre.offset_ms = 2000
    pre.time_map = [(0, 2000), (3000, 20_000)]
    pre.duration_ms = 30_000
    run_job(make_ctx(tmp_path), {})
    [call] = renderer.calls
    assert [path.name for path in call["full_paths"]] == ["full.0.wav"]
    assert call["turns"] == [Turn(0.0, 2.0, "SPEAKER_00"), Turn(2.0, 4.0, "SPEAKER_01")]
    assert call["pieces"] == [(0, 2000), (3000, 20_000)]
    assert call["duration_ms"] == 30_000
    assert call["target"].name == "listening.ogg"


@pytest.mark.parametrize("store", [FakeStore(), FakeStore(fail_file=True)], ids=["render", "upload"])
def test_a_rendition_failure_is_a_warning_and_the_job_completes(tmp_path: Path, renderer: FakeRender, store: FakeStore):
    if not store.fail_file:
        renderer.error = RuntimeError("ffmpeg exploded")
    ctx = make_ctx(tmp_path, store=store)
    assert run_job(ctx)["status"] == "done"
    [(name, args, _)] = ctx["redis"].jobs
    assert name == "ingest_transcript"
    info = args[3]
    assert info["rendition"]["state"] == "failed"
    assert info["rendition"]["error"].startswith("RuntimeError: ")
    assert "key" not in info["rendition"]
    assert info["warnings"][-1] == "rendition_failed"
    assert ctx["store"].files == {}


def test_without_denoise_the_rendition_is_skipped(tmp_path: Path, pre: FakePreprocess, renderer: FakeRender):
    pre.fallback = True
    ctx = make_ctx(tmp_path)
    assert run_job(ctx)["status"] == "done"
    info = ctx["redis"].jobs[0][1][3]
    assert info["rendition"] == {"state": "skipped", "reason": "preprocess_fallback"}
    assert renderer.calls == []
    assert "rendition_failed" not in info["warnings"]


def test_engine_forced_by_the_environment_wins_over_options(tmp_path: Path):
    factory = Factory()
    ctx = make_ctx(tmp_path, factory=factory, engine="cpu")
    run_job(
        ctx, {"engine": "whisperx-local", "model": "large-v3-turbo", "compute_type": "int8_float16", "batch_size": 4}
    )
    assert factory.created[0].name == "cpu"
    assert factory.created[0].kwargs == {}
    # The admin's model configuration belongs to whisperx-local: the forced engine uses its own defaults.
    [(_, options, _token)] = factory.created[0].calls
    assert (options.model, options.compute_type, options.batch_size) == (None, None, None)


def test_options_pick_the_engine_without_an_environment(tmp_path: Path):
    factory = Factory()
    ctx = make_ctx(tmp_path, factory=factory, remote_base_url="http://speaches:8000", remote_model="m")
    run_job(ctx, {"engine": "openai-compatible"})
    assert factory.created[0].kwargs == {"base_url": "http://speaches:8000", "api_key": None, "default_model": "m"}


def test_remote_without_a_url_fails(tmp_path: Path):
    ctx = make_ctx(tmp_path)
    assert run_job(ctx, {"engine": "openai-compatible"})["error_code"] == "internal_error"


def test_unknown_engine_fails(tmp_path: Path):
    config = WorkerConfig(work_dir=tmp_path / "work")
    ctx = make_ctx(tmp_path)
    ctx["engines"] = EngineRegistry(config, hf_token=lambda: None)
    out = run_job(ctx, {"engine": "does-not-exist"})
    assert out["error_code"] == "internal_error"
    assert "desconhecida" in out["message"]


def test_idle_unload(tmp_path: Path):
    now = [0.0]
    factory = Factory()
    registry = EngineRegistry(WorkerConfig(), factory=factory, hf_token=lambda: None, clock=lambda: now[0])
    assert registry.unload_if_idle(300) is False  # nada carregado
    audio = tmp_path / "a.ogg"
    audio.write_bytes(b"OggS-audio")
    registry.run("cpu", audio, EngineOptions(), lambda _s, _p: None)
    now[0] = 100.0
    assert registry.unload_if_idle(300) is False
    now[0] = 400.0
    assert registry.unload_if_idle(300) is True
    assert factory.created[0].unloads == 1


def test_idle_unload_only_once_per_use(tmp_path: Path):
    # The idle loop comes back every 30 s: once unloaded, the engine is not unloaded (nor logged) again.
    now = [0.0]
    factory = Factory()
    registry = EngineRegistry(WorkerConfig(), factory=factory, hf_token=lambda: None, clock=lambda: now[0])
    audio = tmp_path / "a.ogg"
    audio.write_bytes(b"OggS-audio")
    registry.run("cpu", audio, EngineOptions(), lambda _s, _p: None)
    now[0] = 400.0
    assert registry.unload_if_idle(300) is True
    for step in (430.0, 460.0, 10_000.0):
        now[0] = step
        assert registry.unload_if_idle(300) is False
    assert factory.created[0].unloads == 1
    # A new use rearms the unload.
    registry.run("cpu", audio, EngineOptions(), lambda _s, _p: None)
    now[0] = 10_400.0
    assert registry.unload_if_idle(300) is True
    assert factory.created[0].unloads == 2


def test_switching_engine_unloads_the_previous_one(tmp_path: Path):
    factory = Factory()
    registry = EngineRegistry(WorkerConfig(), factory=factory, hf_token=lambda: None)
    audio = tmp_path / "a.ogg"
    audio.write_bytes(b"OggS-audio")
    registry.run("cpu", audio, EngineOptions(), lambda _s, _p: None)
    registry.run("whisperx-local", audio, EngineOptions(), lambda _s, _p: None)
    assert factory.created[0].unloads == 1
    assert len(factory.created) == 2


@pytest.mark.parametrize(
    ("job_id", "revision"),
    [(f"transcribe:{RECORDING}:3", 3), (f"transcribe:{RECORDING}:x", 1), (None, 1), ("abc", 1), ("t:r:0", 1)],
)
def test_revision_from_the_job_id(job_id: str | None, revision: int):
    assert parse_revision(job_id) == revision


def _encrypted(text: str, secret_key: str) -> str:
    """The token as the server writes it (same format as eclume_server.crypto)."""
    import base64  # noqa: PLC0415
    import os  # noqa: PLC0415

    from cryptography.hazmat.primitives import hashes  # noqa: PLC0415
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: PLC0415
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF  # noqa: PLC0415

    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"eclume-secrets-v1").derive(secret_key.encode())
    nonce = os.urandom(12)
    return "v1:" + base64.b64encode(nonce + AESGCM(key).encrypt(nonce, text.encode(), None)).decode()


def test_organization_token_wins_over_the_environment_one(tmp_path: Path):
    factory = Factory()
    ctx = make_ctx(tmp_path, factory=factory, secret_key="server-secret")
    run_job(ctx, {"hf_token_encrypted": _encrypted("hf_of_the_organization", "server-secret")})
    [(_, _, token)] = factory.created[0].calls
    assert token == "hf_of_the_organization"
    info = ctx["redis"].jobs[0][1][3]
    assert "hf_token_undecryptable" not in info["warnings"]

    # The next job, without the secret, goes back to the environment token.
    run_job(ctx, {})
    assert factory.created[0].calls[-1][2] == "hf_x"


@pytest.mark.parametrize("cfg", [{"secret_key": "other-key"}, {}])
def test_token_that_does_not_open_falls_back_to_the_environment_one_with_a_warning(tmp_path: Path, cfg: dict[str, str]):
    factory = Factory()
    ctx = make_ctx(tmp_path, factory=factory, **cfg)
    out = run_job(ctx, {"hf_token_encrypted": _encrypted("hf_of_the_organization", "server-secret")})
    assert out["status"] == "done"
    [(_, _, token)] = factory.created[0].calls
    assert token == "hf_x"
    assert ctx["redis"].jobs[0][1][3]["warnings"] == ["hf_token_undecryptable", "example"]


def test_options_endpoint_wins_over_the_environment_one(tmp_path: Path):
    factory = Factory()
    ctx = make_ctx(tmp_path, factory=factory, remote_base_url="http://speaches:8000")
    run_job(ctx, {"engine": "openai-compatible", "endpoint_url": "http://other:9000/v1"})
    run_job(ctx, {"engine": "openai-compatible", "endpoint_url": "http://other:9000/v1"})
    assert [e.kwargs["base_url"] for e in factory.created] == ["http://other:9000/v1"]
    run_job(ctx, {"engine": "openai-compatible"})
    assert [e.kwargs["base_url"] for e in factory.created] == ["http://other:9000/v1", "http://speaches:8000"]


def test_admin_options_reach_the_engine(tmp_path: Path):
    factory = Factory()
    ctx = make_ctx(tmp_path, factory=factory)
    run_job(ctx, {"batch_size": 2, "fallback_model": "small", "diarization_model": "pyannote/x"})
    [(_, options, _)] = factory.created[0].calls
    assert (options.batch_size, options.fallback_model, options.diarization_model) == (2, "small", "pyannote/x")


@pytest.mark.parametrize(
    ("options", "expected"),
    [({"decoding": "sequential"}, "sequential"), ({"decoding": "batched"}, "batched"), ({}, "batched")],
    ids=["sequential", "batched", "old-job"],
)
def test_admin_decoding_reaches_the_engine_and_engine_info(tmp_path: Path, options: dict, expected: str):
    factory = Factory()
    ctx = make_ctx(tmp_path, factory=factory)
    run_job(ctx, options)
    [(_, engine_options, _)] = factory.created[0].calls
    assert engine_options.decoding == expected
    [(_, args, _)] = ctx["redis"].jobs
    assert args[3]["decoding"] == expected


def test_engine_info_records_the_vocabulary_as_a_count_and_a_hash(tmp_path: Path):
    # Invented terms: the record holds their count and hash, never the terms themselves.
    terms = ["Zorvanta", "Quelmira Tusk", "Ébrinor"]
    factory = Factory()
    ctx = make_ctx(tmp_path, factory=factory)
    run_job(ctx, {"vocabulary": terms})
    [(_, engine_options, _)] = factory.created[0].calls
    assert engine_options.vocabulary == tuple(terms)
    [(_, args, _)] = ctx["redis"].jobs
    expected = hashlib.sha256("\n".join(terms).encode("utf-8")).hexdigest()
    assert args[3]["vocabulary"] == {"terms": 3, "sha256": expected}
    assert not any(term in json.dumps(args[3], ensure_ascii=False) for term in terms)


@pytest.mark.parametrize("options", [{}, {"vocabulary": []}], ids=["absent", "empty"])
def test_engine_info_vocabulary_is_null_without_a_vocabulary(tmp_path: Path, options: dict):
    ctx = make_ctx(tmp_path)
    run_job(ctx, options)
    [(_, args, _)] = ctx["redis"].jobs
    assert args[3]["vocabulary"] is None


def test_forced_engine_keeps_decoding_and_records_null(tmp_path: Path):
    factory = Factory()
    ctx = make_ctx(tmp_path, factory=factory, engine="cpu")
    run_job(ctx, {"engine": "whisperx-local", "decoding": "sequential"})
    [(_, engine_options, _)] = factory.created[0].calls
    assert engine_options.decoding == "sequential"
    [(_, args, _)] = ctx["redis"].jobs
    assert args[3]["decoding"] is None


def test_automatic_language_reaches_the_engine_as_null_and_comes_out_detected(tmp_path: Path):
    factory = Factory()
    ctx = make_ctx(tmp_path, factory=factory)
    run_job(ctx, {"language": None, "diarize": False, "embeddings": False})
    [engine] = factory.created
    [(_, options, _)] = engine.calls
    assert options.language is None
    transcript = ctx["store"].saved[f"recordings/{RECORDING}/r3/transcript.raw.json"]
    assert transcript["language"] == "en"


def test_preprocesses_before_the_asr_and_gives_back_the_offset(tmp_path: Path, pre: FakePreprocess):
    pre.offset_ms = 2000
    # The original is 15 s: 2 s trimmed from the start, 10 s processed and 3 s trimmed from the end.
    pre.duration_ms = 15_000
    ctx = make_ctx(tmp_path, rnnoise_model="/opt/cb.rnnn")
    options = {"preprocess": {"denoise": {"enabled": True, "method": "rnnoise", "strength": 0.6}}}
    run_job(ctx, options)
    assert pre.calls == [(options["preprocess"], "/opt/cb.rnnn")]
    transcript = ctx["store"].saved[f"recordings/{RECORDING}/r3/transcript.raw.json"]
    # The times go back to the original audio: speech at 0 s in the processed audio is at 2 s in the original.
    assert [(s["start_ms"], s["end_ms"]) for s in transcript["segments"]] == [(2000, 4000), (4000, 6000)]
    assert transcript["segments"][0]["words"][0]["start_ms"] == 2000
    assert transcript["duration_ms"] == 15_000
    [(_, args, _)] = ctx["redis"].jobs
    info = args[3]
    assert info["preprocess"]["offset_ms"] == 2000
    assert info["preprocess"]["ffmpeg_version"] == "6.1"
    stages = [stage for stage, _ in ctx["redis"].history]
    assert stages.index("preprocess") < stages.index("asr")


def test_maps_the_times_through_the_compaction_cuts(tmp_path: Path, pre: FakePreprocess):
    # 2 s trimmed, then 15 s of silence cut after 3 s of processed audio.
    pre.offset_ms = 2000
    pre.time_map = [(0, 2000), (3000, 20_000)]
    pre.duration_ms = 30_000
    ctx = make_ctx(tmp_path)
    run_job(ctx, {})
    transcript = ctx["store"].saved[f"recordings/{RECORDING}/r3/transcript.raw.json"]
    assert [(s["start_ms"], s["end_ms"]) for s in transcript["segments"]] == [(2000, 4000), (4000, 21_000)]
    assert transcript["duration_ms"] == 30_000
    [(_, args, _)] = ctx["redis"].jobs
    assert args[3]["preprocess"]["processed_ms"] == 4000


def test_separated_channels_run_the_asr_per_channel(tmp_path: Path, pre: FakePreprocess, renderer: FakeRender):
    pre.split = True
    factory = Factory()
    ctx = make_ctx(tmp_path, factory=factory)
    run_job(ctx, {"diarize": True, "embeddings": True, "min_speakers": 2})
    [engine] = factory.created
    assert [(opts.min_speakers, opts.max_speakers) for _, opts, _ in engine.calls] == [(1, 1), (1, 1)]
    transcript = ctx["store"].saved[f"recordings/{RECORDING}/r3/transcript.raw.json"]
    # One speaker per channel, speech merged by start.
    assert [s["speaker_id"] for s in transcript["segments"]] == ["S1", "S2", "S1", "S2"]
    embeddings = ctx["store"].saved[f"recordings/{RECORDING}/r3/speaker_embeddings.json"]
    assert sorted(embeddings["speaker_embeddings"]) == ["S1", "S2"]
    # Both whole channels reach the rendition, which mixes them with no per-turn gain.
    [call] = renderer.calls
    assert [path.name for path in call["full_paths"]] == ["full.0.wav", "full.1.wav"]
    assert call["turns"] == []


def test_audio_that_does_not_open_fails_in_preprocessing(tmp_path: Path, pre: FakePreprocess):
    pre.error = PreprocessError("the audio does not open")
    ctx = make_ctx(tmp_path)
    assert run_job(ctx)["error_code"] == "audio_decode_failed"
    [(name, args, _)] = ctx["redis"].jobs
    assert (name, args[1], args[3]) == ("transcription_failed", "audio_decode_failed", "preprocess")


def test_job_log_carries_job_id_recording_and_revision(tmp_path: Path):
    stream = io.StringIO()
    logs.configure_logs(stream=stream)
    ctx = make_ctx(tmp_path, store=SpyStore([], []))
    ctx["redis"].keys.add(CANCEL)
    assert run_job(ctx) == {"status": "cancelled"}
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    cancelled_line = next(line for line in lines if "cancelled" in line["msg"])
    assert cancelled_line["recording_id"] == RECORDING
    assert cancelled_line["revision"] == 3
    assert cancelled_line["job_id"] == f"transcribe:{RECORDING}:3"


def test_identical_progress_callbacks_are_forwarded_again_once_the_refresh_interval_passes():
    now = [0.0]
    forwarded: list[tuple[str, float]] = []

    class Reporter:
        async def report(self, stage: str, stage_pct: float) -> None:
            forwarded.append((stage, stage_pct))

    async def run() -> None:
        loop = asyncio.get_running_loop()
        progress, futures = jobs._thread_progress(Reporter(), loop, threading.Event(), clock=lambda: now[0])

        def drive() -> None:
            progress("asr", 50.0)
            progress("asr", 50.0)  # inside the interval: dropped
            now[0] = jobs.PROGRESS_REFRESH_SECONDS + 1
            progress("asr", 50.0)  # stuck on one value past the interval: refreshed

        await asyncio.to_thread(drive)
        for future in futures:
            await asyncio.wrap_future(future)

    asyncio.run(run())
    assert forwarded == [("asr", 50.0), ("asr", 50.0)]
