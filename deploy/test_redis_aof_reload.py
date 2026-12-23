# ruff: noqa: INP001, S101, S105, S603, S607  # loose test of the production compose; deploy/ is not a Python package
"""The production Redis reloads its AOF under the production ACL (#398).

Boots the compose's pinned `redis` image with the rendered `redis-conf`, writes a transaction as
`eclume-server`, restarts the container and checks the key came back and `default` is still refused.
Redis 7.4 replays the AOF's MULTI/EXEC under `default`: with `user default off` and no grant, it
refuses them (NOPERM) and stops on `Bad file format`.

Docker missing or unreachable skips, unless `ECLUME_TEST_REQUIRE_SERVICES=1` (the python pillar),
which turns it into a failure. The host gate's pillar container has no Docker socket by contract
(deploy/gate-host.sh): there (`ECLUME_SKIPS=gate`) it skips, and deploy/expected-skips-gate.txt lists it.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import tarfile
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

COMPOSE: dict[str, Any] = yaml.safe_load(
    Path(__file__).with_name("docker-compose.prod.yml").read_text(encoding="utf-8")
)
REDIS: dict[str, Any] = COMPOSE["services"]["redis"]
PASSWORD = "eclume-server-test"
VARIABLES = {
    "${ECLUME_REDIS_MAXMEMORY:-160mb}": "160mb",
    "${ECLUME_REDIS_SERVER_PASSWORD}": PASSWORD,
    "${ECLUME_REDIS_GPU_PASSWORD}": "eclume-gpu-test",
    "${ECLUME_REDIS_HOLD_PASSWORD}": "eclume-hold-test",
}
TIMEOUT = 120  # seconds: pulling the pinned image on a cold machine


def _docker(*args: str, stdin: str | bytes | None = None) -> subprocess.CompletedProcess[str]:
    data = stdin.encode() if isinstance(stdin, str) else stdin
    result = subprocess.run(["docker", *args], input=data, capture_output=True, timeout=TIMEOUT, check=False)
    return subprocess.CompletedProcess(result.args, result.returncode, result.stdout.decode(), result.stderr.decode())


def _docker_unavailable() -> str | None:
    if shutil.which("docker") is None:
        return "no docker binary"
    try:
        info = _docker("info", "--format", "{{.ServerVersion}}")
    except subprocess.TimeoutExpired:
        return "docker daemon did not answer"
    return None if info.returncode == 0 else f"docker daemon unreachable: {info.stderr.strip()}"


def _rendered_conf() -> str:
    content: str = COMPOSE["configs"]["redis-conf"]["content"]
    for variable, value in VARIABLES.items():
        content = content.replace(variable, value)
    assert "${" not in content, content
    return content


def _conf_tar(target: str) -> bytes:
    """A tar holding the rendered config at `target`: `docker cp -` creates its missing parents."""
    data = _rendered_conf().encode()
    member = tarfile.TarInfo(target.lstrip("/"))
    member.size, member.mode = len(data), 0o644
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        tar.addfile(member, io.BytesIO(data))
    return buffer.getvalue()


@pytest.fixture
def redis() -> Iterator[tuple[str, str]]:
    """A created-and-started container of the pinned image with the rendered config, and its CLI."""
    reason = _docker_unavailable()
    if reason:
        if os.environ.get("ECLUME_TEST_REQUIRE_SERVICES") == "1" and os.environ.get("ECLUME_SKIPS") != "gate":
            pytest.fail(f"ECLUME_TEST_REQUIRE_SERVICES=1 and {reason}")
        pytest.skip(reason)
    server, conf = REDIS["command"]
    cli = server.replace("-server", "-cli")
    name = f"eclume-aof-reload-{uuid.uuid4().hex[:12]}"
    created = _docker("create", "--name", name, REDIS["image"], server, conf)
    assert created.returncode == 0, created.stderr
    try:
        copied = _docker("cp", "-", f"{name}:/", stdin=_conf_tar(REDIS["configs"][0]["target"]))
        assert copied.returncode == 0, copied.stderr
        started = _docker("start", name)
        assert started.returncode == 0, started.stderr
        yield name, cli
    finally:
        _docker("rm", "-f", "-v", name)


def _cli(name: str, cli: str, *args: str, stdin: str | None = None) -> str:
    result = _docker("exec", "-i", name, cli, *args, stdin=stdin)
    return result.stdout + result.stderr


def _as_server(name: str, cli: str, stdin: str) -> str:
    return _cli(name, cli, "--no-auth-warning", "--user", "eclume-server", "--pass", PASSWORD, stdin=stdin)


def _wait_ready(name: str, cli: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if "PONG" in _as_server(name, cli, "PING\n"):
            return
        time.sleep(0.2)
    pytest.fail(f"{name} did not answer PING: {_docker('logs', name).stdout}")


def test_aof_transaction_survives_restart_under_the_acl(redis: tuple[str, str]) -> None:
    """A MULTI/EXEC written before the restart is back after it, and `default` stays refused."""
    name, cli = redis
    _wait_ready(name, cli)
    reply = _as_server(name, cli, "MULTI\nSET aof-key aof-value\nPEXPIREAT aof-key 99999999999999\nEXEC\n")
    assert "OK" in reply, reply

    restarted = _docker("restart", name)
    assert restarted.returncode == 0, restarted.stderr
    _wait_ready(name, cli)

    assert _as_server(name, cli, "GET aof-key\n").strip() == "aof-value"
    logs = _docker("logs", name)
    assert "NOPERM" not in logs.stdout + logs.stderr
    assert "NOAUTH" in _cli(name, cli, "PING")
    assert "WRONGPASS" in _cli(name, cli, "AUTH", "default", "anything")
    _assert_dictation_channels(name, cli)


def test_deploy_probe_is_granted_by_the_acl(redis: tuple[str, str]) -> None:
    """The exact probe command of deploy/deploy.sh runs against the real ACL without NOPERM (#528)."""
    name, cli = redis
    _wait_ready(name, cli)
    script = Path(__file__).with_name("deploy.sh").read_text(encoding="utf-8")
    probes = re.findall(r"'timeout 2 (valkey-cli [^']*--user eclume-gpu [^']*?)(?: 2>&1)?'", script)
    assert len(probes) == 1, probes
    command = probes[0].replace("valkey-cli", cli, 1)
    gpu = VARIABLES["${ECLUME_REDIS_GPU_PASSWORD}"]
    probe = _docker("exec", "-e", f"REDISCLI_AUTH={gpu}", name, "sh", "-c", f"timeout 2 {command} 2>&1")
    output = probe.stdout + probe.stderr
    assert not re.search(r"NOPERM|no permissions", output, re.IGNORECASE), output
    assert "subscribe" in output, output


def test_the_acl_covers_the_warm_up_and_the_restart(redis: tuple[str, str]) -> None:
    """The warm-up, the one that waits for a new process and the restart marker need no new grant (spec 774)."""
    name, cli = redis
    _wait_ready(name, cli)
    gpu = ("--no-auth-warning", "--user", "eclume-gpu", "--pass", VARIABLES["${ECLUME_REDIS_GPU_PASSWORD}"])
    warm_up, pending, restarting = (
        "eclume:gpu:dictation:warm-up",
        "eclume:gpu:dictation:warm-up:pending",
        "eclume:gpu:restarting",
    )
    listening = _docker("exec", name, "timeout", "2", cli, *gpu, "SUBSCRIBE", warm_up)
    assert "NOPERM" not in listening.stdout + listening.stderr
    assert "subscribe" in listening.stdout

    assert _cli(name, cli, *gpu, "SET", restarting, "1", "EX", "120").strip() == "OK"
    assert _cli(name, cli, *gpu, "SET", f"{warm_up}:claim:1", "1", "NX", "EX", "180").strip() == "OK"
    server = f"EXISTS {restarting}\nPUBSUB NUMSUB {warm_up}\nPUBLISH {warm_up} x\nSET {pending} options EX 120\n"
    assert _as_server(name, cli, server).split() == ["1", warm_up, "0", "0", "OK"]
    assert _cli(name, cli, *gpu, "GETDEL", pending).strip() == "options"
    assert _cli(name, cli, *gpu, "DEL", restarting).strip() == "1"


def test_the_hold_of_a_game_outlives_a_restart_and_its_user_reaches_nothing_else(redis: tuple[str, str]) -> None:
    """The watcher's user writes the lease the GPU worker reads, and Redis brings it back with its expiry."""
    name, cli = redis
    _wait_ready(name, cli)
    hold = ("--no-auth-warning", "--user", "eclume-hold", "--pass", VARIABLES["${ECLUME_REDIS_HOLD_PASSWORD}"])
    gpu = ("--no-auth-warning", "--user", "eclume-gpu", "--pass", VARIABLES["${ECLUME_REDIS_GPU_PASSWORD}"])
    key = "eclume:gpu:hold"
    assert _cli(name, cli, *hold, "SET", key, "{}", "EX", "90").strip() == "OK"
    for refused in (
        ("GET", "eclume:gpu:health"),
        ("SET", "eclume:gpu:hold:last_seen", "1"),
        ("DEL", "eclume:gpu"),
        ("EXPIRE", key, "9999"),
        ("KEYS", "*"),
        ("PUBLISH", "eclume:gpu:dictation", "x"),
        ("CONFIG", "GET", "requirepass"),
    ):
        assert "NOPERM" in _cli(name, cli, *hold, *refused), refused

    # What the GPU worker does with it: reads the lease, marks and returns a job, keeps the queue alive.
    returning = "MULTI\nDEL arq:retry:j arq:in-progress:j eclume:progress:r\nHDEL eclume:gpu:running r:1\n"
    returning += "SREM eclume:gpu:returning j\nPEXPIRE arq:job:j 86400000 GT\nEXEC\n"
    marked = f"EXISTS {key}\nSADD eclume:gpu:returning j\nSMEMBERS eclume:gpu:returning\nZSCORE eclume:gpu j\n"
    assert "NOPERM" not in _cli(name, cli, *gpu, stdin=marked + returning + "ZRANGE eclume:gpu 0 -1\n")

    assert _docker("restart", name).returncode == 0
    _wait_ready(name, cli)
    assert int(_as_server(name, cli, f"TTL {key}\n")) in range(1, 91)
    assert _cli(name, cli, *hold, "DEL", key).strip() == "1"


def test_a_worker_that_reads_nothing_keeps_its_subscription_and_no_clip_reaches_the_disk(
    redis: tuple[str, str],
) -> None:
    """Unread bytes of four clips stay, where Redis's default limit drops the subscriber (spec 774).

    One message carries them: how much of several unread messages the server counts varies between runs.
    """
    name, cli = redis
    _wait_ready(name, cli)
    channel = "eclume:gpu:dictation"
    gpu = f"{cli} --no-auth-warning --user eclume-gpu --pass {VARIABLES['${ECLUME_REDIS_GPU_PASSWORD}']}"
    subscribed = [channel, "1"]
    listen = _docker("exec", "-d", name, "sh", "-c", f"{gpu} SUBSCRIBE {channel} & echo $! > /tmp/listener; wait")
    assert listen.returncode == 0, listen.stderr
    _wait_until(lambda: _as_server(name, cli, f"PUBSUB NUMSUB {channel}\n").split() == subscribed, "no listener")
    # Frozen once subscribed, as an interpreter held by an import: its socket is never read again.
    frozen = _docker("exec", name, "sh", "-c", "kill -STOP $(cat /tmp/listener)")
    assert frozen.returncode == 0, frozen.stderr

    marker = f"clip-{uuid.uuid4().hex}"
    clips = marker.encode() + os.urandom(4 * 10 * 1024 * 1024 - len(marker))
    server = ("--no-auth-warning", "--user", "eclume-server", "--pass", PASSWORD)
    heard = _docker("exec", "-i", name, cli, *server, "-x", "PUBLISH", channel, stdin=clips)
    assert heard.stdout.strip() == "1", heard.stdout + heard.stderr
    # The server closes a client over its limit a moment later, not inside the PUBLISH.
    time.sleep(1)
    assert _as_server(name, cli, f"PUBSUB NUMSUB {channel}\n").split() == subscribed
    assert _as_server(name, cli, "SET beside the-clips\n").strip() == "OK", "the queue still writes"
    _wait_until(lambda: _docker("exec", name, "grep", "-r", "the-clips", "/data").returncode == 0, "not in the AOF")
    assert _docker("exec", name, "grep", "-r", marker, "/data").returncode == 1


def _wait_until(condition: Callable[[], bool], otherwise: str) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline, otherwise
        time.sleep(0.1)


def _assert_dictation_channels(name: str, cli: str) -> None:
    """`eclume-gpu` publishes and subscribes on the dictation channels only, and nothing published is on disk."""
    gpu = ("--no-auth-warning", "--user", "eclume-gpu", "--pass", VARIABLES["${ECLUME_REDIS_GPU_PASSWORD}"])
    secret = f"dictated-{uuid.uuid4().hex}"
    assert _cli(name, cli, *gpu, "PUBLISH", "eclume:gpu:dictation:reply:1", secret).strip() == "0"
    assert "NOPERM" in _cli(name, cli, *gpu, "PUBLISH", "eclume:rewrite", secret)
    assert "NOPERM" in _cli(name, cli, *gpu, "PUBSUB", "CHANNELS")
    listening = _docker("exec", name, "timeout", "2", cli, *gpu, "SUBSCRIBE", "eclume:gpu:dictation")
    assert "NOPERM" not in listening.stdout + listening.stderr
    assert "subscribe" in listening.stdout
    refused = _docker("exec", name, "timeout", "2", cli, *gpu, "SUBSCRIBE", "eclume:rewrite")
    assert "NOPERM" in refused.stdout + refused.stderr
    assert _docker("exec", name, "grep", "-r", "aof-value", "/data").returncode == 0
    assert _docker("exec", name, "grep", "-r", secret, "/data").returncode == 1
