# AGENTS.md — eclume

Language: en — the contract is /docs/standards/agents/communication.md

Self-hosted institutional transcription service. This file is the operational pointer agents
load; durable knowledge lives in `docs/`.

## Operating this repo

Monorepo with one pillar per top-level folder; the layout and the reason for each command are in
[docs/standards/code/monorepo.md](docs/standards/code/monorepo.md). The Python environment is
managed by `uv`; always use `uv run` for Python commands.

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
cargo fmt --manifest-path desktop/Cargo.toml --all --check
cargo check --manifest-path desktop/Cargo.toml --workspace
cargo clippy --manifest-path desktop/Cargo.toml --workspace -- -D warnings
cargo test --manifest-path desktop/Cargo.toml --workspace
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
bash deploy/deploy.sh --plan --context gpu-host
bash deploy/deploy.sh --context gpu-host
cq knowledge validate
```

- CI, the host gate (`eclume/gate`, which clears deploys and releases) and the pillars are in
  [docs/standards/code/monorepo.md](docs/standards/code/monorepo.md). Rust/Tauri never builds on
  this workstation: the `desktop`, `mobile`, `android` and `windows` pillars run on the host gate.
- Dependency changes update the pillar's manifest and lock together.
- Host and production (`192.168.15.199`, `docker --context gpu-host`, `https://192.168.15.199:8443`):
  [host-setup.md](docs/project/host-setup.md), [deploy-producao.md](docs/project/deploy-producao.md).
  This workstation has no GPU.
- Author every new artifact — doc, comment, identifier, commit, PR, spec — in English; existing
  pt-BR prose is being translated for the open-source release.

## Where knowledge lives

Knowledge does not live in this file; it lives in the OKF bundle under [docs/](docs/index.md).
Point to the source instead of duplicating its prose.

**Resolving a term.** Check the [glossary](docs/glossary.md) first: `grep -i '<term>' docs/glossary.md`.

- [docs/standards/](docs/standards/index.md) — the repository's current contracts and conventions.
- [docs/concepts/](docs/concepts/index.md) — generic concepts the project relies on.
- [docs/vision/](docs/vision/index.md) — direction with no operational deadline.
- [docs/project/](docs/project/index.md) — the repository's manual: market references and the host runbook.

The specs workspace is the GitHub backend (`holetz/eclume`); drive it with `/quenching-specs` and
change knowledge with `/quenching-knowledge`.

## Agent etiquette

- **Every development request goes through a spec**, run as far as the request authorizes: a
  change request means develop, execute, conclude and open the PR without asking. Merge and deploy
  run only when the human declares autonomy in the request itself.
