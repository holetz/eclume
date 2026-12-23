---
type: project
title: GPU worker on the GTX 1660 SUPER
description: How the eclume GPU worker (WhisperX large-v3-turbo, pt wav2vec2 alignment, pyannote community-1 diarization) runs on the host 192.168.15.199 — compute type, measured benchmark, image, preprocessing with the RNNoise model, model cache, Hugging Face token and operation.
resource: worker-gpu/**, engines/src/eclume_engines/**, deploy/docker-compose.gpu-test.yml
tags: [worker-gpu, whisperx, gpu, benchmark, runbook]
timestamp: 2026-12-23
audience: both
authority: current
source: holetz/eclume#8, holetz/eclume#12, holetz/eclume#26, holetz/eclume#33, holetz/eclume#476
maintainer: holetz
---

# GPU worker on the GTX 1660 SUPER

The GPU worker (`worker-gpu/`, package `eclume_worker`) consumes the `eclume:gpu` queue and runs the
`whisperx-local` engine (`engines/`). The job contract with the server is in
[jobs-transcricao.md](/docs/standards/api/jobs-transcricao.md). The measurements below are from the host
`192.168.15.199`: GTX 1660 SUPER, 6 GB, Turing TU116 without tensor cores, driver 595.91.07, 4 CPUs.

## Compute type on the TU116

The epic's decision is `large-v3-turbo` with `compute_type=int8_float16`, and it was confirmed on the
TU116. Plain `fp16` is forbidden because of the history of NaN on the GTX 16xx series; the engine refuses it and
uses `int8_float16`, with the warning `compute_type_float16_rejected`.

- The image's CTranslate2 4.8.2 lists, for the GPU, the types `int8_float16`, `float16`,
  `float32`, `int8_float32` and `int8`.
- With `int8_float16`, 1 h of Portuguese speech came out readable and complete: 670 segments, 7,904
  words and every word timed by the alignment. There was no NaN and no empty segment.
- Since `int8_float16` did not fail, `int8` and `float32` were not measured. They remain as an automatic
  fallback, in that order, if CTranslate2 refuses the requested type.

## Benchmark

**Audio:** 1 h of real Portuguese speech — short stories by Artur Azevedo read by volunteers of
LibriVox (public domain), converted to the upload format (mono Opus 16 kHz, 32 kbps,
14.1 MB). The script `worker-gpu/scripts/make-test-audio.sh bench` reproduces it.

**How to measure:** `python -m eclume_worker.bench` inside the image, with the compose worker stopped
and the models already in the cache. The GPU had 349 MiB in use beforehand (Xorg and an idle Jellyfin), with 5,396 MiB
free. The peak VRAM is the whole device's usage minus that baseline, sampled by
NVML every 0.2 s. The time is that of the whole pipeline, including model loading.

```bash
docker --context gpu-host run --rm --gpus all -v /srv/eclume/models:/models \
  -v /srv/eclume/bench:/bench -v /srv/eclume/secrets:/run/secrets:ro \
  eclume-worker-gpu:dev python -m eclume_worker.bench /bench/bench-1h.ogg --no-diarize
```

### Without diarization (ASR `large-v3-turbo` `int8_float16` + pt wav2vec2 alignment)

| ASR batch | Processing of 1 h | Real-time factor | Min per hour of audio | Peak VRAM |
|---|---|---|---|---|
| 4 | 357 s | 0.099 | 5.95 | 2,999 MiB |
| 8 | 381 s | 0.106 | 6.35 | 2,997 MiB |
| 16 | 370 s | 0.103 | 6.16 | 3,873 MiB |

- **The batch does not change the time:** the 1660 SUPER already saturates at 4. 16 only raises the peak by ~0.9 GB.
  That is why the initial batch is 4 with at least 3.5 GB free and 2 below that
  (`initial_batch_size`), and `ECLUME_BATCH_SIZE` fixes another value if needed.
- **The ~3 GB peak with batch 4 and 8 is from alignment.** The wav2vec2 large runs in fp32, and the
  ASR model was already unloaded before it.
- **With contended memory,** a foreign process holding 2.9 GB, the batch dropped to 4 on its own and
  1 h took 355 s, with a 2.1 GB peak.
- **A short job pays for loading the models.** The 30 s of the test dialogue take ~26 s with
  diarization, almost all of it loading ASR, aligner and pyannote, because there is one resident model
  at a time. Over an hour of audio, that is ~5% of the time.

### With diarization and embeddings (pyannote `community-1`, `return_embeddings=True`)

| ASR batch | Processing of 1 h | Real-time factor | Min per hour of audio | Peak VRAM |
|---|---|---|---|---|
| 4 | 517 s | 0.144 | 8.61 | 3,003 MiB |
| 16 | 542 s | 0.151 | 9.03 | 3,873 MiB |

- **Diarization costs ~3 min per hour of audio.** With batch 4, ASR and alignment took
  ~330 s and diarization with embeddings ~180 s. It does not raise the peak, because it runs after the
  aligner leaves the GPU.
- **The speakers match the readers.** The 1 h joins five stories, and pyannote found 3
  speakers. The switches fell on the story boundaries (24:10, 36:50, 46:39, 56:09), with two
  stretches of under 1 s assigned to the neighboring speaker.
- **The embeddings are from `pyannote/wespeaker-voxceleb-resnet34-LM`,** with 256 dimensions, one
  vector per speaker in `speaker_embeddings.json`.
- **On the 30 s synthetic dialogue** (two Piper voices, `min_speakers=max_speakers=2`), the integration
  test separated the 2 speakers and alternated the lines correctly, except the first sentence ("Bom
  dia, pessoal."), assigned to the other speaker.

### ASR resident between jobs (holetz/eclume#26)

Measured on 2026-09-25 with the production image, the stack's worker idle (no model loaded) and
5,396 MiB free: the fixture `two-voices.ogg` (30.4 s), three consecutive jobs on the same engine
(`python -m eclume_worker.bench a.ogg --repeat 3`, with and without `--single-slot`). Without a Hugging Face
token on the host, diarization does not run; pyannote would be reloaded on every job in both modes,
so the difference below is the ASR load.

| Mode | Job 1 (cold) | Job 2 | Job 3 |
|---|---|---|---|
| one model at a time (`--single-slot`, the previous one) | 23.2 s | 10.4 s | 10.5 s |
| resident ASR (default) | 20.6 s | 6.1 s | 5.8 s |

From the second job on, the short job drops ~43% (≈4.5 s less per job): the aligner is still
reloaded, the ASR is not. The peak above the baseline with the resident ASR was 1,746 MiB, far from the
2,500 MiB free threshold that would make the ASR leave.

### Text quality (WER and CER)

`--reference text.txt` (UTF-8) adds to the JSON the `quality` block, with the rate, the length of the
reference and the substitutions, deletions and insertions of `wer` (words) and `cer` (characters). The
recognized text is the join of the segments. The computation is its own, in `eclume_worker.wer`, with no
dependency. It is not wired to the gate nor to `deploy/`.

```bash
python -m eclume_worker.bench /bench/bench-1h.ogg --no-diarize --reference /bench/bench-1h.txt
```

**pt-BR normalization**, the same for reference and hypothesis: Unicode NFC, lowercase, punctuation
(including typographic quotes and dashes) becomes space, the hyphen and the apostrophe between letters stay
inside the word and repeated spaces collapse. Accents are preserved, because "é" and "e"
are different words; numbers and symbols are not expanded ("10" and "dez" count as an error).
In CER, the space between words is one character. An empty reference with a non-empty hypothesis gives a null
rate (`null`), with no division by zero.

**CER memory and time.** The edit distance uses the Hirschberg algorithm: linear memory and
quadratic time. The previous full matrix spent ~37 bytes per cell and did not fit in the 15 GB host
with the 1 h reference. Measured with `/usr/bin/time -v` on `char_counts`, random text of
11 symbols with 15% swaps (worst case, no common prefix), on this station:

| Characters | Before: peak / time | After: peak / time |
| --- | --- | --- |
| 6000 | 1.39 GB / 7.4 s | 46.9 MB / 13.3 s |
| 50000 | not run (estimated at ~93 GB) | 46.5 MB / 16 min 07 s (967 s) |

The "after" peak is practically the interpreter's. The time doubles, and 50 thousand characters take about 16
minutes, once per measurement and after the ASR hour. In a tie the optimal alignment is not unique: the
split between substitutions, deletions and insertions can differ from the previous version (in the 6000 case,
798/13/20 before and 778/23/30 after), but the total of errors and the rate are identical (831).

The LibriVox reference text is not in the repository; whoever measures supplies it by path. Readers
omit or add passages, which inflates the WER: the number serves to compare configurations
(`compute_type`, fallback model, WhisperX version) on the same audio/text pair, not as an
absolute value. There is not yet a baseline WER measured on the host.

### Noisy regression set

A short pt-BR set that reproduces the failures a clean benchmark hides, so that a candidate change (a
decoding option, a preprocessing step, a smoothing stage) is judged by the same audio before and after.
Six items, about 8.5 minutes in all: a clean `control` (the six clips of `two-voices.ogg`), `rumble`
(brown noise low-passed below 150 Hz, 10 dB SNR), `hiss` (white noise, 10 dB), `noisy-stretches` (hiss and
rumble together at 5 dB over two stretches of 36 s), `far-speaker` (one speaker 14 dB down with synthetic
room reverb, hiss at 10 dB) and `short-turns` (turns of 1 to 3 s with gaps of 0.2 to 0.4 s). Two pt-BR speakers
alternate in each item, and the questions are the interrogative sentences of the corpus.

The audio is **generated, never committed**. `worker-gpu/tests/fixtures/noisy-set/recipe.json` pins every
clip (URL, byte range, sha256, speaker label, reference sentence and license) and declares the noise as
generated (color, band, seed). Every speech source is a Common Voice pt 17.0 clip under CC0-1.0; the recipe
validator refuses any other license or a missing sha256, and noise is never a file. The set holds no
production or private recording, and no real person's content other than the CC0 donors'; provenance is in
[fixtures-provenance.md](fixtures-provenance.md).

```bash
# Build: fetches the clips by byte range (or from a local copy with --local), checks each sha256,
# writes one .ogg per item (Opus mono 16 kHz, 32 kbps) and manifest.json.
python -m eclume_worker.noisyset build --recipe worker-gpu/tests/fixtures/noisy-set/recipe.json --out /data/noisy-set

# A/B: the first --settings file is the baseline. Each file is the job's `options` mapping.
python -m eclume_worker.bench --set /data/noisy-set \
  --settings worker-gpu/tests/fixtures/noisy-set/production.json --settings candidate.json
```

`production.json` mirrors the platform defaults (the engine's default model and compute type, diarization on
with the server's speaker limits, embeddings off, and the `039_compact_silence.sql` preprocessing). Each
settings file goes through `preprocess()` with `ECLUME_RNNOISE_MODEL` and then the engine, as a job does,
and word times go back to the original timeline. Before an A/B that decides a default, run the baseline
against the current admin preprocessing too (the platform's `preprocessing` block): the two differ only if
an admin changed it, and the A/B should start from what runs. The output echoes each setting's effective
engine options and the preprocessing that ran, because unknown keys are ignored and a typo must not pass
as "no change". `--settings` refuses the per-option flags (`--model`, `--compute-type`, `--batch-size`,
`--no-diarize`, `--no-embeddings`, `--decoding`) and a setting with `split_channels` enabled, since the set is mono.

**Decoding A/B (holetz/eclume#471).** `--decoding sequential` runs the single-file bench with faster-whisper's
own `transcribe` on the resident model instead of the batched pass (default `batched`); with `--settings`, the
file's `"decoding"` key is the switch, so two settings files that differ only in it run both modes on the same
audio and model. The single-file report carries `decoding` (the mode that ran, `null` for an engine with none)
beside `batch_size` (`null` in sequential), and each setting's echoed `options` carries it in set mode.

```bash
python -m eclume_worker.bench /bench/bench-1h.ogg --no-diarize --decoding sequential
python -m eclume_worker.bench --set /data/noisy-set --settings batched.json --settings sequential.json
```

Reading the JSON: `set` holds the manifest hash and each item's `audio_sha256`, so two runs can prove they
used the same audio. `settings.<name>.aggregate` has the numbers over the whole set, `settings.<name>.items`
the same per item, and `delta.<name>` each later setting minus the first, per metric. A negative delta
on `wer`, `loops`, `uncovered_speech_s` or `mixed_speaker_segments` is an improvement. The numbers compare
settings on the same set; they are not an absolute WER target.

| Metric | Definition |
| --- | --- |
| `loops`, `loop_words` | Maximal runs where a phrase of 1 to 8 words (after the `wer` normalization) repeats 4 or more times back to back, counted across segment boundaries, and the words they hold. |
| `uncovered_speech_s`, `uncovered_speech_share` | Stretches of 2 s or more inside the reference speech that no transcribed word overlaps, in seconds and as a share of the reference speech. A word without times covers its segment's span. |
| `wer`, `cer` | The pt-BR normalization and counts of [Text quality](#text-quality-wer-and-cer), micro-averaged: summed edit counts over summed reference length, never a mean of per-item rates. |
| `mixed_speaker_segments`, `mixed_speaker_share` | Segments whose words carry more than one speaker; `null` when diarization did not run. |

The reference speech for coverage never depends on the setting under test. On a set item it is the
manifest's placed clips (ground truth from construction); on a single audio it is the Silero VAD bundled with
faster-whisper, run with its default options on the original input. The single-file bench carries the same
metrics in a `robustness` block, and every existing key of its JSON is unchanged.

A private recording (for example, the one that motivated these metrics) is measured as a local check that its
owner runs outside the repository with the single-file bench; its audio, transcript and bench output are never
committed.

#### Run-to-run tolerance

Measured on the GPU host (GTX 1660 SUPER) on 2026-12-12 with the deployed `eclume-worker-gpu` image and its
cached models, in a throwaway container (`--network none`, `HF_HUB_OFFLINE=1`, models mounted read-only, removed
on exit) while the production worker was idle; the recipe's clips were read from a local copy of the Common
Voice tar, and each clip's sha256 matched. Baseline `production.json` against the same file with
`denoise.enabled: false`, run twice in a row with the same built set.

**Giving the bench container the token.** The production worker gets its Hugging Face token from a file mount,
and a bench container built from the description above has none: `whisperx-local` then logs "no Hugging Face
token: transcribing without diarization" and the report's `mixed_speaker_segments` is `null` (WER, CER, loops
and uncovered speech stay valid, but the mixed-speaker metric cannot be compared). Mount the host file
read-only at the path `resolve_hf_token` reads by default; `--network none` is unaffected because the file is
local:

```bash
docker --context gpu-host run --rm --gpus all --network none -e HF_HUB_OFFLINE=1 \
  -v /srv/eclume/models:/models:ro \
  -v /srv/eclume/secrets/hf_token:/run/secrets/hf_token:ro \
  eclume-worker-gpu:dev python -m eclume_worker.bench --set ... --settings ...
```

To keep the file elsewhere, mount it anywhere and set `ECLUME_HF_TOKEN_FILE` to that path. Never pass the token
as `-e HF_TOKEN=...` or on the command line (it would show in `docker inspect` and the process list), and never
paste it into a recipe, report or log. Before trusting an A/B, check that `mixed_speaker_segments` is not `null`
and that the output has no "no Hugging Face token" line; otherwise the run was undiarized.

| Quantity | Value |
| --- | --- |
| Set | 6 items, 507.1 s of audio, 422.4 s of reference speech, 878 reference words, 1.84 MiB built (recipe: 58 KB) |
| Build | 24 s, 123 clips fetched and checked |
| One A/B (two settings, the whole set) | 229 s and 227 s of wall time, about 114 s per setting; engine time 83 to 116 s per setting (real-time factor 0.16 to 0.23) |
| Clean fixture `two-voices.ogg`, single-file bench | 36 s; 0 loops, 0.0 s uncovered of 23.4 s of reference speech (100% covered), 0 mixed-speaker segments |
| Spread between the two runs | 0 on every metric: `wer`, `cer`, `loops`, `uncovered_speech_s` and `mixed_speaker_segments`, in the aggregate and in each of the six items |

| Metric | `production` | `no-denoise` | `delta` |
| --- | --- | --- | --- |
| `wer` | 0.1241 | 0.1253 | +0.0012 |
| `cer` | 0.0927 | 0.0931 | +0.0004 |
| `loops` | 0 | 0 | 0 |
| `uncovered_speech_s` | 13.82 (3.3%) | 15.00 (3.6%) | +1.18 |
| `mixed_speaker_segments` | 13 of 117 (11.1%) | 15 of 117 (12.8%) | +2 |

**Stated tolerance: none (exact).** On the same host, image, models and built audio, two passes gave identical
counts, so any difference between two settings is the setting, not noise. The tolerance holds only while
`set.items[].audio_sha256` is unchanged: a different ffmpeg or Opus build can change the encoded audio, and the
A/B must be re-run on both settings together, never compared with an older run. The delta of turning denoising
off is small (+0.0012 WER, +1.18 s uncovered, +2 mixed segments) and reproducible. The items that carry
the signal are `far-speaker` (WER 0.349, 11.7 s uncovered, 6 mixed segments of 16) and `noisy-stretches`
(WER 0.226); the production decoding loops on none of the six items, so a decoding candidate (#471) shows its
effect on `loops` only if it introduces loops, and the loop evidence of the recording that motivated this set stays
a local check.

Evidence for the owner's decisions: the set is small enough to keep out of the repository (1.84 MiB, built in 24 s
from a 58 KB recipe) and one A/B takes about 4 minutes of the GPU, so a gate cadence of "on demand, before a
default changes" costs one such run per candidate. The host's gate does not run it.

#### High-pass cutoff A/B (#474)

Measured on the GPU host (GTX 1660 SUPER) on 2026-12-12 under the same conditions as the run-to-run
tolerance above (deployed `eclume-worker-gpu` image with this branch's `eclume_worker` and `eclume_engines` on `PYTHONPATH`,
throwaway container with `--network none` and `HF_HUB_OFFLINE=1`, models read-only, a watchdog that stops
it if the production worker picks up a job, the production worker idle throughout). The set was rebuilt from
the recipe and the `production.json` baseline reproduced the tolerance run's numbers exactly. No Hugging
Face token was mounted, so the engine ran without diarization and `mixed_speaker_segments` is not measured;
WER, CER, loops and uncovered speech do not depend on diarization. Each setting is `production.json` with
`highpass` off, at 80 Hz or at 100 Hz (2 poles), with RNNoise at 0.6 (production) or off.

| Setting | `wer` | `cer` | `loops` | `uncovered_speech_s` |
| --- | --- | --- | --- | --- |
| RNNoise 0.6, high-pass off (baseline) | 0.1241 | 0.0927 | 0 | 13.82 (3.3%) |
| RNNoise 0.6, 80 Hz | 0.1219 | 0.0919 | 0 | 13.82 (3.3%) |
| RNNoise 0.6, 100 Hz | 0.1287 | 0.0929 | 0 | 13.80 (3.3%) |
| RNNoise off, high-pass off | 0.1253 | 0.0931 | 0 | 15.00 (3.6%) |
| RNNoise off, 80 Hz | 0.1241 | 0.0952 | 0 | 15.00 (3.6%) |
| RNNoise off, 100 Hz | 0.1196 | 0.0917 | 0 | 14.32 (3.4%) |

Per item, with RNNoise 0.6, WER off / 80 Hz / 100 Hz: `control` 0 / 0 / 0, `rumble` 0.0308 / 0.0256 /
0.0359, `hiss` 0.0184 in all three, `noisy-stretches` 0.226 / 0.2329 / 0.2466, `far-speaker` 0.3491 /
0.3373 / 0.3432, `short-turns` 0.0506 / 0.0506 / 0.057. The clean fixture `two-voices.ogg` (single-file
bench, reference from the recipe's six sentences, RNNoise 0.6): WER 0 and 0 s uncovered off and at 80 Hz;
WER 0 but 2.16 s uncovered (one stretch, 9.2% of the speech) at 100 Hz.

**Decision: 80 Hz stays.** The spec's rule lets 100 Hz replace 80 only if it lowers loops and uncovered speech
without raising WER on the set, with the clean fixture no worse. Under the production chain (RNNoise 0.6),
100 Hz raises WER (+0.0068 over 80 Hz, +0.0046 over off), leaves loops at 0 and uncovered speech within
0.02 s, and loses 2.16 s of the clean fixture; 80 Hz lowers WER by 0.0022 against off (the `rumble` and
`far-speaker` items) and is neutral on the clean fixture. With RNNoise off, 100 Hz scores best (0.1196) and 80 Hz
is neutral on WER: evidence for the RNNoise decision, which stays the maintainer's and is not changed here.
The differences are a few words over 878 reference words, inside the set's resolution, so the high-pass is a
safe default rather than a measured quality gain.

#### Decoding A/B (#471)

Measured on the GPU host (GTX 1660 SUPER) on 2026-12-12 under the same conditions as the high-pass A/B above
(deployed `eclume-worker-gpu` image with this branch's `eclume_worker` and `eclume_engines` on `PYTHONPATH`,
throwaway container with `--network none` and `HF_HUB_OFFLINE=1`, models read-only, the production worker idle
throughout, no Hugging Face token, so no diarization). The set was rebuilt from the recipe (manifest
`1e73d9ad…`). Both settings are `production.json` with `highpass` at 80 Hz (the platform default since
migration 040); the second adds `"decoding": "sequential"`. The batched baseline reproduced the high-pass A/B's
80 Hz row exactly.

| Setting | `wer` | `cer` | `loops` | `uncovered_speech_s` | Segments |
| --- | --- | --- | --- | --- | --- |
| batched (baseline) | 0.1219 | 0.0919 | 0 | 13.82 (3.3%) | 116 |
| sequential | 0.0968 | 0.0592 | 0 | 11.74 (2.8%) | 125 |

Per item, WER batched / sequential: `control` 0 / 0, `rumble` 0.0256 / 0.0154, `hiss` 0.0184 / 0.0184,
`noisy-stretches` 0.2329 / 0.2534, `far-speaker` 0.3373 / 0.2012, `short-turns` 0.0506 / 0.0506. Sequential
recovers the 2.13 s `noisy-stretches` left uncovered and keeps `far-speaker`'s 11.7 s; its gain is mostly the
quiet far speaker. The clean fixture `two-voices.ogg` (single-file bench, reference from the recipe's six
sentences): WER 0 and 47 words in both modes; 0 s uncovered in batched, 2.16 s (one stretch, 9.2% of the speech)
in sequential, where the aligner placed the same words differently.

Time, on the LibriVox hour (`bench-1h.ogg`, single-file bench without diarization, each mode in its own process
so both load the models):

| Mode | Processing of 1 h | Real-time factor | Min per hour of audio | Peak VRAM | Uncovered speech (Silero VAD) |
| --- | --- | --- | --- | --- | --- |
| batched | 299 s | 0.084 | 5.01 | 3,593 MiB | 31.1 s (0.9%), 7 stretches |
| sequential | 471 s | 0.131 | 7.89 | 4,198 MiB | 26.8 s (0.8%), 12 stretches |

Sequential costs +172 s per hour of audio on ASR and alignment (+57%); with diarization's ~180 s per hour
(above; batch 4 took 517 s with diarization) the whole job grows by about +33%, above the ~25% the spec set as
the budget for making it the default.
Neither mode looped on any input. **Batched stays the default**, as the spec ships it: sequential improves the
noisy set's WER and coverage, but the time budget and the listening check stay open before the default switch,
which is the maintainer's call.

**The default switch (holetz/eclume#493).** The whole-job time was then measured on a real 69-minute noisy
recording instead of estimated from the bench hour: sequential decoding with the people-name hints off took
11.9 minutes against batched's 9.7, diarization included, **+23%**, inside the ~25% budget. On that recording
it removed every loop batched produced, recovered two questions batched had dropped and transcribed 4% more
words; on the noisy set above it cut WER from 12.2% to 9.7% and CER from 9.2% to 5.9%. The hints stay off
because, under sequential, `auto` turns them on and a name the audio does not support is invented and costs
the speech after it (holetz/eclume#492). With the listening check and the time budget met, #471's open
decision closes: **sequential with `people_hotwords: off` is the platform default**, set by migration 046 on
every installation still on the shipped `batched` + `auto` pair; `batched` stays available at
Admin › Transcription.

**The guard (holetz/eclume#492).** With hints on, the sequential pass also looks for a hint name repeated 3 or
more times in one segment and for a segment cut mid-sentence before 10 s or more of silence, and decodes those
windows again without the hints (warning `hint_hallucination_redecoded`). It is covered by unit tests over
segments shaped like the failure, not by a GPU run: whether `auto` is safe again under the guard is still to be
measured on the 69-minute recording, so the default stays `off`.

## Image

`worker-gpu/Dockerfile` is built on the host, from the repository root:

```bash
docker --context gpu-host build -t eclume-worker-gpu:dev -f worker-gpu/Dockerfile .
```

- **No `nvidia/cuda` base.** The base is `python:3.12-slim-bookworm` with `ffmpeg`, as in
  whisperx-asr-service: the torch 2.8 (cu128) and CTranslate2 wheels bring the CUDA/cuDNN
  runtime, and the NVIDIA Container Toolkit injects the driver. Turing (sm_75) is among the
  architectures of the cu128 wheels.
- **The dependencies come from `uv.lock`,** with `uv sync --package eclume-worker --extra gpu`. The
  image runs the same version that CI resolved.
- **Single stage and no triton:** ~8 GB. In a multi-stage build, the ~7 GB `.venv` would exist twice
  on the host's disk (builder cache and final layer). triton only serves
  `torch.compile`, which the worker does not use, and is removed in the same layer where it is installed.
- **The build context is filtered** by `worker-gpu/Dockerfile.dockerignore`, which BuildKit reads
  because it sits next to the Dockerfile. Only the workspace manifests and the code of `engines/` and
  `worker-gpu/` go in.
- **No models in the image.** It runs as uid 1000, the owner of `/srv/eclume`, with `HOME=/tmp`.

## Preprocessing

Before the ASR, the job treats the audio with the image's `ffmpeg` (Debian bookworm, 5.1, with `highpass`,
`arnndn`, `afftdn`, `loudnorm`, `silencedetect`, `atrim` and `pan`), per the configuration the admin defines in
Pré-processamento and that arrives in `options.preprocess`. The order and the rules are in the
[jobs contract](../standards/api/jobs-transcricao.md#preprocessing).

- **RNNoise model:** `cb.rnnn` (conjoined-burgers, from GregorR/rnnoise-models, trained on general
  speech with ambient noise) enters the image through `ADD --checksum`, at
  `/opt/eclume/rnnoise/cb.rnnn`, with `ECLUME_RNNOISE_MODEL` pointing to it. Without the file (dev
  outside the image), noise reduction uses `afftdn` and warns `rnnoise_model_missing`.
- **Check the image:**

  ```bash
  docker --context gpu-host run --rm --entrypoint sh eclume-worker-gpu:dev \
    -c 'test -s "$ECLUME_RNNOISE_MODEL" && ffmpeg -hide_banner -filters | grep -E "arnndn|loudnorm|silencedetect"'
  ```

- The treated audio the ASR hears stays only in `ECLUME_WORK_DIR` and leaves with the job. The bucket keeps
  the original and, beside it, the listening rendition `r{revision}/listening.ogg` (holetz/eclume#481),
  made from the whole treated audio before the trim; the rule is in
  [jobs-transcricao.md](/docs/standards/api/jobs-transcricao.md#listening-rendition).
- The tests (`worker-gpu/tests/test_preprocess.py`) use synthetic `lavfi` audio and run where
  `ffmpeg` exists (the host, `remote-run`); without it, they skip.

## Models and token

- **Model cache:** `/srv/eclume/models`, mounted at `/models` (`HF_HOME=/models/huggingface`,
  `TORCH_HOME=/models/torch`). The first job downloads ~3.9 GB: `large-v3-turbo` (CTranslate2), the
  pt wav2vec2 `jonatasgrosman/wav2vec2-large-xlsr-53-portuguese` and pyannote `community-1`. NLTK's
  `punkt_tab`, which alignment uses, comes embedded in the image.
- **Hugging Face token:** `/srv/eclume/secrets/hf_token` (chmod 600, owner holetz), mounted
  at `/run/secrets/hf_token`, or the `HF_TOKEN` variable. It is reread on every job, so creating or
  changing the token does not require restarting the worker. The token's account must have accepted the terms
  of `pyannote/speaker-diarization-community-1`; segmentation and embedding are in the same
  repository.
- **Check access:**

  ```bash
  curl -s -o /dev/null -w "%{http_code}\n" -L -H "Authorization: Bearer $(cat /srv/eclume/secrets/hf_token)" \
    https://huggingface.co/pyannote/speaker-diarization-community-1/resolve/main/config.yaml   # 200
  ```

- **Platform token:** the admin stores the token in Administração → Locutores, and it reaches
  each job encrypted in the `options` (`hf_token_encrypted`), taking precedence over `HF_TOKEN` and the
  file. To open it, the worker needs `ECLUME_ENCRYPTION_KEY` (or `ECLUME_SECRET_KEY`)
  **equal to the server's**; without it, the job warns `hf_token_undecryptable` and uses the environment's token.
- **Without a token or without access,** the worker transcribes and aligns with a single speaker and warns in
  `engine_info.warnings`.

## Operation

```bash
docker --context gpu-host compose -p eclume-gpu-test -f deploy/docker-compose.gpu-test.yml up -d --build --wait
remote-run . 'ECLUME_GPU_E2E=1 uv run pytest worker-gpu/tests/test_gpu_e2e.py -v -s'
docker --context gpu-host compose -p eclume-gpu-test -f deploy/docker-compose.gpu-test.yml down -v
```

| Variable | Default | What it does |
|---|---|---|
| `ECLUME_REDIS_URL` | `redis://localhost:6379/0` | Redis for the queues and progress |
| `ECLUME_S3_BUCKET`, `ECLUME_S3_ENDPOINT_URL`, `ECLUME_S3_ACCESS_KEY`, `ECLUME_S3_SECRET_KEY`, `ECLUME_S3_REGION` | `eclume`, —, —, —, `us-east-1` | bucket for audio and artifacts (MinIO) |
| `ECLUME_ENGINE` | empty | forces the process's engine (`cpu` in dev and E2E); empty, `options.engine` applies. Forced, it ignores the admin's model, compute type and batch |
| `ECLUME_DEVICE` | `cuda` | torch and CTranslate2 device |
| `ECLUME_BATCH_SIZE` | empty | fixed initial ASR batch; empty, it comes from the free VRAM |
| `ECLUME_MODEL_IDLE_SECONDS` | `300` | unloads the models after this time without a job or a dictation; a dictation warm-up keeps the model for up to 420 s, and one that it loaded and nothing used goes then, whatever this says |
| `ECLUME_RECYCLE_ON_IDLE` | `1` | after the idle unload, exits the process if torch was imported (the container comes back up without it); `0` keeps the process |
| `ECLUME_KEEP_ASR_RESIDENT` | `1` | keeps the ASR loaded between steps and between jobs; `0` goes back to one model at a time |
| `ECLUME_RESIDENT_MIN_FREE_MB` | `2500` | minimum free VRAM, with the ASR loaded, for it to stay when loading the aligner or pyannote |
| `ECLUME_JOB_TIMEOUT_SECONDS` | `21600` | limit of a job (6 h) |
| `ECLUME_WORK_DIR` | `/tmp/eclume-work` | where the audio is downloaded; cleaned at the end of the job, and at startup the worker removes the job directories a killed process left (only the ones it created: marked `.eclume-workdir` or named like its own; a directory a live process holds a lock on is never touched, so two workers may share it; a failing sweep is logged and the worker starts anyway) |
| `HF_TOKEN`, `ECLUME_HF_TOKEN_FILE` | —, `/run/secrets/hf_token` | Hugging Face token (the platform's, arriving in the job, wins) |
| `ECLUME_ENCRYPTION_KEY`, `ECLUME_SECRET_KEY` | — | the same as the server's: open the HF token that arrives encrypted in the job |
| `ECLUME_REMOTE_BASE_URL`, `ECLUME_REMOTE_API_KEY`, `ECLUME_REMOTE_MODEL` | — | `openai-compatible` engine (speaches) |

- **Heartbeat.** Every 15 s the worker writes `eclume:gpu:health` (TTL 45 s) with the GPU through NVML,
  the resident model and whether a job is running; it is what Administração → Saúde shows. To check on the
  host: `valkey-cli HGETALL eclume:gpu:health` in the stack's Valkey (the `redis` service).
  Measured on the GTX 1660 SUPER on 2026-09-25: name, 6,144 MiB total and the production stack's VRAM (3,659 MiB) read correctly; the
  hash disappears within 45 s after a `kill` and immediately on a `docker stop`.
- **Cold load.** Two lines say where the time of a first job or dictation goes: `cold load: imports in
  <n> ms` (torch, CTranslate2 and WhisperX, once per process) and `loaded asr <model> in <n> ms`.
- **Lost GPU device.** A host `systemctl daemon-reload` drops `/dev/nvidia*` from the container's
  cgroup: new opens fail with `EPERM` while NVML's already-open handle keeps answering, so the
  heartbeat looks healthy and the next job fails with "no CUDA-capable device". Each heartbeat round
  therefore opens `/dev/nvidiactl` read-write fresh. When the device opened at startup and that open
  now raises `PermissionError`, and neither a job nor a dictation runs, the worker logs "GPU device
  access lost (host daemon-reload?); recycling the container" and sends itself `SIGTERM`, as the
  idle recycling does; `restart: unless-stopped` starts it again and the NVIDIA hook grants the
  devices. A CPU host, with no device node, never recycles ([host-setup.md](host-setup.md)).
- **VRAM shared with Jellyfin.** There are at most two models on the GPU: the ASR, resident between
  jobs, and the one of the current step (aligner or pyannote), which leaves at the end of the job, also when a
  step fails. Before loading the
  step's one with fewer than `ECLUME_RESIDENT_MIN_FREE_MB` free — Jellyfin transcoding, for
  example —, the ASR leaves; an OOM in a step with it resident unloads it and repeats the step. After
  `ECLUME_MODEL_IDLE_SECONDS` without a job, the worker unloads everything and keeps only the CUDA context
  (~120 MiB). `python -m eclume_worker.bench <audio> --repeat 3` measures consecutive jobs on the same
  engine (`runs_s`), and `--single-slot` the one-model-at-a-time behavior.
- **A game on the host.** While one runs, the worker takes no job, sends the running one back to the queue
  and gives the whole card back, CUDA context included, because the process restarts without torch. What
  stops when, and the 15 s limit, are in the
  [contract](../standards/api/jobs-transcricao.md#the-game-hold); how to hold by hand and how to measure
  the stop, in [deploy-producao.md](deploy-producao.md#lending-the-gpu-to-a-game).
- **Process recycling when idle.** Unloading the models returns the VRAM, but the process
  kept ~4.4 GB of anonymous memory (torch, CTranslate2, pyannote and the glibc arenas) and
  ~150 MiB of CUDA-context VRAM (measured on 2026-10-06). Therefore, right after the idle
  unload, if `torch` is in `sys.modules` and no job is running, the worker logs "reciclando o
  processo para devolver a memória" with the current RSS and sends `SIGTERM` to itself: arq stops
  taking jobs, runs the `shutdown` (removes the heartbeat) and exits; `restart: unless-stopped` brings up a new
  process that does not import torch until the next job (`healthcheck.start_period` covers the
  return). A light process, which never imported torch, does not restart. The cost is reloading the
  models on the job after the idle period, which was already the case after the unload. A dictation that
  arrives meanwhile waits for the new process, because the old one leaves `eclume:gpu:restarting`
  ([dictation.md](../standards/api/dictation.md#the-model-that-is-not-loaded)). `MALLOC_ARENA_MAX=2` in the image and
  a 2 s `poll_delay` in arq complement it. `watchdog.sh` does not alert on this
  restart: the container only counts as bad in two consecutive rounds, and the absent heartbeat
  likewise.
- **Out of memory.** An OOM is the "out of memory" text of torch or CTranslate2, or pyannote's
  `MemoryError` ("batch_size (...) is probably too large"), which its VAD inside whisperx's transcribe
  raises; any `MemoryError` counts. An OOM in the ASR halves the batch down to 1. If it still falls short, the model
  falls to `medium` (warning `fallback_medium`). On each step back, the previous model leaves the VRAM before
  the new attempt. When that is exhausted, the job fails with `out_of_memory`.
- **Disk.** The host has little free space. Check `df -h /` before a build, and, after
  testing, take the compose down with `down -v` and delete the old `eclume-worker-gpu` images.
