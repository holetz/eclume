"""The noisy pt-BR regression set: the recipe, its validation and the timeline layout.

The set is generated from a committed recipe and the audio is never committed. The recipe pins
every speech clip (URL, byte range, sha256, speaker label, reference sentence, license), lays the
clips out as turns on a timeline per item, and declares the noise as generated (color, band, seed),
never as a file. Only a license on `ALLOWED_LICENSES` is accepted; widening it is an owner decision
that lands with its row in `docs/project/fixtures-provenance.md`.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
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
