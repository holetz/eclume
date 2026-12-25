---
type: project
title: Production deploy on the GPU host
description: How eclume runs in production on the host 192.168.15.199 — the eclume compose project with Caddy on 8443, build on the host daemon through the Docker context, secrets in deploy/.env.prod, a separate admin account and open signup, an internal CA on the clients, a daily cron backup with a tested restore, operation and coexistence with lumea.
resource: deploy/docker-compose.prod.yml, deploy/deploy.sh, deploy/deploy_lib.py, deploy/.env.prod.example, deploy/server.Dockerfile, deploy/web.Dockerfile, deploy/web.Caddyfile, deploy/bootstrap-admin.sh, deploy/backup.sh, deploy/restore-backup.sh, deploy/staging.sh, deploy/docker-compose.staging.yml, deploy/smoke_prod.py, deploy/smoke_mcp.py, deploy/prove-web-prod.sh, deploy/release-desktop.sh, deploy/test_compose_prod.py, deploy/prove-restricted-ca.sh, deploy/test_redis_aof_reload.py, deploy/test_restore_runbook.py, deploy/test_rehearsal_restore.py
tags: [deploy, producao, host, caddy, backup, runbook]
timestamp: 2026-12-25
audience: both
authority: current
source: holetz/eclume#14, holetz/eclume#26, holetz/eclume#28, holetz/eclume#29, holetz/eclume#32, holetz/eclume#33, holetz/eclume#35, holetz/eclume#39, holetz/eclume#60, holetz/eclume#110, holetz/eclume#92, holetz/eclume#101, holetz/eclume#151, holetz/eclume#398, holetz/eclume#477, holetz/eclume#501, holetz/eclume#451, holetz/eclume#797
maintainer: holetz
---

# Production deploy on the GPU host

This is the runbook of the **reference deployment**: the maintainer institution's production, a worked
example to adapt, not a default any script assumes. It runs on the host
`192.168.15.199`, prepared by the [host runbook](host-setup.md), and answers at
**`https://192.168.15.199:8443`**. The generic path, for any server with or without a GPU, is in
[auto-hospedar.md](../how-to/auto-hospedar.md); this page holds the values and choices of this host. The
host is shared with another service on 443 and with the user's personal services, which the deploy never touches.

```
LAN ──► :8443 caddy (tls internal) ─┬─ /api/*, /media/*, /mcp ──► server:8000 (uvicorn)
        eclume-edge                 ├─ /downloads/*           ──► /srv/eclume/downloads (read-only)
                                    └─ rest                   ──► /srv/web (SPA in the image itself)
server ──► postgres · redis · minio ◄── worker (eclume:default and eclume:agents, claude -p)
                         redis ◄──────── worker-gpu (eclume:gpu, WhisperX on the GTX 1660 SUPER)
```

## Stack

`deploy/docker-compose.prod.yml`, project **`eclume`** (containers `eclume-<service>-1`), with eight
long-running services (there were ten before holetz/eclume#151, with `web` and two CPU workers):

| Service | Image | Role |
|---|---|---|
| `caddy` | `eclume-edge:prod` (`deploy/web.Dockerfile`) | the edge: Caddy 2.11 with the SPA build in `/srv/web` and its rules (`deploy/web.Caddyfile`, at `/etc/caddy/spa.caddy`); internal TLS on 8443, the **only published port** |
| `server` | `eclume-server:prod` (`deploy/server.Dockerfile`) | API (`uvicorn`) and the MCP server at `/mcp`, with a healthcheck on `/api/v1/health/ready`; reads the published CA (`/srv/downloads`, read-only) for the `/api/v1/server` descriptor |
| `mdns` | `eclume-server:prod` | `eclume-server announce` (light: only the announcer, no app): announces `_eclume._tcp` on the LAN with the public address and the CA fingerprint; `network_mode: host`, no published port ([server-mcp-e-dispositivos.md](../standards/code/server-mcp-e-dispositivos.md#network-discovery-mdns)) |
| `worker` | `eclume-server:prod` | `eclume-server worker`: the queues `eclume:default` (ingestion, purges, reaper, resume and upload expiry) and `eclume:agents` (agenda type, fields, summaries, chats and previews, with `ECLUME_AGENT_MAX_JOBS` slots, default 2, and `claude -p`) in a single process |
| `worker-gpu` | `eclume-worker-gpu:prod` (`worker-gpu/Dockerfile`, ~8 GB) | ASR and diarization, `max_jobs=1`; exits on its own (code 0) after the idle unload and `restart` brings it back ([worker-gpu.md](worker-gpu.md)) |
| `postgres` | `pgvector/pgvector:pg16` | database; server and CPU worker connect as `eclume_server` (no superuser, DML only) and requests drop to `eclume_app`; the `eclume` superuser is left for `migrate`, the bootstrap and the backup ([server-nucleo.md](../standards/code/server-nucleo.md#database-roles)) |
| `redis` | `valkey/valkey:9.2.2-alpine` | Valkey (BSD-3-Clause), which speaks the Redis protocol: queues and progress, with `appendonly`. The service keeps the `redis` name and the `redis://` URLs; it replaced `redis:7-alpine` in holetz/eclume#324 ([cutover](#one-time-cutover-from-redis-to-valkey)) |
| `minio` | `pgsty/minio:RELEASE.2026-08-04T00-00-00Z` | audio and artifacts (MinIO stopped publishing images); `MINIO_API_STALE_UPLOADS_EXPIRY=192h` keeps an incomplete multipart for 8 days, above the upload's 7, so resumption really works |

One-shots of the `tools` profile, run by `compose run --rm`: `minio-init` (bucket, users and per-service policies), `migrate`
(`eclume-server migrate`, as the superuser, which also enables the `LOGIN` of `eclume_server` with `ECLUME_RUNTIME_PG_PASSWORD`) and `publish-ca` (copies the CA to `/downloads/`).

- **Only Caddy publishes a port.** Docker publishes outside ufw, so Postgres, Redis, MinIO and
  server have no `ports:`. To debug, use `compose exec`.
- **Client-IP premise.** The server runs with `--proxy-headers --forwarded-allow-ips "*"`
  (`deploy/server.Dockerfile`) and `ratelimit.client_ip` uses the `X-Forwarded-For` that arrives. That is
  only safe because Caddy, without `trusted_proxies`, overwrites the header and because only it publishes a port.
  Giving `ports:` to the server, or making Caddy trust a proxy in front, lets anyone forge the IP and
  zeroes the per-IP limits on login, pairing and signup. `deploy/test_compose_prod.py` fails in all three cases.
- **Caddy routes.** `/api/*`, `/media/*` and `/mcp` (exact route) go to the server without stripping the prefix. `/downloads/*` is the
  installers folder ([desktop-distribuicao.md](../standards/code/desktop-distribuicao.md)),
  with `Cache-Control: no-cache` on the manifests and hidden files concealed. The rest is the SPA, from the
  image itself: the compose Caddyfile ends with `import /etc/caddy/spa.caddy`, the `handle` without a
  matcher that only catches what is left. No SPA route may start with `/api`, `/media`, `/mcp`
  or `/downloads`.
- **The SPA rules travel with the image** (`deploy/web.Caddyfile`), and the same file serves
  production, staging and e2e: the SPA's CSP, the API reference's (`/referencia-api.html`, with its own
  `style-src`), the long cache of Vite assets only for the file that exists, the `no-cache`
  of `index.html` and the `no-store` of error responses ([frontend-web.md](../standards/code/frontend-web.md)).
  On its own, the image serves the SPA on port 80, without TLS.
- **`mdns` is recreated after `publish-ca`**, and the deploy check requires that
  `/api/v1/server` carry the fingerprint of the published CA. Multicast (5353/udp on the host
  network) depends on the ufw rule in [host-setup.md](host-setup.md#6-firewall).
- **The Caddyfile is an inline `configs.content`.** With a remote daemon, a `file:` would become a bind
  mount of a path on the workstation.
- **The server and edge images live in `deploy/`,** with `<Dockerfile>.dockerignore` beside them
  filtering the root context. One server image serves the API, the CPU worker, `mdns`, the
  migrations and the CLI. It runs as uid 1000 (`HOME=/home/app`). The native `claude` CLI binary, pinned to a
  version, only goes in with `ECLUME_CLAUDE_CLI=1` in `deploy/.env.prod` (build arg; the image default is
  without the CLI, [server-agentes.md](../standards/code/server-agentes.md#deploy)). This production uses
  `ECLUME_CLAUDE_CLI=1`; `deploy.sh` refuses an env that does not declare 0 or 1.
- **Networks by role** (holetz/eclume#94): `borda` (caddy, server); `dados`, internal
  (postgres, redis, minio, server, worker, `minio-init`, `migrate`); `fila-gpu`,
  internal (redis, minio, worker-gpu); `saida` (worker and worker-gpu, which talk
  to providers, Claude and Hugging Face). The GPU worker does not reach Postgres, the server or the edge.
  `publish-ca` runs with `network_mode: none`; `mdns`, on the host network.
- **Credential per service:** server and CPU worker use `eclume-server` on Redis and MinIO; the
  GPU worker uses `eclume-gpu`, which only reads the audio and writes the artifacts. The MinIO root stays in
  MinIO, in `minio-init` and in the backup; the Redis `default` user is disabled
  ([server-nucleo.md](../standards/code/server-nucleo.md#redis-and-minio-credentials)). To
  debug Redis: `compose exec redis sh -c 'valkey-cli --user eclume-server --pass "$ECLUME_REDIS_SERVER_PASSWORD"'`.
- **Least privilege:** the Python containers (server, workers, `migrate`, `mdns`) run with
  `cap_drop: [ALL]` and `no-new-privileges`; Caddy is left as is, because it listens on a low port.
- **Memory limits** on caddy, server, worker, worker-gpu, redis and minio: the `mem_limit` by
  env `ECLUME_MEM_<SERVICE>` (256m, 768m, 2g, 8g, 256m and 512m) and the `memswap_limit` (memory plus
  swap) by `ECLUME_MEMSWAP_<SERVICE>`, defaulting to 1.5 × the ceiling (384m, 1152m, 3g, 12g, 384m and
  768m). Without the `memswap_limit`, each container would use as much again in swap and `docker stats`
  would understate the real usage. The defaults are those of the holetz/eclume#151 review; the right value
  remains the peak × 1.5 from the 24 h `docker stats` measurement. To
  adjust, set the pair in `deploy/.env.prod` and deploy: `deploy.sh` refuses a
  `memswap_limit` smaller than the `mem_limit`, which `up` would refuse in the middle of the deploy. **Names
  from before the single worker:** `ECLUME_MEM_WORKER_AGENTS` still applies to `worker` while the
  env has no `ECLUME_MEM_WORKER`; `ECLUME_MEM_WORKER_CPU` and `ECLUME_MEM_WEB` no longer apply
  (delete them from the env). Postgres has no ceiling: it gets `oom_score_adj: -800` (the host OOM picks
  another first) and `shm_size: 256m`; `mdns` has none either. A container that exceeds the ceiling dies
  inside its own cgroup and `restart` brings it back. `release-desktop.sh` limits the build to
  `ECLUME_BUILD_MEMORY` (6g), next to the 2 CPUs.
- **CPU weight per role (`cpu_shares`, only counts under contention):** 2048 for whoever serves the request
  (caddy, server, postgres), 1024 for support (redis, minio, worker) and 512 for what can
  wait (worker-gpu, whose heavy work is on the GPU, and mdns). The host's gate, staging and backup
  run with 256.
- **Light, spaced-out healthchecks:** `worker` through the probe `python -m eclume_server.sonda fila
  default agents` (stdlib and the Redis client only) and worker-gpu through the heartbeat, every 60 s; the
  server (`/api/v1/health/ready`), Postgres, Redis and MinIO every 30 s. During `start_period`,
  `start_interval` (1 to 2 s) hurries the first `healthy`, so the deploy's `up --wait` does not
  wait a whole interval; `start_interval` needs Docker Engine 25 or newer.
- **Restart `unless-stopped` and rotated logs** (3 × 10 MB per container): the stack comes back
  by itself after a reboot, with nobody running a deploy.

### Data in `/srv/eclume`

| Folder | Content |
|---|---|
| `pg/`, `redis/`, `minio/` | `eclume-prod-*` volumes (bind) of the database, the queues and the objects |
| `caddy/data`, `caddy/config` | **Caddy's internal CA**: deleting it generates a new CA and forces reinstalling the root on every client |
| `models/` | model cache of the GPU worker |
| `downloads/` | desktop installers, `latest.json` and `eclume-root.crt` |
| `secrets/` (700) | `env.prod`, `hf_token`, `admin-password`, updater keys, Android keystore, `restic-password`, `restic-fora.env` and `restic-rclone/` (the rclone configuration of the off-host destination) — all 600 |
| `backups/` | `restic/` (encrypted repository), `minio/.espelho/`, `pre-deploy/`, `backup.log` and `ensaio.log` |
| `estado/` (700) | `backup.json`, `fora.json`, `ensaio.json` (`ok`, `at`, `detalhe` of each nightly step, read by `watchdog.sh`), `secrets.sha256` and `vigia/` |
| `bin/` | `backup.sh`, `restore-backup.sh`, `staging.sh` and `watchdog.sh`, installed by the deploy |

## Deploy

From the development machine, with the `gpu-host` context of the [host runbook](host-setup.md):

```bash
bash deploy/deploy.sh --context gpu-host --generate-env   # once: deploy/.env.prod with random secrets
bash deploy/deploy.sh --plan --context gpu-host
bash deploy/deploy.sh --context gpu-host
bash deploy/bootstrap-admin.sh --context gpu-host --email admin@example.com   # once
```

The scripts have no default context: they take `--context`, else `ECLUME_DOCKER_CONTEXT`, else
`git config eclume.gateContext` (see [`deploy/context-lib.sh`](../../deploy/context-lib.sh) and
[monorepo.md](../standards/code/monorepo.md)), and refuse when none resolves. This
host has a GPU and comes up without `--no-gpu`. `deploy.sh` uses the Docker context for build and bring-up and SSH (the target comes from the
context's `ssh://` endpoint) for what belongs to the host. In order:

1. Before any write to the host, it refuses a dirty working tree, a HEAD that GitHub does not
   have and a HEAD without the host gate's `eclume/gate` = `success` status (`bash deploy/gate.sh`;
   [monorepo.md](../standards/code/monorepo.md)). It also refuses a HEAD outside `origin/main` or
   that does not descend from the SHA in production (the last one in `deploys.log`), unless `--off-main
   "<reason>"` (test branch; the reason goes into the history) or `--rollback` (rollback), and a
   `deploy/.env.prod` that loses or changes a key of the host's copy (below). `--plan` shows, without
   refusing: the SHA in production and the target, how many commits separate them, the pending migrations, the
   env × host, the busy GPU and the gate. It also refuses with the host disk at 90% or more
   (`ECLUME_DISK_LIMIT`), before and after the build.
2. It creates the folders of `/srv/eclume` and an empty `hf_token` if missing. A missing file in a bind
   mount would become a folder.
3. It stores the copy of `deploy/.env.prod` at `/srv/eclume/secrets/env.prod`, installs the backup scripts
   in `bin/` and the `# eclume-backup` line in the crontab.
4. It builds `server`, `caddy` (the `eclume-edge` image, with the SPA) and `worker-gpu` on the host
   daemon from the `git archive` of the SHA in a temporary directory on the workstation — compose,
   Dockerfiles and scripts are those of the SHA, never those of the working tree (`--services` restricts, and
   `web` still works as the old name of `caddy`; `--no-build` skips). Which images the SHA has and
   which services come up come from its compose (`docker compose config` read by `deploy_lib.py
   topology`). An image that is not built now must already be on the host: the first deploy
   of the edge with the SPA builds `caddy`. The build records
   `ECLUME_COMMIT` (`/api/v1/health` returns it as `commit`) and the `:<sha>` tags beside `:prod`;
   the deploy also tags with `:<sha>` the images it did not build, and each deploy leaves a trio. On
   `worker-gpu` only the tag changes: with identical code, the cache returns the same image and the container is not
   recreated.
5. **Busy GPU:** it waits for the heartbeat's `busy` to drop up to `--gpu-wait` (30 min); at the end, it refuses,
   unless `--interrupt-gpu`. SIGTERM drains (the worker finishes the current job).
6. With a pending migration, it writes `pg_dump -Fc` to `/srv/eclume/backups/pre-deploy/` before
   `migrate`; `restore-backup.sh --database <dump> --confirm` restores only the database from it.
7. `up --wait postgres redis minio` → `run --rm minio-init` → `run --rm migrate` →
   `up --wait server worker worker-gpu` → `up --force-recreate --remove-orphans --wait caddy`.
   The one-shots stay out of `--wait`, which treats exit 0 of a service nobody expects as a
   failure. Caddy is always recreated because compose does not recreate a container when only
   `configs.content` changes. The CA is in the volume and survives. Redis is the other service whose
   config (the ACL) is inline: `deploy.sh` stamps the hash of that config in its `org.eclume.config-hash`
   label (`deploy_lib.py config-hash`), so a changed ACL recreates it, and right after the infrastructure
   is up it subscribes as `eclume-gpu` to `eclume:gpu:dictation*` and stops the deploy on `NOPERM`
   (holetz/eclume#451). With the new edge up,
   `--remove-orphans` removes the containers of services the SHA's compose no longer has: on the
   first deploy of holetz/eclume#151, `web`, `worker-cpu` and `worker-agents`.
8. It publishes the CA at `/srv/eclume/downloads/eclume-root.crt`, appends a line to
   `/srv/eclume/deploys.log`, applies the retention, prunes the BuildKit cache older than 7 days
   (`docker builder prune --filter until=168h`) and checks the health (with the SHA's `commit`) through the published
   CA.

### One-time cutover from Redis to Valkey

The first deploy of a SHA that carries holetz/eclume#324 replaces the `redis:7-alpine` container
(Redis 7.4.11, RSALv2/SSPLv1) with Valkey. Valkey 9.1 cannot read the data Redis 7.4 left in
`/srv/eclume/redis` (it stops with `Can't handle RDB format version 12`), and that data is
transient: the queues, job progress, the 1-hour chat and preview state and the attempt and quota
windows. So the queue is **drained first, then the old data is set aside**, and only then the deploy
runs:

```bash
P=(docker --context gpu-host compose -p eclume -f deploy/docker-compose.prod.yml --env-file deploy/.env.prod)
bash deploy/deploy.sh --plan --context gpu-host      # the target SHA, the gate and the busy GPU
"${P[@]}" stop caddy                                  # no new uploads or agent requests
# Wait until the three queues are empty and nothing is in progress (repeat until it prints 0 0 0 0):
"${P[@]}" exec redis sh -c 'c() { redis-cli --no-auth-warning --user eclume-server --pass "$ECLUME_REDIS_SERVER_PASSWORD" "$@"; };
  echo $(c zcard eclume:gpu) $(c zcard eclume:default) $(c zcard eclume:agents) $(c --scan --pattern "arq:in-progress:*" | wc -l)'
"${P[@]}" stop redis
ssh <host> 'sudo mv /srv/eclume/redis /srv/eclume/redis.pre-valkey && sudo mkdir /srv/eclume/redis'
bash deploy/deploy.sh --context gpu-host              # brings caddy back with the rest
```

Once the deploy reports healthy, `sudo rm -rf /srv/eclume/redis.pre-valkey` on the host. If the
deploy stops with Valkey unhealthy, `"${P[@]}" logs redis` names the cause; a format error means the
old data is still in place. A `--rollback` to a SHA before holetz/eclume#324 brings Redis 7.4 back on
data it did not write: drain and set `/srv/eclume/redis` aside the same way first (or move
`redis.pre-valkey` back while it still exists). The workers and the server need no change: the
protocol, arq, the ACL users and every key stay the same.

### Tracing, retention and rollback

- **What is in production** comes from three places that agree: `GET /api/v1/health` (`commit`),
  the tags `eclume-{server,edge,worker-gpu}:<sha>` (`eclume-web` instead of `eclume-edge` in deploys
  before holetz/eclume#151) and `/srv/eclume/deploys.log` (TSV: date, SHA, flags, reason,
  applied migrations and the pre-deploy dump).
- **Retention:** the host keeps the image trio and the dump of the last 3 distinct deploys
  (`ECLUME_DEPLOYS_KEPT`); tags outside the window are removed, from the new trios (`edge`) and the old ones
  (`web`), and `image prune` only takes what is left without a tag (label `org.eclume.image`: `server`,
  `edge`, `web`, `worker-gpu`).
- **`bash deploy/deploy.sh --context gpu-host --rollback <sha>`** brings up the retained trio of that deploy,
  without build and without migrate (`deploy_lib.py rollback` decides), with the compose of that SHA: going back
  to a SHA before holetz/eclume#151 brings `web`, `worker-cpu` and `worker-agents` up again, with
  plain Caddy, and `--remove-orphans` removes the single `worker`. One step back works even with a new
  migration, by the expand/contract rule
  ([server-nucleo.md](../standards/code/server-nucleo.md)); more than one step with migrations the
  target does not know refuses and points to the pre-deploy dump to restore the database first.
- **What a rollback can reach** is in `--plan`, and in the plan a real deploy prints, under
  `Rollback reach`: each kept deploy of `deploys.log` with `reachable` or `not reachable` and why
  (an image missing on the host, migrations the target does not know, a commit this checkout does not
  have). It warns when no version is within reach and when the images of the version in production are
  not all kept; neither warning stops a deploy. A tag alone does not survive an `image prune -a`, so
  read these lines before counting on a way back.
- **A version with an older Valkey**, the one in production included, is marked `after setting the
  Valkey data aside`: follow
  [Rolling back across Valkey 9.2](#rolling-back-across-valkey-92).
- **Test branch** is `--off-main "<reason>"`; the next `main` deploy requires descending from
  what is in production, so go back to `main` with `--rollback` or with a `main` commit that already
  contains the branch.

### Rolling back across Valkey 9.2

Valkey 9.2 rewrites the append-only file in a format 9.1 cannot read: after its first AOF rewrite the
base file starts with `VALKEY081`, and a `--rollback` to a SHA whose compose runs Valkey 9.1 stops with
Valkey unhealthy. A rewrite happens on its own as the file grows, so take it as done. The data is
transient, as in the [cutover from Redis](#one-time-cutover-from-redis-to-valkey): **drain the queues,
set the data aside, then roll back**. `--plan` marks each such version, the one in production included,
so the deploy that brings 9.2 already says what going back will need.

Run every step from the root of the checkout, in one bash terminal, and paste each block whole. A block
ends with what it did, or with a `STOP` that says whether production was touched and what to do next:
follow that line and nothing else. **If a block ends with neither, or the terminal is lost**, make sure
nothing of it is still running and paste step 1 again, as it is: it reads on the host how far the
rollback got (`/srv/eclume/rollback.state`, which step 2 writes before it stops anything).

**1. Check, with everything still up.** Put the target in place of `<sha>`.

```bash
{
  STAGE= failed=
  stop() { echo "STOP: $*"; failed=1; }
  HOST="$(docker context inspect gpu-host --format '{{.Endpoints.docker.Host}}')"; HOST="${HOST#ssh://}"
  found="$(ssh -n "$HOST" 'cd /srv/eclume && if [ -e rollback.state ]; then cat rollback.state; elif [ -e redis.pre-rollback ]; then echo leftover; else echo none; fi')"
  case "$found" in
    none)
      P=(docker --context gpu-host compose -p eclume -f deploy/docker-compose.prod.yml --env-file deploy/.env.prod)
      SHA="$(git rev-parse --verify --quiet "<sha>^{commit}")" || stop "the target is not a commit of this checkout (git fetch)"
      plan="$(bash deploy/deploy.sh --plan --context gpu-host --rollback "$SHA" 2>&1)" || stop "the plan failed"
      printf '%s\n' "$plan"
      PREV="$(sed -n 's/^In production: \([0-9a-f]\{40\}\) .*/\1/p' <<< "$plan")"
      read -r used limit <<< "$(sed -n 's/^Host disk: \([0-9]*\)% (limit \([0-9]*\)%)$/\1 \2/p' <<< "$plan")"
      ! grep -qi 'warning:' <<< "$plan" || stop "the plan has warnings (the lines above)"
      [ -n "$used" ] && [ "$used" -lt "$limit" ] || stop "host disk at the limit, or unreadable: free space (Operation, Disk), never with image prune -a"
      grep -q '^GPU: free' <<< "$plan" || stop "the GPU is busy: wait for the job to end"
      [ -n "$PREV" ] || stop "the plan does not say what is in production"
      grep -q "^  $PREV (in production): images kept" <<< "$plan" || stop "no way back, the images in production are not all kept: do not roll back, ask the maintainer"
      grep -q "^  $SHA: reachable" <<< "$plan" || stop "the target is not reachable: choose one the plan calls reachable"
      [ -f deploy/.env.prod ] || stop "deploy/.env.prod is missing: its copy is /srv/eclume/secrets/env.prod on the host"
      ! grep -qE '=(change-me|troque)-' deploy/.env.prod || stop "deploy/.env.prod has placeholder values"
      flock -n deploy/.deploy.lock true && [ ! -e deploy/.deploy.lock.d ] || stop "another deploy holds the lock"
      ssh -t "$HOST" 'sudo true' || stop "sudo failed on the host"
      git cat-file -e "$PREV:deploy/docker-compose.prod.yml" || stop "no compose of the version in production (git fetch)"
      if [ -z "$failed" ]; then
        old="$(mktemp -d)" && git archive "$SHA" deploy | tar -x -C "$old" &&
          docker --context gpu-host compose -p eclume -f "$old/deploy/docker-compose.prod.yml" --env-file deploy/.env.prod \
            pull --policy missing postgres redis minio publish-ca || stop "the target's infrastructure images are not on the host"
      fi
      if [ -z "$failed" ]; then STAGE=checked; echo "Checked, nothing was touched: from $PREV to $SHA. Go to step 2"
      else echo "STOP: production was not touched. Fix each STOP above and paste this block again. Do not go to step 3"; fi ;;
    began*) echo "STOP: step 2 already began, here or in another terminal, and production may be down. If it is not still running, go to step 3" ;;
    finished*) echo "STOP: the last rollback finished and production was not touched now. Paste the delete block of step 2, then this one" ;;
    leftover)
      echo "STOP: production was not touched. /srv/eclume/redis.pre-rollback is left from another rollback and may be the only copy of its data."
      echo "Do not delete it and do not go to step 3. Rename it with this line, then paste this block again:"
      echo "ssh -t $HOST 'sudo mv /srv/eclume/redis.pre-rollback /srv/eclume/redis.kept-\$(date +%s)'" ;;
    *) echo "STOP: the host did not answer and this block changed nothing. Paste it again when this works: ssh ${HOST:-(no Docker context gpu-host here)}" ;;
  esac
}
```

**2. Drain, set the data aside, roll back.** Users are out from here on. The block waits up to 10
minutes for the three queues to be empty with nothing in progress (`0 0 0 0`), and only then goes on.
Stay at the terminal: `sudo` may ask for the password after the wait, with everything stopped.

```bash
{
  drained() {
    local n try
    for try in $(seq 120); do
      n="$("${P[@]}" exec -T redis sh -c 'c() { valkey-cli -e --no-auth-warning --user eclume-server --pass "$ECLUME_REDIS_SERVER_PASSWORD" "$@"; };
        g=$(c zcard eclume:gpu) && d=$(c zcard eclume:default) && a=$(c zcard eclume:agents) &&
        p=$(c --scan --pattern "arq:in-progress:*") && echo $g $d $a $(printf %s "$p" | grep -c .)')" || return 1
      echo "queues: $n"
      [ "$n" = "0 0 0 0" ] && return 0
      sleep 5
    done
    return 1
  }
  if [ "$STAGE" != checked ]; then
    echo "STOP: this block did nothing. Paste step 1: it says where to go from here"
  elif ! ssh -n "$HOST" "cd /srv/eclume && [ ! -e redis.pre-rollback ] && echo 'began $PREV $SHA' > rollback.new && mv rollback.new rollback.state"; then
    echo "STOP: production was not touched: the host did not take the note that the rollback began. Paste this block again; on a second STOP here, paste step 1"
  elif ! "${P[@]}" stop caddy || ! drained; then
    echo "STOP: users are out (Caddy is stopped) and the data was not touched. Paste this block again. Only to give up the rollback, go to step 3"
  else
    STAGE=moving
    if "${P[@]}" stop server worker worker-gpu redis &&         # left running, they turn unhealthy and fail the start
      ssh -t "$HOST" 'sudo sh -c "cd /srv/eclume && [ ! -e redis.pre-rollback ] && mv redis redis.pre-rollback && mkdir redis"' &&
      bash deploy/deploy.sh --context gpu-host --rollback "$SHA"; then      # brings caddy back with the rest
      STAGE=finished
      echo "Rollback done: production runs $SHA"
      ssh -n "$HOST" 'sed -i s/^began/finished/ /srv/eclume/rollback.state' ||
        echo "STOP: production is up, only the note of it failed. Do not go to step 3. Run this until it succeeds: ssh $HOST sed -i s/^began/finished/ /srv/eclume/rollback.state"
    else
      echo "STOP: the rollback failed and production is down or half way. Go to step 3 now"
    fi
  fi
}
```

After `Rollback done`, once the stack is healthy, delete the data that was set aside. Going forward
again needs no step: Valkey 9.2 reads what 9.1 wrote.

```bash
{
  HOST="$(docker context inspect gpu-host --format '{{.Endpoints.docker.Host}}')"; HOST="${HOST#ssh://}"
  ssh -t "$HOST" 'sudo sh -c "cd /srv/eclume && grep -q ^finished rollback.state && rm -rf redis.pre-rollback && rm rollback.state"' &&
    echo "Old data deleted" ||
    echo "STOP: production was not touched, and the old data was not all deleted: it may be the only copy. Paste step 1: it says where to go from here"
}
```

**3. The way back, only when a `STOP` sends you here.** It works in a new terminal too: the version to
return to comes from the host. It checks that its images exist, puts the data and the image tags back
and recreates the stack in order: Redis, the server and the workers, then Caddy. It does not use
`deploy.sh`, which a full disk or a held lock would refuse again. It is safe to paste again.

```bash
{
  STAGE= ready=1
  retag() {
    local image
    for image in $images; do
      docker --context gpu-host tag "eclume-$image:$PREV" "eclume-$image:prod" || return 1
    done
  }
  HOST="$(docker context inspect gpu-host --format '{{.Endpoints.docker.Host}}')"; HOST="${HOST#ssh://}"
  read -r found PREV SHA <<< "$(ssh -n "$HOST" 'cd /srv/eclume && if [ -e rollback.state ]; then cat rollback.state; else echo none; fi')"
  case "$found" in
    began)
      back="$(mktemp -d)" && git archive "$PREV" deploy | tar -x -C "$back"
      Q=(docker --context gpu-host compose -p eclume -f "$back/deploy/docker-compose.prod.yml" --env-file deploy/.env.prod)
      images="$(sed -n 's/^[[:space:]]*image:[[:space:]]*eclume-\([a-z0-9-]*\):prod[[:space:]]*$/\1/p' "$back/deploy/docker-compose.prod.yml" | sort -u)"
      [ -n "$images" ] || ready=
      for image in $images; do
        docker --context gpu-host image inspect --format "found eclume-$image" "eclume-$image:$PREV" || ready=
      done
      "${Q[@]}" pull --policy missing postgres redis minio publish-ca || ready=
      if [ -z "$ready" ]; then
        echo "STOP: this block changed nothing, and production still needs it. Put back what the lines above miss (a commit: git fetch; deploy/.env.prod: its copy is /srv/eclume/secrets/env.prod on the host; an image: ask the maintainer) and paste it again. Delete no data"
      elif "${Q[@]}" stop caddy redis &&
        ssh -t "$HOST" 'sudo sh -c "cd /srv/eclume && if [ -e redis.pre-rollback ]; then if [ -e redis ]; then mv redis redis.rollback-failed.\$(date +%s); fi && mv redis.pre-rollback redis; fi && [ -d redis ]"' &&
        retag &&
        "${Q[@]}" up -d --no-build --wait --wait-timeout 120 postgres redis minio &&
        "${Q[@]}" up -d --no-build --force-recreate --wait --wait-timeout 180 server worker worker-gpu &&
        "${Q[@]}" up -d --no-build --force-recreate --remove-orphans --wait --wait-timeout 60 caddy &&
        "${Q[@]}" run --rm --no-deps publish-ca &&
        "${Q[@]}" up -d --no-build --force-recreate --wait --wait-timeout 60 mdns; then
        echo "Way back done: production runs $PREV"
        ssh -n "$HOST" 'rm /srv/eclume/rollback.state' ||
          echo "STOP: production is up, only the note of the rollback is left. Do not paste this block again. Run this until it succeeds: ssh $HOST rm /srv/eclume/rollback.state"
      else
        echo "STOP: the way back did not finish and users may still be out. Fix what the lines above name and paste this block again"
      fi ;;
    none) echo "STOP: no rollback is under way: step 2 did not begin, or its way back is done. This block changed nothing. Go to step 1" ;;
    finished) echo "STOP: this block changed nothing: the rollback finished and there is nothing to undo. Go to the delete block of step 2" ;;
    *) echo "STOP: the host did not answer and this block changed nothing. Paste it again when this works: ssh ${HOST:-(no Docker context gpu-host here)}" ;;
  esac
}
```

**If it stops twice at the same line**, look at `"${Q[@]}" ps -a` and `"${Q[@]}" logs --tail 100 <service>`,
and ask the maintainer. The data is in `/srv/eclume/redis` or still in `redis.pre-rollback`: delete
neither. Do not start Caddy by hand: it would serve errors from a server that is not ready. When only
`publish-ca` or `mdns` failed, Caddy already serves the restored version. For a Redis that cannot read
its own file, see "Redis does not come back after a restart" in [Operation](#operation).

**After `Way back done`**, confirm that `/api/v1/health` reports that version as `commit`. What reached
the older version while it was up stays in `redis.rollback-failed.<time>` and is not replayed. Once the
cause is fixed, run `bash deploy/deploy.sh --context gpu-host --rollback "$PREV"` in the same terminal:
it goes to the version already in place, puts back its host scripts and cron and records it in
`deploys.log`. If it does not print `Deploy finished:`, fix what its last lines name and run it again;
before `Starting the infrastructure…` it leaves every service running as it is.

Step 1 cannot foresee a failure of SSH or of a host step, nor a service or a final check that does not
turn healthy: those stop step 2 half way, and step 3 is for them. None of this procedure has been run
against production.

### Gate and waiver

A push to `main` fires the gate on the host by itself (hook `.githooks/pre-push`); check with
`bash deploy/gate.sh --status` before the deploy. The gate waits for the GitHub CI of the commit and then runs
the real Claude and the GPU tests on the host. A test branch needs the gate on its own SHA:
publish the branch, run CI on it (its PR does, or `gh workflow run ci.yml --ref <branch>`) and run
`bash deploy/gate.sh` on it, or waive. With GitHub Actions down, `bash deploy/gate.sh --host` proves everything
on the host, in 13 to 29 minutes.
The waiver is `bash deploy/deploy.sh --context gpu-host --skip-gate "<reason>"`: it holds only for that
invocation, waives only the status (clean tree and commit on GitHub are still required) and leaves on the
commit the status `eclume/gate-dispensa` with the reason. Use it only in an emergency — a production
fix that cannot wait for the gate, or the gate broken by something outside the code (host, image,
network) — and run the gate on the same SHA right afterwards.

### Secrets

`deploy/.env.prod` (600, in `.gitignore`) comes from `deploy/.env.prod.example` through
`--generate-env`, with `openssl rand`; `--generate-env` refuses when the host already has
`secrets/env.prod` (the deploy restores that copy in a checkout without an env). The deploy compares the local
env with the host's copy **by key** — the host sends only the sha256 of each value — and refuses
when a host key is missing or changed; a key new only locally passes. `--replace-env` accepts
the swap and first stores `secrets/env.prod.<date>`. Passwords are hex, because they go into the DSN unescaped, and
`ECLUME_ENCRYPTION_KEY` is the base64 of 32 bytes. The deploy refuses while there is a `=troque-`.
Without the file in the checkout (another machine, another worktree), the deploy restores it from the host's
copy.

| Variable | Note |
|---|---|
| `ECLUME_PG_PASSWORD` | of the `eclume` superuser (migrator); only applies at volume creation; to change it later, `ALTER USER eclume PASSWORD '…'` before changing the env |
| `ECLUME_RUNTIME_PG_PASSWORD` | of the `eclume_server` role, the connection of the server and the CPU worker. `migrate` applies it on every deploy, so changing it means changing the env and deploying. An env from before it gets one generated by `deploy.sh` itself (append, without touching the rest) |
| `ECLUME_MINIO_USER`, `ECLUME_MINIO_PASSWORD` | MinIO root: only MinIO, `minio-init` and the backup scripts use it |
| `ECLUME_MINIO_SERVER_PASSWORD`, `ECLUME_MINIO_GPU_PASSWORD` | of the MinIO users `eclume-server` and `eclume-gpu`; `minio-init` applies them on every deploy, so changing means changing the env and deploying. An env from before them gets them generated by `deploy.sh` (append), with a warning in `--plan` |
| `ECLUME_REDIS_SERVER_PASSWORD`, `ECLUME_REDIS_GPU_PASSWORD` | of the users `eclume-server` and `eclume-gpu` in the Redis ACL; the ACL is recreated with the Redis container on deploy. Generated by `deploy.sh` when missing, like MinIO's |
| `ECLUME_MEM_<SERVICE>`, `ECLUME_MEMSWAP_<SERVICE>` | optional: memory ceiling and memory-plus-swap ceiling of each service, which go up together (see Stack) |
| `ECLUME_REDIS_MAXMEMORY` | optional (`160mb`): Redis `maxmemory` with `noeviction`, below `ECLUME_MEM_REDIS`; at the ceiling Redis refuses writes instead of evicting queue keys or dying from the OOM. Raise both together, and keep it well above 64 MB: that much may be dictation clips the GPU worker has not read yet |
| `ECLUME_AGENT_MAX_JOBS` | optional (2): slots of the `eclume:agents` queue in `worker` |
| `ECLUME_JOB_GRACE_SECONDS`, `ECLUME_JOB_STALL_SECONDS` | optional (120 and 1800): dead-job detection ([jobs-transcricao.md](../standards/api/jobs-transcricao.md#dead-job)) |
| `ECLUME_KEEP_ASR_RESIDENT`, `ECLUME_RESIDENT_MIN_FREE_MB`, `ECLUME_MODEL_IDLE_SECONDS` | optional (1, 2500, 300): ASR resident between jobs in the GPU worker ([worker-gpu.md](worker-gpu.md)) |
| `ECLUME_SECRET_KEY` | signs the part and audio URLs; changing it invalidates those in circulation |
| `ECLUME_ENCRYPTION_KEY` | encrypts the providers' API keys and the admin panel secrets; the GPU worker receives the same one, to open the HF token that arrives encrypted in the job; changing it forces re-registering them ([server-agentes.md](../standards/code/server-agentes.md), [server-admin.md](../standards/code/server-admin.md)) |
| `ECLUME_PUBLIC_URL` | `https://192.168.15.199:8443`, the base of the URLs returned to the client |
| `ECLUME_SIGNUP_OPEN` | `true` (default): anyone on the LAN creates an account through `POST /api/v1/auth/signup`, accepting the notice. `false` closes signup without a code deploy: change the env and recreate the server (`bash deploy/deploy.sh --context gpu-host --no-build`) |
| `ECLUME_SIGNUPS_PER_IP_PER_DAY` | `5` (default): ceiling of accounts created per IP in 24 h, besides the per-minute ceiling. After the quota deploy (holetz/eclume#98), the owner overrides the quotas of her own account in Admin → Usuários |
| `ECLUME_CLAUDE_CLI` | required, `0` or `1`: the build arg that puts the `claude` CLI in the server image. This production uses `1` (`claude-cli` is its provider); `0` builds the image with free software only and `claude-cli` fails with `provider_not_configured` |
| `ECLUME_CLAUDE_OAUTH_TOKEN` | optional: long-lived Claude token (`claude setup-token`, 1 year), delivered to `worker` as `CLAUDE_CODE_OAUTH_TOKEN`. The normal path is the token in the panel (below), which wins over this one; with neither, `claude-cli` fails with `provider_not_configured`. **Do not mount** the host's `~/.claude/.credentials.json`: the OAuth renewal diverges in the bind mount ([server-agentes.md](../standards/code/server-agentes.md#deploy)) |

### Admin, accounts and provider

There is no organization: each user account is isolated by the owner's RLS, and the panel belongs to the
**platform**. The **administration panel** is at
**`https://192.168.15.199:8443/admin/entrar`**: there is no link to it in the user's app. The **admin account** (`admins`) is separate from the user accounts, with its own login and
session at `/admin/entrar`, which only reach `/admin/*`
([server-admin.md](../standards/code/server-admin.md)).

- **User accounts** are born through open signup (`POST /api/v1/auth/signup`; the web's Criar
  conta screen), accepting the consent notice. There is no invitation or user CLI; the admin only activates or deactivates accounts in
  Admin → Usuários. `ECLUME_SIGNUP_OPEN=false` closes signup.
- **Admin account.** `bootstrap-admin.sh` (through the `migrate` one-shot, with the superuser) creates the
  admin account `admin@example.com` through `eclume-server admin create`. The password is
  generated on the host and stays **only** in `/srv/eclume/secrets/admin-password` (600). It reaches the CLI
  through a pipe (`--password-stdin`) and is never written on the workstation. With any admin account in the
  database, the script does nothing.
- **Organization migration (008, holetz/eclume#32).** The old users became
  independent accounts, with the owner's recordings, people, collections and templates. Each old admin got
  an admin account with the **same e-mail and the same hash**: the `admin-password` password works in
  both until someone changes one of them.
- **Changing the admin password** (ends its sessions):
  `ssh holetz@192.168.15.199 cat /srv/eclume/secrets/admin-password | "${P[@]}" run --rm -T migrate eclume-server admin set-password --email admin@example.com --password-stdin`
  (write the new password to the file first; `P` as in Operation). A user account's password is changed in the app.

This production's provider is `claude-cli` ("Claude (servidor)", model `sonnet`), a choice
of this host and not of the product: it runs `claude -p` in the agents worker, in the image built with
`ECLUME_CLAUDE_CLI=1`, with the token delivered by the panel or the env, without mounting the host's
credential. The matrix of what each type requires is in [server-agentes.md](../standards/code/server-agentes.md#what-each-provider-requires).
The smoke does not register a provider: it proves the summary with whatever is registered for `summaries`, of
any type, or with the one in `--provider <id>`.

**Terms decision (holetz/eclume#129, 2026-11-05).** Anthropic's Claude Code legal page
([code.claude.com/docs/en/legal-and-compliance](https://code.claude.com/docs/en/legal-and-compliance),
§Authentication and credential use) says that Free, Pro, Max and Ultra credentials must not route requests
on behalf of other users. The rule for any eclume deployment:

- A subscription `setup-token` (the `claude-cli` provider below) serves **only the owner's own
  account**. This production uses it because the owner is the account that summarizes.
- A deployment with **other accounts** uses an Anthropic API key (the `anthropic` provider) under the
  Commercial Terms, or a local or OpenAI-compatible provider.

Switching is re-registering the provider in the panel; [auto-hospedar.md](../how-to/auto-hospedar.md#5-summary-provider)
points here for the self-hosting path.

**Claude token.** On a computer with Claude Code logged in to the subscription, `claude setup-token`
opens the authorization in the browser and prints the token (`sk-ant-oat01-…`). Register it in the panel:
**Admin → Agentes → Claude (servidor) → Editar → Token do Claude**. It is stored encrypted in the database and
wins over the env's `ECLUME_CLAUDE_OAUTH_TOKEN`, which remains as an alternative for operating without the panel. The
token lasts 1 year and is not renewed: generate another before it expires (the symptom is the summary failing with
`provider_auth` in the admin's Saúde). The panel records the registration date (`key_set_at`), and
`eclume-server saude --json` reports the expiry (`claude_token.days_left`); `watchdog.sh` warns
at 30 days or less. A token only in the env has no date: the watcher warns once "validade desconhecida".

On a Windows station ([estacao-windows.md](estacao-windows.md)), `.gitattributes` keeps the
scripts with LF in any checkout. Without `flock`, the lock becomes the directory `deploy/.deploy.lock.d`.

## Validate

**Proofs that write run on staging, never on production** (holetz/eclume#91). The
`eclume-staging` is an ephemeral compose project on the host (`deploy/docker-compose.staging.yml`), with the
`main` code and the data of the latest backup restored from the off-host repository, Caddy only on
`https://127.0.0.1:18444`, CPU transcription and no mDNS. `staging.sh up` brings it up with a
throwaway account (admin and user with the same e-mail, in `~/eclume-staging/conta`) and its CA in
`~/eclume-staging/ca/ca.crt`; `staging.sh down` deletes it (`down -v`). From the workstation, the tunnel
`ssh -L 18444:127.0.0.1:18444` reaches it.

```bash
ssh holetz@192.168.15.199 /srv/eclume/bin/staging.sh up
ssh holetz@192.168.15.199 cat eclume-staging/ca/ca.crt > /tmp/staging-ca.crt
ssh -f -N -L 18444:127.0.0.1:18444 holetz@192.168.15.199
ssh holetz@192.168.15.199 "sed -n 's/^ECLUME_PASSWORD=//p' eclume-staging/conta" \
  | python3 deploy/smoke_prod.py --ca /tmp/staging-ca.crt --email staging@eclume.invalid
ssh holetz@192.168.15.199 /srv/eclume/bin/staging.sh down
```

**On production, read-only:** `smoke_prod.py --read-only` (health, SPA, `/downloads/`, signup
and admin session) and the administration panel (`e2e-prod/admin.spec.ts`). Without
`--read-only`, the smoke refuses the production URL with exit 2 (`https://192.168.15.199:8443` or
`ECLUME_PUBLIC_URL`) before any request; `prova.spec.ts`, `producao.spec.ts` and
`mobile/e2e/prove.mjs` refuse the same way.

```bash
ssh holetz@192.168.15.199 cat /srv/eclume/downloads/eclume-root.crt > /tmp/eclume-root.crt
ssh holetz@192.168.15.199 cat /srv/eclume/secrets/admin-password \
  | python3 deploy/smoke_prod.py --url https://192.168.15.199:8443 --ca /tmp/eclume-root.crt --read-only
```

`smoke_prod.py` uses only the standard library. It checks health, the SPA (the routes' `index.html`
without long cache), the `404` without `immutable` of a nonexistent `/assets/*` (the chunk of an earlier
deploy must not come back as an `index.html` cached for a year), `/downloads/latest.json`
and open signup with the notice, signs in through the admin session (picks the already-registered summaries provider, registering none;
it fails saying what to register if there is none) and the user one, with the same e-mail and the same password (`--admin-email` and `ECLUME_SMOKE_ADMIN_PASSWORD`
when they differ), and sends `worker-gpu/tests/fixtures/two-voices.ogg` through the multipart
upload. Then it waits for the transcription with 2 speakers and a `done` summary. On that recording,
it proves the summary-centered recording (holetz/eclume#34): edits the summary by hand (`manual` version),
asks the chat "Diga quem fala primeiro na reunião e acrescente isso no início do resumo" and waits for the
`done` reply with a non-empty `reads` and a `chat` version (the chat time goes in the log), goes back to the
generated one, records 2 markers, finds the recording in its day's library with `kind=meeting` and downloads
the four export formats checking the `Content-Type` and the DOCX `PK` signature. At the end, it
prints `OK`. An audio already uploaded returns `deduplicated`, and the smoke checks the transcription that already
exists; each round adds versions and markers to the same recording.

**Automatic processing** (`--pipeline`, on staging): retranscribes a recording and waits for the six pipeline steps
`done` (received, preprocessing, transcription, fields, agenda type and summary), with the
duration of each, the automatic fields, the detected type and the automatic summary. A step
`failed` or `skipped` fails the smoke. Without `--recording`, the recording is the fixture audio's:

```bash
ssh holetz@192.168.15.199 "sed -n 's/^ECLUME_PASSWORD=//p' eclume-staging/conta" \
  | python3 deploy/smoke_prod.py --ca /tmp/staging-ca.crt --email staging@eclume.invalid --pipeline --recording <id of a restored recording>
```

**Administration panel in the browser** (`npm --prefix web run test:e2e:prod`, read-only, in the
workstation's Chrome): signs in with the admin account, walks through the seven screens with real data, waits for the
second Saúde reading within 17 s, checks `/admin/voz` → Locutores, that the admin session gets
401 on `GET /api/v1/me` and that logout closes the session. Screenshots go in
`web/test-results/prod/`. The default is Google Chrome; on a station without it, `E2E_CHANNEL=msedge`
uses Edge.

```bash
ECLUME_PROD_URL=https://192.168.15.199:8443 ECLUME_ADMIN_EMAIL=admin@example.com   ECLUME_ADMIN_PASSWORD="$(ssh holetz@192.168.15.199 cat /srv/eclume/secrets/admin-password)"   npm --prefix web run test:e2e:prod
```

**Library and recording in the browser** (`web/e2e-real/producao.spec.ts`, in the host's Google Chrome,
against staging): with the throwaway account, checks through the admin panel (same password) that there is a provider for summaries and
chat, imports an M4A through the modal and checks the date read from the metadata, finds the event on Monday
21/09/2026 at 09:00, waits for the pipeline until "Resumo pronto", edits the summary, asks the
chat for an adjustment, downloads the DOCX (`PK` signature) and deletes the proof recording. The screenshots, light and dark,
stay on the host in `~/build/<folder>/test-results/prod/`.

```bash
remote-run . 'ffmpeg -loglevel error -y -i worker-gpu/tests/fixtures/two-voices.ogg -c:a aac -metadata creation_time=2026-09-21T12:00:00Z /tmp/eclume-prova.m4a && npm --prefix web ci && . ~/eclume-staging/conta && ECLUME_E2E_EMAIL="$ECLUME_EMAIL" ECLUME_E2E_PASSWORD="$ECLUME_PASSWORD" ECLUME_E2E_AUDIO=/tmp/eclume-prova.m4a npx --prefix web playwright test -c web/playwright.real.config.ts producao.spec.ts'
```

**MCP and pairing** (`deploy/smoke_mcp.py`, with the `mcp` SDK, so through `uv run`): checks that the
descriptor carries the given CA's fingerprint, creates a 1-hour read PAT, and the real MCP client
lists the 9 tools, searches and reads a recording and has the deletion refused for lack of
`recordings:delete`; then it generates a pairing code, exchanges it for a device
credential and checks the `used` state. It revokes what it created. Discovery is proven from the workstation:

```bash
ssh holetz@192.168.15.199 cat /srv/eclume/secrets/admin-password \
  | uv run python deploy/smoke_mcp.py --base https://192.168.15.199:8443 --email admin@example.com --ca /tmp/eclume-root.crt
uv run eclume-server discover --timeout 10
```

**Web proof** (`bash deploy/prove-web-prod.sh`, `web/e2e-prod/prova.spec.ts`, in the workstation's Chrome
or with `E2E_CHANNEL=msedge`, against staging through the tunnel the script opens): signs in through the screen
with the throwaway account (read from `~/eclume-staging/conta` on the host),
creates a temporary field, tests the rule on the latest recordings and deletes it; generates the link
code in App desktop and checks that the countdown starts between 9:55 and 10:00 and goes down; reads the App móvel QR in the
browser itself (SVG → `<canvas>` → `jsqr`) and checks the `pair_url` against the screen's code; checks the
MCP address against `GET /api/v1/server`, creates a read-only token and revokes it in Tokens de
acesso; searches "token" in the help center and opens the article; and opens the help drawer in Pessoas. It ends
with `OK`, no page error, and leaves the screenshots in `web/test-results/prod/`. The generated link
codes expire by themselves in 10 minutes.

```bash
ECLUME_PROD_SSH=holetz@192.168.15.199 bash deploy/prove-web-prod.sh
```

## Connect an assistant (MCP)

1. On the web, create a token in **Conexão MCP** (or in Tokens de acesso) with the scope groups
   the assistant needs ([groups](../standards/code/server-mcp-e-dispositivos.md#scope-groups-of-the-mcp-connection-screen))
   and the validity; the `eclp_…` secret appears once.
2. In the MCP client, register a streamable HTTP server at `https://192.168.15.199:8443/mcp`
   with the header `Authorization: Bearer eclp_…`. For Claude Code, run the two blocks the screen
   shows after creating the token: they keep the secret in `~/.config/eclume-mcp/token` (600), typed
   with `read -rs`, and register the server at user scope with a `headersHelper`
   (`claude mcp add-json --scope user eclume '{"type":"http","url":…,"headersHelper":…}'`), so the
   secret stays out of the shell history and of `~/.claude.json`.
3. The client must trust the internal CA (the section below). Claude Code refuses the own root
   itself (`UNSUPPORTED_CONSTRAINT_TYPE`, see the MCP twin below): it trusts
   `NODE_EXTRA_CA_CERTS=/path/eclume-root-mcp.crt`, in the `env` of `~/.claude/settings.json`,
   followed by a restart.
4. Revoking the token on the web turns the assistant off. The admin's Saúde shows how many assistants
   used MCP in the last 24 h.

## Root CA on the clients

HTTPS is mandatory for the microphone and for media conversion in the browser. The root is at
**`https://192.168.15.199:8443/downloads/eclume-root.crt`** (a single certificate, the active CA's
root). It is distinct from the root of any other service on the host. The apps (desktop and phone) **do not** use the system
store: they pin the root on their own, by fingerprint, on first run or at
pairing ([server-mcp-e-dispositivos.md](../standards/code/server-mcp-e-dispositivos.md#ca-pinning-by-the-apps)).
Only the browser, Claude Desktop (MCP), Claude Code (MCP, through the twin below) and any API
integration (such as a transcript importer) need the root installed.

eclume's own root (`ECLUME_TLS_CA=eclume`) has a critical name constraint: it is only valid for the
IP of `ECLUME_PUBLIC_HOST` and the names in `ECLUME_CA_NAMES` as they stood when the deploy generated
it, and only for TLS server; changing either variable later does not change the root (that takes
another rotation). Production's root, generated on 2026-10-04 with `ECLUME_CA_NAMES` empty, permits
only `IP:192.168.15.199`: DNS and e-mail are restricted to the placeholder `eclume.invalid`, so no
DNS name is valid and clients reach the server by IP. Read what a root permits from the published
file itself, not from the env:
`openssl x509 -noout -ext nameConstraints -in eclume-root-proxima.crt` (`eclume-root.crt` after
the switch). Installing it on a station does not let anyone impersonate another site with it. The key
stays in `/srv/eclume/secrets/ca/` (the deploy generates it once and never overwrites it; it goes into the backup
of `secrets/`). Caddy's `local` root, from earlier installs, has no constraint and goes out in the
rotation below.

**The MCP twin, for Claude Code.** Claude Code's runtime (Bun, with BoringSSL) refuses any root that
carries an `iPAddress` name constraint, the permitted IP included, with `UNSUPPORTED_CONSTRAINT_TYPE`:
it cannot trust the own root. The deploy derives a twin beside the root
(`eclume-server ca twin --folder /srv/eclume/secrets/ca`, written as `mcp-twin.crt`): the same subject,
key, validity and extensions under a new serial, with the IP subtrees dropped from the name
constraint and the DNS and e-mail ones kept. With the same key and subject, the chain Caddy serves
anchors on it. `publish-ca` serves it at **`/downloads/eclume-root-mcp.crt`** with `eclume` active;
with `local` active that file is the `local` root (no constraint to refuse) and the twin goes out as
`/downloads/eclume-root-proxima-mcp.crt`. The deploy ends by checking that `eclume-root-mcp.crt`
anchors the served chain, and warns when it does not. On Claude Code's machine:
`NODE_EXTRA_CA_CERTS=/full/path/eclume-root-mcp.crt` in the `env` of `~/.claude/settings.json`, then
a restart. Claude Desktop has not been verified against the IP constraint; if it refuses the
server, give it the twin the same way.

- **Risk of the twin.** It limits only DNS and e-mail names: under it, IP addresses are
  unconstrained, so a station that trusts it accepts a certificate for any IP signed with the root's
  key. It is the same key, so the twin is exactly as safe as `secrets/ca/raiz.key`, and it carries
  none of the IP limit that makes the root harmless to install. Trust it only where Claude Code runs.
- **It rotates with the root.** A new root means a new twin (the deploy derives it, and rewrites a
  twin that no longer matches the root); the file Claude Code points at must be replaced at the
  same switch, per the rotation below.

- **First download** (before trusting): `curl -k -o eclume-root.crt https://192.168.15.199:8443/downloads/eclume-root.crt`,
  or `scp holetz@192.168.15.199:/srv/eclume/downloads/eclume-root.crt .`. Check the fingerprint
  against the host:
  `openssl x509 -noout -fingerprint -sha256 -in eclume-root.crt`.
- **Linux:** `sudo cp eclume-root.crt /usr/local/share/ca-certificates/ && sudo update-ca-certificates`.
- **Windows:** `certutil -addstore -f Root eclume-root.crt`, as administrator.
- **macOS:** `sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain eclume-root.crt`.
- **Firefox:** import in Settings → Certificates, because it uses its own store.
- **API integrations** (a transcript importer, for example): give the integration the PEM as its CA bundle
  and point its eclume URL setting at `https://192.168.15.199:8443`; the variable names belong to the
  integration, not to eclume.
- **Proof of the constraint** on a station: `bash deploy/prove-restricted-ca.sh` generates a
  throwaway root for `127.0.0.1`, brings up `127.0.0.1:18445` (inside) and `127.0.0.2:18446` (outside) and checks
  `curl`; with the throwaway root installed, Chrome, Edge and Firefox open the first and refuse the
  second. Remove the throwaway root afterwards (the script prints the command).

### Rotation to the restricted root

Three steps, each with a check. The order matters: the apps only cross the switchover by themselves if
they have already stored the next root.

**Where it stands** is read from the public descriptor, `GET /api/v1/server` (`/server` is a web-app
route and returns the page's HTML):
`curl -fsS --cacert eclume-root.crt https://192.168.15.199:8443/api/v1/server`. `ca_sha256` is the
root that signs what is served; `ca_next_sha256` is the announced next root, `null` outside a
rotation. A `ca_next_sha256` present means the announcement is out and the switch has not happened;
holetz/eclume#101 records which step production reached.

1. **Announce.** With the desktop and phone that carry the next root (holetz/eclume#101)
   published and installed, do the ordinary deploy (`ECLUME_TLS_CA` absent or `local`). The deploy
   generates `/srv/eclume/secrets/ca/raiz.crt` and `raiz.key` if missing, `publish-ca` publishes the own
   root at `/downloads/eclume-root-proxima.crt`, and the descriptor starts carrying
   `ca_next_sha256`; `--plan` shows the active and the next CA, and the end of the deploy checks the
   announcement. Also check:
   `curl -fsS --ssl-no-revoke --cacert eclume-root.crt https://192.168.15.199:8443/api/v1/server`
   (carries `"ca_next_sha256":"<64 hex>"`). The apps store the next one on the probe (phone) or within
   6 h (desktop).
2. **Switch**, on the decided date. Beforehand, install the next root
   (`https://192.168.15.199:8443/downloads/eclume-root-proxima.crt`) on the stations, in the integrations and in the
   MCP clients, **beside** the current one. During the window, whoever uses a PEM bundle gets both
   roots in one file: `cat eclume-root.crt eclume-root-proxima.crt > eclume-raizes.pem`, for
   an integration's CA bundle and Claude Desktop's `NODE_EXTRA_CA_CERTS`. Claude Code's bundle is
   built from the two MCP files instead, since it refuses the own root itself:
   `cat eclume-root-mcp.crt eclume-root-proxima-mcp.crt > eclume-raizes-mcp.pem`. Check every bundle
   before the switch: `grep -c 'BEGIN CERTIFICATE' <bundle>` answers 2 during the window. A bundle
   holding only the current root fails at the switch with `unable to get local issuer certificate`,
   and Node reads `NODE_EXTRA_CA_CERTS` only at startup, so restart Claude Desktop/Code after changing
   the file. A desktop older than 0.4.1, or a phone whose build predates next-root support
   (holetz/eclume#101, section 3), never stored the next root: it shows "O certificado do servidor mudou" and signs in or
   pairs again (a pairing code from the web). Then put
   `ECLUME_TLS_CA=eclume` in `deploy/.env.prod` and deploy: Caddy issues from the own root,
   `publish-ca` publishes the own one as `eclume-root.crt` and deletes the next one, and the end of the deploy
   checks that the published one is the own root. Then change the variable
   `ECLUME_SERVER_CA_SHA256` to the new fingerprint and ship a desktop release
   ([desktop-distribuicao.md](../standards/code/desktop-distribuicao.md#server-embedded-in-the-installer)):
   the old installers in `/downloads` embed the old fingerprint. Check desktop and phone
   syncing without a new sign-in; whoever fell behind signs in or pairs again.
3. **Retire**, after the window: remove the old root from the stations, the integrations and the MCP clients
   (the bundle goes back to having only the new one) and delete the `local` root from the host:
   `ssh holetz@192.168.15.199 'sudo rm -rf /srv/eclume/caddy/data/caddy/pki/authorities/local'`.
   Check: `ssh holetz@192.168.15.199 '! sudo test -e /srv/eclume/caddy/data/caddy/pki/authorities/local/root.key'`.
   With `eclume` active, Caddy does not recreate `local`.

**Rolling back the switch**, before Retire, is `ECLUME_TLS_CA=local` in `deploy/.env.prod` and a
deploy: Caddy issues from `local` again, and `publish-ca` publishes it as `eclume-root.crt` and the
own root as the next. Browsers and clients holding both roots notice nothing. An app that already
swapped pins only the own root, so the `local` root it is served is not an announced next one: it
asks for a new sign-in or pairing, the same cost as falling behind. Retire removes this way back.

The deploy refuses `ECLUME_TLS_CA=eclume` without the own root when a root is already published:
switching without announcing would change the root of whoever trusts the current one.

## Backup and restore

**Schedule: cron of the `holetz` user.** It has no linger, so a user systemd timer
would not run outside a session. `deploy.sh` installs the scripts in `bin/`, generates
`secrets/restic-password` and initializes the local repository the first time, and writes the two lines:

```
30 3 * * * ECLUME_DATA_DIR=/srv/eclume /srv/eclume/bin/backup.sh >> /srv/eclume/backups/backup.log 2>&1 # eclume-backup
30 4 * * * ECLUME_DATA_DIR=/srv/eclume /srv/eclume/bin/staging.sh rehearse >> /srv/eclume/backups/ensaio.log 2>&1 # eclume-rehearsal
```

**Encrypted restic snapshot, in two repositories.** `backup.sh` runs restic (official image
pinned by digest, in a container as root with the sources read-only) and writes a snapshot to
`backups/restic` (the local one, for logical error) and copies it (`restic copy`) to the **off-host**
repository, described in `secrets/restic-fora.env` (`RESTIC_REPOSITORY` and the destination's credential; S3,
B2, `rest-server`, `rclone:` or another that restic speaks), with the same password (`secrets/restic-password`). Both
stay out of the snapshot (it would be circular): **the off-host copy of each is the owner's**, in a vault. The
off-host repository is created once with `restic init --copy-chunker-params` from the local one, so
deduplication works on the copy. In this production, the destination is the owner's OneDrive, through rclone (below).

| In the snapshot (`/eclume/…`) | What it is |
|---|---|
| `pg/roles.sql` | `pg_dumpall --roles-only` (`eclume_app` belongs to the cluster, not the database) |
| `pg/eclume.dump` | `pg_dump -Fc eclume` |
| `pre-deploy/` | the dumps from before the migrations (holetz/eclume#92) |
| `minio/` | the bucket mirror (`backups/minio/.espelho`, `mc mirror --remove`) |
| `caddy/data/caddy/pki/` | Caddy's internal CA, with `root.key` |
| `secrets/` | `env.prod` (with `ECLUME_ENCRYPTION_KEY`), `admin-password`, `hf_token`, updater key and password, Android keystore and password — except `restic-*` |

The dumps exist in the clear only in a temporary folder during the run; only the bucket mirror stays in the clear
(the recordings are already in MinIO on the same disk). Retention: **7 dailies** (`KEEP`,
`forget --keep-daily 7` every day and `prune` only on Sundays, the `--prune` of the same `forget`) in both
repositories. The host is also CI and staging, so every backup container carries `--cpu-shares 256`
and `GOMAXPROCS=1` (restic and mc) and `restic backup` reads with `--read-concurrency 1`; `backup.sh`
rotates `backup.log` and `ensaio.log` to `<name>.log.1` on reaching 5 MB (`ECLUME_LOG_MAX_KB`),
keeping one generation. **Deletion window:** a deleted recording
vanishes from the bucket at once, but survives in the snapshots — local and off-host — for up to 14
days, and in the `pre-deploy/` dumps for as long as they are kept. The 14 days also bound the audio
removed by the audio retention policy: the next daily backup drops the object from the mirror
(`mc mirror --remove`), the last snapshot that holds it is at most one day older than the
deletion, `forget --keep-daily 7` releases it once seven newer daily snapshots exist (at most 7
days later), and the Sunday `prune` frees the space (at most 7 days after that). No snapshot is
rewritten on deletion. Each step writes
`estado/backup.json`, `estado/fora.json` and `estado/ensaio.json` (`ok`, `at`, `detalhe`), which
`watchdog.sh` reads, and the backup writes `estado/secrets.sha256` (sha256 of `secrets/` and the PKI in the snapshot).
`deploy.sh --plan` shows the age of each step's last `ok`.

**Nightly rehearsal** (`staging.sh rehearse`, at 04:30): restores the most recent snapshot **from the
off-host repository** into `eclume-staging`, applies `main`'s `migrate` over the restored database and runs
`smoke_prod.py` against it. It also checks what the smoke does not see: the sha256 of the restored `secrets/` and PKI
against `estado/secrets.sha256`, the fingerprint of the restored active root (`secrets/ca/raiz.crt` with
`ECLUME_TLS_CA=eclume`, otherwise Caddy's `local`) against `downloads/eclume-root.crt`, the `content_hash` of a batch of 20 restored audios and
`restic check --read-data-subset` of a rotating 1/7 of the off-host repository. It always exits with `down -v`;
refuses with the disk at 90% or more. A failure leaves `estado/ensaio.json` with `ok: false` and the reason.

**What proves that the database came back.** Before `migrate`, the rehearsal counts every table of the
restored database and compares it with the rows the dump holds; a table that differs, or a dump without
users, fails it, and the `ok` says how many tables and rows came back. This proves the restore, not that
the dump holds everything production had: `restore-backup.sh --test` compares with production. The
snapshot's roles go in without the superuser `eclume`, which keeps staging's password, because `migrate`
connects with it. Postgres counts as ready when it answers over TCP: on an empty volume the image
initializes with a temporary server that listens only on the socket.

**Two versions meet in the rehearsal.** `bin/staging.sh` is the one the last deploy installed; the compose
and `smoke_prod.py` come from `main` every night. A fix in `staging.sh` holds only after a deploy.

The rehearsal is **proportional**. On Sundays (or with `ECLUME_REHEARSAL_DAY=7`) it is the **full** one: the
whole snapshot, the audio batch checked over the restored bucket and the summary and chat smoke
(which spends the Claude quota). On other days it is the **partial** one: it restores only `pg/`, `secrets/` and
`caddy/` plus the batch's audios, drawn from the restored database, and runs the `--read-only` smoke;
`estado/ensaio.json` says "ensaio parcial". The images `eclume-server:<sha>` and `eclume-edge:<sha>`
(or `eclume-web:<sha>`, before holetz/eclume#151) that the deploy retained for `main`'s SHA
are reused, without build; only what is missing is built (and, in the full one, the retained server's image needs
`claude`, otherwise the server is rebuilt). Staging brings up every long-running service of
`main`'s compose, with no fixed list: the edge with the SPA and the single CPU worker, as in production. Every staging container carries `--cpu-shares 256` (the services, through a
`~/eclume-staging/cpu-shares.yml` generated on every run) and restic and mc, `GOMAXPROCS=1`. The
`up` is always the full restore.

```bash
ssh holetz@192.168.15.199 /srv/eclume/bin/backup.sh                    # backup now
ssh holetz@192.168.15.199 /srv/eclume/bin/staging.sh rehearse            # rehearsal now
ssh holetz@192.168.15.199 /srv/eclume/bin/restore-backup.sh --test   # proves the most recent, on the host
ssh holetz@192.168.15.199 /srv/eclume/bin/restore-backup.sh --apply 2026-09-25 --confirm
```

- **`[--repository local|offsite] --test [<snap>]`** restores the snapshot (default `latest`; also the
  restic id or the date YYYY-MM-DD) into a temporary folder, the dump into a database `eclume_restore_test` and the
  bucket into an `eclume-restore-test`. Then it compares the counts (users, recordings,
  transcriptions, summaries and objects) with production and deletes everything. A database or bucket it
  cannot delete is named in an `ALERT` line and the run fails: remove it by hand. It does not replay
  `roles.sql`, which would set the passwords of the snapshot on the production cluster.
- **`[--repository local|offsite] --apply <snap> --confirm`** validates the dump and restores it into a temporary
  database (`eclume_restore_novo`) before stopping anything; only then does it stop server and workers
  and swap the `eclume` database for the temporary one. Then it mirrors the snapshot's bucket back, without deleting objects
  that are not in the backup, and brings the services up. Before the dump is validated it replays
  `roles.sql`, so the role passwords become the snapshot's.
  This mirror and `--test`'s copy 2 objects at a time (`mc mirror --max-workers 2`): with `mc`'s own
  number of workers the production MinIO ran out of its memory limit and was killed (spec 799).
  The script with this limit has not been run against a real storage. The evidence is an earlier
  reproduction with `mc mirror` on a throwaway MinIO of the production image and limits (the default was
  killed, 2 workers passed twice, 601 files identical by sha256) and tests with a fake `docker`;
  `--apply` onto a bucket that already holds objects was in neither.
- **`--database <dump> --confirm`** returns only the database to a `pre-deploy/` dump (holetz/eclume#92).
- **Prior validation (`--database` and `--apply`).** The script runs `pg_restore --list` and restores the
  dump into a temporary database with the services still up. A truncated or corrupt dump refuses the
  restore with `FALHA`, deletes the temporary one and leaves the `eclume` database and the services as they were.
  If the rename swap fails after the stop, the old database (`eclume_antes`) gets its name back and the
  services come up. It requires space for a second copy of the database during the restore.

**New host.** All that is needed is the repository password and the destination credential, taken from the vault:

1. Write `/srv/eclume/secrets/restic-password` and `/srv/eclume/secrets/restic-fora.env` (700/600).
2. `restore-backup.sh --new-host /srv/eclume` returns `secrets/` (with `env.prod`) and Caddy's
   PKI in `caddy/data/caddy/pki`, **before** the first deploy, to keep the clients' CA.
3. Run the deploy (with the restored `env.prod` as `deploy/.env.prod`) and then
   `restore-backup.sh --repository offsite --apply latest --confirm`.

With the destination on OneDrive, the credential does not go to the vault: step 1 includes authorizing rclone
again on the new host, as below, because the owner's account is the credential.

**Off-host destination on OneDrive (rclone, since 2026-10-08).** `restic-fora.env` is
`RESTIC_REPOSITORY=rclone:eclume-onedrive:eclume-restic`, a folder in the owner's personal OneDrive,
chosen by her in place of B2. The restic image does not carry the `rclone` that this backend calls, and
so `backup.sh`, `staging.sh` and `restore-backup.sh` mount two items:

- the static binary from the `rclone/rclone` image pinned by digest (`RCLONE_IMAGE`), through a volume
  `eclume-rclone-<digest>` that Docker fills on the first mount;
- the configuration from `secrets/restic-rclone/`, writable because rclone renews the OAuth token every
  hour. It rewrites the file as root, and so the configuration can only be read through a container.

The authorization is eclume's own, separate from the host's personal rclone: one refresh token used in
two places can be invalidated by Microsoft. The `eclume-restic/` folder is excluded from the personal
bisync filter (`~/.config/rclone-bisync-onedrive-<owner>.filters`), which mirrors the OneDrive root.
To authorize, or to reauthorize with `config reconnect eclume-onedrive:` in place of
`config create …` after an `invalid_grant` in `backup.log`, run from the workstation. The tunnel carries the
OAuth port 53682 to the host, and the workstation's browser opens the link `http://127.0.0.1:53682/auth?…`
that rclone prints:

```bash
ssh -t -L 53682:127.0.0.1:53682 holetz@192.168.15.199 \
  'install -d -m 700 /srv/eclume/secrets/restic-rclone && docker run --rm -it --network host \
     -v /srv/eclume/secrets/restic-rclone:/config/rclone rclone/rclone:1.75.1 \
     config create eclume-onedrive onedrive'
```

## Operation

```bash
P=(docker --context gpu-host compose -p eclume -f deploy/docker-compose.prod.yml --env-file deploy/.env.prod)
"${P[@]}" ps --all
"${P[@]}" logs -f --tail 100 worker-gpu
"${P[@]}" exec postgres psql -U eclume eclume
"${P[@]}" run --rm -T migrate eclume-server admin create --email <e-mail> --name "<name>" --password-stdin
bash deploy/deploy.sh --context gpu-host --services "server caddy"   # only server and web code (the edge)
```

- **Expired Claude token:** the summary fails with `provider_auth`. Generate another with
  `claude setup-token` and register it in the panel, as in [Admin, accounts and provider](#admin-accounts-and-provider);
  nothing is mounted from the host and no service needs to restart.
- **Stalled transcription job:** the CPU worker by itself marks as a recoverable failure (`worker_lost`,
  `job_lost`, `job_stalled`) the job the GPU worker abandoned; the owner retranscribes or the admin uses
  "Tentar de novo" in Saúde ([jobs-transcricao.md](../standards/api/jobs-transcricao.md#dead-job)).
- **Staging** (`eclume-staging`, 127.0.0.1:18444): `staging.sh up` for the proofs,
  `staging.sh down` afterwards; the nightly rehearsal brings it up and down by itself. Rehearsal failure: see
  `estado/ensaio.json` and the end of `backups/ensaio.log`.
- **Web E2E against the real backend** in an ephemeral stack, without touching production:
  `remote-run . 'bash deploy/e2e-real.sh'` ([frontend-web.md](../standards/code/frontend-web.md)).
- **Hugging Face token:** write it in Administração → Locutores (wins over the file) or change
  `/srv/eclume/secrets/hf_token` (600). The worker rereads it on every job, without restarting
  ([worker-gpu.md](worker-gpu.md)).
- **Desktop installers:** `deploy/publish-desktop.sh` writes to `/srv/eclume/downloads/`,
  which Caddy already serves ([host-setup.md](host-setup.md), installers section). Since 0.2.0,
  the release embeds the address and the CA fingerprint of this server (variables
  `ECLUME_SERVER_URL` and `ECLUME_SERVER_CA_SHA256`): changing the root CA (the switchover of the rotation above)
  or the address requires updating the variables and shipping a new release
  ([desktop-distribuicao.md](../standards/code/desktop-distribuicao.md#server-embedded-in-the-installer)).
  Publishing is `bash deploy/release-desktop.sh --publish --notes "<text>"` (compiles on the host, without
  Actions; `--plan` beforehand shows what would go out) and, with the release created,
  `ssh holetz@192.168.15.199 'bash -s -- desktop-v<version>' < deploy/publish-desktop.sh`.
- **Logs:** one JSON line per record (`ts`, `level`, `logger`, `msg` and, when present,
  `request_id`, `recording_id`, `revision`, `job_id`); every API response carries `X-Request-ID`.
  To follow a request or a job:
  `"${P[@]}" logs --no-log-prefix server | grep '"request_id": "<id>"'` (or `"recording_id": "<id>"`
  in the workers). Fields and what never goes in are in
  [server-nucleo.md](../standards/code/server-nucleo.md#logs).
- **Health and readiness:** `/api/v1/health/ready` returns 503 naming Postgres, Redis or MinIO as down, and is
  the `server` healthcheck; the workers have a healthcheck through the queues' heartbeat keys
  (`"${P[@]}" ps` shows `unhealthy`). The admin Saúde numbers from the terminal:
  `"${P[@]}" exec server eclume-server saude --json`.
- **Alerts (`watchdog.sh`):** the `# eclume-watchdog` cron runs `/srv/eclume/bin/watchdog.sh` every 5 min
  (`deploy.sh` installs it). It warns when: disk ≥ 85%; backup, off-host copy or rehearsal without
  `ok` for more than 26 h (`estado/*.json`; without them, the last `ok:` line of `backup.log`);
  a container of the `eclume` project `unhealthy`, restarting or stopped in two consecutive rounds; the Docker
  daemon unreachable (`docker info` failing; the run ends there); a job dispatched to the GPU queue more than 2 h ago
  and still waiting (time held in the database by the fair queue does not count); 3 or more failures in 24 h or any `provider_auth`; Claude
  token expiring in 30 days; `nvidia-smi` failing or no GPU worker heartbeat; `saude --json`
  not responding. Each alert goes out once, repeats every 6 h and sends the back-to-normal notice;
  state in `/srv/eclume/estado/vigia/`. Limits per environment (`WATCHDOG_DISK_PCT`,
  `WATCHDOG_BACKUP_HOURS`, `WATCHDOG_TOKEN_DAYS`, `WATCHDOG_REPEAT_HOURS`; the `VIGIA_*` names are still read). To see without sending:
  `ssh holetz@192.168.15.199 /srv/eclume/bin/watchdog.sh --simulate`. **Channel:** not yet decided
  (holetz/eclume#93, task 5.3); until then the alerts go to `estado/vigia/alertas.log` and to the
  syslog (`journalctl -t eclume-watchdog`).
- **Disk:** `deploy.sh` shows the usage in `--plan`. To free space, run
  `docker --context gpu-host builder prune -f --filter until=720h`; never do `image prune -a`,
  because it would delete images of the personal services.
- **Redis does not come back after a restart (502 on every page):** `redis` stays `Restarting` and its
  log shows `-NOPERM ACLs rules changed between the moment the transaction was accumulated and the EXEC
  call`, then `Bad file format reading the append only file`. Redis 7.4 replays the AOF's MULTI/EXEC
  as `default`; a `user default off` with no grant refuses them (the outage of 2026-12-02). The
  `redis-conf` line `user default off ~* &* +@all` prevents it, and `deploy/test_redis_aof_reload.py`
  proves the reload. To recover, set the AOF aside (the data is transient: queues, progress and
  heartbeats; an interrupted job is marked `worker_lost`/`job_lost` and retranscribed) and start again:
  `"${P[@]}" stop redis`, then
  `ssh holetz@192.168.15.199 'sudo mv /srv/eclume/redis /srv/eclume/redis.bad-$(date +%F) && sudo mkdir /srv/eclume/redis'`
  (the whole folder, as in the cutover above, so `appendonlydir/` and `dump.rdb` go together),
  then `"${P[@]}" up -d redis`; delete `redis.bad-*` once the stack is healthy.

## Coexistence with other services on the host

In the reference deployment another application uses 443, its own compose project, its own containers and its data in
`/srv/<application>`. eclume
uses 8443, the `eclume` project, the `eclume-prod-*` volumes and the data in `/srv/eclume`,
with its own CA, network and Caddy. No command here touches the containers, volumes or images of
that application or of the personal services (Jellyfin, *arr, qBittorrent, Samba). After a deploy,
the other application's own health check must keep answering as before.
