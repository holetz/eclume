# ruff: noqa: INP001, S101, S603  # loose test of the deploy scripts; deploy/ is not a Python package
"""The restore rehearsal against a real, throwaway Postgres of the staging compose (spec 797).

Docker missing or unreachable skips, as in deploy/test_redis_aof_reload.py.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import yaml

if TYPE_CHECKING:
    from collections.abc import Iterator

DEPLOY = Path(__file__).parent
STAGING = DEPLOY / "docker-compose.staging.yml"
TIMEOUT = 180  # seconds: pulling the pinned image on a cold machine
SLOW_INIT = 6  # seconds the entrypoint keeps its temporary server up: three rounds of the health check


def _run(*args: str, stdin: str | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:
    data = None if stdin is None else stdin.encode()
    return subprocess.run(
        args, input=data, capture_output=True, timeout=TIMEOUT, check=False, env={**os.environ, **(env or {})}
    )


@pytest.fixture(scope="module")
def docker() -> str:
    """The path of the real binary, before the fake one gets in front of it."""
    real = shutil.which("docker")
    reason = None
    if real is None:
        reason = "no docker binary"
    elif _run(real, "info").returncode != 0:
        reason = "docker daemon unreachable"
    if reason is None and real is not None:
        return real
    if os.environ.get("ECLUME_TEST_REQUIRE_SERVICES") == "1" and os.environ.get("ECLUME_SKIPS") != "gate":
        pytest.fail(f"ECLUME_TEST_REQUIRE_SERVICES=1 and {reason}")
    pytest.skip(str(reason))


@pytest.fixture
def project(docker: str) -> Iterator[str]:
    """A compose project of this test alone, never `eclume` nor `eclume-staging`, deleted with its volumes."""
    name = f"eclume-rehearsal-test-{uuid.uuid4().hex[:12]}"
    yield name
    _run(docker, "compose", "-p", name, "-f", str(STAGING), "down", "-v", env={"ECLUME_ENCRYPTION_KEY": "k"})


def test_ready_means_the_final_server_and_not_the_one_of_the_initialization(
    docker: str, project: str, tmp_path: Path
) -> None:
    """The entrypoint (PID 1 `bash`) initializes with a server that listens only on the socket, and stops it."""
    slow = tmp_path / "slow.sh"
    slow.write_text(f"sleep {SLOW_INIT}\n")
    slow.chmod(0o644)
    tmp_path.chmod(0o755)
    extra = tmp_path / "slow.yml"
    mount = f"{slow}:/docker-entrypoint-initdb.d/slow.sh:ro"
    extra.write_text(yaml.safe_dump({"services": {"postgres": {"volumes": [mount]}}}))
    compose = (docker, "compose", "-p", project, "-f", str(STAGING), "-f", str(extra))
    env = {"ECLUME_ENCRYPTION_KEY": "k"}

    up = _run(*compose, "up", "-d", "--wait", "--wait-timeout", "120", "postgres", env=env)

    assert up.returncode == 0, up.stderr.decode()
    assert (
        _run(*compose, "exec", "-T", "postgres", "cat", "/proc/1/comm", env=env).stdout.decode().strip() == "postgres"
    )


@pytest.mark.parametrize("name", ["staging", "dev", "test", "e2e"])
def test_the_health_check_asks_over_tcp(name: str) -> None:
    """Production keeps the socket: its volume is not empty, and changing the check recreates its container."""
    compose = yaml.safe_load((DEPLOY / f"docker-compose.{name}.yml").read_text(encoding="utf-8"))
    assert "pg_isready -h 127.0.0.1 " in compose["services"]["postgres"]["healthcheck"]["test"][1]
