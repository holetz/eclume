"""Integration on the GPU host against the `eclume-gpu-test` compose (Redis, MinIO and the worker up).

Skipped without `ECLUME_GPU_E2E=1`. In the host gate the `gpu-e2e` pillar (`deploy/gpu-e2e.sh`)
brings up the compose, sets the variable and runs these 3 tests without skips; by hand, on the host:

    docker --context gpu-host compose -p eclume-gpu-test -f deploy/docker-compose.gpu-test.yml up -d --build --wait
    remote-run . 'ECLUME_GPU_E2E=1 uv run pytest worker-gpu/tests/test_gpu_e2e.py -v -s'
    bash deploy/gate.sh --pilares gpu-e2e   # the gate's path, waiting for the GPU to be free
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from eclume_worker.listening import TARGET_LUFS, measure

pytestmark = pytest.mark.skipif(os.environ.get("ECLUME_GPU_E2E") != "1", reason="requires the eclume-gpu-test compose")

ROOT = Path(__file__).parents[2]
FIXTURE = Path(__file__).parent / "fixtures" / "two-voices.ogg"
REDIS_URL = os.environ.get("ECLUME_GPU_E2E_REDIS_URL", "redis://127.0.0.1:16379/0")
S3_ENDPOINT = os.environ.get("ECLUME_GPU_E2E_S3_ENDPOINT", "http://127.0.0.1:19000")
BUCKET = "eclume"
# The first run downloads the models to /srv/eclume/models.
TIMEOUT_S = float(os.environ.get("ECLUME_GPU_E2E_TIMEOUT", "1800"))
POLL_S = 2.0
# Bound of one Redis connect or reply: a busy host takes seconds (arq's default is 1 s, with no command retried).
REDIS_TIMEOUT_S = 10.0


def s3() -> Any:
    import boto3  # noqa: PLC0415

    return boto3.client(
        "s3",
        endpoint_url=S3_ENDPOINT,
        aws_access_key_id=os.environ.get("ECLUME_MINIO_USER", "eclume"),
        aws_secret_access_key=os.environ.get("ECLUME_MINIO_PASSWORD", "eclume-dev-secret"),
        region_name="us-east-1",
    )


async def enqueue_and_wait(recording_id: str, audio_key: str, options: dict) -> tuple[Any, dict]:
    """Enqueue the transcription and wait for its return job, under the one deadline `TIMEOUT_S`.

    A Redis that refuses, is slow or stays silent is tried again until the deadline.
    """
    from arq.connections import ArqRedis  # noqa: PLC0415
    from redis import exceptions as redis_errors  # noqa: PLC0415
    from redis.asyncio import ConnectionPool  # noqa: PLC0415

    pool = ArqRedis(
        ConnectionPool.from_url(REDIS_URL, socket_connect_timeout=REDIS_TIMEOUT_S, socket_timeout=REDIS_TIMEOUT_S)
    )
    job_id = f"transcribe:{recording_id}:1"
    enqueued = False
    last = "redis has not answered"
    try:
        async with asyncio.timeout(TIMEOUT_S):
            while True:
                try:
                    if not enqueued:
                        sent = await pool.enqueue_job(
                            "transcribe",
                            recording_id,
                            audio_key,
                            options,
                            _queue_name="eclume:gpu",
                            _job_id=job_id,
                        )
                        # arq also returns None when the connection drops during EXEC and nothing was enqueued.
                        enqueued = sent is not None or bool(
                            await pool.exists(f"arq:job:{job_id}", f"arq:result:{job_id}")
                        )
                    for job in await pool.queued_jobs(queue_name="eclume:default"):
                        if job.args and job.args[0] == recording_id:
                            progress = await pool.hgetall(f"eclume:progress:{recording_id}")
                            ttl = await pool.ttl(f"eclume:progress:{recording_id}")
                            decoded = {k.decode(): v.decode() for k, v in progress.items()}
                            return job, {"progress": decoded, "ttl": ttl}
                    last = "redis answers, no return job" if enqueued else "the job was not enqueued"
                # WatchError: the connection dropped inside enqueue_job's transaction.
                except (redis_errors.ConnectionError, redis_errors.TimeoutError, redis_errors.WatchError) as error:
                    last = f"redis unreachable, last error {type(error).__name__}: {error}"
                await asyncio.sleep(POLL_S)
    except TimeoutError:
        pytest.fail(f"no return job for {recording_id} within {TIMEOUT_S:.0f} s: {last}")
    finally:
        await pool.aclose(close_connection_pool=True)


def _check_rendition(client: Any, rendition: dict, recording_id: str, tmp_path: Path) -> None:
    """The listening rendition: beside the revision's artifacts, on the original's timeline, at the target loudness."""
    assert rendition["state"] == "done", rendition
    assert rendition["key"] == f"recordings/{recording_id}/r1/listening.ogg"
    assert (rendition["highpass"], rendition["split"]) == ("shared", False)
    head = client.head_object(Bucket=BUCKET, Key=rendition["key"])
    assert head["ContentType"] == "audio/ogg; codecs=opus"
    listening = tmp_path / "listening.ogg"
    client.download_file(BUCKET, rendition["key"], str(listening))
    out = measure(listening, timeout=120)
    assert abs(out["duration_ms"] - measure(FIXTURE, timeout=120)["duration_ms"]) <= 20
    assert out["lufs"] == pytest.approx(TARGET_LUFS, abs=1.0)
    assert out["true_peak_db"] <= -1.0


def test_transcribes_the_two_voice_dialogue(tmp_path: Path):
    recording_id = str(uuid.uuid4())
    audio_key = f"orgs/e2e/users/e2e/{recording_id}.ogg"
    client = s3()
    client.upload_file(str(FIXTURE), BUCKET, audio_key)

    options = {
        "language": "pt",
        "diarize": True,
        "embeddings": True,
        "min_speakers": 2,
        "max_speakers": 2,
        # The platform default: the high-pass, RNNoise, loudness, trimming the silence at the ends and compacting it inside.
        "preprocess": {
            "highpass": {"enabled": True, "frequency_hz": 80},
            "denoise": {"enabled": True, "method": "rnnoise", "strength": 0.6},
            "loudnorm": {"enabled": True, "target_lufs": -16, "true_peak_db": -1.5, "lra": 11},
            "trim_silence": {"enabled": True, "min_silence_s": 3, "threshold_db": -50},
            "compact_silence": {"enabled": True, "threshold_db": -40, "min_silence_s": 3, "keep_s": 0.5},
            "split_channels": {"enabled": False},
        },
    }
    job, extra = asyncio.run(enqueue_and_wait(recording_id, audio_key, options))

    assert job.function == "ingest_transcript", job.args
    _, t_key, e_key, info = job.args
    print(json.dumps(info, ensure_ascii=False, indent=2))  # noqa: T201 — short benchmark record
    assert job.job_id == f"ingest_transcript:{recording_id}:1"
    assert t_key == f"recordings/{recording_id}/r1/transcript.raw.json"
    assert e_key == f"recordings/{recording_id}/r1/speaker_embeddings.json"
    assert info["engine"] == "whisperx-local"
    assert info["model"] == "large-v3-turbo"
    # A job enqueued without `decoding` (old server or requeue) decodes batched.
    assert info["decoding"] == "batched"
    assert info["duration_ms"] > 25_000
    pre = info["preprocess"]
    steps = {step["step"]: step for step in pre["steps"]}
    # The image ships the RNNoise model: the chain runs whole, with no fallback to format-only.
    assert (steps["denoise"]["state"], steps["denoise"]["params"]["method"]) == ("done", "rnnoise")
    assert (steps["highpass"]["state"], steps["highpass"]["params"]["frequency_hz"]) == ("done", 80)
    assert steps["loudnorm"]["state"] == "done"
    assert steps["compact_silence"]["state"] in {"done", "skipped"}
    assert pre["processed_ms"] > 0
    assert pre["fallback"] is False
    assert "rnnoise_model_missing" not in info["warnings"]

    transcript = json.loads(client.get_object(Bucket=BUCKET, Key=t_key)["Body"].read())
    schema = json.loads((ROOT / "contracts" / "transcript.schema.json").read_text())
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(transcript)
    text = " ".join(s["text"] for s in transcript["segments"]).lower()
    for word in ("pássaro", "beleza", "pagamento", "economia", "passado"):
        assert word in text, text
    words = [w for s in transcript["segments"] for w in s.get("words", [])]
    assert words
    assert sum(w["start_ms"] is not None for w in words) / len(words) > 0.9
    # The time marks are the original audio's: no speech before the trimmed silence.
    assert all(s["start_ms"] >= pre["offset_ms"] for s in transcript["segments"])

    embeddings = json.loads(client.get_object(Bucket=BUCKET, Key=e_key)["Body"].read())
    if "diarization_skipped_no_token" in info["warnings"]:
        assert [s["id"] for s in transcript["speakers"]] == ["S1"]
        assert embeddings["speaker_embeddings"] == {}
    else:
        assert len(transcript["speakers"]) == 2
        assert set(embeddings["speaker_embeddings"]) == {"S1", "S2"}

    _check_rendition(client, info["rendition"], recording_id, tmp_path)

    assert extra["progress"]["revision"] == "1"
    assert extra["progress"]["stage"] == "upload"
    assert extra["progress"]["pct"] == "100"
    assert extra["progress"]["started_at"] == info["started_at"]
    assert 0 < extra["ttl"] <= 86_400


def test_transcribes_the_fixture_with_sequential_decoding():
    recording_id = str(uuid.uuid4())
    audio_key = f"orgs/e2e/users/e2e/{recording_id}.ogg"
    client = s3()
    client.upload_file(str(FIXTURE), BUCKET, audio_key)

    options = {"language": "pt", "diarize": False, "embeddings": False, "decoding": "sequential"}
    job, _ = asyncio.run(enqueue_and_wait(recording_id, audio_key, options))

    assert job.function == "ingest_transcript", job.args
    _, t_key, _, info = job.args
    print(json.dumps(info, ensure_ascii=False, indent=2))  # noqa: T201 — short benchmark record
    # The installed faster-whisper accepts every explicit decode parameter of the sequential path.
    assert info["engine"] == "whisperx-local"
    assert info["decoding"] == "sequential"
    assert info["batch_size"] is None
    transcript = json.loads(client.get_object(Bucket=BUCKET, Key=t_key)["Body"].read())
    schema = json.loads((ROOT / "contracts" / "transcript.schema.json").read_text())
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(transcript)
    words = [w for s in transcript["segments"] for w in s.get("words", [])]
    assert words
    # Word times come from the WhisperX aligner, as in batched.
    assert sum(w["start_ms"] is not None for w in words) / len(words) > 0.9


def test_missing_audio_yields_transcription_failed():
    recording_id = str(uuid.uuid4())
    job, _ = asyncio.run(enqueue_and_wait(recording_id, f"does/not/exist/{recording_id}.ogg", {"language": "pt"}))
    assert job.function == "transcription_failed"
    assert job.args[:2] == (recording_id, "audio_download_failed")
    assert job.job_id == f"transcription_failed:{recording_id}:1"
