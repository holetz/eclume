"""Benchmark CLI with a fake engine."""

from __future__ import annotations

import dataclasses
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, ClassVar

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from eclume_engines import EngineOptions, EngineResult, Segment, Word
from eclume_worker.bench import SettingError, load_setting, main, parse_args, run
from eclume_worker.preprocess import PreprocessResult, preprocess

SCHEMA = json.loads((Path(__file__).parents[2] / "contracts" / "transcript.schema.json").read_text())


class FakeEngine:
    name = "whisperx-local"
    segments: ClassVar[list[Segment]] = [Segment(0.0, 1.0, "Oi.", "SPEAKER_00")]

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.options: EngineOptions | None = None
        self.audio: Path | None = None
        self.unloaded = False

    def transcribe(self, audio_path: Path, options: EngineOptions, progress: Any = None) -> EngineResult:
        self.options = options
        self.audio = audio_path
        return EngineResult(
            engine="whisperx-local",
            model="large-v3-turbo",
            compute_type="int8_float16",
            language="pt",
            duration_s=3600.0,
            segments=self.segments,
            batch_size=16,
            peak_vram_mb=3100,
            warnings=["diarization_skipped_no_token"],
        )

    def unload(self) -> None:
        self.unloaded = True


def test_benchmark_measures_and_writes_the_transcript(tmp_path: Path, monkeypatch: Any):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.setenv("ECLUME_HF_TOKEN_FILE", str(tmp_path / "no-token"))
    audio = tmp_path / "bench.ogg"
    audio.write_bytes(b"OggS")
    output = tmp_path / "t.json"
    engines: list[FakeEngine] = []

    def factory(name: str, **kwargs: Any) -> FakeEngine:
        assert name == "whisperx-local"
        engines.append(FakeEngine(**kwargs))
        return engines[-1]

    report = run(parse_args([str(audio), "--no-diarize", "--transcript", str(output)]), factory=factory, vad=_vad)

    [engine] = engines
    assert engine.kwargs == {"device": "cuda", "hf_token": None, "batch_size": None, "keep_asr_resident": True}
    assert engine.options is not None
    assert engine.options.diarize is False
    assert engine.unloaded
    assert report["duration_s"] == 3600.0
    assert report["peak_vram_mb"] == 3100
    assert report["realtime_factor"] is not None
    assert report["minutes_per_audio_hour"] == round(report["realtime_factor"] * 60, 2)
    assert report["speakers"] == 1
    Draft202012Validator(SCHEMA, format_checker=FormatChecker()).validate(json.loads(output.read_text()))


def _vad(audio: Path) -> list[tuple[float, float]]:
    return [(0.0, 1.0)]


def _factory(name: str, **kwargs: Any) -> FakeEngine:
    return FakeEngine(**kwargs)


def test_benchmark_without_reference_has_no_quality(tmp_path: Path):
    audio = tmp_path / "bench.ogg"
    audio.write_bytes(b"OggS")
    assert "quality" not in run(parse_args([str(audio), "--no-diarize"]), factory=_factory, vad=_vad)


def test_benchmark_measures_wer_and_cer_against_the_reference(tmp_path: Path):
    audio = tmp_path / "bench.ogg"
    audio.write_bytes(b"OggS")
    reference = tmp_path / "ref.txt"
    reference.write_text("Oi, tudo.", encoding="utf-8")

    report = run(parse_args([str(audio), "--no-diarize", "--reference", str(reference)]), factory=_factory, vad=_vad)

    assert report["quality"]["wer"] == {
        "rate": 0.5,
        "reference_len": 2,
        "substitutions": 0,
        "deletions": 1,
        "insertions": 0,
    }
    assert report["quality"]["cer"]["rate"] == round(5 / 7, 4)


PRODUCTION = Path(__file__).parent / "fixtures" / "noisy-set" / "production.json"


def _setting(tmp_path: Path, **options: Any) -> Path:
    path = tmp_path / "alt.json"
    path.write_text(json.dumps(options), encoding="utf-8")
    return path


def test_settings_run_the_engine_on_the_preprocessed_audio_and_echo_what_ran(tmp_path: Path, monkeypatch: Any):
    monkeypatch.setenv("ECLUME_RNNOISE_MODEL", "/models/rnnoise.rnnn")
    audio = tmp_path / "bench.ogg"
    audio.write_bytes(b"OggS")
    processed = tmp_path / "pre.0.wav"
    processed.write_bytes(b"RIFF")
    calls: list[tuple[Any, ...]] = []
    engines: list[FakeEngine] = []

    def fake_preprocess(src: Path, workdir: Path, config: Any, model: Any) -> PreprocessResult:
        calls.append((src, config, model))
        return PreprocessResult(
            [processed], 0, 1, split=False, fallback=False, steps=[{"step": "denoise", "state": "done"}]
        )

    def factory(name: str, **kwargs: Any) -> FakeEngine:
        engines.append(FakeEngine(**kwargs))
        return engines[-1]

    setting = _setting(tmp_path, embeddings=False, preprocess={"denoise": {"enabled": False}})
    report = run(
        parse_args([str(audio), "--settings", str(setting)]), factory=factory, preprocess_fn=fake_preprocess, vad=_vad
    )

    assert calls == [(audio, {"denoise": {"enabled": False}}, "/models/rnnoise.rnnn")]
    assert engines[0].audio == processed
    assert engines[0].options is not None
    assert engines[0].options.embeddings is False
    assert engines[0].options.diarize is True
    assert report["setting"]["name"] == "alt"
    assert report["setting"]["options"]["embeddings"] is False
    assert report["setting"]["preprocess"]["steps"] == [{"step": "denoise", "state": "done"}]


@pytest.mark.parametrize(
    "flag", ["--model=x", "--compute-type=int8", "--batch-size=4", "--no-diarize", "--no-embeddings"]
)
def test_the_per_option_flags_are_refused_beside_settings(flag: str, tmp_path: Path):
    with pytest.raises(SystemExit) as excinfo:
        parse_args([str(tmp_path / "a.ogg"), "--settings", str(tmp_path / "s.json"), flag])
    assert excinfo.value.code == 2


def test_a_setting_that_splits_channels_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    setting = _setting(tmp_path, preprocess={"split_channels": {"enabled": True}})
    with pytest.raises(SettingError, match="split_channels"):
        load_setting(setting)
    assert main([str(tmp_path / "a.ogg"), "--settings", str(setting)]) == 2
    assert "split_channels" in capsys.readouterr().err


def test_the_production_baseline_uses_only_keys_the_worker_reads():
    options = json.loads(PRODUCTION.read_text(encoding="utf-8"))
    fields = {field.name for field in dataclasses.fields(EngineOptions)}
    assert set(options) <= fields | {"preprocess"}
    parsed = EngineOptions.from_mapping(options)
    assert (parsed.language, parsed.model, parsed.compute_type) == ("pt", "large-v3-turbo", "int8_float16")
    assert (parsed.diarize, parsed.embeddings) == (True, False)
    assert load_setting(PRODUCTION) == options


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="no ffmpeg on PATH")
def test_every_production_preprocess_key_is_a_step_preprocess_runs(tmp_path: Path):
    config = json.loads(PRODUCTION.read_text(encoding="utf-8"))["preprocess"]
    source = tmp_path / "tone.wav"
    subprocess.run(  # noqa: S603
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=300:d=1", str(source)],  # noqa: S607
        check=True,
    )
    steps = {step["step"]: step for step in preprocess(source, tmp_path, config, None).info()["steps"]}
    assert set(config) <= set(steps)
    assert steps["denoise"]["state"] == "done"
    assert steps["loudnorm"]["state"] == "done"


class LoopingEngine(FakeEngine):
    segments: ClassVar[list[Segment]] = [
        Segment(
            0.0,
            2.0,
            "sim sim sim sim",
            "SPEAKER_00",
            [Word("sim", i * 0.5, i * 0.5 + 0.5, None, "SPEAKER_00") for i in range(4)],
        ),
        Segment(
            2.0,
            4.0,
            "ola tudo",
            "SPEAKER_01",
            [Word("ola", 2.0, 3.0, None, "SPEAKER_01"), Word("tudo", 3.0, 4.0, None, "SPEAKER_00")],
        ),
    ]


def test_the_report_carries_the_robustness_block_against_the_vad_of_the_input(tmp_path: Path):
    audio = tmp_path / "bench.ogg"
    audio.write_bytes(b"OggS")
    heard: list[Path] = []

    def vad(path: Path) -> list[tuple[float, float]]:
        heard.append(path)
        return [(0.0, 4.0), (10.0, 14.0)]

    report = run(parse_args([str(audio)]), factory=lambda _name, **kwargs: LoopingEngine(**kwargs), vad=vad)

    assert heard == [audio]
    robustness = report["robustness"]
    assert robustness["loops"] == {"count": 1, "words": 4, "runs": [{"phrase_words": 1, "repeats": 4, "words": 4}]}
    assert robustness["uncovered_speech"]["uncovered_speech_s"] == 4.0
    assert robustness["uncovered_speech"]["uncovered_speech_share"] == 0.5
    assert robustness["mixed_speaker"] == {"segments": 1, "share": 0.5}
    assert report["duration_s"] == 3600.0
    assert report["words"] == 6
