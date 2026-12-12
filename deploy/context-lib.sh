#!/usr/bin/env bash
# Shared by every deploy script that needs the host: resolves the host's Docker context.
# Precedence: the value already in CONTEXT (--context, else $ECLUME_DOCKER_CONTEXT), then
# `git config eclume.gateContext`. The repository ships no default context.
# Usage (after the argument loop, from the repo root): resolve_host_context
resolve_host_context() {
  [[ -n "${CONTEXT:-}" ]] || CONTEXT="$(git config --get eclume.gateContext || true)"
  [[ -n "$CONTEXT" ]] || {
    echo "Missing the host's Docker context: --context NAME, ECLUME_DOCKER_CONTEXT, or git config eclume.gateContext <name>." >&2
    exit 2
  }
}
