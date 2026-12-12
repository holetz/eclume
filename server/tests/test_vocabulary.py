"""The account vocabulary in the `transcribe` payload: deduplicated, limited, without blanks, and gated."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from eclume_server import recordings
from eclume_server.queue import decoder_recovers, people_hotwords
from eclume_server.recordings import VOCABULARY_MAX_CHARS, VOCABULARY_MAX_TERMS, limit_vocabulary


def test_deduplicates_case_insensitively_and_drops_blanks():
    assert limit_vocabulary(["Ana  Souza", "ana souza", "", "  ", "Bia"]) == ["Ana Souza", "Bia"]


def test_limits_the_number_of_terms():
    assert len(limit_vocabulary([f"N{i}" for i in range(200)])) == VOCABULARY_MAX_TERMS


def test_limits_the_characters():
    terms = limit_vocabulary(["x" * 150, "y" * 150, "z" * 150])
    assert sum(len(term) + 1 for term in terms) <= VOCABULARY_MAX_CHARS
    assert terms == ["x" * 150, "y" * 150]


def test_a_name_that_does_not_fit_does_not_drop_the_following_ones():
    assert limit_vocabulary(["A" * VOCABULARY_MAX_CHARS, "Bia", "Caio"]) == ["Bia", "Caio"]
    assert limit_vocabulary(["x" * 300, "y" * 150, "Bia"]) == ["x" * 300, "Bia"]


@pytest.mark.parametrize(
    ("asr", "expected"),
    [
        ({"people_hotwords": "auto", "decoding": "batched"}, False),
        ({"people_hotwords": "auto", "decoding": "sequential"}, True),
        ({"people_hotwords": "on", "decoding": "batched"}, True),
        ({"people_hotwords": "on"}, True),
        ({"people_hotwords": "off", "decoding": "sequential"}, False),
        # Settings from before migration 042 read as `auto`.
        ({"decoding": "batched"}, False),
        ({"decoding": "sequential"}, True),
    ],
)
def test_people_hotwords_resolves_the_setting_against_the_decoder(asr: dict[str, str], expected: bool):  # noqa: FBT001
    assert people_hotwords(asr) is expected


def test_only_sequential_decoding_recovers_from_a_collapsed_chunk():
    assert decoder_recovers({"decoding": "sequential"})
    assert not decoder_recovers({"decoding": "batched"})
    assert not decoder_recovers({})


def _payload(monkeypatch: pytest.MonkeyPatch, options: dict[str, Any]) -> dict[str, Any]:
    async def vocabulary(_conn: object, _owner: object) -> list[str]:
        return ["Velkora Brint", "Osmund Tarleque"]

    async def no_token(_conn: object, _name: str) -> None:
        return None

    monkeypatch.setattr(recordings, "account_vocabulary", vocabulary)
    monkeypatch.setattr(recordings, "secret_encrypted", no_token)
    return asyncio.run(recordings.transcribe_payload(object(), options, "owner"))  # type: ignore[arg-type]


def test_payload_carries_the_names_only_when_the_job_says_so(monkeypatch: pytest.MonkeyPatch):
    assert _payload(monkeypatch, {"people_hotwords": True})["vocabulary"] == ["Velkora Brint", "Osmund Tarleque"]
    assert "vocabulary" not in _payload(monkeypatch, {"people_hotwords": False})


def test_a_job_queued_without_the_key_keeps_sending_the_names(monkeypatch: pytest.MonkeyPatch):
    payload = _payload(monkeypatch, {"model": "large-v3-turbo"})
    assert payload["vocabulary"] == ["Velkora Brint", "Osmund Tarleque"]
    assert payload["model"] == "large-v3-turbo"
