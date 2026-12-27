---
type: standard
title: Server core — persistence, isolation, authentication, upload, people and search
description: How the eclume_server package stores and isolates data (SQL migrations by the migrator, the application connecting as eclume_server without superuser, a credential of its own per service in Redis and MinIO, per-owner RLS under the eclume_app role, platform tables outside RLS), authenticates (user session with CSRF and notice acceptance, personal or device PAT with scopes, attempt limit, separate admin session), receives uploads (part URL signed by the API itself, dedup and resume by hash, kind, date origin and markers), serves the library (time range and repeatable filters), organizes (people, collections and transcript editing, all of the owner), deletes in cascade, searches (eclume_pt full-text under RLS), runs lean (single worker with the default and agents queues in the same loop, light probe, lazy imports, pool and PAT with no write on every request) and is tested (real services, conformance with the bundled OpenAPI).
resource: server/**, engines/src/eclume_engines/logs.py, deploy/server.Dockerfile, deploy/docker-compose.test.yml, deploy/docker-compose.prod.yml
tags: [code, server, postgres, rls, auth, upload, pessoas, busca, admin, testes]
timestamp: 2026-12-27
audience: both
authority: current
source:
  - holetz/eclume#100
  - holetz/eclume#150
  - quenching:specs/910.md
  - quenching:specs/911.md
  - holetz/eclume#12
  - holetz/eclume#32
  - holetz/eclume#92
  - quenching:specs/922.md
  - quenching:specs/932.md
  - holetz/eclume#93
  - quenching:specs/903.md
  - quenching:specs/923.md
  - holetz/eclume#34
  - holetz/eclume#94
  - quenching:specs/914.md
  - holetz/eclume#5
  - holetz/eclume#15
  - holetz/eclume#35
  - holetz/eclume#805
  - holetz/eclume#26
  - holetz/eclume#86
  - holetz/eclume#37
  - holetz/eclume#97
  - quenching:specs/927.md
  - holetz/eclume#98
  - quenching:specs/938.md
  - holetz/eclume#99
  - holetz/eclume#119
  - quenching:specs/909.md
maintainer: holetz
---

# Server core — persistence, isolation, authentication, upload, people and search

The `eclume_server` package (`server/`) implements [contract v1](../api/contrato-v1.md) with
FastAPI, SQLAlchemy 2 async (asyncpg), arq/Redis and boto3 against MinIO. Queries are explicit SQL
Core: isolation lives in the database policies, and the SQL that exercises them has to be
readable. The agreement with the GPU worker is in [jobs-transcricao.md](../api/jobs-transcricao.md);
summaries and agent providers, in [server-agentes.md](server-agentes.md); agenda types, fields and
processing steps, in [processamento-automatico.md](processamento-automatico.md); the admin
panel (admin account, settings, secrets, users and health), in [server-admin.md](server-admin.md).

## Configuration

Everything by environment (`eclume_server/config.py`):

| Variable | Default (dev) | What for |
|---|---|---|
| `ECLUME_DATABASE_URL` | `postgresql+asyncpg://eclume:eclume@127.0.0.1:5432/eclume` | connection role: `eclume_server` in production, the migrator (superuser) only in `migrate`; in dev, the superuser serves both |
| `ECLUME_RUNTIME_DB_PASSWORD` | — | when set, `eclume-server migrate` turns on the `LOGIN` of `eclume_server` with this password |
| `ECLUME_JOB_GRACE_SECONDS`, `ECLUME_JOB_STALL_SECONDS` | `120`, `1800` | dead-job detection ([jobs-transcricao.md](../api/jobs-transcricao.md#dead-job)) |
| `ECLUME_REDIS_URL` | `redis://127.0.0.1:6379/0` | arq queues and progress |
| `ECLUME_S3_ENDPOINT`, `_ACCESS_KEY`, `_SECRET_KEY`, `_BUCKET`, `_REGION` | MinIO of the dev compose | audio and artifacts |
| `ECLUME_SECRET_KEY` | insecure, dev | signs the part and audio URLs |
| `ECLUME_PUBLIC_URL` | the request's | absolute base of the URLs returned to the client |
| `ECLUME_COOKIE_SECURE` | `true` | `false` only in dev over plain HTTP |
| `ECLUME_SESSION_TTL_DAYS`, `ECLUME_ADMIN_SESSION_TTL_HOURS` | `14`, `12` | lifetime of the user session and of the admin session |
| `ECLUME_CREDENTIAL_ATTEMPTS_PER_MINUTE` | `10` | attempts per IP and route on the credential routes ([Authentication](#authentication)) |
| `ECLUME_LOGIN_FAILURES_PER_PAIR`, `ECLUME_LOGIN_FAILURES_PER_ACCOUNT` | `10`, `100` | login failures per (account, IP) pair in 15 min and per account in 1 h ([Authentication](#authentication)) |
| `ECLUME_UPLOAD_PART_SIZE` | `8388608` | upload part size and ceiling of the part `PUT` body; above 9 MiB, also raise the `request_body` of the edge Caddy |
| `ECLUME_SIGNUP_OPEN` | `true` | open sign-up; `false` closes `POST /auth/signup` (403 `signup_closed`) without a code deploy |
| `ECLUME_SIGNUPS_PER_IP_PER_DAY` | `5` | sign-ups created per IP in 24 h (sliding window); the next one gets 429 `rate_limited` |
| `ECLUME_ENCRYPTION_KEY` | derived from `ECLUME_SECRET_KEY` | encryption of the API keys ([server-agentes.md](server-agentes.md)) |
| `ECLUME_CLAUDE_BIN` | `claude` | CLI of the `claude-cli` provider |
| `ECLUME_DB_POOL_SIZE`, `ECLUME_DB_MAX_OVERFLOW` | `5`/`5` in the API, `3`/`2` in the worker | fixed and overflow connections of the process pool (`db.session.make_runtime_engine`); `pool_pre_ping` stays |
| `ECLUME_AGENT_MAX_JOBS` | `4` | slots of the `eclume:agents` queue in the worker |

## Logs

- **Format:** API, CLI, `worker` and GPU worker write one JSON line per
  record (`eclume_engines/logs.py`, `configure_logs()`), with `ts` (RFC 3339 UTC), `level`,
  `logger`, `msg`, `exc` when there is an exception and, when set, `request_id`, `recording_id`,
  `revision` and `job_id`. It applies to `eclume_server.*`, `eclume_worker.*`, `eclume_engines.*`,
  `uvicorn.*` and `arq.*`. API and workers write to stdout (`docker compose logs`); the CLI to
  stderr, because its stdout is data (`saude --json`, `discover`). The processes of the server configure
  it through `eclume_server/logs.py` (`configure_logs()`), which puts the handler on the root logger too:
  the WARNING of any library comes out as JSON, and a library that would install its own handler there, as
  the MCP one, finds it taken.
- **Context through `ContextVar`, not through arguments:** the `RequestIdMiddleware` middleware sets
  `request_id`; the `on_job_start` of the arq workers and the GPU worker's `transcribe` set `job_id`,
  `recording_id` and `revision`, read from the `_job_id` `{job}:{recording_id}:{revision}`.
- **`X-Request-ID`:** every HTTP response of the API carries it — the one received, if it has up to
  128 characters of `[A-Za-z0-9._-]`, or a new one (uuid4 hex) — and the request's log lines carry
  the same value.
- **Access log:** `eclume_server.acesso` records method, path, status and duration.
  `uvicorn.access` stays silent. `/api/v1/health` and `/api/v1/health/*` only enter when the response
  is 4xx or 5xx: the healthcheck and the panel hit them all the time.
- **arq cron:** the INFO of the `cron:*` runs of `arq.worker` does not go to the log (they run every
  minute or less); failure, retry and every WARNING pass (`registro.SemCronDoArq`).
- **Unexpected 500:** the generic handler of `problems.py` answers `problem+json` with
  `code: internal_error`, without detail, and records the exception with its traceback in
  `eclume_server.problems` (level `ERROR`), with the response's `request_id`.
- **Body ceiling:** `limits.BodyLimitMiddleware`, plain ASGI, picks the ceiling by path (64 KiB
  on the credentials, `ECLUME_UPLOAD_PART_SIZE` on the part `PUT`, 10 MiB on the dictation clip, 1 MiB on
  the rest and on `/mcp`),
  refuses by `Content-Length` without reading and counts the bytes of `receive` when the header is
  missing; past the ceiling, it discards what the app would answer and returns 413 `payload_too_large`.
- **An exception is described, never quoted.** The text of an exception may be what was being stored:
  SQLAlchemy adds the parameters, asyncpg the argument it could not encode, Postgres the row in its DETAIL
  and sometimes the value in its message, pydantic the input. `eclume_server/logs.py` (`SafeFormatter`) is
  the one place that writes exceptions, for the API, the arq workers, the CLI and the migrations:
  - The traceback keeps the class, files, lines and lines of code of each exception of the chain and of
    each member of a group. No text and no locals.
  - `describe(exc)` adds the facts read from attributes known to be safe: SQLSTATE, constraint, table,
    column, the number of the argument (`$9`) and the statement with its placeholders, its literals and
    comments left out; the errno, also the one behind a Redis `ConnectionError`; the operation, code and status of S3; the types of a `ValidationError`;
    the `code` of our own exceptions. A class it does not know is only its name. To show more of a class,
    add an attribute to `_FACTS`; never the text.
  - In a log call, pass the exception itself (`log.warning("… %s", exc)`), never `str(exc)` nor an
    f-string: the formatter describes it. An argument of a type not known to be safe is written as its type.
  - arq prints the arguments and the result of each job: a textual one comes out as `…`. The message of a
    library other than uvicorn and arq is replaced by the line of its code that logged, because asyncio, for
    one, writes the exception inside the message.
  - What nobody caught (interpreter, thread, `__del__`) goes through the same formatter.
  - A process that does not start says why. The lifespan of `create_app` logs its own failure, at startup and
    at shutdown, because Starlette hands uvicorn the traceback as text, which is not repeated. An invalid
    setting is logged by the name of its field, also under the `arq` CLI, which reads the settings on import.
  - What a job returns is logged: it carries ids, counts and codes, never a name, a title or a tag.
  - The text of an unexpected exception is not stored nor answered either: the class name is
    (`storage_deletions.last_error` stores `describe`). An expected one is told in a sentence of ours, by its class
    ([server-agentes.md](server-agentes.md#what-a-failure-says)): no `{exc}` of a library in a message. The message of a
    `ProviderError`, which may quote the provider, is stored and does not go to the log.
  - The GPU worker keeps the shared formatter, which writes the text.
- **Never in the log:** query string (the part and audio URLs are signed), credential
  headers, e-mail, title, transcript or summary text, tokens and keys. `server/tests/test_log_values.py`
  provokes a failure of each kind in the API, a worker and the CLI and looks for the text in all they wrote.

## Processes, queues and probe

The cost of each process of the server image is that of importing what it uses; that is why the
image has few processes and each one imports only its own (holetz/eclume#150).

- **Single worker.** `eclume-server worker` (`worker.run_combined`) runs **two** `arq.Worker` in the
  same event loop: the one for `eclume:default` (`WorkerSettings`: ingestion, return failures, embedding
  purge and the crons) and the one for `eclume:agents` (`AgentWorkerSettings`: the per-agent jobs, no
  crons). Each queue keeps its own slots (`max_jobs`; `ECLUME_AGENT_MAX_JOBS` on the agents one),
  functions, `poll_delay` (2 s on the default, 1 s on the agents one) and health-check key
  (`eclume:<fila>:health-check`); the database engine and the storage client are one. The
  workers are created with `handle_signals=False` and the process registers SIGTERM and SIGINT once,
  forwarding them to both; the process exits when both finish, and if one falls with an exception the
  other is stopped. `WorkerSettings` and `AgentWorkerSettings` still hold for standalone `arq` (staging,
  e2e, tests); the default queue **no longer** runs the agent jobs (the transition of
  holetz/eclume#96 is over).
- **Light probe.** `python -m eclume_server.sonda fila <default|agents>...` imports only the standard
  library and `redis.asyncio` (reads `ECLUME_REDIS_URL`), and exits 0 if **all** the named queues have the
  health-check key (16 s), 1 if any is missing and 2 on wrong usage; in the single worker, one call
  with both queues is enough. `eclume-server sonda fila <nome>...` remains, and delegates to it.
- **Lazy imports.** `cli.py` imports the modules inside each branch of `main()`;
  `eclume_server.contract` holds `CONTRACT_VERSION` with no dependencies (`routes/auth.py`,
  `server_info.py` and `discovery.py` read from it); the agent providers (`anthropic`, `openai`…) are
  only imported when `build_provider` uses them; `docx` only when building or reading a `.docx`;
  FastAPI only loads where there is a route, response or handler (`pagination.Limit`/`Cursor` and the
  responses of `problems.py` import it on demand). Tests (`test_sonda.py`) check, in a subprocess,
  that the probe does not import `anthropic`, `fastapi` or `sqlalchemy` and that `eclume_server.worker` does not
  import `anthropic`, `docx` or `fastapi`: whoever adds an import at the top of those modules
  breaks the test.
- **The limit on Redis's silence** (holetz/eclume#846, #863). The pool that `Queue.connect` builds, the one the
  requests use, gives up when a reply or a write takes more than `quotas.REDIS_TIMEOUT_S` (2 s), and connects
  outside redis-py's pool lock, so simultaneous requests do not wait one after the other behind a silent
  handshake. Each reply, the handshake's included, has the limit to itself, so a Redis that is slow and answers
  still works; a request that makes several calls and goes on after one fails may wait the limit more than once.
  A write cut short, by the limit or by a cancellation, aborts the socket: closing it would wait for bytes that a
  Redis that stopped reading never takes.
  The workers' pool is arq's own and has no such limit: a call there that must not wait uses `redis_answers.ask`,
  which also works on the requests' pool. Never put `asyncio.timeout` around several commands to protect a write:
  a slow Redis fails it (the reads of live data, the admin's request counts and the stale Agent actions keep a
  limit on the whole on purpose). Never call arq's `enqueue_job` in a request: it takes a `WATCH`, and a
  connection lost at its `EXEC` passes for a job already there. A request enqueues with `queue.enqueue`, one
  command with arq's own keys and rule (nothing if the job or its result exists); a preview and a library
  question use `queue.open_and_enqueue`, which writes their state, their open place and their job in one command.
  Check `_ENQUEUE` and `_OPEN_AND_ENQUEUE` against `ArqRedis.enqueue_job` when arq is updated.
- **What a request answers when Redis fails or goes silent.** A change the person made is kept and answered as
  stored: a split stays `queued`, a released recording stops waiting, a changed agenda type leaves its summary
  `queued`, and `resume_pipelines` enqueues each of them later; voices switched off stay switched off and
  `reconcile_storage` queues the files for deletion. Work asked of the agent by name (a summary, a chat reply, a
  confirmed Agent action) is marked failed instead ([server-agentes.md](server-agentes.md)). Where nothing was
  changed yet, the request is refused with 500 `internal_error`: a preview and a library question are written
  whole or not at all, a dictation stores no text (a warm-up may leave its mark, which skips the next ones until
  it expires), and the attempt counters refuse. A preview or a library question whose reply alone was lost is
  refused and its quota given back, and yet it runs, uncharged, holding one of the account's open places until it
  ends. A rewrite already sent asks Redis every 5 s whether the CPU worker still holds it, so a silence ends it
  within 10 s; one that begins after the last question of the wait ends as 503 `rewrite_unavailable`. After
  a transcription, whichever step of the rewrite met the silence (the quota included), the clip's text is answered
  with `rewrite_error` `rewrite_unavailable`, as when the database refuses the connection; a refusal of the rewrite
  itself keeps its own code. The quota a
  refused request had taken is given back at once or by the background refund, which tries for 30 s: after a
  longer outage the request stays counted until it leaves the 24 h window. A clip already transcribed is
  answered all the same.
- **Image.** `deploy/server.Dockerfile` pins `MALLOC_ARENA_MAX=2` (fewer glibc arenas in
  threaded processes) and `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` (the `claude` CLI does no
  telemetry, update or other traffic beyond what is needed).

## Persistence

- **Migrations in versioned SQL**, `eclume_server/db/migrations/NNN_nome.sql`, applied in order
  by `eclume-server migrate` (table `schema_migrations`, `pg_advisory_lock`). A schema change
  is a new file; a file applied in any environment never changes again. There is no Alembic:
  RLS, roles and `GRANT` are DDL that autogenerate does not express.
- `eclume_server/db/tables.py` describes the tables in SQLAlchemy Core **only to type** the
  queries (jsonb, arrays, uuid); it never creates anything.
- A new migration takes the next free number **on `main`**, not on the branch: two specs in
  parallel do not fight over the same `NNN`. The runner applies every migration not yet applied, so the
  order of arrival between branches does not matter.
- **Index of open jobs** (migration 033): `transcription_jobs (state) WHERE state IN
  ('queued','running')`, so the queue and the sweeps do not read the history. The migrator runs each
  file in a transaction, so a new index is `CREATE INDEX IF NOT EXISTS` without `CONCURRENTLY`.
- **Expand or contract, never both.** Every migration is one of the two (holetz/eclume#92):
  *expand* only adds (table, nullable or defaulted column, index, new function) and lands
  together with the code that uses it; *contract* (remove, rename, tighten a constraint) only lands in a
  deploy **after** the one of the code that stopped depending on the object. So the code of the previous
  deploy runs on the new schema: `migrate` with old server and workers up is safe and
  a one-step `deploy.sh --rollback` needs no database restore. There is no `down`: beyond one step, the
  path is the pre-deploy dump (`restore-backup.sh --database`).
- `eclume-server migrate --pendentes` lists the migrations the tree knows and the database has not
  applied, one per line, without applying anything (`migrate.pending`).

## Database roles

Three roles, each with a reason:

| Role | Attributes | Who uses it | What for |
|---|---|---|---|
| migrator (the image's `eclume` superuser) | superuser, owner of every object | only the one-shot `migrate` (and `admin create`, the backup) | DDL, extensions, roles, `GRANT` |
| `eclume_server` | `LOGIN NOSUPERUSER BYPASSRLS NOCREATEDB NOCREATEROLE`, owner of nothing, member of `eclume_app` | server and CPU worker | `SELECT/INSERT/UPDATE/DELETE` on every table, `USAGE` on the sequences, `EXECUTE` on the functions; read-only on `schema_migrations` |
| `eclume_app` | `NOLOGIN NOBYPASSRLS` | every request transaction, through `SET LOCAL ROLE` | the RLS policies |

- Migration `006_papel_de_conexao.sql` creates `eclume_server` (`NOLOGIN`, idempotent) with the
  migrator's `GRANT`s and `ALTER DEFAULT PRIVILEGES`, so that the following migrations are born
  accessible. The password does not live in SQL: `eclume-server migrate` with `ECLUME_RUNTIME_DB_PASSWORD`
  turns on the `LOGIN` and sets the password (`ALTER ROLE ... PASSWORD` built by `format(%L)`).
- The `BYPASSRLS` of `eclume_server` is deliberate: the system operations (resolving a credential,
  ingestion, summaries, admin panel, upload expiry, signed media) cross accounts by
  design. What the role loses is the owner's power — DDL, `ALTER`, `DROP`, roles — and the
  superuser's. Also removing `BYPASSRLS` would require each `system_tx` as a `SECURITY
  DEFINER` function.
- `migrate` only creates `schema_migrations` when it is missing (`to_regclass`): with the schema up to date,
  `admin create` also runs under `eclume_server`, which has no `CREATE` on the schema. For the tests,
  `migrate(engine, until="NNN_nome")` stops at a version, and the test of the next migration seeds the
  database in the format of the previous one.
- The server suite applies the migrations as superuser and runs entirely as `eclume_server`
  (`harness.provision`); a test checks the role's attributes, that it owns nothing and that
  `CREATE TABLE` and writing to `schema_migrations` are denied.

## Redis and MinIO credentials

In production, each service uses its own credential (holetz/eclume#94), as in the database; the code does not
change, because the Redis DSN and the S3 keys come from the env (`ECLUME_REDIS_URL`, `ECLUME_S3_*` in the server,
`ECLUME_S3_ENDPOINT_URL` in the GPU worker).

| Credential | Who uses it | Reach |
|---|---|---|
| MinIO root (`ECLUME_MINIO_USER`) | MinIO, the one-shot `minio-init` and the host backup scripts | everything; never in an application service |
| MinIO `eclume-server` (policy `eclume-app`) | server, CPU worker and agent worker | `s3:*` on the `eclume` bucket |
| MinIO `eclume-gpu` (policy `eclume-fila-gpu`) | GPU worker | `GetObject` on `eclume/users/*/recordings/*/audio` and `PutObject` on `eclume/recordings/*`; does not list or delete |
| Redis `default` | nobody | disabled (`user default off`) |
| Redis `eclume-server` | server, CPU and agent workers | all keys, all commands except `@dangerous` (`INFO`, which arq reads at startup, comes back) |
| Redis `eclume-gpu` | GPU worker | only `arq:*`, `eclume:gpu*`, `eclume:default`, `eclume:progress:*` and, read-only, `eclume:cancel:*`; no `@dangerous` or `@admin`; pub/sub (`subscribe`, `unsubscribe`, `publish`) only on the channels `eclume:gpu:dictation*` ([dictation.md](../api/dictation.md)) |

- The Redis ACL and `redis.conf` (`maxmemory`, the pub/sub buffer that holds unread dictation clips) are a
  `configs.content` interpolated from the production compose (the Caddyfile pattern). `minio-init` (root) creates the bucket, the users and the policies on every deploy,
  idempotently: `user add` on an existing user only swaps the password for the env's, and the policy is
  recreated on top, without deleting the user.
- The passwords (`ECLUME_MINIO_SERVER_PASSWORD`, `ECLUME_MINIO_GPU_PASSWORD`,
  `ECLUME_REDIS_SERVER_PASSWORD`, `ECLUME_REDIS_GPU_PASSWORD`) are hex, because they go into the URL;
  `deploy.sh` generates the missing ones.
- The dev, test, e2e and GPU composes stay without a Redis password and with the MinIO root.
- `deploy/test_compose_prod.py` fails if the root credential shows up in an application service, if a
  service changes credential or if the `eclume-gpu` ACL gains a key.

## RLS isolation

- **Each account owns what is its own.** Every content table has `owner_id` (FK to `users`,
  `ON DELETE CASCADE`): `recordings`, `uploads`, `collections`, `agenda_types`, `fields`,
  `field_values`, `pipeline_steps`, `people`, `transcription_jobs`, `transcripts`, `speakers`, `segments`, `speaker_embeddings`, `summaries`,
  `voice_samples`, `speaker_suggestions` and `dictation_templates`. On the derived ones, `owner_id` is denormalized from the
  recording on write (ingestion and the creation of a job and a summary copy it).
- **The only context is `app.user_id`** (`eclume_user()`). Every policy is a
  `LEAKPROOF` equality on the row itself: `<tabela>_own` with `USING` and `WITH CHECK`
  `owner_id = eclume_user()`; `users_self` with `id = eclume_user()`; `api_tokens_own` with
  `user_id = eclume_user()`; `pairing_codes_own` likewise. No policy queries another table, so there is no
  anti-recursion rule to maintain. What each table allows sits in the `GRANT`s of `eclume_app`.
- **Every user request transaction** runs `SET LOCAL ROLE eclume_app` (a `NOLOGIN` role,
  without `BYPASSRLS`) and sets `app.user_id` with `set_config(..., true)` —
  `db.session.user_tx(engine, user_id)`. Without context, `eclume_app` sees nothing.
- **Platform tables stay outside RLS** and outside the write reach of `eclume_app`:
  `platform_settings` (one row; `eclume_app` only reads, for the voice on-off switch and the summary),
  `platform_secrets`, `admins`, `admin_sessions` and `sessions` (no `GRANT` at all), and
  `agent_providers` (no RLS; `eclume_app` reads only the secret-free columns, with a column-by-column
  `GRANT SELECT`, and the encrypted key is left to the connection role).
- **System operations** — credential lookup, admin panel, CPU worker — run with the
  connection role (`system_tx`), which needs `BYPASSRLS` (`eclume_server`), because `FORCE` subjects even
  the owner to the policies.
- The API answers **404** for what is not the user's: there is no reader other than the owner, so
  there is no "sees but does not write" 403.
- **Link to a person only within the same account:** `people` has `UNIQUE (id, owner_id)`, and the FKs of
  `speakers`, `voice_samples` and `speaker_suggestions` are on `(person_id, owner_id)`.
- **A non-`LEAKPROOF` operator does not reach the index under RLS.** The planner first applies the
  policy's quals and only takes to an index the user qual that is `LEAKPROOF`: equality of `uuid` and
  `text` qualifies, `@@` (tsvector) and array `@>`/`ANY` do not. When the index matters, a
  `SECURITY DEFINER` function (with `SET search_path = public, pg_temp`) uses the index restricted to
  `eclume_user()` and returns **only keys**; the `eclume_app` query joins those keys to the table, and
  the policy still decides what the user sees. That is the case of `eclume_segment_matches`.
- **A side effect in the database** that the row itself does not carry (renaming a person bumps the
  `updated_at` of the transcripts in which they speak) lives in a trigger, never in a `system_tx` inside the
  route.

## Authentication

Two distinct accounts, with credentials that do not cross: the **user account** (`users`), with
session and PAT, and the **admin account** (`admins`), with its own session. The same e-mail may exist
in both.

- **Password** with argon2id in both accounts, **off the event loop and outside a transaction**:
  `security.hash_password_async`/`verify_password_async` run argon2 in a thread with a
  semaphore of 4 per event loop (`PASSWORD_THREADS`: each hash uses 64 MiB, and the default pool would open
  room for 2.5 GiB in a burst). Login reads the account in one transaction, checks the password outside it and
  writes in another; the hash of a new password (`accounts.new_password_hash`) is computed before
  opening the transaction. **User session:** a random token in the cookie
  `eclume_session` (HttpOnly, Secure, SameSite=Lax, 14 days) and a readable `eclume_csrf`; the database
  stores the token's SHA-256 and the CSRF (`sessions`). A mutating method with a session requires `X-CSRF-Token`
  equal to the session's CSRF. A session request may also carry `X-Account-Id`, the account the web page was loaded
  for: in `_from_session`, after the CSRF check, it is compared with the `user_id` the session query already selected,
  and a different value (or an empty one) is refused with 403 `account_mismatch` before the route runs. No extra query
  or Redis call, and the refusal's detail names neither id. An absent header means no check; a Bearer is never
  compared (`server/tests/test_account_header.py`).
- **PAT** `eclp_` + 40 base62 characters, stored as SHA-256 (a high-entropy secret
  needs no slow hash); `prefix` = the first 9 characters. `last_used_at` (and
  `mcp_last_used_at`, on use through MCP) is only rewritten when the stored value is more than 60 s old
  (`auth.USED_AT_RESOLUTION`): a request with a PAT does not write to the database on every call. A present `Authorization: Bearer`
  never falls back to the cookie.
- **Token kind** (`api_tokens.kind`, migration 015): `personal`, the PAT of `POST /tokens`
  (always of this kind), or `device`, the credential of a device (`platform` filled), which is only
  born from `POST /devices/login` or `POST /devices/pair`
  ([server-mcp-e-dispositivos.md](server-mcp-e-dispositivos.md)). Both authenticate the same way, through the
  same `Bearer eclp_`; `GET /tokens?kind=` separates the lists and `DELETE /tokens/{id}` revokes
  either. Use by the MCP server writes `mcp_last_used_at` along with `last_used_at`.
- **Scopes:** `ALL_SCOPES` in `auth.py`. Recording deletion has its own scope,
  `recordings:delete` (015 granted it to every token that had `recordings:write`, which used to
  delete).
- **Notice acceptance on the session:** the session of an account that has not accepted the notice in force gets
  **403** `notice_required` on every route, except those marked `requires(before_notice=True)`
  (`GET /me`, `POST /me/notice`, logout); the public `/auth/*` routes ask for no credential. The
  PAT is not blocked (see [Sign-up and notice](#sign-up-and-notice)).
- **Attempt limit** (`ratelimit.py`): a fixed 1-minute window in Redis
  (`INCR` + `EXPIRE` on `eclume:rl:<rota>:<ip>`), 10 attempts per IP on `/auth/login`,
  `/auth/signup`, `/admin/auth/login`, `/devices/login`, `/devices/pair` and the two routes of the
  password reset (`auth_password_reset`, one key to check and to reset), and the code exchange has
  a global ceiling (see [server-mcp-e-dispositivos](server-mcp-e-dispositivos.md)). When exceeded,
  **429** `rate_limited` with `Retry-After` (seconds until the window reopens). A counter that fails or
  is silent for `quotas.REDIS_TIMEOUT_S` (2 s) refuses with 500 `internal_error`: an attempt
  never goes through uncounted (holetz/eclume#846). The IP is uvicorn's
  with `--proxy-headers`, which trusts Caddy's `X-Forwarded-For`.
- **Login failures per account** (`check_login`, `login_failed`, `login_succeeded`), with scope
  `user` (browser and device add up) or `admin`: before checking the password, 429 if the pair
  `eclume:rl:{escopo}_fail:{email}:{ip}` reached `ECLUME_LOGIN_FAILURES_PER_PAIR` failures (15-min
  window) or if the account `eclume:rl:{escopo}_fail:{email}` reached
  `ECLUME_LOGIN_FAILURES_PER_ACCOUNT` (1-h window) and the IP is not in
  `eclume:rl:{escopo}_known:{email}` (sorted set of the IPs with a correct login in the last 30 days).
  A failure adds to both counters; a success zeroes the pair and records the IP as known. When Redis fails or
  goes silent, the check refuses with 500 `internal_error`, and so does a wrong password that cannot be
  counted; a right password signs in even if the success cannot be noted. Counting only
  failures, and sparing the known IP, keeps the attempts of an arbitrary IP from locking out the account's
  owner, without opening uncapped distributed brute force.
- **Password reset link** (`password_resets`, migration 027; only the connection role reads it,
  like `sessions`): the admin generates (see [server-admin.md](server-admin.md)) a 32-byte secret
  (`security.new_session_token`) stored only as SHA-256, valid for 24 h (`RESET_TTL`), which goes in the
  fragment of `/redefinir-senha#<segredo>` and never in the query or the path: it does not reach the proxy,
  the access log or the `Referer`. Generating another one and deactivating the account expire the pending ones
  (`accounts.expire_password_resets`). `accounts.password_reset_info` checks without consuming;
  `accounts.reset_password` computes the new password's hash first (a short password does not touch the link) and,
  in one transaction, consumes the link with an atomic `UPDATE … WHERE token_hash AND used_at IS NULL AND
  expires_at > now() AND conta ativa RETURNING`, swaps the password and deletes **all** the
  account's sessions, without opening another; devices and PATs remain valid (`revoke_tokens=False`, like
  the change without the option). A nonexistent, expired, used or inactive-account link gives the same **401**
  `invalid_reset_link`.
- **Admin session:** `POST /admin/auth/login` opens `eclume_admin_session` (HttpOnly, Secure,
  SameSite=Strict, `Path=/api/v1/admin`, `ECLUME_ADMIN_SESSION_TTL_HOURS`) and a readable `eclume_admin_csrf`
  (`Path=/`), stored in `admin_sessions`. `auth.require_admin` is the dependency of every
  admin route: it accepts **only** that cookie, and a present `Authorization`, a user cookie or nothing
  give 401. Outside `/admin/*`, the admin cookie is ignored (`auth.requires` does not even read it). The
  user's `Principal` has no role: no user credential has admin power.
- **Error statuses, aligned with what each operation declares:**
  - no credential, invalid credential, missing or wrong CSRF, or a user credential on
    `/admin/*` → **401** `unauthorized`: a session without double-submit is incomplete, and the web
    answers 401 with a new login, which recovers the cookie;
  - PAT on a session-only route (PATs, pairing code, voice, logout) → **403**
    `session_required` (contract 1.4.0): the credential is valid, it just is not the one accepted there;
  - session of an account without acceptance of the notice in force → **403** `notice_required` (2.3.0);
  - missing scope → **403** `insufficient_scope` with `required_scopes`;
  - a request outside the contract (parameter, body or business rule) → **422**
    `validation_failed` with `errors[]`, on any operation, like the mock;
- Deactivating a user (`PATCH /admin/users/{id}`) deletes their sessions and revokes their PATs.

## Sign-up and notice

- **Open sign-up**, with no invitation and no e-mail confirmation: `POST /auth/signup` (public) with
  name, e-mail, password (12+) and `notice_version`. The account is born with acceptance of the notice in force
  ("Sou responsável por pedir o consentimento das pessoas que gravo" — "I am responsible for asking the
  consent of the people I record"), the default agenda types
  marked for new accounts and the built-in fields, title and tags (`accounts.create_user`, which
  calls `eclume_seed_user_defaults`), and the session open,
  with the login cookies. `GET /auth/signup` says whether sign-up is open and returns the notice.
- **Ceilings:** besides the attempts per minute and per IP (`attempts`), at most
  `ECLUME_SIGNUPS_PER_IP_PER_DAY` (default 5) sign-ups **created** per IP in a sliding
  24-h window (`ratelimit.check_signups`, zset `eclume:rl:signup_day:{ip}`). The account is counted before it
  is created (`ratelimit.counting_signup`) and the count is given back if the creation fails, so a counter
  that does not answer refuses the sign-up with 500 `internal_error` and creates nothing; a count that cannot
  be given back stays for its 24 h. The next one over the ceiling gets 429
  `rate_limited` with `Retry-After` until the oldest leaves the window. A refused sign-up (422, 409,
  403) does not count (holetz/eclume#98).
- **Errors:** sign-up closed (`ECLUME_SIGNUP_OPEN=false`) → 403 `signup_closed`; e-mail already
  registered (case-insensitive, including in the race, through the unique index) → 409 `email_taken`;
  notice missing or not the version in force, short password, invalid e-mail or name → 422.
- **The notice has a version** (`accounts.NOTICE_VERSION`, `NOTICE_TEXT`). `users.notice_version` and
  `notice_accepted_at` are both null (migrated account, still without acceptance) or both filled
  (`CHECK`). `GET /me` returns `notice_required` when the account has not accepted the version in force, and
  `POST /me/notice` (session only) records the acceptance. A new notice text is a new version: the
  accounts see `notice_required` again.
- **Pending acceptance blocks only the session** (2.3.0): the web does not go past `/me` and the acceptance while
  it is missing, and the server also guarantees this for whoever calls the API with the cookie. The PAT is not
  blocked: the desktop and lumea use PATs of migrated accounts, and the web is the one that asks for acceptance.
- The test factories (`make_user()`) create the account **with** the acceptance;
  `make_user(notice_version=None)` is the migrated account, without it.

## The account by its own user

Only through the session (the PAT does not serve) and with the credentials' attempt limit (`attempts`):

- **Change the password:** `POST /me/password` with `current_password`, `new_password` and
  optional `revoke_tokens` (`accounts.confirm_password` and `accounts.change_password`). Wrong current
  password → 422 on `current_password`; a new one with fewer than 12 characters → 422 on `new_password`.
  It writes the new hash and deletes the account's other sessions; the current one continues. With
  `revoke_tokens: true`, it writes `revoked_at` on all the account's `api_tokens` (device
  credentials and PATs), like the admin's deactivate; without it, the tokens continue. The web sends `true` by
  default: whoever changes the password on suspicion of a leak expects the leaked access to end (it reverses the
  decision of #86 to keep the PATs).
- **Delete the account:** `POST /me/delete` with `password` (`accounts.confirm_password`, then
  `accounts.purge_user`, the same one `DELETE /admin/users/{id}` uses without the password). Wrong password →
  422 on `password`, and nothing changes. It deletes the user, and the FKs cascade everything that is theirs;
  after the commit, the route deletes the objects of each recording in storage
  (`storage.delete_recording`) and answers 204 with the session cookies deleted, like logout.

## Upload and audio

- **Per-account quotas** (holetz/eclume#98, `quotas.py`): the effective quota is `users.quotas` (only the
  fields overridden by the admin) over `platform_settings.quotas`, field by field; `null` is no
  limit. The `POST /uploads` that would open a **new** upload checks, before creating the multipart, the
  file size (`file_bytes`), the open uploads (`open_uploads`, unexpired `in_progress`,
  counting the new one) and the storage (`storage_bytes` = `recordings.size_bytes` + the
  open uploads + the new one; transcript artifacts are left out); when exceeded, **403**
  `quota_exceeded` with `quota`, `limit` and `used`. Dedup and resume do not go through the quota. The check, and the recording's
  creation at `complete`, run under a per-account transaction advisory lock (`quotas.lock_owner_uploads`):
  parallel uploads of one account cannot both pass the same limit, and a concurrent completion of the same
  content deduplicates (a unique violation that still escapes answers 409 `conflict`, never 500). The
  audio minutes (`gpu_minutes_24h`) never refuse: the charge of the jobs dispatched in the last
  24 h decides the [dispatch](../api/jobs-transcricao.md#queues), and the recording waits, held.
  The charge is settled in `transcription_jobs.charged_ms` when the job closes: a `succeeded` job
  charges its **speech**, the union of the ingested segments' `[start_ms, end_ms)` intervals
  (overlapping speakers once, no segments = 0); a `failed` one (`transcription_failed` or the
  reaper) charges 0. An open or `cancelled` job keeps `charged_ms` NULL and charges
  `recordings.duration_ms` as the estimate, so the charge only shrinks when the job closes. The usage
  sums `COALESCE(charged_ms, duration_ms, 0)` (`quotas.gpu_minutes_used`), rounded up to the minute.
  `GET /me/usage` returns `{usage, quotas}` to any credential.

- **The part URL is the API's own `PUT /api/v1/uploads/{id}/parts/{n}`**, signed like an
  S3 presigned one (`?expires=&sig=`, HMAC-SHA256 of `ECLUME_SECRET_KEY`, 1 h, never beyond the
  upload). The URL authorizes itself: the browser does not echo CSRF and the desktop sends no credential.
  The API writes the part to MinIO (`UploadPart`). Chosen over Caddy → MinIO with `Host`
  preserved because it keeps a single origin, with no CORS and without exposing MinIO; the real volume (Opus at
  ~15 MB/h) fits in the API. The URL is opaque to the client: switching to a presigned one later breaks
  nobody.
- Parts of `ECLUME_UPLOAD_PART_SIZE` (8 MiB; the last one smaller), at most 10 000; a `Content-Length`
  other than the expected one → 409. The body is read in chunks (`request.stream()`) and going past the
  part size is 413 `payload_too_large` without reading the rest. `parts_received` comes from `ListParts`. The first 100 URLs come at creation; the rest through
  `part-urls`. An upload is valid for 7 days; the CPU worker aborts the expired ones every 30 min. The MinIO of every
  compose keeps the incomplete multipart for `MINIO_API_STALE_UPLOADS_EXPIRY=192h` (8 days, above
  the 7), so resume holds until the end.
- **A vanished multipart is never a 500.** `Storage` translates `NoSuchUpload` into `MultipartGoneError`. With no
  object of the declared size, `GET /uploads/{id}` marks the upload `expired` and answers with it; resume by hash marks
  the old one `expired` and opens another; the part `PUT` and `complete` mark `expired` and answer 409
  `upload_expired`. Only an upload still `in_progress` is marked, and the answer is the status found then: one
  aborted meanwhile stays `aborted`, with its 409 `conflict`. The desktop and the phone (`eclume-sync`) restart the upload once on receiving that 409.
- **An assembled upload is never expired** (spec 923). A multipart is gone because it was discarded or because it was
  assembled, and only the object tells: nobody marks an upload `expired` without looking for it, and a storage that
  does not answer is an error, not an absence. With the object there at the declared size, the `complete` that assembled
  it failed later, and only `complete` is missing:
  - `GET /uploads/{id}` and resume by hash answer `in_progress` with every part received, under the fixed
    `ASSEMBLED_ETAG`, so the clients call `complete` without sending anything; a late part `PUT` answers 200;
  - `complete` goes on to the hash and the recording without reassembling, also when the multipart is found gone at the
    assembly itself, which is what a retry inside boto3 sees after a lost answer;
  - the deadline does not count: the cron leaves it and the reads and `complete` take it. It is not renewed, so the
    upload leaves the open-uploads quota;
  - past the deadline, abort the multipart first and look for the object after: once aborted, no `complete` can
    assemble it in between;
  - `DELETE /uploads/{id}` deletes the object with the multipart, also under a `complete` that is reading it for the
    hash. `Storage.sha256` turns any failure of that read into `ObjectGoneError` once the object is not there, never
    into the hash of what was read, and the `complete` answers as in the previous item. What a deleted account or a purged upload leaves is
    for the weekly reconciliation (`§Deletion`).
- **The server ends an assembled upload whose client never comes back** (spec 932). The cron `complete_uploads`
  (minutes 10 and 40, `unique`) calls the function of the route, `upload_completion.complete`, with the same lock, order
  of locks and answers; the module loads no web framework, because the worker imports it.
  - It takes an `in_progress` upload of an active account whose object, at the declared size, is over one hour old
    (`CLIENT_WAIT`), whatever the deadline. One `complete` of the desktop or the phone lasts at most 43 minutes: 4
    attempts of 600 s and waits of up to 60 s. Raise the hour if `desktop/crates/sync` comes to wait longer. The age is
    the object's `LastModified`, which MinIO sets at the assembly; Amazon S3 sets it when the multipart starts, and
    there the wait may be shorter. Losing the race is harmless, for the lock and the row decide.
  - The hash is read in blocks of 1 MiB, outside any transaction and holding only the lock of that upload. Each upload has
    its own transaction, as its owner.
  - A run ends, or fails to end, at most 5 (`ENDED_PER_RUN`): first those that failed less, then the oldest. An upload
    that fails 5 times (`MAX_TRIES`) is left alone until 24 h after the last try. The count is in Redis
    (`eclume:upload:ending:{id}`) and is taken before the hash, so a process that dies in it counts.
  - A client that comes back finds the recording by `GET`, by the hash or by `complete`; during the hash, its `complete`
    is 409 `upload_completing`.
  - A recording with no declared date gets the time its audio was assembled. One with no declared `source` gets the one of
    the credential that opened it, which the create stores in `request` as `opened_with`.
  - An aborted upload is never read, and one aborted or deleted with its account during the hash leaves no recording. An
    upload whose parts all arrived but that nobody ever asked to complete has no object, and expires.
- **Dedup and resume by hash:** the same `sha256` as one of the user's recordings → 200 `deduplicated`;
  as one of their `in_progress` uploads → the same upload, with URLs for the missing parts.
- **`complete`** closes the multipart, rereads the object in streaming to check the SHA-256 and creates
  recording and job, in three steps and **with no S3 inside a transaction**: (1) a short transaction reads and checks
  the upload; (2) outside a transaction, under the lock `eclume:upload:completing:{id}` (`SET NX`, TTL of
  2 min renewed every 30 s while S3 works), it assembles the multipart and computes the hash; (3)
  a short transaction with `FOR UPDATE` creates recording and job and marks `completed`; deleting the duplicate
  object comes after the commit. Another `complete` with the lock held → 409 `upload_completing` with
  `Retry-After`; the lock of a dead process expires and the next `complete` resumes (step 2 is
  idempotent through the already assembled object). A renewal that Redis does not answer is tried again at the
  next round. Taking and releasing the lock give up on a Redis silent for
  `quotas.REDIS_TIMEOUT_S` (2 s): without the lock the request is refused with 500 `internal_error` and
  nothing done, never run unlocked (the loser of two assemblies would mark the upload expired); a release that
  fails is left to the TTL and never fails a `complete` already committed (holetz/eclume#846). Chosen over a `completing` state in the database, which
  would need a migration and a new value that desktop and phone would have to tolerate. A diverging hash → recording `failed` with `job.error.code = hash_mismatch`, and the
  recording stores the **real** hash, leaving the declared one free for a new upload. A repeated `complete`
  returns the same recording.
- **Keys:** audio at `users/{dono}/recordings/{gravação}/audio`; worker artifacts at
  `recordings/{gravação}/…`, as the jobs contract fixes. `recordings.audio_key` stores the whole
  key and is always the source. Recordings from before per-user accounts were at
  `orgs/{org}/users/{dono}/…`; `eclume-server storage relocate-legacy [--dry-run]` moves them once
  (idempotent): it copies to the new key (skips the copy if the destination already has the same size),
  swaps `audio_key` and puts the old one in the deletion queue in the same transaction, skipping a recording with a
  `queued`/`running` job (the queued `transcribe` carries the old key).
- **Obsolete fields** `owner`/`created_by` (contract 2.11.0): no join with `users`; the name is that of the
  transaction's user (`serialize.requester_name`), the only one RLS lets through.
- `GET /recordings/{id}/audio` redirects (302) to `/media/recordings/{id}/audio?expires=&sig=`,
  served by the API with `Range` from MinIO — outside `/api/v1`, opaque to the client.
- **Listening rendition** (contract 2.38.0, holetz/eclume#481). `recordings.listening_audio_key`
  (migration 045) holds the key of the current revision's `recordings/{id}/r{revision}/listening.ogg`,
  set by the ingestion from `engine_info.rendition` (see jobs-transcricao.md) and `NULL` without one;
  `Recording.listening_audio` is whether it is set. `GET /recordings/{id}/audio?variant=listening`
  signs `("audio", id, expires, "listening")` and redirects to the media URL with `&variant=listening`;
  without a rendition it answers with the original's URL. The original's signature keeps its parts,
  so its URLs from before 2.38.0 hold, and a variant cannot be swapped on a signed URL (401). The
  media route streams the rendition with `Range` and falls back to the original when the key became
  `NULL` after signing (a retranscription that made none).

## Recording: date, kind and markers

- **`recorded_at` is the start of the recording**, and the end of the calendar event is
  `recorded_at + duration_ms`. There is no `started_at`: the desktop already sent the capture start in
  `recorded_at`, required in `Recording`, `Transcript` and `SearchHit`, and renaming would break three
  clients for no gain.
- **`recorded_at_source`** says where the date came from: `capture` (clock of the app that recorded),
  `file_metadata` (read from the file in the browser, before the conversion to Opus, and confirmed on
  import), `user` (typed or corrected) or `upload` (no date; the send time holds). Without it
  on the upload, the server decides: with `recorded_at` and `source: desktop`, `capture`; with `recorded_at`
  and another origin, `user`; without `recorded_at`, `upload` (another origin without a date → 422). Correcting
  `recorded_at` in the `PATCH` sets the origin to `user`. Migration 014 marked `capture` on the
  desktop recordings and `upload` on the rest: the earlier web import sent no date.
- **`kind`**: `meeting` (default) or `note` (voice note), on the upload and in the `PATCH`. The note goes
  through the same pipeline as the meeting (type detection and summary included);
  [processamento-automatico.md](processamento-automatico.md) does not tell the two apart. In transcription, the note
  carries `min_speakers = max_speakers = 1` in the job (a single person), without the admin's global limits;
  `POST .../retranscribe` may ask for another pair (`min_speakers`/`max_speakers`), which holds only for the
  new revision and overrides the note rule.
- **Type chosen on upload** (`agenda_type_id`, the "Agenda type" sheet when stopping the recording on the
  phone): it becomes the user's type, origin `edited`, with the title pattern and the default tags
  applied already on `complete`; detection respects it (`set_by_user`). Nonexistent type → 422.
- **Markers** (`markers`): an instant `at_ms` with an optional note (up to 500 characters) and the
  `device_name` of who marked it, linked to the recording by a composite FK with the owner. Idempotent through
  `UNIQUE (recording_id, client_id)`: the `client_id` is generated by the app, and resending the same marker
  only updates the note (`ON CONFLICT DO UPDATE`; in the same batch, the last one wins); a resend without a note
  keeps the existing one, edited on the web. They arrive in two
  ways: in `UploadCreate.markers` (up to 1 000, written on `complete` with the capture's `device_name`
  and, on a deduplicated upload — at creation or on `complete` —, merged into the existing
  recording, because the app may have crashed after uploading the audio), or later through
  `POST /recordings/{id}/markers` (batch, `device_name` from the body). `PATCH /markers/{id}` changes the
  note and `DELETE` deletes; `GET` lists in `at_ms` order on a single page. An `at_ms` beyond the duration
  is accepted: the duration is only known after transcription. `Recording.marker_count` is a
  lateral subquery of `recording_select`. Scopes `recordings:read`/`recordings:write`.

## Splitting a recording

`POST /recordings/{id}/split` cuts a recording in two after the fact (holetz/eclume#402), for two
meetings recorded back to back or a recording left running; contract in
[contrato-v1.md](../api/contrato-v1.md) (2.31.0). The code is in `splits.py`.

- **Request, under the recording's lock.** `request_split` takes `lock_recording` and checks, in
  order: an open split of the recording (the same point and `discard_after` answer it with 200,
  another point is 409 `split_in_progress`, and one silent for more than 30 minutes, counted from
  `started_at` once running and from `created_at` while queued, is failed with `storage_failed` and
  replaced); the status (`transcribed` or `failed` with no queued or running
  job, else 409 `recording_busy`); the audio (`audio_deleted_at` → 409 `audio_deleted`); and the
  duration (unknown, or under 30 s on either side → 422 on `at_ms`). The scopes are
  `recordings:write` and `recordings:delete`, since the original is deleted.
- **One row per split** (`recording_splits`, migration 036, RLS by owner). `recording_id` has no
  FK: the row outlives the original and still answers `GET /recording-splits/{id}`. The parts' ids
  are chosen at creation (`part_ids`), so their audio keys are known before the cut. A unique
  partial index on `recording_id WHERE state IN ('queued', 'running')` keeps one open split per
  recording.
- **The cut runs on the CPU worker.** `split_recording(split_id)` on `eclume:default`
  (`_job_id` `split:{split_id}`, one attempt, 25 min timeout, below the 30 min stale window) marks
  the split `running`, downloads the audio and cuts it with `audio_cut.py`: the image's ffmpeg
  (Debian's, in `deploy/server.Dockerfile`) with the GPU worker's hygiene — container from the
  initial bytes in an allow list, explicit `-f`, `-protocol_whitelist file`, `file:` inputs and a
  timeout per process — re-encoding each part to Ogg Opus mono 16 kHz 32 kbps, so the cut is exact
  whatever came in. The parts are uploaded to `audio_key(owner, part_id)`.
- **One commit swaps the original for its parts.** In a single transaction, the worker locks the
  original and re-checks it (deleted → `recording_gone`; a job opened, the status changed or the
  audio deleted → `recording_changed`), inserts the parts, moves the markers, creates each part's
  revision-1 job (`insert_job`), deletes the original (the trigger queues its audio and artifacts
  for the bucket) and marks the split `done`. After the commit, `next_for` dispatches the account's
  queue. On any failure the split is `failed`, the uploaded parts are deleted and the original is
  untouched. A cancellation counts as a failure: arq's timeout and a worker shutdown raise
  `asyncio.CancelledError` (not an `Exception`), which `run_split` catches to fail the split with
  `storage_failed` and delete the parts, shielded from a second cancellation, before re-raising it.
  Only a split still `running` is failed, so a cancellation that lands after the swap commit never
  deletes the parts of a split already `done`. The same holds for any other failure: `run_split`
  fails the split only while it is `running`, reads the stored state when the commit's outcome is
  unknown (a lost reply) and deletes nothing if the split is `done` or the state cannot be read;
  the parts then stay for the storage reconciliation. A worker killed outright runs no handler; the
  30-minute stale rule of the request is the backstop: it applies to any request, at the same
  point or another, so a stale open split is failed and replaced by a new, enqueued one, while a
  fresh one at the same point is returned unchanged (200, never enqueued a second time, so it
  is not cut twice). The commit also locks the split row and only goes on while it is still
  `running`: a worker whose split was replaced meanwhile deletes its parts and ends `replaced`,
  never `done`.
- **What the parts carry.** Owner, kind, source, `recorded_at_source`, language, tags,
  collections (with their origin), metadata and capture are copied. `recorded_at` is the
  original's, and the original's plus `at_ms` for the second part; `duration_ms` is `at_ms` and
  the rest. Titles are "<title> (1/2)" and "(2/2)"; with `discard_after`, the single part keeps the
  title. A title the person wrote or accepted keeps that origin (`edited`, `accepted`) on the parts,
  so nothing automatic replaces it; an automatic one has none, so the agent, the agenda type's
  pattern or a meeting track may replace it. Markers before
  the cut go to the first part and the rest to the second, rebased by `-at_ms` (dropped with
  `discard_after`). The agenda type, transcript, speakers, other field values and summaries are not
  copied: each part runs the whole pipeline.

## Something deleted meanwhile

A write whose recording, object or account is deleted meanwhile is refused as a moment later: 404 for what is gone, 401
for a gone account, 422 on the field. With nothing left to change it may be 2xx (holetz/eclume#869).

- **`user_tx` answers for the account and the foreign keys** (`account_first`). When its transaction fails with a broken
  foreign key, a missing row, a 404 or a 422, another connection looks for the account after the rollback: gone, 401.
  A foreign key broken with the account there is 404, and its name goes to the log. A write on `system_tx` made for an
  account wraps itself in `account_first`, or takes `hold_user` when the answer is its own (a wrong password, code or
  link).
- **A violation is refused by name.** `refusing(constraint, problem)` turns that constraint into a 409 or a 422 and lets
  any other through; no route catches `IntegrityError` to say what it was.
- **A 409 for something missing** (no transcript, no automatic value, another version) reads the recording again before
  it speaks: a deleted one lacks everything.
- **The order the other way round** succeeds twice: the write holds the row, the deletion waits and then deletes. It
  needs the locks in the order of `§Meeting tracks`, the user row included, or the two deadlock.

`test_deleted_meanwhile.py` deletes after each statement until, in that transaction, the deletion waits. A write route
must be tried or exempt.

## Meeting tracks

A meeting track is what the call page knows: platform, title, start, end and caption turns
(holetz/eclume#805); the endpoints, limits and resend rules are in
[contrato-v1.md](../api/contrato-v1.md) §Meeting track. `meeting_tracks.py` stores and uses them,
and `meeting_matching.py` holds the arithmetic, with no database.

- **Storage** (migration 048, RLS by owner): `meeting_tracks`, keyed by `(owner_id, id)` because
  the client chooses the id, and `meeting_track_parts`. `recording_id` cascades, so deleting the
  recording or the account deletes the track. A track with no recording is deleted 7 days after its
  last change (`purge_expired`).
- **One lock per account.** `lock_account` (an advisory lock) is taken before any recording row is
  locked or written by whoever may match a track or holds several recordings: closing a track,
  finishing an upload, ingesting a transcript, committing a split, changing a recording's date,
  deleting a recording, a person or the account, forgetting a person's voice, renaming a person, a
  collection or a tag, merging or deleting a collection or a tag, deleting an agenda type, turning the
  naming preference on or off, and the nightly purge of the account's stale rows.
  `adopt` takes it too, whenever a request writes tags: a new tag holds the user row by its foreign key, and the
  deletion of the account wants that row after the recordings; and a tag already registered could be deleted
  before the recording that gets it is written, which the deletion would not see. So does whoever adds a collection
  to a recording, for that second reason (spec 910): an edit that sends any, the bulk action of the Agent, automatic
  filling and the end of an upload check which ones exist (`collection_ids.py`) and write them under the lock.
  Only taking a recording out of a collection does not need it: the list is read under the lock of the recording.
  Without the lock a track closed while its recording is being written would miss it, and the reverse; a track could
  be matched to a recording being deleted; and two updates of many recordings could each hold what the other wants.
  Changing a field's kind and deleting a field take it as well, though they lock no recording: the deletion of the
  account reaches the fields and their values by cascades, whose order is that of the names Postgres gave
  its own triggers, so no other path can count on it.
- **One lock order** (holetz/eclume#809), for every path that holds a recording with anything else:
  1. the upload row and the account's upload lock (`lock_owner_uploads`), only in an upload and, for the
     rows, ascending by id, in the deletion of the account and in the nightly purge;
  2. the account lock, when taken;
  3. the tag catalog (`tags`): `adopt` registers a tag the user writes, and a rename changes its row. A request
     adopts its tags once, here: `set_value` locks the recording and receives them adopted (spec 911);
  4. the recording rows (`lock_recording_rows`), ascending when they are several;
  5. what hangs from a recording: field values, transcript, speakers, segments, steps, markers, summaries
     (under `lock_versions`, which locks the recording first) and the adjustment chat;
  6. the user row, when the account is deleted and when the naming preference changes, which releases the
     recordings first. An insert holds it too, shared, by its foreign keys, so
     whoever inserts any of the third or the fifth has the account lock or the recording by then, with two
     exceptions that take neither: `POST /tags` and the request of the adjustment chat (`open_request`).
     Whoever may keep a voice sample shares it `FOR SHARE`, after the recording and before the speakers: an ingest
     that writes, linking a speaker to a person and accepting a meeting name with a person. That share waits for any
     `UPDATE` of the row, unlike the one of a foreign key, so whoever writes the user row locks no recording after it.

  Whoever writes any of the fifth, or a recording and its transcript, locks or writes the recording
  first; what the write depends on (`speakers_edited`, `person_id`, `label`, `applied_revision`, the
  fields still open to the agent) is read after that lock. Edits and track applies take it `FOR NO KEY
  UPDATE`: they exclude each other, and do not wait for the key-share that matching a track takes on its
  recording. `set_step` locks the recording by itself. `test_writer_pairs.py` runs the writers of an account
  two by two, one held in each of its transactions after the first statement that makes the other wait, and
  fails when a pair deadlocks: a new writer goes in its list. It holds a writer between two statements, never
  inside one, so it does not see two statements that lock the same rows in different orders.
- **Rows of the account outside a recording.** Its deletion holds the user row and then, by cascade, every other. A
  write that locks one of those (a conversation, a pairing code, a reset link, a field with the tag preferences) and
  then inserts another or writes the user row takes the user row first, shared as a foreign key shares it
  (`hold_user`); the reverse order deadlocks with the deletion.
- **The crons follow the same order** (spec 909). `purge_stale_rows` takes one account at a time, each in its
  own transaction: the terminal uploads, ascending by id, the account lock, then the tracks and the sessions. It
  excludes the deletion of the account at the first upload both want or at the account lock, before either holds a
  row the other still needs, and never holds rows of one account while it waits for another. `purge_audio` locks one
  recording per transaction and asks for nothing after it. The reaper and the resume go through the writers of a
  recording (`fail`, `start_auto_summary`, `fail_summary`). The others write a single table: the
  dispatch updates one job and the reconciliation only inserts. A cron that comes to write a second table goes in
  the list of `test_writer_pairs.py`.
- **A sweep over rows of many accounts skips the ones somebody holds** (spec 922). It takes no account lock, and a
  single `DELETE` or `UPDATE` locks its rows in the order of the plan Postgres picks, which need not be the one of the
  account's cascade: two rows of one account are enough for a deadlock. `purge_pairing_codes` and
  `reap_stalled_chats` did, with the plans of a database whose statistics were taken with no such row, the usual state:
  the sweep reads a small partial index, the cascade the table as stored or another index. They now pick the rows
  with `FOR UPDATE SKIP LOCKED`, by id, inside the statement, as the expiry of uploads and the drain already did: who
  never waits deadlocks with nobody, and the next run takes what was left. The other periodic statements over several
  rows of one account are safe without it:
  - the purge of an account locks its uploads by id, and deletes its unmatched tracks and expired sessions under the
    account lock;
  - ending the sessions of an account (a new password, a deactivation) takes no such lock, but reads the rows as
    stored, like the purge: the only index either can use is on the account alone, which keeps equal keys in the order
    of the table, and no session is updated. The admin sessions, the same. An index with a second column, or an
    `UPDATE` of a session, ends this.

  `test_writer_pairs.py` does not see two statements that take the same rows in different orders: a new sweep has a
  test that holds one of its rows (`test_worker_crons.py`).
- **Why the ascending order is not enough.** An ingest holds its own recording and then, settling, locks
  neighbours that may have a smaller id. The account lock is what keeps it apart from the other paths
  that hold several. A path that holds one recording needs neither: it waits for nothing the others hold,
  as long as the tag catalog comes first. Merging and deleting a tag write its row last:
  who registers a tag holds no recording while waiting for that row. An `UPDATE` or a `SELECT` with no order
  locks rows as it reads them, by index or not, so several recordings are always locked by
  `lock_recording_rows` first. These write without locking the recording, and ask for none after what they
  lock: changing a field's kind and deleting a field (the account lock, the field, then its values, always the
  field first), any other edit of a field (its row, after the account lock when the request names a kind), the status of a summary while its
  job runs (the summary alone), a track before its close (its own rows), removing one voice sample (its row
  alone) and turning the voice samples off (the user row, then the vectors, the samples and the pending
  suggestions). An ingest that writes shares that user row, after its recording and job, and a confirmation of who
  speaks after its recording, before they touch any of those three, so each waits for the opt-out there, or the
  opt-out for it ([identificacao-por-voz.md](identificacao-por-voz.md)).
- **Forgetting a voice** takes the account lock, then the recordings where the person speaks or has a sample or
  a suggestion (`voice.heard_in`), then deletes. A retranscription being saved is waited for, and what it wrote
  of that voice is forgotten too.
- **Matching runs before the recording lock.** The captions are compared with the speech first, then
  the recording is locked and the mark, the speakers and the revisions are read. An edit does not wait
  for the comparison; made during it, the track only suggests, and the comparison runs again under the
  lock, because the edit may have moved the speech to another speaker. An ingest holds its own recording
  for its whole transaction, matching included. The other paths that take the account lock wait for a
  whole apply: 0.2 s for a one-hour call, 4 s for the largest track (20,000 turns over 20,000 segments).
- **No file is read from the storage under a lock.** An ingest reads the transcript, and the embeddings when
  they may be kept, before the account lock: the bucket has no time limit of its own, and a slow one would stop
  the account's other writes. Under the lock it asks again whether the job of that revision is still open,
  which makes what it read current (each revision has its own keys), and whether the voice switches are still on.
- **Settling (`settle`).** Every event that changes what a track may match runs it for its period: a
  closed track, an upload, an ingest, a split, a recording deleted, and both the old and the new period
  of a changed date. It may name the speakers of any recording near the period, not only the one of the
  event: it raises that transcript's `revision` and releases its chain when it was waiting for names, and
  the caller enqueues the released chains after the commit (`queue.resume_chains`, bounded; what a silent
  Redis loses, `resume_pipelines` puts back). Only the ingest answers for the recording it writes. What a
  track already wrote in a recording it leaves (title, links) stays.
- **Matching.** A recording qualifies when its interval, widened by 120 s of clock tolerance, shares
  at least half of the shorter interval. The time shared without the widening ranks them (widened
  only when nothing overlaps without it), and a second candidate with at least 80 % of the best makes
  it ambiguous: no match. A recording whose date is the upload time (`recorded_at_source`
  `upload`) is never matched, nor one whose latest job failed with `hash_mismatch`: the client sends that
  audio again. Closed tracks around a recording or a new track are matched again each
  time, so which arrives first does not matter.
- **Delay.** Captions lag behind the speech and clocks differ: per track, the shift within ±120 s
  that best explains each name by one speaker is estimated (`delay_ms`) before turns are compared.
  Only the 100 names that talk most are looked at, so a track cannot ask for unbounded work.
- **Speaker names.** Once per transcription revision, and only once the job succeeded. Only a
  speaker with no person and the default label (`Locutor N`) is named; the winning name needs 5 s
  and half of the speaker's speech inside the call. A name equal, ignoring case, accents and
  spacing, to exactly one person, who is not already in the transcript, and that won one speaker
  only, links it with `auto_score` = that share, so it never feeds a voiceprint; any other is only
  `suggested` in the track's `speakers`. Two voices under one name (a meeting room) are never
  merged. The track never overrides what a person did: once a person edits who speaks in the
  recording (renames, links, unlinks or replaces a speaker, merges speakers, moves a segment to
  another one, splits a segment between speakers, or deletes a person who spoke there), every
  track only suggests there, writing no person and no label. The mark is one per recording
  (`recordings.speakers_edited`), outlives retranscriptions and goes to both parts of a split.
  Automatic writes never set it, nor do text edits, renaming a person or declining a voice
  suggestion. The accepted cost: in an edited recording the track suggests instead of naming, also
  for speakers nobody touched. The linking happens before the `speakers` step asks whether someone is missing, and a
  track closed later releases a chain that was waiting.
- **Title.** A title the person neither wrote nor accepted takes the track's, with origin `auto`
  (from the track sharing most with the recording); `fill_fields` then leaves it, and the agenda
  type's pattern uses it as the subject.
- **A person's decision on a name** (migration 049, `meeting_names.py`). Accept and refuse take the
  recording `FOR NO KEY UPDATE` before reading anything, like an edit or an apply, and accept only
  what is still open: the current revision, a speaker with no person and the default label, a name
  not refused. `recordings.refused_meeting_names` holds the refused names, compared ignoring case,
  accents and spacing: by name and by recording, because speaker ids do not survive a
  retranscription. An apply reads it under the lock and neither links nor reports such a name, and
  both parts of a split get it. Voice identification does not read it. `speakers.meeting_name` is the caption name a person or label came
  from, is kept with the link across retranscriptions, and is what an unlink refuses; any change of the
  speaker's person drops it, as the choice is then the person's. A name accepted with no person does not
  survive a retranscription, like a typed one: it is suggested again. A split carries no name or link to
  its parts.
  `Speaker.from_meeting` is that mark on a link still automatic (`auto_score`).
- **Where the title came from** is computed on read: the value's origin is `auto` and the title is
  still the one of an applied track of the recording. It is `false` when the agenda type's pattern
  rewrote the title or the track was deleted.
- **Two calls in one recording.** `GET /recordings/{id}/meeting-tracks` reports `split_at_ms` on
  each later track that does not overlap the previous one: the middle of the gap, when both parts
  keep 30 s. It is computed on read and nothing is cut without the user. A split releases the
  tracks before deleting the original, so each part finds its own.

## Library

- `GET /recordings` is the library of the week, the month and the list: `from` (inclusive) and `to`
  (exclusive) over `recorded_at`, with the index `recordings_owner_recorded_idx (owner_id,
  recorded_at, id)`, and `sort` `created_desc` (default), `recorded_asc` or `recorded_desc`. The cursor
  is the position `(chave do sort, id)` (sort key, id): it holds only for the `sort` that generated it. The week and the month ask for
  `limit=200` and follow the cursor.
- **Repeatable filters:** OR between values of the same filter, AND between different filters.
  `kind`, `status` (`processing` is `queued` with the worker reporting progress, refined after
  the query), `tag` (`tags && :tags`), `collection` (`collection_ids && :ids`), `person`
  (`EXISTS` on a transcript speaker linked to one of the people) and `field=<field_id>:<valor>`. In
  `field`, each field is a filter: values of the same field by OR, different fields by AND; text
  and choice compare the value, list accepts one of the items (`value @> [valor]`), and title and tags, which
  are built in, compare `recordings.title` and `recordings.tags`. A field the account does not have
  finds nothing; `field` without `:` → 422.

## Deletion

- `DELETE /recordings/{id}` deletes the recording row and leaves the rest to the cascading FKs:
  transcript, segments, speakers, embeddings, voice samples, summary versions, adjustment
  chat, markers, field values and pipeline steps. A job still in the queue (`summarize`,
  `summary_chat`, the per-agent steps, `ingest_transcript`) finds the row deleted and ends
  with no effect.
- **Deletion queue on the bucket** (`storage_deletions`, migration 024, no RLS and no GRANT to
  `eclume_app`). `AFTER DELETE` `SECURITY DEFINER` triggers enqueue, in the same transaction as the
  `DELETE` (and the cascade): from `recordings`, the `audio_key` and the prefix `recordings/{id}/`; from
  `in_progress` `uploads`, the multipart abort. So the route, the MCP tool and account
  deletion cover everything without touching S3 after the commit. Ingestion enqueues the
  revision's `speaker_embeddings.json` in its own transaction (biometrics only in the database).
- **Drain** (`drain_storage_deletions`, minute cron, `unique`, worker of `eclume:default`): up to
  100 due rows with `FOR UPDATE SKIP LOCKED`; deletes the key, lists and deletes the prefix, aborts
  the multipart (`NoSuchUpload` = done) and removes the row. A failure adds to `attempts`, stores `last_error`
  and postpones (1 min doubling up to 1 h). It never gives up: a stuck row is the signal for observability.
- **Reconciliation** (`reconcile_storage`, Sunday 04:00, `unique`): enqueues every object of
  `users/`, `orgs/` and `recordings/` older than 24 h whose key no table owns (`recordings.audio_key`,
  `agent_files.storage_key` and `uploads.audio_key` under `users/` and `orgs/`; or whose `recordings/{id}/`
  has no recording), and every multipart older than 24 h with no
  `in_progress` upload with that `s3_upload_id`. The margin covers a `complete` not yet committed. It also
  queues, whatever their age, the `speaker_embeddings.json` of an account that stopped keeping samples, and every one while voice identification is off on the platform, as both switches are on that day (the limit
  is in [identificacao-por-voz.md](identificacao-por-voz.md)).
- **Minimum retention** (`purge_expired`, daily): user and admin sessions expired for more than
  1 day and terminal uploads (`completed`, `deduplicated`, `aborted`, `expired`) older than 30
  days. An app that resumes after that gets 404, opens another upload and falls into dedup by hash.
  `api_tokens` stay: the user sees the revoked ones. One transaction per account, and one more for the admin
  sessions: an account whose purge fails keeps its rows for the next night and does not stop the others, the log
  counts only what was committed, and the job ends as failed. The unmatched tracks go in the same pass.

- **Audio retention** (`audio_retention.py`, cron `purge_audio` daily at 03:50, `unique`). Each
  account sets `users.audio_retention_days` (1 to 3650; `NULL` is off, the default) through
  `GET`/`PATCH /me/audio-retention`; the admin sets one ceiling, `platform_settings.retention.
  audio_max_days` (`NULL` is none). The window in force is `min(user, ceiling)` when both exist,
  the user value without a ceiling, and none when the user value is `NULL`: the ceiling only caps
  user values and never deletes anything for an account that left retention off. A value above
  the ceiling is stored as typed and capped on read, so raising the ceiling needs no action from
  the user. The age is `recordings.created_at` (when the server received the audio), never
  `recorded_at`, which the user controls.
- **The purge** selects due recordings under the system role and, per recording, in one short
  transaction under a row lock re-checks the predicate (so a job that appeared meanwhile is
  honoured), sets `audio_key = NULL`, `listening_audio_key = NULL` and `audio_deleted_at = now()`
  together (CHECKs keep the three in agreement: no audio key and no rendition once deleted) and
  inserts the original's key and the rendition key of every `transcription_jobs` revision of the
  recording (`recordings/{id}/r{revision}/listening.ogg`, deterministic) into `storage_deletions`,
  so a rendition a failed ingestion or a reaped job never stored in the row is purged too; the
  existing drain removes the objects and retries until the bucket lets go (deleting a key that
  never existed is harmless). A recording with a `queued` or `running` job is skipped until the next
  run. Only the audio goes, the original and its listening rendition (the same personal audio):
  the other derived artefacts under `recordings/{id}/`, the transcript, summary, chat, markers and
  voiceprints stay. Deleting the recording already takes the rendition with the `recordings/{id}/`
  prefix. A retranscription replaces the rendition key: the ingestion queues the previous
  `listening_audio_key` into `storage_deletions` in the same transaction (when it is set and differs
  from the new one), so a previous revision's rendition never outlives the purge even when the cleanup
  after the commit failed. The weekly `reconcile_storage` queues every `recordings/{id}/r{n}/listening.ogg`
  object older than 24 h of a recording whose `audio_deleted_at` is set (a purged recording keeps no
  rendition), so copies left behind before the rule are swept; a recording whose audio is retained
  is never matched, and no other artefact under `recordings/{id}/` is touched.
  A rendition a late worker uploads after the purge is queued at once: an ingestion or a failure
  message that finds no open job for a recording with `audio_deleted_at` set inserts that revision's
  `listening.ogg` into `storage_deletions`, so the weekly pass is only the backstop. The purge reads
  the open job in a statement of its own after it holds the row lock, so a retranscription that
  committed while it waited is honoured.
- **A recording without audio** is the single state `audio_deleted_at IS NOT NULL`, exposed as
  `Recording.audio_deleted_at`. Both audio routes (`GET /recordings/{id}/audio` and the signed
  media URL), for either variant, answer `410` with code `audio_deleted`, and
  `Recording.listening_audio` is `false`; `start_next_revision` refuses with `409`
  `audio_deleted`, which covers retranscribe and the retry of a failed job; the voice
  identification adds no sample from it (see identificacao-por-voz.md). Every reader of
  `audio_key` treats `NULL` as gone.

## People, collections and transcript editing

- **People belong to the user** (`people`, owner policy), with `people:read`/`people:write` on the
  PAT. E-mail unique among the user's people (`(owner_id, lower(email))`): 409 on creation, 422
  on `email` in the `PATCH` (which does not declare 409). `sort_name = lower(eclume_unaccent(name))` orders the
  directory and serves `q` by prefix of the name, of any word of the name or of the e-mail; cursor
  `(sort_name, id)`. `eclume_unaccent` is `unaccent` with a fixed dictionary, `IMMUTABLE`, so it fits
  in a generated column.
- **Speaker ↔ person** through the composite FK `speakers (person_id, owner_id) → people (id, owner_id)` with
  `ON DELETE SET NULL (person_id)`: a link to a person of another account is impossible in the database, and
  deleting the person only unlinks the speakers (the `label` stays). `transcript_count` and `last_seen_at`
  count the user's transcripts. Renaming or deleting the person bumps the `updated_at` (not the
  `revision`) of every transcript in which they speak, through the trigger `eclume_touch_person_transcripts`.
- **Voice:** the person stores no consent; acceptance of the notice at sign-up replaces it. Samples,
  comparison, suggestions and forgetting the voice are in
  [identificacao-por-voz.md](identificacao-por-voz.md).
- **Transcript editing** — speaker `PATCH` (`label`, `person_id`), `POST .../speakers/merge`
  and segment `PATCH` — with `transcripts:write`. Every edit bumps `revision` and `updated_at`.
  Linking without a `label` uses the person's name; a nonexistent person or one of another account → 422 on
  `person_id`. Merging deletes the source speakers and their voiceprints and recomputes
  `talk_ms`; correcting the text discards `words` and reindexes the `tsv` (generated column).
- **Segment split** — `POST /transcripts/{id}/segments/{segment_id}/split` (2.37.0), with
  `transcripts:write`, splits a segment before the word `at_word` of its `words` (1 to
  `len(words) - 1`). The pure partition (`transcripts.split_parts`) keeps each part's words, joins
  them by one space as its text and averages their `confidence` (the segment's when none carries
  one). The outer edges never move: the first part keeps `start_ms`, the second `end_ms`, and the
  inner edges come from the last and first timed words of each side (words with `null` times do not
  count). The first part keeps the segment's `segment_id` and `position`; the second takes the
  smallest free `<segment_id>-<k>` (k ≥ 2) at `position + 1`, later positions shift by one, and the
  new row copies the segment's `owner_id`. The route locks the transcript row `FOR UPDATE` before it
  compares `base_revision` with `revision`, so two splits or a split and a retranscription's ingest
  serialize; a stale one is 409 `transcript_changed`. A segment without `words` (a corrected text
  discards them), a side without a timed word or an unknown speaker is 422, and no refusal writes
  anything. Then `recompute_talk` over the segment's and both parts' speakers (the gap between the
  parts leaves `talk_ms`), `bump_revision`, and the speaker-naming release with the chain resumed
  after the commit, as in the merge. `eclume_app` gains `INSERT` on `segments` for it (migration
  044); the owner policy bounds the insert. A retranscription discards splits like any other edit.
- **Collections belong to the user** (`collections`, owner policy). `recordings.collection_ids`
  stays an array: the API only accepts ids of the user's own collections (422 on `collection_ids`, in
  `PATCH /recordings` and in `POST /uploads`, which applies them on `complete`), deduplicates, and deleting the
  collection removes it from the recordings (`array_remove`), bumping their `updated_at`. An id the recording already
  has and whose collection no longer exists (left by a race of before spec 910) never refuses an edit: the next write
  of the collections, or a split, leaves it out. No migration removes them. `recording_count`
  counts the user's recordings. `GET /tags` aggregates `unnest(tags)` of the user's recordings.

## Full-text search

- Config `eclume_pt`: a copy of `portuguese` with `unaccent` before `portuguese_stem`, so
  "liderancas" finds "lideranças". `segments.tsv` is a generated column `to_tsvector('eclume_pt', text)`
  with a GIN index.
- `GET /search` runs under RLS. With `q`: `websearch_to_tsquery('eclume_pt', q)` (quoted phrase,
  `-exclusão`), joined with `eclume_segment_matches(tsquery)` to use the GIN, ordered by `ts_rank_cd`
  desc, then `recorded_at` desc and the position of the utterance. With only `person`: the person's utterances in
  chronological order, `rank` 0. Neither `q` nor `person` → 422. Filters `person`, `from`/`to` (`recorded_at`),
  `tag`, `collection` and `field` combine with either mode.
- `field=<field_id>:<valor>` (repeatable) has the library's semantics: OR within the same field, AND between
  fields, list by item, title and tags like the built-in ones. The predicate is a single one,
  `fields.field_filters`, over `recordings`, used by `GET /recordings` and by `GET /search`; the
  field is read under RLS, so the `field_id` of another account finds nothing.
- `highlight` = `ts_headline` with `HighlightAll` and sentinel markers (`\x02`/`\x03`, removed
  from the text beforehand); Python escapes the text and only then swaps the markers for `<mark>`/`</mark>`.
  No other HTML reaches the client.
- Cursor = opaque offset (`encode_position`): ranking in `real` gives no stable keyset.
- Measured (240 thousand segments, the host's pg16): a rare term 14 ms through the function against 956 ms for a direct `@@`
  under RLS; a common term (24 thousand passages) 217 ms against 457 ms.

## Tests

- Real Postgres, Redis and MinIO, from `deploy/docker-compose.test.yml` (project `eclume-test`,
  ports `127.0.0.1:25532/26479/29100`, data in `tmpfs`), which `server/tools/with_test_services.py` brings up for one
  command and takes down ([monorepo.md](monorepo.md#support-services--deploydocker-composedevyml)). Each test
  session creates a migrated database and a bucket and clears a Redis database. Without the services, the server
  tests **skip**; with `ECLUME_TEST_REQUIRE_SERVICES=1` (CI), their absence **fails**.
- **Several test sessions share the services**: the workers of pytest-xdist in the `python` pillar and any other
  run that reaches the same ports. `eclume_server_testing/harness.py` keeps them apart, and `test_harness.py` proves it:
  - Redis: worker `gwN` takes database N+1, and a run without xdist takes 1. The session claims it with a
    key in database 0 while its connection is open; if another live session has it, it takes the next free
    one. The claim of a killed run is void.
  - Postgres: a role belongs to the whole cluster, and the migrations write roles. A test calls `migrate`
    from the harness, which lets one session migrate at a time, never the one of `eclume_server.db.migrate`.
  - Pub/sub ignores the Redis database number, so the dictation channels carry the session's name.
  - A query over `pg_stat_activity` or another cluster-wide catalogue filters by `current_database()` or by
    the PID it blocks.
- **What nearly every test pays is made cheap in the helpers, never in the product.** A test account costs a password
  hash and a sign-in, and each helper call may open a connection, so the harness swaps the argon2 hasher of
  `security.py` for one of minimal cost, stores the password of the test role for one SCRAM iteration, and has the
  burst workers look at their queue every 0.01 s. What a swap hides needs one test of the product's own value:
  `test_auth.py` pins the argon2 parameters with `PRODUCT_HASHER`. A resource kept open between tests (a connection,
  the SQL text of a statement) never carries what another test wrote.
- **A wait ends on an event, not on a guess of how long it takes.** Where the time itself is what the test proves and
  nothing but timers runs, the loop takes its time from a clock that jumps to the next timer (`_JumpingClock` in
  `test_redis_outage.py`): the product's real limits, in no time, in an order no stall of the machine changes.
- **Conformance:** a response hook on the `TestClient` validates every `/api/v1` response against
  `contracts/openapi-v1.bundled.yaml` with the objects closed (`strictify`): declared status,
  required headers and body. A test checks that the implemented routes are exactly the contract's operations.
  The `client` fixture loads the contract before it opens the app: reading it takes about 1 s, and simultaneous
  first responses would each read it, so a test that times its first requests would measure that too.
- **Isolation** is proven through the API and through direct SQL under `eclume_app` between two accounts, on every
  content table (`test_isolation.py`); search has its own: it never returns a segment of another
  account, not even through the GIN function (`test_search.py`).
- **The platform is a single one in the test session's database.** A test that changes settings,
  secrets or providers uses the `platform` fixture (`admin` already uses it), which returns the platform
  to the migration defaults before and after. `make_user()` creates the account with the seeded agenda types and fields;
  `admin` opens the session of a new admin account.
- **A migration that transforms data** has a test on the previous format: `test_migration_008.py`
  applies up to 007, seeds the database as 007 stored it and checks what 008 preserves and removes.
- `eclume_server_testing.fakes.transcribed(api, settings, **campos)` uploads an audio and runs both
  workers: it returns the recording already with the 3-speaker transcript of the contract fixture.
- Running in parallel with another suite on the same host, bring up the compose with its own project and ports
  (`ECLUME_TEST_PG_PORT`, `ECLUME_TEST_REDIS_PORT`, `ECLUME_TEST_MINIO_PORT`) and point
  `ECLUME_TEST_DATABASE_URL`, `ECLUME_TEST_REDIS_URL` and `ECLUME_TEST_S3_ENDPOINT` at them.
- The transcription cycle runs with the fake GPU worker (`eclume_server_testing/fakes.py`) and the real CPU
  worker. An `arq.Worker` keeps the current loop when it is born: create it inside the loop that runs it.

```bash
ECLUME_TEST_REQUIRE_SERVICES=1 python3 server/tools/with_test_services.py uv run pytest server/tests
uv run eclume-server migrate
uv run eclume-server admin create --email admin@exemplo.com.br --name "Admin" --password-stdin
uv run uvicorn eclume_server.app:create_app --factory
uv run eclume-server worker
uv run arq eclume_server.worker.WorkerSettings
uv run arq eclume_server.worker.AgentWorkerSettings
```
