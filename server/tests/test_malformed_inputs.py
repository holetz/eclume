"""Requests whose malformed value reached a library that raises: each is refused, never 500."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
from sqlalchemy import insert

from eclume_server.accounts import AccountError, create_admin
from eclume_server.db import tables as t
from eclume_server.input_limits import MAX_EMAIL
from eclume_server.security import hash_password
from eclume_server_testing.api import PASSWORD, admin_login, audio_bytes, login, upload_file
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi.testclient import TestClient

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services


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


# --- the e-mail of an account --------------------------------------------------------------------


def _email(length: int) -> str:
    """An address of that many characters no other test used, of text that does not compress."""
    domain = "@example.com"
    return secrets.token_hex(length)[: length - len(domain)] + domain


def test_the_e_mail_of_a_sign_up_has_a_limit(client: TestClient):
    body = {"name": "text", "password": PASSWORD, "notice_version": "1"}
    client.cookies.clear()
    for length in (MAX_EMAIL + 1, 20_000):
        _refused(client.post("/api/v1/auth/signup", json={**body, "email": _email(length)}), "email")
    longest = _email(MAX_EMAIL)
    created = client.post("/api/v1/auth/signup", json={**body, "email": longest})
    assert created.status_code == 204, created.text
    assert login(client, longest).get("/api/v1/me").json()["user"]["email"] == longest


def test_the_e_mail_of_an_admin_has_the_same_limit(services: Services):
    async def create(conn: Any) -> None:  # noqa: ANN401
        await create_admin(conn, email=_email(MAX_EMAIL + 1), name="text", password=PASSWORD)

    with pytest.raises(AccountError, match="more than 254 characters"):
        run(services.sql(create))


def test_an_account_with_a_longer_e_mail_still_signs_in(client: TestClient, services: Services):
    email = _email(2000)
    account = {"email": email, "name": "text", "password_hash": hash_password(PASSWORD)}
    accepted = {"notice_version": "1", "notice_accepted_at": datetime.now(UTC)}

    async def store(conn: Any) -> None:  # noqa: ANN401
        await conn.execute(insert(t.users).values(**account, **accepted))
        await conn.execute(insert(t.admins).values(**account))

    run(services.sql(store))
    assert login(client, email).get("/api/v1/me").json()["user"]["email"] == email
    assert admin_login(client, email).get("/api/v1/admin/me").json()["email"] == email
    device = {"email": email, "password": PASSWORD, "device_name": "text", "platform": "linux"}
    assert client.post("/api/v1/devices/login", json=device).status_code == 201


def test_a_longer_e_mail_with_no_account_is_a_wrong_login(client: TestClient):
    credentials = {"email": _email(20_000), "password": PASSWORD}
    device = {**credentials, "device_name": "text", "platform": "linux"}
    client.cookies.clear()
    answers = [
        client.post(f"/api/v1{url}", json=body).status_code
        for url, body in [("/auth/login", credentials), ("/admin/auth/login", credentials), ("/devices/login", device)]
    ]
    assert answers == [401] * 3
