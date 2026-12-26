# ruff: noqa: INP001, S101, S603, PLR2004, D101, D102, PLR0913  # loose tests of the deploy scripts; runs real bash and git
"""`deploy.sh --rollback` run for real, with `docker`, `ssh` and `gh` swapped for stubs on PATH.

`deploy_lib.py rollback` already has a unit test; here it is the shell that calls it (flag, gate
bypass, plan and refusal) that runs, in a throwaway repository. It asserts exit codes and stable
markers of the output, never the text of the script's commands.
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

IMAGES = ("server", "web", "worker-gpu")
# The `compose config --format json` of a compose before #151, at the minimum the topology reads.
COMPOSE = {
    "services": {
        "caddy": {"image": "caddy:2"},
        "postgres": {"image": "pgvector/pgvector:pg16"},
        "redis": {"image": "redis:7-alpine"},
        "server": {"image": "eclume-server:prod", "build": {"context": "."}},
        "web": {"image": "eclume-web:prod", "build": {"context": "."}},
        "worker-gpu": {"image": "eclume-worker-gpu:prod", "build": {"context": "."}},
    }
}
ENV_PROD = "\n".join(
    [
        "ECLUME_DATA_DIR=/srv/eclume",
        "ECLUME_PUBLIC_URL=https://example.test",
        "ECLUME_CLAUDE_CLI=1",
        *(
            f"{key}=x"
            for key in (
                "ECLUME_RUNTIME_PG_PASSWORD",
                "ECLUME_MINIO_SERVER_PASSWORD",
                "ECLUME_MINIO_GPU_PASSWORD",
                "ECLUME_REDIS_SERVER_PASSWORD",
                "ECLUME_REDIS_GPU_PASSWORD",
            )
        ),
    ]
)

DOCKER = """#!/usr/bin/env bash
echo "$*" >> "$STUB_DIR/docker.calls"
case "$1 $2" in
  "context inspect") echo "ssh://test@host" ;;
  "compose version") echo "2.30.0" ;;
  "image inspect") grep -qxF "${3#eclume-}" "$STUB_DIR/images" || exit 1 ;;
  "ps -q") echo cid ;;
  "ps -aq") [[ ! -e "$STUB_DIR/ps.fails" ]] || exit 1; sed 's/.*/cid/' "$STUB_DIR/redis.containers" ;;
  "inspect --format") [[ ! -e "$STUB_DIR/inspect.fails" ]] || exit 1; cat "$STUB_DIR/redis.containers" ;;
  "exec cid")
    if [[ "$*" == *psql* ]]; then cat "$STUB_DIR/database"; else echo 0; fi ;;
  *) [[ "$*" == *"config --format json"* ]] && cat "$STUB_DIR/compose.json" ;;
esac
exit 0
"""
SSH = """#!/usr/bin/env bash
cmd="${*: -1}"
case "$cmd" in
  "cat '"*deploys.log*) cat "$STUB_DIR/deploys.log" ;;
  "test -s"*) exit 1 ;;
  "df "*) echo 42 ;;
esac
exit 0
"""
GH = """#!/usr/bin/env bash
echo "gh $*" >> "$STUB_DIR/gh.calls"
exit 1
"""

# The pt-BR CLI of deploy/versao.py, before the English rename: answers only the old spelling.
OLD_VERSION = """import sys
sys.exit(print("0.1.0") if sys.argv[1] == "--raiz" and sys.argv[3:] == ["atual", "produto"] else 2)
"""


@dataclass
class Case:
    repo: Path
    stubs: Path
    kept: str
    env: dict[str, str]

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(BASH), "deploy/deploy.sh", "--context", "test", *args],
            cwd=self.repo,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    def docker(self) -> list[str]:
        calls_file = self.stubs / "docker.calls"
        return calls_file.read_text(encoding="utf-8").splitlines() if calls_file.exists() else []

    def redis_containers(self, *containers: str) -> None:
        """The redis containers of the host, each as `<state> <image>`."""
        (self.stubs / "redis.containers").write_text("".join(f"{c}\n" for c in containers), encoding="utf-8")

    def wrote(self) -> bool:
        """Some docker call that builds or starts (`build`, `compose ... up`)."""
        return any(
            c.split()[:1] == ["build"] or " build" in c or c.endswith((" up", " up -d")) or " up " in c
            for c in self.docker()
        )

    def gate_queried(self) -> bool:
        return (self.stubs / "gh.calls").exists()


def _git(repo: Path, *args: str) -> str:
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args]
    return subprocess.run(cmd, cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


BEFORE_VALKEY = "redis"


def _redis_image(valkey: str) -> str:
    return "redis:7-alpine" if valkey == BEFORE_VALKEY else f"valkey/valkey:{valkey}-alpine@sha256:0"


def _compose_text(valkey: str) -> str:
    """The lines of the production compose that the rollback reach reads."""
    lines = [f"  image: eclume-{name}:prod" for name in IMAGES]
    lines.append(f"  image: {_redis_image(valkey)}")
    return "services:\n" + "\n".join(lines) + "\n"


def _case(
    tmp_path: Path,
    *,
    database: str,
    kept_images: bool,
    deploys: int = 2,
    old_version: bool = False,
    valkey: tuple[str, str] = ("9.2", "9.2"),
) -> Case:
    repo = tmp_path / "repo"
    stubs = tmp_path / "stubs"
    migrations = repo / "server/src/eclume_server/db/migrations"
    (repo / "deploy").mkdir(parents=True)
    migrations.mkdir(parents=True)
    stubs.mkdir()
    for name in ("deploy.sh", "deploy_lib.py", "gpu-lib.sh", "context-lib.sh"):
        shutil.copy(DEPLOY / name, repo / "deploy" / name)
    compose = repo / "deploy/docker-compose.prod.yml"
    compose.write_text(_compose_text(valkey[0]), encoding="utf-8")
    (repo / "deploy/.env.prod").write_text(ENV_PROD + "\n", encoding="utf-8")
    (migrations / "001_base.sql").write_text("select 1;\n", encoding="utf-8")
    if old_version:
        # A tree from before the English rename: deploy/versao.py speaks pt-BR.
        (repo / "deploy/versao.py").write_text(OLD_VERSION, encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A", "-f")
    _git(repo, "commit", "-q", "-m", "kept")
    kept = _git(repo, "rev-parse", "HEAD")
    (migrations / "002_new.sql").write_text("select 2;\n", encoding="utf-8")
    compose.write_text(_compose_text(valkey[1]), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "current")
    current = _git(repo, "rev-parse", "HEAD")

    # The log: the kept one, (deploys - 2) intermediate deploys and the current one last.
    intermediates = ["c" * 40] * (deploys - 2)
    shas = [kept, *intermediates, current]
    lines = [f"2026-10-0{i + 1}T12:00:00Z\t{sha}\t-\t-\t-\t-" for i, sha in enumerate(shas)]
    (stubs / "deploys.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (stubs / "database").write_text(database, encoding="utf-8")
    (stubs / "compose.json").write_text(json.dumps(COMPOSE), encoding="utf-8")
    (stubs / "images").write_text("".join(f"{i}:{kept}\n" for i in IMAGES) if kept_images else "", encoding="utf-8")
    for name, body in (("docker", DOCKER), ("ssh", SSH), ("gh", GH)):
        (stubs / name).write_text(body, encoding="utf-8")
        (stubs / name).chmod(0o755)
    env = {
        "PATH": f"{stubs}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "STUB_DIR": str(stubs),
    }
    case = Case(repo=repo, stubs=stubs, kept=kept, env=env)
    # The container of a deploy that finished runs what the log calls production.
    case.redis_containers(f"running {_redis_image(valkey[1])}")
    return case


def test_plan_rollback_one_step_back_neither_queries_the_gate_nor_writes(tmp_path: Path) -> None:
    """Happy path: exits 0, prints the rollback plan and neither builds nor starts anything."""
    case = _case(tmp_path, database="001_base\n002_new\n", kept_images=True)
    result = case.run("--plan", "--rollback", case.kept)
    assert result.returncode == 0, result.stderr
    assert "Rollback:" in result.stderr
    assert "one step back" in result.stderr
    assert "--rollback refused" not in result.stderr
    assert "the kept image" not in result.stderr
    assert "gate: not applicable" in result.stderr
    assert "Build: nothing" in result.stderr
    assert not case.gate_queried()
    assert case.docker(), "the docker stubs were not called"
    assert not case.wrote()


def test_rollback_two_steps_with_an_unknown_migration_refuses(tmp_path: Path) -> None:
    """The database has 002, which the target does not know, and the target is two deploys back: exits 2."""
    case = _case(tmp_path, database="001_base\n002_new\n", kept_images=True, deploys=3)
    result = case.run("--rollback", case.kept)
    assert result.returncode == 2, result.stderr
    assert "--rollback refused" in result.stderr
    assert "more than one step back" in result.stderr
    assert not case.gate_queried()
    assert not case.wrote()


def test_rollback_without_the_kept_image_refuses(tmp_path: Path) -> None:
    """Without the `eclume-<image>:<sha>` trio on the host, the rollback exits 2 before writing."""
    case = _case(tmp_path, database="001_base\n", kept_images=False)
    result = case.run("--rollback", case.kept)
    assert result.returncode == 2, result.stderr
    assert "the kept image" in result.stderr
    assert not case.wrote()


def test_plan_rollback_to_a_tree_before_the_rename_reads_its_versao_py(tmp_path: Path) -> None:
    """The target's tree only has `deploy/versao.py`: the plan still shows its product version."""
    case = _case(tmp_path, database="001_base\n002_new\n", kept_images=True, old_version=True)
    result = case.run("--plan", "--rollback", case.kept)
    assert result.returncode == 0, result.stderr
    assert "Product version: 0.1.0 (rollback: no tag)" in result.stderr


NONE_REACHABLE = "no kept version is within reach"


def _reach(case: Case, *args: str) -> str:
    result = case.run("--plan", *args)
    assert result.returncode == 0, result.stderr
    assert not case.wrote()
    return result.stderr


def test_plan_lists_the_kept_version_a_rollback_reaches(tmp_path: Path) -> None:
    """The kept trio is on the host and one step back: reachable, and the production one is reported as missing."""
    case = _case(tmp_path, database="001_base\n002_new\n", kept_images=True)
    plan = _reach(case)
    assert f"{case.kept}: reachable\n" in plan
    assert NONE_REACHABLE not in plan
    # The stub only has the images of the previous one: the one in production is reported.
    assert "(in production): missing eclume-server eclume-web eclume-worker-gpu" in plan
    assert "after the next deploy there is no --rollback to it" in plan


def test_plan_warns_when_no_kept_version_can_be_reached(tmp_path: Path) -> None:
    """Without the kept images the plan warns that there is no way back, and still exits 0."""
    case = _case(tmp_path, database="001_base\n002_new\n", kept_images=False)
    plan = _reach(case)
    assert f"{case.kept}: not reachable: missing eclume-server" in plan
    assert NONE_REACHABLE in plan


def test_plan_does_not_count_a_version_whose_migrations_refuse_the_rollback(tmp_path: Path) -> None:
    """Images on the host are not enough: the migrations decide as in the --rollback itself."""
    case = _case(tmp_path, database="001_base\n002_new\n", kept_images=True, deploys=3)
    plan = _reach(case)
    assert f"{case.kept}: not reachable: more than one step back" in plan
    assert NONE_REACHABLE in plan


def test_plan_says_a_version_with_an_older_valkey_needs_its_data_set_aside(tmp_path: Path) -> None:
    """A kept compose with an older Valkey than production's is marked."""
    case = _case(tmp_path, database="001_base\n", kept_images=True, valkey=("9.1", "9.2"))
    plan = _reach(case)
    assert f"{case.kept}: reachable, after setting the Valkey data aside" in plan
    assert "older Valkey than 9.2" in plan


@pytest.mark.parametrize(
    ("production", "note"),
    [("9.1", ", after setting the Valkey data aside (it runs an older Valkey than 9.2"), ("9.2", "\n")],
)
def test_plan_marks_the_version_in_production_when_the_target_runs_a_newer_valkey(
    tmp_path: Path, production: str, note: str
) -> None:
    """The deploy that upgrades Valkey says that going back to what runs today needs its data set aside."""
    case = _case(tmp_path, database="001_base\n", kept_images=True, valkey=(production, production))
    running = _git(case.repo, "rev-parse", "HEAD")
    with (case.stubs / "images").open("a", encoding="utf-8") as images:
        images.write("".join(f"{i}:{running}\n" for i in IMAGES))
    (case.repo / "deploy/docker-compose.prod.yml").write_text(_compose_text("9.2"), encoding="utf-8")
    _git(case.repo, "commit", "-q", "--allow-empty", "-am", "target")
    plan = _reach(case)
    assert f"{running} (in production): images kept{note}" in plan


NOT_CHECKED = "Valkey not checked against"
SET_ASIDE = "after setting the Valkey data aside"
# A commit deployed from another clone: `deploys.log` has it and this checkout does not.
ELSEWHERE = "d" * 40


def _put_in_production(case: Case, sha: str) -> None:
    """Make `sha` the last deploy of the log, in place of the current one."""
    log = case.stubs / "deploys.log"
    *before, _last = log.read_text(encoding="utf-8").splitlines()
    log.write_text("\n".join([*before, f"2026-10-09T12:00:00Z\t{sha}\t-\t-\t-\t-"]) + "\n", encoding="utf-8")


def _commit_without_compose(repo: Path) -> str:
    _git(repo, "rm", "-q", "deploy/docker-compose.prod.yml")
    _git(repo, "commit", "-q", "-m", "no compose")
    sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "revert", "--no-edit", "HEAD")
    return sha


@pytest.mark.parametrize("missing", ["commit", "compose"])
def test_plan_says_valkey_was_not_checked_against_a_production_it_cannot_read(tmp_path: Path, missing: str) -> None:
    """The rollback target is on 9.1 and production, on 9.2, is not in this checkout: not plainly reachable."""
    case = _case(tmp_path, database="001_base\n", kept_images=True, valkey=("9.1", "9.2"))
    # A container that shows no newer Valkey leaves the unread production as the only doubt.
    case.redis_containers(f"running {_redis_image('9.1')}")
    production = ELSEWHERE if missing == "commit" else _commit_without_compose(case.repo)
    _put_in_production(case, production)
    plan = _reach(case, "--rollback", case.kept)
    assert f"{case.kept}: reachable, {NOT_CHECKED} {production}: " in plan
    assert "git fetch origin <commit>" in plan
    assert SET_ASIDE not in plan
    assert NONE_REACHABLE not in plan


def test_plan_keeps_the_mark_alone_when_the_target_already_shows_a_newer_valkey(tmp_path: Path) -> None:
    """Production cannot be read, but the target's 9.2 is enough to mark the 9.1 version."""
    case = _case(tmp_path, database="001_base\n", kept_images=True, valkey=("9.1", "9.2"))
    _put_in_production(case, ELSEWHERE)
    plan = _reach(case)
    assert f"{case.kept}: reachable, {SET_ASIDE} (it runs an older Valkey than 9.2" in plan
    assert NOT_CHECKED not in plan


def test_plan_says_valkey_was_not_checked_against_a_target_it_cannot_read(tmp_path: Path) -> None:
    """The unread one is the target: the version in production says it too."""
    case = _case(tmp_path, database="001_base\n", kept_images=True)
    running = _git(case.repo, "rev-parse", "HEAD")
    with (case.stubs / "images").open("a", encoding="utf-8") as images:
        images.write("".join(f"{i}:{running}\n" for i in IMAGES))
    plan = _reach(case, "--rollback", ELSEWHERE)
    assert f"{case.kept}: reachable, {NOT_CHECKED} {ELSEWHERE}: " in plan
    assert f"{running} (in production): images kept, {NOT_CHECKED} {ELSEWHERE}: " in plan


@pytest.mark.parametrize(("target", "named"), [("e" * 40, f"{ELSEWHERE} and {'e' * 40}"), (ELSEWHERE, ELSEWHERE)])
def test_plan_names_each_commit_it_could_not_read_once(tmp_path: Path, target: str, named: str) -> None:
    """Production and target are both unread, as two commits and as the same one."""
    case = _case(tmp_path, database="001_base\n", kept_images=True)
    _put_in_production(case, ELSEWHERE)
    plan = _reach(case, "--rollback", target)
    assert f"{case.kept}: reachable, {NOT_CHECKED} {named}: " in plan


@pytest.mark.parametrize(
    ("production", "note"),
    [("9.2", f", {SET_ASIDE} (it runs an older Valkey than 9.2"), (BEFORE_VALKEY, "\n")],
)
def test_plan_reads_a_compose_from_before_valkey_as_the_oldest(tmp_path: Path, production: str, note: str) -> None:
    """A compose that was read and has no Valkey is not an unread one."""
    case = _case(tmp_path, database="001_base\n", kept_images=True, valkey=(BEFORE_VALKEY, production))
    plan = _reach(case, "--rollback", case.kept)
    assert f"{case.kept}: reachable{note}" in plan
    assert NOT_CHECKED not in plan


def test_plan_of_a_first_deploy_has_no_valkey_to_check(tmp_path: Path) -> None:
    """Without a deploys.log there is no production commit, and nothing is reported as unread."""
    case = _case(tmp_path, database="", kept_images=False)
    (case.stubs / "deploys.log").write_text("", encoding="utf-8")
    plan = _reach(case)
    assert "In production: no record" in plan
    assert NOT_CHECKED not in plan


NOT_CHECKED_CONTAINER = f"{NOT_CHECKED} the redis container on the host: "


def _production_on_9_1(tmp_path: Path) -> tuple[Case, str]:
    """The log names a 9.1 version as production, with its images kept; a deploy of 9.2 leaves no line there."""
    case = _case(tmp_path, database="001_base\n", kept_images=True, valkey=("9.1", "9.1"))
    running = _git(case.repo, "rev-parse", "HEAD")
    with (case.stubs / "images").open("a", encoding="utf-8") as images:
        images.write("".join(f"{i}:{running}\n" for i in IMAGES))
    return case, running


@pytest.mark.parametrize(
    "containers",
    [
        ("running 9.2",),
        ("exited 9.2",),
        ("exited 9.1", "running 9.2"),
        ("running 9.2", "exited 9.1"),
    ],
)
def test_plan_marks_the_older_versions_after_a_deploy_that_stopped_halfway(
    tmp_path: Path, containers: tuple[str, ...]
) -> None:
    """The log still says 9.1, and the container of the unfinished deploy ran 9.2 over the data."""
    case, running = _production_on_9_1(tmp_path)
    case.redis_containers(*(f"{state} {_redis_image(v)}" for state, v in (c.split() for c in containers)))
    plan = _reach(case, "--rollback", case.kept)
    assert f"{case.kept}: reachable, {SET_ASIDE} (it runs an older Valkey than 9.2" in plan
    assert f"{running} (in production): images kept, {SET_ASIDE} (it runs an older Valkey than 9.2" in plan
    assert NOT_CHECKED not in plan


@pytest.mark.parametrize("valkey", ["9.1", BEFORE_VALKEY])
def test_plan_has_no_text_when_the_container_ran_nothing_newer(tmp_path: Path, valkey: str) -> None:
    """A container on production's Valkey, or on a Redis from before it, marks nothing."""
    case, running = _production_on_9_1(tmp_path)
    # The 9.2 one was created and never started: it wrote nothing.
    case.redis_containers(f"exited {_redis_image(valkey)}", f"created {_redis_image('9.2')}")
    plan = _reach(case, "--rollback", case.kept)
    assert f"{case.kept}: reachable\n" in plan
    assert f"{running} (in production): images kept\n" in plan


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        ("ps", "docker did not list it"),
        ("inspect", "docker did not inspect it"),
        ("none", "there is none"),
        ("created", "it never started"),
        ("image", "its image is sha256:abc"),
    ],
)
def test_plan_says_why_it_could_not_read_the_container(tmp_path: Path, failure: str, reason: str) -> None:
    """Without the container's Valkey the plan still exits 0, and each version says that it was not checked."""
    case, running = _production_on_9_1(tmp_path)
    if failure in {"ps", "inspect"}:
        (case.stubs / f"{failure}.fails").touch()
    elif failure == "none":
        case.redis_containers()
    else:
        case.redis_containers(f"created {_redis_image('9.2')}" if failure == "created" else "running sha256:abc")
    plan = _reach(case, "--rollback", case.kept)
    assert f"{case.kept}: reachable, {NOT_CHECKED_CONTAINER}{reason}\n" in plan
    assert f"{running} (in production): images kept, {NOT_CHECKED_CONTAINER}{reason}\n" in plan
    assert SET_ASIDE not in plan


def test_plan_says_both_the_commit_and_the_container_it_could_not_read(tmp_path: Path) -> None:
    """Fetching the commit clears one of them only, so each has its own text."""
    case = _case(tmp_path, database="001_base\n", kept_images=True)
    _put_in_production(case, ELSEWHERE)
    case.redis_containers()
    plan = _reach(case)
    line = next(text for text in plan.splitlines() if f"{case.kept}: reachable" in text)
    assert f", {NOT_CHECKED} {ELSEWHERE}: " in line
    assert f", {NOT_CHECKED_CONTAINER}there is none" in line


def test_plan_keeps_the_mark_when_it_could_not_read_the_container(tmp_path: Path) -> None:
    """Production's 9.2 is enough to mark the 9.1 version."""
    case = _case(tmp_path, database="001_base\n", kept_images=True, valkey=("9.1", "9.2"))
    case.redis_containers()
    plan = _reach(case)
    assert f"{case.kept}: reachable, {SET_ASIDE} (it runs an older Valkey than 9.2" in plan
    assert NOT_CHECKED not in plan
