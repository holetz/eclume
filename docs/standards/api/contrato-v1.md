---
type: standard
title: API contract v1
description: The conventions of the eclume API v1 — one account per user, user session and PAT with scopes, a separate admin session for /admin/*, device credential and public descriptor, /mcp outside /api/v1, RFC 9457 errors, cursor pagination, S3 multipart upload with hash dedup, transcript in JSON Schema, the browsable reference generated from the bundle and served by the web at /referencia-api.html — and the rule that v1 only evolves additively, with the redesign's 2.x line as the single exception.
resource: contracts/**, deploy/docker-compose.mock.yml, server/**
tags: [api, contrato, openapi, pat, upload, evolucao]
timestamp: 2026-12-27
audience: both
authority: current
source:
  - holetz/eclume#100
  - holetz/eclume#41
  - holetz/eclume#101
  - holetz/eclume#121
  - holetz/eclume#32
  - holetz/eclume#142
  - holetz/eclume#3
  - holetz/eclume#93
  - holetz/eclume#433
  - holetz/eclume#34
  - holetz/eclume#144
  - holetz/eclume#15
  - holetz/eclume#35
  - holetz/eclume#145
  - holetz/eclume#26
  - holetz/eclume#116
  - holetz/eclume#117
  - holetz/eclume#127
  - holetz/eclume#98
  - holetz/eclume#118
  - holetz/eclume#128
  - quenching:specs/938.md
  - holetz/eclume#99
  - holetz/eclume#119
maintainer: holetz
---

# API contract v1

The contract lives in `contracts/`: `openapi-v1.yaml` and `transcript.schema.json` are the source
of truth, `fixtures/` holds the examples and `openapi-v1.bundled.yaml` is the single-file
derivative that the mock (Prism) and the type generators read. The server **conforms** to the
contract; the contract is never generated from the code. The usage manual (mock, integrations, desktop,
mapping to `transcricao.md`) is in [contracts/README.md](/contracts/README.md).

## Conventions

- **Prefix and formats.** Everything under `/api/v1`, except the MCP server at `/mcp` (Model
  Context Protocol JSON-RPC, outside the OpenAPI; see
  [server-mcp-e-dispositivos.md](../code/server-mcp-e-dispositivos.md)). Dates in RFC 3339 UTC, durations in integer
  milliseconds (`*_ms`), ids in UUID; speakers have an id `S<n>` unique within the transcript.
- **Dates taken (2.42.2).** Every date the API or an MCP tool takes, in a query or a body, must be,
  as an instant in UTC, at least a day away from the first and the last one there is (years 1 and
  9999); a date with no offset is read in the server's time zone. Closer than that it is refused with
  422 (on `/mcp`, a tool error). A cursor is not held to the margin: one the server issued is always
  accepted, and 422 is only for one whose date cannot be turned into UTC.
- **Numbers and text taken (2.42.4).** What Postgres cannot hold is refused with 422 on its field, in a
  body, a query or a path (on `/mcp`, a tool error): a number above the largest its column holds
  (`position` 2147483647; `size_bytes`, `duration_ms` and `at_ms` 9223372036854775807), and a text with
  U+0000 or a lone surrogate. Nothing Postgres stores is refused by this rule, and a text that is never stored as
  sent (a password, a code, the library chat, a dictation) may hold U+0000, but not a
  lone surrogate: it is encoded to be hashed, encrypted or passed on. The limit of its field (`min_length` or
  another) is what refuses it there, so such a field always has one. The rule
  is one type per kind in `input_limits.py` (`StoredText`, `StoredInteger`, `StoredBigInt`; `STORABLE` where the
  type is not a plain text), never a check in a route: a new field of a request names it, and
  `server/tests/test_database_inputs.py` fails on one that does not.
- **An account's e-mail and an upload's media type (2.42.5).** `SignupRequest.email` has at most 254
  characters, the longest address that receives mail, and `accounts.py` holds every other creation of an
  account to it, the admin's included. The login bodies have no limit: an account that already has a longer
  e-mail still signs in. `UploadCreate.content_type` has at most 1024 characters and no control character
  other than tab, because it becomes a header of the storage; text outside ASCII is taken. A deliberate
  exception to "tightening validation": the storage already refused such a media type, and the index of
  the accounts such an e-mail once it was long enough, both with a 500.
- **An upload never loses its audio to what it asks for (2.42.6).** What the database would refuse at
  `complete` is refused at `POST /uploads`, with 422 on the field and before any audio is sent. The one
  field left was `UploadCreate.tags`: a tag has at most 64 characters, as in `RecordingPatch` (one type,
  `RecordingTag` in `input_limits.py`); their number has no limit, because the database has none. An upload
  opened before a limit existed still completes: `complete` validates the stored request against
  `UploadCreate` again and leaves out what it refuses today, the item of a list or the whole field, and a date
  left out gives way to the upload time. A limit added to `UploadCreate` therefore needs no other change. A
  deliberate exception to "tightening validation": such a tag already ended in a 500, after the whole audio.
- **A secret is stored as sent or refused (2.42.7)**, never trimmed or cleaned: whoever sent it would not know
  that another one was kept. `SecretPut.value` that starts or ends with a space or a line break is 422, where the
  server used to remove them, and `AgentProviderPatch.api_key` has at least one character when it is not `null`,
  as `AgentProviderCreate` has. A deliberate exception to "tightening validation"; what is already stored is not
  read again and keeps working.
- **A key is one a request can carry (2.42.10).** `SecretPut.value` and the `api_key` of `AgentProviderCreate` and
  `AgentProviderPatch` have only printable ASCII characters, with no space at either end: 422 on the field, by one type
  (`SecretText` in `input_limits.py`). A deliberate exception to "tightening validation": a provider with another key
  failed at every use. One already stored is refused when it is used, and the failure asks for it to be saved again.
- **An assembled upload is completed, not sent again (2.42.8).** After a `complete` that failed once the object was
  assembled, `GET /uploads/{id}` and the create with the same hash answer `in_progress` with every part in
  `parts_received`, whatever the deadline. It uses no new state or field because the installed clients go on only with
  `in_progress`, send what is missing from `parts_received` and then call `complete`: with nothing missing they only
  complete. The `etag` of those parts is fixed, and `complete` compares none. The same version declares the 409
  `conflict` that `POST /uploads` already gave the loser of two simultaneous creates of one hash. Since 2.42.9 the
  server ends one that no client completed for over an hour: it becomes `completed` or `deduplicated`, two states the
  clients already read, and a late `complete` returns its recording. When the server expires or ends one is in
  [server-nucleo.md](../code/server-nucleo.md) §Upload and audio.
- **A signature or a token is compared as bytes (`security.same_secret`)**, never as text:
  `hmac.compare_digest` raises on a text outside ASCII, and a malformed one gets the same 401 as any
  other wrong one.
- **One account per user.** There is no organization: each account sees and changes only what is
  its own. The account is born at open sign-up (`POST /auth/signup`), with acceptance of the notice
  in force; an account without the current acceptance gets `notice_required: true` in `GET /me`
  and accepts through `POST /me/notice`. Since 2.3.0, that account's **session** gets **403**
  `notice_required` on every user route except `GET /me`, `POST /me/notice` and `/auth/*`; the PAT
  is not blocked (the desktop and the integrations of migrated accounts keep working, and the web is what
  asks for the acceptance).
- **Authentication.** Three schemes.
  - **User session** (`sessionCookie`): cookie `eclume_session` (HttpOnly, Secure,
    SameSite=Lax) with double-submit CSRF (`X-CSRF-Token` = cookie `eclume_csrf`) on mutating
    methods. Since 2.39.0 a session request may add `X-Account-Id` (the account the page was loaded
    for): a value that is not the session's account is 403 `account_mismatch`, before any effect;
    absent means no check, and a PAT never reads it. It is documented once, on the scheme.
  - **PAT** (`pat`) in `Authorization: Bearer eclp_<segredo>`, stored only as a hash and shown
    once. `Token.kind` tells the **personal** PAT (`personal`, created at `POST /tokens`) from the
    **device credential** (`device`, with `platform`), which is only born from
    `POST /devices/login` (e-mail and password) or `POST /devices/pair` (pairing code) and
    answers like any PAT; `GET /tokens?kind=` separates the two lists.
  - **Admin session** (`adminSessionCookie`): an admin account separate from user accounts,
    opened by `POST /admin/auth/login`. Cookie `eclume_admin_session` (HttpOnly, Secure,
    SameSite=Strict, `Path=/api/v1/admin`) and CSRF by `X-CSRF-Token` = cookie `eclume_admin_csrf`.
- **The admin boundary.** `/api/v1/admin/*` (except the login) declares only `adminSessionCookie`:
  a user session, a PAT or nothing there give **401** `unauthorized`. The admin session is ignored
  on any other route. The admin sees only the platform (settings, secrets, agents, accounts,
  health); no admin route returns user content. Since 2.15.0, `AdminUser` carries the account's
  usage (`usage`) and the quota override (`quotas`, only the overridden fields, or `null`),
  `PATCH /admin/users/{id}` accepts `quotas` (replaces the whole override; `null` returns to the
  default) with `active` optional, and `DELETE /admin/users/{id}` (204; nonexistent, 404) deletes
  the account like `POST /me/delete`, without the password, and frees the e-mail. Since 2.18.0,
  `POST /admin/users/{id}/password-reset` (201 `PasswordResetLink`; deactivated account, **409**
  `conflict`) generates the account's password reset link; the admin never sees nor sets the
  password.
- **PAT scopes:** `recordings:read`, `recordings:write`, `recordings:delete` (2.3.0, recording
  deletion), `transcripts:read`,
  `transcripts:write`, `people:read`, `people:write`, `summaries:read`, `summaries:write`. None
  implies another; the operation lists in the `pat: [...]` requirement every one it demands. When
  one of several is enough, the operation declares one `pat` requirement per scope and the route
  uses `requires_any` (since 2.4.0, `GET /agenda-types` accepts `summaries:read` or
  `recordings:read`, so the device credential can pick the type on stop). The device credential
  has `recordings:read`, `recordings:write`, `summaries:read` (2.6.0) and `transcripts:read`
  (2.8.0, the desktop's synced folder). A session has all of the user's permissions.
- **Agent (2.23.0, `agent`):** `GET`/`POST /agent/sessions` (the conversations, by cursor, from
  the latest activity backwards; create, with an optional title), `GET`/`PATCH`/`DELETE
  /agent/sessions/{session_id}` (the conversation with its messages and the unsent attachments;
  rename; delete), `POST /agent/sessions/{session_id}/files` (multipart, 201; .txt, .md, .csv, .pdf
  and .docx up to 10 MB, 415 `unsupported_media_type` otherwise, 409 `too_many_files` above 20 per
  conversation), `DELETE .../files/{file_id}` (only an unsent attachment; a sent one is 409), `POST
  .../messages` (202 with `question` and `answer`; 409 with another answer open in the
  conversation, 429 with two in the account, the agent's 24 h quota), `GET
  .../messages/{message_id}` (poll until `done` or `failed`, with `agent_expired` after 15 minutes
  open) and `GET /agent/files/{file_id}/content` (the file as an attachment). All with
  `summaries:read`, like the chat over the base; the `transcripts:read` scope applies to the tools.
  Another account is 404. Additive: `/base-chat` stays the same and becomes `deprecated`.
- **Agent skills and actions (2.24.0, `agent`):** `GET /agent/tools` (the tool catalog, with the
  nature `read`, `produce` or `action`), `GET`/`POST /agent/skills` and
  `GET`/`PATCH`/`DELETE /agent/skills/{skill_id}` (the skills: name `/nome` unique in the account,
  409 `skill_exists`; up to 50; a null `allowed_tools` allows all), all with `summaries:read`.
  `AgentMessageCreate.skill` (or `/nome` at the start of the message) picks the skill (422 if
  nonexistent or switched off) and `AgentMessage` gains `skill` and `actions` (the answer's
  proposals). `GET /agent/actions` (the audit, by cursor), `GET /agent/actions/{action_id}`, `POST
  .../confirm` (202, idempotent; requires `summaries:write` for `regenerate_summaries` or
  `recordings:write` for the others; 409 `action_expired` or `action_cancelled`) and `POST
  .../cancel` (only from `proposed`; 409 `action_not_proposed`). Additive: nothing changes for
  those who do not use it.
- **Speakers on retranscription (2.25.0, `recordings`):** `RetranscribeRequest` gains
  `min_speakers` and `max_speakers` (integers from 1 to 30, optional; 422 if the minimum exceeds the
  maximum). The pair applies only to the requested revision and overrides the admin's limits.
  Without a request, the voice note (`kind: note`) is transcribed with 1 speaker. Additive: those
  who do not send the fields see no change in meetings.
  **Ceiling of 30 (2.26.0):** the same `maximum` applies to `min_speakers`/`max_speakers` of the
  admin's `diarization` block; above it, or with a boolean instead of the number, the answer is
  422. The ceiling is the product's (institutional meetings) and sits below diarization's `uint8`,
  which overflowed at 256 after spending the GPU. A deliberate exception to "tightening
  validation": the field was hours old and every value above the ceiling already ended in
  `DIARIZATION_FAILED`.
- **Bounded person name (2.27.0, `people`):** `PersonCreate.name` and `PersonPatch.name` gain
  `maxLength: 200`; above that the answer is 422. The vocabulary sent to the ASR has 400 characters
  in total, and a single name cannot consume half of it. Names already stored above the ceiling
  stay readable and editable: only new writes are bounded. A deliberate exception to "tightening
  validation": a name of more than 200 characters is not a name, and the server now skips, instead
  of stopping at, the name that does not fit in the vocabulary.
- **Size ceilings on writes (2.28.0, `input-limits`):** fields that only had the request body's
  limit gain a ceiling, and above it the answer is 422: `SegmentPatch.text` (20000 characters);
  `PersonCreate`/`PersonPatch` `notes` (4000) and `email` (254); `CollectionCreate`/
  `CollectionPatch` `name` (200) and `description` (2000); `RecordingPatch` `tags` (50 items of up
  to 64), `collection_ids` (100) and `metadata` (50 entries, keys of up to 64 and values of up to
  1000); `AgentSkillCreate`/`AgentSkillPatch` `allowed_tools` (100 items of up to 64). Values
  already stored above the ceiling stay readable, and a PATCH that does not send the field is not
  affected: only new writes are bounded. A deliberate exception to "tightening validation", field
  by field, as in 2.27.0: a value above the ceiling was never legitimate and today only inflates
  listings, summaries, search, embeddings and the Agent's prompts. Minor.
- **Audio retention (2.29.0, `audio-retention`):** `GET`/`PATCH /me/audio-retention` (read with
  `recordings:read`, write by session only) carry `{days, max_days, effective_days}`: `days` is the
  account's choice in days (1 to 3650, `null` is off, the default), `max_days` is the admin's
  ceiling and `effective_days` is `days` capped by it. `AdminSettings` and `AdminSettingsPatch` gain
  the `retention` block with `audio_max_days` (`null` is no ceiling; it never deletes anything for
  an account that left retention off). `Recording` gains `audio_deleted_at` (date-time or `null`,
  always sent, not in `required`). A recording whose audio was deleted answers 410
  `audio_deleted` on `GET /recordings/{id}/audio` and on the signed media URL, and 409
  `audio_deleted` on every route that starts a new revision (retranscribe, retry). Transcript,
  summary and chat stay. All additive. Minor.
- **Anonymized examples (2.27.1, `fixtures`):** the e-mails, names and the `device_name` example
  of the fixtures and of the contract become neutral, with no real person or organization. Only
  examples and descriptions change: no schema, route or validation. Patch, with no effect for
  clients.
- **English descriptions (2.29.1, `contracts`):** the `description`, `summary` and `title` texts
  of `openapi-v1.yaml` and the `description` texts of `transcript.schema.json` are translated to
  English. Wire names (paths, fields, enum and `code` values, scopes, tags, components and example
  keys) stay as they were. Only descriptions change: no schema, route or validation. Patch, with no
  effect for clients.
- **Account locale and coded errors (2.30.0, `i18n`):** `GET`/`PATCH /me/locale` (read with any
  valid credential, write by session only) carry `{locale, effective, default, supported}`: `locale`
  is the account's choice (`en`, `pt-BR` or `null`), `effective` is the locale in force (the
  account's, else `Accept-Language`, else `default`), `default` is `en`. `User` and `AdminUser`
  gain `locale` (always sent, not in `required`). The new `ProblemCode` schema enumerates every
  problem `code` the server raises; `Problem.code` stays `type: string`, so clients keep tolerating
  an unknown code. `title` and `detail` become English and are informative only: clients localize
  by `code` ([i18n.md](../code/i18n.md)). Summaries and agent answers are generated in the owner's
  locale. All additive. Minor.
- **Split a recording (2.31.0, `recording-split`):** `POST /recordings/{id}/split`
  (`{at_ms, discard_after}`, `recordings:write` and `recordings:delete`) answers 202 with a
  `RecordingSplit`, polled at `GET /recording-splits/{split_id}` (`recordings:read`) until `done`
  (with the new `recording_ids`, two or one with `discard_after`) or `failed` (with `error.code`
  `audio_cut_failed`, `recording_changed`, `recording_gone` or `storage_failed`, an open set).
  The split outlives the original recording, which is deleted only when the parts exist; another
  account's split is 404. Limits: 409 `recording_busy` while a transcription job is open, 409
  `audio_deleted`, 422 `validation_failed` on `at_ms` with less than 30 s on either side or an
  unknown duration. The same `at_ms` and `discard_after` while a split of the recording is open
  answers it with 200; another point is 409 `split_in_progress`. `ProblemCode` gains
  `recording_busy` and `split_in_progress`. All additive. Minor.
- **Dictation (2.32.0, `dictation`):** `POST /dictation/transcriptions` (raw `audio/*` body, answered
  in the same request), `GET`/`POST /dictation/templates`, `PATCH`/`DELETE
  /dictation/templates/{template_id}` and `POST /dictation/rewrite`, with the scopes
  `recordings:read` and `recordings:write`. `AgentPurpose` and `DataPurpose` gain `dictation`,
  `ProblemCode` gains `audio_too_long`, `dictation_unavailable`, `rewrite_unavailable`,
  `rewrite_failed` and `shortcut_taken`, and `Problem.quota` gains `gpu_minutes_24h`
  ([dictation.md](dictation.md)). All additive. Minor.
- **Meeting names (2.42.0, `meeting-tracks`):** `MeetingTrackList` gains `title_from_meeting` and
  `names`, `Speaker` gains `from_meeting`, `ProblemCode` gains `suggestion_gone`, and
  `POST /recordings/{recording_id}/meeting-names/accept` and `/refuse` decide a suggested name
  (§Meeting track). All additive. Minor.
- **Meeting track (2.41.0, `meeting-tracks`):** what the call page knows (platform `teams` or
  `meet`, title, start, end and caption turns), for a browser extension or any other client. The
  endpoints, limits, authentication and resend rules are in §Meeting track below. `ProblemCode`
  gains `track_closed`, `parts_missing` and `track_limit`. All additive. Minor.
- **Dictation warm-up (2.40.0, `dictation`):** `POST /dictation/warm-up` (no body, 202 with
  `DictationWarmUp`, scope `recordings:write`) loads the model when a recording starts
  ([dictation.md](dictation.md) §The model that is not loaded), and `POST /dictation/transcriptions`
  takes up to 10 MiB and 300 s (4 MiB and 120 s before). Additive. Minor.
- **Split a segment (2.37.0, `transcripts`):** `POST /transcripts/{id}/segments/{segment_id}/split`
  (`splitSegment`, `transcripts:write`) takes a `SegmentSplit` (`base_revision`, the `revision` the
  client read; `at_word`, the index in the segment's `words` of the second part's first word; and
  the optional `first_speaker_id` and `second_speaker_id`, absent keeps the segment's speaker) and
  answers 200 with the whole `Transcript` without `words`, like `mergeSpeakers`. The first part keeps
  the segment's `id`, and the second takes the next free `<id>-<k>`. Another account's transcript
  or an unknown segment is 404; a `base_revision` that is no longer current is 409
  `transcript_changed`, the first write of a transcript under the optimistic-concurrency convention;
  422 when `at_word` is outside `1..len(words) - 1`, when the segment has no `words` (a corrected
  text discards them) or a side has no timed word, and on an unknown speaker. Nothing is written on
  any refusal. `ProblemCode` gains `transcript_changed`; `transcript.schema.json` does not change.
  All additive. Minor.
- **Decoding defaults (2.38.1, `admin`):** the `AsrSettings.decoding` and
  `AsrSettings.people_hotwords` descriptions name `sequential` and `off` as the platform defaults
  (holetz/eclume#493, set by migration 046); `batched` and `auto` stay valid values. Only
  descriptions change: no enum, schema, route or validation. Patch, with no effect for clients.
- **Chat over the base (2.7.0, `base-chat`):** `POST /base-chat` (202, with the question and up to
  10 history messages, which the client keeps) and `GET /base-chat/{chat_id}` (poll until `done` or
  `failed`), both with `summaries:read`. The state lives 1 h in Redis; another account's is 404;
  the account has at most 2 open questions (429 `rate_limited`). The answer carries `sources`, only
  the recordings the agent consulted. It is additive: no existing route changed. Since 2.14.0, the
  scope applies to the agent's **tools**, not to the route: a PAT without `transcripts:read` asks
  normally, but the agent only searches and reads summaries (without `search_transcripts` or
  `read_transcript`); a session and a device credential read both sources. Requiring
  `transcripts:read` on the route would be an extra scope on an existing route.
- **Public routes** (no credential): `GET /health` (static, sign of life), `GET /health/ready`
  (readiness since 2.13.0: 200 or 503 with only the name and `ok`/`down` of Postgres, Redis and
  storage), `GET /server` (descriptor: name, address,
  MCP address, root CA fingerprint and versions; since 2.21.0, `ca_next_sha256`, the fingerprint
  of the next root during rotation, optional and `null` outside it), `GET /privacy` (since 2.19.0:
  where each piece of data goes, `PrivacyInfo` with one `DataDestination` per purpose —
  transcription and the agent ones — in `server`, `local_network`, `external` or `disabled`, and
  who processes it only when it leaves; never the address, model, key or provider name; separate
  from `/server` because it changes at runtime and sign-up needs it before the acceptance), login
  and sign-up, admin login, `POST /devices/login` and `POST /devices/pair`. Those that check a
  credential (login, sign-up, admin login, `/devices/*` and, since 2.18.0, the two password reset
  routes, which add to the same key) have an attempt limit per IP and route: exceeded, **429**
  `rate_limited` with `Retry-After`. Since 2.14.0, the password logins (browser, device and admin,
  the latter with its own counters) also count the account's **failures**: per (account, IP) pair,
  10 in 15 min, and an account ceiling, 100 in 1 h, which does not block an IP that signed into it
  successfully in the last 30 days; success resets the pair. That way the attempts of an arbitrary
  IP do not lock the account's owner out. An invalid, expired or used pairing code is **401**
  `invalid_pairing_code`.
- **Password change** (`POST /me/password`): since 2.14.0, optional `revoke_tokens`; `true`
  revokes, besides the other sessions, the account's device credentials and PATs. Absent means
  `false`, the previous behaviour (the tokens remain). The web sends `true` by default.
- **Password reset by link** (since 2.18.0): the link `<url pública>/redefinir-senha#<segredo>`
  carries the secret in the fragment, which the page sends in the body of
  `POST /auth/password-reset/check` (200 `PasswordResetInfo`, the e-mail and the validity, without
  consuming it) and of `POST /auth/password-reset` (204; changes the password, consumes the link
  and ends every session of the account, without opening another; devices and PATs stay valid).
  Both are public (`security: []`). A nonexistent, expired or used link, or one of a deactivated
  account, is always **401** `invalid_reset_link`, the same answer so it does not serve as an
  oracle; a short password is **422** `validation_failed` without consuming the link.
- **User session only:** PAT management, the pairing code, the notice acceptance and the voice
  routes (tag `voice`: voiceprint, suggestion refusal and automatic assignment
  `/me/voice-assignment`, since 2.9.0; since 2.19.0 it carries `keep_samples`, `sample_count` and
  `voiceprint_people`, and `keep_samples: false` on the `PATCH` immediately deletes the account's
  samples, vectors and pending suggestions). A leaked PAT does not create another PAT and does not
  read nor delete biometric data. A PAT on one of these routes is **403** `session_required` since
  1.4.0 (before, 401): the credential is valid, it is just not the one accepted there. Without a
  credential, or a session without the CSRF, it stays 401.
- **Transcription language** (since 2.20.0): `GET /me/transcription` (session or PAT with
  `recordings:read`) returns the account's preferred language (`null` is the server default) and
  `platform_default`; the `PATCH` by session only. `language` on upload, on the recording's
  `PATCH` and on retranscribe accepts `auto` (an input loosening, additive); the resolution order
  is in [jobs-transcricao.md](jobs-transcricao.md).
- **Required speaker naming** (since 2.22.0): `GET /me/speaker-naming` (session or PAT with
  `recordings:read`) returns `required` and `waiting_count`; the `PATCH` by session only.
  `Recording.pipeline` went from six to seven steps (`speakers`, between transcription and type),
  with the new state `waiting` and the reasons `unnamed_speakers`, `continued_by_user` and
  `naming_not_required`: a new enum value and new item in a response, which clients already
  tolerate. `Recording.awaiting` (`speakers` or `null`), the filter
  `GET /recordings?awaiting=speakers` and `POST /recordings/{id}/continue` (`recordings:write`;
  409 outside the wait) complete it. Rules in
  [processamento-automatico.md](../code/processamento-automatico.md#speaker-naming).
- **Job failure** (`Job.error`): `code`, `message` and, since 1.4.0, `retryable` — a transient
  failure (lost worker, vanished or stalled job, lack of VRAM), which retranscribing or
  `POST /api/v1/admin/jobs/{job_id}/retry` tends to resolve.
- **Errors** in `application/problem+json` (RFC 9457) with the stable field `code`; the client
  decides by `code`, never by `title`. 404 does not distinguish "does not exist" from "is not
  visible". Since 2.14.0, any operation may answer **500** `internal_error` (the detail and the
  traceback stay only in the log, with the `X-Request-ID`).
- **Per-account quotas** (2.15.0): total storage, size per file, open uploads, audio minutes and
  agent requests in 24 h (rolling window); the effective quota is the account's override over the
  platform default, `null` is no limit. `GET /me/usage` (any credential, no scope) returns
  `{usage, quotas}`. Exceeded, **403** `quota_exceeded` with `quota`, `limit` and `used` — on a new
  `POST /uploads` (storage, size, open; deduplicating and resuming do not count) and on agent
  requests (generate summary, summary chat, base chat, previews). Audio minutes never refuse: the
  recording waits in the queue until the window opens. The account has at most 3 summaries queued
  or running; beyond that, **429** `rate_limited`.
- **Queue wait** (2.16.0): while the job is `queued`, `Job.queue` (`JobQueue`) says why the
  recording is waiting — `reason` in `processor_queue` (already in the processor's queue, with
  `ahead`, the jobs that start before, counting the running one), `account_turn` (held by the fair
  queue, with `account_ahead`, the account's own recordings before it) or `quota_window` (24 h
  minutes exhausted, with `resumes_at`) — and `processor` (`online`, `offline_since`).
  `estimated_start_at` is a forecast from the real duration of the latest transcriptions, `null`
  with no history or with the processor down, and every client labels it as an estimate. Outside
  `queued`, `queue` is `null`. Since 2.42.1 it is also `null` in `queued` while the server cannot read
  the queue (Redis does not answer): the reason is unknown and the job may already be running, so the
  web shows a plain wait and the apps no sentence. Patch: only descriptions change in the contract,
  whose schema already admitted `null`. Only counts and times: nothing of another account. `reason`
  is an open enum.
- **Body ceiling** (2.14.0): **413** `payload_too_large` on any operation with a body, with
  `limit` (bytes), refused by `Content-Length` before reading or counted as it arrives when the
  header is missing. Ceilings: 64 KiB on the public credential routes (`/auth/*`, `/admin/auth/*`,
  `/devices/*`), the part's bytes on the part `PUT`, 10 MiB on the dictation clip
  (`/dictation/transcriptions`, 4 MiB before 2.40.0) and 1 MiB on the rest of the API and on `/mcp`.
  The edge Caddy refuses above 9 MiB, and above 11 MiB on the dictation clip (without problem+json,
  because it only fires above the app's ceiling).
- **Pagination** by opaque cursor: `?cursor=&limit=` (1–200), response `{items, next_cursor}`,
  `next_cursor: null` on the last page. Incremental listing by `?since=` compares
  `updated_at >= since` (inclusive) and the client deduplicates by `id` + `revision`. Since 2.8.0, a
  summary that finishes or is edited also moves the `updated_at` of the recording and of the
  transcript, so `?since=` notices a new or redone summary. Since 2.17.0, the `summary` step that
  ends `failed` or `skipped` moves the `updated_at` **of the recording only** (the transcript's only
  moves with a new summary, so as not to wake a transcript importer), and the `?since=` of
  `GET /recordings` is how the desktop and the web read the end-of-processing notice
  (holetz/eclume#118). A cursor is valid
  only for the ordering (`sort`) that produced it. One the server did not issue is refused with 422 on
  `cursor` (on `/mcp`, a tool error) when it cannot be read or holds a number beyond its column or a text
  Postgres cannot store; the check is where the cursor is decoded (`pagination.py`), never in a route.
  One the server issued is always accepted (2.42.3).
- **Repeatable filters.** A listing filter declared as an array (`?tag=a&tag=b`) combines the
  repeated values with OR, and different filters combine with AND: `?tag=a&tag=b&kind=note` is a
  note with tag `a` or `b`. A time range is `from` (inclusive) and `to` (exclusive) over
  `recorded_at`, as in search.
- **Export** by `GET /recordings/{id}/export?format=`: `txt` (`text/plain`, a header and one
  line `[HH:MM:SS] Nome: texto` per segment), `srt` (`application/x-subrip`, one subtitle per
  segment), `md` (`text/markdown`, title, date and the current summary; without a summary, 409
  `summary_missing`) and `docx` (Word, with the summary and the transcript). The file name comes in
  `Content-Disposition`, as a slug of the title. `GET /transcripts/{id}/export?format=md` stays as
  the transcript export with frontmatter, which integrations read.
- **Optimistic concurrency.** A write over a state the client read carries the version read
  (`base_version` in the summary edit); if the state changed, the answer is 409 with its own `code`
  (`summary_changed`) and nothing is overwritten.
- **Upload**, resumable in parts (S3 multipart orchestrated by the API): `POST /uploads` with the
  file's `sha256` → parts by `PUT` to opaque URLs that expire → `POST /uploads/{id}/complete`.
  The same hash as one of the user's recordings answers 200 `deduplicated` without transferring
  anything. Resuming is `GET /uploads/{id}` plus `POST /uploads/{id}/part-urls`. Since 2.14.0, a
  `complete` while another one of the same upload is in progress answers **409**
  `upload_completing` with `Retry-After`: it is transient, the client tries again (the desktop on
  the next cycle; the web, on resending, falls into hash deduplication). The browser uploads the
  already converted audio
  ([formato-audio-upload.md](../code/formato-audio-upload.md)): `audio/ogg; codecs=opus` and the
  `sha256` in lowercase hex that the conversion library returns.
- **Audio origin** (`source`): `desktop` and `mobile` are the recording apps, `upload` is the web
  import and `api` is the PAT. Without `recorded_at_source`, an upload with `recorded_at` coming from
  `desktop` or `mobile` gets `capture` (the clock of the app that recorded); from another origin,
  `user`; without `recorded_at`, `upload`.
- **Transcript** in the schema of `contracts/transcript.schema.json`: segments
  `{id, speaker_id, start_ms, end_ms, text}` (words only with `?include=words`), speakers
  `{id, label, person, suggestions}`, the audio's `content_hash` and `revision`, which goes up with
  each edit. A voice suggestion is never identity until someone confirms it: accepting is the
  speaker's `PATCH` with `person_id`, refusing is the `DELETE` of the suggestion
  ([identificacao-por-voz.md](../code/identificacao-por-voz.md)).

## Meeting track

A track is named by the client with a UUID, unique within the account. Three calls send it, in
this order:

| Call | Body | Answer |
|---|---|---|
| `PUT /meeting-tracks/{track_id}` | `platform`, `title` (or `null`), `started_at` | 201 opened, 200 already there |
| `PUT /meeting-tracks/{track_id}/parts/{n}` | `turns[]`: `name`, `start_ms`, `end_ms`, `text` (offsets from `started_at`) | 200 |
| `POST /meeting-tracks/{track_id}/complete` | `ended_at`, `parts` (how many were sent) | 200, `state: closed` |

`GET /meeting-tracks/{track_id}` says which parts arrived and what was done with the track,
`DELETE /meeting-tracks/{track_id}` removes it (what it filled stays), and
`GET /recordings/{recording_id}/meeting-tracks` lists the tracks matched to a recording.

- **Authentication.** A user session (with the CSRF header on `PUT`, `POST` and `DELETE`) or a
  token: `recordings:write` to send and delete, `recordings:read` to read. A device credential has
  both. Another account's track is 404.
- **Suggested names (2.42.0).** `names` lists, for the current transcript, the names still open on
  speakers nobody named, with the people of each name now. `accept` (`speaker_id`, `name`,
  `person_id` when `people` is not empty) links or names the speaker and is an edit of who speaks;
  `refuse` (`speaker_id`, `name`) keeps the meeting from suggesting or linking that name in the recording
  again, for any speaker; voice identification is not affected. Both are a user session only and answer
  with the list as it is now. A resend answers 200: a refusal because the name is already refused, an
  accept because the speaker already has what it asks. Otherwise, a suggestion that is not open in the
  current transcript answers 409 `suggestion_gone` and changes nothing. Nothing is open while the
  recording is being transcribed; afterwards the names suggested again (one accepted with no person, for
  example) can be accepted again. Unlinking a speaker the meeting named refuses that name too.
- **Limits.** Parts are numbered 1 to 200; 1,000 turns a part and 20,000 a track; `name` up to
  200 characters, `text` up to 2,000, `title` up to 300; offsets and the call's length up to 24
  hours; 1 MiB a request (413, so a client sizes its parts by bytes too). At most 100 tracks with
  no recording per account (409 `track_limit`, also for the 20,000 turns). Field limits are 422.
- **Resend.** Every call may be repeated after a lost answer. While the track is open, `PUT`
  replaces its platform, title and start, and a part `PUT` replaces that part. Once closed, the
  same content answers 200 and different content 409 `track_closed`. Two first `PUT`s of one track
  at once open one track: one answers 201, the other is its resend. If the first is deleted
  before the other answers, the other opens the track again (201). `complete` with a part
  missing is 409 `parts_missing`; `parts: 0` closes a track that has a title and limits and no
  captions. A client that finds no captions says so to the user instead of dropping the track.
- **After closing.** The server matches the track to the account's recording of the same period,
  whichever arrives first, and fills what the person did not write: the title, the speaker names
  and the split point (`server-nucleo.md` §Meeting tracks). The match is made again when a recording near
  the call changes its date or is deleted. A track with no recording is deleted 7
  days after its last change; a matched one, with its recording or account.

## Browsable reference

- **Every server serves the reference of the contract it implements** at `/referencia-api.html`:
  the web's `npm run build` runs `web/scripts/referencia-api.mjs` after `vite build`, which
  generates with Redoc (`@redocly/cli build-docs`, telemetry off, template
  `web/scripts/referencia-api.hbs`) an HTML from `contracts/openapi-v1.bundled.yaml`. The bundle
  enters the web image's context ([monorepo.md](../code/monorepo.md)), and the web's Caddy serves
  the file like any other in `dist`.
- **Nothing from outside the origin.** The template loads no external fonts (system fonts, DS
  colors); the Redoc script that `build-docs` points at the CDN becomes the local copy of the
  `redoc` package (exact version in `package.json`, checked by the `integrity` that `build-docs`
  writes), and the page state moves from the inline `<script>` to `dist/referencia-api/estado.js`.
  The build fails if the HTML still loads a resource from another origin (`src`, `srcset`,
  `<link href>`, `url()`, `@import`); navigation links in the examples do not count. The CSP of
  that path is the web's with `style-src 'unsafe-inline'`, because Redoc injects the CSS in
  `<style>` ([frontend-web.md](../code/frontend-web.md)).
- **The server does not serve `/docs` nor `/redoc`** (`docs_url=None`, `redoc_url=None` in
  `create_app`). The schema FastAPI derives from the routes is not the contract (it diverges in
  examples, descriptions, scopes and `/mcp`), and its UIs fetch JS and fonts from a CDN. The
  reference is always the bundle's, at the version the server runs.
- **What leads to the reference:** the Access tokens screen, the help article `create-token`, the
  guide [integrar-com-a-api.md](../../how-to/integrar-com-a-api.md) and `contracts/README.md`.

## Evolution: v1 only grows

- **Allowed:** a new route; a new optional request field or parameter; a new response field; a new
  enum value in a response; a new error `code`; a new export format.
- **Forbidden:** removing or renaming; changing a type or meaning; making required what was
  optional; tightening existing input validation; requiring an extra scope or role on an existing
  route; changing the success status.
- **Clients tolerate the unknown:** they ignore new properties and new enum values in responses.
  That is why no response schema closes `additionalProperties`.
- **Every change** bumps `info.version` (and `schema_version` if it touches the transcript),
  updates the fixtures, regenerates the bundle and passes `uv run pytest contracts/tests`, which CI
  runs in the `contracts` job together with the mock smoke test.
- **`info.version` has a second copy in the server.** `CONTRACT_VERSION` in
  `server/src/eclume_server/contract.py` must equal the contract's `info.version` in the same
  change; `server/tests/test_auth.py` and `server/tests/test_server_info.py` read it and go red on a
  bump that leaves it behind.
- **Its own line.** `info.version` does not follow the product version nor the apps' versions
  ([versionamento.md](../code/versionamento.md)): each entry of the product's `CHANGELOG.md` cites
  the contract version it carries, and the versions of the compatible apps.
- **A break** becomes `/api/v2` in its own `openapi-v2.yaml`; v1 stays served during the
  transition, announcing the end with `Deprecation` and `Sunset`.
- **An obsolete field within v1 is an annotation, not a removal.** The property gains
  `deprecated: true` (OpenAPI 3.1 and JSON Schema 2020-12) and a description that says what it is
  worth today and where it leaves; it stays in `required` and filled, and the minor goes up as in
  every change. `contracts/tests` pins the list (`DEPRECATED_V1`) and fails if an obsolete field
  leaves `required` or loses the mark. Clients do not read an obsolete field in new code (the web's
  `schema.gen.ts` marks them `@deprecated`).
- **What `/api/v2` removes** (obsolete since 2.11.0 and transcript schema 1.2,
  holetz/eclume#100): `Recording.owner`, `TranscriptSummary.owner`, `Transcript.owner`,
  `VoiceSample.created_by`, `Summary.created_by` and `SummaryChatMessage.created_by` — leftovers of
  the model with an organization; with each account isolated, they are always the user themself.
  The chat over the base (`/base-chat`, obsolete since 2.23.0), which the Agent replaces, also
  leaves.
- **The redesign exception: the 2.x line under `/api/v1`.** The end of the organization (2.0.0,
  holetz/eclume#32) removed groups, sharing, invitations, per-person voice consent and the voice
  audit, and took `organization`, `groups`, `role`, `visibility` and `scope` out of the responses.
  The following redesign specs (holetz/eclume#33 to #41) still break routes that only this
  repository's own web uses (2.1.0 removes the summary templates and the summary block of the
  settings; 2.2.0 makes `agenda_type`, `provider` and `model` of `Summary` nullable, which gains
  hand-edited versions, and replaces the filters of `GET /recordings` with repeatable lists,
  compatible with a single value; 2.3.0 requires `recordings:delete` on `DELETE /recordings/{id}`,
  with the migration granting the scope to every token that had `recordings:write`, and blocks the
  session without the notice acceptance). The clients outside the repository (the desktop and
  integrations) only use uploads, recordings, transcripts and `/me`, which stay compatible; keeping the
  old v1 in parallel would require two RLS setups. That is why the 2.x line evolves under the same
  prefix until the redesign ends, and the contract tests require 2.x. After it, 2.x freezes, and
  the **next** break goes to `/api/v2`, with no other exception.

## Why

The contract exists before the backend so that the server, the frontend, the desktop and the
integrations develop in parallel against the same mock. That only works if nobody has to track
contract changes: hence the additive rule and the mandatory client tolerance. The upload is S3
multipart and not tus because MinIO already speaks the protocol, the API stays out of the bytes'
path and the Rust client and the browser only need HTTP `PUT`.
