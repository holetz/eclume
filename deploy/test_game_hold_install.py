# ruff: noqa: INP001, S101, S603, S607, D101, D102, D103  # loose tests of the deploy scripts; runs real bash and git
"""`deploy.sh` run to the end, for what it does with the host's game watcher.

The host is a folder: `ssh` runs each command here, with `docker`, `crontab`, `systemctl` and `loginctl`
swapped for stubs. It asserts the files on that host, the calls to systemd and the exit code.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

DEPLOY = Path(__file__).parent
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(
    BASH is None or sys.platform == "win32",
    reason="deploy.sh needs POSIX bash; the windows pillar does not exercise it (explicit warning, not silence)",
)

SCRIPTS = (
    *("deploy.sh", "deploy_lib.py", "gpu-lib.sh", "context-lib.sh", "gate.py"),
    *("backup.sh", "restore-backup.sh", "staging.sh", "watchdog.sh"),
)
WATCHER = ("game-hold.py", "eclume-game-hold.service")
UNIT = "eclume-game-hold.service"
COMPOSE = {
    "services": {
        "redis": {"image": "valkey"},
        "server": {"image": "eclume-server:prod", "build": {"context": "."}},
        "worker-gpu": {"image": "eclume-worker-gpu:prod", "build": {"context": "."}},
    }
}
KEYS = (
    *("ECLUME_RUNTIME_PG_PASSWORD", "ECLUME_MINIO_SERVER_PASSWORD", "ECLUME_MINIO_GPU_PASSWORD"),
    *("ECLUME_REDIS_SERVER_PASSWORD", "ECLUME_REDIS_GPU_PASSWORD"),
)
STUBS = {
    # The host: each remote command runs here, with the home of the case.
    "ssh": 'HOME="$STUB_DIR/home" exec bash -c "${*: -1}"',
    "docker": """
echo "docker $*" >> "$STUB_DIR/calls"
case "$1 $2" in
  "context inspect") echo "ssh://test@host" ;;
  "compose version") echo "2.30.0" ;;
  "ps -q") echo cid ;;
  "exec cid")
    case "$*" in
      *psql*) echo 001_base ;;
      *"exists eclume:gpu:hold"*) if [[ -e "$STUB_DIR/held" ]]; then echo 1; else echo 0; fi ;;
      *) echo 0 ;;
    esac ;;
  *) if [[ "$*" == *"config --format json"* ]]; then cat "$STUB_DIR/compose.json"; fi ;;
esac
exit 0""",
    "gh": "exit 0",
    "crontab": 'if [[ "$1" == -l ]]; then exit 1; fi; cat > /dev/null',
    "df": "echo 42",
    "systemctl": 'echo "systemctl $*" >> "$STUB_DIR/calls"; [[ ! -e "$STUB_DIR/no-user-systemd" ]]',
    "loginctl": 'cat "$STUB_DIR/linger"',
    "curl": """
if [[ "$1" == -V ]]; then exit 0; fi
printf '{"commit":"%s","ca_sha256":"%s"}' "$(cat "$STUB_DIR/sha")" "$(cat "$STUB_DIR/fingerprint")\"""",
}


@dataclass
class Case:
    repo: Path
    stubs: Path
    data: Path
    env: dict[str, str]
    before: str

    def deploy(self, *args: str, sha: str | None = None) -> subprocess.CompletedProcess[str]:
        (self.stubs / "sha").write_text(sha or git(self.repo, "rev-parse", "HEAD"), encoding="utf-8")
        (self.stubs / "calls").unlink(missing_ok=True)
        options = ("--context", "test", "--skip-gate", "test", *args)
        return subprocess.run(
            [str(BASH), "deploy/deploy.sh", *options],
            cwd=self.repo,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    def rollback(self) -> subprocess.CompletedProcess[str]:
        return self.deploy("--rollback", self.before, sha=self.before)

    def calls(self, of: str) -> list[str]:
        lines = (self.stubs / "calls").read_text(encoding="utf-8").splitlines()
        return [line.removeprefix(f"{of} ") for line in lines if line.startswith(f"{of} ")]

    @property
    def unit(self) -> Path:
        return self.stubs / "home/.config/systemd/user" / UNIT

    @property
    def script(self) -> Path:
        return self.data / "bin/game-hold.py"


def git(repo: Path, *args: str) -> str:
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args]
    return subprocess.run(cmd, cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def case(tmp_path: Path) -> Case:
    """A first commit from before the watcher, already deployed, and the current one, with it, on origin/main."""
    repo, stubs, data = tmp_path / "repo", tmp_path / "stubs", tmp_path / "srv"
    migrations = repo / "server/src/eclume_server/db/migrations"
    for folder in (repo / "deploy", migrations, stubs / "home", data / "downloads"):
        folder.mkdir(parents=True)
    for name in SCRIPTS:
        shutil.copy(DEPLOY / name, repo / "deploy" / name)
    (repo / "deploy/docker-compose.prod.yml").write_text("services: {}\n", encoding="utf-8")
    (repo / ".gitignore").write_text("deploy/.env.prod\ndeploy/.deploy.lock\n__pycache__\n", encoding="utf-8")
    (migrations / "001_base.sql").write_text("select 1;\n", encoding="utf-8")
    env = [f"ECLUME_DATA_DIR={data}", "ECLUME_PUBLIC_URL=https://example.test", "ECLUME_CLAUDE_CLI=1"]
    env += [f"{key}=x" for key in KEYS]
    (repo / "deploy/.env.prod").write_text("\n".join(env) + "\n", encoding="utf-8")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "before the watcher")
    before = git(repo, "rev-parse", "HEAD")
    for name in WATCHER:
        shutil.copy(DEPLOY / name, repo / "deploy" / name)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "with the watcher")
    git(tmp_path, "clone", "-q", "--bare", str(repo), "origin.git")
    git(repo, "remote", "add", "origin", str(tmp_path / "origin.git"))

    (data / "deploys.log").write_text(f"2026-12-01T12:00:00Z\t{before}\t-\t-\t-\t-\n", encoding="utf-8")
    root = data / "downloads/eclume-root.crt"
    new_root = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=test", "-days", "2"]
    subprocess.run([*new_root, "-keyout", str(stubs / "key"), "-out", str(root)], check=True, capture_output=True)
    der = subprocess.run(["openssl", "x509", "-in", str(root), "-outform", "DER"], check=True, capture_output=True)
    digest = subprocess.run(["openssl", "dgst", "-sha256", "-r"], input=der.stdout, check=True, capture_output=True)
    (stubs / "fingerprint").write_bytes(digest.stdout.split()[0])
    (stubs / "compose.json").write_text(json.dumps(COMPOSE), encoding="utf-8")
    (stubs / "linger").write_text("yes\n", encoding="utf-8")
    for name, body in STUBS.items():
        (stubs / name).write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
        (stubs / name).chmod(0o755)
    environment = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": str(tmp_path), "STUB_DIR": str(stubs)}
    return Case(repo=repo, stubs=stubs, data=data, env=environment, before=before)


def test_the_deploy_installs_and_restarts_the_watcher_once_redis_knows_its_user(case: Case) -> None:
    result = case.deploy("--no-build")
    assert result.returncode == 0, result.stderr
    assert case.script.read_bytes() == (DEPLOY / "game-hold.py").read_bytes()
    assert case.script.stat().st_mode & 0o111
    assert f"ExecStart=/usr/bin/env python3 {case.data}/bin/game-hold.py watch" in case.unit.read_text()
    assert case.calls("systemctl") == [
        "--user daemon-reload",
        f"--user enable {UNIT}",
        f"--user restart {UNIT}",
    ]
    # The password was not there: the deploy made one, and the host keeps it with the others.
    [password] = [line for line in case.repo.joinpath("deploy/.env.prod").read_text().splitlines() if "HOLD" in line]
    assert len(password.removeprefix("ECLUME_REDIS_HOLD_PASSWORD=")) == len("x" * 48)
    assert password in (case.data / "secrets/env.prod").read_text()
    lines = (case.stubs / "calls").read_text().splitlines()
    redis_up = next(n for n, line in enumerate(lines) if " up " in line and line.endswith("postgres redis minio"))
    assert redis_up < next(n for n, line in enumerate(lines) if line.startswith("systemctl"))
    assert "lingering" not in result.stderr


def test_a_rollback_to_a_tree_without_the_watcher_removes_it(case: Case) -> None:
    assert case.deploy("--no-build").returncode == 0
    result = case.rollback()
    assert result.returncode == 0, result.stderr
    assert not case.script.exists()
    assert not case.unit.exists()
    assert case.calls("systemctl") == [f"--user disable --now {UNIT}", "--user daemon-reload"]
    # Nothing to remove the second time.
    assert case.rollback().returncode == 0
    assert case.calls("systemctl") == []


def test_a_host_without_a_gpu_has_no_watcher(case: Case) -> None:
    assert case.deploy("--no-build").returncode == 0
    (case.repo / "deploy/docker-compose.cpu.yml").write_text("services: {}\n", encoding="utf-8")
    git(case.repo, "add", "-A")
    git(case.repo, "commit", "-q", "-m", "cpu")
    git(case.repo, "push", "-q", "origin", "main")
    assert case.deploy("--no-build", "--no-gpu").returncode == 0
    assert not case.unit.exists()


@pytest.mark.parametrize(
    ("trouble", "warning"),
    [("no-user-systemd", "the game watcher was not installed"), ("linger", "lingering is off")],
)
def test_a_host_that_cannot_run_it_gets_a_warning_and_its_deploy(case: Case, trouble: str, warning: str) -> None:
    (case.stubs / trouble).write_text("no\n", encoding="utf-8")
    result = case.deploy("--no-build")
    assert result.returncode == 0, result.stderr
    assert "Deploy finished" in result.stderr
    assert warning in result.stderr


def test_the_plan_says_that_a_game_holds_the_gpu_and_does_not_call_it_busy(case: Case) -> None:
    assert "lent to a game" not in case.deploy("--plan").stderr
    (case.stubs / "held").touch()
    result = case.deploy("--plan")
    assert result.returncode == 0, result.stderr
    assert "GPU: free, lent to a game" in result.stderr
    assert not case.unit.exists()
    # The deploy does not wait for the game.
    assert "waiting" not in case.deploy("--no-build").stderr
