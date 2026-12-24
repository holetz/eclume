# ruff: noqa: INP001, S101, S603, S607  # loose tests of the deploy scripts; deploy/ is not a Python package
"""`gate-host.sh` run for real, with `docker` and `gh` replaced on the PATH: no container, no GitHub, no host."""

from __future__ import annotations

import fcntl
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import time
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
QUENCHING = "9" * 40

# `docker run` stands for the pillar: it logs what the pillar would find and exits with rc/<pillar>.
DOCKER = r"""#!/bin/bash
[[ "$1" != compose ]] || echo "$*" >> "$STATE/compose"
[[ "$1" != build ]] || { echo "$*" >> "$STATE/builds"; echo "sha256:image-of-$(sed -n 's/.*QUENCHING_SHA=\([0-9a-f]*\).*/\1/p' <<< "$*")"; }
[[ "$1" == run ]] || exit 0
[[ "$*" != *" eclume-gpu-test-pytest "* ]] || { echo "gpu-e2e newer alone" >> "$STATE/runs"; exit 0; }
pillar="${@: -1}"
for arg in "$@"; do
  case "$arg" in *:/src) src="${arg%:/src}" ;; *:/target) target="${arg%:/target}" ;; esac
done
age=older; [[ "$src/desktop/src/lib.rs" -nt "$target/last-build" ]] && age=newer
alone=alone; mkdir "$target/busy" 2>/dev/null || alone=shared
echo "$pillar starts" >> "$STATE/order"
sleep "$(cat "$STATE/seconds-$pillar" 2>/dev/null || echo 0)"
rmdir "$target/busy" 2>/dev/null
echo "$pillar ends" >> "$STATE/order"
echo "$pillar $age $alone" >> "$STATE/runs"
echo "$*" > "$STATE/args/$pillar"
exit "$(cat "$STATE/rc/$pillar" 2>/dev/null || echo 0)"
"""

# GitHub: trees/<sha>, parents/<sha>, status/<sha>, main, history (newest first) and diff/<a>...<b> (the files,
# or how the two compare), all plain text; ci/runs-<sha> and ci/jobs-<run> are what it says of CI, and
# ci/next-runs-<sha> what it says from the second time on. A file that is missing is an answer GitHub
# could not give.
GH = r"""#!/bin/bash
path="${2#repos/holetz/eclume/}"
case "$path" in
  statuses/*)
    for arg in "$@"; do case "$arg" in state=*) new="${arg#state=}" ;; description=*) text="${arg#description=}" ;; esac; done
    ls "$HOME/eclume-gate/proofs" > "$STATE/records-at-$new"
    echo "$new" > "$STATE/status/${path#statuses/}"
    echo "$new $text" >> "$STATE/published" ;;
  git/commits/*)
    sha="${path#git/commits/}"
    tree="$(cat "$STATE/trees/$sha" 2>/dev/null)" || { echo '{"message": "Not Found"}'; exit 1; }
    [[ "$*" != *--jq* ]] || { echo "$tree"; exit 0; }
    parents="$(sed 's/[^ ]*/{"sha": "&"}/g; s/} {/}, {/g' "$STATE/parents/$sha" 2>/dev/null)"
    printf '{"tree": {"sha": "%s"}, "parents": [%s]}\n' "$tree" "$parents" ;;
  git/ref/heads/main) cat "$STATE/main" 2>/dev/null || exit 1 ;;
  actions/workflows/ci.yml/runs*)
    sha="${path#*head_sha=}"; sha="${sha%%&*}"
    cat "$STATE/ci/runs-$sha" 2>/dev/null || exit 1
    [[ ! -e "$STATE/ci/next-runs-$sha" ]] || mv "$STATE/ci/next-runs-$sha" "$STATE/ci/runs-$sha" ;;
  actions/runs/*/jobs*) run="${path#actions/runs/}"; cat "$STATE/ci/jobs-${run%%/*}" 2>/dev/null || exit 1 ;;
  commits/*/status)
    sha="${path#commits/}"; sha="${sha%/status}"
    printf '{"statuses": [{"context": "%s", "state": "%s"}]}\n' \
      "$(cat "$STATE/context" 2>/dev/null || echo eclume/gate)" "$(cat "$STATE/status/$sha" 2>/dev/null)" ;;
  "commits?sha="*) cat "$STATE/history" ;;
  compare/*) cat "$STATE/diff/${path#compare/}" 2>/dev/null || exit 1 ;;
esac
"""


# The free VRAM: one answer per question, from the lines of vram.
NVIDIA_SMI = r"""#!/bin/bash
head -n 1 "$STATE/vram"; sed -i 1d "$STATE/vram"
"""


IN_CI = tuple(p for p in gate.PILLARS if p not in gate.GATE_ONLY)
ON_HOST = sorted(gate.GATE_ONLY)


def ci_url(run: int = 7) -> str:
    """The address of a CI run."""
    return f"https://github.com/holetz/eclume/actions/runs/{run}"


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
        pin = self.state / "quenching-version"
        (tree / ".quenching-version").write_text(
            pin.read_text(encoding="utf-8") if pin.exists() else f"{QUENCHING} # 1.0.0\n", encoding="utf-8"
        )
        for name in ("gate-host.sh", "gate.py", "ci_proof.py", "pillars.sh"):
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

    def ci(self, sha: str, run: int = 7, *, name: str = "runs", **changes: object) -> None:
        """A green CI run of this head on this day, by hand; `changes` are of the run, and `jobs` how each one ended."""
        jobs = changes.pop("jobs", dict.fromkeys(IN_CI, "success"))
        day = changes.pop("day", f"{datetime.now(UTC):%Y-%m-%d}")
        assert isinstance(jobs, dict)
        listed = [{"name": n, "conclusion": c, "started_at": f"{day}T00:00:00Z"} for n, c in jobs.items()]
        self.answer(f"ci/jobs-{run}", json.dumps({"jobs": listed}))
        answer = {"id": run, "event": "workflow_dispatch", "status": "completed", "conclusion": "success"}
        answer |= {"head_sha": sha, "display_title": "ci", "run_started_at": "2026-12-22T00:00:00Z"}
        answer |= {"head_repository": {"full_name": "holetz/eclume"}, "html_url": ci_url(run)} | changes
        self.answer(f"ci/{name}-{sha}", json.dumps({"workflow_runs": [answer]}))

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
        "ECLUME_GATE_CI_WAIT": "0",
        "ECLUME_GATE_CI_INTERVAL": "0",
    }
    return Host(root, env)


def _new_host(root: Path) -> Host:
    """A host with nothing run yet."""
    for folder in ("rc", "args", "trees", "parents", "status", "diff", "ci"):
        (root / "state" / folder).mkdir(parents=True)
    for folder in ("bin", "home/eclume-gate"):
        (root / folder).mkdir(parents=True)
    for name, text in (("docker", DOCKER), ("gh", GH), ("nvidia-smi", NVIDIA_SMI)):
        (root / "bin" / name).write_text(text, encoding="utf-8")
        (root / "bin" / name).chmod(0o755)
    return _host(root)


@pytest.fixture
def host(tmp_path: Path) -> Host:
    """A host with nothing run yet."""
    return _new_host(tmp_path / "host")


# --- the gate image ----------------------------------------------------------------------------------


def test_the_pillars_run_on_the_image_built_with_the_pinned_quenching(host: Host) -> None:
    """By the ID of that build: the tag has no pin, and a gate of another commit may take it in the meantime."""
    assert host.gate("a" * 40, "--pillars", "docs")[1] == ["docs"]
    [build] = [b for b in (host.state / "builds").read_text(encoding="utf-8").splitlines() if "QUENCHING_SHA" in b]
    assert f"--build-arg QUENCHING_SHA={QUENCHING} -t eclume-gate:1.0.0 " in build
    ran = (host.state / "args" / "docs").read_text(encoding="utf-8")
    assert f" sha256:image-of-{QUENCHING} nice " in ran
    assert "eclume-gate:1.0.0" not in ran


@pytest.mark.parametrize("pin", ["12.0.0\n", "\n", "main # 12.0.0\n"])
def test_a_pin_that_is_not_a_full_commit_builds_and_runs_nothing(host: Host, pin: str) -> None:
    """An empty or symbolic ref would take whatever the default branch has that day."""
    host.answer("quenching-version", pin)
    host.extract("a" * 40)
    process = host.start("a" * 40, "--pillars", "docs")
    assert ".quenching-version does not start with a full commit SHA" in host.end(process)
    assert process.returncode not in (0, 75)
    assert host.runs() == []
    assert not (host.state / "builds").exists()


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
    host.answer("seconds-desktop", "0.7")
    shas = ["a" * 40, "b" * 40]
    for sha in shas:
        host.extract(sha)
    gates = [host.start(sha, "--pillars", "desktop") for sha in shas]
    outputs = [host.end(gate) for gate in gates]
    assert [gate.returncode for gate in gates] == [0, 0], outputs
    assert [run[2] for run in host.runs()] == ["alone", "alone"]


def test_pruning_leaves_the_target_folder_another_gate_builds_in(host: Host) -> None:
    """Over the cache budget the cargo folders start from scratch, except one in use: cargo would lose its files."""
    over_budget = Host(host.root, host.env | {"ECLUME_GATE_CACHE_GB": "-1"})
    host.answer("seconds-desktop", "3")
    host.extract("a" * 40)
    building = host.start("a" * 40, "--pillars", "desktop")
    cache = host.gate_dir / "cache"
    while not (cache / "target-desktop" / "busy").exists():
        assert building.poll() is None
        time.sleep(0.05)
    (cache / "target-mobile").mkdir()
    over_budget.extract("b" * 40)
    pruning = over_budget.start("b" * 40, "--pillars", "docs")
    over_budget.end(pruning)
    assert (cache / "target-desktop" / "busy").exists()
    assert not (cache / "target-mobile").exists()
    host.end(building)
    assert [building.returncode, pruning.returncode] == [0, 0]
    over_budget.extract("c" * 40)
    over_budget.end(over_budget.start("c" * 40, "--pillars", "docs"))
    assert not (cache / "target-desktop").exists()


# --- the speed bound of web-browser ---------------------------------------------------------------------


def _order(host: Host) -> list[str]:
    """`<pillar> starts` and `<pillar> ends`, as they happened."""
    return (host.state / "order").read_text(encoding="utf-8").splitlines()


def test_web_browser_starts_last_and_never_beside_python(host: Host) -> None:
    """It measures a time bound, and `python` keeps three processes busy; the other pillars do not wait for it."""
    host.answer("seconds-python", "1")
    host.gate("a" * 40, "--pillars", "python,web-browser,docs,contracts")
    order = _order(host)
    assert order.index("python ends") < order.index("web-browser starts")
    assert order.index("contracts ends") < order.index("python ends")


def test_web_browser_and_the_python_of_another_gate_take_turns(host: Host) -> None:
    """Two gates share the CPUs of the host."""
    host.answer("seconds-python", "1.5")
    shas = {"python": "a" * 40, "web-browser": "b" * 40}
    for sha in shas.values():
        host.extract(sha)
    first = host.start(shas["python"], "--pillars", "python")
    while not (host.state / "order").exists():
        assert first.poll() is None
        time.sleep(0.05)
    second = host.start(shas["web-browser"], "--pillars", "web-browser")
    outputs = [host.end(first), host.end(second)]
    assert [first.returncode, second.returncode] == [0, 0], outputs
    assert _order(host) == ["python starts", "python ends", "web-browser starts", "web-browser ends"]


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
    last, ran = host.gate(HEAD, "--all", "--host")
    assert (last, sorted(ran)) == ("success 13 pillars green", EVERY)
    return host.root


@pytest.fixture
def merged(_proved: Path, tmp_path: Path) -> Host:
    """HEAD had its own full gate, green, and MERGE brought exactly its tree to main."""
    return _host(Path(shutil.copytree(_proved, tmp_path / "host")))


def test_the_merge_of_a_proved_tree_publishes_without_running(merged: Host) -> None:
    """The status names the commit that proved the tree, and the log says where each pillar ran."""
    last, ran = merged.gate(MERGE)
    assert ran == []
    assert last == "success same tree as bbbbbbb: 13 pillars reused"
    log = (merged.gate_dir / "logs" / f"{MERGE}.log").read_text(encoding="utf-8")
    assert log.count(HEAD) >= len(EVERY)


def test_all_runs_every_pillar_of_a_proved_tree(merged: Host) -> None:
    """`--all` is the way to prove again."""
    last, ran = merged.gate(MERGE, "--all", "--host")
    assert last == "success 13 pillars green"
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
    assert last == "success 1 green (audit); 12 reused from bbbbbbb, same tree"
    pillars = json.loads(merged.record(TREE).read_text(encoding="utf-8"))["pillars"]
    assert {p: entry["sha"] for p, entry in pillars.items()} == dict.fromkeys(EVERY, HEAD) | {"audit": MERGE}


@pytest.mark.parametrize("state", ["failure", "error", "pending", ""])
def test_a_proof_whose_commit_is_no_longer_green_is_not_used(merged: Host, state: str) -> None:
    """The record is the host's; the status on GitHub still has the last word."""
    merged.answer(f"status/{HEAD}", state)
    last, ran = merged.gate(MERGE, "--host")
    assert last == "success 13 pillars green"
    assert sorted(ran) == EVERY


def test_a_waiver_is_not_a_proof(merged: Host) -> None:
    """`eclume/gate-dispensa` lets a release out; it proves nothing."""
    merged.answer("context", "eclume/gate-dispensa")
    assert sorted(merged.gate(MERGE, "--host")[1]) == EVERY


def test_an_unknown_tree_is_not_a_proof(merged: Host) -> None:
    """GitHub did not say the tree of the commit: nothing to compare, and nothing to record."""
    (merged.state / "trees" / MERGE).unlink()
    assert sorted(merged.gate(MERGE, "--host")[1]) == EVERY


def test_a_green_commit_without_a_record_does_not_prove_the_same_tree(merged: Host) -> None:
    """The diff to HEAD is empty, but nothing says that its green covered every pillar."""
    merged.record(TREE).unlink()
    last, ran = merged.gate(MERGE, "--host")
    assert last == "success 13 pillars green"
    assert sorted(ran) == EVERY


@pytest.mark.parametrize(("pillar", "code", "state"), [("web", 1, "failure"), ("gpu-e2e", 75, "error")])
def test_a_gate_that_is_not_green_records_nothing(host: Host, pillar: str, code: int, state: str) -> None:
    """A failure and an inconclusive GPU leave no proof for the next commit with that tree."""
    host.answer(f"trees/{HEAD}", TREE)
    host.answer(f"rc/{pillar}", str(code))
    assert host.gate(HEAD, "--all", "--host")[0].startswith(state)
    assert not host.record(TREE).exists()


def test_a_failure_drops_the_record_and_an_inconclusive_run_keeps_it(merged: Host) -> None:
    """A tree that failed is no longer proved; a busy GPU says nothing about it."""
    merged.answer("rc/gpu-e2e", "75")
    assert merged.gate(MERGE, "--all", "--host")[0].startswith("error")
    assert merged.record(TREE).exists()
    merged.answer("rc/gpu-e2e", "1")
    assert merged.gate(MERGE, "--all", "--host")[0].startswith("failure")
    assert not merged.record(TREE).exists()
    # Before the status: publishing may wait half an hour for GitHub, and another gate would use the record.
    assert (merged.state / "records-at-failure").read_text(encoding="utf-8") == ""


def test_a_partial_run_records_nothing(host: Host) -> None:
    """Even one that asked for all of them: it publishes no status to rest on."""
    host.answer(f"trees/{HEAD}", TREE)
    assert sorted(host.gate(HEAD, "--pillars", ",".join(gate.PILLARS))[1]) == EVERY
    assert not host.record(TREE).exists()


def _reduced(host: Host) -> list[str]:
    """HEAD changes only the docs over BASE and has a gate by diff; the pillars that ran."""
    host.answer("history", f"{HEAD}\n{BASE}\n")
    host.answer(f"trees/{HEAD}", TREE)
    host.answer(f"trees/{MERGE}", TREE)
    host.answer(f"diff/{BASE}...{HEAD}", "docs/index.md\n")
    last, ran = host.gate(HEAD, "--host")
    assert last == "success 1 green (docs); 12 skipped since aaaaaaa"
    host.answer("history", f"{MERGE}\n{HEAD}\n{BASE}\n")
    host.answer(f"diff/{HEAD}...{MERGE}", "")
    return ran


def test_a_reduced_run_proves_the_tree_through_the_record_of_its_base(host: Host) -> None:
    """The waived pillars point at BASE, and MERGE needs both commits green."""
    host.answer(f"trees/{BASE}", BASE_TREE)
    host.gate(BASE, "--all", "--host")
    assert _reduced(host) == ["docs"]
    pillars = json.loads(host.record(TREE).read_text(encoding="utf-8"))["pillars"]
    assert {p: entry["sha"] for p, entry in pillars.items()} == dict.fromkeys(EVERY, BASE) | {"docs": HEAD}
    last, ran = host.gate(MERGE)
    assert (last, ran) == ("success same tree as bbbbbbb: 13 pillars reused", [])
    host.answer(f"status/{BASE}", "failure")
    assert sorted(host.gate(MERGE, "--host")[1]) == EVERY


def test_a_reduced_run_over_a_base_without_a_record_proves_nothing(host: Host) -> None:
    """BASE is green from before the records: where its pillars ran cannot be shown, so MERGE runs them all."""
    host.answer(f"trees/{BASE}", BASE_TREE)
    host.answer(f"status/{BASE}", "success")
    assert _reduced(host) == ["docs"]
    assert not host.record(TREE).exists()
    assert sorted(host.gate(MERGE, "--host")[1]) == EVERY


def test_a_failure_of_an_unknown_tree_takes_every_record_back(merged: Host) -> None:
    """GitHub does not say which tree failed: any record may be of it, and a later commit would reuse that green."""
    other = merged.record("9" * 40)
    other.write_text("{}", encoding="utf-8")
    (merged.state / "trees" / MERGE).unlink()
    merged.answer("rc/web", "1")
    assert merged.gate(MERGE, "--all", "--host")[0] == "failure failed: web"
    assert not merged.record(TREE).exists()
    assert not other.exists()


def test_an_error_of_an_unknown_tree_takes_no_record_back(merged: Host) -> None:
    """A busy GPU says nothing about any tree."""
    (merged.state / "trees" / MERGE).unlink()
    merged.answer("rc/gpu-e2e", "75")
    assert merged.gate(MERGE, "--all", "--host")[0].startswith("error no proof: gpu-e2e")
    assert merged.record(TREE).exists()


def test_old_records_are_pruned(merged: Host) -> None:
    """A proof lasts as long as its log: 30 days."""
    old = merged.record("9" * 40)
    old.write_text("{}", encoding="utf-8")
    month_ago = (datetime.now(UTC) - timedelta(days=32)).timestamp()
    os.utime(old, (month_ago, month_ago))
    merged.gate(MERGE)
    assert not old.exists()
    assert merged.record(TREE).exists()


# --- the pillars CI proves ------------------------------------------------------------------------------


@pytest.fixture
def pushed(host: Host) -> Host:
    """HEAD is on GitHub, with a tree nobody proved yet."""
    host.answer(f"trees/{HEAD}", TREE)
    host.answer(f"ci/runs-{HEAD}", '{"workflow_runs": []}')
    return host


def test_ci_and_the_short_host_run_make_one_green(pushed: Host) -> None:
    """The host runs only what needs it, with no test service, and the record says where each pillar ran."""
    pushed.ci(HEAD)
    last, ran = pushed.gate(HEAD, "--all")
    assert (last, sorted(ran)) == ("success 13 pillars green", ON_HOST)
    assert " up " not in (pushed.state / "compose").read_text(encoding="utf-8")
    pillars = json.loads(pushed.record(TREE).read_text(encoding="utf-8"))["pillars"]
    assert {p: entry["where"] for p, entry in pillars.items()} == dict.fromkeys(IN_CI, ci_url()) | dict.fromkeys(
        ON_HOST, "host"
    )


def test_the_record_of_ci_and_host_proves_the_merge(pushed: Host) -> None:
    """Like the record of a full run: the merge of the same tree runs nothing and asks CI nothing."""
    pushed.ci(HEAD)
    pushed.gate(HEAD, "--all")
    pushed.answer("history", f"{MERGE}\n{HEAD}\n")
    pushed.answer(f"trees/{MERGE}", TREE)
    assert pushed.gate(MERGE) == ("success same tree as bbbbbbb: 13 pillars reused", [])


@pytest.mark.parametrize(
    ("conclusion", "status"),
    [
        (None, "error no proof: web (not proved in CI)"),
        ("skipped", "error no proof: web (not proved in CI)"),
        ("cancelled", "error no proof: web (not proved in CI)"),
        ("timed_out", "error no proof: web (not proved in CI)"),
        ("failure", "failure failed: web"),
    ],
)
def test_a_job_that_did_not_pass_is_not_a_proof(pushed: Host, conclusion: str | None, status: str) -> None:
    """Even in a run that ended green. The host then runs nothing: no GPU for a commit CI did not clear."""
    jobs = {p: c for p, c in (dict.fromkeys(IN_CI, "success") | {"web": conclusion}).items() if c}
    pushed.ci(HEAD, jobs=jobs)
    assert pushed.gate(HEAD, "--all") == (status, [])
    assert not pushed.record(TREE).exists()


NOT_PROVED = f"error no proof: {', '.join(IN_CI)} (not proved in CI)"


@pytest.mark.parametrize(
    "run",
    [
        pytest.param({"conclusion": "failure"}, id="a red run, whatever its jobs say"),
        pytest.param({"conclusion": "cancelled"}, id="a cancelled run"),
        pytest.param({"status": "in_progress", "conclusion": None}, id="a run that does not end in time"),
        pytest.param({"head_repository": {"full_name": "someone/eclume"}}, id="a run of a fork"),
        pytest.param({"event": "pull_request", "display_title": f"x · {MERGE}"}, id="a pull request behind main"),
    ],
)
def test_a_run_that_does_not_count_proves_nothing(pushed: Host, run: dict[str, object]) -> None:
    """All its jobs are green, and still the commit gets a clear refusal and the host runs nothing."""
    pushed.answer(f"trees/{MERGE}", BASE_TREE)
    pushed.answer(f"parents/{MERGE}", f"{BASE} {HEAD}")
    pushed.ci(HEAD, **run)
    last, ran = pushed.gate(HEAD, "--all")
    assert NOT_PROVED.startswith(last)
    assert last.startswith("error no proof: python, contracts, web")
    assert ran == []


@pytest.mark.parametrize("answer", ["runs", "jobs", "tree"])
def test_no_ci_run_and_no_answer_from_github_are_refusals(pushed: Host, answer: str) -> None:
    """Nobody ran CI, or GitHub does not say: an `error` that says so, never a commit left pending."""
    if answer != "runs":
        pushed.ci(HEAD)
        (pushed.state / {"jobs": "ci/jobs-7", "tree": f"trees/{HEAD}"}[answer]).unlink()
    last, ran = pushed.gate(HEAD, "--all")
    assert last.startswith("error no proof: python")
    assert ran == []
    log = (pushed.gate_dir / "logs" / f"{HEAD}.log").read_text(encoding="utf-8")
    assert "gh workflow run ci.yml" in log
    assert f"gate.sh --host {HEAD}" in log


def test_the_gate_waits_for_ci_to_end(pushed: Host) -> None:
    """Fired with the push, it says it is waiting, holds no slot meanwhile, and answers when CI does."""
    pushed.ci(HEAD, name="next-runs")
    pushed.ci(HEAD, status="in_progress", conclusion=None)
    waiting = Host(pushed.root, pushed.env | {"ECLUME_GATE_CI_WAIT": "1"})
    last, ran = waiting.gate(HEAD, "--all")
    assert (last, sorted(ran)) == ("success 13 pillars green", ON_HOST)
    published = (pushed.state / "published").read_text(encoding="utf-8").splitlines()
    assert [line.split(" · ")[0] for line in published[:-1]] == [
        "pending waiting for CI",
        "pending running 2 pillars on the host",
    ]


def test_the_merge_takes_the_jobs_of_the_pull_request(pushed: Host) -> None:
    """The branch was never gated: its green run tested the tree the merge brought to `main`."""
    pushed.answer(f"trees/{MERGE}", TREE)
    pushed.answer(f"parents/{MERGE}", f"{BASE} {HEAD}")
    pushed.answer(f"ci/runs-{MERGE}", '{"workflow_runs": []}')
    tested = "d" * 40
    pushed.answer(f"trees/{tested}", TREE)
    pushed.answer(f"parents/{tested}", f"{BASE} {HEAD}")
    pushed.ci(HEAD, event="pull_request", display_title=f"Title · {tested}")
    last, ran = pushed.gate(MERGE, "--all")
    assert (last, sorted(ran)) == ("success 13 pillars green", ON_HOST)


@pytest.mark.parametrize(
    ("files", "jobs", "status"),
    [
        ("docs/index.md", {"docs": "success", "web": "skipped"}, "success 1 green (docs); 12 skipped since aaaaaaa"),
        (".design/tokens.json", None, "success no pillar required; 13 skipped since aaaaaaa"),
        ("web/src/App.jsx\ndocs/index.md", {"docs": "success"}, "error no proof: web, web-browser (not proved in CI)"),
    ],
)
def test_ci_owes_only_what_the_diff_requires(
    pushed: Host, files: str, jobs: dict[str, str] | None, status: str
) -> None:
    """A skipped job is waived by the path map or it is missing; a commit with nothing for the host takes no slot."""
    pushed.answer("history", f"{HEAD}\n{BASE}\n")
    pushed.answer(f"status/{BASE}", "success")
    pushed.answer(f"diff/{BASE}...{HEAD}", f"{files}\n")
    if jobs:
        pushed.ci(HEAD, jobs=jobs)
    assert pushed.gate(HEAD) == (status, [])
    assert not (pushed.gate_dir / ".trava-0").exists()


def test_gates_without_a_slot_do_not_share_the_file_of_their_record(pushed: Host) -> None:
    """Two that run nothing here may write their records at the same time; a folder stands for the file of the other."""
    pushed.answer(f"trees/{BASE}", BASE_TREE)
    pushed.gate(BASE, "--all", "--host")
    pushed.answer("history", f"{HEAD}\n{BASE}\n")
    pushed.answer(f"diff/{BASE}...{HEAD}", "docs/index.md\n")
    pushed.ci(HEAD, jobs={"docs": "success"})
    (pushed.gate_dir / "proofs" / ".new-").mkdir()
    assert pushed.gate(HEAD) == ("success 1 green (docs); 12 skipped since aaaaaaa", [])
    pillars = json.loads(pushed.record(TREE).read_text(encoding="utf-8"))["pillars"]
    assert (pillars["docs"]["where"], pillars["web"]["where"]) == (ci_url(), "host")


def test_the_host_runs_audit_when_ci_has_none_of_today(pushed: Host) -> None:
    """Its proof lasts one UTC day: a branch gated today and merged tomorrow would always miss it."""
    pushed.ci(HEAD, day=f"{datetime.now(UTC) - timedelta(days=1):%Y-%m-%d}")
    last, ran = pushed.gate(HEAD, "--all")
    assert (last, sorted(ran)) == ("success 13 pillars green", sorted(["audit", *ON_HOST]))
    pillars = json.loads(pushed.record(TREE).read_text(encoding="utf-8"))["pillars"]
    assert (pillars["audit"]["where"], pillars["web"]["where"]) == ("host", ci_url())


def test_an_audit_that_failed_in_ci_today_is_a_failure(pushed: Host) -> None:
    """The host does not get a second opinion."""
    pushed.ci(HEAD, conclusion="failure", jobs=dict.fromkeys(IN_CI, "success") | {"audit": "failure"})
    assert pushed.gate(HEAD, "--all") == ("failure failed: audit", [])


def test_the_host_failing_its_own_pillar_is_a_failure(pushed: Host) -> None:
    """A green CI does not cover the pillars only the host runs, and a busy GPU is still no proof."""
    pushed.ci(HEAD)
    pushed.answer("rc/claude", "1")
    assert pushed.gate(HEAD, "--all")[0] == "failure failed: claude"
    pushed.answer("rc/claude", "0")
    pushed.answer("rc/gpu-e2e", "75")
    assert pushed.gate(HEAD, "--all")[0] == "error no proof: gpu-e2e (inconclusive: GPU busy)"
    assert not pushed.record(TREE).exists()


def test_host_runs_everything_without_asking_ci(pushed: Host) -> None:
    """For when GitHub Actions is down: the same status, from the host alone, even beside a red run."""
    pushed.ci(HEAD, conclusion="failure", jobs=dict.fromkeys(IN_CI, "failure"))
    last, ran = pushed.gate(HEAD, "--all", "--host")
    assert (last, sorted(ran)) == ("success 13 pillars green", EVERY)
    assert " up " in (pushed.state / "compose").read_text(encoding="utf-8")
    pillars = json.loads(pushed.record(TREE).read_text(encoding="utf-8"))["pillars"]
    assert {entry["where"] for entry in pillars.values()} == {"host"}


def test_a_commit_main_left_behind_while_waiting_is_abandoned(pushed: Host) -> None:
    """Only with the flag of the pre-push hook: the tip has its own gate."""
    pushed.ci(HEAD)
    pushed.answer("main", MERGE)
    pushed.answer(f"diff/{HEAD}...{MERGE}", "ahead")
    assert sorted(pushed.gate(HEAD, "--all")[1]) == ON_HOST
    pushed.extract(HEAD)
    pushed.end(pushed.start(HEAD, "--all", "--supersedable"))
    assert (pushed.state / "published").read_text(encoding="utf-8").endswith("error superseded by ccccccc\n")
    assert len(pushed.runs()) == len(ON_HOST)


# --- the wait for the GPU -------------------------------------------------------------------------------


def _with_gpu(host: Host, vram: str, **env: str) -> Host:
    """HEAD extracted with the real `gpu-e2e.sh`, over a GPU with these MiB free, one line per question."""
    host.extract(HEAD)
    for name in ("gpu-e2e.sh", "gpu-lib.sh"):
        shutil.copy(DEPLOY / name, host.gate_dir / f"src-{HEAD}-1" / "deploy" / name)
    host.answer("vram", vram)
    return Host(host.root, host.env | {"ECLUME_GPU_E2E_INTERVAL": "0"} | env)


def _statuses(host: Host) -> list[str]:
    """Every status published, without time and log."""
    published = host.state / "published"
    return [line.split(" · ")[0].removesuffix("…") for line in published.read_text(encoding="utf-8").splitlines()]


def test_a_published_gate_waits_for_the_gpu_and_says_so(pushed: Host) -> None:
    """Production keeps its model for up to an hour after a job: the wait outlasts it, and the log gives the reason."""
    pushed.ci(HEAD)
    host = _with_gpu(pushed, "2000\n2000\n6000\n")
    output = host.end(host.start(HEAD, "--all"))
    assert _statuses(host) == [
        "pending running 2 pillars on the host",
        "pending waiting for the GPU, up to 75 min",
        "pending running gpu-e2e on the host",
        "success 13 pillars green",
    ]
    log = (host.gate_dir / "logs" / f"{HEAD}.log").read_text(encoding="utf-8")
    assert "free VRAM 2000 MiB, below the minimum of 4096 MiB" in log, output
    assert "production worker" in log


def test_a_free_gpu_changes_no_status(pushed: Host) -> None:
    """Without a wait there is nothing to say."""
    pushed.ci(HEAD)
    host = _with_gpu(pushed, "6000\n")
    host.end(host.start(HEAD, "--all"))
    assert _statuses(host) == ["pending running 2 pillars on the host", "success 13 pillars green"]


def test_a_partial_run_waits_less_and_publishes_nothing(pushed: Host) -> None:
    """Someone is watching it."""
    host = _with_gpu(pushed, "2000\n6000\n")
    gate_run = host.start(HEAD, "--pillars", "gpu-e2e")
    assert "waiting (up to 20 min)" in host.end(gate_run)
    assert gate_run.returncode == 0
    assert not (host.state / "published").exists()


def test_the_wait_asked_for_wins(pushed: Host) -> None:
    """`ECLUME_GPU_E2E_WAIT` holds for both kinds of run; past it the GPU is no proof."""
    pushed.ci(HEAD)
    host = _with_gpu(pushed, "2000\n", ECLUME_GPU_E2E_WAIT="0")
    host.end(host.start(HEAD, "--all"))
    assert _statuses(host)[-1] == "error no proof: gpu-e2e (inconclusive: GPU busy)"
    assert "gpu-e2e" not in [run[0] for run in host.runs()]


def test_the_gpu_of_another_gate_is_the_same_wait(pushed: Host) -> None:
    """The limit covers the turn of the other gate too, and the status says it from the start."""
    pushed.ci(HEAD)
    lock = pushed.gate_dir / ".trava-gpu"
    with lock.open("w", encoding="utf-8") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        host = _with_gpu(pushed, "6000\n", ECLUME_GPU_E2E_WAIT="0")
        host.end(host.start(HEAD, "--all"))
        assert _statuses(host)[-1] == "error no proof: gpu-e2e (inconclusive: GPU busy)"
        assert "gpu-e2e" not in [run[0] for run in host.runs()]
        (host.state / "published").unlink()
        host = _with_gpu(pushed, "6000\n")
        waiting = host.start(HEAD, "--all")
        while not (host.state / "published").exists() or "waiting" not in _statuses(host)[-1]:
            assert waiting.poll() is None
            time.sleep(0.05)
        assert "gpu-e2e" not in [run[0] for run in host.runs()]
    host.end(waiting)
    assert _statuses(host)[1:] == [
        "pending waiting for the GPU, up to 75 min",
        "pending running gpu-e2e on the host",
        "success 13 pillars green",
    ]
