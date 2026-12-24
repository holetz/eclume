#!/usr/bin/env bash
# Loads the eclume GNOME extension in a real GNOME Shell of each version and uses it: the keys, the
# paste, the windows, off and on. Run it before adding a number to `shell-version`
# (docs/standards/code/desktop-interface.md, GNOME Shell extension).
#
#   bash desktop/scripts/gnome-shell/prove.sh [gnome-version ...]     (default: every version below)
#
# Each Shell is headless, in a container with no network, no socket of the host and a memory limit,
# one at a time. It never touches the session of whoever runs it. The images stay, 1.3 GB each:
# `docker rmi eclume-gnome-shell:<version>` when done. What it does not cover: a real keyboard, a GPU,
# several monitors, scaling and the lock screen.
set -euo pipefail

declare -A FEDORA=([46]=40 [47]=41 [48]=42 [49]=43 [50]=44)

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
prefix="${ECLUME_GNOME_PREFIX:-eclume-gnome-shell}"
status=0
# Docker writes the id only of a container this run created. Two runs that meet collide on the name, and
# the one that loses must leave the other's container alone.
own="$(mktemp -d)"
cleanup() {
  if [ -s "$own/id" ]; then docker rm --force "$(cat "$own/id")" >/dev/null 2>&1 || true; fi
  rm -rf "$own"
}
trap cleanup EXIT
if [ $# -eq 0 ]; then set -- 46 47 48 49 50; fi
for version in "$@"; do
  fedora="${FEDORA[$version]:-}"
  if [ -z "$fedora" ]; then
    echo "no Fedora release known for GNOME $version: add it to FEDORA in $0" >&2
    exit 2
  fi
  image="$prefix:$version"
  docker build --quiet --build-arg "FEDORA=$fedora" --tag "$image" - <"$here/Dockerfile" >/dev/null
  for scenario in supported unsupported; do
    rm -f "$own/id"
    docker run --rm --cidfile "$own/id" --name "$prefix-$version-$scenario" \
      --network none --memory 1500m --cap-drop ALL --security-opt no-new-privileges \
      --volume "$here:/drive:ro" --volume "$here/../../gnome-extension:/extension:ro" \
      "$image" bash /drive/inside.sh "$scenario" || status=1
  done
done
exit "$status"
