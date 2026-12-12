"""The worker's `transcript.raw.json` validates against `contracts/transcript.schema.json`."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from eclume_engines import EngineResult, Segment, Word
from eclume_worker.transcript import build_embeddings, build_transcript, speaker_map

SCHEMA = json.loads((Path(__file__).parents[2] / "contracts" / "transcript.schema.json").read_text())
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())
RECORDING = "01928f3a-1c00-7a00-8000-000000000401"
HASH = "sha256:" + "ab" * 32
NOW = datetime(2026, 9, 24, 12, 0, tzinfo=UTC)


def result_of(*, diarized: bool = True) -> EngineResult:
    spk = (lambda s: s) if diarized else (lambda _s: None)
    return EngineResult(
        engine="whisperx-local",
        model="large-v3-turbo",
        compute_type="int8_float16",
        language="pt",
        duration_s=12.3456,
        segments=[
            Segment(
                0.2,
                2.0,
                "Bom dia a todos.",
                spk("SPEAKER_01"),
                [
                    Word("Bom", 0.2, 0.5, 0.9),
                    Word("dia", 0.6, 0.9, 0.8),
                    Word("a", None, None),
                    Word("todos.", 1.2, 1.1, 0.7),
                ],
                0.8,
            ),
            Segment(2.5, 5.0, "Bom dia, Mariana.", spk("SPEAKER_00"), [Word("Bom", 2.5, 2.8, 0.95)], 0.95),
            Segment(5.1, 6.0, "Vamos lá.", None, [], None),
            Segment(6.5, 9.0, "Primeiro item.", spk("SPEAKER_01"), [], 0.7),
        ],
        speaker_embeddings={"SPEAKER_00": [0.1, 0.2, 0.3], "SPEAKER_01": [0.4, 0.5, 0.6], "SPEAKER_02": [0.0, 0.0, 1.0]}
        if diarized
        else {},
        diarization_model="pyannote/speaker-diarization-community-1" if diarized else None,
        embedding_model="pyannote/wespeaker-voxceleb-resnet34-LM" if diarized else None,
    )


def assemble(result: EngineResult) -> dict:
    return build_transcript(result, recording_id=RECORDING, revision=2, content_hash=HASH, language="pt", now=NOW)


def assert_valid(doc: dict) -> None:
    errors = sorted(VALIDATOR.iter_errors(doc), key=lambda e: list(e.path))
    assert not errors, [f"{list(e.path)}: {e.message}" for e in errors]


def test_diarized_raw_validates_against_the_schema():
    doc = assemble(result_of())
    assert_valid(doc)
    assert doc["recording_id"] == RECORDING
    assert doc["revision"] == 2
    assert doc["content_hash"] == HASH
    assert doc["duration_ms"] == 12346
    assert doc["engine"] == {
        "name": "whisperx-local",
        "model": "large-v3-turbo",
        "diarization_model": "pyannote/speaker-diarization-community-1",
    }


def test_speakers_in_order_of_first_speech_with_no_person_or_suggestions():
    doc = assemble(result_of())
    assert doc["speakers"] == [
        {"id": "S1", "label": "Locutor 1", "person": None, "talk_ms": 1800 + 2500},
        {"id": "S2", "label": "Locutor 2", "person": None, "talk_ms": 2500 + 900},
    ]
    assert [s["speaker_id"] for s in doc["segments"]] == ["S1", "S2", "S2", "S1"]


def test_segments_and_words_in_milliseconds():
    first = assemble(result_of())["segments"][0]
    assert first["id"] == "seg-0001"
    assert (first["start_ms"], first["end_ms"]) == (200, 2000)
    assert first["confidence"] == 0.8
    assert first["words"][2] == {"text": "a", "start_ms": None, "end_ms": None}
    assert first["words"][3] == {"text": "todos.", "start_ms": 1200, "end_ms": 1200, "confidence": 0.7}
    assert "words" not in assemble(result_of())["segments"][2]


def test_the_time_map_takes_segments_and_words_back_to_the_original():
    # 1 s trimmed from the start, and 10 s cut after 5 s of processed audio.
    pieces = [(0, 1000), (5000, 16_000)]
    doc = build_transcript(
        result_of(), recording_id=RECORDING, revision=2, content_hash=HASH, language="pt", now=NOW, time_map=pieces
    )
    assert_valid(doc)
    segments = doc["segments"]
    assert (segments[0]["start_ms"], segments[0]["end_ms"]) == (1200, 3000)
    assert segments[0]["words"][0] == {"text": "Bom", "start_ms": 1200, "end_ms": 1500, "confidence": 0.9}
    # A segment ending exactly on the cut: the piece that starts there.
    assert (segments[1]["start_ms"], segments[1]["end_ms"]) == (3500, 16_000)
    assert (segments[2]["start_ms"], segments[2]["end_ms"]) == (16_100, 17_000)
    assert (segments[3]["start_ms"], segments[3]["end_ms"]) == (17_500, 20_000)
    # Without the original's duration, the processed end mapped back.
    assert doc["duration_ms"] == 12346 + 11_000


def test_without_diarization_one_speaker():
    doc = assemble(result_of(diarized=False))
    assert_valid(doc)
    assert [s["id"] for s in doc["speakers"]] == ["S1"]
    assert {s["speaker_id"] for s in doc["segments"]} == {"S1"}
    assert doc["engine"]["diarization_model"] is None


def test_empty_transcript_still_validates():
    empty = EngineResult(engine="cpu", model="small", compute_type="int8", language="pt", duration_s=0.0, segments=[])
    doc = assemble(empty)
    assert_valid(doc)
    assert doc["speakers"] == [{"id": "S1", "label": "Locutor 1", "person": None, "talk_ms": 0}]


def test_embeddings_by_transcript_ids():
    emb = build_embeddings(result_of())
    assert emb == {
        "embedding_model": "pyannote/wespeaker-voxceleb-resnet34-LM",
        "dimension": 3,
        "speaker_embeddings": {"S1": [0.4, 0.5, 0.6], "S2": [0.1, 0.2, 0.3]},
    }


def test_empty_embeddings_without_diarization():
    assert build_embeddings(result_of(diarized=False)) == {
        "embedding_model": None,
        "dimension": None,
        "speaker_embeddings": {},
    }


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_embedding_is_left_out(bad: float):
    # Speech that is too short: pyannote returns NaN (standard deviation with zero degrees of freedom),
    # and pgvector would refuse the whole ingestion. The speaker stays in the transcript, just without an embedding.
    result = result_of()
    result.speaker_embeddings["SPEAKER_00"] = [0.1, bad, 0.3]
    emb = build_embeddings(result)
    assert emb["speaker_embeddings"] == {"S1": [0.4, 0.5, 0.6]}
    assert emb["dimension"] == 3
    assert [s["id"] for s in assemble(result)["speakers"]] == ["S1", "S2"]


def test_only_non_finite_embeddings_leaves_no_model():
    result = result_of()
    result.speaker_embeddings = {"SPEAKER_01": [float("nan")] * 3}
    assert build_embeddings(result) == {"embedding_model": None, "dimension": None, "speaker_embeddings": {}}


@pytest.mark.parametrize("diarized", [True, False])
def test_speaker_map_covers_every_segment(*, diarized: bool):
    mapping = speaker_map(result_of(diarized=diarized))
    assert set(mapping.values()) <= {"S1", "S2"}


# --- the split at word-level speaker changes ---------------------------------------------------


def words_of(*spec: tuple[str, float | None, float | None, str | None]) -> list[Word]:
    return [Word(text, start, end, 0.5, speaker) for text, start, end, speaker in spec]


def split_result(
    words: list[Word],
    *,
    speaker: str | None = "SPEAKER_00",
    embeddings: dict[str, list[float]] | None = None,
) -> EngineResult:
    timed = [w for w in words if w.start is not None]
    segment = Segment(
        timed[0].start,
        timed[-1].end,
        " ".join(w.text for w in words),
        speaker,
        words,
        0.5,  # type: ignore[arg-type]
    )
    return EngineResult(
        engine="whisperx-local",
        model="large-v3-turbo",
        compute_type="int8_float16",
        language="pt",
        duration_s=20.0,
        segments=[segment],
        speaker_embeddings=embeddings or {},
    )


def question_and_answer(*, answer_speaker: str | None = "SPEAKER_01") -> list[Word]:
    return words_of(
        ("Do", 1.0, 1.2, "SPEAKER_00"),
        ("you", 1.3, 1.5, "SPEAKER_00"),
        ("agree?", 1.6, 2.0, "SPEAKER_00"),
        ("Yes,", 2.4, 2.8, answer_speaker),
        ("I", 2.9, 3.0, answer_speaker),
        ("do.", 3.1, 3.6, answer_speaker),
    )


def test_a_change_in_the_middle_of_a_segment_splits_it():
    doc = assemble(split_result(question_and_answer()))

    assert_valid(doc)
    first, second = doc["segments"]
    assert [s["id"] for s in doc["segments"]] == ["seg-0001", "seg-0002"]
    assert (first["speaker_id"], first["text"], first["start_ms"], first["end_ms"]) == (
        "S1",
        "Do you agree?",
        1000,
        2000,
    )
    assert (second["speaker_id"], second["text"], second["start_ms"], second["end_ms"]) == (
        "S2",
        "Yes, I do.",
        2400,
        3600,
    )
    assert [w["text"] for w in second["words"]] == ["Yes,", "I", "do."]
    assert second["confidence"] == 0.5


def test_a_short_run_at_either_end_joins_its_neighbour():
    start = words_of(("Uh", 1.0, 1.2, "SPEAKER_01"), ("so", 1.3, 1.5, "SPEAKER_00"), ("yes", 1.6, 2.0, "SPEAKER_00"))
    end = words_of(("so", 1.0, 1.4, "SPEAKER_00"), ("yes", 1.5, 2.0, "SPEAKER_00"), ("ok", 2.1, 2.3, "SPEAKER_01"))
    for words in (start, end):
        doc = assemble(split_result(words))
        assert len(doc["segments"]) == 1
        assert doc["segments"][0]["speaker_id"] == "S1"
        assert doc["segments"][0]["text"] == " ".join(w.text for w in words)


def test_a_short_run_between_two_speakers_joins_the_closer_neighbour():
    words = words_of(
        ("one", 1.0, 1.4, "SPEAKER_00"),
        ("two", 1.5, 1.9, "SPEAKER_00"),
        ("hm", 2.6, 2.8, "SPEAKER_01"),
        ("three", 2.9, 3.3, "SPEAKER_02"),
        ("four", 3.4, 3.8, "SPEAKER_02"),
    )
    doc = assemble(split_result(words))

    assert [(s["text"], s["speaker_id"]) for s in doc["segments"]] == [("one two", "S1"), ("hm three four", "S2")]


def test_a_long_enough_run_is_kept():
    words = words_of(
        ("one", 1.0, 1.4, "SPEAKER_00"),
        ("two", 1.5, 1.9, "SPEAKER_00"),
        ("well", 2.0, 2.8, "SPEAKER_01"),
        ("three", 3.0, 3.4, "SPEAKER_00"),
        ("four", 3.5, 3.9, "SPEAKER_00"),
    )
    assert len(assemble(split_result(words))["segments"]) == 3


def test_untimed_and_unlabelled_words_inherit_and_stay_inside_the_bounds():
    words = words_of(
        ("Do", 1.0, 1.2, "SPEAKER_00"),
        ("you", 1.3, 1.5, None),
        ("2026", None, None, None),
        ("agree?", 1.6, 2.0, "SPEAKER_00"),
        ("Yes,", 2.4, 2.8, "SPEAKER_01"),
        ("sure", None, None, None),
        ("I", 2.9, 3.0, "SPEAKER_01"),
        ("do.", 3.1, 3.6, "SPEAKER_01"),
    )
    doc = assemble(split_result(words))

    assert_valid(doc)
    first, second = doc["segments"]
    assert [w["text"] for w in first["words"]] == ["Do", "you", "2026", "agree?"]
    assert [w["text"] for w in second["words"]] == ["Yes,", "sure", "I", "do."]
    for segment in doc["segments"]:
        for word in segment["words"]:
            if word["start_ms"] is not None:
                assert segment["start_ms"] <= word["start_ms"] <= word["end_ms"] <= segment["end_ms"]


def test_no_diarization_and_one_channel_do_not_split():
    undiarized = split_result(question_and_answer(answer_speaker=None), speaker=None)
    for word in undiarized.segments[0].words:
        word.speaker = None
    assert len(assemble(undiarized)["segments"]) == 1

    channel = split_result(question_and_answer(answer_speaker="SPEAKER_00"))
    assert len(assemble(channel)["segments"]) == 1


def test_a_segment_left_with_one_run_is_emitted_as_it_was():
    result = split_result(question_and_answer(answer_speaker="SPEAKER_00"))
    segment = result.segments[0]

    only = assemble(result)["segments"][0]

    assert (only["text"], only["start_ms"], only["end_ms"], only["confidence"]) == (segment.text, 1000, 3600, 0.5)


def test_a_speaker_who_wins_speech_only_after_the_split_gets_an_id_and_an_embedding():
    result = split_result(
        question_and_answer(),
        embeddings={"SPEAKER_00": [0.1, 0.2], "SPEAKER_01": [0.3, 0.4]},
    )
    result.segments.append(Segment(10.0, 11.0, "Ok.", "SPEAKER_00", [], 0.9))

    doc = assemble(result)

    assert_valid(doc)
    assert [s["id"] for s in doc["speakers"]] == ["S1", "S2"]
    assert build_embeddings(result)["speaker_embeddings"] == {"S1": [0.1, 0.2], "S2": [0.3, 0.4]}
    assert speaker_map(result) == {"SPEAKER_00": "S1", "SPEAKER_01": "S2"}


def test_talk_ms_is_the_sum_of_each_speakers_segment_durations():
    doc = assemble(split_result(question_and_answer()))

    totals: dict[str, int] = {}
    for segment in doc["segments"]:
        totals[segment["speaker_id"]] = totals.get(segment["speaker_id"], 0) + segment["end_ms"] - segment["start_ms"]
    assert {s["id"]: s["talk_ms"] for s in doc["speakers"]} == totals == {"S1": 1000, "S2": 1200}


def test_a_smoothed_word_keeps_its_own_speaker_id_in_the_raw():
    words = words_of(
        ("Uh", 1.0, 1.2, "SPEAKER_01"),
        ("so", 1.3, 1.5, "SPEAKER_00"),
        ("yes", 1.6, 2.0, "SPEAKER_00"),
        ("ok", 2.4, 2.8, "SPEAKER_01"),
        ("sure", 2.9, 3.4, "SPEAKER_01"),
    )
    result = split_result(words, embeddings={})
    result.segments.append(Segment(5.0, 6.0, "Hi.", "SPEAKER_01", [], 0.9))

    doc = assemble(result)

    assert_valid(doc)
    assert [(s["speaker_id"], [w["speaker_id"] for w in s["words"]]) for s in doc["segments"][:2]] == [
        ("S1", ["S2", "S1", "S1"]),
        ("S2", ["S2", "S2"]),
    ]


def test_a_word_without_a_label_or_with_a_label_owning_no_segment_has_no_speaker_id():
    words = words_of(("Do", 1.0, 1.2, "SPEAKER_00"), ("you", 1.3, 1.5, None), ("fix", 1.6, 2.0, "SPEAKER_09"))
    doc = assemble(split_result(words))

    assert [w.get("speaker_id") for w in doc["segments"][0]["words"]] == ["S1", None, None]
    assert all("speaker_id" not in w for w in assemble(result_of(diarized=False))["segments"][0]["words"])
