"""Meeting tracks as a client sends them, and the transcribed call they are about."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from sqlalchemy import text

from eclume_server_testing.api import audio_bytes, upload_file
from eclume_server_testing.fakes import run_cpu, run_gpu
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx

    from eclume_server_testing.api import Api
    from eclume_server_testing.harness import Services

RECORDED_AT = "2026-01-15T13:00:00Z"
END = "2026-01-15T13:10:00Z"


def turn_of(name: str = "Alex Example", start: int = 0, end: int = 1000, text: str = "hello") -> dict[str, Any]:
    """A caption turn."""
    return {"name": name, "start_ms": start, "end_ms": end, "text": text}


def track_url() -> str:
    """The address of a track nobody opened yet."""
    return f"/api/v1/meeting-tracks/{uuid4()}"


def complete(api: Api, url: str, parts: int, ended_at: str = END) -> httpx.Response:
    """Close the track."""
    return api.post(f"{url}/complete", json={"ended_at": ended_at, "parts": parts})


def transcribed_call(api: Api, services: Services, *, seed: str = "", **fields: Any) -> dict[str, Any]:  # noqa: ANN401
    """An upload of the call of `RECORDED_AT`, transcribed by the fake worker."""
    fields = {"recorded_at": RECORDED_AT, "source": "desktop", **fields}
    recording = upload_file(api, audio_bytes(3000, seed), **fields)
    run_gpu(services.settings)
    run_cpu(services.settings)
    return api.get(f"/api/v1/recordings/{recording['id']}").json()


def speakers_of(api: Api, recording: dict[str, Any]) -> list[dict[str, Any]]:
    """The speakers of the recording's transcript."""
    return api.get(f"/api/v1/transcripts/{recording['transcript_id']}").json()["speakers"]


def captions(api: Api, services: Services, names: dict[str, str]) -> list[dict[str, Any]]:
    """Turns that follow the fake transcript's speech, as a page with captions 3 s behind would show it."""
    recording = transcribed_call(api, services, seed="probe", recorded_at="2025-06-01T10:00:00Z")
    transcript = api.get(f"/api/v1/transcripts/{recording['transcript_id']}").json()
    api.delete(f"/api/v1/recordings/{recording['id']}")
    return [
        turn_of(names[seg["speaker_id"]], seg["start_ms"] + 3000, seg["end_ms"] + 3000)
        for seg in transcript["segments"]
        if seg["speaker_id"] in names
    ]


def send_track(api: Api, turns: list[dict[str, Any]], *, title: str | None = "Project weekly", at: int = 0) -> str:
    """A closed track of a call starting `at` seconds after `RECORDED_AT`, long enough for its turns."""
    url = track_url()
    start = datetime.fromisoformat(RECORDED_AT) + timedelta(seconds=at)
    api.put(url, json={"platform": "teams", "title": title, "started_at": start.isoformat()})
    api.put(f"{url}/parts/1", json={"turns": turns})
    seconds = max(turn["end_ms"] for turn in turns) / 1000 + 1
    assert complete(api, url, 1, (start + timedelta(seconds=seconds)).isoformat()).status_code == 200
    return url


def unclosed_track(api: Api, turns: list[dict[str, Any]], *, title: str | None) -> Callable[[], httpx.Response]:
    """A track of the call of `RECORDED_AT` with its turns sent; calling the result closes and applies it."""
    url = track_url()
    start = datetime.fromisoformat(RECORDED_AT)
    api.put(url, json={"platform": "teams", "title": title, "started_at": start.isoformat()})
    api.put(f"{url}/parts/1", json={"turns": turns})
    seconds = max(turn["end_ms"] for turn in turns) / 1000 + 1
    ended_at = (start + timedelta(seconds=seconds)).isoformat()
    return lambda: complete(api, url, 1, ended_at)


def two_known_people(api: Api, services: Services) -> tuple[list[dict[str, Any]], str]:
    """Captions of two people in the directory, and the id of a third one."""
    turns = captions(api, services, {"S1": "Alex Example", "S2": "Sam Sample"})
    api.post("/api/v1/people", json={"name": "Alex Example"})
    api.post("/api/v1/people", json={"name": "Sam Sample"})
    return turns, api.post("/api/v1/people", json={"name": "Other Person"}).json()["id"]


def title_field(api: Api, recording: dict[str, Any]) -> dict[str, Any]:
    """The recording's title, as the list of fields shows it."""
    items = api.get(f"/api/v1/recordings/{recording['id']}/fields").json()["items"]
    return next(item for item in items if item["field"]["builtin"] == "title")


def execute_sql(services: Services, sql: str, **params: Any) -> None:  # noqa: ANN401
    """One statement, outside the API."""
    run(services.sql(lambda conn: conn.execute(text(sql), params)))
