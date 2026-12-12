# ruff: noqa: S603, S607 — ffmpeg from PATH, with arguments built here and no shell
"""The noisy pt-BR regression set: the recipe, its validation, the timeline layout and the builder.

The set is generated from a committed recipe and the audio is never committed. The recipe pins
every speech clip (URL, byte range, sha256, speaker label, reference sentence, license), lays the
clips out as turns on a timeline per item, and declares the noise as generated (color, band, seed),
never as a file. Only a license on `ALLOWED_LICENSES` is accepted; widening it is an owner decision
that lands with its row in `docs/project/fixtures-provenance.md`.

```bash
python -m eclume_worker.noisyset build --recipe recipe.json --out /data/noisy-set
```

The builder fetches each clip by byte range and checks its sha256, trims each clip's leading and
trailing silence, places the turns, adds the seeded noise at each item's SNR (measured against the
RMS of the active speech, never the whole timeline), encodes in the upload format (Opus mono 16 kHz
in Ogg, 32 kbps; docs/standards/code/formato-audio-upload.md) and writes `manifest.json` with the
reference text and the speech intervals of each item. `--local FILE` reads the clips whose URL ends
in FILE's name from that local copy, for a host with no network; ranges and sha256 still apply.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
import tempfile
import urllib.request
import wave
from array import array
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

RECIPE_VERSION = 1
ALLOWED_LICENSES = frozenset({"CC0-1.0"})
NOISE_COLORS = frozenset({"white", "pink", "brown"})
SAMPLE_RATE = 16_000
_SHA256 = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_SNR_RANGE_DB = (-10.0, 60.0)


class RecipeError(ValueError):
    """The recipe is malformed or names a source the set must not hold."""


@dataclass(frozen=True)
class Source:
    """One speech clip: where to fetch it, how to prove it, who speaks and what is said."""

    id: str
    speaker: str
    license: str
    url: str
    range_start: int
    range_end: int
    sha256: str
    text: str


@dataclass(frozen=True)
class Turn:
    """A source placed on the timeline after `gap_s` of silence, at `gain_db`, optionally with reverb."""

    source: str
    gap_s: float
    gain_db: float = 0.0
    reverb: bool = False


@dataclass(frozen=True)
class NoiseComponent:
    """Generated noise: a color, an optional band, a fixed seed and its weight inside the group."""

    color: str
    seed: int
    lowpass_hz: float | None = None
    highpass_hz: float | None = None
    weight_db: float = 0.0


@dataclass(frozen=True)
class Noise:
    """A noise group at one SNR against the active speech, optionally gated to windows (seconds)."""

    snr_db: float
    components: tuple[NoiseComponent, ...]
    windows: tuple[tuple[float, float], ...] = ()


@dataclass(frozen=True)
class Item:
    """One regression item: a failure class, its turns and its noise."""

    id: str
    kind: str
    turns: tuple[Turn, ...]
    noise: Noise | None = None
    tail_s: float = 0.5


@dataclass(frozen=True)
class Recipe:
    """The whole set."""

    version: int
    sources: Mapping[str, Source]
    items: tuple[Item, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Placed:
    """A turn on the final timeline: the trimmed clip's speech interval, in seconds."""

    source: str
    speaker: str
    start: float
    end: float


def _check_keys(where: str, data: object, required: Collection[str], optional: Collection[str] = ()) -> None:  # type: ignore[assignment]
    if not isinstance(data, dict):
        msg = f"{where}: expected an object"
        raise RecipeError(msg)
    missing = set(required) - data.keys()
    unknown = data.keys() - set(required) - set(optional)
    if missing or unknown:
        msg = f"{where}: missing {sorted(missing)}, unknown {sorted(unknown)}"
        raise RecipeError(msg)


def _number(where: str, value: object, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        msg = f"{where}: expected a number"
        raise RecipeError(msg)
    if minimum is not None and value < minimum:
        msg = f"{where}: {value} is below {minimum}"
        raise RecipeError(msg)
    return float(value)


def _ident(where: str, value: object) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        msg = f"{where}: expected an identifier"
        raise RecipeError(msg)
    return value


def _source(data: Mapping[str, Any]) -> Source:
    _check_keys("source", data, {"id", "speaker", "license", "url", "range", "sha256", "text"})
    ident = _ident("source.id", data["id"])
    where = f"source {ident}"
    if data["license"] not in ALLOWED_LICENSES:
        msg = f"{where}: license {data['license']!r} is not on the allow-list {sorted(ALLOWED_LICENSES)}"
        raise RecipeError(msg)
    if not isinstance(data["sha256"], str) or not _SHA256.fullmatch(data["sha256"]):
        msg = f"{where}: sha256 is missing or not 64 lowercase hex digits"
        raise RecipeError(msg)
    url = data["url"]
    if not isinstance(url, str) or not url.startswith(("https://", "file://")):
        msg = f"{where}: url must be https:// (or file:// in tests)"
        raise RecipeError(msg)
    span = data["range"]
    if not (isinstance(span, list) and len(span) == 2 and all(isinstance(n, int) for n in span)) or not (  # noqa: PLR2004
        0 <= span[0] <= span[1]
    ):
        msg = f"{where}: range must be [first, last] byte offsets, inclusive"
        raise RecipeError(msg)
    if not isinstance(data["text"], str) or not data["text"].strip():
        msg = f"{where}: the reference text is empty"
        raise RecipeError(msg)
    return Source(
        ident,
        _ident(f"{where} speaker", data["speaker"]),
        data["license"],
        url,
        span[0],
        span[1],
        data["sha256"],
        data["text"],
    )


def _turn(data: Mapping[str, Any], sources: Mapping[str, Source], where: str) -> Turn:
    _check_keys(where, data, {"source", "gap_s"}, {"gain_db", "reverb"})
    if data["source"] not in sources:
        msg = f"{where}: unknown source {data['source']!r}"
        raise RecipeError(msg)
    return Turn(
        data["source"],
        _number(f"{where}.gap_s", data["gap_s"], minimum=0.0),
        _number(f"{where}.gain_db", data.get("gain_db", 0.0)),
        bool(data.get("reverb", False)),
    )


def _noise(data: Mapping[str, Any], where: str) -> Noise:
    _check_keys(where, data, {"snr_db", "components"}, {"windows"})
    snr = _number(f"{where}.snr_db", data["snr_db"])
    if not _SNR_RANGE_DB[0] <= snr <= _SNR_RANGE_DB[1]:
        msg = f"{where}: snr_db {snr} outside {_SNR_RANGE_DB}"
        raise RecipeError(msg)
    if not isinstance(data["components"], list) or not data["components"]:
        msg = f"{where}: components must be a non-empty list"
        raise RecipeError(msg)
    components = []
    for index, raw in enumerate(data["components"]):
        at = f"{where}.components[{index}]"
        _check_keys(at, raw, {"color", "seed"}, {"lowpass_hz", "highpass_hz", "weight_db"})
        if raw["color"] not in NOISE_COLORS:
            msg = f"{at}: color must be one of {sorted(NOISE_COLORS)}"
            raise RecipeError(msg)
        if isinstance(raw["seed"], bool) or not isinstance(raw["seed"], int):
            msg = f"{at}: seed must be an integer"
            raise RecipeError(msg)
        band = {
            key: _number(f"{at}.{key}", raw[key], minimum=1.0) for key in ("lowpass_hz", "highpass_hz") if key in raw
        }
        components.append(
            NoiseComponent(raw["color"], raw["seed"], weight_db=_number(at, raw.get("weight_db", 0.0)), **band)
        )
    windows = []
    for index, window in enumerate(data.get("windows", [])):
        if not (isinstance(window, list) and len(window) == 2):  # noqa: PLR2004
            msg = f"{where}.windows[{index}]: expected [start_s, end_s]"
            raise RecipeError(msg)
        start = _number(f"{where}.windows[{index}]", window[0], minimum=0.0)
        end = _number(f"{where}.windows[{index}]", window[1], minimum=start)
        windows.append((start, end))
    return Noise(snr, tuple(components), tuple(windows))


def parse_recipe(data: Mapping[str, Any]) -> Recipe:
    """Validate a recipe document; `RecipeError` names the first thing wrong with it."""
    _check_keys("recipe", data, {"version", "sources", "items"}, {"description"})
    if data["version"] != RECIPE_VERSION:
        msg = f"recipe version {data['version']!r} is not {RECIPE_VERSION}"
        raise RecipeError(msg)
    sources: dict[str, Source] = {}
    for raw in data["sources"]:
        source = _source(raw)
        if source.id in sources:
            msg = f"source {source.id}: duplicated"
            raise RecipeError(msg)
        sources[source.id] = source
    items: list[Item] = []
    for raw in data["items"]:
        _check_keys("item", raw, {"id", "kind", "turns"}, {"noise", "tail_s"})
        ident = _ident("item.id", raw["id"])
        if any(item.id == ident for item in items):
            msg = f"item {ident}: duplicated"
            raise RecipeError(msg)
        if not raw["turns"]:
            msg = f"item {ident}: no turns"
            raise RecipeError(msg)
        turns = tuple(_turn(turn, sources, f"item {ident} turn {n}") for n, turn in enumerate(raw["turns"]))
        noise = _noise(raw["noise"], f"item {ident} noise") if raw.get("noise") else None
        items.append(
            Item(ident, str(raw["kind"]), turns, noise, _number("tail_s", raw.get("tail_s", 0.5), minimum=0.0))
        )
    if not items:
        msg = "recipe has no items"
        raise RecipeError(msg)
    return Recipe(RECIPE_VERSION, sources, tuple(items))


def layout(item: Item, sources: Mapping[str, Source], durations: Mapping[str, float]) -> tuple[list[Placed], float]:
    """Place the turns on a timeline; `durations` are the trimmed clips'. Returns the turns and the total seconds."""
    placed: list[Placed] = []
    cursor = 0.0
    for turn in item.turns:
        start = cursor + turn.gap_s
        end = start + durations[turn.source]
        placed.append(Placed(turn.source, sources[turn.source].speaker, start, end))
        cursor = end
    return placed, cursor + item.tail_s


def active_rms(samples: Sequence[float], intervals: Sequence[tuple[float, float]], rate: int = SAMPLE_RATE) -> float:
    """RMS of the samples inside the intervals only (the active speech), never the whole timeline."""
    total = 0.0
    count = 0
    for start, end in intervals:
        chunk = samples[round(start * rate) : round(end * rate)]
        total += sum(x * x for x in chunk)
        count += len(chunk)
    return math.sqrt(total / count) if count else 0.0


def noise_gain(speech_rms: float, noise_rms: float, snr_db: float) -> float:
    """The factor that puts the noise `snr_db` below the speech RMS."""
    if noise_rms <= 0.0:
        return 0.0
    return speech_rms / (noise_rms * 10 ** (snr_db / 20))


MANIFEST_VERSION = 1
_TRIM_FLOOR_DB = -35.0
_TRIM_FRAME_S = 0.01
_TRIM_PAD_S = 0.05
_FADE_S = 0.1
_PEAK_CEILING = 0.98
_INT16 = 32767
_FETCH_TIMEOUT_S = 120
_FFMPEG_TIMEOUT_S = 300
_REVERB = "aecho=0.8:0.7:40|70|110:0.3|0.2|0.1"
_NOISE_FILTERS = {"lowpass_hz": "lowpass=f={}", "highpass_hz": "highpass=f={}"}


class BuildError(RuntimeError):
    """A clip could not be fetched, did not match its sha256, or ffmpeg failed."""


def _ffmpeg(*args: str, stdin: bytes | None = None) -> bytes:
    result = subprocess.run(  # noqa: PLW1510 — the return code is checked just below
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", *args],
        input=stdin,
        capture_output=True,
        timeout=_FFMPEG_TIMEOUT_S,
    )
    if result.returncode != 0:
        msg = f"ffmpeg failed: {result.stderr.decode(errors='replace')[-400:]}"
        raise BuildError(msg)
    return result.stdout


def fetch(url: str, first: int, last: int, local: Mapping[str, Path] | None = None) -> bytes:
    """Bytes `first..last` (inclusive) of `url`, from a local copy when one is named for its file."""
    name = url.rsplit("/", 1)[-1]
    if local and name in local:
        with local[name].open("rb") as handle:
            handle.seek(first)
            data = handle.read(last - first + 1)
    elif url.startswith("file://"):
        with Path(url.removeprefix("file://")).open("rb") as handle:
            handle.seek(first)
            data = handle.read(last - first + 1)
    else:
        request = urllib.request.Request(url, headers={"Range": f"bytes={first}-{last}"})  # noqa: S310 — https only, checked by the recipe
        with urllib.request.urlopen(request, timeout=_FETCH_TIMEOUT_S) as response:  # noqa: S310
            data = response.read()
    if len(data) != last - first + 1:
        msg = f"{url} bytes {first}-{last}: got {len(data)} bytes"
        raise BuildError(msg)
    return data


def _decode(data: bytes, directory: Path, *, reverb: bool) -> array[int]:
    """The clip as 16 kHz mono int16, with the synthetic room reverb when asked."""
    source = directory / "clip.bin"
    source.write_bytes(data)
    args = ["-i", str(source), "-ac", "1", "-ar", str(SAMPLE_RATE)]
    if reverb:
        args += ["-af", _REVERB]
    samples: array[int] = array("h")
    samples.frombytes(_ffmpeg(*args, "-f", "s16le", "pipe:1"))
    return samples


def trim_silence(samples: Sequence[float]) -> list[float]:
    """Drop the leading and trailing silence: frames more than 35 dB under the loudest one, with a small pad."""
    frame = round(_TRIM_FRAME_S * SAMPLE_RATE)
    levels = [
        math.sqrt(sum(x * x for x in samples[i : i + frame]) / frame) for i in range(0, len(samples) - frame + 1, frame)
    ]
    if not levels or max(levels) == 0.0:
        return []
    floor = max(levels) * 10 ** (_TRIM_FLOOR_DB / 20)
    loud = [i for i, level in enumerate(levels) if level > floor]
    pad = round(_TRIM_PAD_S * SAMPLE_RATE)
    start = max(loud[0] * frame - pad, 0)
    end = min((loud[-1] + 1) * frame + pad, len(samples))
    return list(samples[start:end])


def _noise_group(noise: Noise, seconds: float) -> list[float]:
    """The generated components, weighted and summed, at unit RMS."""
    length = round(seconds * SAMPLE_RATE)
    total = [0.0] * length
    for component in noise.components:
        filters = [
            template.format(getattr(component, key))
            for key, template in _NOISE_FILTERS.items()
            if getattr(component, key) is not None
        ]
        source = f"anoisesrc=color={component.color}:seed={component.seed}:sample_rate={SAMPLE_RATE}:duration={seconds + 1:.3f}"
        args = ["-f", "lavfi", "-i", source]
        if filters:
            args += ["-af", ",".join(filters)]
        raw: array[int] = array("h")
        raw.frombytes(_ffmpeg(*args, "-f", "s16le", "pipe:1"))
        values = [x / _INT16 for x in raw[:length]]
        level = math.sqrt(sum(x * x for x in values) / max(len(values), 1)) or 1.0
        weight = 10 ** (component.weight_db / 20) / level
        for index, value in enumerate(values):
            total[index] += value * weight
    level = math.sqrt(sum(x * x for x in total) / max(length, 1)) or 1.0
    return [x / level for x in total]


def _gate(length: int, windows: Sequence[tuple[float, float]]) -> list[float]:
    """1 inside the windows and 0 outside, with a short linear fade at the edges."""
    gate = [0.0] * length
    fade = round(_FADE_S * SAMPLE_RATE)
    for start, end in windows:
        first, last = round(start * SAMPLE_RATE), min(round(end * SAMPLE_RATE), length)
        for index in range(first, last):
            edge = min(index - first, last - 1 - index)
            gate[index] = max(gate[index], min(1.0, edge / fade) if fade else 1.0)
    return gate


def _write_wav(path: Path, samples: Sequence[float]) -> None:
    pcm = array("h", (max(-_INT16, min(_INT16, round(x * _INT16))) for x in samples))
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(pcm.tobytes())


def _encode(wav: Path, ogg: Path) -> None:
    _ffmpeg(
        "-y",
        "-i",
        str(wav),
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-c:a",
        "libopus",
        "-b:a",
        "32k",
        "-application",
        "voip",
        # The same samples must give the same bytes: no encoder tag, no wall-clock metadata, a fixed stream serial.
        "-fflags",
        "+bitexact",
        "-flags",
        "+bitexact",
        "-map_metadata",
        "-1",
        "-serial_offset",
        "1",
        str(ogg),
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_item(
    item: Item, clips: Mapping[str, list[float]], sources: Mapping[str, Source], directory: Path, out: Path
) -> dict[str, Any]:
    """Build one item's audio under `out` and return its manifest entry."""
    placed, seconds = layout(item, sources, {key: len(value) / SAMPLE_RATE for key, value in clips.items()})
    timeline = [0.0] * round(seconds * SAMPLE_RATE)
    gains = {turn.source: 10 ** (turn.gain_db / 20) for turn in item.turns}
    for turn, where in zip(item.turns, placed, strict=True):
        first = round(where.start * SAMPLE_RATE)
        for offset, value in enumerate(clips[turn.source]):
            timeline[first + offset] += value * gains[turn.source]
    intervals = [(p.start, p.end) for p in placed]
    speech_rms = active_rms(timeline, intervals)
    entry_noise: dict[str, Any] | None = None
    if item.noise is not None and speech_rms > 0.0:
        group = _noise_group(item.noise, seconds)
        gain = noise_gain(speech_rms, 1.0, item.noise.snr_db)
        gate = _gate(len(timeline), item.noise.windows) if item.noise.windows else None
        added = [gain * n * (gate[i] if gate else 1.0) for i, n in enumerate(group)]
        timeline = [x + n for x, n in zip(timeline, added, strict=True)]
        # Measured before the Opus encoder, which itself removes some of the noise.
        in_speech = active_rms(added, intervals)
        entry_noise = {
            "snr_db": item.noise.snr_db,
            "measured_snr_db": round(20 * math.log10(speech_rms / in_speech), 2) if in_speech else None,
            "windows": [list(w) for w in item.noise.windows],
        }
    peak = max((abs(x) for x in timeline), default=0.0)
    if peak > _PEAK_CEILING:
        timeline = [x * _PEAK_CEILING / peak for x in timeline]
    wav = directory / f"{item.id}.wav"
    ogg = out / f"{item.id}.ogg"
    _write_wav(wav, timeline)
    _encode(wav, ogg)
    return {
        "id": item.id,
        "kind": item.kind,
        "file": ogg.name,
        "audio_sha256": _sha256(ogg),
        "duration_s": round(seconds, 3),
        "reference": " ".join(sources[p.source].text for p in placed),
        "speech": [
            {
                "start": round(p.start, 3),
                "end": round(p.end, 3),
                "speaker": p.speaker,
                "source": p.source,
                "text": sources[p.source].text,
            }
            for p in placed
        ],
        "noise": entry_noise,
    }


def build(recipe_path: Path, out: Path, local: Mapping[str, Path] | None = None) -> dict[str, Any]:
    """Build the set under `out` from the recipe; returns the manifest it wrote."""
    recipe = parse_recipe(json.loads(recipe_path.read_text(encoding="utf-8")))
    out.mkdir(parents=True, exist_ok=True)
    entries = []
    with tempfile.TemporaryDirectory(prefix="noisyset-") as scratch:
        directory = Path(scratch)
        decoded: dict[tuple[str, bool], list[float]] = {}
        for item in recipe.items:
            clips: dict[str, list[float]] = {}
            for turn in item.turns:
                source = recipe.sources[turn.source]
                key = (source.id, turn.reverb)
                if key not in decoded:
                    data = fetch(source.url, source.range_start, source.range_end, local)
                    if hashlib.sha256(data).hexdigest() != source.sha256:
                        msg = f"clip {source.id} does not match its pinned sha256"
                        raise BuildError(msg)
                    decoded[key] = trim_silence([x / _INT16 for x in _decode(data, directory, reverb=turn.reverb)])
                clips[turn.source] = decoded[key]
            entries.append(build_item(item, clips, recipe.sources, directory, out))
    manifest = {
        "manifest_version": MANIFEST_VERSION,
        "recipe_sha256": hashlib.sha256(recipe_path.read_bytes()).hexdigest(),
        "items": entries,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        prog="python -m eclume_worker.noisyset", description="Build the noisy regression set."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    build_parser = sub.add_parser("build", help="fetch the clips and write the items and manifest.json")
    build_parser.add_argument("--recipe", type=Path, required=True)
    build_parser.add_argument("--out", type=Path, required=True)
    build_parser.add_argument(
        "--local", type=Path, action="append", default=[], help="local copy of a file the recipe URLs name"
    )
    args = parser.parse_args(argv)
    try:
        manifest = build(args.recipe, args.out, {path.name: path for path in args.local})
    except (RecipeError, BuildError) as error:
        sys.stderr.write(f"noisyset: {error}\n")
        return 2
    total = sum(item["duration_s"] for item in manifest["items"])
    sys.stdout.write(
        json.dumps({"items": len(manifest["items"]), "duration_s": round(total, 1), "out": str(args.out)}) + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
