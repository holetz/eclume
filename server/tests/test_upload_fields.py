"""What an upload asks for never costs its audio: it is refused before the audio is sent, or left out at the end."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import text

from eclume_server.input_limits import MAX_RECORDING_TAG_LENGTH
from eclume_server_testing.api import audio_bytes, put_parts, upload_file
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

LONG_TAG = "t" * (MAX_RECORDING_TAG_LENGTH + 1)


@pytest.fixture
def api(as_user: Callable[[Account], Api], make_user: Callable[..., Account]) -> Api:
    return as_user(make_user())


def _body(data: bytes, **fields: Any) -> dict[str, Any]:  # noqa: ANN401
    sha256 = hashlib.sha256(data).hexdigest()
    return {"filename": "a.ogg", "content_type": "audio/ogg", "size_bytes": len(data), "sha256": sha256, **fields}


def test_a_tag_the_registry_does_not_hold_is_refused_before_the_audio(api: Api):
    refused = api.post("/api/v1/uploads", json=_body(audio_bytes(100), tags=["ok", LONG_TAG]))
    assert refused.status_code == 422, refused.text
    assert [error["field"] for error in refused.json()["errors"]] == ["tags[1]"]
    longest = "\U0001f600" * MAX_RECORDING_TAG_LENGTH
    assert upload_file(api, audio_bytes(100), tags=[longest])["tags"] == [longest]


MARKER = {"client_id": "0c5b8f0e-6a39-4a86-b44c-6b7f6e2b9f01", "at_ms": 5, "note": "kept"}
TOO_LARGE = {"client_id": "0c5b8f0e-6a39-4a86-b44c-6b7f6e2b9f02", "at_ms": 2**70, "note": None}


@pytest.mark.parametrize(
    "stored",
    [
        {"tags": ["ok", LONG_TAG]},
        {"recorded_at": "0001-01-01T00:00:00+14:00", "recorded_at_source": "user"},
        {"duration_ms": 2**70},
        {"markers": [TOO_LARGE, MARKER]},
    ],
    ids=lambda stored: next(iter(stored)),
)
def test_an_open_upload_with_a_value_refused_today_still_becomes_a_recording(
    api: Api, services: Services, stored: dict[str, Any]
):
    data = audio_bytes(100)
    asked = {"title": "Kept", "tags": ["ok"], "markers": [MARKER], "metadata": {"k": "v"}, "duration_ms": 9}
    upload = api.post("/api/v1/uploads", json=_body(data, **asked)).json()

    async def store(conn: Any) -> None:  # noqa: ANN401
        query = text("UPDATE uploads SET request = request || CAST(:stored AS jsonb) WHERE id = :id")
        await conn.execute(query, {"stored": json.dumps(stored), "id": upload["id"]})

    run(services.sql(store))
    done = api.post(f"/api/v1/uploads/{upload['id']}/complete", json={"parts": put_parts(api, upload, data)})
    assert done.status_code == 201, done.text
    recording = done.json()
    kept = {**asked, "duration_ms": None if "duration_ms" in stored else 9, "recorded_at_source": "upload"}
    del kept["markers"]
    assert {key: recording[key] for key in kept} == kept
    markers = api.get(f"/api/v1/recordings/{recording['id']}/markers").json()["items"]
    assert [marker["note"] for marker in markers] == ["kept"]
