"""Splitting a recording after the fact: the request (limits, scopes, idempotency) and the CPU worker's cut."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import redis
from sqlalchemy import text

from eclume_server_testing.api import audio_bytes, upload_file
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

DURATION_MS = 120_000
AT_MS = 50_000


def _sql(services: Services, sql: str, **params: Any) -> None:  # noqa: ANN401
    async def go(conn):  # noqa: ANN001, ANN202
        await conn.execute(text(sql), params)

    run(services.sql(go))


def _settled(services: Services, api: Api, *, seed: str = "", duration_ms: int | None = DURATION_MS) -> dict[str, Any]:
    """An uploaded recording made `transcribed`, its job finished, with a known duration."""
    recording = upload_file(api, audio_bytes(300, seed))
    _sql(
        services,
        "UPDATE transcription_jobs SET state = 'succeeded', finished_at = now() WHERE recording_id = :id",
        id=recording["id"],
    )
    _sql(
        services,
        "UPDATE recordings SET status = 'transcribed', duration_ms = :d WHERE id = :id",
        id=recording["id"],
        d=duration_ms,
    )
    return recording


def _split(api: Api, recording_id: str, at_ms: int = AT_MS, **body: Any):  # noqa: ANN202, ANN401
    return api.post(f"/api/v1/recordings/{recording_id}/split", json={"at_ms": at_ms, **body})


def test_split_is_queued_and_polled(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    recording = _settled(services, api)
    response = _split(api, recording["id"])
    assert response.status_code == 202, response.text
    split = response.json()
    assert (split["state"], split["recording_id"], split["at_ms"]) == ("queued", recording["id"], AT_MS)
    assert split["discard_after"] is False
    assert split["recording_ids"] == []
    assert split["error"] is None
    assert redis.Redis.from_url(services.settings.redis_url).zscore("eclume:default", f"split:{split['id']}")
    polled = api.get(f"/api/v1/recording-splits/{split['id']}")
    assert polled.status_code == 200
    assert polled.json() == split


def test_same_point_while_open_returns_the_same_split(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    recording = _settled(services, api)
    first = _split(api, recording["id"]).json()
    again = _split(api, recording["id"])
    assert again.status_code == 200
    assert again.json()["id"] == first["id"]
    other = _split(api, recording["id"], AT_MS + 1000)
    assert other.status_code == 409
    assert other.json()["code"] == "split_in_progress"


def test_a_stalled_split_is_failed_by_the_next_request(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    recording = _settled(services, api)
    stalled = _split(api, recording["id"]).json()
    _sql(
        services,
        "UPDATE recording_splits SET created_at = now() - interval '31 minutes' WHERE id = :id",
        id=stalled["id"],
    )
    fresh = _split(api, recording["id"], AT_MS + 1000)
    assert fresh.status_code == 202
    assert fresh.json()["id"] != stalled["id"]
    old = api.get(f"/api/v1/recording-splits/{stalled['id']}").json()
    assert old["state"] == "failed"
    assert old["error"]["code"] == "storage_failed"
    assert old["finished_at"] is not None


def test_busy_recording_is_409(as_user: Callable[[Account], Api], make_user: Callable[..., Account]):
    api = as_user(make_user())
    recording = upload_file(api, audio_bytes(300))
    busy = _split(api, recording["id"])
    assert busy.status_code == 409
    assert busy.json()["code"] == "recording_busy"


def test_deleted_audio_is_409(as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services):
    api = as_user(make_user())
    recording = _settled(services, api)
    _sql(
        services, "UPDATE recordings SET audio_key = NULL, audio_deleted_at = now() WHERE id = :id", id=recording["id"]
    )
    gone = _split(api, recording["id"])
    assert gone.status_code == 409
    assert gone.json()["code"] == "audio_deleted"


def test_parts_shorter_than_30_s_or_unknown_duration_are_422(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    api = as_user(make_user())
    recording = _settled(services, api)
    for at_ms in (29_999, DURATION_MS - 29_999):
        short = _split(api, recording["id"], at_ms)
        assert short.status_code == 422
        assert short.json()["errors"][0]["field"] == "at_ms"
    assert _split(api, recording["id"], 30_000, discard_after=True).status_code == 202
    unknown = _settled(services, api, seed="unknown", duration_ms=None)
    assert _split(api, unknown["id"]).status_code == 422


def test_split_needs_write_and_delete_scopes(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    session = as_user(make_user())
    recording = _settled(services, session)
    writer = session.pat("recordings:read", "recordings:write")
    denied = _split(writer, recording["id"])
    assert denied.status_code == 403
    assert denied.json()["required_scopes"] == ["recordings:delete"]
    both = session.pat("recordings:write", "recordings:delete")
    split = _split(both, recording["id"])
    assert split.status_code == 202
    assert session.pat("recordings:read").get(f"/api/v1/recording-splits/{split.json()['id']}").status_code == 200


def test_another_accounts_recording_and_split_are_404(
    as_user: Callable[[Account], Api], make_user: Callable[..., Account], services: Services
):
    owner = as_user(make_user())
    stranger = as_user(make_user())
    recording = _settled(services, owner)
    split = _split(owner, recording["id"]).json()
    assert _split(stranger, recording["id"]).status_code == 404
    assert stranger.get(f"/api/v1/recording-splits/{split['id']}").status_code == 404
