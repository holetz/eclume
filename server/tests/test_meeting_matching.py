"""Which recording a track is of, the delay of its captions, the names it gives and where calls part."""

from __future__ import annotations

from eclume_server.meeting_matching import (
    Turn,
    estimate_delay,
    match_recording,
    name_speakers,
    split_points,
)

MINUTE = 60_000
# Speech of two voices, taking turns at uneven intervals.
SPEECH = {
    "S1": [(0, 9_000), (31_000, 38_000), (70_000, 84_000), (120_000, 126_000)],
    "S2": [(12_000, 27_000), (45_000, 66_000), (90_000, 115_000)],
}


def _captions(late: int) -> list[Turn]:
    names = {"S1": "Alex", "S2": "Sam"}
    return [Turn(names[s], start + late, end + late) for s, spans in SPEECH.items() for start, end in spans]


def test_the_largest_overlap_wins_and_a_near_tie_matches_nothing():
    track = (0, 30 * MINUTE)
    assert match_recording(track, {"a": (0, 30 * MINUTE)}) == "a"
    # A call recorded in two pieces: the longer one.
    assert match_recording(track, {"a": (0, 20 * MINUTE), "b": (20 * MINUTE, 30 * MINUTE)}) == "a"
    # Back-to-back calls: the neighbour shares only the tolerance.
    assert match_recording(track, {"a": (0, 30 * MINUTE), "b": (30 * MINUTE, 60 * MINUTE)}) == "a"
    assert match_recording((0, MINUTE), {"a": (0, MINUTE), "b": (MINUTE, 2 * MINUTE)}) == "a"
    assert match_recording(track, {"a": (0, 30 * MINUTE), "b": (MINUTE, 31 * MINUTE)}) is None
    assert match_recording(track, {"a": (0, 15 * MINUTE), "b": (15 * MINUTE, 30 * MINUTE)}) is None


def test_clock_difference_within_the_tolerance_still_matches():
    assert match_recording((0, MINUTE), {"a": (110_000, 110_000 + MINUTE)}) == "a"
    assert match_recording((0, MINUTE), {"a": (200_000, 200_000 + MINUTE)}) is None
    # The recording started long after the call: what was recorded is all inside it.
    assert match_recording((0, 30 * MINUTE), {"a": (25 * MINUTE, 30 * MINUTE)}) == "a"


def test_the_caption_delay_is_estimated_and_corrected():
    for late in (-40_000, 0, 4_000, 75_000):
        delay = estimate_delay(_captions(late), SPEECH)
        assert abs(delay - late) <= 500, (late, delay)
        winners = name_speakers(_captions(late), SPEECH, (late, late + 130_000), delay)
        assert {speaker: winner.name for speaker, winner in winners.items()} == {"S1": "Alex", "S2": "Sam"}
        assert all(winner.share > 0.9 for winner in winners.values())


def test_a_name_needs_a_minimum_of_the_speakers_speech():
    turns = [Turn("Alex", 0, 4_000), Turn("Sam", 12_000, 20_000)]
    assert name_speakers(turns, SPEECH, (0, 130_000), 0) == {}
    # Only the speech inside the call counts: the same captions name the speaker of a short call.
    assert name_speakers(turns, SPEECH, (12_000, 27_000), 0)["S2"].name == "Sam"


def test_each_later_call_reports_where_it_begins():
    first, second = ((0, 10 * MINUTE), 0), ((12 * MINUTE, 20 * MINUTE), 0)
    assert split_points([first, second], 20 * MINUTE, 30_000) == [None, 11 * MINUTE]
    late = ((13 * MINUTE, 21 * MINUTE), MINUTE)
    assert split_points([first, late], 20 * MINUTE, 30_000) == [None, 11 * MINUTE]
    same_call = ((MINUTE, 10 * MINUTE), 0)
    assert split_points([first, same_call], 20 * MINUTE, 30_000) == [None, None]
    assert split_points([first, second], 11 * MINUTE + 10_000, 30_000) == [None, None]
