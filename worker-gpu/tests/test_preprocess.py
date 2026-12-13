"""Preprocessing with the real ffmpeg, over synthetic audio (`lavfi`).

Without ffmpeg on PATH (the Windows workstation), these tests skip; on the host and in the image,
they run. Choosing the container from the initial bytes does not need ffmpeg and always runs.
"""

from __future__ import annotations

import shutil
import subprocess
import wave
from array import array
from typing import TYPE_CHECKING, Any

import pytest

from eclume_engines.base import TRANSIENT_FAILURE
from eclume_worker import preprocess as module
from eclume_worker.preprocess import (
    AUDIO_DECODE_FAILED,
    PREPROCESS_FAILED,
    WARN_RNNOISE_MODEL_MISSING,
    PreprocessError,
    demuxer,
    preprocess,
)

if TYPE_CHECKING:
    from pathlib import Path

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="no ffmpeg on PATH")

CONFIG: dict[str, Any] = {
    "denoise": {"enabled": True, "method": "afftdn", "strength": 0.6},
    "loudnorm": {"enabled": True, "target_lufs": -16, "true_peak_db": -1.5, "lra": 11},
    "trim_silence": {"enabled": True, "min_silence_s": 1, "threshold_db": -50},
    "split_channels": {"enabled": True},
}
# 2 s of silence, 3 s of synthetic speech (a tone with noise) and 2 s of silence.
SPEECH = (
    "anullsrc=r=44100:cl=mono:d=2[a];sine=f=300:r=44100:d=3,volume=0.5[b];"
    "anullsrc=r=44100:cl=mono:d=2[c];[a][b][c]concat=n=3:v=0:a=1"
)


def _make(path: Path, graph: str) -> Path:
    subprocess.run(  # noqa: S603
        ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-filter_complex", graph, "-c:a", "libopus", str(path)],  # noqa: S607
        check=True,
        capture_output=True,
    )
    return path


def _wav(path: Path) -> tuple[int, int, float]:
    with wave.open(str(path)) as audio:
        return audio.getnchannels(), audio.getframerate(), audio.getnframes() / audio.getframerate()


def _steps(result: Any) -> dict[str, dict[str, Any]]:
    return {step["step"]: step for step in result.steps}


@needs_ffmpeg
def test_trims_the_silence_and_converts_to_16k_mono(tmp_path: Path):
    src = _make(tmp_path / "speech.ogg", SPEECH)
    result = preprocess(src, tmp_path, CONFIG, None)
    (path,) = result.paths
    channels, rate, duration = _wav(path)
    assert (channels, rate) == (1, 16_000)
    assert duration == pytest.approx(3.0, abs=0.3)
    assert result.offset_ms == pytest.approx(2000, abs=150)
    # The duration is the original's, with the silences trimmed.
    assert result.duration_ms == pytest.approx(7000, abs=100)
    steps = _steps(result)
    assert steps["trim_silence"]["state"] == "done"
    assert (steps["loudnorm"]["state"], steps["denoise"]["params"]["method"]) == ("done", "afftdn")
    assert steps["split_channels"]["reason"] == "not_stereo"
    assert result.fallback is False
    assert result.ffmpeg_version
    assert result.info()["offset_ms"] == result.offset_ms
    # The pre-trim output stays whole, on the original's timeline.
    (full,) = result.full_paths
    assert full.name == "full.0.wav"
    assert _wav(full)[:2] == (1, 16_000)
    assert _wav(full)[2] == pytest.approx(7.0, abs=0.05)


@needs_ffmpeg
def test_without_the_rnnoise_model_uses_afftdn_with_a_warning(tmp_path: Path):
    src = _make(tmp_path / "speech.ogg", SPEECH)
    config = {**CONFIG, "denoise": {"enabled": True, "method": "rnnoise", "strength": 0.5}}
    result = preprocess(src, tmp_path, config, str(tmp_path / "does-not-exist.rnnn"))
    assert _steps(result)["denoise"]["params"]["method"] == "afftdn"
    assert result.warnings == [WARN_RNNOISE_MODEL_MISSING]


@needs_ffmpeg
def test_chain_failure_falls_back_to_format_only(tmp_path: Path):
    src = _make(tmp_path / "speech.ogg", SPEECH)
    broken = tmp_path / "broken.rnnn"
    broken.write_text("this is not a model")
    config = {**CONFIG, "denoise": {"enabled": True, "method": "rnnoise", "strength": 0.5}}
    result = preprocess(src, tmp_path, config, str(broken))
    assert result.fallback is True
    assert PREPROCESS_FAILED in result.warnings
    steps = _steps(result)
    assert steps["denoise"]["state"] == "failed"
    assert steps["denoise"]["error"]
    assert _wav(result.paths[0])[:2] == (1, 16_000)
    # No denoise, no rendition source.
    assert result.full_paths == []
    assert not list(tmp_path.glob("full.*.wav"))


@needs_ffmpeg
def test_two_source_stereo_splits_the_channels(tmp_path: Path):
    graph = (
        "anullsrc=r=44100:cl=mono:d=1,asplit[s1][s2];sine=f=300:r=44100:d=2[v1];sine=f=900:r=44100:d=2[v2];"
        "[s1][v1]concat=n=2:v=0:a=1[l];[s2][v2]concat=n=2:v=0:a=1[r];[l][r]join=inputs=2:channel_layout=stereo"
    )
    src = _make(tmp_path / "stereo.ogg", graph)
    result = preprocess(src, tmp_path, CONFIG, None)
    assert (result.split, result.channels, len(result.paths)) == (True, 2, 2)
    assert all(_wav(path)[:2] == (1, 16_000) for path in result.paths)
    # The same trim applies to both channels.
    assert len({round(_wav(path)[2], 2) for path in result.paths}) == 1
    # One whole file per channel, both on the original's timeline.
    assert [path.name for path in result.full_paths] == ["full.0.wav", "full.1.wav"]
    assert all(_wav(path)[2] == pytest.approx(3.0, abs=0.05) for path in result.full_paths)


@needs_ffmpeg
def test_duplicated_mono_does_not_split(tmp_path: Path):
    src = _make(tmp_path / "duplicated.ogg", SPEECH + ",pan=stereo|c0=c0|c1=c0")
    result = preprocess(src, tmp_path, CONFIG, None)
    assert (result.split, _steps(result)["split_channels"]["reason"]) == (False, "dual_mono")


@needs_ffmpeg
def test_everything_off_only_converts(tmp_path: Path):
    src = _make(tmp_path / "speech.ogg", SPEECH)
    result = preprocess(src, tmp_path, None, None)
    steps = _steps(result)
    assert {name: step["state"] for name, step in steps.items()} == {
        "resample": "done",
        "split_channels": "skipped",
        "highpass": "skipped",
        "denoise": "skipped",
        "loudnorm": "skipped",
        "trim_silence": "skipped",
        "compact_silence": "skipped",
    }
    assert result.offset_ms == 0
    assert _wav(result.paths[0])[2] == pytest.approx(7.0, abs=0.2)


HIGHPASS = {"highpass": {"enabled": True, "frequency_hz": 80}}


def _tone_db(path: Path) -> float:
    detect = ["-i", str(path), "-af", "volumedetect", "-f", "null", "-"]
    result = subprocess.run(  # noqa: S603
        ["ffmpeg", "-hide_banner", "-nostdin", *detect],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    )
    return float(module._MEAN_VOLUME.search(result.stderr).group(1))  # type: ignore[union-attr]


def test_highpass_filter_string_has_two_poles():
    assert module.highpass_filter(80) == "highpass=f=80:p=2"
    assert module.highpass_filter(100.5) == "highpass=f=100.5:p=2"


@needs_ffmpeg
def test_highpass_runs_before_noise_reduction_and_is_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    src = _make(tmp_path / "speech.ogg", SPEECH)
    chains: list[str] = []
    real_run = module._run

    def spy(*args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "-af" in args and "highpass" in args[args.index("-af") + 1]:
            chains.append(args[args.index("-af") + 1])
        return real_run(*args, **kwargs)

    monkeypatch.setattr(module, "_run", spy)
    result = preprocess(src, tmp_path, {**CONFIG, **HIGHPASS}, None)
    (chain,) = chains
    order = [chain.index(name) for name in ("aresample=48000", "highpass=f=80:p=2", "afftdn", "loudnorm")]
    assert order == sorted(order)
    steps = _steps(result)
    assert steps["highpass"] == {"step": "highpass", "state": "done", "params": {"frequency_hz": 80.0, "poles": 2}}
    assert list(steps).index("highpass") < list(steps).index("denoise")
    assert list(steps).index("split_channels") < list(steps).index("highpass")


@needs_ffmpeg
def test_highpass_absent_or_disabled_is_skipped(tmp_path: Path):
    src = _make(tmp_path / "speech.ogg", SPEECH)
    for config in (CONFIG, {**CONFIG, "highpass": {"enabled": False, "frequency_hz": 80}}):
        step = _steps(preprocess(src, tmp_path, config, None))["highpass"]
        assert (step["state"], step["reason"]) == ("skipped", "disabled")


@needs_ffmpeg
def test_highpass_is_failed_on_the_format_only_fallback(tmp_path: Path):
    src = _make(tmp_path / "speech.ogg", SPEECH)
    broken = tmp_path / "broken.rnnn"
    broken.write_text("this is not a model")
    config = {**CONFIG, **HIGHPASS, "denoise": {"enabled": True, "method": "rnnoise", "strength": 0.5}}
    result = preprocess(src, tmp_path, config, str(broken))
    assert result.fallback is True
    assert _steps(result)["highpass"]["state"] == "failed"


@needs_ffmpeg
def test_highpass_cuts_rumble_and_keeps_speech_band(tmp_path: Path):
    bare = {"trim_silence": {"enabled": False}}
    levels: dict[str, tuple[float, float]] = {}
    for name, frequency in (("low", 40), ("mid", 300)):
        src = _make(tmp_path / f"{name}.ogg", f"sine=f={frequency}:r=44100:d=3,volume=0.5")
        off = tmp_path / f"off-{name}"
        on = tmp_path / f"on-{name}"
        off.mkdir()
        on.mkdir()
        before = _tone_db(preprocess(src, off, bare, None).paths[0])
        after = _tone_db(preprocess(src, on, {**bare, **HIGHPASS}, None).paths[0])
        levels[name] = (before, after)
    assert levels["low"][0] - levels["low"][1] >= 10
    assert abs(levels["mid"][0] - levels["mid"][1]) <= 1


@needs_ffmpeg
def test_audio_that_does_not_open(tmp_path: Path):
    src = tmp_path / "junk.ogg"
    src.write_bytes(b"not audio" * 100)
    with pytest.raises(PreprocessError) as info:
        preprocess(src, tmp_path, CONFIG, None)
    assert info.value.code == AUDIO_DECODE_FAILED


@needs_ffmpeg
def test_trim_that_fails_on_one_channel_trims_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    graph = (
        "anullsrc=r=44100:cl=mono:d=2,asplit[s1][s2];sine=f=300:r=44100:d=2[v1];sine=f=900:r=44100:d=2[v2];"
        "[s1][v1]concat=n=2:v=0:a=1[l];[s2][v2]concat=n=2:v=0:a=1[r];[l][r]join=inputs=2:channel_layout=stereo"
    )
    src = _make(tmp_path / "stereo.ogg", graph)
    real_run = module._run
    trims: list[str] = []

    def second_trim_fails(*args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if any("atrim=" in arg for arg in args):
            trims.append(args[-1])
            if len(trims) == 2:
                return subprocess.CompletedProcess(args, 1, "", "simulated failure")
        return real_run(*args, **kwargs)

    monkeypatch.setattr(module, "_run", second_trim_fails)
    result = preprocess(src, tmp_path, CONFIG, None)
    assert len(trims) == 2
    assert (result.offset_ms, _steps(result)["trim_silence"]["state"]) == (0, "failed")
    # Both channels stay whole (4 s), and no temporary is left.
    assert [round(_wav(path)[2]) for path in result.paths] == [4, 4]
    assert not list(tmp_path.glob("*.trim.wav"))


COMPACT = {**CONFIG, "compact_silence": {"enabled": True, "threshold_db": -40, "min_silence_s": 3, "keep_s": 0.5}}
# 2 s of tone, 10 s of silence, 2 s of tone: one interior silence, nothing to trim at the edges.
GAP = (
    "sine=f=300:r=44100:d=2,volume=0.5[a];anullsrc=r=44100:cl=mono:d=10[b];"
    "sine=f=300:r=44100:d=2,volume=0.5[c];[a][b][c]concat=n=3:v=0:a=1"
)


def _onsets(path: Path) -> list[float]:
    """Where the tone comes back after each silence (s), measured on a processed WAV."""
    detect = ["-i", str(path), "-af", "silencedetect=noise=-40dB:d=0.3", "-f", "null", "-"]
    result = subprocess.run(  # noqa: S603
        ["ffmpeg", "-hide_banner", "-nostdin", *detect],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    )
    return [float(v) for v in module._SILENCE_END.findall(result.stderr)]


@needs_ffmpeg
def test_compacts_the_interior_silence_and_maps_back_to_the_original(tmp_path: Path):
    src = _make(tmp_path / "gap.ogg", GAP)
    reference_dir = tmp_path / "reference"
    reference_dir.mkdir()
    # The same chain without the compaction: the tone's onset in the original timeline.
    reference = preprocess(src, reference_dir, CONFIG, None)
    (original_onset,) = _onsets(reference.paths[0])
    original_onset_ms = reference.pieces()[0][1] + round(original_onset * 1000)

    result = preprocess(src, tmp_path, COMPACT, None)
    (path,) = result.paths
    # 2 s of tone, 0.5 s + 0.5 s of the silence and 2 s of tone.
    assert _wav(path)[2] == pytest.approx(5.0, abs=0.3)
    step = _steps(result)["compact_silence"]
    assert (step["state"], step["cuts"]) == ("done", 1)
    assert step["removed_ms"] == pytest.approx(9000, abs=300)
    assert step["params"] == {"threshold_db": -40, "min_silence_s": 3, "keep_s": 0.5}
    assert len(result.time_map) == 2
    (onset,) = _onsets(path)
    assert module.to_original(result.pieces(), round(onset * 1000)) == pytest.approx(original_onset_ms, abs=20)
    assert original_onset_ms == pytest.approx(12_000, abs=150)
    # The compacted file is short; the whole one keeps every second of the original.
    (full,) = result.full_paths
    assert _wav(full)[2] == pytest.approx(14.0, abs=0.05)
    # The duration stays the original's.
    assert result.duration_ms == pytest.approx(14_000, abs=100)
    assert not list(tmp_path.glob("*.compact.wav"))


@needs_ffmpeg
def test_split_channels_cut_only_where_every_channel_is_silent(tmp_path: Path):
    # Left: tone, 10 s of silence, tone. Right: tone, 4 s silence, tone, 4 s silence, tone.
    graph = (
        "sine=f=300:r=44100:d=2[l1];anullsrc=r=44100:cl=mono:d=10[l2];sine=f=300:r=44100:d=2[l3];"
        "[l1][l2][l3]concat=n=3:v=0:a=1[l];"
        "sine=f=900:r=44100:d=2[r1];anullsrc=r=44100:cl=mono:d=4[r2];sine=f=900:r=44100:d=2[r3];"
        "anullsrc=r=44100:cl=mono:d=4[r4];sine=f=900:r=44100:d=2[r5];"
        "[r1][r2][r3][r4][r5]concat=n=5:v=0:a=1[r];[l][r]join=inputs=2:channel_layout=stereo"
    )
    src = _make(tmp_path / "stereo.ogg", graph)
    result = preprocess(src, tmp_path, COMPACT, None)
    assert result.split is True
    step = _steps(result)["compact_silence"]
    # Two 4 s silences shared by both channels, each down to 1 s: 14 s become 8 s.
    assert (step["state"], step["cuts"]) == ("done", 2)
    durations = [_wav(path)[2] for path in result.paths]
    assert durations[0] == pytest.approx(8.0, abs=0.3)
    assert len({round(d, 2) for d in durations}) == 1
    assert len(result.time_map) == 3
    assert not list(tmp_path.glob("*.compact.wav"))


@needs_ffmpeg
def test_compaction_that_fails_on_one_channel_compacts_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    graph = (
        "sine=f=300:r=44100:d=2[l1];anullsrc=r=44100:cl=mono:d=10[l2];sine=f=300:r=44100:d=2[l3];"
        "[l1][l2][l3]concat=n=3:v=0:a=1[l];"
        "sine=f=900:r=44100:d=2[r1];anullsrc=r=44100:cl=mono:d=10[r2];sine=f=900:r=44100:d=2[r3];"
        "[r1][r2][r3]concat=n=3:v=0:a=1[r];[l][r]join=inputs=2:channel_layout=stereo"
    )
    src = _make(tmp_path / "stereo.ogg", graph)
    real_copy = module._copy_frames
    compactions: list[Path] = []

    def second_compaction_fails(source: Path, target: Path, kept: list[tuple[int, int]]) -> None:
        compactions.append(target)
        real_copy(source, target, kept)
        if len(compactions) == 2:
            raise OSError("simulated failure")

    monkeypatch.setattr(module, "_copy_frames", second_compaction_fails)
    result = preprocess(src, tmp_path, COMPACT, None)
    assert len(compactions) == 2
    step = _steps(result)["compact_silence"]
    assert (step["state"], step["error"]) == ("failed", "simulated failure")
    assert result.time_map == []
    # Both channels stay whole (14 s), and no temporary is left.
    assert [round(_wav(path)[2]) for path in result.paths] == [14, 14]
    assert not list(tmp_path.glob("*.compact.wav"))


def _indexed_wav(path: Path, samples: int) -> Path:
    """A 16 kHz mono pcm_s16le WAV whose sample `i` holds `i` (wrapped to int16): its position."""
    data = array("h", ((i + 32_768) % 65_536 - 32_768 for i in range(samples)))
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16_000)
        audio.writeframes(data.tobytes())
    return path


def _samples(path: Path) -> array[int]:
    with wave.open(str(path)) as audio:
        assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (1, 2, 16_000)
        return array("h", audio.readframes(audio.getnframes()))


def test_keep_only_copies_exactly_the_kept_frames_over_a_thousand_cuts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Regression: hundreds of cuts made the ffmpeg `aselect` graph run out of memory. 1200 cuts over
    # two channels, a file whose last frame is short, and a small chunk so every range spans chunks.
    frames, last = 6000, 70
    samples = (frames - 1) * module._FRAME_SAMPLES + last
    kept = [(5 * n, 5 * n + 3) for n in range(frames // 5 - 1)] + [(frames - 4, frames)]
    paths = [_indexed_wav(tmp_path / f"pre.{n}.wav", samples) for n in range(2)]
    original = _samples(paths[0])
    monkeypatch.setattr(module, "_COPY_CHUNK_SAMPLES", 100)

    assert len(kept) - 1 >= 1000  # cuts are the gaps between kept ranges
    assert module._keep_only(paths, kept) is None

    expected = array("h")
    for first, end in kept:
        expected.extend(original[first * module._FRAME_SAMPLES : end * module._FRAME_SAMPLES])
    kept_frames = sum(end - first for first, end in kept)
    assert len(expected) == (kept_frames - 1) * module._FRAME_SAMPLES + last
    for path in paths:
        with wave.open(str(path)) as audio:
            assert audio.getnframes() == len(expected)
        assert _samples(path) == expected
    assert not list(tmp_path.glob("*.compact.wav"))


def test_keep_only_that_fails_leaves_the_originals_and_no_temporary(tmp_path: Path):
    paths = [_indexed_wav(tmp_path / "pre.0.wav", 1600), tmp_path / "pre.1.wav"]
    paths[1].write_bytes(b"not a wav")
    error = module._keep_only(paths, [(0, 5)])
    assert error
    assert len(_samples(paths[0])) == 1600
    assert paths[1].read_bytes() == b"not a wav"
    assert not list(tmp_path.glob("*.compact.wav"))


def test_kept_frames_cut_each_long_silence_down_to_keep_per_side():
    # 20 s of audio (2000 frames of 10 ms); silences of 10 s, 2 s (too short) and 4 s up to the end.
    kept, cuts = module._kept_frames([(2.0, 12.0), (13.0, 15.0), (16.0, 20.0)], 3.0, 0.5, 2000)
    assert (kept, cuts) == ([(0, 250), (1150, 1650), (1950, 2000)], 2)
    # Nothing long enough: one piece, no cut.
    assert module._kept_frames([(1.0, 2.0)], 3.0, 0.5, 2000) == ([(0, 2000)], 0)
    # A leading silence (no trim) is cut down too.
    assert module._kept_frames([(0.0, 5.0)], 3.0, 0.5, 2000) == ([(0, 50), (450, 2000)], 1)


def test_intersection_keeps_only_the_shared_silence():
    left = [(2.0, 12.0)]
    right = [(2.0, 6.0), (8.0, 14.0)]
    assert module._intersect(left, right) == [(2.0, 6.0), (8.0, 12.0)]
    assert module._intersect(left, []) == []


def test_to_original_maps_through_the_piece_a_time_falls_in():
    pieces = [(0, 2000), (2500, 11_500)]
    assert module.to_original(pieces, 0) == 2000
    assert module.to_original(pieces, 2499) == 4499
    # Exactly on a cut boundary: the piece that starts there.
    assert module.to_original(pieces, 2500) == 11_500
    assert module.to_original(pieces, 3000) == 12_000


ACCEPTED = {
    "ogg": b"OggS\x00\x02" + bytes(6),
    "webm": b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\xf7\x81",
    "m4a": b"\x00\x00\x00\x20ftypM4A ",
    "mov": b"\x00\x00\x00\x14ftypqt  ",
    "wav": b"RIFF\x24\x08\x00\x00WAVE",
    "flac": b"fLaC\x00\x00\x00\x22" + bytes(4),
    "mp3-id3": b"ID3\x04\x00\x00" + bytes(6),
    "mp3": b"\xff\xfb\x90\x64" + bytes(8),
    "aac": b"\xff\xf1\x50\x80" + bytes(8),
}
DEMUXER = {
    "ogg": "ogg",
    "webm": "matroska",
    "m4a": "mov",
    "mov": "mov",
    "wav": "wav",
    "flac": "flac",
    "mp3-id3": "mp3",
    "mp3": "mp3",
    "aac": "aac",
}
REFUSED = {
    "hls": b"#EXTM3U\n#EXT-X-VERSION:3\nhttp://example.test/a.ts\n",
    "concat": b"ffconcat version 1.0\nfile /etc/passwd\n",
    "sdp": b"v=0\no=- 0 0 IN IP4 127.0.0.1\nm=audio 5004 RTP/AVP 96\n",
    "riff-avi": b"RIFF\x00\x00\x00\x00AVI LIST",
    "unknown": b"not audio" * 10,
    "empty": b"",
}


@pytest.mark.parametrize("name", ACCEPTED)
def test_allowed_container_picks_the_demuxer_from_the_bytes(tmp_path: Path, name: str):
    src = tmp_path / "audio.bin"
    src.write_bytes(ACCEPTED[name])
    assert demuxer(src) == DEMUXER[name]


@pytest.mark.parametrize("name", REFUSED)
def test_container_outside_the_list_is_refused_before_ffmpeg(
    tmp_path: Path, name: str, monkeypatch: pytest.MonkeyPatch
):
    src = tmp_path / "audio.ogg"
    src.write_bytes(REFUSED[name])

    def no_subprocess(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("ffmpeg must not see a refused container")

    monkeypatch.setattr(module.subprocess, "run", no_subprocess)
    with pytest.raises(PreprocessError) as info:
        preprocess(src, tmp_path, CONFIG, None)
    assert info.value.code == AUDIO_DECODE_FAILED
    assert "lista permitida" in info.value.message


def test_timeout_grows_with_the_duration_up_to_the_ceiling():
    assert module._timeout(60_000) == module.FFMPEG_BASE_TIMEOUT_S + 60
    assert module._timeout(None) == module.FFMPEG_MAX_TIMEOUT_S
    assert module._timeout(10 * 3600 * 1000) == module.FFMPEG_MAX_TIMEOUT_S


def test_ffmpeg_that_exceeds_the_timeout_fails(monkeypatch: pytest.MonkeyPatch):
    def slow(*args: Any, **kwargs: Any) -> None:
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(module.subprocess, "run", slow)
    result = module._run("-i", "x", timeout=5)
    assert result.returncode != 0
    assert "tempo limite" in result.stderr


@needs_ffmpeg
def test_input_carries_demuxer_and_protocol_whitelist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    src = _make(tmp_path / "speech.ogg", SPEECH)
    calls: list[list[str]] = []
    real_run = subprocess.run

    def spy(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        assert kwargs.get("timeout")
        return real_run(command, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", spy)
    preprocess(src, tmp_path, CONFIG, None)
    inputs = [c for c in calls if c[0] in {"ffmpeg", "ffprobe"} and "-version" not in c]
    assert inputs
    for command in inputs:
        assert command[command.index("-protocol_whitelist") + 1] == "file"
        assert command[command.index("-f") + 1] in {"ogg", "wav"}


@pytest.mark.parametrize(
    ("returncode", "stderr", "code"),
    [
        (-9, "", "transient_failure"),
        (-1, "tempo limite de 60 s esgotado", "transient_failure"),
        (1, "av_interleaved_write_frame(): No space left on device", "transient_failure"),
        (1, "Invalid data found when processing input", AUDIO_DECODE_FAILED),
    ],
    ids=["killed", "timeout", "disk-full", "broken-file"],
)
def test_ffmpeg_failing_even_just_converting_is_classified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int, stderr: str, code: str
):
    monkeypatch.setattr(module, "demuxer", lambda _src: "ogg")
    monkeypatch.setattr(module, "probe", lambda _src, _fmt: (1, 1000))
    monkeypatch.setattr(
        module, "_render", lambda *args, **_kwargs: subprocess.CompletedProcess(args, returncode, "", stderr)
    )
    with pytest.raises(PreprocessError) as info:
        preprocess(tmp_path / "audio.ogg", tmp_path, {}, None)
    assert info.value.code == code


def test_the_transient_code_matches_the_engines():
    assert module.TRANSIENT_FAILURE == TRANSIENT_FAILURE
