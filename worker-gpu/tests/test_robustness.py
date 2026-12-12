"""Loop and mixed-speaker metrics."""

from __future__ import annotations

from eclume_engines import Segment, Word
from eclume_worker.robustness import LoopRun, loop_runs, loops_report, mixed_speaker_report


def _segment(text: str, speaker: str | None = None, word_speakers: list[str | None] | None = None) -> Segment:
    words = text.split()
    labels = word_speakers or [speaker] * len(words)
    return Segment(
        0.0,
        1.0,
        text,
        speaker,
        [Word(w, i * 0.1, i * 0.1 + 0.1, None, labels[i]) for i, w in enumerate(words)],
    )


def test_a_single_word_repeated_four_times_is_one_run():
    runs = loop_runs([_segment("sim sim sim sim")])
    assert runs == [LoopRun(1, 4)]


def test_three_repeats_are_not_a_loop():
    assert loop_runs([_segment("sim sim sim e depois")]) == []


def test_a_phrase_repeated_across_segments_counts_once():
    segments = [_segment("eu vou lá. eu vou lá."), _segment("Eu vou lá, eu vou lá! Fim")]
    runs = loop_runs(segments)
    assert runs == [LoopRun(3, 4)]
    assert runs[0].words == 12


def test_normalization_ignores_case_and_punctuation():
    assert loop_runs([_segment("Não, NÃO. não! não?")]) == [LoopRun(1, 4)]


def test_a_longer_run_wins_over_a_shorter_phrase_and_runs_are_separate():
    runs = loop_runs([_segment("a b a b a b a b x y y y y")])
    assert runs == [LoopRun(2, 4), LoopRun(1, 4)]


def test_a_repeated_word_is_a_one_word_phrase_not_a_two_word_one():
    assert loop_runs([_segment("a a a a a a a a")]) == [LoopRun(1, 8)]


def test_segments_without_words_use_their_text():
    segment = Segment(0.0, 1.0, "tá tá tá tá", None, [])
    assert loop_runs([segment]) == [LoopRun(1, 4)]


def test_no_loops_report():
    assert loops_report([_segment("olá, tudo bem")]) == {"count": 0, "words": 0, "runs": []}


def test_loops_report_counts_words():
    report = loops_report([_segment("x x x x x")])
    assert report["count"] == 1
    assert report["words"] == 5


def test_mixed_speaker_segments_count_and_share():
    segments = [
        _segment("um dois", "SPEAKER_00"),
        _segment("tres quatro", "SPEAKER_00", ["SPEAKER_00", "SPEAKER_01"]),
        _segment("cinco", "SPEAKER_01"),
        _segment("seis sete", "SPEAKER_01", ["SPEAKER_01", None]),
    ]
    assert mixed_speaker_report(segments) == {"segments": 1, "share": 0.25}


def test_mixed_speaker_is_null_without_diarization():
    assert mixed_speaker_report([_segment("oi")]) == {"segments": None, "share": None}
    assert mixed_speaker_report([]) == {"segments": None, "share": None}
