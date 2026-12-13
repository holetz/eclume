# ruff: noqa: S603, S607 — ffmpeg and ffprobe from PATH, with arguments built here and no shell
"""Audio preprocessing before the ASR, with the image's `ffmpeg`.

The configuration arrives in `options.preprocess` (the platform's `preprocessing` block). The order
is fixed: split channels (only two-source stereo), 48 kHz, a 2-pole high-pass (rumble and handling
noise), noise reduction, loudness normalization and 16 kHz mono at the end; then, trimming the silence at the start and at the end, and compacting
the long silences in between, both measured already normalized. The processed audio the ASR hears
lives only in the working directory, and the time map (trim offset plus compaction cuts) takes the
time marks back to the original's timeline. Before the trim, each chain output is kept whole as
`full.N.wav` (`PreprocessResult.full_paths`): denoised and normalized on the original's timeline,
it is where the listening rendition starts (`listening.py`). The bucket keeps the original
untouched, beside the rendition, never replaced by it. Contract in
docs/standards/api/jobs-transcricao.md.

The container is chosen from the initial bytes, in an allow list, and reaches `ffprobe` and
`ffmpeg` with an explicit `-f` and `-protocol_whitelist file`: ffmpeg never guesses the format, so
HLS playlists, `concat`, SDP and the like open nothing beyond the file itself. Every process has a
timeout.
"""

from __future__ import annotations

import bisect
import json
import math
import re
import shutil
import subprocess
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

AUDIO_DECODE_FAILED = "audio_decode_failed"
# The host interrupted ffmpeg (a signal, the timeout, a full disk): not the file's fault, retrying tends to fix it.
TRANSIENT_FAILURE = "transient_failure"
PREPROCESS_FAILED = "preprocess_failed"
WARN_RNNOISE_MODEL_MISSING = "rnnoise_model_missing"
SAMPLE_RATE = 16_000
# Difference between the channels below this: it is the same signal in both (duplicated mono).
DUAL_MONO_DB = -60.0
_STDERR_TAIL = 600
# Tolerance (s) for a silence to "start at the start" or "end at the end".
_EDGE_S = 0.05
# Compaction works on frames of this many samples (10 ms at 16 kHz): cuts land on that grid, so the
# time map is exact and the kept frames are copied whole by index.
_FRAME_SAMPLES = 160
_FRAME_MS = _FRAME_SAMPLES * 1000 // SAMPLE_RATE
# The most samples the compaction reads at once (2 MB of pcm_s16le).
_COPY_CHUNK_SAMPLES = 1 << 20

_SILENCE_START = re.compile(r"silence_start: (-?[\d.]+)")
_SILENCE_END = re.compile(r"silence_end: (-?[\d.]+)")
_MEAN_VOLUME = re.compile(r"mean_volume: (-?[\d.]+|-inf) dB")

PROBE_TIMEOUT_S = 60.0
# Ceiling of each ffmpeg: a base plus the audio duration (real time), or the maximum if it is unknown.
FFMPEG_BASE_TIMEOUT_S = 300.0
FFMPEG_MAX_TIMEOUT_S = 4 * 3600.0
_HEAD_BYTES = 12
# The processed audio in the working directory is always a WAV generated here.
_WAV = "wav"
# The allowed containers: (position, magic bytes, ffmpeg demuxer). MPEG and ADTS come separately.
_MAGIC = (
    (0, b"OggS", "ogg"),
    (0, b"\x1a\x45\xdf\xa3", "matroska"),  # Matroska e WebM
    (4, b"ftyp", "mov"),  # MP4, MOV, M4A
    (0, b"RIFF", _WAV),  # with `WAVE` at position 8
    (0, b"fLaC", "flac"),
    (0, b"ID3", "mp3"),
)


class PreprocessError(Exception):
    """The audio does not open even when only converted: the job fails with `audio_decode_failed`, or `transient_failure`."""

    def __init__(self, message: str, code: str = AUDIO_DECODE_FAILED) -> None:
        """Message with the tail of ffmpeg's stderr; `code` is `transient_failure` when the host interrupted ffmpeg."""
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class PreprocessResult:
    """The files for the ASR (one per separated channel) and what was done, for the `engine_info`."""

    paths: list[Path]
    offset_ms: int
    channels: int
    split: bool
    fallback: bool
    steps: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    ms: int = 0
    ffmpeg_version: str | None = None
    # The duration of the original (ffprobe), the one the user hears; `None` if the container does not state it.
    duration_ms: int | None = None
    # Ordered pieces `(processed_start_ms, original_start_ms)`: the trim offset and the compaction cuts.
    # Empty means a single piece starting at `offset_ms`.
    time_map: list[tuple[int, int]] = field(default_factory=list)
    # The duration of the processed audio the ASR hears (ms).
    processed_ms: int | None = None
    # The chain's output before the trim and the compaction, one per path, on the original's
    # timeline; empty on the format-only fallback (no denoise, no normalization).
    full_paths: list[Path] = field(default_factory=list)

    def pieces(self) -> list[tuple[int, int]]:
        """The time map, never empty: without cuts, one piece at the trim offset."""
        return self.time_map or [(0, self.offset_ms)]

    def info(self) -> dict[str, Any]:
        """O `engine_info.preprocess`."""
        return {
            "steps": self.steps,
            "ms": self.ms,
            "offset_ms": self.offset_ms,
            "processed_ms": self.processed_ms,
            "channels": self.channels,
            "split": self.split,
            "fallback": self.fallback,
            "warnings": self.warnings,
            "ffmpeg_version": self.ffmpeg_version,
        }


def to_original(pieces: list[tuple[int, int]], ms: int) -> int:
    """A processed time (ms) in the original timeline: through the last piece starting at or before it."""
    index = bisect.bisect_right([start for start, _ in pieces], ms) - 1
    processed_start, original_start = pieces[max(index, 0)]
    return original_start + ms - processed_start


def demuxer(path: Path) -> str:
    """The ffmpeg demuxer for the container from the initial bytes; `PreprocessError` outside the list."""
    with path.open("rb") as audio:
        head = audio.read(_HEAD_BYTES)
    for offset, magic, fmt in _MAGIC:
        if head[offset : offset + len(magic)] == magic and (fmt != _WAV or head[8:12] == b"WAVE"):
            return fmt
    if len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0:  # noqa: PLR2004 — MPEG sync
        # Layer 00 is the ADTS header (AAC); the others are MPEG audio (MP3).
        return "aac" if head[1] & 0x06 == 0 else "mp3"
    msg = f"contêiner fora da lista permitida (bytes iniciais {head[:8].hex()})"
    raise PreprocessError(msg)


def _input(path: Path, fmt: str) -> list[str]:
    """The input with an explicit demuxer and only the `file` protocol."""
    return ["-protocol_whitelist", "file", "-f", fmt, "-i", f"file:{path}"]


def _timeout(duration_ms: int | None) -> float:
    if duration_ms is None:
        return FFMPEG_MAX_TIMEOUT_S
    return min(FFMPEG_BASE_TIMEOUT_S + duration_ms / 1000, FFMPEG_MAX_TIMEOUT_S)


def _run(*args: str, timeout: float = FFMPEG_MAX_TIMEOUT_S) -> subprocess.CompletedProcess[str]:
    """Run ffmpeg; exceeding the timeout is a failure like any other (code -1)."""
    command = ["ffmpeg", "-hide_banner", "-nostdin", *args]
    try:
        return subprocess.run(command, capture_output=True, text=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(command, -1, "", f"tempo limite de {timeout:g} s esgotado")


def _interrupted(result: subprocess.CompletedProcess[str]) -> bool:
    """Killed by a signal, past the timeout (`_run` maps it to -1) or out of disk space."""
    return result.returncode < 0 or "no space left on device" in result.stderr.lower()


def _tail(stderr: str) -> str:
    return stderr.strip()[-_STDERR_TAIL:]


def ffmpeg_version() -> str | None:
    """The ffmpeg version (`6.1.1-3ubuntu5`), or `None` without ffmpeg."""
    try:
        out = subprocess.run(
            ["ffmpeg", "-version"], capture_output=True, text=True, check=False, timeout=PROBE_TIMEOUT_S
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.match(r"ffmpeg version (\S+)", out)
    return match.group(1) if match else None


def probe(path: Path, fmt: str) -> tuple[int, int | None]:
    """Channels of the first audio stream and the file's duration (ms); `PreprocessError` if it does not open."""
    command = [
        "ffprobe",
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-f",
        fmt,
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=channels:format=duration",
        "-of",
        "json",
        f"file:{path}",
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=PROBE_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        msg = f"o áudio não abre: ffprobe passou de {PROBE_TIMEOUT_S:g} s"
        raise PreprocessError(msg) from exc
    try:
        data = json.loads(result.stdout)
        channels = int(data["streams"][0]["channels"])
    except (ValueError, KeyError, IndexError) as exc:
        msg = f"o áudio não abre: {_tail(result.stderr)}"
        raise PreprocessError(msg) from exc
    try:
        duration_ms = round(float(data["format"]["duration"]) * 1000)
    except (ValueError, KeyError, TypeError):
        duration_ms = None
    return channels, duration_ms


def _dual_mono(path: Path, fmt: str, timeout: float) -> bool:
    """Both channels carry the same signal: the difference between them is silence."""
    result = _run(*_input(path, fmt), "-af", "pan=mono|c0=c0-c1,volumedetect", "-f", "null", "-", timeout=timeout)
    match = _MEAN_VOLUME.search(result.stderr)
    return bool(match) and (match.group(1) == "-inf" or float(match.group(1)) < DUAL_MONO_DB)


def _enabled(config: dict[str, Any], step: str) -> dict[str, Any] | None:
    block = config.get(step) or {}
    return block if block.get("enabled") else None


HIGHPASS_POLES = 2


def highpass_filter(frequency_hz: float) -> str:
    """The ffmpeg high-pass filter string: 2 poles, ffmpeg's default width (Butterworth)."""
    return f"highpass=f={frequency_hz:g}:p={HIGHPASS_POLES}"


def _chain(config: dict[str, Any], model: str | None, warnings: list[str]) -> tuple[list[str], list[dict[str, Any]]]:
    """The filters after the channel choice, in the fixed order, and the record of each step."""
    filters = ["aresample=48000"]
    steps: list[dict[str, Any]] = []
    highpass = _enabled(config, "highpass")
    if highpass is None:
        steps.append({"step": "highpass", "state": "skipped", "reason": "disabled"})
    else:
        frequency = float(highpass["frequency_hz"])
        filters.append(highpass_filter(frequency))
        steps.append(
            {"step": "highpass", "state": "done", "params": {"frequency_hz": frequency, "poles": HIGHPASS_POLES}}
        )
    denoise = _enabled(config, "denoise")
    if denoise is None:
        steps.append({"step": "denoise", "state": "skipped", "reason": "disabled"})
    else:
        strength = float(denoise.get("strength", 0.6))
        method = denoise.get("method", "rnnoise")
        if method == "rnnoise" and not (model and Path(model).is_file()):
            warnings.append(WARN_RNNOISE_MODEL_MISSING)
            method = "afftdn"
        if method == "rnnoise":
            filters.append(f"arnndn=m={model}:mix={strength:g}")
        else:
            filters.append(f"afftdn=nr={6 + 24 * strength:g}:nf=-50")
        steps.append({"step": "denoise", "state": "done", "params": {"method": method, "strength": strength}})
    loudnorm = _enabled(config, "loudnorm")
    if loudnorm is None:
        steps.append({"step": "loudnorm", "state": "skipped", "reason": "disabled"})
    else:
        params = {key: float(loudnorm[key]) for key in ("target_lufs", "true_peak_db", "lra")}
        filters.append(f"loudnorm=I={params['target_lufs']:g}:TP={params['true_peak_db']:g}:LRA={params['lra']:g}")
        steps.append({"step": "loudnorm", "state": "done", "params": params})
    filters.append(f"aresample={SAMPLE_RATE}")
    return filters, steps


def _render(  # noqa: PLR0913 — the input, the output, the chain and the ceiling of each call
    src: Path, fmt: str, dst: Path, pick: str, filters: list[str], *, timeout: float
) -> subprocess.CompletedProcess[str]:
    return _run(
        "-y",
        *_input(src, fmt),
        "-af",
        ",".join([pick, *filters]),
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-c:a",
        "pcm_s16le",
        str(dst),
        timeout=timeout,
    )


def _silences(path: Path, threshold_db: float, min_silence_s: float, timeout: float) -> tuple[float, float | None]:
    """`(speech start, speech end or None)` from `silencedetect` on the already normalized file."""
    result = _run(
        *_input(path, _WAV),
        "-af",
        f"silencedetect=noise={threshold_db:g}dB:d={min_silence_s:g}",
        "-f",
        "null",
        "-",
        timeout=timeout,
    )
    starts = [float(v) for v in _SILENCE_START.findall(result.stderr)]
    ends = [float(v) for v in _SILENCE_END.findall(result.stderr)]
    with wave.open(str(path)) as audio:
        duration = audio.getnframes() / audio.getframerate()
    speech_start = ends[0] if starts and starts[0] <= _EDGE_S and ends else 0.0
    speech_end = None
    # The last silence runs to the end: without `silence_end` (old ffmpeg) or with it at the end of the file.
    if starts and (len(ends) < len(starts) or ends[-1] >= duration - _EDGE_S) and starts[-1] > speech_start:
        speech_end = starts[-1]
    return speech_start, speech_end


def _trim(paths: list[Path], config: dict[str, Any], timeout: float) -> tuple[float, dict[str, Any]]:
    """Trim the same interval from all files; return the offset (s) and the step."""
    trim = _enabled(config, "trim_silence")
    if trim is None:
        return 0.0, {"step": "trim_silence", "state": "skipped", "reason": "disabled"}
    threshold, minimum = float(trim["threshold_db"]), float(trim["min_silence_s"])
    found = [_silences(path, threshold, minimum, timeout) for path in paths]
    start = min(begin for begin, _ in found)
    ends = [end for _, end in found]
    end = None if any(e is None for e in ends) else max(e for e in ends if e is not None)
    params = {"threshold_db": threshold, "min_silence_s": minimum, "start_s": round(start, 3)}
    if end is not None:
        params["end_s"] = round(end, 3)
    if start <= 0 and end is None:
        return 0.0, {"step": "trim_silence", "state": "skipped", "reason": "no_silence", "params": params}
    if end is not None and end <= start:
        return 0.0, {"step": "trim_silence", "state": "skipped", "reason": "all_silence", "params": params}
    window = f"atrim=start={start:.3f}" + (f":end={end:.3f}" if end is not None else "")
    # All channels trimmed into temporaries and swapped only at the end: either all come out trimmed
    # (with the offset), or none do.
    trimmed = [path.with_name(path.stem + ".trim.wav") for path in paths]
    for path, target in zip(paths, trimmed, strict=True):
        result = _run(
            "-y",
            *_input(path, _WAV),
            "-af",
            f"{window},asetpts=PTS-STARTPTS",
            "-c:a",
            "pcm_s16le",
            str(target),
            timeout=timeout,
        )
        if result.returncode != 0:
            for leftover in trimmed:
                leftover.unlink(missing_ok=True)
            return 0.0, {"step": "trim_silence", "state": "failed", "error": _tail(result.stderr), "params": params}
    for path, target in zip(paths, trimmed, strict=True):
        target.replace(path)
    return start, {"step": "trim_silence", "state": "done", "params": params}


def _silence_intervals(
    path: Path, threshold_db: float, min_silence_s: float, timeout: float
) -> tuple[list[tuple[float, float]], float] | None:
    """Every silence `(start_s, end_s)` `silencedetect` finds, and the file's duration; `None` on failure."""
    result = _run(
        *_input(path, _WAV),
        "-af",
        f"silencedetect=noise={threshold_db:g}dB:d={min_silence_s:g}",
        "-f",
        "null",
        "-",
        timeout=timeout,
    )
    if result.returncode != 0:
        return None
    starts = [float(v) for v in _SILENCE_START.findall(result.stderr)]
    ends = [float(v) for v in _SILENCE_END.findall(result.stderr)]
    with wave.open(str(path)) as audio:
        duration = audio.getnframes() / audio.getframerate()
    # A silence that runs to the end of the file may come without `silence_end`.
    return [(max(0.0, s), ends[i] if i < len(ends) else duration) for i, s in enumerate(starts)], duration


def _intersect(a: list[tuple[float, float]], b: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """The intervals where both ordered interval lists overlap."""
    out: list[tuple[float, float]] = []
    i = j = 0
    while i < len(a) and j < len(b):
        low, high = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if high > low:
            out.append((low, high))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return out


def _kept_frames(
    silences: list[tuple[float, float]], minimum: float, keep: float, total: int
) -> tuple[list[tuple[int, int]], int]:
    """The frame ranges `[first, end)` left after cutting each long silence, and the number of cuts.

    Each silence at least `minimum` long keeps `keep` seconds on each side.
    """
    frames_per_s = 1000 / _FRAME_MS
    kept: list[tuple[int, int]] = []
    position = cuts = 0
    for start, end in silences:
        if end - start < minimum:
            continue
        cut_first = max(math.ceil(round((start + keep) * frames_per_s, 6)), position)
        cut_end = min(math.floor(round((end - keep) * frames_per_s, 6)), total)
        if cut_end <= cut_first:
            continue
        if cut_first > position:
            kept.append((position, cut_first))
        position = cut_end
        cuts += 1
    if position < total:
        kept.append((position, total))
    return kept, cuts


def _copy_frames(source: Path, target: Path, kept: list[tuple[int, int]]) -> None:
    """Copy the kept frame ranges of `source` into `target`, in order, with the same WAV params.

    Frame `[first, end)` is sample `[first * _FRAME_SAMPLES, end * _FRAME_SAMPLES)`, clipped to the
    file (its last frame may be short). Read in chunks of at most `_COPY_CHUNK_SAMPLES`, so memory is
    bounded whatever the recording's length or number of cuts.
    """
    with wave.open(str(source), "rb") as reader, wave.open(str(target), "wb") as writer:
        writer.setparams(reader.getparams())
        total = reader.getnframes()
        for first, end in kept:
            position, stop = first * _FRAME_SAMPLES, min(end * _FRAME_SAMPLES, total)
            if position >= stop:
                continue
            reader.setpos(position)
            while position < stop:
                count = min(_COPY_CHUNK_SAMPLES, stop - position)
                writer.writeframesraw(reader.readframes(count))
                position += count


def _keep_only(paths: list[Path], kept: list[tuple[int, int]]) -> str | None:
    """Rewrite every file with only the kept frames; swap them all at the end, or none (the error).

    The files are always the 16 kHz mono `pcm_s16le` WAVs this module wrote, so the frames are copied
    sample for sample with `wave`: no filter graph whose size grows with the number of cuts.
    """
    compacted = [path.with_name(path.stem + ".compact.wav") for path in paths]
    try:
        for path, target in zip(paths, compacted, strict=True):
            _copy_frames(path, target, kept)
    except (OSError, wave.Error, EOFError) as error:
        for leftover in compacted:
            leftover.unlink(missing_ok=True)
        return _tail(str(error) or type(error).__name__)
    for path, target in zip(paths, compacted, strict=True):
        target.replace(path)
    return None


def _compact(paths: list[Path], config: dict[str, Any], timeout: float) -> tuple[list[tuple[int, int]], dict[str, Any]]:
    """Cut the long silences every file shares; return the kept ranges (ms, pre-cut timeline) and the step.

    The ranges are empty when nothing was cut. With split channels, a cut is only where every channel
    is silent, so the files stay aligned; either all come out compacted, or none do.
    """
    compact = _enabled(config, "compact_silence")
    if compact is None:
        return [], {"step": "compact_silence", "state": "skipped", "reason": "disabled"}
    threshold, minimum = float(compact["threshold_db"]), float(compact["min_silence_s"])
    keep = float(compact["keep_s"])
    params = {"threshold_db": threshold, "min_silence_s": minimum, "keep_s": keep}
    found = [_silence_intervals(path, threshold, minimum, timeout) for path in paths]
    per_channel = [f[0] for f in found if f is not None]
    if len(per_channel) < len(paths):
        return [], {"step": "compact_silence", "state": "failed", "error": "silencedetect failed", "params": params}
    silences = per_channel[0]
    for other in per_channel[1:]:
        silences = _intersect(silences, other)
    with wave.open(str(paths[0])) as audio:
        total = math.ceil(audio.getnframes() / _FRAME_SAMPLES)
    kept, cuts = _kept_frames(silences, minimum, keep, total)
    if not cuts:
        return [], {"step": "compact_silence", "state": "skipped", "reason": "no_silence", "params": params}
    if not kept:
        return [], {"step": "compact_silence", "state": "skipped", "reason": "all_silence", "params": params}
    error = _keep_only(paths, kept)
    if error is not None:
        return [], {"step": "compact_silence", "state": "failed", "error": error, "params": params}
    removed = (total - sum(end - first for first, end in kept)) * _FRAME_MS
    step = {"step": "compact_silence", "state": "done", "params": params, "cuts": cuts, "removed_ms": removed}
    return [(first * _FRAME_MS, end * _FRAME_MS) for first, end in kept], step


def _keep_whole(paths: list[Path]) -> list[Path]:
    """A hard link (a copy where linking fails) of each chain output, before the trim replaces it.

    `_trim` and `_keep_only` swap new files into `paths`, so the link keeps the pre-trim content.
    """
    whole = [path.with_name(path.name.replace("pre.", "full.", 1)) for path in paths]
    for path, target in zip(paths, whole, strict=True):
        target.unlink(missing_ok=True)
        try:
            target.hardlink_to(path)
        except OSError:
            shutil.copyfile(path, target)
    return whole


def preprocess(src: Path, workdir: Path, config: dict[str, Any] | None, model: str | None) -> PreprocessResult:
    """Process `src` for the ASR; without a configuration (old server), only convert the format.

    On a chain failure: redo only the format (16 kHz mono) and mark the step failed; if even that
    fails, `PreprocessError`, like a container outside the allow list.
    """
    started = time.monotonic()
    config = config or {}
    fmt = demuxer(src)
    channels, duration_ms = probe(src, fmt)
    timeout = _timeout(duration_ms)
    warnings: list[str] = []
    steps: list[dict[str, Any]] = [
        {"step": "resample", "state": "done", "params": {"rate": SAMPLE_RATE, "channels": 1}}
    ]
    picks = ["aformat=channel_layouts=mono"]
    if _enabled(config, "split_channels") is None:
        steps.append({"step": "split_channels", "state": "skipped", "reason": "disabled"})
    elif channels != 2:  # noqa: PLR2004 — only two-source stereo
        steps.append({"step": "split_channels", "state": "skipped", "reason": "not_stereo"})
    elif _dual_mono(src, fmt, timeout):
        steps.append({"step": "split_channels", "state": "skipped", "reason": "dual_mono"})
    else:
        picks = ["pan=mono|c0=c0", "pan=mono|c0=c1"]
        steps.append({"step": "split_channels", "state": "done"})
    filters, chain_steps = _chain(config, model, warnings)
    paths = [workdir / f"pre.{n}.wav" for n in range(len(picks))]
    results = [_render(src, fmt, path, pick, filters, timeout=timeout) for pick, path in zip(picks, paths, strict=True)]
    fallback = any(result.returncode != 0 for result in results)
    if fallback:
        error = _tail(next(r.stderr for r in results if r.returncode != 0))
        chain_steps = [
            {**step, "state": "failed", "error": error} if step["state"] == "done" else step for step in chain_steps
        ]
        warnings.append(PREPROCESS_FAILED)
        results = [
            _render(src, fmt, path, pick, [f"aresample={SAMPLE_RATE}"], timeout=timeout)
            for pick, path in zip(picks, paths, strict=True)
        ]
        failed = next((r for r in results if r.returncode != 0), None)
        if failed is not None:
            if _interrupted(failed):
                msg = f"o ffmpeg foi interrompido ao converter o áudio: {_tail(failed.stderr)}"
                raise PreprocessError(msg, TRANSIENT_FAILURE)
            msg = f"o áudio não abre nem só convertido: {_tail(failed.stderr)}"
            raise PreprocessError(msg)
    steps += chain_steps
    full_paths = [] if fallback else _keep_whole(paths)
    offset, trim_step = _trim(paths, config, timeout)
    steps.append(trim_step)
    offset_ms = round(offset * 1000)
    kept, compact_step = _compact(paths, config, timeout)
    steps.append(compact_step)
    time_map: list[tuple[int, int]] = []
    processed = 0
    for start, end in kept:
        time_map.append((processed, start + offset_ms))
        processed += end - start
    with wave.open(str(paths[0])) as audio:
        processed_ms = round(audio.getnframes() * 1000 / audio.getframerate())
    return PreprocessResult(
        paths=paths,
        # The first piece's original start: the trim, plus a leading cut when there was no trim.
        offset_ms=time_map[0][1] if time_map else offset_ms,
        time_map=time_map,
        processed_ms=processed_ms,
        full_paths=full_paths,
        channels=channels,
        split=len(paths) > 1,
        fallback=fallback,
        steps=steps,
        warnings=warnings,
        ms=round((time.monotonic() - started) * 1000),
        ffmpeg_version=ffmpeg_version(),
        duration_ms=duration_ms,
    )
