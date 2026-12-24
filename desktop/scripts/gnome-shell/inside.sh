#!/usr/bin/env bash
# The container's side of prove.sh: a runtime directory, the stub of the app's command, a session bus.
set -euo pipefail

export XDG_RUNTIME_DIR=/tmp/runtime PATH="/tmp/bin:$PATH" LIBGL_ALWAYS_SOFTWARE=1 LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1
mkdir -m 700 "$XDG_RUNTIME_DIR" /tmp/bin
printf '#!/bin/sh\necho "$*" >>"%s/calls"\n' "$XDG_RUNTIME_DIR" >/tmp/bin/eclume-desktop
chmod +x /tmp/bin/eclume-desktop
exec dbus-run-session -- python3 /drive/drive.py "$1"
