# ruff: noqa: INP001, S101  # loose tests of the deploy scripts; deploy/ is not a Python package
"""Tests of `gate.py`: the decision on the `eclume/gate` status, the description and the push targets."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

_spec = importlib.util.spec_from_file_location("gate", Path(__file__).with_name("gate.py"))
assert _spec is not None
assert _spec.loader is not None
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)

SHA = "a" * 40
USAGE_ERROR = 2
LOG = f"~/eclume-gate/logs/{SHA}.log"


def combined(*statuses: tuple[str, str]) -> dict[str, object]:
    """A GitHub combined status with one status per context."""
    return {"state": "pending", "statuses": [{"context": c, "state": s} for c, s in statuses]}


def run(
    argv: list[str], data: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> tuple[int, str]:
    """Runs `gate.main` with the data on stdin and returns (code, output)."""
    monkeypatch.setattr("sys.stdin", io.StringIO(data))
    code = gate.main(argv)
    return code, capsys.readouterr().out


# --- decide ---------------------------------------------------------------------------------------


def test_decide_clears_only_with_the_gate_in_success() -> None:
    """Only `success` clears; the other states refuse, naming the state."""
    assert gate.decide(combined(("eclume/gate", "success")))[0] is True
    for state in ("pending", "failure", "error"):
        cleared, message = gate.decide(combined(("eclume/gate", state)))
        assert cleared is False
        assert state in message


def test_decide_refuses_without_the_gate_even_with_other_green_contexts() -> None:
    """Another green context, or the waiver, does not replace the gate."""
    cleared, message = gate.decide(combined(("ci/other", "success"), ("eclume/gate-dispensa", "failure")))
    assert cleared is False
    assert "missing" in message


def test_decide_reads_the_latest_per_context_of_the_combined_status() -> None:
    """The combined status already carries one per context; the waiver beside it does not get in the way."""
    assert gate.decide(combined(("eclume/gate-dispensa", "failure"), ("eclume/gate", "success")))[0] is True


def test_decide_from_the_command_line(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Exit code 0 only with a green gate; invalid input counts as a missing gate."""
    code, out = run(["decide"], json.dumps(combined(("eclume/gate", "success"))), monkeypatch, capsys)
    assert code == 0
    assert "success" in out
    code, out = run(["decide"], "not json", monkeypatch, capsys)
    assert code == 1
    assert "missing" in out


# --- describe ------------------------------------------------------------------------------------


def every(code: int = 0) -> dict[str, int]:
    """Every pillar with the same exit code."""
    return dict.fromkeys(gate.PILLARS, code)


def test_describe_success_only_with_every_pillar_green() -> None:
    """`success` needs every pillar with exit 0."""
    state, text = gate.describe(every(), 125, LOG)
    assert state == "success"
    assert text == f"{len(gate.PILLARS)} pillars green · 2min05s · log {LOG}"


def test_describe_failure_names_the_failed_pillars_in_order() -> None:
    """The description names the failed pillars, in `--list` order."""
    results = every() | {"windows": 101, "python": 1}
    state, text = gate.describe(results, 40, LOG)
    assert state == "failure"
    assert text.startswith("failed: python, windows · 40s")


def test_describe_error_when_a_pillar_is_missing() -> None:
    """A pillar without a result is a gate without proof: `error`."""
    results = every()
    del results["mobile"]
    state, text = gate.describe(results, 0, LOG)
    assert state == "error"
    assert "no proof: mobile" in text


def test_describe_says_when_the_missing_proof_is_the_one_of_ci() -> None:
    """The host runs nothing then, so its own pillars are not named: what to look at is the CI run."""
    in_ci = {p: 0 for p in gate.PILLARS if p not in (*gate.GATE_ONLY, "mobile", "android")}
    state, text = gate.describe(in_ci, 0, LOG)
    assert state == "error"
    assert text.startswith("no proof: mobile, android (not proved in CI) · 0s")
    assert gate.describe(in_ci | {"mobile": 1}, 0, LOG) == ("failure", f"failed: mobile · 0s · log {LOG}")
    proved = in_ci | {"mobile": 0, "android": 0}
    assert gate.describe(proved, 0, LOG)[1].startswith("no proof: claude, gpu-e2e · 0s")


def test_describe_fits_in_140_characters() -> None:
    """GitHub refuses a description longer than 140 characters."""
    state, text = gate.describe(every(1), 3600 * 2, "~/" + "x" * 200)
    assert state == "failure"
    assert len(text) <= gate.DESCRIPTION_LIMIT
    assert text.startswith("failed: python, contracts")


def test_describe_from_the_command_line(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """State on the first line and description on the second."""
    data = "\n".join(f"{p} 0" for p in gate.PILLARS) + "\n"
    code, out = run(["describe", "--duration", "61", "--log", LOG], data, monkeypatch, capsys)
    assert code == 0
    assert out.splitlines() == ["success", f"{len(gate.PILLARS)} pillars green · 1min01s · log {LOG}"]


def test_invalid_result_is_refused() -> None:
    """An unknown pillar in the input is an error, not a green pillar."""
    with pytest.raises(ValueError, match="invalid"):
        gate.read_results(["lumea 0"])


# --- push-targets ---------------------------------------------------------------------------------


def test_push_targets_only_main_and_no_deleted_ref() -> None:
    """Only updates of `refs/heads/main` fire the gate; deleting the ref does not."""
    lines = [
        f"refs/heads/main {SHA} refs/heads/main {'b' * 40}",
        f"refs/heads/plan/1-x {'c' * 40} refs/heads/plan/1-x {gate.NULL_SHA}",
        f"(delete) {gate.NULL_SHA} refs/heads/main {'d' * 40}",
        f"refs/heads/other {'e' * 40} refs/heads/main {SHA}",
    ]
    assert gate.push_targets(lines) == [SHA, "e" * 40]


def test_push_targets_from_the_command_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One SHA per output line."""
    code, out = run(["push-targets"], f"refs/heads/main {SHA} refs/heads/main {'b' * 40}\n", monkeypatch, capsys)
    assert code == 0
    assert out.split() == [SHA]


# --- contract with CI -----------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"


def commands(job: dict[str, object]) -> str:
    """All of a workflow job's `run:`, as one string."""
    steps = job.get("steps") or []
    assert isinstance(steps, list)
    return "\n".join(str(step.get("run", "")) for step in steps)


def test_each_ci_job_calls_its_pillar() -> None:
    """Each pillar job of `ci.yml` calls `deploy/pillars.sh <job>`; the gate-only pillars stay out of CI."""
    jobs = yaml.safe_load((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))["jobs"]
    ci_pillars = set(jobs) - {"changes"}
    assert ci_pillars == set(gate.PILLARS) - set(gate.GATE_ONLY)
    for name in ci_pillars:
        assert f"bash deploy/pillars.sh {name}" in commands(jobs[name]), name
    for pillar in gate.GATE_ONLY:
        assert f"pillars.sh {pillar}" not in (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")


def test_only_what_needs_the_host_is_gate_only() -> None:
    """Every other pillar has its CI job, whose green the gate accepts; the CUDA proof comes last."""
    assert gate.GATE_ONLY == ("claude", "gpu-e2e")
    assert gate.PILLARS[-1] == "gpu-e2e"


def test_the_real_claude_is_required_whenever_python_is() -> None:
    """Its tests left the `python` pillar of the gate: nothing that ran them there may pass without them.

    The one difference is deploy/, where the pillar uses two files besides the ones that run everything.
    """
    of_deploy = {"deploy/skips.py", "deploy/expected-skips-claude.txt"}
    assert set(gate.FILTERS["claude"]) - of_deploy == set(gate.FILTERS["python"]) - {"deploy/**"}
    assert of_deploy <= set(gate.FILTERS["claude"])
    assert "deploy/**" in gate.FILTERS["python"]


@pytest.mark.parametrize("name", sorted(set(gate.PILLARS) - set(gate.GATE_ONLY)))
def test_a_ci_job_is_green_only_if_its_pillar_is(name: str) -> None:
    """The green of the job clears a deploy: its pillar runs in one plain step, and nothing forgives a failure."""
    job = yaml.safe_load((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))["jobs"][name]
    assert job["needs"] == "changes"
    assert job["if"] == f"needs.changes.outputs.{name} == 'true'"
    assert job["timeout-minutes"] <= 30  # noqa: PLR2004 — the gate waits 45 minutes for the whole run
    assert "strategy" not in job
    assert not [part for part in (job, *job["steps"]) if "continue-on-error" in part]
    assert [step for step in job["steps"] if "pillars.sh" in str(step.get("run"))] == [
        {"run": f"bash deploy/pillars.sh {name}"}
    ]


def test_ci_uses_the_tool_versions_of_the_gate_image() -> None:
    """The two sides prove the same thing with the same tools; what CI downloads has its sum checked."""
    jobs = yaml.safe_load((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))["jobs"]
    image = (ROOT / "deploy/gate.Dockerfile").read_text(encoding="utf-8")
    windows_image = (ROOT / "desktop/build-windows.Dockerfile").read_text(encoding="utf-8")
    assert f"cargo-deny --version {jobs['audit']['env']['CARGO_DENY']} " in image
    assert f"cargo-xwin --version {jobs['windows']['env']['CARGO_XWIN']} " in windows_image
    [pip_audit] = re.findall(r"pip-audit==[\d.]+", commands(jobs["audit"]))
    assert pip_audit in image
    assert re.fullmatch(r"[0-9a-f]{64}", jobs["audit"]["env"]["CARGO_DENY_SHA256"])
    assert 'echo "$CARGO_DENY_SHA256  $archive" | sha256sum -c -' in commands(jobs["audit"])
    # Compiled on both sides: the release binary is static musl and takes 10 minutes to unpack the Windows SDK.
    assert 'cargo install --locked cargo-xwin --version "$CARGO_XWIN"' in commands(jobs["windows"])
    assert "bash mobile/scripts/android-sdk.sh --build-only" in commands(jobs["android"])


@pytest.mark.parametrize("path", sorted(WORKFLOWS.glob("*.yml")), ids=lambda path: path.name)
def test_no_workflow_can_publish_the_gate_or_run_on_our_machines(path: Path) -> None:
    """Only the host publishes `eclume/gate`, and the code of a fork never reaches the host or a write token."""
    text = path.read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    assert workflow["permissions"] == {"contents": "read"}
    assert "pull_request_target" not in text
    assert "workflow_run" not in text
    assert "self-hosted" not in text
    granted = [job.get("permissions") or {} for job in workflow["jobs"].values()]
    assert not [scopes for scopes in granted if not isinstance(scopes, dict) or scopes.get("statuses") == "write"]


def test_ci_has_no_secret_and_only_reads() -> None:
    """A pull request of a fork runs this workflow with the changes it wants."""
    text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    assert "secrets." not in text
    granted = [job.get("permissions") or {} for job in yaml.safe_load(text)["jobs"].values()]
    assert {access for scopes in granted for access in scopes.values()} == {"read"}


@pytest.mark.parametrize(
    "path",
    [
        "worker-gpu/src/x.py",
        "engines/whisperx/a.py",
        "contracts/transcript.schema.json",
        "deploy/docker-compose.gpu-test.yml",
    ],
)
def test_gpu_e2e_required_by_gpu_engines_and_schema(path: str) -> None:
    """A change in worker-gpu, the engines, the transcript schema or the compose turns `gpu-e2e` on."""
    assert "gpu-e2e" in gate.required_pillars([path])


def test_gpu_e2e_skipped_for_a_web_only_change() -> None:
    """A change only in `web/` does not pay for the GPU."""
    assert "gpu-e2e" not in gate.required_pillars(["web/src/App.jsx"])


def test_gpu_e2e_75_is_inconclusive_no_proof_never_success_nor_failure() -> None:
    """Exit 75 of `gpu-e2e` (GPU busy) becomes an "inconclusive" `error`, distinct from failure."""
    state, text = gate.describe(every() | {"gpu-e2e": 75}, 10, LOG)
    assert state == "error"
    assert "no proof: gpu-e2e" in text
    assert "inconclusive" in text
    assert "failed" not in text


def test_gpu_e2e_real_failure_is_failure() -> None:
    """Any other non-zero exit of `gpu-e2e` is a failure, not inconclusive."""
    state, text = gate.describe(every() | {"gpu-e2e": 1}, 10, LOG)
    assert state == "failure"
    assert text.startswith("failed: gpu-e2e")


def test_75_in_another_pillar_is_failure() -> None:
    """Only `gpu-e2e` has the inconclusive code."""
    state, _ = gate.describe(every() | {"python": 75}, 10, LOG)
    assert state == "failure"


def test_pillars_sh_lists_the_same_pillars_as_the_gate() -> None:
    """`pillars.sh --list` and `gate.PILLARS` move together."""
    text = (ROOT / "deploy" / "pillars.sh").read_text(encoding="utf-8")
    assert f"PILLARS=({' '.join(gate.PILLARS)})" in text


def test_pillars_sh_runs_every_pillar_it_lists() -> None:
    """A pillar in the list with no command in the `case`, or no function, would only print the usage."""
    text = (ROOT / "deploy" / "pillars.sh").read_text(encoding="utf-8")
    accepted = re.search(r'^  (\S+)\) "pillar_', text, re.MULTILINE)
    assert accepted
    assert accepted[1].split("|") == list(gate.PILLARS)
    assert not [p for p in gate.PILLARS if f"\npillar_{p.replace('-', '_')}() {{" not in text]


@pytest.mark.parametrize("name", ["desktop-release.yml"])
def test_release_workflows_check_the_gate_before_publishing(name: str) -> None:
    """When they publish, the Actions releases check the commit's `eclume/gate`, with no waiver."""
    jobs = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"]
    checks = [
        (job_name, step)
        for job_name, job in jobs.items()
        for step in job.get("steps") or []
        if "deploy/gate.py decide" in str(step.get("run", ""))
    ]
    assert len(checks) == 1, name
    job_name, step = checks[0]
    assert "publish == 'true'" in step["if"]
    assert "--skip-gate" not in step["run"]
    assert jobs[job_name]["permissions"]["statuses"] == "read"


# --- pillars by diff ------------------------------------------------------------------------------


# The files of deploy/ that can change how every pillar is built or proved.
EVERY_PROOF = tuple(
    f"deploy/{name}"
    for name in (
        "ci_proof.py",
        "context-lib.sh",
        "gate-host.sh",
        "gate.Dockerfile",
        "gate.py",
        "gate.sh",
        "pillars.sh",
    )
)
# Files deploy/ does not have, some of them close to a name it has.
NOT_IN_THE_MAP = (
    "deploy/new-script.sh",
    "deploy/.env.new",
    "deploy/conftest.py",
    "deploy/README.mdx",
    "deploy/xbackup.sh",
    "deploy/backup.sh.new",
    "deploy/test_new.sh",
    "deploy/new-folder/README.md",
    "deploy/new-folder/deeper/test_new.py",
)


def _ci_filters() -> dict[str, set[str]]:
    """The path filters of the `changes` job of `ci.yml`, with the YAML anchors resolved."""
    jobs = yaml.safe_load((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))["jobs"]
    steps = jobs["changes"]["steps"]
    filters = yaml.safe_load(next(p["with"]["filters"] for p in steps if p.get("id") == "filter"))

    def flatten(items: list[object]) -> set[str]:
        out: set[str] = set()
        for item in items:
            out |= flatten(item) if isinstance(item, list) else {str(item)}
        return out

    return {name: flatten(items) for name, items in filters.items() if name in gate.PILLARS}


def test_gate_path_map_is_the_ci_filter_map() -> None:
    """CI runs exactly the pillars the gate will ask it about: the paths of each one and the triggers of all."""
    from_ci = _ci_filters()
    assert set(from_ci) == set(gate.PILLARS) - set(gate.GATE_ONLY)
    for pillar, globs in from_ci.items():
        assert set(gate.FILTERS[pillar]) | set(gate.TRIGGERS_OF_ALL) == globs, pillar
    assert set(gate.FILTERS) == set(gate.PILLARS)


def test_pytest_testpaths_are_in_the_python_filter() -> None:
    """Each `testpaths` folder sits under a `<prefix>/**` glob of the CI `python` filter."""
    testpaths = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["pytest"]["ini_options"][
        "testpaths"
    ]
    prefixes = {g.removesuffix("/**") for g in _ci_filters()["python"] if g.endswith("/**")}
    uncovered = [folder for folder in testpaths if not any(folder == p or folder.startswith(f"{p}/") for p in prefixes)]
    assert not uncovered, f"testpaths folders outside the CI python filter: {uncovered}"


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (["web/src/App.jsx"], ["web", "web-browser"]),
        (["extension/src/core/outbox.ts"], ["extension"]),
        (["docs/index.md"], ["docs"]),
        (["README.md"], ["docs"]),
        ([".quenching-version"], ["docs"]),
        (["server/eclume_server/app.py"], ["python", "claude"]),
        (["contracts/openapi.yaml"], ["python", "contracts", "web", "web-browser", "claude"]),
        (["desktop/src-tauri/src/main.rs"], ["desktop", "windows"]),
        (["mobile/src-tauri/src/lib.rs"], ["mobile", "android"]),
        (["desktop/crates/core/src/lib.rs"], ["desktop", "mobile", "windows", "android"]),
        (["web/src/lib/vocabulario.js"], ["web", "web-browser", "desktop", "mobile", "windows", "android"]),
        (["desktop/deny.toml"], ["desktop", "audit", "windows"]),
        (["deploy/README.md"], ["python", "docs"]),
        (["deploy/backup.sh"], ["python", "docs"]),
        (["deploy/docker-compose.prod.yml"], ["python", "docs"]),
        (["deploy/test_gate.py"], ["python", "docs"]),
        (["deploy/docker-compose.mock.yml"], ["python", "contracts", "web-browser", "docs"]),
        (["deploy/audit-exceptions.txt"], ["python", "docs", "audit"]),
        (["deploy/skips.py"], ["python", "docs", "claude", "gpu-e2e"]),
        (["deploy/expected-skips-claude.txt"], ["python", "docs", "claude"]),
        (["deploy/gpu-e2e.sh"], ["python", "docs", "gpu-e2e"]),
        ([".quenching-version", "deploy/gpu-lib.sh"], ["python", "docs", "gpu-e2e"]),
        ([".design/tokens.json", ".claude/settings.json"], []),
        ([], []),
    ],
)
def test_required_pillars_by_the_path_map(files: list[str], expected: list[str]) -> None:
    """Each file turns on the pillars that consume it, in `PILLARS` order; the rest turns on none."""
    assert gate.required_pillars(files) == [p for p in gate.PILLARS if p in expected]


@pytest.mark.parametrize(
    "path",
    [
        *EVERY_PROOF,
        *NOT_IN_THE_MAP,
        ".github/workflows/ci.yml",
        "uv.lock",
        "pyproject.toml",
        "web/package-lock.json",
        "desktop/Cargo.lock",
        "desktop/rust-toolchain.toml",
        ".nvmrc",
    ],
)
def test_deploy_lock_and_toolchain_run_everything(path: str) -> None:
    """What proves every pillar, a file of `deploy/` nobody mapped, a lock or the toolchain: every pillar."""
    assert gate.required_pillars([path]) == list(gate.PILLARS)
    assert gate.required_pillars(["docs/index.md", path]) == list(gate.PILLARS)


def _selected_by_ci(path: str) -> list[str]:
    """The pillars whose filter in `ci.yml` matches the path."""
    from_ci = _ci_filters()
    return [p for p in gate.PILLARS if p in from_ci and gate.matches(path, tuple(from_ci[p]))]


def test_ci_and_the_gate_select_the_same_pillars_for_every_file_of_deploy() -> None:
    """A pillar the gate requires and CI skips would leave the commit without a proof."""
    files = [f"deploy/{f.name}" for f in (ROOT / "deploy").iterdir() if f.is_file()]
    assert set(EVERY_PROOF) <= set(files)
    for path in [*files, *NOT_IN_THE_MAP, ".quenching-version"]:
        assert _selected_by_ci(path) == [p for p in gate.required_pillars([path]) if p not in gate.GATE_ONLY], path


def test_the_names_of_the_deploy_map_exist() -> None:
    """A name left behind would keep a new file of that name from running every pillar."""
    assert not [name for name in gate.DEPLOY_NAMED if not list((ROOT / "deploy").glob(name))]
    assert not [path for path in EVERY_PROOF if not (ROOT / path).is_file()]
    # The one pattern: pytest collects these and nothing else reads them.
    assert [name for name in gate.DEPLOY_NAMED if re.search(r"[^\w.-]", name)] == ["test_*.py"]


def test_a_pillar_is_required_by_the_deploy_files_its_commands_name() -> None:
    """The map follows the readers: a pillar that starts to use a file of `deploy/` has to be selected by it."""
    jobs = yaml.safe_load((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))["jobs"]
    script = (ROOT / "deploy/pillars.sh").read_text(encoding="utf-8")
    gpu = "".join((ROOT / f"deploy/{name}").read_text(encoding="utf-8") for name in ("gpu-e2e.sh", "gpu-lib.sh"))
    named = 0
    for pillar in gate.PILLARS:
        body = re.search(rf"^pillar_{pillar.replace('-', '_')}\(\) {{\n(.*?)^}}", script, re.MULTILINE | re.DOTALL)
        assert body, pillar
        text = body[1] + (commands(jobs[pillar]) if pillar in jobs else "") + (gpu if pillar == "gpu-e2e" else "")
        for path in re.findall(r"deploy/[\w.-]*\w", text):
            named += 1
            assert pillar in gate.required_pillars([path]), f"{pillar} uses {path}"
    assert named > len(gate.PILLARS)


def test_a_negated_group_only_ends_a_glob() -> None:
    """Anywhere else the two readers of the glob could disagree: better no answer than a wrong one."""
    assert gate.matches("deploy/ab", ("deploy/!(a|b*)",))
    assert not gate.matches("deploy/bc", ("deploy/!(a|b*)",))
    with pytest.raises(ValueError, match="only at the end"):
        gate.matches("deploy/x.py", ("deploy/!(a|b).py",))


def test_unknown_diff_runs_everything() -> None:
    """Without a diff (first run, rewritten history), every pillar."""
    assert gate.required_pillars(None) == list(gate.PILLARS)


def test_gate_only_pillars_from_the_command_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """What `gate-host.sh` runs itself, one per line."""
    assert run(["pillars", "--gate-only"], "", monkeypatch, capsys) == (0, "claude\ngpu-e2e\n")


def test_pillars_from_the_command_line(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """`--stdin` reads the paths; `--all` ignores the diff; a `--since` git cannot resolve runs everything."""
    code, out = run(["pillars", "--stdin"], "docs/a.md\nweb/x.js\n", monkeypatch, capsys)
    assert (code, out.split()) == (0, ["web", "web-browser", "docs"])
    _, out = run(["pillars", "--stdin", "--all"], "docs/a.md\n", monkeypatch, capsys)
    assert out.split() == list(gate.PILLARS)
    argv = ["pillars", "--since", "f" * 40, "--sha", "e" * 40, "--repo", str(ROOT)]
    _, out = run(argv, "", monkeypatch, capsys)
    assert out.split() == list(gate.PILLARS)


def test_changed_files_reads_the_git_diff(tmp_path: Path) -> None:
    """The `since..until` diff of a real repository becomes the path list."""
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "PATH": os.environ["PATH"],
    }

    def git(*args: str) -> str:
        command = ["git", "-C", str(tmp_path), *args]
        return subprocess.run(command, check=True, capture_output=True, text=True, env=env).stdout.strip()  # noqa: S603

    git("init", "-q")
    (tmp_path / "a.txt").write_text("1")
    git("add", ".")
    git("commit", "-qm", "one")
    base = git("rev-parse", "HEAD")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "x.js").write_text("2")
    git("add", ".")
    git("commit", "-qm", "two")
    assert gate.changed_files(base, "HEAD", str(tmp_path)) == ["web/x.js"]
    assert gate.changed_files("0" * 40, "HEAD", str(tmp_path)) is None


# --- description with skipped pillars ------------------------------------------------------------


def test_describe_with_skipped_counts_only_the_required() -> None:
    """Skipped is not missing: the green required pillars give `success` and the description says the rest."""
    skipped = tuple(p for p in gate.PILLARS if p not in ("web", "docs"))
    state, text = gate.describe({"web": 0, "docs": 0}, 90, LOG, skipped, "b" * 40)
    assert state == "success"
    assert text.startswith("2 green (web, docs); 11 skipped since bbbbbbb · 1min30s")
    assert len(text) <= gate.DESCRIPTION_LIMIT


def test_describe_with_skipped_still_fails_and_needs_proof() -> None:
    """A required pillar that failed or did not run is not covered by skipping the others."""
    assert gate.describe({"web": 1}, 1, LOG, ("python",), "b" * 40)[0] == "failure"
    state, text = gate.describe({"web": 0}, 1, LOG, ("python",), "b" * 40)
    assert state == "error"
    assert "no proof: contracts" in text


def test_describe_with_no_required_pillar_is_success() -> None:
    """A diff that touches no pillar (only `.design/`) is `success` and says nothing was required."""
    state, text = gate.describe({}, 0, LOG, gate.PILLARS, "b" * 40)
    assert state == "success"
    assert text.startswith("no pillar required; 13 skipped")


def test_describe_with_skipped_from_the_command_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--skipped` and `--since` reach the description."""
    skipped = ",".join(p for p in gate.PILLARS if p != "docs")
    argv = ["describe", "--log", LOG, "--skipped", skipped, "--since", "c" * 40]
    _, out = run(argv, "docs 0\n", monkeypatch, capsys)
    assert out.splitlines()[0] == "success"
    assert "12 skipped since ccccccc" in out


# --- proof of a tree ------------------------------------------------------------------------------

TREE = "c" * 40
PROVED = "d" * 40
BASE = "e" * 40
TODAY = "2026-12-22"


def proof(sha: str, at: str = f"{TODAY}T10:00:00Z", where: str = "host") -> dict[str, str]:
    """Where and when a pillar ran, and the commit whose gate took it."""
    return {"sha": sha, "at": at, "where": where}


def record(**changes: object) -> dict[str, object]:
    """The record of a tree whose pillars all ran today, on the commit that proved it."""
    pillars = {p: proof(PROVED) for p in gate.PILLARS}
    return {"tree": TREE, "sha": PROVED, "pillars": pillars} | changes


def pillars_with(**entries: dict[str, str] | None) -> dict[str, object]:
    """The pillars of `record()` with some entries replaced, or removed when None."""
    pillars = record()["pillars"]
    assert isinstance(pillars, dict)
    changed = {p.replace("_", "-"): entry for p, entry in entries.items()}
    return {p: entry for p, entry in (pillars | changed).items() if entry is not None}


def test_a_complete_record_of_the_tree_is_a_proof() -> None:
    """Nothing runs again, and the commit that proved it is the one whose status is checked."""
    assert gate.read_proof(record(), TREE, SHA, TODAY) == (PROVED, [], [PROVED])


def test_a_proof_names_every_commit_it_rests_on() -> None:
    """A run reduced by the diff rests on the commits where the waived pillars ran: each must still be green."""
    pillars = pillars_with(web=proof(BASE, "2026-12-01T10:00:00Z"))
    assert gate.read_proof(record(pillars=pillars), TREE, SHA, TODAY) == (PROVED, [], [PROVED, BASE])


@pytest.mark.parametrize("at", ["2026-12-21T23:59:59Z", "2026-12-23T00:00:01Z"])
def test_audit_of_another_day_runs_again_alone(at: str) -> None:
    """The deadlines of the exceptions count in UTC days: audit proves its tree only on the day it ran."""
    pillars = pillars_with(audit=proof(BASE, at))
    assert gate.read_proof(record(pillars=pillars), TREE, SHA, TODAY) == (PROVED, ["audit"], [PROVED])


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (record(tree="f" * 40), "another tree"),
        (record(sha=SHA), "this same commit"),
        (record(pillars=pillars_with(gpu_e2e=None)), "gpu-e2e"),
        (record(pillars=pillars_with(web=proof("short"))), "web"),
        (record(pillars=pillars_with(web=proof(PROVED, "yesterday"))), "web"),
        (record(pillars=pillars_with(web=proof(PROVED, where="somewhere"))), "web"),
        (record(pillars=pillars_with(web={"sha": PROVED, "at": f"{TODAY}T10:00:00Z"})), "web"),
        (record(pillars=pillars_with() | {"new-pillar": proof(PROVED)}), "new-pillar"),
        (record(sha=None), "unreadable"),
        ({}, "another tree"),
        ([], "unreadable"),
    ],
)
def test_a_record_that_does_not_prove_the_tree_is_refused(content: object, reason: str) -> None:
    """Another tree, the commit being gated, a missing or unknown pillar and a broken record prove nothing."""
    with pytest.raises(ValueError, match=reason):
        gate.read_proof(content, TREE, SHA, TODAY)


def test_proof_from_the_command_line(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """The commit that proved it, the pillars to run again and the commits to check, one line each; or the reason."""
    argv = ["proof", "--tree", TREE, "--sha", SHA, "--day", "2026-12-23"]
    assert run(argv, json.dumps(record()), monkeypatch, capsys) == (0, f"{PROVED}\naudit\n{PROVED}\n")
    argv[-1] = TODAY
    assert run(argv, json.dumps(record()), monkeypatch, capsys) == (0, f"{PROVED}\n\n{PROVED}\n")
    code, out = run(argv, "not json", monkeypatch, capsys)
    assert code == 1
    assert "unreadable" in out


CI_RUN = "https://github.com/holetz/eclume/actions/runs/51216437795"


def ran(*pillars: str, where: str = "host") -> list[tuple[str, str, str]]:
    """What the gate says of the pillars it took a proof of: name, start and where."""
    return [(p, f"{TODAY}T10:00:00Z", where) for p in pillars]


def test_a_full_run_records_every_pillar_on_its_commit() -> None:
    """Each pillar with the commit, the time and the place where it ran, and nothing inherited."""
    assert gate.new_record(TREE, PROVED, ran(*gate.PILLARS), {}) == record()


def test_a_record_says_which_pillars_ran_in_ci() -> None:
    """The address of the run is the proof to look at; the record of such a gate proves the tree like any other."""
    in_ci = [p for p in gate.PILLARS if p not in gate.GATE_ONLY]
    written = gate.new_record(TREE, PROVED, ran(*gate.GATE_ONLY) + ran(*in_ci, where=CI_RUN), {})
    assert written is not None
    where = {p: entry["where"] for p, entry in written["pillars"].items()}
    assert where == dict.fromkeys(in_ci, CI_RUN) | {"claude": "host", "gpu-e2e": "host"}
    assert gate.read_proof(written, TREE, SHA, TODAY) == (PROVED, [], [PROVED])


def test_a_reduced_run_takes_the_waived_pillars_from_its_base() -> None:
    """The waived pillars keep the commit where they really ran; the base's own web is replaced."""
    base = {p: proof(BASE, "2026-12-01T10:00:00Z") for p in gate.PILLARS}
    written = gate.new_record(TREE, PROVED, ran("web"), base)
    assert written is not None
    assert written["sha"] == PROVED
    assert {p: e["sha"] for p, e in written["pillars"].items()} == dict.fromkeys(gate.PILLARS, BASE) | {"web": PROVED}


def test_a_reduced_run_without_a_base_is_not_recorded() -> None:
    """Without the record of the base there is no way to say where the waived pillars ran."""
    assert gate.new_record(TREE, PROVED, ran("web"), {}) is None


def test_record_from_the_command_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """`--base` is the record file of the base tree; one of another tree, or missing, is no base."""
    base = tmp_path / f"{'f' * 40}.json"
    argv = ["record", "--tree", TREE, "--sha", PROVED, "--base", str(base)]
    started = f"web {TODAY}T10:00:00Z host\n"
    assert run(argv, started, monkeypatch, capsys) == (1, "")
    base.write_text(json.dumps(record(tree="9" * 40)), encoding="utf-8")
    assert run(argv, started, monkeypatch, capsys) == (1, "")
    base.write_text(json.dumps(record(tree="f" * 40)), encoding="utf-8")
    code, out = run(argv, started, monkeypatch, capsys)
    assert (code, json.loads(out)) == (0, record())


def test_describe_names_the_commit_whose_tree_was_already_proved() -> None:
    """Reused is neither skipped nor missing, and a failure of what ran again is still a failure."""
    state, text = gate.describe({}, 9, LOG, gate.PILLARS, reused_from=PROVED)
    assert (state, text.split(" · ")[0]) == ("success", "same tree as ddddddd: 13 pillars reused")
    others = tuple(p for p in gate.PILLARS if p != "audit")
    state, text = gate.describe({"audit": 0}, 9, LOG, others, reused_from=PROVED)
    assert (state, text.split(" · ")[0]) == ("success", "1 green (audit); 12 reused from ddddddd, same tree")
    assert gate.describe({"audit": 1}, 9, LOG, others, reused_from=PROVED)[0] == "failure"
    assert gate.describe({}, 9, LOG, others, reused_from=PROVED)[0] == "error"


def test_gate_sh_exposes_all_and_the_host_decides_the_diff() -> None:
    """`--all` goes from `gate.sh` to the host; the host decides the pillars by diff when it publishes."""
    sh = (ROOT / "deploy" / "gate.sh").read_text(encoding="utf-8")
    host = (ROOT / "deploy" / "gate-host.sh").read_text(encoding="utf-8")
    assert "args+=(--all)" in sh
    assert "--all) FORCE_ALL=1" in host
    assert "args+=(--host)" in sh
    assert "--host) HOST=1" in host
    assert "gate.py pillars --stdin" in host
    assert "--skipped" in host


# --- superseded SHA, CPU weight and pruning---------------------------------------------------------


def _host() -> str:
    return (ROOT / "deploy" / "gate-host.sh").read_text(encoding="utf-8")


def test_only_pre_push_abandons_a_superseded_sha() -> None:
    """The hook passes `--supersedable` to the gate; a manual request does not, and the host abandons only with the flag."""
    hook = (ROOT / ".githooks" / "pre-push").read_text(encoding="utf-8")
    sh = (ROOT / "deploy" / "gate.sh").read_text(encoding="utf-8")
    host = _host()
    assert 'gate.sh" --background --supersedable' in hook
    assert "args+=(--supersedable)" in sh
    assert "--supersedable) SUPERSEDABLE=1" in host
    # Only a tip ahead of the SHA supersedes it; without reading the tip, or with the push in flight, the gate runs.
    assert '"$SUPERSEDABLE" -eq 1' in host
    assert "== ahead" in host
    assert 'publish error "superseded by' in host
    # The check comes after the lock, so it applies to the SHA that waited its turn.
    assert host.index("flock -n 9") < host.index('"$SUPERSEDABLE" -eq 1')


def test_gates_and_pillars_run_in_parallel_without_sharing_state() -> None:
    """Concurrent gates hold distinct slots and projects; pillars run from their own tree copy."""
    host = _host()
    assert 'SLOTS="${ECLUME_GATE_SLOTS:-2}"' in host
    assert 'PROJECT="eclume-gate-$SLOT"' in host
    assert "cpu-shares-$SLOT.yml" in host
    assert "$((55633 + SLOT))" in host
    assert 'cp -a --no-preserve=timestamps "$SRC" "$tree"' in host
    assert '-v "$tree:/src"' in host
    assert "jobs -rp | wc -l) >= JOBS" in host
    # gpu-e2e never runs beside another gate's gpu-e2e: one GPU, one compose project.
    assert '8>"$GATE_DIR/.trava-gpu"' in host
    assert 'rm -rf "$SRC" "$SRC".p-*' in host


def test_playwright_workers_follow_the_gate_cpu_share() -> None:
    """The gate passes its CPU share and both Playwright suites use it as --workers."""
    assert '-e ECLUME_E2E_WORKERS="$CPUS"' in _host()
    pillars = (ROOT / "deploy" / "pillars.sh").read_text(encoding="utf-8")
    assert 'E2E_WORKERS=(--workers "$ECLUME_E2E_WORKERS")' in pillars
    assert 'run npm --prefix web run test:e2e -- "${E2E_WORKERS[@]}"' in pillars
    assert 'run npm --prefix desktop/ui-tests test -- "${E2E_WORKERS[@]}"' in pillars


def test_pytest_workers_follow_the_gate_cpu_share() -> None:
    """A gate container sees every host CPU, so the gate says how many processes the suite may use."""
    assert '-e ECLUME_PYTEST_WORKERS="$CPUS"' in _host()


def test_every_gate_container_carries_cpu_shares() -> None:
    """The pillars and the test services run with `--cpu-shares 256`, below production."""
    host = _host()
    assert "CPU_SHARES=256" in host
    assert '--cpu-shares "$CPU_SHARES"' in host
    assert "cpu_shares: %s" in host
    assert host.count("docker run") == 1  # the gate's only `docker run` is the one above
    assert '-f "$CPU_YML"' in host


def test_gate_prunes_logs_old_images_and_abandoned_trees() -> None:
    """Pruning deletes logs older than 30 days and build images of another Rust, never the current image."""
    host = _host()
    assert "-name '*.log' -mtime +30 -delete" in host
    assert 'grep -vF ":$RUST"' in host
    assert "eclume-(gate|desktop-build|desktop-build-windows|mobile-build)" in host
    assert "-name 'src-*' -mtime +1" in host


def _flags(script: str) -> list[str]:
    """The flags that reach the context check without side effects."""
    return ["--email", "a@example.test"] if script == "bootstrap-admin.sh" else ["--plan"]


@pytest.mark.parametrize("script", ["deploy.sh", "release-desktop.sh", "release-mobile.sh", "bootstrap-admin.sh"])
def test_host_scripts_have_no_default_docker_context(script: str) -> None:
    """(gate.sh has more tests.) The host comes from `--context`, `ECLUME_DOCKER_CONTEXT` or `git config eclume.gateContext`; without any the script refuses with exit 2 naming all three."""
    env = {k: v for k, v in os.environ.items() if k != "ECLUME_DOCKER_CONTEXT"}
    # The repository's own local config may set the key: shadow it (env config outranks it).
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="eclume.gateContext", GIT_CONFIG_VALUE_0="")
    r = subprocess.run(  # noqa: S603 — fixed script of the repository
        ["bash", str(ROOT / "deploy" / script), *_flags(script)],  # noqa: S607
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=30,
    )
    assert r.returncode == USAGE_ERROR
    assert "ECLUME_DOCKER_CONTEXT" in r.stderr
    assert "eclume.gateContext" in r.stderr


@pytest.mark.parametrize("script", ["deploy.sh", "release-desktop.sh", "release-mobile.sh", "bootstrap-admin.sh"])
def test_host_scripts_fall_back_to_git_config_context(script: str, tmp_path: Path) -> None:
    """With only `eclume.gateContext` set, the script gets past the context check (and names the context)."""
    cfg = tmp_path / "gitconfig"
    cfg.write_text("[eclume]\n\tgateContext = fromconfig\n", encoding="utf-8")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "docker"  # the host gate container has no docker: stop at the first call
    fake.write_text('#!/bin/sh\necho "fake docker: $*" >&2\nexit 1\n', encoding="utf-8")
    fake.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "ECLUME_DOCKER_CONTEXT"}
    env.update(PATH=f"{bindir}:{env['PATH']}", GIT_CONFIG_GLOBAL=str(cfg), GIT_CONFIG_SYSTEM=os.devnull)
    # Env config outranks the repository's own local config, which may set the key to another host.
    env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="eclume.gateContext", GIT_CONFIG_VALUE_0="fromconfig")
    r = subprocess.run(  # noqa: S603 — fixed script of the repository
        ["bash", str(ROOT / "deploy" / script), *_flags(script)],  # noqa: S607
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=30,
    )
    assert "Missing the host" not in r.stderr
    assert "fromconfig" in r.stderr


def _gate_sandbox(tmp_path: Path, *, config: str | None) -> tuple[Path, dict[str, str]]:
    """A throwaway git repo carrying a copy of gate.sh, with a fake `docker` on the PATH."""
    repo = tmp_path / "repo"
    (repo / "deploy").mkdir(parents=True)
    shutil.copy(ROOT / "deploy" / "gate.sh", repo / "deploy" / "gate.sh")
    shutil.copy(ROOT / "deploy" / "gate.py", repo / "deploy" / "gate.py")
    shutil.copy(ROOT / "deploy" / "context-lib.sh", repo / "deploy" / "context-lib.sh")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "docker"
    fake.write_text('#!/bin/sh\necho "ssh://user@host-$3"\n', encoding="utf-8")
    fake.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "ECLUME_DOCKER_CONTEXT"}
    env.update(
        PATH=f"{bindir}:{env['PATH']}",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.test",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.test",
    )
    for cmd in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(["git", "-C", str(repo), *cmd], check=True, env=env)  # noqa: S603, S607
    if config:
        subprocess.run(["git", "-C", str(repo), "config", "eclume.gateContext", config], check=True, env=env)  # noqa: S603, S607
    return repo, env


def _gate_plan(repo: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 — copy of the repository's script
        ["bash", str(repo / "deploy" / "gate.sh"), "--plan", *args],  # noqa: S607
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=30,
    )


def test_gate_context_falls_back_to_git_config(tmp_path: Path) -> None:
    """Without flag or env, `eclume.gateContext` supplies the context."""
    repo, env = _gate_sandbox(tmp_path, config="fromconfig")
    r = _gate_plan(repo, env)
    assert r.returncode == 0, r.stderr
    assert "(context fromconfig)" in r.stderr


def test_gate_context_precedence_is_flag_then_env_then_git_config(tmp_path: Path) -> None:
    """`--context` beats the environment, which beats the git config."""
    repo, env = _gate_sandbox(tmp_path, config="fromconfig")
    env["ECLUME_DOCKER_CONTEXT"] = "fromenv"
    assert "(context fromenv)" in _gate_plan(repo, env).stderr
    assert "(context fromflag)" in _gate_plan(repo, env, "--context", "fromflag").stderr


def test_gate_without_any_context_names_all_three_sources(tmp_path: Path) -> None:
    """With nothing configured, exit 2 naming the flag, the variable and the git config key."""
    repo, env = _gate_sandbox(tmp_path, config=None)
    r = _gate_plan(repo, env)
    assert r.returncode == USAGE_ERROR
    assert "--context" in r.stderr
    assert "ECLUME_DOCKER_CONTEXT" in r.stderr
    assert "eclume.gateContext" in r.stderr


def test_pre_push_without_context_is_loud_and_never_blocks(tmp_path: Path) -> None:
    """No context resolves: the hook prints the `git config eclume.gateContext <name>` fix and exits 0."""
    repo, env = _gate_sandbox(tmp_path, config=None)
    r = subprocess.run(  # noqa: S603 — the repository's hook
        ["bash", str(ROOT / ".githooks" / "pre-push")],  # noqa: S607
        capture_output=True,
        text=True,
        env=env,
        cwd=repo,
        input="",
        check=False,
        timeout=30,
    )
    assert r.returncode == 0
    assert "git config eclume.gateContext <name>" in r.stderr
    assert "NOT fired" in r.stderr
