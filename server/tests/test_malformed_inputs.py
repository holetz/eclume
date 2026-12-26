"""Requests whose malformed value reached a library that raises: each is refused, never 500."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

import pytest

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
