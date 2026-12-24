#!/usr/bin/env bash
# The eclume quality gate, the part that runs on the GPU host from the tree extracted from the
# commit's `git archive` (deploy/gate.sh sends it and calls this script). Publishes on the commit, as the
# `eclume/gate` status, whether every pillar of deploy/pillars.sh is proved: by its job of ci.yml on
# GitHub, or here when it needs what only this host has (`GATE_ONLY` in deploy/gate.py).
# Contract: docs/standards/code/monorepo.md.
#
# CI comes first: while a run of this tree is going the gate waits, holding no slot, and what CI failed or
# did not prove ends it there, with nothing run on the host. `audit`, whose proof lasts one UTC day, runs
# here when CI has none of today. `--host` asks CI nothing and runs every pillar here.
#
# Here each pillar runs in a container of the eclume-gate:<Rust> image (CPU, memory and priority limited,
# uid 1000, no Docker socket and no gh token), against the test services and the mock of the eclume-gate
# compose project.
#
# The pillars are the ones the diff since the last green SHA in the history requires (path map in
# deploy/gate.py, the same as the CI filters); the others are skipped and the status names them.
# With no green SHA to find (first run, rewritten history), it runs them all.
#
# A published green leaves a proof record, proofs/<tree>.json: when and where each pillar ran.
# The gate of another commit with that same tree publishes `success` from it, without running, while
# every commit the record names is still green; `audit` runs again if its proof is of another UTC day.
#
# A gate the pre-push hook fires (`--supersedable`) exits without running when `main` has already
# moved past the SHA (publishes `eclume/gate` = error "superseded by <sha>"; the deploy uses the tip);
# a gate requested by hand for a SHA is never abandoned.
# The gpu-e2e pillar (gate only) runs on the host, outside the container, through deploy/gpu-e2e.sh.
# Every gate container carries `--cpu-shares 256`: production shares the host with the gate and wins the CPU.
# Each run prunes logs and proof records older than 30 days, build images of old Rust versions and abandoned
# `src-*` trees.
#
# Usage: bash <tree>/deploy/gate-host.sh --sha <sha> [--pillars a,b] [--all] [--host] [--supersedable]
#   --pillars       runs only these pillars, here, and publishes no status (partial run).
#   --supersedable  abandons the SHA if `main` has moved past it (pre-push uses it; a manual request does not).
#   --all           requires every pillar, without looking at the diff or at the proof of another commit.
#   --host          runs here the pillars of CI too, for when GitHub Actions is down.
# Variables: ECLUME_DISK_LIMIT (90), ECLUME_GATE_MEMORY (ceiling per container, 4g),
#            ECLUME_GATE_CACHE_GB (cache budget, 25), ECLUME_GATE_DIR (~/eclume-gate),
#            ECLUME_GATE_SLOTS (gates at once, 2), ECLUME_GATE_JOBS (pillars at once per gate, 2),
#            ECLUME_GATE_CPUS (CPUs per pillar container, 3), ECLUME_GATE_CI_WAIT (minutes for CI to end, 45),
#            ECLUME_GATE_CI_INTERVAL (seconds between two questions, 30), ECLUME_GPU_E2E_WAIT (minutes gpu-e2e
#            waits for the GPU: 75, or 20 with --pillars).
# Measured on 2026-10-01 (holetz/eclume#89), with every pillar here and production up: 16 to 21 minutes; memory peak of
# ~2.6 GiB (windows and desktop, at link time), ~1.7 GiB in web-browser and < 1 GiB in the others;
# ~15 GB of caches after two runs.
set -euo pipefail
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$SRC"

REPO=holetz/eclume
CONTEXT=eclume/gate
GATE_DIR="${ECLUME_GATE_DIR:-$HOME/eclume-gate}"
DISK_LIMIT="${ECLUME_DISK_LIMIT:-90}"
MEMORY="${ECLUME_GATE_MEMORY:-4g}"
CACHE_GB="${ECLUME_GATE_CACHE_GB:-25}"
SLOTS="${ECLUME_GATE_SLOTS:-2}"
JOBS="${ECLUME_GATE_JOBS:-2}"
CPUS="${ECLUME_GATE_CPUS:-3}"
CI_WAIT="${ECLUME_GATE_CI_WAIT:-45}"
CI_INTERVAL="${ECLUME_GATE_CI_INTERVAL:-30}"
NDK="${ECLUME_GATE_NDK:-$HOME/android-sdk/ndk/28.2.13676358}"
# The SDK and JDK of mobile/scripts/android-sdk.sh, read-only, for the android pillar.
ANDROID_SDK="${ECLUME_GATE_ANDROID_SDK:-$HOME/android-sdk}"
JDK="${ECLUME_GATE_JDK:-$HOME/jdk-21}"
# The images carry the Rust version of desktop/rust-toolchain.toml in their tag.
RUST="$(sed -n 's/^channel = "\(.*\)"/\1/p' desktop/rust-toolchain.toml)"
IMG="eclume-gate:$RUST"
SHA=""
REQUESTED=""
FORCE_ALL=0
HOST=0
SUPERSEDABLE=0
CPU_SHARES=256

while [[ $# -gt 0 ]]; do
  case "$1" in
    --sha) SHA="${2:?--sha needs the commit}"; shift 2 ;;
    --pillars) REQUESTED="${2:?--pillars needs the list}"; shift 2 ;;
    --all) FORCE_ALL=1; shift ;;
    --host) HOST=1; shift ;;
    --supersedable) SUPERSEDABLE=1; shift ;;
    *) echo "Unknown flag: $1" >&2; exit 2 ;;
  esac
done
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "--sha needs the commit's full SHA." >&2; exit 2; }

mapfile -t EVERY < <(bash deploy/pillars.sh --list)
if [[ -n "$REQUESTED" ]]; then
  IFS=, read -r -a PILLARS <<< "$REQUESTED"
  PUBLISH=0
  HOST=1
else
  PILLARS=("${EVERY[@]}")
  PUBLISH=1
fi
# The production worker may hold its model for an hour after a job, so the gate that publishes outlasts it; a
# partial run, which someone is watching, gives up sooner.
GPU_WAIT="${ECLUME_GPU_E2E_WAIT:-${ECLUME_GPU_E2E_ESPERA:-$(( PUBLISH ? 75 : 20 ))}}"
SKIPPED=()
SINCE=""
REUSED_FROM=""

CACHE="$GATE_DIR/cache"
PROOFS="$GATE_DIR/proofs"
LOG="$GATE_DIR/logs/$SHA.log"
mkdir -p "$CACHE/registry" "$CACHE/home" "$CACHE/gradle" "$GATE_DIR/logs" "$PROOFS"

# Appended: another gate of this SHA may be writing here, and the earlier ones say why it was asked again.
[[ "$PUBLISH" -eq 0 ]] || exec > >(tee -a "$LOG") 2>&1
echo "Gate of $SHA · $(date -Is)"
start=$SECONDS

# Publishes the status once, through the host's gh.
post() {
  [[ "$PUBLISH" -eq 1 ]] || return 0
  gh api "repos/$REPO/statuses/$SHA" -f state="$1" -f context="$CONTEXT" -f description="$2" --silent 2>/dev/null \
    || return 1
  echo "Published $CONTEXT = $1: $2"
}

# Retries until the commit exists on GitHub (the pre-push hook fires the gate before the push finishes).
# Failing for 30 minutes, the result stays in the log.
published=0
publish() {
  local deadline=$((SECONDS + 1800))
  until post "$1" "$2"; do
    if (( SECONDS >= deadline )); then
      echo "Could not publish $CONTEXT = $1 in 30 minutes; the result stays in this log."
      return 0
    fi
    sleep 15
  done
}

compose() {
  ECLUME_TEST_PG_PORT=$((55633 + SLOT)) ECLUME_TEST_REDIS_PORT=$((56580 + SLOT)) \
    ECLUME_TEST_MINIO_PORT=$((59201 + SLOT)) ECLUME_MOCK_BIND=127.0.0.1 ECLUME_MOCK_PORT=$((4211 + SLOT)) \
    docker compose -p "$PROJECT" -f deploy/docker-compose.test.yml -f deploy/docker-compose.mock.yml \
    -f "$CPU_YML" "$@"
}

finish() {
  local code=$?
  if [[ "$PUBLISH" -eq 1 && "$published" -eq 0 ]]; then
    publish error "the gate could not prove (exit $code) · log $LOG"
  fi
  [[ -z "$SLOT" ]] || compose down -v --remove-orphans >/dev/null 2>&1 || true
  cd / && rm -rf "$SRC" "$SRC".p-*
}
trap finish EXIT

# Up to $SLOTS gates run at once, each holding one slot lock; the next one waits for a free slot.
# The slot names the compose project and offsets its ports, so concurrent gates never share services.
# The lock files keep their `.trava-*` names: gates of older SHAs, running the older script, take the
# same locks, so the name must not change between versions.
SLOT=""
take_slot() {
  local i waiting=0 tip
  while [[ -z "$SLOT" ]]; do
    for ((i = 0; i < SLOTS; i++)); do
      exec 9>"$GATE_DIR/.trava-$i"
      if flock -n 9; then SLOT=$i; break; fi
      exec 9>&-
    done
    if [[ -z "$SLOT" ]]; then
      if (( ! waiting )); then
        waiting=1
        echo "Waiting for a free gate slot ($SLOTS busy)…"
        publish pending "waiting for a free gate slot · log $LOG"
      fi
      sleep 15
    fi
  done
  PROJECT="eclume-gate-$SLOT"
  echo "Gate slot $SLOT (project $PROJECT)"
  start=$SECONDS

  # The CPU weight of the test services and the mock comes in through an extra file, without touching
  # the compose files CI also uses.
  CPU_YML="$GATE_DIR/cpu-shares-$SLOT.yml"
  printf 'services:\n' > "$CPU_YML"
  local service
  for service in postgres redis minio mock; do
    printf '  %s:\n    cpu_shares: %s\n' "$service" "$CPU_SHARES" >> "$CPU_YML"
  done

  # A gate fired by pre-push that `main` has already passed does not run: the tip has its own gate
  # (and its diff since the last green covers this SHA). A tip that is equal, behind, diverged or
  # unreadable (the push still in flight) abandons nothing.
  if [[ "$SUPERSEDABLE" -eq 1 && "$PUBLISH" -eq 1 ]]; then
    tip="$(gh api "repos/$REPO/git/ref/heads/main" --jq .object.sha 2>/dev/null || true)"
    if [[ -n "$tip" && "$tip" != "$SHA" ]] \
        && [[ "$(gh api "repos/$REPO/compare/$SHA...$tip" --jq .status 2>/dev/null || true)" == ahead ]]; then
      publish error "superseded by ${tip:0:7}"
      published=1
      exit 0
    fi
  fi
}

# The nearest green SHA in the history of $1 (the `eclume/gate` status in success); empty if none.
last_green() {
  local c
  while read -r c; do
    [[ "$c" != "$1" ]] || continue
    if gh api "repos/$REPO/commits/$c/status" 2>/dev/null | python3 deploy/gate.py decide >/dev/null; then
      echo "$c"; return 0
    fi
  done < <(gh api "repos/$REPO/commits?sha=$1&per_page=30" --jq '.[].sha' 2>/dev/null)
}

# The git tree of a commit; empty when GitHub does not say (gh prints the error body on stdout).
tree_of() {
  local tree
  tree="$(gh api "repos/$REPO/git/commits/$1" --jq .tree.sha 2>/dev/null || true)"
  [[ ! "$tree" =~ ^[0-9a-f]{40}$ ]] || echo "$tree"
}

# Takes the proof of this SHA's tree from another commit's gate: what is left to run goes to PILLARS and
# the rest to SKIPPED. Fails, saying why, when the record proves nothing: then the gate runs.
reuse_proof() {
  local record="$PROOFS/$TREE.json" answer line p
  [[ -n "$TREE" && -s "$record" ]] || { echo "No proof of the tree ${TREE:-GitHub did not tell}."; return 1; }
  answer="$(python3 deploy/gate.py proof --tree "$TREE" --sha "$SHA" --day "$(date -u +%F)" < "$record")" \
    || { echo "Proof of the tree $TREE not used: $answer."; return 1; }
  mapfile -t line <<< "$answer"
  for p in "${line[@]:2}"; do
    gh api "repos/$REPO/commits/$p/status" 2>/dev/null | python3 deploy/gate.py decide >/dev/null \
      || { echo "Proof of the tree $TREE not used: $CONTEXT is no longer success on $p."; return 1; }
  done
  REUSED_FROM="${line[0]}"
  IFS=, read -r -a PILLARS <<< "${line[1]}"
  for p in "${EVERY[@]}"; do
    [[ " ${PILLARS[*]} " == *" $p "* ]] || SKIPPED+=("$p")
  done
  echo "Same tree as $REUSED_FROM ($TREE): reused ${SKIPPED[*]}; runs again ${PILLARS[*]:-none}. Where each one ran:"
  cat "$record"
}

# What CI proves of the pillars it has a job for (deploy/ci_proof.py): the proved and the failed ones get
# their result, and ON_HOST keeps what is left to run here. While a run of this tree is going, or GitHub
# does not answer, asks again until the wait is over; without any run, only for five minutes, the time for
# one to appear after a push. What CI failed or did not prove leaves nothing to run here: no GPU for a
# commit CI did not clear, and the pillar without a result makes the status an `error`.
ask_ci() {
  local asked=() pillar state at url answer code waiting=0 none_since="" refused=0
  ON_HOST=()
  for pillar in "${PILLARS[@]}"; do
    if grep -qx "$pillar" <<< "$GATE_ONLY"; then ON_HOST+=("$pillar"); else asked+=("$pillar"); fi
  done
  (( ${#asked[@]} > 0 )) || return 0
  while true; do
    code=0
    answer="$(python3 deploy/ci_proof.py --repo "$REPO" --sha "$SHA" --pillars "$(IFS=,; echo "${asked[*]}")")" || code=$?
    [[ "$code" -ne 0 ]] || break
    if [[ "$code" -eq 1 ]]; then
      [[ -n "$none_since" ]] || none_since=$SECONDS
      (( SECONDS - none_since < 300 )) || break
    fi
    (( SECONDS - start < CI_WAIT * 60 )) || break
    if (( ! waiting )); then
      waiting=1
      echo "Waiting up to $CI_WAIT minutes for CI, asking every $CI_INTERVAL s:"; echo "$answer"
      publish pending "waiting for CI · log $LOG"
    fi
    sleep "$CI_INTERVAL"
  done
  echo "CI on this tree:"; echo "$answer"
  while read -r pillar state at url _; do
    case "$state" in
      proved) RESULT[$pillar]=0; STARTED[$pillar]="$at"; WHERE[$pillar]="$url" ;;
      failed) RESULT[$pillar]=1; refused=1 ;;
      *) if [[ "$pillar" == audit ]]; then ON_HOST=(audit "${ON_HOST[@]}"); else refused=1; fi ;;
    esac
  done <<< "$answer"
  (( refused )) || return 0
  ON_HOST=()
  echo "CI did not clear this commit, so nothing runs on the host. After fixing what failed, or for what has no proof:"
  echo "  gh workflow run ci.yml -R $REPO --ref <a branch whose tip is this commit>, then this gate again;"
  echo "  with GitHub Actions down, every pillar here: bash deploy/gate.sh --host $SHA"
}

GATE_ONLY="$(python3 deploy/gate.py pillars --gate-only)"
declare -A RESULT=() STARTED=() WHERE=()
# With every pillar here the gate chooses them holding the slot: the previous run may have just published a
# newer green, and saved this one most of its time.
[[ "$HOST" -eq 0 ]] || take_slot

# The pillars the diff from the last green SHA to the SHA requires. Any failure to know the diff requires
# them all.
TREE=""
if [[ "$PUBLISH" -eq 1 && "$FORCE_ALL" -eq 0 ]]; then
  # The hook fires the gate before the push reaches GitHub: without the commit there, the history
  # would not find the green and would run them all.
  for _ in $(seq 1 20); do
    gh api "repos/$REPO/commits/$SHA" --silent 2>/dev/null && break
    sleep 15
  done
  TREE="$(tree_of "$SHA")"
  if reuse_proof; then
    :
  elif green="$(last_green "$SHA" || true)"; [[ -z "$green" ]]; then
    echo "No green SHA in the history of $SHA: running every pillar."
  elif files="$(gh api "repos/$REPO/compare/$green...$SHA" --paginate \
      --jq '.files[] | .filename, (.previous_filename // empty)' 2>/dev/null)" \
      && required_txt="$(printf '%s\n' "$files" | python3 deploy/gate.py pillars --stdin)"; then
    mapfile -t required <<< "$required_txt"
    [[ -n "${required[0]:-}" ]] || required=()
    # GitHub's compare lists at most 300 files: from there on the diff may be truncated.
    if (( $(printf '%s\n' "$files" | grep -c .) >= 300 )); then
      echo "Diff from $green to $SHA too large to list: running every pillar."
    elif [[ -z "$files" ]]; then
      # The same tree as the green one: only its proof record, refused above, could stand for a run.
      echo "No change since the green $green, and no proof of its tree: running every pillar."
    else
      PILLARS=("${required[@]}")
      SINCE="$green"
      for p in "${EVERY[@]}"; do
        [[ " ${PILLARS[*]} " == *" $p "* ]] || SKIPPED+=("$p")
      done
      echo "Diff since the last green $green: required ${PILLARS[*]:-none}; skipped ${SKIPPED[*]:-none}."
    fi
  else
    echo "Could not get the diff from $green to $SHA: running every pillar."
  fi
fi
echo "Pillars: ${PILLARS[*]:-none}"
ON_HOST=("${PILLARS[@]}")
[[ "$HOST" -eq 1 ]] || ask_ci

# --- pruning: what the gate leaves behind -------------------------------------------------------
find "$GATE_DIR/logs" -name '*.log' -mtime +30 -delete 2>/dev/null || true
find "$PROOFS" -name '*.json' -mtime +30 -delete 2>/dev/null || true
find "$GATE_DIR" -maxdepth 1 -name 'src-*' -mtime +1 -exec rm -rf {} + 2>/dev/null || true
# Build images of old Rust versions (not the current one); docker refuses to remove the ones in use.
docker images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null \
  | grep -E '^eclume-(gate|desktop-build|desktop-build-windows|mobile-build):' \
  | grep -vF ":$RUST" | xargs -r docker rmi >/dev/null 2>&1 || true

if (( ${#ON_HOST[@]} > 0 )); then
[[ -n "$SLOT" ]] || take_slot
echo "On the host: ${ON_HOST[*]}"
publish pending "running ${#ON_HOST[@]} pillars on the host · log $LOG"

pct="$(df --output=pcent / | tail -n 1 | tr -dc 0-9)"
echo "Host disk: ${pct}% (limit ${DISK_LIMIT}%) · memory ceiling per pillar: $MEMORY"
(( pct < DISK_LIMIT )) || { echo "Host disk at ${pct}%: gate refused."; exit 3; }
# Cache budget: above it, the cargo target/ folders (most of it) start from scratch, except one the other
# gate is building in.
cache_gb="$(du -s --block-size=1G "$CACHE" | cut -f1)"
if (( cache_gb > CACHE_GB )); then
  echo "Caches at ${cache_gb} GB, above ${CACHE_GB} GB: deleting the cargo target/ folders."
  for target in "$CACHE"/target-*; do
    ( flock -n 7 && rm -rf "$target" ) 7>"$GATE_DIR/.trava-${target##*/}" || echo "Kept ${target##*/}, in use."
  done
fi

# --- images: the release base images, if missing, and the gate's (layers cached) -----------------
export BUILDKIT_PROGRESS=plain
docker image inspect "eclume-desktop-build:$RUST" >/dev/null 2>&1 \
  || docker build -q -t "eclume-desktop-build:$RUST" -f desktop/build.Dockerfile desktop
docker image inspect "eclume-desktop-build-windows:$RUST" >/dev/null 2>&1 \
  || docker build -q --build-arg "RUST=$RUST" -t "eclume-desktop-build-windows:$RUST" - < desktop/build-windows.Dockerfile
read -r quenching _ < .quenching-version
[[ "$quenching" =~ ^[0-9a-f]{40}$ ]] || { echo ".quenching-version does not start with a full commit SHA."; exit 3; }
# From here on by the ID: the tag names only the Rust version, and a gate of another commit, with another
# quenching or Dockerfile, may take it before these pillars start.
IMG="$(docker build -q --build-arg "RUST=$RUST" --build-arg "QUENCHING_SHA=$quenching" -t "$IMG" - < deploy/gate.Dockerfile)"
[[ -n "$IMG" ]] || { echo "docker build did not say which image it built."; exit 3; }

# --- services: Postgres, Redis, MinIO and the mock, on the project network ----------------------
# Not for the short gate: these pillars use none of them.
NETWORK=bridge
for pillar in "${ON_HOST[@]}"; do
  case "$pillar" in audit|claude|gpu-e2e) ;; *) NETWORK="${PROJECT}_default" ;; esac
done
[[ "$NETWORK" == bridge ]] || compose up -d --wait

# Each pillar runs from its own copy of the tree: npm ci, uv sync and the builds write into it, and
# two pillars sharing one tree would race. Up to $JOBS run at once; gpu-e2e runs alone at the end,
# under a host-wide GPU lock, because it needs the host's docker and the only GPU.
PARTS="$GATE_DIR/parts-$SHA-$SLOT"
rm -rf "$PARTS" && mkdir -p "$PARTS"
run_pillar() {
  local pillar="$1" tree="$SRC.p-$1" t0=$SECONDS
  set +e
  date -u +%FT%TZ > "$PARTS/$pillar.at"
  echo "=== pillar $pillar · $(date -Is) ==="
  # cargo takes a source for built when it is older than the artifacts in target/, which the slots
  # share: the other gate must not build there during this pillar, and the copy is dated after its
  # last build, not at the extraction, which came before the wait for a slot.
  case "$pillar" in
    desktop|mobile|windows|android)
      exec 7>"$GATE_DIR/.trava-target-$pillar"
      flock -n 7 || { echo "Waiting for the other gate to leave target-$pillar…"; flock 7; } ;;
    # web-browser measures a time bound, and pytest keeps $CPUS processes busy: never at the same time, in
    # this gate or in the other. Two pythons do not disturb each other.
    python|web-browser)
      exec 7>"$GATE_DIR/.trava-speed"
      local turn=-x; [[ "$pillar" == web-browser ]] || turn=-s
      flock -n "$turn" 7 || { echo "Waiting for python and web-browser to take turns…"; flock "$turn" 7; } ;;
  esac
  # After the lock: the pruning of another gate may have just deleted it, and docker would create it as root.
  mkdir -p "$CACHE/target-$pillar"
  rm -rf "$tree" && cp -a --no-preserve=timestamps "$SRC" "$tree"
  # The mock only for the pillars that have it in CI: with ECLUME_MOCK_URL, the eclume-sync test in
  # desktop would stop skipping, and some fixture URLs (127.0.0.1:4010) do not reach the mock.
  local mock=()
  case "$pillar" in contracts|web-browser) mock=(-e ECLUME_MOCK_URL=http://mock:4010) ;; esac
  # The host's Claude credential, read-only, and the CLI binary go into the claude pillar and no other.
  local claude=()
  if [[ "$pillar" == claude ]]; then
    claude=(-v "$HOME/.claude/.credentials.json:/tmp/.claude/.credentials.json:ro"
      -v "$(readlink -f "$HOME/.local/bin/claude"):/usr/local/bin/claude:ro")
  fi
  docker run --rm --name "$PROJECT-$pillar" --network "$NETWORK" \
    --cpus "$CPUS" --cpu-shares "$CPU_SHARES" --memory "$MEMORY" --memory-swap "$MEMORY" --shm-size 1g -u 1000:1000 \
    -e HOME=/tmp -e CI=1 -e CARGO_BUILD_JOBS="$CPUS" -e CARGO_TARGET_DIR=/target \
    -e ECLUME_E2E_WORKERS="$CPUS" -e ECLUME_PYTEST_WORKERS="$CPUS" -e ECLUME_SKIPS=gate \
    -e npm_config_cache=/tmp/.cache/npm -e UV_PYTHON_INSTALL_DIR=/tmp/.cache/uv-python \
    -e UV_LINK_MODE=copy -e ECLUME_ANDROID_NDK=/opt/ndk \
    -e ECLUME_ANDROID_SDK=/opt/android-sdk -e ECLUME_ANDROID_JDK=/opt/jdk -e GRADLE_USER_HOME=/opt/gradle \
    -e ECLUME_TEST_DATABASE_URL=postgresql+asyncpg://eclume:eclume@postgres:5432/eclume \
    -e ECLUME_TEST_REDIS_URL=redis://redis:6379 -e ECLUME_TEST_S3_ENDPOINT=http://minio:9000 \
    "${mock[@]}" "${claude[@]}" \
    -v "$tree:/src" -v "$CACHE/target-$pillar:/target" -v "$CACHE/registry:/opt/cargo/registry" \
    -v "$CACHE/home:/tmp/.cache" -v "$NDK:/opt/ndk:ro" \
    -v "$ANDROID_SDK:/opt/android-sdk:ro" -v "$JDK:/opt/jdk:ro" -v "$CACHE/gradle:/opt/gradle" \
    -w /src "$IMG" nice -n 10 bash deploy/pillars.sh "$pillar"
  local code=$?
  rm -rf "$tree"
  echo "=== pillar $pillar: exit $code in $((SECONDS - t0))s ==="
  echo "$code" > "$PARTS/$pillar.rc"
}

# What gpu-e2e.sh does, with the GPU held. One limit covers both waits: for the other gate to leave the GPU and
# for production to free it.
gpu_e2e() {
  local limit=$((SECONDS + GPU_WAIT * 60))
  if ! flock -n 8; then
    echo "GPU busy (the other gate is using it); waiting (up to $GPU_WAIT min)…"
    flock -w $((GPU_WAIT * 60)) 8 || { echo "gpu-e2e inconclusive: the other gate kept the GPU for $GPU_WAIT min."; return 75; }
  fi
  ECLUME_GPU_E2E_WAIT=$(((limit - SECONDS + 59) / 60)) ECLUME_GATE_IMAGE="$IMG" ECLUME_GATE_CACHE_HOME="$CACHE/home" \
    bash deploy/gpu-e2e.sh 2>&1
}

# Passes its output on, and says in the status that it waits for the GPU and that it no longer does. Only once
# each, without the retries of `publish`: they would hold the output, and the result comes right after.
gpu_status() {
  local line waited=0
  while IFS= read -r line || [[ -n "$line" ]]; do
    printf '%s\n' "$line"
    case "$waited $line" in
      "0 GPU busy "*) waited=1; post pending "waiting for the GPU, up to $GPU_WAIT min · log $LOG" || true ;;
      "1 ::group::compose up"*) waited=2; post pending "running gpu-e2e on the host · log $LOG" || true ;;
    esac
  done
}

GPU=0
RUNNING=()
# web-browser starts last: waiting for python, it would hold one of the $JOBS places.
mapfile -t ON_HOST < <(printf '%s\n' "${ON_HOST[@]}" | awk '$0 == "web-browser" { last = $0; next } { print } END { if (last) print last }')
for pillar in "${ON_HOST[@]}"; do
  if [[ "$pillar" == gpu-e2e ]]; then GPU=1; continue; fi
  while (( $(jobs -rp | wc -l) >= JOBS )); do wait -n || true; done
  echo "=== pillar $pillar started · $(date -Is) ==="
  run_pillar "$pillar" > "$PARTS/$pillar.log" 2>&1 &
  RUNNING+=("$!")
done
# By PID: in bash 5.2 a bare `wait` also waits for the log's `tee`, which only ends with this script.
(( ${#RUNNING[@]} == 0 )) || wait "${RUNNING[@]}" || true
for pillar in "${ON_HOST[@]}"; do
  [[ "$pillar" != gpu-e2e ]] || continue
  cat "$PARTS/$pillar.log"
  RESULT[$pillar]="$(cat "$PARTS/$pillar.rc" 2>/dev/null || echo 1)"
  STARTED[$pillar]="$(cat "$PARTS/$pillar.at" 2>/dev/null || true)"
done
rm -rf "$PARTS"

# gpu-e2e needs the host's docker and GPU, which the pillar container lacks: it runs here, on the
# host, and the script starts the eclume-gpu-test compose and runs pytest in a separate eclume-gate container.
# Exits 75 (inconclusive) with the GPU busy past the wait; the status becomes "no proof: gpu-e2e".
if [[ "$GPU" -eq 1 ]]; then
  pillar=gpu-e2e
  echo "=== pillar $pillar · $(date -Is) ==="
  t0=$SECONDS
  STARTED[$pillar]="$(date -u +%FT%TZ)"
  set +e
  gpu_e2e 8>"$GATE_DIR/.trava-gpu" | gpu_status
  RESULT[$pillar]=${PIPESTATUS[0]}
  set -e
  echo "=== pillar $pillar: exit ${RESULT[$pillar]} in $((SECONDS - t0))s ==="
fi
fi

results=""
for pillar in "${PILLARS[@]}"; do
  # One without a result has no proof, and `describe` says so.
  [[ -z "${RESULT[$pillar]:-}" ]] || results+="$pillar ${RESULT[$pillar]}"$'\n'
done
echo "Result:"; printf '%s' "$results"

if [[ "$PUBLISH" -eq 0 ]]; then
  published=1
  out=0
  for pillar in "${PILLARS[@]}"; do
    [[ "${RESULT[$pillar]}" -eq 0 ]] || out=1
  done
  # Only an inconclusive gpu-e2e (75): the partial run exits 75, distinct from failure.
  if [[ "$out" -eq 1 ]]; then
    for pillar in "${PILLARS[@]}"; do
      [[ "${RESULT[$pillar]}" -eq 0 || ( "$pillar" == gpu-e2e && "${RESULT[$pillar]}" -eq 75 ) ]] || exit 1
    done
    exit 75
  fi
  exit 0
fi
mapfile -t out < <(printf '%s' "$results" | python3 deploy/gate.py describe --duration "$((SECONDS - start))" --log "$LOG" \
  --skipped "$(IFS=,; echo "${SKIPPED[*]:-}")" --since "$SINCE" --reused-from "$REUSED_FROM")

# --- proof record of the tree --------------------------------------------------------------------
# A failure takes the proof of the tree back, before the status, which may wait for GitHub; an error (a busy
# GPU, no disk) says nothing about it. When GitHub does not say which tree failed, any record may be the one,
# and a later commit would reuse that green: all of them go, which only costs running again.
[[ -n "$TREE" ]] || TREE="$(tree_of "$SHA")"
if [[ "${out[0]}" == failure && -n "$TREE" ]]; then
  rm -f "$PROOFS/$TREE.json"
elif [[ "${out[0]}" == failure ]]; then
  rm -f "$PROOFS"/*.json
  echo "GitHub did not tell the tree of $SHA: every proof record was taken back."
fi
publish "${out[0]}" "${out[1]}"
published=1

# A green says where each pillar ran: the ones left out come from the record of the tree the run was
# reduced from, and without one nothing is written.
if [[ -n "$TREE" && "${out[0]}" == success && ( -z "$REUSED_FROM" || ${#PILLARS[@]} -gt 0 ) ]]; then
  base=""
  [[ -z "$REUSED_FROM" ]] || base="$TREE"
  [[ -z "$SINCE" ]] || base="$(tree_of "$SINCE")"
  if for pillar in "${PILLARS[@]}"; do echo "$pillar ${STARTED[$pillar]} ${WHERE[$pillar]:-host}"; done \
      | python3 deploy/gate.py record --tree "$TREE" --sha "$SHA" --base "$PROOFS/$base.json" > "$PROOFS/.new-$$"; then
    mv "$PROOFS/.new-$$" "$PROOFS/$TREE.json"
    echo "Proof of the tree $TREE recorded."
  else
    rm -f "$PROOFS/.new-$$"
    echo "No proof record for the tree $TREE: its base has none."
  fi
fi
[[ "${out[0]}" == success ]]
