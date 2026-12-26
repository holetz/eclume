"""What an upload asks for never costs its audio: it is refused before the audio is sent, or left out at the end."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

import pytest

from eclume_server.input_limits import MAX_RECORDING_TAG_LENGTH
from eclume_server_testing.api import audio_bytes, upload_file

if TYPE_CHECKING:
    from collections.abc import Callable

    from eclume_server_testing.api import Account, Api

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
