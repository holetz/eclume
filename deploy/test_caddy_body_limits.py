# ruff: noqa: INP001, S101, S603  # loose test of the production compose; deploy/ is not a Python package
"""The edge lets a five-minute dictation through, on its own route alone (spec 774).

Boots the image of `deploy/web.Dockerfile` with the Caddyfile of each compose and an upstream that counts
what it reads. The clip is above the 9 MiB net of the rest of the API, and Caddy's 413 has no problem+json,
so a route left out of the ceiling would only show in a long dictation, in production. Staging has the same
edge: the restore rehearsal runs smoke_prod.py against it, which demands the ceilings and the headers (spec 797).

The container is the only service of a compose project of its own, with memory and swap capped, so that
it can run on the computer production runs on (docs/project/host-setup.md).

Docker missing or unreachable skips, as in deploy/test_redis_aof_reload.py.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from eclume_server.ca import generate

if TYPE_CHECKING:
    from collections.abc import Iterator

DEPLOY = Path(__file__).parent
CLIP = "/api/v1/dictation/transcriptions"
MIB = 1024 * 1024
TIMEOUT = 180  # seconds: pulling the pinned image on a cold machine
MEMORY = 256 * MIB  # production's ECLUME_MEM_CADDY, with no swap on top


def _run(*args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(args, input=stdin, capture_output=True, timeout=TIMEOUT, check=False)


def _require_docker() -> None:
    reason = None
    if shutil.which("docker") is None:
        reason = "no docker binary"
    elif _run("docker", "info").returncode != 0:
        reason = "docker daemon unreachable"
    if reason is None:
        return
    if os.environ.get("ECLUME_TEST_REQUIRE_SERVICES") == "1" and os.environ.get("ECLUME_SKIPS") != "gate":
        pytest.fail(f"ECLUME_TEST_REQUIRE_SERVICES=1 and {reason}")
    pytest.skip(reason)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class _Counts(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        """Answers with how many bytes of body it read."""
        left = size = int(self.headers["Content-Length"])
        while left and (chunk := self.rfile.read(min(left, 65536))):
            left -= len(chunk)
        reply = str(size - left).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *_args: Any) -> None:  # noqa: ANN401
        """Nothing in the test's output."""


@pytest.fixture
def upstream() -> Iterator[int]:
    """The port of a server that counts what the edge passes on."""
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Counts) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server.server_port
        server.shutdown()


def _caddyfile(compose: str, port: int, upstream: int) -> str:
    content: str = yaml.safe_load((DEPLOY / compose).read_text(encoding="utf-8"))["configs"]["caddyfile"]["content"]
    content = re.sub(r"\$\{ECLUME_PUBLIC_HOST[^}]*\}", "127.0.0.1", content).replace("${ECLUME_TLS_CA:-local}", "local")
    content = content.replace("127.0.0.1:8443", f"127.0.0.1:{port}").replace("server:8000", f"127.0.0.1:{upstream}")
    assert "${" not in content, content
    return content


@pytest.fixture(params=["docker-compose.prod.yml", "docker-compose.e2e.yml", "docker-compose.staging.yml"])
def edge(request: pytest.FixtureRequest, tmp_path: Path, upstream: int) -> Iterator[str]:
    """The base URL of the edge booted with that compose's Caddyfile."""
    _require_docker()
    image = re.search(r"^FROM (caddy:\S+)$", (DEPLOY / "web.Dockerfile").read_text(encoding="utf-8"), re.MULTILINE)
    assert image
    port, name = _free_port(), f"eclume-body-limits-{uuid.uuid4().hex[:12]}"
    folder = tmp_path / "caddy"
    generate(folder / "ca", "127.0.0.1", [])
    shutil.copy(DEPLOY / "web.Caddyfile", folder / "spa.caddy")
    (folder / "Caddyfile").write_text(_caddyfile(request.param, port, upstream), encoding="utf-8")
    # The host's network, for the upstream in this process; the admin port moves off a Caddy already there.
    service = {
        "image": image[1],
        "container_name": name,
        "network_mode": "host",
        "environment": {"CADDY_ADMIN": f"127.0.0.1:{_free_port()}"},
        "mem_limit": MEMORY,
        "memswap_limit": MEMORY,
    }
    compose = tmp_path / "compose.json"
    compose.write_text(json.dumps({"services": {"caddy": service}}), encoding="utf-8")
    project = ("docker", "compose", "-p", name, "-f", str(compose))
    try:
        created = _run(*project, "create")
        assert created.returncode == 0, created.stderr
        assert _run("docker", "cp", f"{folder}/.", f"{name}:/etc/caddy/").returncode == 0
        assert _run("docker", "start", name).returncode == 0
        limit = _run("docker", "inspect", "-f", "{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}", name)
        assert limit.stdout.decode().split() == [str(MEMORY), str(MEMORY)], limit.stderr.decode()
        deadline = time.monotonic() + 30
        while _post(f"https://127.0.0.1:{port}{CLIP}", 1)[0] != 200:  # noqa: PLR2004
            assert time.monotonic() < deadline, _run("docker", "logs", name).stderr.decode()
            time.sleep(0.2)
        yield f"https://127.0.0.1:{port}"
    finally:
        _run(*project, "down", "-v")


def _post(url: str, size: int) -> tuple[int, str]:
    """The status of a POST of `size` bytes and the answer; curl reads a refusal sent mid-upload."""
    options = ("-sk", "-H", "Expect:", "-H", "Content-Type: audio/wav", "-w", "\n%{http_code}", "--data-binary", "@-")
    answer = _run("curl", *options, url, stdin=b"x" * size).stdout.decode()
    body, _, status = answer.rpartition("\n")
    return int(status or 0), body


def test_a_five_minute_clip_crosses_the_edge_on_its_own_route_alone(edge: str) -> None:
    """The clip and the server's ceiling pass whole; above the route's own, and on any other route, 413."""
    for size in (9_600_044, 10 * MIB):
        assert _post(edge + CLIP, size) == (200, str(size))
    assert _post(edge + CLIP + "?template_id=1", 10 * MIB)[0] == 200  # noqa: PLR2004
    refused = 413
    assert _post(edge + CLIP, 11 * MIB + 1)[0] == refused
    for other in ("/api/v1/dictation/rewrite", "/api/v1/recordings", CLIP + "/x"):
        assert _post(edge + other, 9 * MIB)[0] == 200, other  # noqa: PLR2004
        assert _post(edge + other, 9 * MIB + 1)[0] == refused, other


def test_the_api_answers_with_the_security_headers_the_smoke_demands(edge: str) -> None:
    """The upstream sets none: they come from the edge, on `/api` too."""
    answer = _run("curl", "-sk", "-D", "-", "-o", "/dev/null", "-H", "Content-Length: 0", "-X", "POST", edge + CLIP)
    headers = dict(line.lower().split(": ", 1) for line in answer.stdout.decode().splitlines() if ": " in line)
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
