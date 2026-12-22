---
type: standard
title: Dictation (synchronous transcription and rewrite templates)
description: The synchronous path of push-to-talk dictation — `/dictation/*` routes, their limits and errors, the warm-up that loads the model while the person speaks, the wait for a cold load or a restarting GPU worker and the order of the time limits, the request/reply over Redis pub/sub with the GPU worker (transcription) and the CPU worker (rewrite), nothing of the audio or the text stored or logged, the per-user templates with seeded defaults and the `dictation` provider purpose.
resource: engines/src/eclume_engines/rpc.py, server/src/eclume_server/dictation.py, server/src/eclume_server/routes/dictation.py, worker-gpu/src/eclume_worker/dictation.py, desktop/src-tauri/src/dictate_cli.rs, server/tests/test_dictation_limits.py
tags: [api, dictation, redis, pubsub, privacy, templates, warm-up, timeouts]
timestamp: 2026-12-22
audience: both
authority: current
source: holetz/eclume#433, holetz/eclume#432, holetz/eclume#628, holetz/eclume#760
maintainer: holetz
---

# Dictation

A short clip becomes text in the same request, and the account's templates rewrite it. It is not a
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
| `POST /dictation/warm-up` | `recordings:write` | 202 at once with `model`: `ready`, `loading` or `unavailable` |
| `POST /dictation/transcriptions[?template_id]` | `recordings:write` | the text, its language, `duration_ms`, `processing_ms` and the rewrite |
| `POST /dictation/rewrite` | `recordings:write` | the text rewritten by a template |
| `GET /dictation/templates` | `recordings:read` | every template, in `position` order |
| `POST`, `PATCH`, `DELETE /dictation/templates[/{id}]` | `recordings:write` | the template |

- The body of a transcription is the audio itself (`audio/*`), never multipart, so nothing spools to
  disk: at most 4 MiB (the route's body ceiling) and 120 s. Not an audio type, empty or unreadable:
  415 `unsupported_media_type`; longer: 422 `audio_too_long`.
- With `template_id`, a failed rewrite still answers 200 with the raw text, `rewritten_text: null`
  and `rewrite_error` (`rewrite_unavailable`, `rewrite_failed` or `quota_exceeded`). A clip without
  speech is not rewritten.
- Nobody subscribed to a channel is an immediate 503 (`dictation_unavailable`,
  `rewrite_unavailable`), except for a GPU worker that is restarting, which is waited for
  ([below](#the-model-that-is-not-loaded)). A reply that does not arrive in
  `ECLUME_DICTATION_ASR_TIMEOUT_S` (120) or `ECLUME_DICTATION_REWRITE_TIMEOUT_S` (60) is the same 503.

## The model that is not loaded

The GPU worker gives its memory back after `ECLUME_MODEL_IDLE_SECONDS` without use, so the first
dictation after a pause meets a worker with no model, or one that is restarting. Loading took up to
95 s in production (spec 774). Two things cover it, on both paths (the desktop app and the OpenCode
plugin): the model starts loading when the recording starts, and the dictation waits for what is left.
A model kept resident is **not** the answer: the GPU is shared.

- **Warm-up.** A client sends `POST /dictation/warm-up` when a recording starts, with no body, and
  waits for nothing: any failure of it (a server from before 2.40.0 answers 404) is dropped and the
  dictation goes on as without it. The server reads the heartbeat
  ([jobs-transcricao.md](jobs-transcricao.md#gpu-worker-heartbeat)), publishes on
  `eclume:gpu:dictation:warm-up` when no ASR model is resident, and answers without waiting for the load.
- **The state is the answer's `model`**: `ready` (loaded, or an engine that loads nothing), `loading`
  or `unavailable` (no worker, and none coming back). There is no polling. The enum may grow: a client
  treats a value it does not know as no news.
- **What the person reads.** With `loading` at the start, a client that has waited 2 s for the text
  says that the model is loading instead of that it is transcribing: a loaded model answers in less,
  so a load that ended while the person spoke is never mentioned.
- **The worker decides.** It ignores a warm-up while a model is resident or a job or a dictation runs
  (`EngineRegistry.warm_up`): whatever may not load a model for a dictation that has not come yet is
  refused there. A failed warm-up is a log line; the dictation loads the model itself.
- **An account cannot hold the GPU without dictating.** Warm-ups count against
  `ECLUME_DICTATION_REQUESTS_PER_MINUTE` in a counter of their own, so one never takes the slot of a
  dictation, and an account out of its GPU minutes gets the same 403. A model no dictation used within
  180 s of its warm-up is unloaded (`WARM_HOLD_S`), whatever `ECLUME_MODEL_IDLE_SECONDS` says, and a
  warm-up of a loaded model does not move the idle clock. After a warm-up reached a cold worker, the
  account's next one is not passed on for 15 min (`eclume:dictation:warmed:<user>`) unless a dictation
  was transcribed in between; it still answers `loading`.
- **Restarting is not down.** A worker that ends to be started again (idle recycle, lost GPU device)
  leaves `eclume:gpu:restarting` for 120 s
  ([jobs-transcricao.md](jobs-transcricao.md#gpu-worker-heartbeat)). With nobody subscribed and that
  key present, the server offers the clip again every second, inside the same 120 s; without it the
  503 is immediate. A warm-up that meets the gap leaves its options in
  `eclume:gpu:dictation:warm-up:pending` (120 s) for the new process.
- **A worker that dies with the clip** ends the wait early: every 5 s the server looks for a
  subscriber or the heartbeat, and neither means it is gone. So a crash fails when the heartbeat
  expires (45 s), not at 120 s.

### Time limits

Each limit is longer than the one inside it, so the one that knows what happened answers first.
`server/tests/test_dictation_limits.py` reads the four files and fails when the order breaks.

| Limit | Seconds | Where |
|---|---|---|
| The server's wait for the text, restart included | 120 | `ECLUME_DICTATION_ASR_TIMEOUT_S` |
| The desktop client's request | 150 | `DICTATION_TIMEOUT`, `desktop/crates/sync/src/protocol.rs` |
| The OpenCode host's kill of the binary | 160 | `TIMEOUT_SECONDS`, `desktop/opencode-plugin/lib/dictation.js` |
| The plugin's wait for the binary | 165 | `ANSWER_TIMEOUT_SECONDS`, the same file |

The reverse proxy sets no response timeout. Beside the chain: a claim lives 180 s
(`eclume_engines.rpc.CLAIM_TTL_S`), above the longest wait, or a late listener would answer a clip
twice; and a worker that stops finishes the dictation in flight for up to 120 s. A client's warm-up
gives up at 10 s.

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

- `server/tests/test_dictation_limits.py` pins the order of the time limits across the server, the
  desktop client and the plugin.
- `server/tests/test_dictation.py` runs end to end over the real Redis with a fake GPU worker and the
  real rewrite listener with fake agents; the suite's burst workers (`run_cpu`) leave the listener out.
- `worker-gpu/tests/test_dictation.py` needs ffmpeg; `deploy/test_redis_aof_reload.py` proves the
  production ACL.
