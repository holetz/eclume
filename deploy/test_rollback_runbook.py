# ruff: noqa: INP001, S101, S603  # loose tests of the deploy docs; runs real bash with stubbed docker and ssh
"""The way back of the Valkey 9.2 rollback runbook, its bash blocks run as written.

The `docker` stub keeps a status and a health state per container and behaves as Compose does:
`start` and `up` refuse at once a service whose `depends_on` is unhealthy, `restart` ignores
`depends_on`, and every start resets the health state.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

RUNBOOK = Path(__file__).parents[1] / "docs/project/deploy-producao.md"
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None or sys.platform == "win32", reason="the runbook is POSIX bash")

SECTION = RUNBOOK.read_text(encoding="utf-8").split("### Rolling back across Valkey 9.2")[1].split("\n### ")[0]
_CHECK, ROLL, WHICH, BACK, WAY_A, WAY_B = re.findall(r"```bash\n(.*?)```", SECTION, re.DOTALL)

DOCKER = """
import json, os, sys
from pathlib import Path

DEPS = {"server": ["postgres", "redis", "minio"], "worker": ["postgres", "redis", "minio"],
        "worker-gpu": ["redis", "minio"], "caddy": ["server"]}
NEEDS_REDIS = ("server", "worker", "worker-gpu")
stubs = Path(os.environ["STUB_DIR"])
state = json.loads((stubs / "state.json").read_text())
broken = os.environ.get("BROKEN", "")


def save(code=0, message=""):
    (stubs / "state.json").write_text(json.dumps(state))
    if message:
        print(message, file=sys.stderr)
    sys.exit(code)


def boot(name):
    redis_down = name in NEEDS_REDIS and state["redis"] != ["running", "healthy"]
    state[name] = ["running", "unhealthy" if name == broken or redis_down else "healthy"]
    if name == "caddy":
        with (stubs / "edge.log").open("a") as log:
            log.write("up" + chr(10))


args = sys.argv[1:]
if "compose" not in args:
    save()
args = args[args.index("--env-file") + 2 :]
command, rest = args[0], args[1:]
if command == "exec":
    print("0 0 0 0")
    save()
if command not in ("start", "up", "stop", "restart"):
    save()
named = [a for i, a in enumerate(rest) if not a.startswith("-") and (i == 0 or rest[i - 1] != "--wait-timeout")]
assert named, "the runbook names the services it acts on"
if command == "stop":
    for name in named:
        state[name][0] = "exited"
    if "redis" in named:
        for name in NEEDS_REDIS:
            if state[name][0] == "running":
                state[name][1] = "unhealthy"
    save()
if command == "restart":
    for name in named:
        boot(name)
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
        boot(name)
if "--wait" in rest:
    for name in order:
        if state[name] != ["running", "healthy"]:
            save(1, f"container {name} is {state[name][1]}")
save()
"""

SSH = """#!/usr/bin/env bash
sudo() { "$@"; }
eval "${*: -1}"
"""


def _run(tmp_path: Path, *blocks: str, state: dict[str, list[str]] | None = None, broken: str = "") -> tuple:
    """Runs the blocks in one shell, over a stack that starts healthy unless `state` says otherwise."""
    stubs, host, back = tmp_path / "stubs", tmp_path / "host", tmp_path / "back"
    for folder in (stubs, host / "redis", back / "deploy"):
        folder.mkdir(parents=True)
    (host / "redis/data").write_text("by 9.2", encoding="utf-8")
    (back / "deploy/docker-compose.prod.yml").write_text("  image: eclume-server:prod\n", encoding="utf-8")
    services = ("postgres", "redis", "minio", "server", "worker", "worker-gpu", "caddy", "mdns")
    stack = {name: ["running", "healthy"] for name in services} | (state or {})
    (stubs / "state.json").write_text(json.dumps(stack), encoding="utf-8")
    (stubs / "docker").write_text(f"#!{sys.executable}\n{DOCKER}", encoding="utf-8")
    (stubs / "ssh").write_text(SSH, encoding="utf-8")
    for name in ("docker", "ssh"):
        (stubs / name).chmod(0o755)
    preamble = f'P=(docker compose --env-file deploy/.env.prod)\nPREV={"a" * 40}\nback="{back}"\n'
    script = "\n".join([preamble, *blocks]).replace("<host>", "stubhost").replace("/srv/eclume", str(host))
    result = subprocess.run(
        [str(BASH), "-c", script],
        cwd=tmp_path,
        env={"PATH": f"{stubs}:/usr/bin:/bin", "STUB_DIR": str(stubs), "BROKEN": broken},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    after = json.loads((stubs / "state.json").read_text(encoding="utf-8"))
    edge = (stubs / "edge.log").exists()
    return result.stdout + result.stderr, after, edge, host


# The drain of step 2, up to the line that runs deploy.sh.
DRAIN = ROLL.split("bash deploy/deploy.sh")[0]
# The stack when the rollback was refused with the containers untouched and Redis long down.
REFUSED = {
    "redis": ["exited", "unhealthy"],
    "server": ["running", "unhealthy"],
    "worker": ["running", "unhealthy"],
    "worker-gpu": ["running", "unhealthy"],
    "caddy": ["exited", "healthy"],
}
HEALTHY = ["running", "healthy"]


def _assert_back(output: str, state: dict[str, list[str]], host: Path) -> None:
    assert "Way back done" in output, output
    assert all(state[name] == HEALTHY for name in ("redis", "server", "worker", "worker-gpu", "caddy")), output
    assert (host / "redis/data").read_text(encoding="utf-8") == "by 9.2"
    assert not (host / "redis.pre-rollback").exists()


@pytest.mark.parametrize("way", [WAY_A, WAY_B], ids=["A", "B"])
def test_the_way_back_brings_the_edge_up_over_unhealthy_containers(tmp_path: Path, way: str) -> None:
    """Whatever the drain and the refusal left unhealthy is healthy again before Caddy starts."""
    set_aside = "mv /srv/eclume/redis /srv/eclume/redis.pre-rollback && mkdir /srv/eclume/redis"
    output, state, _, host = _run(tmp_path, set_aside, BACK, way, state=REFUSED)
    _assert_back(output, state, host)


def test_giving_up_after_the_drain_brings_the_edge_back(tmp_path: Path) -> None:
    """The drain itself, then way back A without any run of deploy.sh."""
    output, state, _, host = _run(tmp_path, DRAIN, WHICH, BACK, WAY_A)
    assert "A: containers untouched" in output
    _assert_back(output, state, host)


def test_the_drain_stops_what_reads_redis(tmp_path: Path) -> None:
    """Left running, they would turn unhealthy and fail the `up --wait` of the rollback itself."""
    output, state, _, _ = _run(tmp_path, DRAIN)
    assert all(state[name][0] == "exited" for name in ("caddy", "server", "worker", "worker-gpu", "redis")), output


@pytest.mark.parametrize("broken", ["redis", "server", "worker", "worker-gpu"])
@pytest.mark.parametrize("way", [WAY_A, WAY_B], ids=["A", "B"])
def test_the_way_back_stops_before_caddy_on_a_service_that_stays_unhealthy(
    tmp_path: Path, way: str, broken: str
) -> None:
    """A failed step ends the chain: Caddy is not tried and the block does not say it is done."""
    output, state, edge, _ = _run(tmp_path, BACK, way, state=REFUSED, broken=broken)
    assert "Way back done" not in output, output
    assert state["caddy"][0] == "exited", output
    assert not edge
