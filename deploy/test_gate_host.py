# ruff: noqa: INP001, S101, S603, S607  # loose tests of the deploy scripts; deploy/ is not a Python package
"""`gate-host.sh` run for real, with `docker` and `gh` replaced on the PATH: no container, no GitHub, no host."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import signal
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("gate", DEPLOY / "gate.py")
assert _spec is not None
assert _spec.loader is not None
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)

SOURCE = "desktop/src/lib.rs"
CARGO_PILLARS = ("desktop", "mobile", "windows", "android")
# Two commits of a branch and the merge that brings the second one to main: the same tree as it.
BASE, HEAD, MERGE = "a" * 40, "b" * 40, "c" * 40
BASE_TREE, TREE = "1" * 40, "2" * 40

# `docker run` stands for the pillar: it logs what the pillar would find and exits with rc/<pillar>.
DOCKER = r"""#!/bin/bash
[[ "$1" == run ]] || exit 0
pillar="${@: -1}"
for arg in "$@"; do
  case "$arg" in *:/src) src="${arg%:/src}" ;; *:/target) target="${arg%:/target}" ;; esac
done
age=older; [[ "$src/desktop/src/lib.rs" -nt "$target/last-build" ]] && age=newer
alone=alone; mkdir "$target/busy" 2>/dev/null || alone=shared
sleep "$(cat "$STATE/pillar-seconds" 2>/dev/null || echo 0)"
rmdir "$target/busy" 2>/dev/null
echo "$pillar $age $alone" >> "$STATE/runs"
echo "$*" > "$STATE/args/$pillar"
exit "$(cat "$STATE/rc/$pillar" 2>/dev/null || echo 0)"
"""

# GitHub: trees/<sha>, status/<sha>, history (newest first) and diff/<a>...<b>, all plain text. A file
# that is missing is an answer GitHub could not give.
GH = r"""#!/bin/bash
path="${2#repos/holetz/eclume/}"
case "$path" in
  statuses/*)
    for arg in "$@"; do case "$arg" in state=*) new="${arg#state=}" ;; description=*) text="${arg#description=}" ;; esac; done
    echo "$new" > "$STATE/status/${path#statuses/}"
    echo "$new $text" >> "$STATE/published" ;;
  git/commits/*) cat "$STATE/trees/${path#git/commits/}" 2>/dev/null || { echo '{"message": "Not Found"}'; exit 1; } ;;
  commits/*/status)
    sha="${path#commits/}"; sha="${sha%/status}"
    printf '{"statuses": [{"context": "%s", "state": "%s"}]}\n' \
      "$(cat "$STATE/context" 2>/dev/null || echo eclume/gate)" "$(cat "$STATE/status/$sha" 2>/dev/null)" ;;
  "commits?sha="*) cat "$STATE/history" ;;
  compare/*) cat "$STATE/diff/${path#compare/}" 2>/dev/null || exit 1 ;;
esac
"""


@dataclass(frozen=True)
class Host:
    """A GPU host in a temporary folder."""

    root: Path
    env: dict[str, str]

    @property
    def gate_dir(self) -> Path:
        """The `~/eclume-gate` of this host."""
        return self.root / "home" / "eclume-gate"

    @property
    def state(self) -> Path:
        """What the stubs read and write."""
        return self.root / "state"

    def extract(self, sha: str) -> Path:
        """The tree `gate.sh` leaves on the host for this commit."""
        tree = self.gate_dir / f"src-{sha}-1"
        for rel in (SOURCE, "desktop/rust-toolchain.toml", "deploy/gate.Dockerfile"):
            (tree / rel).parent.mkdir(parents=True, exist_ok=True)
            (tree / rel).write_text('channel = "1.0.0"\n', encoding="utf-8")
        for name in ("gate-host.sh", "gate.py", "pillars.sh"):
            shutil.copy(DEPLOY / name, tree / "deploy" / name)
        gpu = 'echo "gpu-e2e newer alone" >> "$STATE/runs"; exit "$(cat "$STATE/rc/gpu-e2e" 2>/dev/null || echo 0)"\n'
        (tree / "deploy" / "gpu-e2e.sh").write_text(gpu, encoding="utf-8")
        return tree

    def answer(self, name: str, text: str) -> None:
        """What the stubs answer from now on."""
        (self.state / name).write_text(text, encoding="utf-8")

    def gate(self, sha: str, *args: str) -> tuple[str, list[str]]:
        """Runs the gate of a commit; returns the last status, without time and log, and the pillars that ran."""
        for log in ("runs", "published"):
            (self.state / log).unlink(missing_ok=True)
        self.extract(sha)
        process = self.start(sha, *args)
        output = self.end(process)
        published = self.state / "published"
        last = published.read_text(encoding="utf-8").splitlines()[-1] if published.exists() else ""
        assert (process.returncode == 0) == (last.startswith("success") or "--pillars" in args), output
        return last.split(" · ")[0].removesuffix("…"), [run[0] for run in self.runs()]

    def record(self, tree: str) -> Path:
        """The proof record of a tree."""
        return self.gate_dir / "proofs" / f"{tree}.json"

    def start(self, sha: str, *args: str) -> subprocess.Popen[str]:
        """The gate of an extracted commit, running."""
        script = self.gate_dir / f"src-{sha}-1" / "deploy" / "gate-host.sh"
        return subprocess.Popen(
            ["bash", str(script), "--sha", sha, *args],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )

    @staticmethod
    def end(process: subprocess.Popen[str]) -> str:
        """Waits for a started gate and returns its output; one that hangs is killed with its children."""
        try:
            return process.communicate(timeout=60)[0]
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            raise

    def runs(self) -> list[list[str]]:
        """One `[pillar, age of the source, who had the target]` per container, in order."""
        log = self.state / "runs"
        return [line.split() for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _host(root: Path) -> Host:
    """The host whose files are in this folder."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ECLUME_", "DOCKER_"))} | {
        "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
        "HOME": str(root / "home"),
        "STATE": str(root / "state"),
        "ECLUME_DISK_LIMIT": "101",
    }
    return Host(root, env)


def _new_host(root: Path) -> Host:
    """A host with nothing run yet."""
    for folder in ("bin", "state/rc", "state/args", "state/trees", "state/status", "state/diff", "home/eclume-gate"):
        (root / folder).mkdir(parents=True)
    for name, text in (("docker", DOCKER), ("gh", GH)):
        (root / "bin" / name).write_text(text, encoding="utf-8")
        (root / "bin" / name).chmod(0o755)
    return _host(root)


@pytest.fixture
def host(tmp_path: Path) -> Host:
    """A host with nothing run yet."""
    return _new_host(tmp_path / "host")


# --- dates and the cargo target folder ----------------------------------------------------------------


def test_cargo_pillars_get_sources_newer_than_the_last_build(host: Host) -> None:
    """Another gate built while this one waited for a slot: its artifacts must not pass for this tree's."""
    sha = "a" * 40
    host.extract(sha)
    for pillar in CARGO_PILLARS:
        target = host.gate_dir / "cache" / f"target-{pillar}"
        target.mkdir(parents=True)
        (target / "last-build").touch()
    gate = host.start(sha, "--pillars", ",".join(CARGO_PILLARS))
    output = host.end(gate)
    assert gate.returncode == 0, output
    assert sorted(host.runs()) == sorted([pillar, "newer", "alone"] for pillar in CARGO_PILLARS)


def test_two_gates_take_turns_on_a_cargo_target_folder(host: Host) -> None:
    """A build of the other gate between two cargo commands would date artifacts after this tree."""
    (host.state / "pillar-seconds").write_text("0.7", encoding="utf-8")
    shas = ["a" * 40, "b" * 40]
    for sha in shas:
        host.extract(sha)
    gates = [host.start(sha, "--pillars", "desktop") for sha in shas]
    outputs = [host.end(gate) for gate in gates]
    assert [gate.returncode for gate in gates] == [0, 0], outputs
    assert [run[2] for run in host.runs()] == ["alone", "alone"]


# --- the Claude credential ------------------------------------------------------------------------------


def test_only_the_claude_pillar_receives_the_credential(host: Host) -> None:
    """Read-only, in the one container whose tests use it: no other pillar sees the file or the CLI."""
    others = [p for p in gate.PILLARS if p not in ("claude", "gpu-e2e")]
    host.gate("a" * 40, "--pillars", ",".join(["claude", *others]))
    args = {p: (host.state / "args" / p).read_text(encoding="utf-8") for p in ("claude", *others)}
    home = host.root / "home"
    assert f"-v {home}/.claude/.credentials.json:/tmp/.claude/.credentials.json:ro" in args["claude"]
    assert "/usr/local/bin/claude:ro" in args["claude"]
    assert [p for p in others if ".credentials" in args[p] or "/bin/claude" in args[p]] == []
    assert "ECLUME_SKIPS=gate" in args["python"]


# --- proof of a tree --------------------------------------------------------------------------------

EVERY = sorted(gate.PILLARS)


@pytest.fixture(scope="module")
def _proved(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The files of the host of `merged`: the full gate runs once, and each test gets a copy."""
    host = _new_host(tmp_path_factory.mktemp("proved") / "host")
    host.answer("history", f"{MERGE}\n{HEAD}\n{BASE}\n")
    for sha, tree in ((BASE, BASE_TREE), (HEAD, TREE), (MERGE, TREE)):
        host.answer(f"trees/{sha}", tree)
    host.answer(f"diff/{HEAD}...{MERGE}", "")
    last, ran = host.gate(HEAD, "--all")
    assert (last, sorted(ran)) == ("success 12 pillars green", EVERY)
    return host.root


@pytest.fixture
def merged(_proved: Path, tmp_path: Path) -> Host:
    """HEAD had its own full gate, green, and MERGE brought exactly its tree to main."""
    return _host(Path(shutil.copytree(_proved, tmp_path / "host")))


def test_the_merge_of_a_proved_tree_publishes_without_running(merged: Host) -> None:
    """The status names the commit that proved the tree, and the log says where each pillar ran."""
    last, ran = merged.gate(MERGE)
    assert ran == []
    assert last == "success same tree as bbbbbbb: 12 pillars reused"
    log = (merged.gate_dir / "logs" / f"{MERGE}.log").read_text(encoding="utf-8")
    assert log.count(HEAD) >= len(EVERY)


def test_all_runs_every_pillar_of_a_proved_tree(merged: Host) -> None:
    """`--all` is the way to prove again."""
    last, ran = merged.gate(MERGE, "--all")
    assert last == "success 12 pillars green"
    assert sorted(ran) == EVERY


def test_a_partial_run_of_a_proved_tree_runs_and_publishes_nothing(merged: Host) -> None:
    """`--pillars` runs what it was asked for."""
    assert merged.gate(MERGE, "--pillars", "docs") == ("", ["docs"])


def test_audit_of_another_day_runs_alone(merged: Host) -> None:
    """The other ten are reused, and the new record carries the new audit beside the old proofs."""
    record = json.loads(merged.record(TREE).read_text(encoding="utf-8"))
    record["pillars"]["audit"]["at"] = f"{datetime.now(UTC) - timedelta(days=1):%Y-%m-%dT%H:%M:%SZ}"
    merged.record(TREE).write_text(json.dumps(record), encoding="utf-8")
    last, ran = merged.gate(MERGE)
    assert ran == ["audit"]
    assert last == "success 1 green (audit); 11 reused from bbbbbbb, same tree"
    pillars = json.loads(merged.record(TREE).read_text(encoding="utf-8"))["pillars"]
    assert {p: entry["sha"] for p, entry in pillars.items()} == dict.fromkeys(EVERY, HEAD) | {"audit": MERGE}


@pytest.mark.parametrize("state", ["failure", "error", "pending", ""])
def test_a_proof_whose_commit_is_no_longer_green_is_not_used(merged: Host, state: str) -> None:
    """The record is the host's; the status on GitHub still has the last word."""
    merged.answer(f"status/{HEAD}", state)
    last, ran = merged.gate(MERGE)
    assert last == "success 12 pillars green"
    assert sorted(ran) == EVERY


def test_a_waiver_is_not_a_proof(merged: Host) -> None:
    """`eclume/gate-dispensa` lets a release out; it proves nothing."""
    merged.answer("context", "eclume/gate-dispensa")
    assert sorted(merged.gate(MERGE)[1]) == EVERY


def test_an_unknown_tree_is_not_a_proof(merged: Host) -> None:
    """GitHub did not say the tree of the commit: nothing to compare, and nothing to record."""
    (merged.state / "trees" / MERGE).unlink()
    assert sorted(merged.gate(MERGE)[1]) == EVERY


def test_a_green_commit_without_a_record_does_not_prove_the_same_tree(merged: Host) -> None:
    """The diff to HEAD is empty, but nothing says that its green covered every pillar."""
    merged.record(TREE).unlink()
    last, ran = merged.gate(MERGE)
    assert last == "success 12 pillars green"
    assert sorted(ran) == EVERY


@pytest.mark.parametrize(("pillar", "code", "state"), [("web", 1, "failure"), ("gpu-e2e", 75, "error")])
def test_a_gate_that_is_not_green_records_nothing(host: Host, pillar: str, code: int, state: str) -> None:
    """A failure and an inconclusive GPU leave no proof for the next commit with that tree."""
    host.answer(f"trees/{HEAD}", TREE)
    host.answer(f"rc/{pillar}", str(code))
    assert host.gate(HEAD, "--all")[0].startswith(state)
    assert not host.record(TREE).exists()


def test_a_failure_drops_the_record_and_an_inconclusive_run_keeps_it(merged: Host) -> None:
    """A tree that failed is no longer proved; a busy GPU says nothing about it."""
    merged.answer("rc/gpu-e2e", "75")
    assert merged.gate(MERGE, "--all")[0].startswith("error")
    assert merged.record(TREE).exists()
    merged.answer("rc/gpu-e2e", "1")
    assert merged.gate(MERGE, "--all")[0].startswith("failure")
    assert not merged.record(TREE).exists()


def test_a_partial_run_records_nothing(host: Host) -> None:
    """Even one that asked for the eleven: it publishes no status to rest on."""
    host.answer(f"trees/{HEAD}", TREE)
    assert sorted(host.gate(HEAD, "--pillars", ",".join(gate.PILLARS))[1]) == EVERY
    assert not host.record(TREE).exists()


def _reduced(host: Host) -> list[str]:
    """HEAD changes only the docs over BASE and has a gate by diff; the pillars that ran."""
    host.answer("history", f"{HEAD}\n{BASE}\n")
    host.answer(f"trees/{HEAD}", TREE)
    host.answer(f"trees/{MERGE}", TREE)
    host.answer(f"diff/{BASE}...{HEAD}", "docs/index.md\n")
    last, ran = host.gate(HEAD)
    assert last == "success 1 green (docs); 11 skipped since aaaaaaa"
    host.answer("history", f"{MERGE}\n{HEAD}\n{BASE}\n")
    host.answer(f"diff/{HEAD}...{MERGE}", "")
    return ran


def test_a_reduced_run_proves_the_tree_through_the_record_of_its_base(host: Host) -> None:
    """The waived pillars point at BASE, and MERGE needs both commits green."""
    host.answer(f"trees/{BASE}", BASE_TREE)
    host.gate(BASE, "--all")
    assert _reduced(host) == ["docs"]
    pillars = json.loads(host.record(TREE).read_text(encoding="utf-8"))["pillars"]
    assert {p: entry["sha"] for p, entry in pillars.items()} == dict.fromkeys(EVERY, BASE) | {"docs": HEAD}
    last, ran = host.gate(MERGE)
    assert (last, ran) == ("success same tree as bbbbbbb: 12 pillars reused", [])
    host.answer(f"status/{BASE}", "failure")
    assert sorted(host.gate(MERGE)[1]) == EVERY


def test_a_reduced_run_over_a_base_without_a_record_proves_nothing(host: Host) -> None:
    """BASE is green from before the records: where its pillars ran cannot be shown, so MERGE runs them all."""
    host.answer(f"trees/{BASE}", BASE_TREE)
    host.answer(f"status/{BASE}", "success")
    assert _reduced(host) == ["docs"]
    assert not host.record(TREE).exists()
    assert sorted(host.gate(MERGE)[1]) == EVERY


def test_old_records_are_pruned(merged: Host) -> None:
    """A proof lasts as long as its log: 30 days."""
    old = merged.record("9" * 40)
    old.write_text("{}", encoding="utf-8")
    month_ago = (datetime.now(UTC) - timedelta(days=32)).timestamp()
    os.utime(old, (month_ago, month_ago))
    merged.gate(MERGE)
    assert not old.exists()
    assert merged.record(TREE).exists()
