---
type: standard
title: Monorepo layout and commands per pillar
description: Each eclume pillar sits at the root with its own toolchain — uv workspace (server, worker-gpu, engines), npm in web/, cargo workspace in desktop/ and the mobile app in mobile/ (npm and its own cargo workspace that uses the desktop crates), the browser extension in extension/ (npm) — and these are the build, lint and test commands that CI, the host gate and the specs use.
resource: pyproject.toml, web/package.json, desktop/Cargo.toml, mobile/Cargo.toml, mobile/package.json, extension/package.json, .github/workflows/ci.yml, .github/actions/ffmpeg/action.yml, .github/workflows/desktop-platforms.yml, deploy/pillars.sh, deploy/gate.sh, deploy/gate-host.sh, deploy/gate.py, deploy/ci_proof.py, deploy/skips.py, mobile/scripts/android-sdk.sh, web/e2e/flaky-reporter.ts, .githooks/pre-push, .nvmrc, desktop/rust-toolchain.toml, mobile/rust-toolchain.toml, .github/dependabot.yml, deploy/pins.py, .quenching-version, server/tools/with_test_services.py
tags: [code, monorepo, toolchain, ci, gate]
timestamp: 2026-12-26
audience: both
authority: current
source:
  - holetz/eclume#90
  - holetz/eclume#130
  - quenching:specs/440.md
  - holetz/eclume#760
  - quenching:specs/800.md
  - holetz/eclume#41
  - holetz/eclume#2
  - holetz/eclume#113
  - quenching:specs/793.md
  - quenching:specs/813.md
  - quenching:specs/903.md
  - holetz/eclume#125
  - quenching:specs/845.md
  - holetz/eclume#126
  - quenching:specs/806.md
  - holetz/eclume#127
  - holetz/eclume#89
maintainer: holetz
---

# Monorepo layout and commands per pillar

eclume is a monorepo with **one pillar per top-level folder**, each with its own toolchain. There is
no `packages/`: the folder name is the name of the piece in the epic `holetz/eclume#1`.

**The build host is an option, not a requirement.** `remote-run <dir> '<comando>'` syncs the checkout
to the project's build host and runs the command there, to spare a weak workstation. Every
`remote-run` in this standard has its local equivalent: the same command, run in `<dir>` of the checkout
(with the Chrome, Docker or Android SDK it asks for installed). The full path without a GPU and without
the host, with the table of equivalents, is in
[desenvolver-sem-gpu.md](../../how-to/desenvolver-sem-gpu.md).

| Pillar | What it is | Toolchain |
|---|---|---|
| `engines/` | ASR engine interface (`eclume_engines`), shared | uv (workspace member) |
| `server/` | API (`eclume_server`) | uv (workspace member) |
| `worker-gpu/` | ASR worker (`eclume_worker`) | uv (workspace member) |
| `web/` | React + Vite + TS frontend | npm, Node from `.nvmrc` (22) |
| `desktop/` | Tauri 2 app (`desktop/src-tauri`) | cargo (workspace in `desktop/Cargo.toml`) |
| `mobile/` | Tauri 2 mobile app (Android; `mobile/src-tauri`) | npm in `mobile/` and cargo (workspace in `mobile/Cargo.toml`) |
| `extension/` | Chrome and Edge extension (Manifest V3) | npm in `extension/`, bundled by esbuild |
| `contracts/` | OpenAPI v1 and the transcript JSON Schema | — |
| `deploy/` | dev, test and production compose files, server and web images, deploy and backup scripts ([deploy-producao.md](../../project/deploy-producao.md)) | Docker compose |
| `docs/` | OKF bundle | `cq knowledge` |
| `design-system/` | the eclume Design System, exported from Claude Design and versioned: `styles.css` (the source of the three copies of `eclume.css`), components, examples and `sync.py` ([web-design-system.md](web-design-system.md)) | stdlib Python, in `uv run pytest` |

## Python — uv workspace

- The root `pyproject.toml` is a **virtual** workspace (`[tool.uv] package = false`): it declares the
  members `engines`, `server` and `worker-gpu`, the `dev` group (ruff, pytest) and the shared ruff
  and pytest config. Python 3.12 (`.python-version`).
- Each member is a hatchling package with a `src/` layout and tests in `<pilar>/tests/`. `server` and
  `worker-gpu` depend on `eclume-engines` through `[tool.uv.sources] eclume-engines = { workspace = true }`.
- A dependency goes into the package that uses it, in the spec that uses it. A heavy dependency (torch,
  WhisperX, faster-whisper) goes in as an **extra** (`eclume-engines[whisperx]`/`[cpu]`,
  `eclume-worker[gpu]`/`[cpu]`): `uv.lock` resolves it, but `uv sync --all-packages` does not
  install it, and CI and the dev machine stay without torch. Only the GPU worker image installs `gpu`.
- A dependency change writes `uv.lock` with the uv that `required-version` accepts, never with another
  ([a machine outside it](#a-machine-whose-uv-is-outside-the-range)). The floor is 0.11.25 because older
  0.11 releases write other environment markers for the same resolution; raising or widening the range
  starts with `uv lock` compared across the versions it accepts.
- ruff runs with `select = ["ALL"]`; a new ignore goes in with its reason commented beside it, and the
  generated projection in `.design/build/` is left out.
- The pytest `testpaths` include `design-system`: `test_sync.py` fails when a copy
  of `eclume.css` diverges from the source.

```bash
uv sync --all-packages
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

### A machine whose `uv` is outside the range

The range is `[tool.uv] required-version` in the root `pyproject.toml`. A `uv` outside it refuses
`uv run`, `uv sync` and `uv lock`. Do not fix that with `uv self update`: it replaces the
machine's `uv` and can jump past the ceiling. From the repository root, take the range from the file
and run an accepted `uv` from uv's cache, prefixing the whole command:

```bash
UV_RANGE="$(sed -n 's/^required-version = "\(.*\)"/uv\1/p' pyproject.toml)"
uvx --from "$UV_RANGE" uv sync --all-packages --locked
uvx --from "$UV_RANGE" uv run pytest
```

Every other `uv …` command takes the same prefix, and a `uv` called from inside it is the accepted one.

To have a bare `uv` in range in one shell, install it in directories of its own, which leaves the
machine's `uv` where it is. In the same shell as above, which holds `UV_RANGE`:

```bash
UV_TOOL_DIR="$HOME/.local/uv-pinned/tools" UV_TOOL_BIN_DIR="$HOME/.local/uv-pinned/bin" \
  uv tool install "$UV_RANGE"
export PATH="$HOME/.local/uv-pinned/bin:$PATH"  # this shell only
```

The install warns that the directory is not on `PATH`: the `export` line is what this page uses, so
ignore the `uv tool update-shell` it suggests. Removing `~/.local/uv-pinned` undoes the install.

### Server (`eclume_server`)

The server's API and CPU worker; persistence, isolation, authentication and upload are in
[server-nucleo.md](server-nucleo.md). The `server/tests` suite uses real Postgres, Redis and MinIO
from the test compose; without it, those tests skip (CI sets `ECLUME_TEST_REQUIRE_SERVICES=1` so
they never skip).

```bash
ECLUME_TEST_REQUIRE_SERVICES=1 python3 server/tools/with_test_services.py uv run pytest server/tests
uv run eclume-server migrate
uv run eclume-server admin create --email <e-mail> --name "<nome>" --password-stdin
uv run uvicorn eclume_server.app:create_app --factory
uv run arq eclume_server.worker.WorkerSettings
uv run arq eclume_server.worker.AgentWorkerSettings
```

## Web — npm in `web/`

Vite + React + TS, eslint (flat config with typescript-eslint, react-hooks and react-refresh) and
vitest with jsdom and Testing Library. `package-lock.json` is versioned. The API types come out of the
contract through `gen:api` (`src/api/schema.gen.ts`, versioned); the app structure is in
[frontend-web.md](frontend-web.md).

```bash
npm --prefix web ci
npm --prefix web run gen:api
npm --prefix web run lint
npm --prefix web test
npm --prefix web run build
npm --prefix web run budget
```

`budget` runs after the build: the initial JS of `dist/index.html` does not exceed the gzip ceiling of
`web/bundle-budget.json`. `build` also generates the API reference (`dist/referencia-api.html` and
`dist/referencia-api/`) from `contracts/openapi-v1.bundled.yaml`, through `web/scripts/referencia-api.mjs`
([contrato-v1.md](../api/contrato-v1.md#browsable-reference)); it is a separate page, outside
`index.html` and the budget. That is why the build context of the edge image with the web (`deploy/web.Dockerfile` and the
`.dockerignore` beside it) includes the bundle, besides `contracts/fixtures/`. The browser tests stay out of `npm test`: the media conversion
and long transcript ones (vitest browser mode in Google Chrome, Firefox and WebKit; the why and the
fixtures are in [formato-audio-upload.md](formato-audio-upload.md)) and the app's Playwright E2E
against the mock (every scenario in Chromium, the `@smoke` smoke in WebKit and Firefox). They run on the build host or locally, with the same command without `remote-run` (in the checkout, in
`web/` or at the root); the E2E needs the mock
up, and `ECLUME_MOCK_URL` names the port when 4010 is taken.

The browser cache (`~/.cache/ms-playwright`) is shared by every checkout and project of a machine, and `playwright install` deletes the browsers it finds no installation for: `deploy/pillars.sh` exports `PLAYWRIGHT_SKIP_BROWSER_GC=1` outside GitHub Actions, and every install run by hand, the ones in this file included, takes the same variable.

```bash
remote-run web 'npx playwright install webkit firefox && npm run fixtures && npm run test:browser'
remote-run . 'ECLUME_MOCK_PORT=4110 docker compose -p eclume-mock-web -f deploy/docker-compose.mock.yml up -d --wait && cd web && npx playwright install chromium && ECLUME_MOCK_URL=http://127.0.0.1:4110 npm run test:e2e'
```

## Extension — npm in `extension/`

The browser extension ([browser-extension.md](browser-extension.md)): TypeScript with eslint, vitest and
Playwright, bundled by esbuild through `extension/scripts/build.ts`, which Node runs without a compile step. It has only
development dependencies, so `audit` has nothing of it to read. `test:e2e` needs the build and the full Chromium
of Playwright: the headless shell does not run extensions. It starts its own mock server.

```bash
npm --prefix extension ci
npm --prefix extension run lint
npm --prefix extension test
npm --prefix extension run build
npm --prefix extension exec -- playwright install --no-shell chromium
npm --prefix extension run test:e2e
```

## Desktop — cargo workspace in `desktop/`

`desktop/Cargo.toml` is the workspace; the app is in `desktop/src-tauri/` and the static UI in
`desktop/ui/` (HTML, CSS and JS without a bundler, through Tauri's global API). The other crates of the
workspace live in `desktop/crates/`: `audio-capture` (mic and system audio), `recorder`
(mixing, Ogg/Opus and queue), `resampler`, `detect` (meeting detection) and `sync` (upload by
PAT). The recording format and the queue are in [desktop-gravacao.md](desktop-gravacao.md); the
detection and the sync, in [desktop-deteccao-e-sync.md](desktop-deteccao-e-sync.md).
`tauri::generate_context!` reads `frontendDist` and the icons at compile time, so all of them are
versioned.

**Vendored third-party code** goes into `desktop/crates/<crate>` with `VENDOR.md` (origin,
pinned commit, what was brought in and what changed), the original `LICENSE` and, at the top of each
copied or adapted file, the line `fastrepl/anarlog@<sha>:<caminho>`. Updating is porting from
a new commit and replacing the recorded SHA.

On Linux, the build requires `libwebkit2gtk-4.1-dev`, `libayatana-appindicator3-dev`, `librsvg2-dev`,
`libxdo-dev`, `libssl-dev` and `build-essential` (Tauri), plus `libasound2-dev` (mic through `cpal`),
`libpipewire-0.3-dev`, `libpulse-dev`, `clang` (PipeWire bindgen) and `cmake` (embedded libopus).
On the build host, `cmake` comes from `uv tool install cmake`.

```bash
cargo fmt --manifest-path desktop/Cargo.toml --all --check
cargo check --manifest-path desktop/Cargo.toml --workspace
cargo clippy --manifest-path desktop/Cargo.toml --workspace -- -D warnings
cargo test --manifest-path desktop/Cargo.toml --workspace
node --test desktop/opencode-plugin/tests/
```

The `desktop` pillar also runs the OpenCode Desktop plugin's pure logic under Node, with no
dependency and no `npm ci` (`desktop/opencode-plugin/`,
[desktop-interface.md](desktop-interface.md#the-opencode-plugin)): `node --test` over the
`tests/` folder, which Node 22 loads through its `index.js` (requiring every `*.test.js` beside
it), after cargo and before the window UI tests.

## Mobile — npm and cargo workspace in `mobile/`

The mobile app ([mobile-app.md](mobile-app.md)) is Tauri 2 mobile, Android first:

- **UI:** Vite + React + TS in `mobile/ui/src/`, with `index.html` at the root of `mobile/`, the same
  toolchain as the web (eslint, vitest with jsdom and Testing Library) and the faithful copy of the
  DS `styles.css` in `ui/src/styles/eclume.css`. The `package-lock.json` is versioned.
- **Rust:** the `mobile/Cargo.toml` workspace has `src-tauri` (the `eclume_mobile_lib` lib) and
  `crates/core` (`eclume-mobile-core`, without Tauri, testable on Linux), and later the native plugin in
  `plugins/`. The recording and sync crates are those of `desktop/crates/`, through a **path
  dependency**: moving the crates to a common folder would touch the desktop for no gain. The `Cargo.lock` belongs to
  `mobile/`.
- **Android:** `mobile/src-tauri/gen/android/` is generated once by `tauri android init` and
  **versioned** (manifest, gradle and signing are code); `build/` and `.gradle/` stay in
  its `.gitignore`. The SDK, the NDK and the JDK live on the build host
  ([host-setup.md](../../project/host-setup.md#android-environment-build-and-emulator-for-the-mobile-app)), and every
  Android command starts with `source ~/.config/eclume/android-env.sh`.

```bash
npm --prefix mobile ci
npm --prefix mobile run lint
npm --prefix mobile test
npm --prefix mobile run build
cargo test --manifest-path mobile/Cargo.toml --workspace
cargo clippy --manifest-path mobile/Cargo.toml --workspace -- -D warnings
remote-run . 'source ~/.config/eclume/android-env.sh && npm --prefix mobile ci && npm --prefix mobile run tauri -- android build --debug --apk --target x86_64'
```

The x86_64 debug APK (the emulator's) comes out in
`mobile/src-tauri/gen/android/app/build/outputs/apk/*/debug/`.

The CI `mobile` job runs the UI (lint, vitest and build), the cargo workspace on Linux (fmt, check,
clippy and tests; the plugin compiles on Linux through its non-Android side) and a `cargo check` of
`eclume-mobile-core` for `aarch64-linux-android` with the pinned NDK (`28.2.13676358`, installed by
`sdkmanager` and passed in `ECLUME_ANDROID_NDK`), without gradle: it proves the cross-compilation of libopus (cmake and ninja) and
of SQLite. The NDK compiler and linker come in through `CC_aarch64_linux_android`,
`AR_aarch64_linux_android` and `CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER`; on the host,
`android-env.sh` exports them by name, with the NDK `bin` at the end of `PATH`. There is no
`mobile/.cargo/config.toml`: a `CC` by name in it would also apply inside `tauri android build`,
which does not find it in its `PATH`. The release APK comes out of the host, through `deploy/release-mobile.sh`
([mobile-distribuicao.md](mobile-distribuicao.md)), and is proved by the `android` pillar.

## Support services — `deploy/docker-compose.dev.yml`

Postgres with pgvector (`pgvector/pgvector:pg16`), Redis (the Valkey image, `valkey/valkey`) and
MinIO, **every port published only on `127.0.0.1`**: Docker publishes outside ufw.

```bash
docker compose -f deploy/docker-compose.dev.yml up -d
```

`deploy/docker-compose.test.yml` brings up the same three services for the server suite, with data in
`tmpfs` and its own ports (`25532`, `26479`, `29100`), in the project `eclume-test`. A session runs what needs them
through `server/tools/with_test_services.py`, never with a `docker compose` of its own:

```bash
python3 server/tools/with_test_services.py <command>
```

It takes a lock that every worktree of the machine shares, brings the services up, runs the command, takes them down
and exits with the command's code. While another session has them it waits and says which one; the lock ends with the
process, so nobody removes it. Services it did not start are refused and left alone. CI and the host gate do not
use it: a runner has nobody to share with, and the gate has projects of its own.

A waiting session speaks within about two seconds and once a minute, whoever holds the lock: it names the processes
that hold it now or, when it cannot see them, gives the command that does. It never takes the services from them.
The lock file, `/tmp/eclume-test.lock`, is readable and writable by its owner only; one of another user, or a symbolic
link in its place, is refused. Copies of the script in older worktrees share the same lock, so its path and the line
a run writes in it do not change.

The default ports of the test services, and the ones the host gate gives them, stay below 32768, where Linux's
ephemeral range begins: an outgoing connection may hold a higher one, and the services then fail to start
(`deploy/test_compose_test_ports.py`).

## Toolchains, pins and updates

Each toolchain has one source, and everything that runs the pillar reads it:

- **Rust**: `desktop/rust-toolchain.toml` and `mobile/rust-toolchain.toml`, with the same exact version
  (`channel`), `clippy` and `rustfmt` (and the Android targets on mobile). `rustup` reads the file of the folder
  cargo runs from: `deploy/pillars.sh` enters `desktop/` or `mobile/`, CI runs
  `rustup toolchain install` there, and the build image (`desktop/build.Dockerfile`) installs Rust from the
  file and carries the version in the tag (`eclume-desktop-build:<versão>`, likewise `-windows` and `eclume-gate`).
- **Node**: the major in `.nvmrc` (`node-version-file` in the workflows, `engines.node` in the
  `package.json` files, `node:<major>` by digest in the images).
- **Python**: `.python-version`.
- **Tauri CLI**: exact version in `desktop/package.json` and `mobile/package.json`, with a lockfile;
  no script, workflow or Dockerfile runs `npx --yes`.
- **Actions** by commit SHA with the version comment (`uses: actions/checkout@<sha> # v7.0.1`)
  and `runs-on` with the named image (`ubuntu-24.04`, `windows-2025`), never `*-latest`; the Rust of the
  workflows comes from the runner's `rustup`, without a third-party action.
- **External images** (production, dev, test, e2e, GPU and mock Dockerfiles and compose files) by
  `tag@sha256:`: a new image only reaches the host through a digest change in the repository.
- **NDK** `28.2.13676358`, the one in `mobile/scripts/android-sdk.sh`: CI installs it through `sdkmanager` and
  passes it to the `mobile` pillar in `ECLUME_ANDROID_NDK` (the gate mounts the host's).

`deploy/pins.py` (with `deploy/test_pins.py`) fails if any of these pins regresses and
if a directory with a manifest is left without an entry in `.github/dependabot.yml`.

**Updates.** Dependabot opens weekly PRs, grouped by ecosystem and with a wait
(`cooldown`) of 7 days after publication, for uv, npm (`web`, `extension`, `mobile`, `desktop`,
`desktop/ui-tests`), cargo (`desktop`, `mobile`), gradle, github-actions, docker, docker-compose and
rust-toolchain; alerts and security updates are on in the repository. A Dependabot PR
only goes in with `eclume/gate` = `success` on its SHA (`bash deploy/gate.sh <ref>`). A major
(Python, Node, Postgres, Tauri) is decided in its own PR.

**Audit.** The `audit` pillar runs `pip-audit` over `uv export --locked --all-extras`
(with the extras: the `gpu` of `eclume-worker-gpu` is what the GPU worker image installs, and without it
torch, transformers and nltk stayed out of the audit, holetz/eclume#161;
pip-audit reads the export's markers with its own Python, so the pillar also fails when what it audited lacks
torch, as on 3.14, which those markers exclude),
`npm audit --omit=dev --audit-level=high` in `web`, `mobile` and `desktop` and
`cargo deny --locked check advisories` in `desktop` and `mobile`, with tools
of the same pinned versions in the gate image and in the CI job. The pillar covers production
dependencies only, on purpose: `--omit=dev` leaves npm development dependencies (the build and test
toolchain, such as vite) out, so an advisory in one does not fail it; Dependabot alerts are what
reports them. An exception only with a reason and a deadline: `deploy/audit-exceptions.txt` (Python; once expired,
it stops applying), the `[advisories] ignore` of `desktop/deny.toml` and `mobile/deny.toml` (Rust) and
`overrides` in `package.json` (npm). A Rust exception writes `deadline YYYY-MM-DD` in its `reason`; cargo-deny
does not read it, so the pillar fails from that day on, by the same date comparison as the Python ones, until
the exception is removed or the owner renews it. It reads both files as TOML and also fails on an exception
whose deadline it cannot read (no `deadline YYYY-MM-DD` in a `reason`, an impossible date, an entry form
cargo-deny does not document) and on a file it cannot read. Each line of
`audit-exceptions.txt` that matches no finding (id or alias) of a second pip-audit run without exceptions is
warned about; the warning, or a crash of that run, never changes the pillar's result.

## CI and gate — `deploy/pillars.sh`, `.github/workflows/ci.yml` and `deploy/gate.sh`

The proof commands of each pillar live in a single place, `deploy/pillars.sh <pilar>`
(`--list` lists the thirteen: `python`, `contracts`, `web`, `web-browser`, `extension`, `desktop`, `mobile`,
`docs`, `windows`, `audit`, `android`, `claude` and `gpu-e2e`), with `--locked` on uv and cargo, `gen:api -- --check` and
`budget` after the build in `web`, `playwright install webkit firefox` in `web-browser`, `playwright install --no-shell chromium` in `extension` and
`CARGO_PROFILE_DEV_DEBUG=line-tables-only` in the cargo pillars (the `Bus error` at link time; local dev
keeps full debuginfo). The caller prepares the environment — the script brings up no service and reads the
services and the mock from `ECLUME_TEST_*` and `ECLUME_MOCK_URL`. CI and the host call the same script.

**One green, two places.** The status `eclume/gate` on a commit is what clears a deploy or a release, and
only the host publishes it. It is `success` only when every pillar the diff requires is proved, each in the
place that can run it:

| Where | Pillars | Why there |
|---|---|---|
| GitHub CI | `python`, `contracts`, `web`, `web-browser`, `extension`, `desktop`, `mobile`, `docs`, `windows`, `audit`, `android` | they need nothing of ours, and the runners of a public repository are free |
| the GPU host | `claude`, `gpu-e2e` (`GATE_ONLY` in `deploy/gate.py`) | they need the Claude credential and the GPU, which never go to GitHub |

How a commit turns green, with `bash deploy/gate.sh <ref>` or the pre-push hook:

1. the host chooses the required pillars: the proof record of the same tree, the diff since the last green or,
   with `--all`, every one;
2. it asks GitHub about the ones CI runs (`deploy/ci_proof.py --pillars`), and waits while a run of that tree
   is going, with the status `pending` "waiting for CI" and no gate slot held;
3. with all of them proved, it takes a slot and runs `claude` and then `gpu-e2e`, if required, with the status
   `pending` "waiting for the GPU" while production or the other gate has it;
4. it publishes `success` and writes the proof record.

Every other end is a refusal with a status of its own, and in the first four the host runs nothing, so no GPU
time goes to a commit CI did not clear:

| Case | `eclume/gate` |
|---|---|
| a required CI job failed on this tree | `failure`, naming the pillar |
| the job was cancelled, timed out or skipped, or the run around it did not end in `success` | `error` "no proof: … (not proved in CI)" |
| no run tested this tree: none exists after 5 minutes, or the pull request is behind `main` and tested another tree | the same `error` |
| the run did not end in 45 minutes (`ECLUME_GATE_CI_WAIT`), or GitHub did not answer | the same `error` |
| `claude` or `gpu-e2e` failed | `failure`, naming it |
| the GPU stayed busy for 75 minutes | `error` "no proof: gpu-e2e" |

The log of an `error` says what to do: run CI on the commit (`gh workflow run ci.yml --ref <branch>`) and gate
it again. `audit` is the exception to step 2. Its proof lasts one UTC day, so when CI has none of today and
did not fail it, the host runs it.

**`--host`, for when GitHub Actions is down.** `bash deploy/gate.sh --host <ref>` asks CI nothing and runs every
required pillar on the host, with the same status; `--all --host` is the full gate. It took 13 to 29 minutes while `web-browser` still ran beside `python`, and
takes longer since they take turns (not measured yet).

**What a CI run proves** is one rule with two readers, the gate and the `changes` job below
(`deploy/ci_proof.py`). A run of `ci.yml` counts for a commit when all of this holds:

- its head is the commit, or a head the commit merges, and belongs to this repository;
- it tested the git tree of the commit. A `push`, a manual run and the nightly test the tree of their head. A
  `pull_request` run tests GitHub's test merge, which it names only at the end of its title (`run-name`), and
  that merge must have the head as a parent.

Of the results of a job in these runs, skips aside, the one that **started** last decides it, and in a tie the
one that proves nothing. The start of the run does not count: running one job of an older run again restarts the
run and keeps the start of the others. The job is proved only if it and its run ended in `success`, and `audit`
only on the UTC day it ran.

Every attempt of a run counts, not only the latest: the red of the first attempt still decides a job that the
second one skipped, as when `changes` failed or was cancelled in it. GitHub lists only the latest attempt unless
it is asked for all of them (`filter=all`). A job the new attempt did not run is listed again in it, with the
start and the result it had, so it is not a newer result.

A newest result that is not known yet is not replaced by an older one. While a run of the tree has not ended,
no job of it is proved: the gate waits, and the push to `main` runs every job its filter asks for. GitHub lists
a job only once it exists, so an unfinished run does not say which jobs it may still take back. The push run
that asks is itself one of these runs, on its own commit: the one `GITHUB_RUN_ID` names does not count. A push
run that is run again (`GITHUB_RUN_ATTEMPT` above 1) proves nothing: only runs that ended are read, so the red of
its own earlier attempt is not.

The first 100 runs of a head and the first 100 jobs of a run, over all its attempts, are read. When GitHub says
there are more, nothing is proved, and the reason says how many it listed: the gate answers `error` without
asking again, and the push to `main` runs its jobs.

**A fork cannot turn the gate green.** The pull request of a fork runs the `ci.yml` it wants, so nothing such a
run says about itself is evidence:

- only the host publishes `eclume/gate`: the token of a fork's run is read-only, and no workflow has
  `statuses: write`, `pull_request_target`, `workflow_run` or a runner of ours;
- a run whose head is in a fork counts for nothing. Its title comes from the fork's `ci.yml` and could name any
  commit, even one crafted with the right parents and another tree. GitHub fills in `head_repository`, not the
  workflow;
- `ci.yml` has no secret, and the credential, the keys and the host address are in no workflow it runs;
- after the merge, the push to `main` runs the jobs with the `ci.yml` of `main`.

The gate runs the scripts of the commit it proves, on the host and beside its `gh` login. So never gate the head
of a fork's pull request: read it, and gate it only after it is in a branch or in `main` here.

What is left is a change to `ci.yml` or `pillars.sh` that proves less, made by someone who can write here. It is
in the tree proved and in its diff, for the review to see, as `pillars.sh` always was. `deploy/test_gate.py`
fails if a pillar job can end green without its pillar (a condition or `continue-on-error` in the step, a
matrix), if a pillar of the host enters CI, or if a workflow gains one of the permissions or triggers above.

`python` also exercises `deploy.sh --rollback`: `deploy/test_deploy_rollback.py` runs the script for
real (`--plan --rollback` and the refusals for an unknown migration and a missing retained image) in a
throwaway repository, with `docker`, `ssh` and `gh` replaced by stubs on `PATH`. Breaking the
`--rollback` branch of the script fails the pillar; the write branch (bringing up the retained trio) stays proved only by
the host smoke test. On Windows the test skips for lack of a POSIX `bash`.

**The CI jobs.** Independent `ubuntu-24.04` jobs, on `pull_request`,
on `push` to `main`, by hand and nightly (`schedule` at 06:00 UTC), one per pillar of the table above, each with
its own setup (actions, apt, services of
`deploy/docker-compose.test.yml` in `python`, mock in `contracts` and `web-browser`, Chromium
dependencies in `desktop` and `extension`, WebKit and Firefox ones in `web-browser`) and one call to
`bash deploy/pillars.sh <job>`. `web-browser` uses the runner's Google Chrome (`E2E_CHANNEL=chrome`)
and Playwright's WebKit and Firefox, with the system dependencies of `playwright install-deps`
(in the gate, already in `deploy/gate.Dockerfile`); `python` runs with `ECLUME_TEST_REQUIRE_SERVICES=1`, so
the server suite never skips; `desktop` prints `df -h` and `free -m` before cargo.
`windows`, `audit` and `android` use the tools of the gate: `cargo-xwin` compiled by `cargo install --locked`,
`cargo-deny` as a release binary with a checked SHA-256 and `pip-audit`, the three in the versions of
`desktop/build-windows.Dockerfile` and `deploy/gate.Dockerfile` (`deploy/test_gate.py` compares them), and the SDK, NDK and JDK that
`mobile/scripts/android-sdk.sh --build-only` installs, the script that prepares the host. The release binary of `cargo-xwin` does not serve: it is static musl,
and its allocator took 10 to 13 minutes to unpack the Windows SDK, against 131 s for the whole pillar with the
compiled one.

**ffmpeg in CI.** Jobs that need ffmpeg (`python`, `web-browser`) call the local composite action
`.github/actions/ffmpeg`, never an inline `apt-get install`: it restores the `.deb` set from
`actions/cache` and contacts the distro mirror only on a miss, each script bounding itself with `timeout`.
The key carries the runner image version, read from the `ImageVersion` process variable into a step
output (the `env` context does not see it). The `lock` and `partial/` that `apt-get` leaves as root are
removed before the save, which fails on them with only a warning. A slow mirror once ran the `python`
job into its 15-minute ceiling and cancelled it with no test failure; `deploy/test_ci_ffmpeg.py` fails if
an inline install or either cause of a lost cache returns.

**Parallel suite.** The `python` pillar runs pytest with `-n 4 --dist worksteal` (pytest-xdist): in one
process the suite took 751 s on a runner. `ECLUME_PYTEST_WORKERS` sets the number of processes, and the
gate passes the CPUs it reserved for the container. `uv run pytest` by hand stays in one process, because
the flags are in the pillar and not in `addopts`. The processes share Postgres, Redis and MinIO, so what a
test session writes must be its own: how the harness gives each one its database, bucket, Redis database
and channel names is in [server-nucleo.md](server-nucleo.md) §Tests. A test parameter must be the same in
every process (no `uuid4()` or clock in `parametrize`), or the workers collect different lists and the run
stops. When a test fails only in parallel, the fix is the state it shares, never a retry or a group of its own.

**A push does not repeat what the pull request proved.** Most merges bring to `main` exactly the tree the
PR tested. On `push`, the `changes` job leaves out each job that is proved for the pushed commit by the rule
above. One that the PR's filter skipped proved nothing, so the push runs it if its own filter asks for it.
Without an answer from GitHub, or with another run of the tree still going, nothing is proved and the jobs run.
The nightly and a run by hand never look for a proof.

**Caches.** Only runs on `main` save the large ones, and `deploy/test_ci_cache.py` checks that: the rust-cache of
the cargo jobs (`save-if`) and the Windows SDK. A copy saved by a PR is read by that PR alone, and at up to 1.5 GB
each they filled the 10 GB of the repository and pushed out the ones of `main`. When a push has no cargo job
left to run, the nightly is what refreshes the copy.
One set for the current lockfiles takes about 3.4 GB: `desktop` 1450 MiB, `mobile` 983, `windows` 540, `android` 415
and the Windows SDK 66. The SDK has a key of its own, which no `Cargo.lock` changes. `android` caches neither the
NDK (26 to 104 s to install) nor Gradle.

**CI runs only what changed**, for a shorter wait and because the runners at once are limited: a change only
in `.design/`, `.impeccable/` or `.claude/` does not trigger the workflow, and the `changes` job
(`dorny/paths-filter`) turns each job on only when its pillar, or something it depends on, was touched. The
filters are the path map of the gate (`FILTERS` and `TRIGGERS_OF_ALL` in `deploy/gate.py`), and
`deploy/test_gate.py` fails if they differ, because a job CI left out is one the gate would miss.
A documentation-only change (`docs/`, any `.md` outside `deploy/`) or a new quenching pin
(`.quenching-version`) turns on only `docs`; `python` and `web` also
run with `contracts/`, `python` with `design-system/**` and the three copies of `eclume.css`, `desktop` and
`windows` with `web/src/styles/eclume.css` and the help articles, `mobile` and `android` with
`desktop/crates/`. `python` covers each folder of the pytest `testpaths`
with a `<prefixo>/**` glob, and `deploy/test_gate.py` fails, naming the folder, if one is left out of the
filter. Changing `ci.yml`, what proves every pillar in `deploy/`, a lock or a toolchain, or
triggering the workflow by hand, runs every job; so does the nightly, but only when `main` changed since the
last green nightly. Each job has `timeout-minutes`, below the 45 minutes the gate waits. When creating a new
dependency between pillars, add the path to the filter of the job that consumes it and to the map of the gate.

**What a change in `deploy/` runs.** Every pillar, only when the file can change how every pillar is built or
proved. Every file of `deploy/` requires `python`, which runs Ruff and the deploy tests over it, and `docs`, which
fails when a path the documentation cites is gone; some require the other pillars that read them:

| File of `deploy/` | Pillars |
|---|---|
| `pillars.sh`, `gate.py`, `gate.sh`, `context-lib.sh`, `gate-host.sh`, `gate.Dockerfile`, `ci_proof.py` | every one |
| a file or a folder the map does not name | every one |
| `docker-compose.mock.yml` | `python`, `docs`, `contracts`, `web-browser` |
| `audit-exceptions.txt` | `python`, `docs`, `audit` |
| `skips.py` | `python`, `docs`, `claude`, `gpu-e2e` |
| `expected-skips-claude.txt` | `python`, `docs`, `claude` |
| `gpu-e2e.sh`, `gpu-lib.sh`, `docker-compose.gpu-test.yml`, `expected-skips-gpu-e2e.txt` | `python`, `docs`, `gpu-e2e` |
| the others, the README and the `test_*.py` included | `python`, `docs` |

`DEPLOY_NAMED` in `deploy/gate.py` names the files that do not run everything, and the negated glob
`!(a|b|…)` of the two maps takes any other name in the folder, so a new file runs every pillar until someone looks
for what reads it and names it. A line `!file` in the filters would not do: `paths-filter` joins the lines with OR, and that one matches almost
everything. `deploy/test_gate.py` compares the two maps over every file, and fails if a pillar's commands use a file
of `deploy/` that does not require it, or if the map names a file that is gone.

**How long it takes**, measured on 2026-12-23 in five manual runs of every job (the cache was a copy saved for the
measure):

| | Without cache | With cache |
|---|---|---|
| `windows` | 228 and 244 s | 66 s |
| `android` | 434 to 648 s | 394 s, twice |
| `audit` | 35 to 40 s | keeps none |

The other jobs took 6 to 473 s, `python` the longest. The jobs run at once, so a PR that requires all of them
takes as long as the slowest: 8 minutes with the caches and up to 11 without. One of documentation alone takes
about 15 s. On the host the short gate is `gpu-e2e` plus `claude`, which took 30 s on 2026-12-23, on a busy host.
`gpu-e2e` takes 82 to 89 s with the GPU free and its image in the Docker cache, and 506 s when `uv.lock` changed
and the GPU image installs its packages again.

**Documented skips and flaky tests.** The `python` pillar runs pytest with `--junitxml` and passes the report
to `deploy/skips.py`, which compares it with the environment's versioned list (`ECLUME_SKIPS`: `ci`, the
default, or `gate`): `deploy/expected-skips-ci.txt` and `deploy/expected-skips-gate.txt`, one line
`arquivo::teste | motivo` per skip. A skip outside the list fails the pillar, and so does a listed skip that stopped
occurring (the list does not rot). On both sides `python` skips the 3 tests of `test_gpu_e2e.py` and the 3 of
`test_agents_real.py`, which have pillars of their own, `gpu-e2e` and `claude`, with empty lists: a skip there is a
failure. `ffmpeg` is installed in the job so the 9 preprocessing
tests run. On the host (`--host`), `python` also skips the proofs on the production Redis and Caddy images
(`deploy/test_redis_aof_reload.py` and `deploy/test_caddy_body_limits.py`, which need a Docker daemon the pillar
container does not have; they skip only under `ECLUME_SKIPS=gate` and run in CI).
`web/e2e/flaky-reporter.ts` adds to Playwright's `list` reporter a summary of the
tests that only passed on retry and, in CI, one `::warning::` per test; it is a warning, not a failure.

**The `claude` pillar (host only).** The 3 tests of `server/tests/test_agents_real.py`, a summary and the chat with
the real `claude`, required by the same paths as `python`, except in `deploy/` (table above). `gate-host.sh` mounts the host's Claude credential
(`~/.claude/.credentials.json`) read-only in `$HOME/.claude/` and the CLI binary read-only in
`/usr/local/bin/claude`, only in that container: no other pillar sees the credential, and it goes into no
environment variable nor log. The tests spend quota of the host's token and fail the gate if the service
is down.

**Documentation (`docs` pillar).** `cq knowledge validate` (the conformance of the OKF bundle, with the
`cq` of the public repository `holetz/quenching` at the commit in `.quenching-version`: one line, the full SHA and
the tag as a comment. The `docs` job checks it out, and `gate-host.sh` passes it to the build of the gate image;
both refuse anything but a full SHA. To move the pin, change that file alone, which runs only `docs`) and
`deploy/docs_check.py`, which scans `docs/**/*.md`, the
root `.md` files and the pillars' `README.md`/`INSTALACAO.md`: a relative link (or absolute from the
root) to a file that exists and, with `#`, to a heading that exists (GitHub slug); a backticked path
that starts with a top-level folder exists (`:linha` ignored; wildcard, `<`, `{`, `$`, command and
`node_modules` are left out); and the glossary in alphabetical order ignoring case and accents. A cited
path that deliberately does not exist (generated at run time, from another repository, a hypothetical example)
goes into `EXCECOES`, in the script itself, with the reason; an exception that is no longer needed also
fails. External links are not followed. The pillar also runs `cq design build --check`: the projections
of the design front (`.design/build/`, generated from `.design/tokens.json`) are versioned, with the
exception `!.design/build/` in `.gitignore` and out of ruff, and `--check` flags the drift. The form of `source:` is
in [The source list of a front matter](#the-source-list-of-a-front-matter).

**The host side.** `bash deploy/gate.sh [<ref>]` sends the `git archive` of the
commit to the GPU host and runs `deploy/gate-host.sh` there. Each pillar that runs there gets a container of the `eclume-gate:<versão do Rust>` image (`deploy/gate.Dockerfile`, `--cpus 3`,
`--cpu-shares 256`, memory ceiling, `nice`, uid 1000, no Docker socket nor `gh` token), against the services and the mock of the compose project
`eclume-gate-<slot>` (ports `25633`, `26580`, `29201` and `4211` plus the slot, on `127.0.0.1`,
`down -v` at the end; the short gate starts none of them), and refuses with the disk at 90%. Up to two gates run at once, one per slot
(`flock`); inside a gate, up to two pillars run at once, each from its own copy of the tree, and
`gpu-e2e` runs last under a host-wide GPU lock. A cargo pillar (`desktop`, `mobile`, `windows`, `android`)
also holds its target folder, which the slots share, so two gates take turns on it. `web-browser` starts after the
others and never runs beside a `python`, of its gate or of the other: `TranscriptDisclosure.browser.test.tsx` has a
bound of 16 ms, and beside the three processes of pytest it took 18.8. On GitHub each job has a runner of its own.
The status says which pillars are green and how many were waived; the log, with the CI run behind each
pillar, stays in
`~/eclume-gate/logs/<sha>.log` on the host (`bash deploy/gate.sh --status <sha>`). `--pillars a,b` runs
a subset there and never publishes.

**Dates of the extracted tree.** cargo takes a source for built when it is older than the artifacts in the
target folder, and `git archive` dates every file at the commit. A commit older than the last build there
would pass without being compiled. So `gate.sh`, `release-desktop.sh` and `release-mobile.sh` extract with
`tar -m`, and in the gate each pillar's copy is dated again after it holds the target folder, because the
other slot may have built since the extraction. A new script that extracts a tree over a kept cargo target
does the same.

**The gate is proportional.** The host finds the closest green SHA in the commit's
history (`eclume/gate` = `success`, up to 30 commits back), lists the files that changed since it
(`gh api compare`) and `python3 deploy/gate.py pillars --stdin` returns the pillars required by the path
map of `FILTERS`, the same as the `ci.yml` filters, plus `claude` (the `python` paths) and `gpu-e2e`. A change in `deploy/`, in
`ci.yml`, in a lock or in a toolchain (`rust-toolchain.toml`, `.nvmrc`, `.python-version`) runs all of them,
and so does having no findable green SHA (first run, rewritten history) or a truncated diff.
Each pillar outside the diff is waived, not missing: the status only becomes `success` with all the
required ones green, and a diff that touches no pillar (only `.design/`, `.claude/`) publishes `success`
with "no pillar required", so the deploy is never left without a status. The waiver holds by
transitivity (each green proved the whole state at that SHA); `--all` requires them all. The base is the last
green of the gate and not the base of the PR, so when they differ the diff may require a pillar the PR's CI
skipped: the `error` names it, and a manual run of CI, which runs every job, proves it.

**The gate does not prove the same tree twice.** A gate that publishes `success` writes a proof record on
the host, `~/eclume-gate/proofs/<tree>.json`: for each of the thirteen pillars, the commit whose gate took
the proof, the UTC time it ran and where (`host`, or the address of the CI run). A run reduced by the diff takes the pillars it waived from the record of its green base,
and without that record it writes none. The gate of another commit with the same git tree then publishes
`success` naming the commit that proved it, without running, when all of this holds:

- the run publishes and has no `--all`;
- GitHub answers the tree of the commit, and the record is of that tree and covers the thirteen pillars;
- every commit the record names has `eclume/gate` = `success` at that moment;
- the record was written by another commit.

`--pillars`, a waiver (`eclume/gate-dispensa`), an `error` and an inconclusive `gpu-e2e` never write a
record. A `failure` deletes the one of its tree, or every record when GitHub does not say which tree it was, before it
publishes. A record is pruned after 30 days. An empty diff since
the green base is this same case: without a usable record every pillar is required, instead of none.

`audit` depends on the day besides the tree: the deadlines of `deploy/audit-exceptions.txt` and of the two
`deny.toml` count in days,
and new vulnerabilities are published every day. Its proof holds only on the UTC day it ran. After that the
gate proves `audit` alone and reuses the others.

To have the merge reuse the proof of its branch, bring `main` in, push, and gate the branch with
`bash deploy/gate.sh`, not with `--pillars`, which leaves neither a status nor a record. Without `main` in the
branch its PR tests another tree, and neither the gate nor the merge can use that run. A branch without a PR has
no run: start one by hand.

**Superseded SHA.** The pre-push hook passes `--supersedable`: after the lock, if GitHub's `main`
is already ahead of the SHA (`compare` = `ahead`), the host publishes `eclume/gate` = `error`
"superseded by <sha>" and exits without running; the deploy uses the tip, which has its own gate and whose diff
since the last green covers the abandoned SHA. A gate requested by hand (`bash deploy/gate.sh <ref>`)
is never abandoned, and neither is one whose tip is equal, behind, divergent or unreadable (the push still in progress).
On every run the host prunes logs and proof records older than 30 days, build images of another Rust version
(`eclume-gate`, `eclume-desktop-build`, `eclume-desktop-build-windows`, `eclume-mobile-build`) and
abandoned `src-*` trees, and past its cache budget it deletes the cargo target folders, except one another gate
is building in.

**The `windows` and `android` pillars.** `windows` is `cargo xwin clippy` of the desktop for
`x86_64-pc-windows-msvc`, with `-D warnings`. `android`
receives the SDK, the NDK and the JDK of `mobile/scripts/android-sdk.sh`
(`ECLUME_ANDROID_SDK`, `ECLUME_ANDROID_NDK`, `ECLUME_ANDROID_JDK`; on the host read-only, with the Gradle cache in
`~/eclume-gate/cache/gradle`); it compiles the minified (R8) release APK with a throwaway key
of the run, runs `testDebugUnitTest` and `lintRelease` (with `lint-baseline.xml` and `abortOnError`)
of the plugin and the app and checks the JNI bridge through `mobile/scripts/jni_symbols.py` (each
`external fun` of `EclumeCore.kt` with its `Java_…` symbol in the `.so`, through the NDK's `llvm-nm`, and the
class with the native methods in the dex, through the SDK's `apkanalyzer`).

**The `gpu-e2e` pillar (host only, holetz/eclume#158).** It proves the CUDA path (WhisperX and diarization on the
6 GB GTX 1660, `eclume:gpu` queue, MinIO), which no other pillar touches: staging runs the worker on
CPU. Required by a change in `worker-gpu/**`, `engines/**`, `contracts/transcript.schema.json`,
the files of `deploy/` that say so in the table above, and whatever runs every pillar. It needs the host's docker and GPU, so
`gate-host.sh` runs it on the host, outside the other pillars' container: `deploy/gpu-e2e.sh` brings up the
`eclume-gpu-test` compose (its own ports and volumes; the models of `/srv/eclume/models` are
shared), runs the tests of `worker-gpu/tests/test_gpu_e2e.py` with `ECLUME_GPU_E2E=1` in an
`eclume-gate` container with `--network host`, checks the skips against an empty list
(`deploy/expected-skips-gpu-e2e.txt`: a skip is a failure) and tears the compose down with `down -v` on every
path. Before bringing it up, it waits for the GPU to be free (the production worker's `busy`, `gpu_busy` in
`deploy/gpu-lib.sh`, the same as `deploy.sh`'s, and free VRAM above `ECLUME_GPU_E2E_VRAM_MIN_MIB`,
4096) in 30 s loops. The production worker holds its model for up to an hour after a job
(`ECLUME_MODEL_IDLE_SECONDS`, 3600 on the host), so a gate that publishes waits up to 75 minutes and `--pillars` 20;
`ECLUME_GPU_E2E_WAIT` changes both. The limit includes the turn of the other gate on the GPU. Meanwhile the
status is `pending` "waiting for the GPU", the log gives the reason, and the gate keeps its slot. Past the limit, it exits **75**
(inconclusive) without bringing anything up and without stopping production, and the gate publishes `error` "no proof: gpu-e2e", never `success`: whoever reads `eclume/gate` keeps requiring `success`. Apart
from 75, a non-zero exit is `failure`. The 4096 MiB minimum is the test's peak (3876 MiB) plus
headroom, not an empty host: idle, the host already uses ~0.9 GB with the graphical session and the driver holds
~400 MiB that never show as free, so 5120 MiB would leave the pillar inconclusive whenever the
host's desktop was in use (holetz/eclume#159). The minimum goes up when the test's peak
goes up. The first run downloads models and builds the
worker image (~8 GB, cached afterwards). The pillar does not mount the `~/.claude` credentials.

No path that publishes accepts a SHA without `eclume/gate` = `success`: `deploy/deploy.sh`,
`deploy/release-desktop.sh --publish`, `deploy/release-mobile.sh --publish` and
`desktop-release.yml`. The emergency exit is `--skip-gate "<motivo>"`, per invocation, in
`deploy.sh`, `release-desktop.sh` and `release-mobile.sh`:
it waives only the status (clean tree and commit on GitHub are still required) and leaves on the commit the status
`eclume/gate-dispensa` = `failure` with the reason. The release workflow has no waiver.

**Pre-push hook.** `.githooks/pre-push`, enabled once per clone with
`git config core.hooksPath .githooks`, fires `bash deploy/gate.sh --background --supersedable <sha>` for each
update of `refs/heads/main` in the push: the gate runs on the host in the background and the push never waits
nor fails because of it (an unreachable host becomes a warning). Work branches run the gate by hand.
The host's Docker context has no default: `deploy/gate.sh` takes `--context NAME`, else `ECLUME_DOCKER_CONTEXT`,
else `git config eclume.gateContext` (set once per clone, together with the hook activation). When none
resolves, the hook prints an error naming `git config eclume.gateContext <name>` and still lets the push through.

macOS and Windows runners stay out of PR CI; the desktop's Windows-only code
compiles in the `windows` pillar, and the manual workflow
`.github/workflows/desktop-platforms.yml` runs a `cargo check` of the desktop on a real Windows on
demand (`gh workflow run desktop-platforms.yml`). The reason written here until 2026-12-22, that their minutes
cost 2 and 10 times more, was of a private repository. This one is public and they are free, so using them is an
open decision and no longer a cost. The desktop installers come out of the host, through `deploy/release-desktop.sh`; `.github/workflows/desktop-release.yml` is the alternative, by hand only. The process is in
[desktop-distribuicao.md](desktop-distribuicao.md).

### The proof of a spec task before the pull request

The closing gate of a spec is the green CI of the head of its pull request, and `## Validation` names it. The full
`bash deploy/gate.sh` is never the `verify:` of a task: until the pull request exists, the commit is not on GitHub or
no CI run has tested it.

A task names the narrowest command that covers its files and runs in the worktree. Two kinds do not run there:

- **Rust and the APK**, built in CI by rule (`AGENTS.md`): push the branch, run CI on it by hand and read the job.
- **`claude` and `gpu-e2e`**, which no pull request runs: `bash deploy/gate.sh --pillars <pillar>`, which also takes a
  commit that is only local.

### A Rust test shown failing without its fix

The failure is shown in CI, on a throwaway branch: `origin/main` plus the tests, without the fix. Only for Rust, this
replaces the RED proof in a local base worktree, and the spec that uses it declares the push of `red/<id>`.

```bash
git worktree add --detach .quenching/red origin/main
# copy in only the tests: a `mod tests` goes into the file as it is on main
test -f .quenching/red/.git &&                         # a worktree, not a folder of the spec's branch
  git -C .quenching/red add -A &&
  git -C .quenching/red commit -m "RED proof of <id>, never merged" &&
  git -C .quenching/red push origin HEAD:refs/heads/red/<id> &&
  gh workflow run ci.yml --ref red/<id>
gh run list -w ci.yml -b red/<id> -L 1                 # the run
gh run view <run> --json jobs --jq '.jobs[] | select(.name == "desktop") | "\(.databaseId) \(.conclusion)"'
gh run cancel <run>                                    # once that job ended
gh run view --job <job> --log-failed
```

The job is `desktop`, or `mobile` for a test in `mobile/`. It can fail without having run the test:

- `cargo fmt --check` and `clippy -D warnings` come before `cargo test`, which itself ends on a test that does not
  compile. A name the test needs from the fix goes in the throwaway commit with the behaviour of `main` and
  `#[allow(dead_code)]`, or clippy may refuse it as unused.
- `cargo test` stops at the first test binary that fails (spec 640). With tests in more than one, only the
  throwaway commit adds `--no-fail-fast` to the `cargo test` of the pillar in `deploy/pillars.sh`.

**Evidence** is each failed test by name, its assertion or panic, and the exit code of the job, with only the new tests
failing. GitHub deletes the log after 90 days, so the spec keeps it as a `decision:` line, one of the four kinds
`cq specs discover` takes since quenching 13.0.0, which writes it in `## Design`:
`decision: RED: <test> failed without the fix in CI (run <run>, desktop, exit 101): <assertion>`.

**Afterwards** (`rmdir` leaves a folder that holds something else):

```bash
git push origin --delete red/<id>
git worktree remove .quenching/red && rmdir .quenching
```

### The source list of a front matter

`source:` names the specs a document comes from. One id, or a sentence, stays on the line of the key; two or more are a
YAML list, one id per line, ordered by the **last digit of the number, then by the number**:

```yaml
source:
  - holetz/eclume#150
  - quenching:specs/910.md
  - quenching:specs/903.md
```

On one line, two branches that each added their id always conflicted; at the end of a list, or in the order of the numbers,
they still would, because specs built side by side have neighbouring numbers. By the last digit they rarely write at the
same place. `cq knowledge validate` warns above 40 ids.

**When the merge of `main` still conflicts in a `source:`**, and nowhere else in the document, an autonomous conclude does
this instead of stopping. Only the key changes, never the whole file, so what the branch wrote in the document stays:

1. `git merge --abort`.
2. Edit the `source:` key back to what the merge base has, and nothing else, in one commit:
   `git show "$(git merge-base HEAD origin/main)":<document>` prints it. The ids it does not have are the branch's own.
   With a CHANGELOG in conflict too, [its step 2](versionamento.md#where-an-entry-goes) goes in this same commit.
3. `git merge --no-edit origin/main`.
4. Put the ids of the branch back at their place, in a new commit. Right after the merge, `git show HEAD~2:<document>` is the
   document before step 2.
5. Check: in `git diff origin/main -- <document>`, `source:` only gains the ids of the branch, and the rest is what the
   branch wrote.

It holds where the branch only added ids. A conflict in any other line is a real one.
