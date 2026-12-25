"""How long an edit waits while the largest track is applied to a long transcript (spec 805).

Run by hand; the name keeps it out of the suite, since it asserts no time:
`ECLUME_TEST_REQUIRE_SERVICES=1 uv run pytest server/tests/measure_meeting_tracks.py -s`.
"""

from __future__ import annotations

import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from eclume_server import meeting_matching, meeting_tracks
from eclume_server_testing.overlap import Gate, finished_or_blocked
from eclume_server_testing.tracks import RECORDED_AT, complete, execute_sql, track_url, transcribed_call, turn_of

if TYPE_CHECKING:
    from collections.abc import Callable

    import httpx
    import pytest

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services


def test_measure_how_long_an_edit_waits_for_the_largest_track(
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
):
    segments, speakers, names, spoken_ms = 20_000, 30, meeting_matching.MAX_NAMES, 4_000
    api = as_user(make_user())
    recording = transcribed_call(api, services)
    ids = {"r": recording["id"], "t": recording["transcript_id"]}
    execute_sql(services, "UPDATE recordings SET duration_ms = :ms WHERE id = :r", ms=segments * spoken_ms, r=ids["r"])
    execute_sql(
        services,
        "INSERT INTO speakers (transcript_id, owner_id, speaker_id, position, label) "
        "SELECT transcript_id, owner_id, 'S' || n, n, 'Speaker ' || n "
        "FROM speakers, generate_series(4, :count) n WHERE transcript_id = :t AND speaker_id = 'S1'",
        t=ids["t"],
        count=speakers,
    )
    execute_sql(
        services,
        "INSERT INTO segments (transcript_id, owner_id, segment_id, position, speaker_id, start_ms, end_ms, "
        "text) SELECT transcript_id, owner_id, 'm' || n, 100 + n, 'S' || (1 + n % :count), "
        "n * :ms, n * :ms + 3500, 'x' FROM speakers, generate_series(0, :last) n "
        "WHERE transcript_id = :t AND speaker_id = 'S1'",
        t=ids["t"],
        count=speakers,
        ms=spoken_ms,
        last=segments - 1,
    )
    url = track_url()
    start = datetime.fromisoformat(RECORDED_AT)
    api.put(url, json={"platform": "teams", "title": "Long", "started_at": start.isoformat()})
    turns = [
        turn_of(f"Person {n % names}", n * spoken_ms, n * spoken_ms + 3500) for n in range(meeting_tracks.MAX_TURNS)
    ]
    for part in range(meeting_tracks.MAX_TURNS // 1000):
        assert (
            api.put(f"{url}/parts/{part + 1}", json={"turns": turns[part * 1000 : part * 1000 + 1000]}).status_code
            == 200
        )
    ended_at = (start + timedelta(milliseconds=segments * spoken_ms)).isoformat()
    speaker = f"/api/v1/transcripts/{ids['t']}/speakers/S1"

    def timed(call: Callable[[], httpx.Response]) -> tuple[httpx.Response, float]:
        began = time.monotonic()
        return call(), time.monotonic() - began

    # Two edits: one sent as the matching starts, one as the apply holds the recording.
    matching = Gate(monkeypatch, meeting_tracks, "_hear")
    locked = Gate(monkeypatch, meeting_tracks, "_apply_title")
    with ThreadPoolExecutor(2) as pool:
        applied = pool.submit(timed, lambda: complete(api, url, meeting_tracks.MAX_TURNS // 1000, ended_at))
        assert matching.reached.wait(60)
        matching.release.set()
        during, during_wait = timed(lambda: api.patch(speaker, json={"label": "First edit"}))
        assert locked.reached.wait(60)
        edited = pool.submit(timed, lambda: api.patch(speaker, json={"label": "The guest"}))
        finished_or_blocked(services, edited)
        released = time.monotonic()
        locked.release.set()
        response, _ = edited.result(300)
        waited = time.monotonic() - released
        closed, total = applied.result(300)
    assert (during.status_code, response.status_code, closed.status_code) == (200, 200, 200), closed.text
    sys.stdout.write(
        f"\n{segments=} {speakers=} {names=} turns={len(turns)} apply={total:.2f}s "
        f"edit_during_matching={during_wait:.2f}s edit_waiting_for_the_lock={waited:.2f}s\n"
    )
