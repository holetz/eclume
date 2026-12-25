# ruff: noqa: INP001, S101, S603  # loose test of the deploy scripts; deploy/ is not a Python package
"""The restore rehearsal against a real, throwaway Postgres of the staging compose (spec 797).

`staging.sh rehearse` runs whole, with the fake `docker` of test_backup.py, which hands only the calls to
Postgres to the real daemon, in a project with a random name. The snapshot's roles and dump come from another
throwaway cluster, whose superuser has another password, as production's does.

Every container belongs to a compose project of its own test, with memory and swap capped, so that the
tests can run on the computer production runs on (docs/project/host-setup.md).

Docker missing or unreachable skips, as in deploy/test_redis_aof_reload.py.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import yaml

if TYPE_CHECKING:
    from collections.abc import Iterator

DEPLOY = Path(__file__).parent
# pytest's importlib mode does not put this folder on the path.
_spec = importlib.util.spec_from_file_location("rehearsal_test_backup", DEPLOY / "test_backup.py")
assert _spec
assert _spec.loader
backup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(backup)
host, staging = backup.host, backup.staging  # the fixtures: a fake host, ready for a rehearsal
STAGING = DEPLOY / "docker-compose.staging.yml"
TIMEOUT = 180  # seconds: pulling the pinned image on a cold machine
SLOW_INIT = 6  # seconds the entrypoint keeps its temporary server up: three rounds of the health check
MEMORY = 768 * 1024 * 1024  # of each Postgres, tmpfs included, with no swap on top
LIMITS = {"mem_limit": MEMORY, "memswap_limit": MEMORY}
SCHEMA = """
create role eclume_app nologin;
create role eclume_server login password 'synthetic-runtime';
grant eclume_app to eclume_server;
create table users (id int primary key, name text);
create table recordings (id int primary key, owner int references users, audio_key text, content_hash text);
alter table recordings enable row level security;
create table empty_one (id int);
insert into users select n, E'line\\nbreak \\\\. ' || n from generate_series(1, 7) n;
insert into recordings values (1, 1, 'rec/audio.ogg', 'AUDIO_HASH'), (2, 2, null, null);
"""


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


@pytest.fixture(scope="module")
def snapshot(docker: str, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """`pg/` of a snapshot, as backup.sh writes it, of a cluster with another superuser password."""
    folder = tmp_path_factory.mktemp("pg")
    name = f"eclume-rehearsal-source-{uuid.uuid4().hex[:12]}"
    image = yaml.safe_load(STAGING.read_text(encoding="utf-8"))["services"]["postgres"]["image"]
    service = {
        "image": image,
        "container_name": name,
        "network_mode": "none",
        "tmpfs": ["/var/lib/postgresql/data"],
        "environment": {
            "POSTGRES_USER": "eclume",
            "POSTGRES_PASSWORD": "synthetic-production",
            "POSTGRES_DB": "eclume",
        },
        **LIMITS,
    }
    compose = tmp_path_factory.mktemp("source") / "compose.json"  # outside `folder`, the snapshot's content
    compose.write_text(json.dumps({"services": {"source": service}}), encoding="utf-8")
    source = (docker, "compose", "-p", name, "-f", str(compose))
    try:
        created = _run(*source, "up", "-d")
        assert created.returncode == 0, created.stderr
        deadline = time.monotonic() + 60
        while _run(
            docker, "exec", name, "pg_isready", "-q", "-h", "127.0.0.1", "-U", "eclume", "-d", "eclume"
        ).returncode:
            assert time.monotonic() < deadline, _run(docker, "logs", name).stderr.decode()
            time.sleep(0.2)
        sql = SCHEMA.replace("AUDIO_HASH", backup.AUDIO_HASH)
        schema = _run(docker, "exec", "-i", name, "psql", "-U", "eclume", "-v", "ON_ERROR_STOP=1", stdin=sql)
        assert schema.returncode == 0, schema.stderr
        for file, command in {
            "roles.sql": ("pg_dumpall", "-U", "eclume", "--roles-only"),
            "eclume.dump": ("pg_dump", "-U", "eclume", "-Fc", "eclume"),
        }.items():
            dump = _run(docker, "exec", name, *command)
            assert dump.returncode == 0, dump.stderr
            (folder / file).write_bytes(dump.stdout)
    finally:
        _run(*source, "down", "-v")
    return folder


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
    extra.write_text(yaml.safe_dump({"services": {"postgres": {"volumes": [mount], **LIMITS}}}))
    compose = (docker, "compose", "-p", project, "-f", str(STAGING), "-f", str(extra))
    env = {"ECLUME_ENCRYPTION_KEY": "k"}

    up = _run(*compose, "up", "-d", "--wait", "--wait-timeout", "120", "postgres", env=env)

    assert up.returncode == 0, up.stderr.decode()
    container = _run(*compose, "ps", "-q", "postgres", env=env).stdout.decode().strip()
    limit = _run(docker, "inspect", "-f", "{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}", container)
    assert limit.stdout.decode().split() == [str(MEMORY), str(MEMORY)], limit.stderr.decode()
    assert (
        _run(*compose, "exec", "-T", "postgres", "cat", "/proc/1/comm", env=env).stdout.decode().strip() == "postgres"
    )


def test_the_rehearsal_restores_the_backup_into_a_real_postgres(
    docker: str, project: str, snapshot: Path, staging: backup.Host, tmp_path: Path
) -> None:
    """The network login of `migrate`, with staging's password, works after the roles; every row came back."""
    main = staging.data.parent / "main" / "deploy" / STAGING.name
    main.write_text(STAGING.read_text(encoding="utf-8"), encoding="utf-8")

    limits = tmp_path / "limits.yml"
    limits.write_text(yaml.safe_dump({"services": {"postgres": LIMITS}}), encoding="utf-8")

    r = staging.run(
        "staging.sh",
        "rehearse",
        FAKE_REAL_DOCKER=docker,
        FAKE_REAL_PROJECT=project,
        FAKE_REAL_LIMITS=str(limits),
        FAKE_PG_DIR=str(snapshot),
    )

    assert r.returncode == 0, r.stderr + r.stdout
    detail = staging.state("ensaio")["detalhe"]
    assert "3 tables and 9 rows" in detail
    assert "1 audio files" in detail
    # Nothing of the test's project is left: the script's own `down -v` took the container and the volume.
    label = f"label=com.docker.compose.project={project}"
    assert _run(docker, "ps", "-aq", "--filter", label).stdout == b""
    assert _run(docker, "volume", "ls", "-q", "--filter", label).stdout == b""


@pytest.mark.parametrize("name", ["staging", "dev", "test", "e2e"])
def test_the_health_check_asks_over_tcp(name: str) -> None:
    """Production keeps the socket: its volume is not empty, and changing the check recreates its container."""
    compose = yaml.safe_load((DEPLOY / f"docker-compose.{name}.yml").read_text(encoding="utf-8"))
    assert "pg_isready -h 127.0.0.1 " in compose["services"]["postgres"]["healthcheck"]["test"][1]
