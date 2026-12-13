#!/usr/bin/env bash
# Publishes a desktop app release on the host: downloads the GitHub Release assets (private) into
# /srv/eclume/downloads/<version>/, checks SHA256SUMS and only then swaps latest.json,
# instaladores.json and INSTALACAO.md at the root, which eclume's Caddy serves at /downloads/.
# Contract: docs/standards/code/desktop-distribuicao.md.
#
# Runs on the host (where `gh` is authenticated):
#   deploy/publish-desktop.sh [desktop-v<version>]       # without a tag: the latest desktop-v* release
# or, from the dev machine:
#   ssh <user>@<host> 'bash -s -- desktop-v0.1.0' < deploy/publish-desktop.sh
#
# Variables: DEST (default /srv/eclume/downloads), REPO (holetz/eclume), KEEP (versions kept, 3),
# FORCE=1 to point latest.json at a version older than the current one, or at one that lacks a platform of the
# current latest.json (the root swap is refused otherwise, e.g. after a --no-windows release). The deprecated pt-BR names (DESTINO, MANTER,
# FORCAR) still work as a fallback.
set -euo pipefail

DEST="${DEST:-${DESTINO:-/srv/eclume/downloads}}"
REPO="${REPO:-holetz/eclume}"
KEEP="${KEEP:-${MANTER:-3}}"
FORCE="${FORCE:-${FORCAR:-0}}"

tag="${1:-}"
if [ -z "$tag" ]; then
  tag=$(gh release list -R "$REPO" --limit 50 --json tagName \
    --jq '[.[] | select(.tagName | startswith("desktop-v"))][0].tagName // empty')
  [ -n "$tag" ] || { echo "no desktop-v* release in $REPO" >&2; exit 1; }
fi
case "$tag" in
  desktop-v*) ;;
  *) echo "invalid tag: $tag (expected desktop-v<version>)" >&2; exit 2 ;;
esac
version="${tag#desktop-v}"

mkdir -p "$DEST"
tmp=$(mktemp -d "$DEST/.downloading-XXXXXX")
trap 'rm -rf "$tmp"' EXIT

echo "downloading $tag from $REPO"
gh release download "$tag" -R "$REPO" -D "$tmp"
(cd "$tmp" && sha256sum -c --quiet SHA256SUMS)
published=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$tmp/latest.json")
[ "$published" = "$version" ] || { echo "latest.json says $published, the tag says $version" >&2; exit 1; }
chmod -R a+rX "$tmp"

# Decides the root swap before anything under $DEST changes, so a refusal leaves it untouched.
current=""
if [ -f "$DEST/latest.json" ]; then
  current=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$DEST/latest.json")
fi
newest=$(printf '%s\n%s\n' "$current" "$version" | sort -V | tail -n1)
swap_root=0
if [ -z "$current" ] || [ "$newest" = "$version" ] || [ "$FORCE" = 1 ]; then
  swap_root=1
  # Refuses a swap that would drop a platform the installed apps poll for (e.g. a --no-windows release).
  if [ -n "$current" ] && [ "$FORCE" != 1 ]; then
    missing=$(python3 -c '
import json, sys
def platforms(path):
    value = json.load(open(path)).get("platforms")
    return set(value) if isinstance(value, dict) else set()
print(" ".join(sorted(platforms(sys.argv[1]) - platforms(sys.argv[2]))))' "$DEST/latest.json" "$tmp/latest.json")
    if [ -n "$missing" ]; then
      echo "refusing to swap the root manifests: $version lacks the platform(s) of the current $current: $missing" >&2
      echo "installed apps on those platforms would stop updating; publish a release that includes them, or FORCE=1" >&2
      exit 1
    fi
  fi
fi

# Swaps the version folder (republishing the same version replaces the previous one).
if [ -d "$DEST/$version" ]; then
  mv "$DEST/$version" "$tmp.old"
fi
mv "$tmp" "$DEST/$version"
rm -rf "$tmp.old"
trap - EXIT

# Points the root manifests at this version only if it is not older than the current one.
if [ "$swap_root" = 1 ]; then
  for f in latest.json instaladores.json INSTALACAO.md; do
    cp "$DEST/$version/$f" "$DEST/.$f.new"
    chmod a+r "$DEST/.$f.new"
    mv -f "$DEST/.$f.new" "$DEST/$f"
  done
  current="$version"
  echo "latest.json points at $version"
else
  echo "latest.json stays at $current (newer than $version); use FORCE=1 to swap"
fi

# Keeps the $KEEP most recent versions, and never the one latest.json points at.
mapfile -t versions < <(find "$DEST" -mindepth 1 -maxdepth 1 -type d -regex '.*/[0-9]+\.[0-9]+\.[0-9]+[^/]*' -printf '%f\n' | sort -V)
excess=$(( ${#versions[@]} - KEEP ))
for ((i = 0; i < excess; i++)); do
  v="${versions[$i]}"
  [ "$v" = "$current" ] && continue
  echo "removing the old version $v"
  rm -rf "${DEST:?}/$v"
done

echo "published: $DEST/$version"
ls -la "$DEST"
