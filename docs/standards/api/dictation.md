---
type: standard
title: Dictation (synchronous transcription and rewrite templates)
description: The synchronous path of push-to-talk dictation — clips of up to 5 minutes, the `/dictation/*` routes, their limits and errors, the warm-up that loads the model while the person speaks, the wait for a cold load or a restarting GPU worker, the refusal during a game on the host, the order of the time limits and every ceiling a clip crosses, the request/reply over Redis pub/sub with the GPU worker (transcription) and the CPU worker (rewrite), nothing of the audio or the text stored or logged, the per-user templates with seeded defaults and the `dictation` provider purpose.
resource: engines/src/eclume_engines/rpc.py, server/src/eclume_server/dictation.py, server/src/eclume_server/routes/dictation.py, worker-gpu/src/eclume_worker/dictation.py, desktop/src-tauri/src/dictate_cli.rs, server/tests/test_dictation_limits.py
tags: [api, dictation, redis, pubsub, privacy, templates, warm-up, timeouts]
timestamp: 2026-12-23
audience: both
authority: current
source: holetz/eclume#433, holetz/eclume#432, holetz/eclume#628, holetz/eclume#760, holetz/eclume#775
maintainer: holetz
---

# Dictation

A clip of up to 5 minutes becomes text in the same request, and the account's templates rewrite it. It is not a
recording: nothing goes to the bucket, to an arq queue or to the transcript tables. Schemas and
statuses are in `contracts/openapi-v1.yaml` (since 2.32.0).

## Privacy

- Neither the audio nor the text, raw or rewritten, is stored or logged. Only the templates are.
- A client may keep its own undelivered clip **in memory only** so the person can retry without
  speaking again (the desktop app: 10 minutes, never on disk). A retry is a new request; the server
  keeps nothing of the first one and cannot tell it from any other.
- Transport is request/reply over **Redis pub/sub** (`eclume_engines/rpc.py`): a published message
  lives only in memory. A key, a list or an arq job is forbidden for audio or text, because the
  production Redis runs with `appendonly yes`. What the warm-up leaves in keys is markers and ASR
  options (engine, model, compute type, language, endpoint), never the vocabulary, which holds names.
- The API reads the body into memory; the GPU worker keeps the clip in `/dev/shm` when it exists and
  deletes it before replying.
- Errors from these paths log a code or an exception type, never a message that may carry the text.
- **The desktop's `--dictate-stdin` mode is a dictation client under the same rule** (spec 760): the
  OpenCode plugin pipes a clip to `eclume-desktop --dictate-stdin`, which sends it with the app's
  device credential and pinned trust and prints the reply as one JSON line on stdout, or
  `{"error": "<code>"}`. The clip travels over the pipe, never to disk; the mode starts no logger
  and writes nothing of the audio or the text anywhere but that stdout, and its error carries only a
  code, never the server's `detail`; the plugin reads stdout alone and logs nothing. Its contract is
  [desktop-interface.md](../code/desktop-interface.md#the-opencode-plugin).

## Routes

| Route | Scope | Answer |
|---|---|---|
| `POST /dictation/warm-up` | `recordings:write` | 202 at once with `model`: `ready`, `loading`, `unavailable` or `on_hold` |
| `POST /dictation/transcriptions[?template_id]` | `recordings:write` | the text, its language, `duration_ms`, `processing_ms` and the rewrite |
| `POST /dictation/rewrite` | `recordings:write` | the text rewritten by a template |
| `GET /dictation/templates` | `recordings:read` | every template, in `position` order |
| `POST`, `PATCH`, `DELETE /dictation/templates[/{id}]` | `recordings:write` | the template |

- The body of a transcription is the audio itself (`audio/*`), never multipart, so nothing spools to
  disk: at most 10 MiB and 300 s of speech ([the clip](#the-clip-and-the-ceilings-it-crosses)). Not an
  audio type, empty or unreadable: 415 `unsupported_media_type`; more seconds: 422 `audio_too_long`;
  more bytes: 413 `payload_too_large`.
- With `template_id`, a failed rewrite still answers 200 with the raw text, `rewritten_text: null`
  and `rewrite_error` (`rewrite_unavailable`, `rewrite_failed` or `quota_exceeded`). A clip without
  speech is not rewritten.
- Nobody subscribed to a channel is an immediate 503 (`dictation_unavailable`,
  `rewrite_unavailable`), except for a GPU worker that is restarting, which is waited for
  ([below](#the-model-that-is-not-loaded)). A reply that does not arrive in
  `ECLUME_DICTATION_ASR_TIMEOUT_S` (300) or `ECLUME_DICTATION_REWRITE_TIMEOUT_S` (60) is the same 503.
  A long text gets longer to be rewritten: a second for every 40 characters, up to 240 s
  (`dictation.rewrite_wait`).
- While a game holds the GPU, a transcription is an immediate 503 `host_in_use`
  ([below](#during-a-game)). A rewrite does not use the GPU and goes on.

## The clip and the ceilings it crosses

Every client records at most **300 s**, as 16 kHz mono 16-bit WAV: 9.6 MB. It is not compressed: the
ceilings are raised on this route alone, and no client carries an encoder for it. What a clip crosses
has to let it through, and an outer ceiling sits above the inner one, which answers with the reason:

| Ceiling | Value | Where |
|---|---|---|
| Recording, desktop app and OpenCode plugin | 300 s | `MAX_CLIP`, `desktop/crates/dictation/src/clip.rs`; `MAX_SECONDS`, `desktop/opencode-plugin/lib/dictation.js` |
| GNOME extension's watchdog | 305 s | `WATCHDOG_MS`, `desktop/gnome-extension/lib/hold.js` |
| The binary's stdin (`--dictate-stdin`) | 10 MiB | `MAX_AUDIO_BYTES`, `desktop/src-tauri/src/dictate_cli.rs` |
| Edge Caddy, this route only (9 MiB on the rest) | 11 MiB | `request_body`, `deploy/docker-compose.prod.yml` |
| API body, this route only | 10 MiB | `DICTATION_AUDIO_LIMIT`, `server/src/eclume_server/limits.py` |
| Clips in the API's memory at once | 256 MiB, 27 of 5 minutes | `CLIPS_IN_MEMORY`, `server/src/eclume_server/dictation.py` |
| Clips in Redis that the worker has not read | 2 per API process | `CLIPS_AT_ONCE`, `server/src/eclume_server/context.py` |
| Unread clips Redis keeps for a listener | 64 MB, no time limit | `client-output-buffer-limit pubsub`, `deploy/docker-compose.prod.yml` |
| GPU worker | 300 s, plus 5 s of tolerance | `MAX_CLIP_S`, `TOLERANCE_S`, `worker-gpu/src/eclume_worker/dictation.py` |
| The worker's `/dev/shm`: the clip and its converted copy, about 20 MB | 64 MB | Docker's default; one dictation at a time |

- **Why two at a time.** An unread clip is in Redis's memory, twice for a moment, and a dozen at once
  passed its `maxmemory`: with `noeviction` it then refuses the writes of the job queue too. `PUBLISH`
  returns before the listener reads, so a clip keeps its turn until the worker answers the question sent
  right after it (`rpc.HOLDS`); the other clips wait in the API.
- **Why a ceiling in the API.** A clip waits there for up to 300 s, and 30 requests a minute from one
  account would pass the container's 768 MiB. The clip that does not fit is refused before it is read:
  503 `dictation_unavailable`. A clip leaves the memory before its rewrite.
- **Why no time limit in Redis.** The default drops a subscriber that has more than 8 MB unread for
  60 s: one clip, while the GPU worker imports its libraries for a cold load. The clip went with the
  subscription.
- **The tolerance** is for what the microphone had already delivered when a client stopped at 300 s.
- A failed dictation can be sent again from the desktop app, which keeps the clip in memory for
  10 minutes ([desktop-gravacao.md](../code/desktop-gravacao.md#dictation)). The OpenCode plugin keeps
  none: the person speaks again.

## The model that is not loaded

The GPU worker gives its memory back after `ECLUME_MODEL_IDLE_SECONDS` without use, so the first
dictation after a pause meets a worker with no model, or one that is restarting. Loading took up to
95 s in production (spec 774). A long clip can also outlive the model that was there when it started.
Two things cover it, on both paths (the desktop app and the OpenCode
plugin): the model loads, or stays, from the moment the recording starts, and the dictation waits for
what is left.
A model kept resident is **not** the answer: the GPU is shared.

- **Warm-up.** A client sends `POST /dictation/warm-up` when a recording starts, with no body, and
  waits for nothing: any failure of it (a server from before 2.40.0 answers 404) is dropped and the
  dictation goes on as without it. The server reads the heartbeat
  ([jobs-transcricao.md](jobs-transcricao.md#gpu-worker-heartbeat)), publishes on
  `eclume:gpu:dictation:warm-up`, and answers without waiting for the load.
- **The state is the answer's `model`**: `ready` (loaded, or an engine that loads nothing), `loading`,
  `unavailable` (no worker, and none coming back) or `on_hold` (2.41.0: a game holds the GPU, and
  nothing is passed on). There is no polling. The enum may grow: a client
  treats a value it does not know as no news.
- **What the person reads.** With `loading` at the start, a client that has waited 2 s for the text
  says that the model is loading instead of that it is transcribing: a loaded model answers in less,
  so a load that ended while the person spoke is never mentioned.
- **The worker decides** (`EngineRegistry.warm_up`). A resident model is kept for the recording for
  420 s (`WARM_HOLD_S`), the longest clip and the time to send it, whatever
  `ECLUME_MODEL_IDLE_SECONDS` says; the dictation ends that hold. With none resident it loads one,
  unless a job or a dictation runs: whatever may not load a model for a dictation that has not come yet
  is refused there. A failed warm-up is a log line; the dictation loads the model itself.
- **An account cannot hold the GPU without dictating.** Warm-ups count against
  `ECLUME_DICTATION_REQUESTS_PER_MINUTE` in a counter of their own, so one never takes the slot of a
  dictation, and an account out of its GPU minutes gets the same 403. A model that a warm-up loaded and
  nothing used goes when its 420 s end, whatever `ECLUME_MODEL_IDLE_SECONDS` says, and a warm-up does not
  move the idle clock. After a warm-up was passed on, the account's next one is not for 15 min
  (`eclume:dictation:warmed:<user>`) unless a dictation was transcribed in between; it still answers the
  model's state.
- **Restarting is not down.** A worker that ends to be started again (idle recycle, lost GPU device, a game)
  leaves `eclume:gpu:restarting` for 120 s
  ([jobs-transcricao.md](jobs-transcricao.md#gpu-worker-heartbeat)). With nobody subscribed and that
  key present, the server looks for a subscriber every second, inside the same 300 s, and sends the clip
  when there is one; without it the 503 is immediate. A warm-up that meets the gap leaves its options in
  `eclume:gpu:dictation:warm-up:pending` (120 s) for the new process.
- **A worker that dies with the clip** ends the wait early. Every 5 s the server asks, on the channel
  the clip went through, whether the listeners still hold that request (`rpc.HOLDS`; an id, no content):
  - nobody hears the question and the heartbeat is gone: the worker died, and the 503 comes within
    50 s of the crash;
  - every listener says no: the process that had the clip died and another took its place, so the 503
    comes in seconds, though the heartbeat never expired;
  - somebody heard and said nothing: it is busy importing, or older than the question, and is waited for.

### Time limits

Each limit is longer than the one inside it, so the one that knows what happened answers first.
`server/tests/test_dictation_limits.py` reads the files and fails when the order breaks.

| Limit | Seconds | Where |
|---|---|---|
| The server's wait for the text, load and restart included | 300 | `ECLUME_DICTATION_ASR_TIMEOUT_S` |
| The desktop client's request | 390 | `DICTATION_TIMEOUT`, `desktop/crates/sync/src/protocol.rs` |
| The OpenCode host's kill of the binary | 400 | `TIMEOUT_SECONDS`, `desktop/opencode-plugin/lib/dictation.js` |
| The plugin's wait for the binary | 405 | `ANSWER_TIMEOUT_SECONDS`, the same file |

The 90 s between the server and the client are for sending the clip: 9.6 MB in 90 s are 0.9 Mbit/s. The
reverse proxy sets no response timeout. Beside the chain: a claim lives 360 s
(`eclume_engines.rpc.CLAIM_TTL_S`), above the longest wait, or a late listener would answer a clip
twice; and a worker that stops finishes the dictation in flight for up to 300 s. A client's warm-up
gives up at 10 s.

## During a game

While a game runs on the GPU's host, the card is its
([the hold](jobs-transcricao.md#the-game-hold)). A dictation is refused instead of waiting: nobody
knows when a game ends.

- **The server refuses it from the lease**, before it asks the worker: 503 `host_in_use`. The worker
  refuses too, for the moment between the two reads.
- **A dictation in progress has 15 s to end.** Most do, and are delivered. One that does not goes with
  the worker's process and is answered `host_in_use`.
- **Any failure during a game is the game's**: with the lease there, a clip that ran out of memory, or
  that nobody answered, is `host_in_use` too. Only what is wrong with the clip keeps its own code
  (`audio_decode_failed`, `audio_too_long`).
- **What the person reads.** The desktop app says that a game uses the machine that transcribes and
  that dictation returns some minutes after it, in the app's language, and keeps the clip for 10 minutes
  to send again; the OpenCode plugin says the same. An app from before 2.41.0 shows the server's own text.

## Limits

- `ECLUME_DICTATION_REQUESTS_PER_MINUTE` (30) per account, shared by transcription and rewrite: 429.
- An account out of its 24 h GPU minutes gets 403 `quota_exceeded` (`gpu_minutes_24h`). Dictation
  checks that quota and does not add to it.
- Each rewrite counts one `agent_requests_24h` request, refunded when it fails.

## Transcription (GPU worker)

- The GPU worker listens on `eclume:gpu:dictation` beside its arq worker and calls the resident ASR
  from a second thread: no queue, no lock shared with the meeting job, no alignment, diarization or
  embeddings; one dictation at a time. CTranslate2 serializes the two callers between batches, so a
  dictation never waits for a whole meeting job. The idle unload and recycle wait for a dictation or a
  warm-up in flight.
- A cold load is logged as `cold load: imports in <n> ms` and `loaded asr <model> in <n> ms`:
  durations only, never the audio or the text.
- Request header `{options: {engine, language, model, compute_type, endpoint_url, vocabulary}}`,
  body the audio. Reply `{ok, text, language, duration_ms}` or `{ok: false, error_code}`
  (`audio_decode_failed`, `audio_too_long`, `engine_busy`, `out_of_memory`, `asr_failed`,
  `internal_error`).
- Language: the account's (`/me/transcription`), then the platform default, then `pt`; `auto` is
  sent as `null` and detected. The vocabulary is the account's people, as for meetings
  ([jobs-transcricao.md](jobs-transcricao.md)).
- The `eclume-gpu` Redis user publishes and subscribes only on `eclume:gpu:dictation*`
  ([server-nucleo.md](../code/server-nucleo.md)).

## Rewrite (CPU worker)

- The CPU worker listens on `eclume:rewrite` beside the agent slots (four at once): it holds the
  provider credentials and the egress, and a rewrite does not queue behind summaries.
- The provider is the one with the `dictation` purpose ([server-agentes.md](../code/server-agentes.md)).
  The prompt asks for only the result, in the language of the dictated text unless the template says
  otherwise, and treats the text as material, not as instructions.
- No enabled provider, a missing credential or a busy GPU (Ollama) is `rewrite_unavailable`; any
  other provider failure is `rewrite_failed`. There is no retry.

## Templates

- `dictation_templates`, owned by the account under RLS: `name` (80), `instruction` (4000),
  `shortcut` (2 to 9, unique in the account, or null: 409 `shortcut_taken`) and `position`. At most
  50 per account (409 `conflict`).
- The first `GET /dictation/templates` seeds "corporate e-mail" (shortcut 2) and "prompt for an LLM"
  (shortcut 3) in the account's locale (then `Accept-Language`, then `en`), leaving empty a shortcut
  already taken. `users.dictation_seeded_at` makes it once: deleted defaults do not come back.

## Tests

- `server/tests/test_dictation_limits.py` pins the clip's length, every ceiling its bytes cross and the
  order of the time limits, across the server, the worker, the edge, Redis, the desktop app and the plugin.
- `server/tests/test_dictation.py` runs end to end over the real Redis with a fake GPU worker and the
  real rewrite listener with fake agents; the suite's burst workers (`run_cpu`) leave the listener out.
- `worker-gpu/tests/test_dictation.py` needs ffmpeg; `deploy/test_redis_aof_reload.py` proves, on the
  production image and configuration, the ACL, that a worker that reads nothing keeps its subscription
  and that no clip reaches the AOF; `deploy/test_caddy_body_limits.py` sends a clip at the ceiling through
  the real edge.
