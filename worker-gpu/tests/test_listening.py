"""The listening rendition: the gain plan on synthetic levels and turns, and the render with ffmpeg.

The render tests use synthetic `lavfi` audio and skip without ffmpeg on PATH.
"""

from __future__ import annotations

import itertools
import math
import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest

from eclume_engines import Turn
from eclume_worker.listening import (
    BITRATE_KBPS,
    FRAME_MS,
    MAX_GAIN_DB,
    RAMP_MS,
    STEP_MS,
    TARGET_LUFS,
    GainPlan,
    RenditionError,
    Span,
    TurnGain,
    band_levels,
    envelope,
    map_turns,
    measure,
    noise_gate,
    plan_gains,
    render,
)

if TYPE_CHECKING:
    from pathlib import Path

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


# -- the render, with the real ffmpeg over synthetic audio -------------------------------------

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="no ffmpeg on PATH")

# Two speech-band "speakers" over hiss, on a 12 s timeline: A (500 Hz) and B (1 kHz, 7 dB down)
# alternate, then one B turn 20 dB below A, then a turn with only the hiss, then hiss outside turns.
TWO_SPEAKERS = (
    "sine=f=500:r=16000:d=2,volume=-14dB[a1];sine=f=1000:r=16000:d=2,volume=-21dB[b1];"
    "sine=f=500:r=16000:d=2,volume=-14dB[a2];sine=f=1000:r=16000:d=2,volume=-21dB[b2];"
    "sine=f=1000:r=16000:d=1,volume=-34dB[b3];anullsrc=r=16000:cl=mono:d=3[s];"
    "[a1][b1][a2][b2][b3][s]concat=n=6:v=0:a=1[v];anoisesrc=r=16000:c=white:a=0.001:d=12:seed=7[n];"
    "[v][n]amerge=inputs=2,pan=mono|c0=c0+c1"
)
TURNS = [
    Turn(0.0, 2.0, "SPEAKER_00"),
    Turn(2.0, 4.0, "SPEAKER_01"),
    Turn(4.0, 6.0, "SPEAKER_00"),
    Turn(6.0, 8.0, "SPEAKER_01"),
    Turn(8.0, 9.0, "SPEAKER_01"),
    Turn(9.0, 10.5, "SPEAKER_01"),
]
SHARED_HIGHPASS = [{"step": "highpass", "state": "done", "params": {"frequency_hz": 80, "poles": 2}}]
# Turn interiors, clear of the ramps.
A_MS, B_MS, QUIET_MS, NOISE_MS = (4300, 5700), (6300, 7700), (8300, 8700), (9300, 10200)


def _make_wav(path: Path, graph: str) -> Path:
    subprocess.run(  # noqa: S603
        ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-filter_complex", graph, "-c:a", "pcm_s16le", str(path)],  # noqa: S607
        check=True,
        capture_output=True,
    )
    return path


def _window(levels: list[float], window: tuple[int, int]) -> float:
    frames = levels[window[0] // FRAME_MS : window[1] // FRAME_MS]
    return 10 * math.log10(sum(10 ** (level / 10) for level in frames) / len(frames))


def _relative(levels: list[float]) -> dict[str, float]:
    """Each window's level relative to speaker A's turn."""
    a = _window(levels, A_MS)
    return {name: _window(levels, ms) - a for name, ms in (("b", B_MS), ("quiet", QUIET_MS), ("noise", NOISE_MS))}


@needs_ffmpeg
def test_the_rendition_levels_the_speakers_and_keeps_the_timeline(tmp_path: Path):
    full = _make_wav(tmp_path / "full.0.wav", TWO_SPEAKERS)
    target = tmp_path / "listening.ogg"
    record = render([full], TURNS, [(0, 0)], SHARED_HIGHPASS, target, duration_ms=12_000)

    before = _relative(band_levels(full, timeout=60))
    after = _relative(band_levels(target, "ogg", timeout=60))
    assert before["b"] == pytest.approx(-7.0, abs=0.5)
    # The speaker gap closes.
    assert abs(after["b"]) <= 1.0
    # A turn 20 dB down is lifted by exactly the cap.
    assert before["quiet"] == pytest.approx(-20.0, abs=0.5)
    assert after["quiet"] - before["quiet"] == pytest.approx(MAX_GAIN_DB, abs=0.5)
    # The noise-only turn keeps its level.
    assert after["noise"] == pytest.approx(before["noise"], abs=1.0)

    out = measure(target, timeout=60)
    assert out["lufs"] == pytest.approx(TARGET_LUFS, abs=1.0)
    assert out["true_peak_db"] <= -1.0
    # The original's timeline: no trim, no compaction, within one 20 ms Opus frame.
    assert abs(out["duration_ms"] - 12_000) <= 20
    assert record == {
        "ms": record["ms"],
        "duration_ms": out["duration_ms"],
        "lufs": pytest.approx(out["lufs"], abs=0.1),
        "true_peak_db": pytest.approx(out["true_peak_db"], abs=0.1),
        "bitrate_kbps": BITRATE_KBPS,
        "turns": 6,
        "gained_turns": 3,
        "max_gain_db": MAX_GAIN_DB,
        "split": False,
        "highpass": "shared",
    }


@needs_ffmpeg
def test_measure_reports_each_speakers_level(tmp_path: Path):
    full = _make_wav(tmp_path / "full.0.wav", TWO_SPEAKERS)
    spans = map_turns(TURNS[:4], [(0, 0)])
    speakers = measure(full, "wav", spans, timeout=60)["speakers"]
    assert speakers["SPEAKER_00"] - speakers["SPEAKER_01"] == pytest.approx(7.0, abs=0.5)


@needs_ffmpeg
def test_without_turns_the_rendition_is_only_normalized_and_adds_the_highpass(tmp_path: Path):
    full = _make_wav(tmp_path / "full.0.wav", TWO_SPEAKERS)
    target = tmp_path / "listening.ogg"
    record = render([full], [], [(0, 0)], [{"step": "highpass", "state": "skipped"}], target, duration_ms=12_000)
    assert (record["turns"], record["gained_turns"], record["max_gain_db"]) == (0, 0, 0.0)
    assert record["highpass"] == "added"
    assert record["lufs"] == pytest.approx(TARGET_LUFS, abs=1.0)
    # The speaker gap stays.
    assert _relative(band_levels(target, "ogg", timeout=60))["b"] == pytest.approx(-7.0, abs=1.0)


@needs_ffmpeg
def test_split_channels_mix_to_mono_without_per_turn_gain(tmp_path: Path):
    left = _make_wav(tmp_path / "full.0.wav", "sine=f=500:r=16000:d=3,volume=-14dB")
    right = _make_wav(tmp_path / "full.1.wav", "sine=f=1000:r=16000:d=3,volume=-21dB")
    target = tmp_path / "listening.ogg"
    record = render([left, right], TURNS, [(0, 0)], SHARED_HIGHPASS, target, duration_ms=3000)
    assert (record["split"], record["turns"], record["gained_turns"]) == (True, 0, 0)
    assert record["lufs"] == pytest.approx(TARGET_LUFS, abs=1.0)
    assert abs(record["duration_ms"] - 3000) <= 20


@needs_ffmpeg
def test_loud_peaks_are_limited_and_the_loudness_still_reaches_the_target(tmp_path: Path):
    # A quiet tone with a loud burst each second: the gain to the target alone would push the bursts
    # far above full scale.
    full = _make_wav(
        tmp_path / "full.0.wav",
        "aevalsrc='0.05*sin(2*PI*220*t)+if(lt(mod(t\\,1)\\,0.01)\\,0.3*sin(2*PI*1000*t)\\,0)':s=16000:d=6",
    )
    target = tmp_path / "listening.ogg"
    record = render([full], [], [(0, 0)], SHARED_HIGHPASS, target, duration_ms=6000)
    assert record["true_peak_db"] <= -1.0
    assert record["lufs"] == pytest.approx(TARGET_LUFS, abs=1.0)


@needs_ffmpeg
def test_a_silent_source_keeps_its_level(tmp_path: Path):
    full = _make_wav(tmp_path / "full.0.wav", "anullsrc=r=16000:cl=mono:d=2")
    target = tmp_path / "listening.ogg"
    record = render([full], [], [(0, 0)], SHARED_HIGHPASS, target, duration_ms=2000)
    assert abs(record["duration_ms"] - 2000) <= 20


@needs_ffmpeg
def test_an_undecodable_source_raises(tmp_path: Path):
    broken = tmp_path / "full.0.wav"
    broken.write_bytes(b"RIFF\x00\x00\x00\x00WAVEnot audio")
    with pytest.raises(RenditionError):
        render([broken], [], [(0, 0)], SHARED_HIGHPASS, tmp_path / "listening.ogg", duration_ms=1000)
