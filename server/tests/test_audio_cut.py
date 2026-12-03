# ruff: noqa: S603, S607 — ffmpeg from PATH, to generate and measure the test audio
"""The split's cut: exact durations, the platform's format, the discarded tail and the allow list."""

from __future__ import annotations

import shutil
import subprocess
import wave
from typing import TYPE_CHECKING

import pytest

from eclume_server.audio_cut import AUDIO_CUT_FAILED, AudioCutError, cut, demuxer

if TYPE_CHECKING:
    from pathlib import Path

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not on PATH")
SECONDS = 90
AT_MS = 40_000
TOLERANCE_S = 0.5


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-y", *args], check=True, capture_output=True)


def _tone(tmp_path: Path) -> Path:
    """A 90 s tone in Ogg Opus, like the desktop's recordings."""
    source = tmp_path / "source.ogg"
    _ffmpeg(
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={SECONDS}", "-c:a", "libopus", "-b:a", "24k", str(source)
    )
    return source


def _seconds(path: Path, tmp_path: Path) -> float:
    """The decoded duration, counted in WAV frames."""
    decoded = tmp_path / f"{path.stem}.wav"
    _ffmpeg("-i", str(path), "-ac", "1", "-ar", "16000", str(decoded))
    with wave.open(str(decoded)) as audio:
        return audio.getnframes() / audio.getframerate()


def _opus_head(path: Path) -> tuple[int, int]:
    """Channels and input rate of the `OpusHead` (the 16 kHz live there, not in the decoded rate)."""
    data = path.read_bytes()
    head = data.index(b"OpusHead")
    return data[head + 9], int.from_bytes(data[head + 12 : head + 16], "little")


@needs_ffmpeg
def test_cut_gives_two_parts_of_the_right_length_in_the_platform_format(tmp_path: Path) -> None:
    source = _tone(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    first, second = cut(source, AT_MS, SECONDS * 1000, work)
    assert abs(_seconds(first, tmp_path) - AT_MS / 1000) < TOLERANCE_S
    assert abs(_seconds(second, tmp_path) - (SECONDS - AT_MS / 1000)) < TOLERANCE_S
    for part in (first, second):
        assert part.read_bytes()[:4] == b"OggS"
        assert _opus_head(part) == (1, 16_000)


@needs_ffmpeg
def test_discarding_the_tail_gives_only_the_first_part(tmp_path: Path) -> None:
    source = _tone(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    parts = cut(source, AT_MS, SECONDS * 1000, work, keep_after=False)
    assert [part.name for part in parts] == ["part1.ogg"]
    assert not (work / "part2.ogg").exists()


@needs_ffmpeg
def test_undecodable_audio_in_an_allowed_container_fails_the_cut(tmp_path: Path) -> None:
    broken = tmp_path / "broken.ogg"
    broken.write_bytes(b"OggS" + b"\x00" * 200)
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(AudioCutError) as raised:
        cut(broken, AT_MS, SECONDS * 1000, work)
    assert raised.value.code == AUDIO_CUT_FAILED


def test_a_container_outside_the_allow_list_is_refused_before_ffmpeg(tmp_path: Path) -> None:
    playlist = tmp_path / "list.m3u8"
    playlist.write_text("#EXTM3U\nfile:///etc/passwd\n", encoding="utf-8")
    with pytest.raises(AudioCutError, match="allow list"):
        demuxer(playlist)
