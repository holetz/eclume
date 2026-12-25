# ruff: noqa: INP001, S101, S603, D102, D103, D107, SLF001  # loose tests of the deploy docs; runs real bash with stubbed docker and ssh
"""The bash blocks of the Valkey 9.2 rollback runbook, run as written in one shell.

Each block is pasted after the other, so a failure does not end the shell. How far the rollback got is
a note in the host folder, never a variable the test sets for the way back. The `docker` stub of the
steps that change the stack keeps a status and a health state per container and behaves as Compose
does: `up` refuses at once a service whose `depends_on` is unhealthy, and every start resets the
health state. Step 1 runs the real `deploy.sh --plan` over the throwaway repository of
`test_deploy_rollback.py`.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

# `--import-mode=importlib` puts no test folder on the path: the sibling is loaded from its file.
_spec = importlib.util.spec_from_file_location(
    "deploy_rollback_case", Path(__file__).with_name("test_deploy_rollback.py")
)
plan_case = sys.modules[_spec.name] = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(plan_case)

RUNBOOK = Path(__file__).parents[1] / "docs/project/deploy-producao.md"
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None or sys.platform == "win32", reason="the runbook is POSIX bash")

SECTION = RUNBOOK.read_text(encoding="utf-8").split("### Rolling back across Valkey 9.2")[1].split("\n### ")[0]
BLOCKS = re.findall(r"```bash\n(.*?)```", SECTION, re.DOTALL)
CHECK, ROLL, CLEAN, BACK = BLOCKS

DOCKER = """
import json, os, sys
from pathlib import Path

DEPS = {"server": ["postgres", "redis", "minio"], "worker": ["postgres", "redis", "minio"],
        "worker-gpu": ["redis", "minio"], "caddy": ["server"]}
stubs = Path(os.environ["STUB_DIR"])
state = json.loads((stubs / "state.json").read_text())
line = " ".join(sys.argv[1:])
with (stubs / "docker.calls").open("a") as log:
    log.write(line.replace(chr(10), " ") + chr(10))


def save(code=0, message=""):
    (stubs / "state.json").write_text(json.dumps(state))
    if message:
        print(message, file=sys.stderr)
    sys.exit(code)


if os.environ.get("FAIL") and os.environ["FAIL"] in line:
    save(1, "stub: refused")
args = sys.argv[1:]
if "compose" not in args:
    if args[:2] == ["context", "inspect"]:
        print("ssh://stubhost")
    save()
args = args[args.index("--env-file") + 2 :]
command, rest = args[0], args[1:]
if command == "exec":
    print(os.environ.get("QUEUES", "0 0 0 0"))
    save()
if command not in ("up", "stop"):
    save()
named = [a for i, a in enumerate(rest) if not a.startswith("-") and (i == 0 or rest[i - 1] != "--wait-timeout")]
assert named, "the runbook names the services it acts on"
if command == "stop":
    for name in named:
        state[name][0] = "exited"
    if "redis" in named:
        for name in ("server", "worker", "worker-gpu"):
            if state[name][0] == "running":
                state[name][1] = "unhealthy"
    save()
order = []


def visit(name):
    for dep in DEPS.get(name, []):
        visit(dep)
    if name not in order:
        order.append(name)


for name in named:
    visit(name)
for name in order:
    for dep in DEPS.get(name, []):
        if state[dep] != ["running", "healthy"]:
            save(1, f"dependency failed to start: container {dep} is {state[dep][1]}")
    if state[name][0] != "running" or ("--force-recreate" in rest and name in named):
        state[name] = ["running", "unhealthy" if name == os.environ.get("BROKEN") else "healthy"]
if "--wait" in rest:
    for name in order:
        if state[name] != ["running", "healthy"]:
            save(1, f"container {name} is {state[name][1]}")
save()
"""

# `sudo` refuses the commands that contain $REFUSE; `mv` fails on those that contain $MV_FAILS; the
# host does not answer a command that contains $NO_ANSWER.
SSH = """#!/usr/bin/env bash
[[ " $*" == *" stubhost "* ]] || { echo "ssh: no host in: $*" >&2; exit 255; }
if [[ -n "$NO_ANSWER" && "$*" == *"$NO_ANSWER"* ]]; then echo "ssh: no route to host" >&2; exit 255; fi
sudo() { if [[ -n "$REFUSE" && "$*" == *"$REFUSE"* ]]; then echo "sudo: refused" >&2; return 1; fi; "$@"; }
while [[ "$1" != stubhost ]]; do shift; done
shift
eval "$*"
"""
MV = """#!/usr/bin/env bash
if [[ -n "$MV_FAILS" && "$*" == *"$MV_FAILS"* ]]; then echo "mv: failed" >&2; exit 1; fi
exec /usr/bin/mv "$@"
"""
DEPLOY = 'echo "$*" >> "$STUB_DIR/deploy.calls"; exit "${DEPLOY_EXIT:-0}"\n'
HEALTHY = ["running", "healthy"]
SERVICES = ("postgres", "redis", "minio", "server", "worker", "worker-gpu", "caddy", "mdns")


class Stack:
    """A checkout, a host data folder and a stack of containers that starts healthy."""

    def __init__(self, tmp_path: Path, *, data: str = "redis") -> None:
        self.repo, self.stubs, self.host = tmp_path / "repo", tmp_path / "stubs", tmp_path / "host"
        for folder in (self.repo / "deploy", self.stubs, self.host / data):
            folder.mkdir(parents=True)
        (self.host / data / "data").write_text("by 9.2", encoding="utf-8")
        compose = "  image: eclume-server:prod\n  image: eclume-worker-gpu:prod\n"
        (self.repo / "deploy/docker-compose.prod.yml").write_text(compose, encoding="utf-8")
        (self.repo / "deploy/deploy.sh").write_text(DEPLOY, encoding="utf-8")
        plan_case._git(self.repo, "init", "-q", "-b", "main")
        plan_case._git(self.repo, "add", "-A", "-f")
        plan_case._git(self.repo, "commit", "-q", "-m", "production")
        self.prev = plan_case._git(self.repo, "rev-parse", "HEAD")
        self.state({})
        (self.stubs / "docker").write_text(f"#!{sys.executable}\n{DOCKER}", encoding="utf-8")
        for name, body in (("ssh", SSH), ("mv", MV), ("sleep", "#!/bin/sh\n")):
            (self.stubs / name).write_text(body, encoding="utf-8")
        for name in ("docker", "ssh", "mv", "sleep"):
            (self.stubs / name).chmod(0o755)

    def state(self, changed: dict[str, list[str]]) -> None:
        stack = dict.fromkeys(SERVICES, HEALTHY) | changed
        (self.stubs / "state.json").write_text(json.dumps(stack), encoding="utf-8")

    def containers(self) -> dict[str, list[str]]:
        return json.loads((self.stubs / "state.json").read_text(encoding="utf-8"))

    def calls(self, name: str = "docker") -> str:
        path = self.stubs / f"{name}.calls"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def note(self, state: str | None = None) -> str:
        """What the host keeps about the rollback; with `state`, writes it as step 2 does."""
        path = self.host / "rollback.state"
        if state:
            path.write_text(f"{state} {self.prev} {'b' * 40}\n", encoding="utf-8")
        return path.read_text(encoding="utf-8").split()[0] if path.exists() else ""

    def paste(self, *blocks: str, checked: bool = False, **faults: str) -> str:
        """One shell, the blocks one after the other; the last line proves the shell survived them.

        A new terminal, or with `checked` the one where step 1 has just passed.
        """
        preamble = (
            f"P=(docker compose --env-file deploy/.env.prod)\nPREV={self.prev}\nSHA={'b' * 40}\n"
            f"STAGE=checked\nHOST=stubhost\n"
            if checked
            else ""
        )
        script = "\n".join([preamble, *blocks, 'echo "shell alive, STAGE=$STAGE"'])
        script = script.replace("/srv/eclume", str(self.host))
        script = script.replace("seq 120", "seq 3")  # the queue wait gives up sooner here
        env = {"PATH": f"{self.stubs}:/usr/bin:/bin", "STUB_DIR": str(self.stubs), "HOME": str(self.repo)}
        env |= {"REFUSE": "", "MV_FAILS": "", "NO_ANSWER": ""} | faults
        result = subprocess.run(
            [str(BASH), "-c", script], cwd=self.repo, env=env, capture_output=True, text=True, timeout=120, check=False
        )
        output = result.stdout + result.stderr
        assert "shell alive" in output, output
        return output

    def data(self, folder: str = "redis") -> str:
        path = self.host / folder / "data"
        return path.read_text(encoding="utf-8") if path.exists() else ""


# The stack and the data when the rollback was refused after the data was set aside.
REFUSED = {
    "redis": ["exited", "unhealthy"],
    "server": ["running", "unhealthy"],
    "worker": ["exited", "healthy"],
    "worker-gpu": ["running", "unhealthy"],
    "caddy": ["exited", "healthy"],
}


def _refused(tmp_path: Path) -> Stack:
    stack = Stack(tmp_path, data="redis.pre-rollback")
    (stack.host / "redis").mkdir()
    stack.state(REFUSED)
    stack.note("began")
    return stack


def _untouched(stack: Stack) -> None:
    """Every container up, the data in place and no command that changes the stack."""
    assert all(state == HEALTHY for state in stack.containers().values())
    assert stack.data() == "by 9.2"
    assert not re.search(r" (stop|up|run) | tag ", stack.calls())
    assert not stack.calls("deploy")


def _assert_back(stack: Stack, output: str) -> None:
    assert "Way back done" in output, output
    assert all(state == HEALTHY for state in stack.containers().values()), output
    assert stack.data() == "by 9.2"
    assert not (stack.host / "redis.pre-rollback").exists()
    assert not stack.note()
    for image in ("server", "worker-gpu"):
        assert f"tag eclume-{image}:{stack.prev} eclume-{image}:prod" in stack.calls()


def test_every_block_is_one_group_that_leaves_the_shell_open() -> None:
    """A group is read whole before it runs, so nothing it starts can eat the rest of the paste."""
    for block in BLOCKS:
        assert block.startswith("{\n"), block
        assert block.endswith("\n}\n"), block
        assert not re.search(r"(^|[;&|{]\s*)(exit|set -[a-z]*e)\b", block, re.MULTILINE), block


def test_the_way_back_restores_data_tags_and_services(tmp_path: Path) -> None:
    """The happy path over unhealthy containers, in a new terminal; a second paste changes nothing."""
    stack = _refused(tmp_path)
    _assert_back(stack, stack.paste(BACK))
    before = stack.calls().count(" up ")
    assert "STOP: no rollback is under way" in stack.paste(BACK)
    assert stack.calls().count(" up ") == before


def test_a_refused_sudo_on_the_restore_is_not_nothing_to_restore(tmp_path: Path) -> None:
    """Verifier finding 1: no service starts on the empty folder."""
    stack = _refused(tmp_path)
    output = stack.paste(BACK, REFUSE="redis.pre-rollback")
    assert "Way back done" not in output, output
    assert stack.data("redis.pre-rollback") == "by 9.2"
    assert " up " not in stack.calls()
    assert stack.containers()["caddy"][0] == "exited"


def test_a_failed_tag_starts_nothing(tmp_path: Path) -> None:
    """Verifier finding 2: no service starts on the target's images."""
    stack = _refused(tmp_path)
    output = stack.paste(BACK, FAIL="tag eclume-server")
    assert "Way back done" not in output, output
    assert " up " not in stack.calls()


@pytest.mark.parametrize("fault", [{"MV_FAILS": "redis.pre-rollback"}, {"REFUSE": "redis.pre-rollback"}])
def test_the_rollback_does_not_run_when_the_data_was_not_set_aside(tmp_path: Path, fault: dict[str, str]) -> None:
    """Verifier finding 3: `deploy.sh` never meets the data 9.2 wrote."""
    stack = Stack(tmp_path)
    output = stack.paste(ROLL, checked=True, **fault)
    assert "STOP" in output, output
    assert "Go to step 3 now" in output
    assert not stack.calls("deploy")
    assert stack.data() == "by 9.2"
    _assert_back(stack, stack.paste(BACK))


@pytest.mark.parametrize("fault", [{"QUEUES": "1 0 0 0"}, {"QUEUES": "0 0 0 1"}, {"FAIL": " exec "}])
def test_nothing_is_stopped_or_moved_until_the_queues_are_empty(tmp_path: Path, fault: dict[str, str]) -> None:
    """A queue with a job, a job in progress or a Redis that does not answer: only Caddy is down.

    The block may be pasted again in the same terminal, and the way back also works from there.
    """
    stack = Stack(tmp_path)
    output = stack.paste(ROLL, checked=True, **fault)
    assert "the data was not touched. Paste this block again" in output, output
    assert "STAGE=checked" in output
    assert stack.containers()["server"] == HEALTHY
    assert stack.containers()["redis"] == HEALTHY
    assert not stack.calls("deploy")
    assert not (stack.host / "redis.pre-rollback").exists()
    assert "Rollback done" in stack.paste(ROLL, checked=True)


def test_a_rollback_given_up_in_the_queue_wait_has_its_way_back(tmp_path: Path) -> None:
    stack = Stack(tmp_path)
    stack.paste(ROLL, checked=True, QUEUES="1 0 0 0")
    _assert_back(stack, stack.paste(BACK))


def test_a_second_set_aside_never_nests_into_the_first(tmp_path: Path) -> None:
    stack = Stack(tmp_path)
    (stack.host / "redis.pre-rollback").mkdir()
    output = stack.paste(ROLL, BACK, checked=True)
    assert "production was not touched" in output, output
    assert not stack.note()
    _untouched(stack)


@pytest.mark.parametrize(
    "fault",
    [{"FAIL": " stop caddy"}, {"FAIL": " stop server"}, {"DEPLOY_EXIT": "3"}],
)
def test_a_failed_rollback_keeps_the_data_from_the_delete_block(tmp_path: Path, fault: dict[str, str]) -> None:
    """Pasting the next block after a failure does nothing."""
    stack = Stack(tmp_path)
    output = stack.paste(ROLL, CLEAN, checked=True, **fault)
    assert "Rollback done" not in output, output
    assert "only copy" in output
    assert stack.data() == "by 9.2" or stack.data("redis.pre-rollback") == "by 9.2"
    _assert_back(stack, stack.paste(BACK))


def test_a_finished_rollback_deletes_the_set_aside_data_and_refuses_the_way_back(tmp_path: Path) -> None:
    stack = Stack(tmp_path)
    output = stack.paste(ROLL, CLEAN, BACK, checked=True)
    assert "Rollback done" in output, output
    assert "Old data deleted" in output
    assert "STOP: no rollback is under way" in output
    assert not (stack.host / "redis.pre-rollback").exists()
    assert not stack.note()


def test_a_finished_rollback_is_not_undone_in_a_new_terminal(tmp_path: Path) -> None:
    """Before the old data is deleted, too: the note on the host says that it finished."""
    stack = Stack(tmp_path)
    stack.paste(ROLL, checked=True)
    before = stack.calls().count(" stop ")
    assert "there is nothing to undo" in stack.paste(BACK)
    assert stack.calls().count(" stop ") == before
    assert "Old data deleted" in stack.paste(CLEAN)


@pytest.mark.parametrize(
    ("block", "done", "action", "note"),
    [(ROLL, "Rollback done", "sed -i", "finished"), (BACK, "Way back done", "rm ", "")],
    ids=["rollback", "way back"],
)
def test_a_note_that_cannot_be_updated_is_not_a_failure(
    tmp_path: Path, block: str, done: str, action: str, note: str
) -> None:
    """Production is up, and the line printed corrects the note by itself."""
    stack = Stack(tmp_path) if block == ROLL else _refused(tmp_path)
    output = stack.paste(block, checked=block == ROLL, NO_ANSWER=action)
    assert done in output, output
    assert "STOP: production is up" in output
    assert stack.note() == "began"
    fix = re.search(r"until it succeeds: (.*)", output)
    assert fix, output
    stack.paste(fix[1])
    assert stack.note() == note


def test_the_rollback_does_not_run_without_a_passed_check(tmp_path: Path) -> None:
    stack = Stack(tmp_path)
    output = stack.paste(ROLL)
    assert "STOP" in output, output
    assert not stack.calls()
    _untouched(stack)
    # Nor after a way back pasted by mistake, which empties the versions step 1 had read.
    assert "this block did nothing" in stack.paste(BACK, ROLL, checked=True)
    _untouched(stack)


@pytest.mark.parametrize("fault", [{"MV_FAILS": "rollback.new"}, {"NO_ANSWER": "rollback.new"}])
def test_step_2_touches_nothing_before_the_host_keeps_its_note(tmp_path: Path, fault: dict[str, str]) -> None:
    """A full disk or a lost connection: the text says to paste the block again, and that works."""
    stack = Stack(tmp_path)
    output = stack.paste(ROLL, checked=True, **fault)
    assert "STOP: production was not touched" in output, output
    _untouched(stack)
    assert "Rollback done" in stack.paste(ROLL, checked=True)


def test_the_way_back_changes_nothing_when_the_host_does_not_answer(tmp_path: Path) -> None:
    stack = _refused(tmp_path)
    before = stack.containers()
    output = stack.paste(BACK, NO_ANSWER="rollback.state")
    assert "the host did not answer and this block changed nothing" in output, output
    assert stack.containers() == before


@pytest.mark.parametrize("missing", ["found eclume-worker-gpu", " pull "])
def test_the_way_back_stops_nothing_without_the_images_to_return_to(tmp_path: Path, missing: str) -> None:
    """Case 2 of the second FAIL, after step 2 began: Redis and the server keep running."""
    stack = Stack(tmp_path)
    stack.note("began")
    output = stack.paste(BACK, FAIL=missing)
    assert "this block changed nothing" in output, output
    _untouched(stack)
    _assert_back(stack, stack.paste(BACK))


@pytest.mark.parametrize(
    "fault",
    [
        {"FAIL": " stop caddy redis"},
        {"REFUSE": "redis.pre-rollback"},
        {"MV_FAILS": "rollback-failed"},
        {"MV_FAILS": "redis.pre-rollback redis"},
        {"FAIL": "tag eclume-worker-gpu"},
        {"BROKEN": "redis"},
        {"BROKEN": "server"},
        {"BROKEN": "worker"},
        {"BROKEN": "worker-gpu"},
        {"BROKEN": "caddy"},
        {"FAIL": "publish-ca"},
        {"FAIL": "--wait-timeout 60 mdns"},
    ],
)
def test_the_way_back_repeats_from_its_start_after_a_failure_at_any_step(tmp_path: Path, fault: dict[str, str]) -> None:
    """The failed run says it did not finish; the same block, the fault gone, finishes."""
    stack = _refused(tmp_path)
    failed = stack.paste(BACK, **fault)
    assert "Way back done" not in failed, failed
    assert "STOP" in failed
    if fault.get("BROKEN") in ("redis", "server", "worker", "worker-gpu"):
        assert stack.containers()["caddy"][0] == "exited"
    _assert_back(stack, stack.paste(BACK))


# --- step 1: one refusal each, over the real `deploy.sh --plan` -------------------------------------

PLAN_SSH = """#!/usr/bin/env bash
cmd="${*: -1}"
case "$cmd" in
  *sudo*|*rollback.state*) sudo() { [[ ! -f "$STUB_DIR/sudo.fails" ]] && "$@"; }
    [[ ! -f "$STUB_DIR/no.answer" ]] || exit 255
    eval "$cmd"; exit ;;
  "cat '"*deploys.log*) cat "$STUB_DIR/deploys.log" ;;
  "test -s"*) exit 1 ;;
  "df "*) cat "$STUB_DIR/disk" 2>/dev/null || echo 42 ;;
esac
exit 0
"""
PLAN_DOCKER = plan_case.DOCKER.replace(
    "else echo 0; fi", 'else cat "$STUB_DIR/busy" 2>/dev/null || echo 0; fi'
).replace('case "$1 $2" in', '[[ -f "$STUB_DIR/pull.fails" && "$*" == *" pull "* ]] && exit 1\ncase "$1 $2" in')


def _checked(  # noqa: C901, PLR0912 — one branch per refusal
    tmp_path: Path, fault: str, *then: str
) -> tuple[str, plan_case.Case]:
    """Step 1 with one fault on a healthy host, then the blocks of `then` in the same terminal."""
    case = plan_case._case(tmp_path, database="001_base\n", kept_images=True, valkey=("9.1", "9.2"))
    prod = plan_case._git(case.repo, "rev-parse", "HEAD")
    plan_case._git(case.repo, "remote", "add", "origin", str(case.repo))
    images = case.stubs / "images"
    with images.open("a", encoding="utf-8") as out:
        out.write("".join(f"{i}:{prod}\n" for i in plan_case.IMAGES))
    (case.stubs / "docker").write_text(PLAN_DOCKER, encoding="utf-8")
    (case.stubs / "ssh").write_text(PLAN_SSH, encoding="utf-8")
    host = tmp_path / "host"
    (host / "redis").mkdir(parents=True)
    (host / "redis/data").write_text("by 9.2", encoding="utf-8")
    env, log = case.repo / "deploy/.env.prod", case.stubs / "deploys.log"
    target = case.kept
    if fault == "no commit":
        target = "d" * 40
    elif fault == "warnings":
        env.write_text(env.read_text().replace("ECLUME_CLAUDE_CLI=1\n", ""), encoding="utf-8")
    elif fault == "disk":
        (case.stubs / "disk").write_text("95\n", encoding="utf-8")
    elif fault == "gpu":
        (case.stubs / "busy").write_text("1\n", encoding="utf-8")
    elif fault == "no record":
        log.write_text("", encoding="utf-8")
    elif fault in ("images in production", "target"):
        keep = case.kept if fault == "images in production" else prod
        images.write_text("".join(f"{i}:{keep}\n" for i in plan_case.IMAGES), encoding="utf-8")
    elif fault == "no env":
        env.unlink()
    elif fault == "placeholder":
        env.write_text(env.read_text() + "X=change-me-x\n", encoding="utf-8")
    elif fault == "lock":
        (case.repo / "deploy/.deploy.lock.d").mkdir()
    elif fault == "set aside":
        (host / "redis.pre-rollback").mkdir()
        (host / "redis.pre-rollback/data").write_text("older", encoding="utf-8")
    elif fault in ("began", "finished"):
        (host / "rollback.state").write_text(f"{fault} {prod} {case.kept}\n", encoding="utf-8")
    elif fault in ("sudo.fails", "no.answer"):
        (case.stubs / fault).touch()
    elif fault == "compose in production":
        log.write_text(log.read_text().replace(prod, "e" * 40), encoding="utf-8")
    elif fault == "pull":
        (case.stubs / "pull.fails").touch()
    blocks = "\n".join([CHECK, *then]).replace("<sha>", target).replace("<host>", "stubhost")
    script = f'{blocks}\necho "STAGE=$STAGE"\n'.replace("/srv/eclume", str(host))
    result = subprocess.run(
        [str(BASH), "-c", script],
        cwd=case.repo,
        env=case.env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    return result.stdout + result.stderr, case


def test_step_1_passes_on_a_healthy_host(tmp_path: Path) -> None:
    output, _ = _checked(tmp_path, "")
    assert "STOP" not in output, output
    assert "STAGE=checked" in output


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        ("no commit", "the target is not a commit of this checkout"),
        ("no commit", "the plan failed"),
        ("warnings", "the plan has warnings"),
        ("disk", "host disk at the limit"),
        ("gpu", "the GPU is busy"),
        ("no record", "does not say what is in production"),
        ("images in production", "the images in production are not all kept"),
        ("target", "the target is not reachable"),
        ("no env", "deploy/.env.prod is missing"),
        ("placeholder", "has placeholder values"),
        ("lock", "another deploy holds the lock"),
        ("sudo.fails", "sudo failed"),
        ("compose in production", "no compose of the version in production"),
        ("pull", "infrastructure images are not on the host"),
    ],
)
def test_step_1_stops_on_each_refusal(tmp_path: Path, fault: str, message: str) -> None:
    output, case = _checked(tmp_path, fault)
    assert re.search(f"^STOP: .*{re.escape(message)}", output, re.MULTILINE), output
    assert "production was not touched. Fix each STOP above and paste this block again" in output
    assert "STAGE=checked" not in output
    assert not any(" stop " in call for call in case.docker())


@pytest.mark.parametrize(
    ("found", "message"),
    [
        ("began", "go to step 3"),
        ("finished", "Paste the delete block of step 2"),
        ("set aside", "may be the only copy of its data"),
        ("no.answer", "the host did not answer and this block changed nothing"),
    ],
)
def test_step_1_says_where_a_rollback_stands(tmp_path: Path, found: str, message: str) -> None:
    """What the host keeps decides the next step, before any check: a lost terminal starts here."""
    output, _ = _checked(tmp_path, found)
    assert message in output, output
    assert output.count("STOP") == 1
    assert "STAGE=checked" not in output


@pytest.mark.parametrize("fault", ["set aside", "images in production", "disk"])
def test_the_way_back_after_a_failed_step_1_leaves_production_alone(tmp_path: Path, fault: str) -> None:
    """The three cases of the second FAIL: production is healthy and step 3 is pasted anyway."""
    output, case = _checked(tmp_path, fault, BACK)
    changed = [call for call in case.docker() if re.search(r" (stop|up|run) | tag ", call)]
    assert not changed, output
    host = tmp_path / "host"
    assert (host / "redis/data").read_text(encoding="utf-8") == "by 9.2"
    if fault == "set aside":
        assert (host / "redis.pre-rollback/data").read_text(encoding="utf-8") == "older"
    assert "production was not touched" in output
    assert "do not go to step 3" in output.lower()
    assert "STOP: no rollback is under way" in output


def test_the_rename_step_1_prints_keeps_the_leftover_data(tmp_path: Path) -> None:
    """The one line it gives moves the folder to another name and nothing else."""
    output, case = _checked(tmp_path, "set aside")
    line = next(line for line in output.splitlines() if line.startswith("ssh -t "))
    subprocess.run([str(BASH), "-c", line], env=case.env, check=True, timeout=30)
    kept = [path for path in (tmp_path / "host").iterdir() if path.name.startswith("redis.kept-")]
    assert [(path / "data").read_text(encoding="utf-8") for path in kept] == ["older"]
    assert not (tmp_path / "host/redis.pre-rollback").exists()
