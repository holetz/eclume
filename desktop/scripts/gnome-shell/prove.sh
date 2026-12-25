#!/usr/bin/env bash
# Loads the eclume GNOME extension in a real GNOME Shell of each version and uses it: the keys, the
# paste, the windows, off and on. Run it before adding a number to `shell-version`
# (docs/standards/code/desktop-interface.md, GNOME Shell extension).
#
#   bash desktop/scripts/gnome-shell/prove.sh [gnome-version ...]     (default: every version below)
#
# Each Shell is headless, in a container with no network, no socket of the host and 1500 MB of memory,
# swap included, one at a time. It never touches the session of whoever runs it. A scenario that takes
# more than 300 s (ECLUME_GNOME_TIMEOUT, a positive whole number of seconds) fails, and so does a
# `docker create` or `docker rm` that takes more than 60 s. A container that cannot be removed ends
# the run, so that no other starts beside it. Ctrl+C removes the container and ends the run with an
# error. The image build has neither limit. The images stay, 1.3 GB each:
# `docker rmi eclume-gnome-shell:<version>` when done. What it does not cover: a real keyboard, a GPU,
# several monitors, scaling and the lock screen.
set -euo pipefail

declare -A FEDORA=([46]=40 [47]=41 [48]=42 [49]=43 [50]=44 [51]=45)

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
prefix="${ECLUME_GNOME_PREFIX:-eclume-gnome-shell}"
limit="${ECLUME_GNOME_TIMEOUT:-300}"
if ! [[ "$limit" =~ ^[1-9][0-9]*$ ]]; then
  echo "ECLUME_GNOME_TIMEOUT must be a positive whole number of seconds, not '$limit'" >&2
  exit 2
fi
status=0
client=""
# Docker writes the id only of a container this run created. Two runs that meet collide on the name, and
# the one that loses must leave the other's container alone.
own="$(mktemp -d)"
# `timeout` puts the Docker client in a process group of its own: Ctrl+C reaches this script only, which
# removes the container by force whatever the processes inside do with signals.
# Fails, and says so, when the container may still be there. `docker rm` can fail on a container that
# `--rm` is already removing, so what decides is whether Docker still lists it.
remove() {
  local id said left
  if [ -s "$own/id" ]; then
    id="$(cat "$own/id")"
    for _ in 1 2 3 4 5; do
      said="$(timeout 60 docker rm --force "$id" 2>&1)" || true
      if left="$(timeout 60 docker ps --all --quiet --filter "id=$id" 2>&1)" && [ -z "$left" ]; then
        rm -f "$own/id"
        return 0
      fi
      sleep 1
    done
    echo "could not remove the container $id: ${said:-$left}" >&2
    echo "remove it with: docker rm --force $id" >&2
    rm -f "$own/id"
    return 1
  fi
  rm -f "$own/id"
}
cleanup() {
  trap '' HUP INT TERM
  remove || true
  if [ -n "$client" ]; then kill "$client" 2>/dev/null || true; fi
  rm -rf "$own"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
if [ $# -eq 0 ]; then set -- 46 47 48 49 50 51; fi
for version in "$@"; do
  fedora="${FEDORA[$version]:-}"
  if [ -z "$fedora" ]; then
    echo "no Fedora release known for GNOME $version: add it to FEDORA in $0" >&2
    exit 2
  fi
  image="$prefix:$version"
  docker build --quiet --build-arg "FEDORA=$fedora" --tag "$image" - <"$here/Dockerfile" >/dev/null
  for scenario in supported unsupported; do
    # In the foreground: an interrupt waits here until Docker has written the id to remove.
    created=0
    timeout 60 docker create --rm --cidfile "$own/id" --name "$prefix-$version-$scenario" \
      --network none --memory 1500m --memory-swap 1500m --cap-drop ALL --security-opt no-new-privileges \
      --volume "$here:/drive:ro" --volume "$here/../../gnome-extension:/extension:ro" \
      "$image" bash /drive/inside.sh "$scenario" >/dev/null || created=$?
    if [ "$created" -ne 0 ]; then
      status=1
      if [ "$created" -eq 124 ]; then
        echo "GNOME Shell $version, $scenario: FAILED, docker create not finished after 60 s;" \
          "look for $prefix-$version-$scenario in: docker ps --all" >&2
      fi
      remove || exit 1
      continue
    fi
    # Waited for in the background, so a signal is acted on at once and not when the client ends.
    SECONDS=0
    timeout --signal=KILL "$limit" docker start --attach "$(cat "$own/id")" &
    client=$!
    if ! wait "$client"; then
      status=1
      if [ "$SECONDS" -ge "$limit" ]; then
        echo "GNOME Shell $version, $scenario: FAILED, not finished after ${limit} s" >&2
      fi
    fi
    client=""
    remove || exit 1
  done
done
exit "$status"
