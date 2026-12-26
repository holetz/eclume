"""Requests whose malformed value reached a library that raises: each is refused, never 500."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest

from eclume_server_testing.api import audio_bytes, upload_file

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi.testclient import TestClient

    from eclume_server_testing.api import Account, Api


@pytest.fixture
def api(as_user: Callable[[Account], Api], make_user: Callable[..., Account]) -> Api:
    return as_user(make_user())


# --- signatures and tokens -----------------------------------------------------------------------

SIGNED = [("GET", "/media/recordings/{}/audio"), ("PUT", "/api/v1/uploads/{}/parts/1")]


@pytest.mark.parametrize(("method", "url"), SIGNED)
def test_a_signature_outside_ascii_is_a_wrong_one(client: TestClient, method: str, url: str):
    address = url.format(uuid4())
    wrong, *odd = [
        client.request(method, f"{address}?expires=5&sig={sig}") for sig in ("0" * 64, "%C3%A9", "%FF", "%F0%9F%98%80")
    ]
    assert wrong.status_code == 401
    assert [(answer.status_code, answer.json()["detail"]) for answer in odd] == [(401, wrong.json()["detail"])] * 3


@pytest.mark.parametrize(("who", "url"), [("api", "/tags"), ("admin", "/admin/default-agenda-types")])
def test_a_csrf_token_outside_ascii_is_a_wrong_one(request: pytest.FixtureRequest, who: str, url: str):
    session: Api = request.getfixturevalue(who)
    wrong, *odd = [
        session.post(f"/api/v1{url}", json={"name": "text"}, headers={"X-CSRF-Token": token})
        for token in (b"wrong", b"\xe9", "é".encode())
    ]
    assert wrong.status_code == 401
    assert [(answer.status_code, answer.json()["detail"]) for answer in odd] == [(401, wrong.json()["detail"])] * 2


# --- the media type of an upload -----------------------------------------------------------------


def _refused(response: Any, field: str) -> None:  # noqa: ANN401
    assert response.status_code == 422, response.text
    assert [error["field"] for error in response.json()["errors"]] == [field]


def test_a_media_type_the_storage_refuses(api: Api):
    controls = [chr(code) for code in (*range(0x20), 0x7F) if chr(code) != "\t"]
    refused = [f"audio/ogg; a={control}b" for control in controls]
    refused += ["audio/ogg; \x01é", "audio/ogg\n;a=b", "audio/ogg\r;a=b", "audio/ogg; a=" + "b" * 1012]
    for content_type in refused:
        body = {"filename": "a.ogg", "content_type": content_type, "size_bytes": 100, "sha256": "0" * 64}
        _refused(api.post("/api/v1/uploads", json=body), "content_type")


@pytest.mark.parametrize(
    "content_type",
    [
        # What the web and the desktop send.
        "audio/ogg; codecs=opus",
        "audio/ogg",
        "audio/x-ms-wma",
        "video/x-msvideo",
        "video/3gpp",
        # What an integration may send.
        "video/mp4;codecs=avc1.42E01E,mp4a.40.2",
        'audio/webm ;\tcodecs="opus"; name="a (b) \\" ç €"',
        "audio/ogg;",
        "audio/ogg; a=" + "\U0001f600" * 1011,
    ],
)
def test_a_media_type_that_is_taken(api: Api, content_type: str):
    recording = upload_file(api, audio_bytes(300), content_type=content_type)
    assert recording["content_type"] == content_type
