"""Ingestion of `transcript.raw.json`: a word keeps only the contract's fields."""

from __future__ import annotations

from eclume_server.transcripts import normalize_raw


def raw_with(words: object) -> dict:
    return {
        "speakers": [{"id": "S1"}, {"id": "S2"}],
        "segments": [
            {"id": "seg-0001", "speaker_id": "S1", "start_ms": 0, "end_ms": 900, "text": "a b", "words": words}
        ],
    }


def test_a_raw_only_word_key_never_reaches_the_segment():
    words = [
        {"text": "a", "start_ms": 0, "end_ms": 400, "confidence": 0.9, "speaker_id": "S1"},
        {"text": "b", "start_ms": 500, "end_ms": 900, "confidence": None, "speaker_id": "S2", "extra": 1},
    ]

    _, segments, _ = normalize_raw(raw_with(words))

    assert segments[0]["words"] == [
        {"text": "a", "start_ms": 0, "end_ms": 400, "confidence": 0.9},
        {"text": "b", "start_ms": 500, "end_ms": 900, "confidence": None},
    ]


def test_an_untimed_word_keeps_only_the_fields_it_has():
    _, segments, _ = normalize_raw(raw_with([{"text": "a", "speaker_id": "S1"}]))

    assert segments[0]["words"] == [{"text": "a"}]


def test_a_word_with_no_text_is_not_a_word():
    words = [{"text": "a", "start_ms": 0, "end_ms": 1}, {"text": "", "start_ms": 1, "end_ms": 2}]

    _, segments, _ = normalize_raw(raw_with(words))

    assert segments[0]["words"] == words[:1]


def test_missing_words_stay_absent():
    _, segments, _ = normalize_raw(raw_with(None))

    assert segments[0]["words"] is None
