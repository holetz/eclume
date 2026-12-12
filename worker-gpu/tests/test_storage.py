"""The worker's bucket keys and uploads, against a stub S3 client."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from eclume_worker.storage import ArtifactStore, embeddings_key, listening_key, transcript_key

if TYPE_CHECKING:
    from pathlib import Path


class StubClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def put_object(self, **kwargs: Any) -> None:
        self.calls.append(("put_object", kwargs))

    def upload_file(self, filename: str, bucket: str, key: str, ExtraArgs: dict[str, Any]) -> None:  # noqa: N803 — boto3's name
        self.calls.append(("upload_file", {"filename": filename, "bucket": bucket, "key": key, "extra": ExtraArgs}))


def test_the_revision_artifacts_share_one_prefix():
    prefix = "recordings/rec-1/r3/"
    assert transcript_key("rec-1", 3) == prefix + "transcript.raw.json"
    assert embeddings_key("rec-1", 3) == prefix + "speaker_embeddings.json"
    assert listening_key("rec-1", 3) == prefix + "listening.ogg"


def test_put_file_uploads_with_the_content_type(tmp_path: Path):
    client = StubClient()
    audio = tmp_path / "listening.ogg"
    audio.write_bytes(b"OggS")
    ArtifactStore(client, "eclume").put_file("recordings/rec-1/r1/listening.ogg", audio, "audio/ogg; codecs=opus")
    assert client.calls == [
        (
            "upload_file",
            {
                "filename": str(audio),
                "bucket": "eclume",
                "key": "recordings/rec-1/r1/listening.ogg",
                "extra": {"ContentType": "audio/ogg; codecs=opus"},
            },
        )
    ]


def test_put_json_writes_compact_utf8():
    client = StubClient()
    ArtifactStore(client, "eclume").put_json("k.json", {"text": "olá"})
    ((name, kwargs),) = client.calls
    assert name == "put_object"
    assert json.loads(kwargs["Body"]) == {"text": "olá"}
    assert kwargs["ContentType"] == "application/json"
