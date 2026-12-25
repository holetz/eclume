# AGENTS.md — eclume

Language: en — the contract is /docs/standards/agents/communication.md

Self-hosted institutional transcription service; this file is the operational pointer agents load.

## Operating this repo

Monorepo with one pillar per top-level folder; layout and the reason for each command:
[docs/standards/code/monorepo.md](docs/standards/code/monorepo.md). Python is `uv`-managed: always `uv run`.
Where `uv` refuses over `required-version`: [A machine whose `uv` is outside the range](docs/standards/code/monorepo.md#a-machine-whose-uv-is-outside-the-range).

```bash
uv sync --all-packages
uv run pytest
uv run ruff check .
uv run ruff format --check .
npm --prefix web ci
npm --prefix web run gen:api
npm --prefix web run lint
npm --prefix web test
npm --prefix web run build
npm --prefix web run test:e2e
npm --prefix extension run lint
npm --prefix extension test
npm --prefix extension run build
npm --prefix extension run test:e2e
docker compose -f deploy/docker-compose.dev.yml up -d
docker compose -p eclume-test -f deploy/docker-compose.test.yml up -d --wait
ECLUME_TEST_REQUIRE_SERVICES=1 uv run pytest server/tests
uv run eclume-server migrate
uv run uvicorn eclume_server.app:create_app --factory
uv run arq eclume_server.worker.WorkerSettings
uv run arq eclume_server.worker.AgentWorkerSettings
git config core.hooksPath .githooks
bash deploy/gate.sh
bash deploy/gate.sh --status
cq knowledge validate
```

- CI, the host gate (`eclume/gate`, which clears deploys and releases) and the pillars: monorepo.md
  above. Rust/Tauri never builds on this workstation: `desktop`, `mobile`, `android` and `windows`
  (their `cargo` commands included) run in CI (`gh workflow run ci.yml --ref <branch>`).
- The gate takes the CI pillars from GitHub and runs only `claude` and `gpu-e2e` on the host; `--host` runs them
  all there.
- Dependency changes update the pillar's manifest and lock together.
- You may be on the production host itself: before starting, stopping or removing a container, tell which and follow
  [its rule](docs/project/host-setup.md#a-session-on-the-host-itself). Deploy: [deploy-producao.md](docs/project/deploy-producao.md).
- Author every new artifact (doc, comment, identifier, commit, PR, spec) in English; old pt-BR is being translated.

## Where knowledge lives

Knowledge lives in the OKF bundle under [docs/](docs/index.md), not here: point, never duplicate.

**Resolving a term.** Check the [glossary](docs/glossary.md) first: `grep -i '<term>' docs/glossary.md`.

- [docs/standards/](docs/standards/index.md) — the repository's current contracts and conventions.
- [docs/concepts/](docs/concepts/index.md) — generic concepts the project relies on.
- [docs/vision/](docs/vision/index.md) — direction with no operational deadline.
- [docs/project/](docs/project/index.md) — the repository's manual: market references and the host runbook.

Specs: git backend (the `quenching` branch, no GitHub issue mirror) via `/quenching-specs`; knowledge via `/quenching-knowledge`.

## Agent etiquette

- **Every development request goes through a spec**, run as far as the request authorizes: a change
  request means develop, execute, conclude and open the PR without asking; merge and deploy only on declared autonomy.
