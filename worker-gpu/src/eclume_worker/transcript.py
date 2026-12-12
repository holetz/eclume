"""Assembly of `transcript.raw.json` and `speaker_embeddings.json` from the `EngineResult`.

The raw file follows `contracts/transcript.schema.json`. The identity fields only the server knows
(`id`, `title`, `owner`, `recorded_at`, `source`, `created_at`, `updated_at`) are provisional, just
so the file validates; the server overwrites them on ingestion (docs/standards/api/jobs-transcricao.md).
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from eclume_worker.preprocess import to_original

if TYPE_CHECKING:
    from datetime import datetime

    from eclume_engines import EngineResult, Segment, Word

SCHEMA_VERSION = "1.0"
PROVISIONAL_OWNER = {"id": "00000000-0000-0000-0000-000000000000", "name": "eclume-worker"}
PROVISIONAL_SOURCE = "upload"
# A run of words of one speaker shorter than both limits is jitter at a turn boundary: it joins its neighbour.
MIN_RUN_WORDS = 2
MIN_RUN_S = 0.6


def _ms(seconds: float) -> int:
    return max(0, round(seconds * 1000))


@dataclass
class _Run:
    speaker: str | None
    words: list[Word]

    @property
    def start(self) -> float | None:
        return next((w.start for w in self.words if w.start is not None), None)

    @property
    def end(self) -> float | None:
        return next((w.end for w in reversed(self.words) if w.end is not None), None)

    @property
    def is_short(self) -> bool:
        span = 0.0 if self.start is None or self.end is None else self.end - self.start
        return len(self.words) < MIN_RUN_WORDS and span < MIN_RUN_S


def _effective_speakers(segment: Segment) -> list[str | None]:
    """Each word's diarization label; a word without one takes the previous label, else the next, else the segment's."""
    labels = [w.speaker for w in segment.words]
    first = next((x for x in labels if x is not None), segment.speaker)
    out: list[str | None] = []
    previous = first
    for label in labels:
        previous = label if label is not None else previous
        out.append(previous)
    return out


def _runs(words: list[Word], speakers: list[str | None]) -> list[_Run]:
    runs: list[_Run] = []
    for word, speaker in zip(words, speakers, strict=True):
        if runs and runs[-1].speaker == speaker:
            runs[-1].words.append(word)
        else:
            runs.append(_Run(speaker, [word]))
    return runs


def _gap(before: _Run, after: _Run) -> float:
    if before.end is None or after.start is None:
        return math.inf
    return after.start - before.end


def _smooth(runs: list[_Run]) -> list[_Run]:
    """Merge the leftmost short run into the neighbour across the smaller time gap, until none is left."""
    while len(runs) > 1:
        index = next((i for i, run in enumerate(runs) if run.is_short), None)
        if index is None:
            break
        if index == 0:
            neighbour = 1
        elif index == len(runs) - 1:
            neighbour = index - 1
        else:
            neighbour = (
                index - 1 if _gap(runs[index - 1], runs[index]) <= _gap(runs[index], runs[index + 1]) else index + 1
            )
        speaker = runs[neighbour].speaker
        runs = _runs(
            [w for run in runs for w in run.words],
            [speaker if i == index else run.speaker for i, run in enumerate(runs) for _ in run.words],
        )
    return runs


def _piece(segment: Segment, run: _Run) -> Segment:
    scores = [w.score for w in run.words if w.score is not None]
    return replace(
        segment,
        start=run.start if run.start is not None else segment.start,
        end=run.end if run.end is not None else segment.end,
        text=" ".join(w.text for w in run.words),
        speaker=run.speaker,
        words=run.words,
        confidence=statistics.fmean(scores) if scores else segment.confidence,
    )


def split_segments(segments: list[Segment]) -> list[Segment]:
    """Each segment cut where the per-word speaker changes, after smoothing the short runs at the turns.

    A segment left with a single run, or without words, is returned as it is. Without diarization
    every word has the same (absent) label, so nothing is split.
    """
    out: list[Segment] = []
    for segment in segments:
        if not segment.words:
            out.append(segment)
            continue
        runs = _smooth(_runs(segment.words, _effective_speakers(segment)))
        if len(runs) == 1:
            out.append(segment)
        else:
            out.extend(_piece(segment, run) for run in runs)
    return out


def _speaker_map(segments: list[Segment]) -> dict[str | None, str]:
    mapping: dict[str | None, str] = {}
    for segment in sorted(segments, key=lambda s: s.start):
        if segment.speaker is not None and segment.speaker not in mapping:
            mapping[segment.speaker] = f"S{len(mapping) + 1}"
    return mapping or {None: "S1"}


def speaker_map(result: EngineResult) -> dict[str | None, str]:
    """Raw diarization label → `S<n>`, in order of first speech, over the segments after the split.

    Without diarization (no label), the map is `{None: "S1"}`: a single speaker.
    """
    return _speaker_map(split_segments(result.segments))


def _segment_speakers(segments: list[Segment], mapping: dict[str | None, str]) -> list[str]:
    """Speaker id per segment; with no label, it inherits the previous one (or the first that appears)."""
    first = next(iter(mapping.values()))
    ids: list[str] = []
    previous: str | None = None
    for segment in segments:
        current = mapping.get(segment.speaker) if segment.speaker is not None else None
        current = current or previous or first
        ids.append(current)
        previous = current
    return ids


def _word(word: Word, pieces: list[tuple[int, int]], mapping: dict[str | None, str]) -> dict[str, Any]:
    start = None if word.start is None else to_original(pieces, _ms(word.start))
    end = None if word.end is None else to_original(pieces, _ms(word.end))
    if start is not None and end is not None:
        end = max(end, start)
    out: dict[str, Any] = {"text": word.text, "start_ms": start, "end_ms": end}
    if word.score is not None:
        out["confidence"] = round(word.score, 4)
    if word.speaker is not None and word.speaker in mapping:
        out["speaker_id"] = mapping[word.speaker]
    return out


def build_transcript(  # noqa: PLR0913 — all keyword-only: the job metadata
    result: EngineResult,
    *,
    recording_id: str,
    revision: int,
    content_hash: str,
    language: str,
    now: datetime,
    time_map: list[tuple[int, int]] | None = None,
    duration_ms: int | None = None,
) -> dict[str, Any]:
    """Transcript in the contract schema, with `Locutor N` speakers and `person: null`.

    `time_map` is preprocessing's `(processed_start_ms, original_start_ms)` pieces (the silence
    trimmed from the start and the interior silences cut): every segment and word time goes through
    it back to the original audio, the one the user hears. Without it, the times are already the
    original's. A segment spanning a cut keeps its original-time end, so it includes the removed
    silence. `duration_ms` is the duration of that original; without it, the processed audio's end
    mapped back (the silence trimmed from the end is left out).
    """
    pieces = time_map or [(0, 0)]
    split = split_segments(result.segments)
    mapping = _speaker_map(split)
    speaker_ids = _segment_speakers(split, mapping)
    talk_ms = dict.fromkeys(mapping.values(), 0)
    segments: list[dict[str, Any]] = []
    for index, (segment, speaker_id) in enumerate(zip(split, speaker_ids, strict=True), start=1):
        start_ms = to_original(pieces, _ms(segment.start))
        end_ms = max(to_original(pieces, _ms(segment.end)), start_ms)
        talk_ms[speaker_id] += end_ms - start_ms
        out: dict[str, Any] = {
            "id": f"seg-{index:04d}",
            "speaker_id": speaker_id,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "text": segment.text,
        }
        if segment.confidence is not None:
            out["confidence"] = round(min(1.0, max(0.0, segment.confidence)), 4)
        if segment.words:
            out["words"] = [_word(w, pieces, mapping) for w in segment.words]
        segments.append(out)

    speakers = [
        {"id": sid, "label": f"Locutor {sid[1:]}", "person": None, "talk_ms": talk_ms[sid]}
        for sid in sorted(set(mapping.values()), key=lambda s: int(s[1:]))
    ]
    timestamp = now.isoformat().replace("+00:00", "Z")
    return {
        "schema_version": SCHEMA_VERSION,
        "id": recording_id,
        "recording_id": recording_id,
        "title": f"Gravação {recording_id}",
        "language": language,
        "recorded_at": timestamp,
        "duration_ms": duration_ms if duration_ms is not None else to_original(pieces, _ms(result.duration_s)),
        "source": PROVISIONAL_SOURCE,
        "content_hash": content_hash,
        "revision": revision,
        "created_at": timestamp,
        "updated_at": timestamp,
        "owner": dict(PROVISIONAL_OWNER),
        "engine": {
            "name": result.engine,
            "model": result.model,
            "diarization_model": result.diarization_model,
        },
        "speakers": speakers,
        "segments": segments,
    }


def build_embeddings(result: EngineResult) -> dict[str, Any]:
    """`speaker_embeddings.json`: vectors by transcript speaker id (`S<n>`).

    Diarization labels with no speech in the transcript are left out: there is no speaker for them.
    A vector with a non-finite component (NaN or infinity, which pyannote produces for speech that
    is too short) is left out too: the speaker stays without an embedding, and pgvector would refuse
    the whole ingestion.
    """
    mapping = speaker_map(result)
    vectors = {}
    for label, vector in result.speaker_embeddings.items():
        if label not in mapping:
            continue
        values = [float(x) for x in vector]
        if all(math.isfinite(x) for x in values):
            vectors[mapping[label]] = values
    dimension = len(next(iter(vectors.values()))) if vectors else None
    return {
        "embedding_model": result.embedding_model if vectors else None,
        "dimension": dimension,
        "speaker_embeddings": dict(sorted(vectors.items(), key=lambda kv: int(kv[0][1:]))),
    }
