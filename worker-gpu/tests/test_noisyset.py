# ruff: noqa: S603, S607 — ffmpeg from PATH on synthetic sources
"""The noisy regression set: the recipe, its validation, the layout and the builder."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import shutil
import subprocess
from array import array
from pathlib import Path
from typing import Any

import pytest

from eclume_worker.noisyset import (
    BuildError,
    RecipeError,
    active_rms,
    build,
    fetch,
    layout,
    main,
    noise_gain,
    parse_recipe,
    trim_silence,
)

SHA = "ab" * 32


def _recipe() -> dict[str, Any]:
    return {
        "version": 1,
        "sources": [
            {
                "id": "s1",
                "speaker": "A",
                "license": "CC0-1.0",
                "url": "https://example.test/clips.tar",
                "range": [100, 199],
                "sha256": SHA,
                "text": "Você vem hoje?",
            },
            {
                "id": "s2",
                "speaker": "B",
                "license": "CC0-1.0",
                "url": "https://example.test/clips.tar",
                "range": [200, 399],
                "sha256": SHA,
                "text": "Vou sim.",
            },
        ],
        "items": [
            {
                "id": "hiss",
                "kind": "broadband noise",
                "turns": [
                    {"source": "s1", "gap_s": 0.5},
                    {"source": "s2", "gap_s": 0.3, "gain_db": -14, "reverb": True},
                ],
                "noise": {"snr_db": 10, "components": [{"color": "white", "seed": 7}]},
            }
        ],
    }


def _refused(mutate: Any, message: str) -> None:
    data = copy.deepcopy(_recipe())
    mutate(data)
    with pytest.raises(RecipeError, match=message):
        parse_recipe(data)


def test_a_valid_recipe_parses():
    recipe = parse_recipe(_recipe())
    assert recipe.sources["s1"].range_end == 199
    [item] = recipe.items
    assert item.turns[1].gain_db == -14
    assert item.turns[1].reverb
    assert item.noise is not None
    assert item.noise.components[0].color == "white"


def test_a_license_outside_the_allow_list_is_refused():
    _refused(lambda d: d["sources"][0].update(license="CC-BY-4.0"), "allow-list")


def test_a_missing_or_malformed_sha256_is_refused():
    _refused(lambda d: d["sources"][0].pop("sha256"), "sha256")
    _refused(lambda d: d["sources"][0].update(sha256="ABC"), "sha256")


def test_noise_is_only_generated_never_a_file():
    _refused(lambda d: d["items"][0]["noise"]["components"][0].update(url="https://example.test/n.wav"), "unknown")
    _refused(lambda d: d["items"][0]["noise"]["components"][0].update(color="street"), "color")


def test_a_turn_naming_an_unknown_source_is_refused():
    _refused(lambda d: d["items"][0]["turns"][0].update(source="nope"), "unknown source")


def test_duplicates_and_empty_items_are_refused():
    _refused(lambda d: d["sources"].append(d["sources"][0]), "duplicated")
    _refused(lambda d: d["items"][0].update(turns=[]), "no turns")
    _refused(lambda d: d.update(items=[]), "no items")


def test_an_insecure_url_and_an_inverted_range_are_refused():
    _refused(lambda d: d["sources"][0].update(url="http://example.test/a"), "url")
    _refused(lambda d: d["sources"][0].update(range=[9, 1]), "range")


def test_the_snr_must_be_plausible():
    _refused(lambda d: d["items"][0]["noise"].update(snr_db=500), "snr_db")


def test_layout_places_turns_after_their_gaps():
    recipe = parse_recipe(_recipe())
    placed, total = layout(recipe.items[0], recipe.sources, {"s1": 2.0, "s2": 1.5})
    assert [(p.source, p.speaker, p.start, p.end) for p in placed] == [("s1", "A", 0.5, 2.5), ("s2", "B", 2.8, 4.3)]
    assert total == pytest.approx(4.8)


def test_active_rms_ignores_the_silence_outside_the_intervals():
    rate = 10
    samples = [0.0] * 10 + [0.5] * 10 + [0.0] * 10
    assert active_rms(samples, [(1.0, 2.0)], rate) == pytest.approx(0.5)
    assert active_rms(samples, [], rate) == 0.0


def test_the_noise_gain_puts_the_noise_at_the_requested_snr():
    gain = noise_gain(speech_rms=0.1, noise_rms=0.5, snr_db=20)
    assert 20 * math.log10(0.1 / (0.5 * gain)) == pytest.approx(20)
    assert noise_gain(0.1, 0.0, 10) == 0.0


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="no ffmpeg on PATH")


def _tone(path: Path, freq: int, seconds: float) -> bytes:
    """A tone with half a second of silence on each side, as WAV bytes."""
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=f={freq}:d={seconds}:r=16000",
            "-af",
            "adelay=500:all=1,apad=pad_dur=0.5",
            str(path),
        ],
        check=True,
    )
    return path.read_bytes()


def _synthetic_recipe(tmp_path: Path, *, noise: dict[str, Any] | None, sha_override: str | None = None) -> Path:
    first, second = _tone(tmp_path / "a.wav", 300, 1.5), _tone(tmp_path / "b.wav", 500, 1.0)
    bundle = tmp_path / "clips.bin"
    bundle.write_bytes(first + second)

    def source(ident: str, speaker: str, data: bytes, offset: int) -> dict[str, Any]:
        return {
            "id": ident,
            "speaker": speaker,
            "license": "CC0-1.0",
            "url": bundle.as_uri(),
            "range": [offset, offset + len(data) - 1],
            "sha256": sha_override or hashlib.sha256(data).hexdigest(),
            "text": f"texto {ident}",
        }

    item: dict[str, Any] = {
        "id": "demo",
        "kind": "synthetic",
        "turns": [{"source": "a", "gap_s": 0.5}, {"source": "b", "gap_s": 1.5, "gain_db": -6}],
    }
    if noise is not None:
        item["noise"] = noise
    recipe = {
        "version": 1,
        "sources": [source("a", "A", first, 0), source("b", "B", second, len(first))],
        "items": [item],
    }
    path = tmp_path / "recipe.json"
    path.write_text(json.dumps(recipe), encoding="utf-8")
    return path


def _decode(path: Path) -> list[float]:
    raw = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "pipe:1",
        ],
        check=True,
        capture_output=True,
    ).stdout
    samples = array("h")
    samples.frombytes(raw)
    return [x / 32768 for x in samples]


NOISE = {"snr_db": 10, "components": [{"color": "white", "seed": 7}]}


@needs_ffmpeg
def test_the_builder_trims_places_and_writes_the_manifest(tmp_path: Path):
    manifest = build(_synthetic_recipe(tmp_path, noise=None), tmp_path / "out")

    [item] = manifest["items"]
    first, second = item["speech"]
    assert first["start"] == pytest.approx(0.5)
    assert first["end"] - first["start"] == pytest.approx(1.6, abs=0.1)  # 1.5 s of tone plus the pad
    assert second["start"] == pytest.approx(first["end"] + 1.5)
    assert (second["speaker"], second["source"], second["text"]) == ("B", "b", "texto b")
    assert item["reference"] == "texto a texto b"
    assert item["duration_s"] == pytest.approx(second["end"] + 0.5)
    ogg = tmp_path / "out" / item["file"]
    assert item["audio_sha256"] == hashlib.sha256(ogg.read_bytes()).hexdigest()
    assert json.loads((tmp_path / "out" / "manifest.json").read_text())["items"][0]["id"] == "demo"
    assert len(_decode(ogg)) / 16000 == pytest.approx(item["duration_s"], abs=0.1)


@needs_ffmpeg
def test_the_noise_lands_at_the_requested_snr_against_active_speech(tmp_path: Path):
    manifest = build(_synthetic_recipe(tmp_path, noise=NOISE), tmp_path / "out")
    noise = manifest["items"][0]["noise"]
    assert noise["snr_db"] == 10
    assert noise["measured_snr_db"] == pytest.approx(10, abs=0.5)


@needs_ffmpeg
def test_noise_windows_gate_the_noise(tmp_path: Path):
    gated = {**NOISE, "windows": [[0.0, 2.0]]}
    manifest = build(_synthetic_recipe(tmp_path, noise=gated), tmp_path / "out")
    samples = _decode(tmp_path / "out" / manifest["items"][0]["file"])
    assert active_rms(samples, [(0.1, 0.4)]) > 10 * active_rms(samples, [(2.5, 3.3)])


@needs_ffmpeg
def test_the_build_is_reproducible(tmp_path: Path):
    recipe = _synthetic_recipe(tmp_path, noise=NOISE)
    one = build(recipe, tmp_path / "one")
    two = build(recipe, tmp_path / "two")
    assert one == two


@needs_ffmpeg
def test_a_clip_that_does_not_match_its_sha256_stops_the_build(tmp_path: Path):
    recipe = _synthetic_recipe(tmp_path, noise=None, sha_override="00" * 32)
    with pytest.raises(BuildError, match="sha256"):
        build(recipe, tmp_path / "out")


@needs_ffmpeg
def test_the_cli_reports_a_refused_recipe_with_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    recipe = tmp_path / "recipe.json"
    recipe.write_text(json.dumps({**_recipe(), "version": 9}), encoding="utf-8")
    assert main(["build", "--recipe", str(recipe), "--out", str(tmp_path / "out")]) == 2
    assert "version" in capsys.readouterr().err


def test_trim_silence_keeps_the_speech_with_a_small_pad():
    silence = [0.0] * 8000
    tone = [0.5 * math.sin(i / 5) for i in range(16000)]
    trimmed = trim_silence(silence + tone + silence)
    assert 16000 <= len(trimmed) <= 16000 + 2 * 800 + 160
    assert trim_silence(silence) == []


def test_fetch_reads_the_range_from_a_local_copy(tmp_path: Path):
    copy_ = tmp_path / "clips.tar"
    copy_.write_bytes(bytes(range(100)))
    assert fetch("https://example.test/dir/clips.tar", 10, 19, {"clips.tar": copy_}) == bytes(range(10, 20))
    with pytest.raises(BuildError, match="got"):
        fetch("https://example.test/dir/clips.tar", 95, 120, {"clips.tar": copy_})


RECIPE = Path(__file__).parent / "fixtures" / "noisy-set" / "recipe.json"
ITEMS = ["control", "rumble", "hiss", "noisy-stretches", "far-speaker", "short-turns"]


def test_the_committed_recipe_parses_and_every_source_is_cc0():
    recipe = parse_recipe(json.loads(RECIPE.read_text(encoding="utf-8")))
    assert [item.id for item in recipe.items] == ITEMS
    assert {source.license for source in recipe.sources.values()} == {"CC0-1.0"}
    assert all(
        source.url.startswith("https://huggingface.co/datasets/fsicoli/common_voice_17_0/resolve/")
        for source in recipe.sources.values()
    )


def test_the_committed_recipe_has_two_speakers_per_item_and_generated_noise_only():
    recipe = parse_recipe(json.loads(RECIPE.read_text(encoding="utf-8")))
    for item in recipe.items:
        assert {recipe.sources[turn.source].speaker for turn in item.turns} == {"A", "B"}
        assert (item.noise is None) == (item.id == "control")
    far = next(item for item in recipe.items if item.id == "far-speaker")
    assert {turn.gain_db for turn in far.turns if recipe.sources[turn.source].speaker == "B"} == {-14.0}


def test_a_source_outside_the_allow_list_fails_the_committed_recipe():
    data = json.loads(RECIPE.read_text(encoding="utf-8"))
    data["sources"][0]["license"] = "CC-BY-4.0"
    with pytest.raises(RecipeError, match="allow-list"):
        parse_recipe(data)
