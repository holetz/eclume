"""The listening rendition: the gain plan on synthetic levels and turns."""

from __future__ import annotations

import itertools

import pytest

from eclume_engines import Turn
from eclume_worker.listening import (
    MAX_GAIN_DB,
    RAMP_MS,
    STEP_MS,
    GainPlan,
    Span,
    TurnGain,
    envelope,
    map_turns,
    noise_gate,
    plan_gains,
)

NOISE_DB = -60.0


def _levels(*runs: tuple[int, float]) -> list[float]:
    """Frame levels from `(frames, level_db)` runs."""
    return [level for count, level in runs for _ in range(count)]


def test_turns_without_cuts_shift_by_the_trim_offset():
    spans = map_turns([Turn(0.5, 1.25, "SPEAKER_00")], [(0, 2000)])
    assert spans == [Span(2500, 3250, "SPEAKER_00")]


def test_a_turn_across_a_compaction_cut_splits_at_the_cut():
    # Processed 0 to 1 s is original 0 to 1 s; processed 1 s onward is original 5 s onward (4 s of silence removed).
    pieces = [(0, 0), (1000, 5000)]
    spans = map_turns([Turn(0.5, 1.5, "SPEAKER_01"), Turn(1.6, 2.0, "SPEAKER_00")], pieces)
    assert spans == [
        Span(500, 1000, "SPEAKER_01"),
        Span(5000, 5500, "SPEAKER_01"),
        Span(5600, 6000, "SPEAKER_00"),
    ]


def test_the_gate_sits_above_the_tenth_percentile():
    levels = _levels((10, NOISE_DB), (90, -20.0))
    assert noise_gate(levels) == NOISE_DB + 6


def test_the_quieter_speaker_is_brought_to_the_louder_ones_median():
    # 0 to 2 s speaker A at -20, 2 to 4 s speaker B at -27, 4 to 5 s only noise, as a B turn.
    levels = _levels((20, -20.0), (20, -27.0), (10, NOISE_DB))
    spans = [Span(0, 2000, "A"), Span(2000, 4000, "B"), Span(4000, 5000, "B")]
    plan = plan_gains(levels, spans)
    assert plan.target_db == pytest.approx(-20.0)
    gains = [turn.gain_db for turn in plan.turns]
    assert gains == pytest.approx([0.0, 7.0, 0.0])
    # The noise-only turn has no level and keeps 0 dB.
    assert plan.turns[2].level_db is None
    assert (plan.gained_turns, plan.max_gain_db) == (1, pytest.approx(7.0))


def test_the_lift_is_capped_and_a_loud_turn_comes_down():
    # A at -20 (median of -20, -20, -14), one B turn at -40 (20 dB down).
    levels = _levels((10, -20.0), (10, -20.0), (10, -14.0), (10, -40.0), (10, NOISE_DB))
    spans = [Span(0, 1000, "A"), Span(1000, 2000, "A"), Span(2000, 3000, "A"), Span(3000, 4000, "B")]
    gains = [turn.gain_db for turn in plan_gains(levels, spans).turns]
    assert gains == pytest.approx([0.0, 0.0, -6.0, MAX_GAIN_DB])


def test_frames_below_the_gate_do_not_count_toward_a_turn():
    # A turn with half pause: its level is its speech, not the mean with the pause.
    levels = _levels((10, NOISE_DB), (10, -20.0), (10, NOISE_DB), (10, -30.0))
    spans = [Span(1000, 2000, "A"), Span(2000, 4000, "B")]
    plan = plan_gains(levels, spans)
    assert [turn.level_db for turn in plan.turns] == pytest.approx([-20.0, -30.0])


def test_without_turns_nothing_is_gained():
    plan = plan_gains(_levels((10, NOISE_DB), (10, -20.0)), [])
    assert (plan.target_db, plan.turns, plan.max_gain_db) == (None, [], 0.0)
    assert envelope(plan, 2000) == [0.0] * (2000 // STEP_MS)


def _plan(*turns: tuple[int, int, float]) -> GainPlan:
    return GainPlan(-50.0, -20.0, [TurnGain(Span(start, end, "X"), -30.0, gain) for start, end, gain in turns])


def test_the_envelope_holds_each_gain_and_ramps_linearly():
    gains = envelope(_plan((1000, 3000, 12.0)), 4000)
    assert len(gains) == 4000 // STEP_MS
    at = lambda ms: gains[ms // STEP_MS]  # noqa: E731 — short local lookup
    assert at(0) == 0.0
    assert at(500) == 0.0
    assert at(2000) == pytest.approx(12.0)
    assert at(3500) == 0.0
    # The ramp is RAMP_MS long (15 steps), centred on the change, and linear.
    half = RAMP_MS // STEP_MS // 2
    ramp = gains[1000 // STEP_MS - half : 1000 // STEP_MS + half + 1]
    assert len(ramp) * STEP_MS == RAMP_MS
    assert ramp[0] == pytest.approx(12.0 / 15)
    assert ramp[-1] == pytest.approx(12.0)
    steps = [b - a for a, b in itertools.pairwise(ramp)]
    assert steps == pytest.approx([12.0 / 15] * len(steps))


def test_where_turns_overlap_the_smaller_gain_wins():
    gains = envelope(_plan((0, 2000, 8.0), (1000, 3000, 2.0)), 3000)
    assert gains[500 // STEP_MS] == pytest.approx(8.0)
    assert gains[1500 // STEP_MS] == pytest.approx(2.0)
    assert gains[2500 // STEP_MS] == pytest.approx(2.0)
