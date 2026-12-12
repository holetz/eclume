"""The noisy regression set: the recipe, its validation and the layout."""

from __future__ import annotations

import copy
import math
from typing import Any

import pytest

from eclume_worker.noisyset import RecipeError, active_rms, layout, noise_gain, parse_recipe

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
