# ruff: noqa: S603 — ffmpeg from PATH, with arguments built here and no shell
"""Cut a recording's audio in two with the image's `ffmpeg`, for the split (`splits.py`).

Each part is re-encoded to the platform's format — Opus mono 16 kHz, 32 kbps, in Ogg
(docs/standards/code/formato-audio-upload.md) — so the cut is exact whatever container came in.
The same hygiene as the GPU worker's preprocessing (docs/standards/api/jobs-transcricao.md): the
container comes from the initial bytes in an allow list, ffmpeg gets an explicit `-f`, only the
`file` protocol and a `file:` input, and every process has a timeout.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

AUDIO_CUT_FAILED = "audio_cut_failed"
CONTENT_TYPE = "audio/ogg; codecs=opus"
# Ceiling of each ffmpeg: a base plus the part's duration (real time), capped.
FFMPEG_BASE_TIMEOUT_S = 300.0
FFMPEG_MAX_TIMEOUT_S = 4 * 3600.0
_STDERR_TAIL = 600
_HEAD_BYTES = 12
_WAV = "wav"
# The allowed containers: (position, magic bytes, ffmpeg demuxer). MPEG and ADTS come separately.
_MAGIC = (
    (0, b"OggS", "ogg"),
    (0, b"\x1a\x45\xdf\xa3", "matroska"),  # Matroska and WebM
    (4, b"ftyp", "mov"),  # MP4, MOV, M4A
    (0, b"RIFF", _WAV),  # with `WAVE` at position 8
    (0, b"fLaC", "flac"),
    (0, b"ID3", "mp3"),
)
_ENCODE = ("-vn", "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "32k")


class AudioCutError(Exception):
    """The audio could not be cut: the split fails with `audio_cut_failed`."""

    code = AUDIO_CUT_FAILED


def demuxer(path: Path) -> str:
    """The ffmpeg demuxer for the container from the initial bytes; `AudioCutError` outside the list."""
    with path.open("rb") as audio:
        head = audio.read(_HEAD_BYTES)
    for offset, magic, fmt in _MAGIC:
        if head[offset : offset + len(magic)] == magic and (fmt != _WAV or head[8:12] == b"WAVE"):
            return fmt
    if len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0:  # noqa: PLR2004 — MPEG sync
        # Layer 00 is the ADTS header (AAC); the others are MPEG audio (MP3).
        return "aac" if head[1] & 0x06 == 0 else "mp3"
    msg = f"container outside the allow list (initial bytes {head[:8].hex()})"
    raise AudioCutError(msg)


def _timeout(part_ms: int) -> float:
    return min(FFMPEG_BASE_TIMEOUT_S + part_ms / 1000, FFMPEG_MAX_TIMEOUT_S)


def _encode(source: Path, fmt: str, target: Path, window: list[str], part_ms: int) -> None:
    """Encode `window` (`-ss`/`-t` input options) of `source` into `target`."""
    command = [
        "ffmpeg", "-hide_banner", "-nostdin", "-y",
        *window, "-protocol_whitelist", "file", "-f", fmt, "-i", f"file:{source}",
        *_ENCODE, "-f", "ogg", f"file:{target}",
    ]  # fmt: skip
    timeout = _timeout(part_ms)
    try:
        done = subprocess.run(command, capture_output=True, text=True, check=False, timeout=timeout)
    except FileNotFoundError as exc:
        msg = "ffmpeg is not installed"
        raise AudioCutError(msg) from exc
    except subprocess.TimeoutExpired as exc:
        msg = f"ffmpeg exceeded {timeout:g} s"
        raise AudioCutError(msg) from exc
    if done.returncode != 0 or not target.exists() or target.stat().st_size == 0:
        msg = f"ffmpeg failed ({done.returncode}): {done.stderr.strip()[-_STDERR_TAIL:]}"
        raise AudioCutError(msg)


def cut(source: Path, at_ms: int, duration_ms: int, workdir: Path, *, keep_after: bool = True) -> list[Path]:
    """Cut `source` at `at_ms` into `part1.ogg` and, with `keep_after`, `part2.ogg` in `workdir`."""
    fmt = demuxer(source)
    first = workdir / "part1.ogg"
    _encode(source, fmt, first, ["-t", f"{at_ms / 1000:.3f}"], at_ms)
    if not keep_after:
        return [first]
    second = workdir / "part2.ogg"
    _encode(source, fmt, second, ["-ss", f"{at_ms / 1000:.3f}"], duration_ms - at_ms)
    return [first, second]
