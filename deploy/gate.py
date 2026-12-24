# ruff: noqa: INP001  # loose script, called by the deploy scripts and the workflows; deploy/ is not a package
"""Logic of the eclume quality gate (the `eclume/gate` status on the commit), stdlib only.

A proof record says, for one git tree, when and where each pillar really ran and passed (`host`, or the
address of the CI run) and the commit whose gate took that proof. The host keeps one file per tree and,
through it, does not run the same content twice.

Subcommands, all reading stdin:

- `decide` — the commit's combined status (`gh api repos/<repo>/commits/<sha>/status`); exits 0 only
  when the latest `eclume/gate` is `success` and otherwise states the state and exits 1;
- `describe` — one `<pillar> <exit code>` line per pillar run (`--duration <s>`, `--log <path>`,
  `--skipped a,b` and `--since <sha>` for the pillars the diff did not require, or `--reused-from
  <sha>` when the skipped ones were proved there on the same tree); prints the final state
  (`success`, `failure` or `error`) and, on the next line, the status description, at most 140
  characters;
- `proof` — the proof record of `--tree`, for the gate of `--sha` on the UTC day `--day`; prints the
  commit that proved the tree, the pillars to run again (comma-separated, or an empty line) and, one
  per line, the commits whose `eclume/gate` must still be `success`; exits 1 with the reason when the
  record proves nothing;
- `record` — one `<pillar> <UTC time it started> <where>` line per pillar that ran green; prints the
  proof record of `--tree` on `--sha`, with the other pillars taken from the record file `--base`; exits
  1, silent, when that leaves a pillar without a proof;
- `pillars` — the pillars the diff `--since <green-sha>` to `--sha` requires (`--repo` points at the
  git root), or that the stdin paths require (`--stdin`, one per line, for callers without git);
  `--all` or an impossible diff runs all of them; one pillar per line, in `PILLARS` order;
- `push-targets` — the pre-push hook's stdin; prints the SHA of each update of `refs/heads/main`,
  ignoring a deleted ref.

Contract: docs/standards/code/monorepo.md.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

CONTEXT = "eclume/gate"
PILLARS = (
    "python",
    "contracts",
    "web",
    "web-browser",
    "extension",
    "desktop",
    "mobile",
    "docs",
    "windows",
    "audit",
    "android",
    "claude",
    "gpu-e2e",
)
# Pillars only the host can run, for what it has and GitHub must not get: the Claude credential and the GPU.
GATE_ONLY = ("claude", "gpu-e2e")
# Exit code of a pillar that could not prove (GPU busy past the wait): no proof, never green nor failure.
INCONCLUSIVE = 75
DESCRIPTION_LIMIT = 140

# Paths that require each pillar, besides `TRIGGERS_OF_ALL`: the same map as the filters of
# `.github/workflows/ci.yml` (`deploy/test_gate.py` fails if the two diverge) plus the pillars only the
# host runs. Without a CI job that ran, the gate has no proof of a pillar this map requires.
_PRODUCT_PYTHON = (
    "engines/**",
    "server/**",
    "worker-gpu/**",
    "contracts/**",
    "mobile/scripts/**",
    "design-system/**",
    "web/src/styles/eclume.css",
    "desktop/ui/eclume.css",
    "mobile/ui/src/styles/eclume.css",
    ".github/workflows/desktop-release.yml",
    "CHANGELOG.md",
    "desktop/CHANGELOG.md",
    "mobile/CHANGELOG.md",
    "web/package.json",
    "desktop/**/Cargo.toml",
    "desktop/src-tauri/tauri.conf.json",
    "mobile/**/Cargo.toml",
    "mobile/src-tauri/tauri.conf.json",
)
_DESKTOP = (
    "desktop/**",
    "web/src/styles/eclume.css",
    "web/src/lib/vocabulario.js",
    "web/src/features/help/articles/en/**",
)
_MOBILE = (
    "mobile/**",
    "desktop/crates/**",
    "web/src/lib/vocabulario.js",
    "web/src/lib/vocabulario.d.ts",
)
FILTERS: dict[str, tuple[str, ...]] = {
    # Ruff, and the deploy tests, which read its scripts and compose files.
    "python": (*_PRODUCT_PYTHON, "deploy/**"),
    "contracts": ("contracts/**", "deploy/docker-compose.mock.yml"),
    "web": ("web/**", "contracts/**"),
    "web-browser": ("web/**", "contracts/**", "deploy/docker-compose.mock.yml"),
    "extension": ("extension/**",),
    "desktop": _DESKTOP,
    "mobile": _MOBILE,
    # `deploy/**` because docs_check.py fails when a path the documentation cites is gone.
    "docs": ("docs/**", "**/*.md", ".quenching-version", "deploy/**"),
    # The Windows-only code is the desktop's; the APK is the mobile's; the audit reads the dependencies.
    "windows": _DESKTOP,
    "audit": (
        "web/package.json",
        "mobile/package.json",
        "desktop/package.json",
        "desktop/**/Cargo.toml",
        "desktop/deny.toml",
        "mobile/**/Cargo.toml",
        "mobile/deny.toml",
        "deploy/audit-exceptions.txt",
    ),
    "android": _MOBILE,
    # The three tests with the real claude, which `python` skips: what requires it requires them, except the
    # files of deploy/ they do not use.
    "claude": (*_PRODUCT_PYTHON, "deploy/expected-skips-claude.txt", "deploy/skips.py"),
    # The CUDA proof: worker-gpu, the engines and the transcript schema.
    "gpu-e2e": (
        "worker-gpu/**",
        "engines/**",
        "contracts/transcript.schema.json",
        "deploy/docker-compose.gpu-test.yml",
        "deploy/expected-skips-gpu-e2e.txt",
        "deploy/gpu-e2e.sh",
        "deploy/gpu-lib.sh",
        "deploy/skips.py",
    ),
}
# The files of deploy/ that require only the pillars of the map above, because no other one reads them. The
# rest of deploy/ requires every pillar: what builds or proves all of them (gate*.*, ci_proof.py, pillars.sh,
# context-lib.sh) and any file not named here. Name a new one only after looking for what reads it.
DEPLOY_NAMED = (
    ".env.example",
    ".env.prod.example",
    "README.md",
    "audit-exceptions.txt",
    "backup.sh",
    "bootstrap-admin.sh",
    "deploy.sh",
    "deploy_lib.py",
    "docker-compose.cpu.yml",
    "docker-compose.dev.yml",
    "docker-compose.e2e.yml",
    "docker-compose.gpu-test.yml",
    "docker-compose.mock.yml",
    "docker-compose.prod.yml",
    "docker-compose.staging.yml",
    "docker-compose.test.yml",
    "docs_check.py",
    "e2e-real.sh",
    "expected-skips-ci.txt",
    "expected-skips-claude.txt",
    "expected-skips-gate.txt",
    "expected-skips-gpu-e2e.txt",
    "gpu-e2e.sh",
    "gpu-lib.sh",
    "operator.env.example",
    "pins.py",
    "prove-restricted-ca.sh",
    "prove-web-prod.sh",
    "publish-desktop.sh",
    "publish-mobile.sh",
    "release-desktop.sh",
    "release-mobile.sh",
    "restore-backup.sh",
    "server.Dockerfile",
    "server.Dockerfile.dockerignore",
    "skips.py",
    "smoke_mcp.py",
    "smoke_prod.py",
    "staging.sh",
    "test_*.py",
    "version.py",
    "watchdog.sh",
    "web.Caddyfile",
    "web.Dockerfile",
    "web.Dockerfile.dockerignore",
)
# When any of these changes, the gate runs every pillar: the gate itself, whatever is new in deploy/, the
# locks and the toolchain (a new tool version can break any pillar).
TRIGGERS_OF_ALL = (
    f"deploy/!({'|'.join(DEPLOY_NAMED)})",
    "deploy/*/**/*",
    ".github/workflows/ci.yml",
    ".github/actions/**",
    "pyproject.toml",
    "uv.lock",
    ".python-version",
    ".nvmrc",
    "**/rust-toolchain.toml",
    "**/Cargo.lock",
    "**/package-lock.json",
)
# Pillars whose result depends on the day besides the tree: the deadlines in deploy/audit-exceptions.txt
# count in UTC days, so `audit` proves a tree only on the day it ran.
PROVED_FOR_THE_DAY = ("audit",)
_SHA = re.compile(r"[0-9a-f]{40}")
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_WHERE = re.compile(r"host|https://\S+/actions/runs/\d+")
TARGET = "refs/heads/main"
NULL_SHA = "0" * 40


def gate_state(combined: dict[str, Any]) -> str | None:
    """State of `eclume/gate` in the combined status (the latest per context), or None."""
    for status in combined.get("statuses") or []:
        if status.get("context") == CONTEXT:
            return status.get("state")
    return None


def decide(combined: dict[str, Any]) -> tuple[bool, str]:
    """(cleared, message) for publishing the commit of the combined status."""
    state = gate_state(combined)
    if state == "success":
        return True, f"{CONTEXT} = success"
    if state is None:
        return False, f"{CONTEXT} missing on the commit (run bash deploy/gate.sh)"
    return False, f"{CONTEXT} = {state}, not success"


def _duration(seconds: int) -> str:
    minutes, sec = divmod(max(seconds, 0), 60)
    return f"{minutes}min{sec:02d}s" if minutes else f"{sec}s"


def _glob_source(glob: str) -> str:
    out = []
    i = 0
    while i < len(glob):
        if glob.startswith("!(", i):
            if glob.find(")", i) != len(glob) - 1:
                raise ValueError(f"!(…) only at the end of a glob: {glob}")
            names = "|".join(_glob_source(name) for name in glob[i + 2 : -1].split("|"))
            out.append(rf"(?!(?:{names})\Z)[^/]+")
            break
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return "".join(out)


def _glob_regex(glob: str) -> re.Pattern[str]:
    """A CI filter glob as a regular expression.

    `**` crosses folders and `*` does not; `!(a|b)`, only at the end, is any name that is none of those.
    """
    return re.compile(_glob_source(glob) + r"\Z")


def matches(path: str, globs: tuple[str, ...]) -> bool:
    """The path (relative to the root, with `/`) matches one of the globs."""
    return any(_glob_regex(g).match(path) for g in globs)


def required_pillars(files: list[str] | None) -> list[str]:
    """Pillars the set of changed files requires; `None` (unknown diff) requires all of them."""
    if files is None:
        return list(PILLARS)
    files = [f.strip().replace("\\", "/") for f in files if f.strip()]
    if any(matches(f, TRIGGERS_OF_ALL) for f in files):
        return list(PILLARS)
    return [p for p in PILLARS if any(matches(f, FILTERS[p]) for f in files)]


def changed_files(since: str, until: str, repo: str = ".") -> list[str] | None:
    """Files that changed from `since` to `until`, or None when git cannot say."""
    try:
        out = subprocess.run(  # noqa: S603
            ["git", "-C", repo, "diff", "--name-only", "--no-renames", "-z", f"{since}..{until}"],  # noqa: S607
            check=True,
            capture_output=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return [f for f in out.decode("utf-8", "replace").split("\0") if f]


def _proved_pillars(record: Any, tree: str) -> dict[str, dict[str, str]]:  # noqa: ANN401 — any JSON
    """Where and when each pillar ran, from a complete record of the tree; ValueError says what is wrong with it."""
    if not isinstance(record, dict):
        raise ValueError("unreadable record")  # noqa: TRY004 — the content of a file, not an argument's type
    if record.get("tree") != tree:
        raise ValueError("record of another tree")
    pillars = record.get("pillars")
    if not isinstance(pillars, dict) or not _SHA.fullmatch(str(record.get("sha"))):
        raise ValueError("unreadable record")
    wrong = [p for p in PILLARS if not _is_proof(pillars.get(p))] + [p for p in pillars if p not in PILLARS]
    if wrong:
        raise ValueError(f"record without a proof of today's pillars: {', '.join(wrong)}")
    return pillars


def _is_proof(entry: Any) -> bool:  # noqa: ANN401 — any JSON
    return (
        isinstance(entry, dict)
        and _SHA.fullmatch(str(entry.get("sha"))) is not None
        and _TIME.fullmatch(str(entry.get("at"))) is not None
        and _WHERE.fullmatch(str(entry.get("where"))) is not None
    )


def read_proof(record: Any, tree: str, sha: str, day: str) -> tuple[str, list[str], list[str]]:  # noqa: ANN401 — any JSON
    """What the record of a tree is worth for the gate of `sha`, or ValueError with the reason it is worth nothing.

    Returns the commit that proved the tree, the pillars to run again on this `day` and the commits
    whose `eclume/gate` the proof rests on: the one that proved it and the ones where a pillar ran.
    """
    pillars = _proved_pillars(record, tree)
    proved = record["sha"]
    if proved == sha:
        raise ValueError("record written by this same commit")
    again = [p for p in PILLARS if p in PROVED_FOR_THE_DAY and pillars[p]["at"][:10] != day]
    ran_on = [pillars[p]["sha"] for p in PILLARS if p not in again]
    return proved, again, list(dict.fromkeys([proved, *ran_on]))


def new_record(
    tree: str, sha: str, ran: list[tuple[str, str, str]], inherited: dict[str, dict[str, str]]
) -> dict[str, Any] | None:
    """The record of a tree whose gate ended green on `sha`, or None if a pillar has no proof to point at.

    `ran` has the pillars this gate took a proof of, with the UTC time and the place; the others come from
    `inherited`, the pillars of the record the run was reduced from.
    """
    pillars = inherited | {p: {"sha": sha, "at": at, "where": where} for p, at, where in ran}
    if set(pillars) != set(PILLARS):
        return None
    return {"tree": tree, "sha": sha, "pillars": {p: pillars[p] for p in PILLARS}}


def _load(text: str) -> Any:  # noqa: ANN401 — any JSON
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def describe(  # noqa: PLR0913 — one keyword per flag of the subcommand
    results: dict[str, int],
    duration_s: int,
    log: str,
    skipped: tuple[str, ...] = (),
    since: str = "",
    *,
    reused_from: str = "",
) -> tuple[str, str]:
    """(state, description) of the status from each pillar's exit code.

    The `skipped` pillars are the ones the diff since the last green SHA (`since`) did not require, or
    the ones already proved on `reused_from`, a commit with this same tree: they do not count as
    missing, and the description says which ran and how many were left out. When CI did not prove a pillar
    of its own, the host runs nothing, and the description names only what CI owes.
    """
    inconclusive = [p for p in PILLARS if results.get(p) == INCONCLUSIVE and p == "gpu-e2e"]
    failed = [p for p in PILLARS if results.get(p, 0) != 0 and p not in inconclusive]
    missing = [p for p in PILLARS if p not in results and p not in skipped]
    if failed:
        state, summary = "failure", "failed: " + ", ".join(failed)
    elif from_ci := [p for p in missing if p not in GATE_ONLY]:
        state, summary = "error", f"no proof: {', '.join(from_ci)} (not proved in CI)"
    elif missing or inconclusive:
        unproved = [p for p in PILLARS if p in missing or p in inconclusive]
        state, summary = "error", "no proof: " + ", ".join(unproved)
        if inconclusive:
            summary += " (inconclusive: GPU busy)"
    elif reused_from:
        ran = [p for p in PILLARS if p in results]
        summary = f"same tree as {reused_from[:7]}: {len(skipped)} pillars reused"
        if ran:
            summary = f"{len(ran)} green ({', '.join(ran)}); {len(skipped)} reused from {reused_from[:7]}, same tree"
        state = "success"
    elif skipped:
        ran = [p for p in PILLARS if p in results]
        base = f"{len(ran)} green ({', '.join(ran)})" if ran else "no pillar required"
        state, summary = "success", f"{base}; {len(skipped)} skipped since {since[:7] or 'the last green'}"
    else:
        state, summary = "success", f"{len(PILLARS)} pillars green"
    text = f"{summary} · {_duration(duration_s)} · log {log}"
    if len(text) > DESCRIPTION_LIMIT:
        tail = f" · {_duration(duration_s)}"
        text = summary[: DESCRIPTION_LIMIT - len(tail) - 1] + "…" + tail
    return state, text


def read_results(lines: list[str]) -> dict[str, int]:
    """`<pillar> <code>` per line → {pillar: code}; a blank line is ignored."""
    results: dict[str, int] = {}
    for line in lines:
        parts = line.split()
        if not parts:
            continue
        if len(parts) != 2 or parts[0] not in PILLARS or not parts[1].isdigit():  # noqa: PLR2004
            raise ValueError(f"invalid result line: {line!r}")
        results[parts[0]] = int(parts[1])
    return results


def push_targets(lines: list[str]) -> list[str]:
    """SHAs pushed to `refs/heads/main` (the pre-push stdin format), without a deleted ref."""
    targets = []
    for line in lines:
        parts = line.split()
        if len(parts) != 4:  # noqa: PLR2004
            continue
        _local_ref, local_sha, remote_ref, _remote_sha = parts
        if remote_ref == TARGET and local_sha != NULL_SHA:
            targets.append(local_sha)
    return targets


def _run_decide(_: argparse.Namespace) -> int:
    combined = _load(sys.stdin.read() or "{}")
    cleared, message = decide(combined if isinstance(combined, dict) else {})
    sys.stdout.write(message + "\n")
    return 0 if cleared else 1


def _run_describe(args: argparse.Namespace) -> int:
    results = read_results(sys.stdin.read().splitlines())
    skipped = tuple(p for p in args.skipped.split(",") if p)
    state, text = describe(results, args.duration, args.log, skipped, args.since, reused_from=args.reused_from)
    sys.stdout.write(f"{state}\n{text}\n")
    return 0


def _run_proof(args: argparse.Namespace) -> int:
    try:
        proved, again, witnesses = read_proof(_load(sys.stdin.read()), args.tree, args.sha, args.day)
    except ValueError as problem:
        sys.stdout.write(f"{problem}\n")
        return 1
    sys.stdout.writelines(f"{line}\n" for line in (proved, ",".join(again), *witnesses))
    return 0


def _run_record(args: argparse.Namespace) -> int:
    base, inherited = Path(args.base), {}
    if base.is_file():
        with contextlib.suppress(ValueError):
            inherited = _proved_pillars(_load(base.read_text(encoding="utf-8")), base.stem)
    ran = [(pillar, at, where) for pillar, at, where in map(str.split, sys.stdin.read().splitlines())]
    record = new_record(args.tree, args.sha, ran, inherited)
    if record is None:
        return 1
    sys.stdout.write(json.dumps(record, indent=1) + "\n")
    return 0


def _run_pillars(args: argparse.Namespace) -> int:
    files: list[str] | None = None
    if args.gate_only:
        sys.stdout.writelines(f"{p}\n" for p in GATE_ONLY)
        return 0
    if args.stdin and not args.all:
        files = sys.stdin.read().splitlines()
    elif args.since and not args.all:
        files = changed_files(args.since, args.sha, args.repo)
    sys.stdout.writelines(f"{p}\n" for p in required_pillars(files))
    return 0


def _run_push_targets(_: argparse.Namespace) -> int:
    sys.stdout.writelines(f"{sha}\n" for sha in push_targets(sys.stdin.read().splitlines()))
    return 0


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("decide").set_defaults(run=_run_decide)
    desc = sub.add_parser("describe")
    desc.set_defaults(run=_run_describe)
    desc.add_argument("--duration", type=int, default=0)
    desc.add_argument("--log", default="")
    desc.add_argument("--skipped", default="")
    desc.add_argument("--since", default="")
    desc.add_argument("--reused-from", default="")
    proof = sub.add_parser("proof")
    proof.set_defaults(run=_run_proof)
    proof.add_argument("--day", required=True)
    record = sub.add_parser("record")
    record.set_defaults(run=_run_record)
    record.add_argument("--base", default="")
    for command in (proof, record):
        command.add_argument("--tree", required=True)
        command.add_argument("--sha", required=True)
    pil = sub.add_parser("pillars")
    pil.set_defaults(run=_run_pillars)
    pil.add_argument("--since", default="")
    pil.add_argument("--sha", default="HEAD")
    pil.add_argument("--repo", default=".")
    pil.add_argument("--all", action="store_true")
    pil.add_argument("--stdin", action="store_true")
    pil.add_argument("--gate-only", action="store_true")
    sub.add_parser("push-targets").set_defaults(run=_run_push_targets)
    args = parser.parse_args(argv)
    # The Windows workstation's Python would write in the console's code page.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
