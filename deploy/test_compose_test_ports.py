# ruff: noqa: INP001, S101  # loose test of the compose files; deploy/ is not a Python package
"""The ports of the test services stay out of Linux's ephemeral range: the defaults (spec 881) and the gate's (897).

An outgoing connection may hold any port of that range as its source, and `docker compose up` then fails with
`address already in use`.
"""

from __future__ import annotations

import re
from pathlib import Path

DEPLOY = Path(__file__).parent
HARNESS = DEPLOY.parent / "server/tests/eclume_server_testing/harness.py"
EPHEMERAL_START = 32768  # first port of the default net.ipv4.ip_local_port_range
GATE = (DEPLOY / "gate-host.sh").read_text(encoding="utf-8")
GATE_SLOTS = 100  # ECLUME_GATE_SLOTS has no upper limit; far more gates than the host runs at once


def _default_ports(compose: Path) -> dict[int, int]:
    """Host port published for each container port with no variable set.

    Read as text: `docker-compose.cpu.yml` has a `!reset`, which PyYAML does not load.
    """
    published = re.findall(
        r'^ +- "(?:.*:)?(?:\$\{\w+:-)?(\d+)\}?:(\d+)"$', compose.read_text(encoding="utf-8"), re.MULTILINE
    )
    return {int(container): int(host) for host, container in published}


TEST_PORTS = _default_ports(DEPLOY / "docker-compose.test.yml")
# Base port by variable, from `ECLUME_TEST_PG_PORT=$((<base> + SLOT))`.
GATE_BASES = {name: int(base) for name, base in re.findall(r"\b(\w+_PORT)=\$\(\((\d+) \+ SLOT\)\)", GATE)}


def test_the_defaults_are_below_the_ephemeral_range() -> None:
    """No outgoing connection of the machine takes them."""
    assert TEST_PORTS.keys() == {5432, 6379, 9000}
    assert max(TEST_PORTS.values()) < EPHEMERAL_START


def test_no_other_compose_file_publishes_them() -> None:
    """The test services run beside any other project of this repository."""
    others = {
        port
        for compose in DEPLOY.glob("docker-compose.*.yml")
        if compose.name != "docker-compose.test.yml"
        for port in _default_ports(compose).values()
    }
    assert others
    assert not others & set(TEST_PORTS.values())


def test_the_harness_looks_for_the_services_there() -> None:
    """Read from the source: the environment may override the imported values."""
    urls = re.findall(r'"ECLUME_TEST_(\w+)", "[^"]*127\.0\.0\.1:(\d+)', HARNESS.read_text(encoding="utf-8"))
    assert {name: int(port) for name, port in urls} == {
        "DATABASE_URL": TEST_PORTS[5432],
        "REDIS_URL": TEST_PORTS[6379],
        "S3_ENDPOINT": TEST_PORTS[9000],
    }


def test_the_gate_sets_every_port_of_its_compose_files() -> None:
    """A variable left out would publish the default, the same in every slot."""
    composes = re.findall(r"-f deploy/(docker-compose\.\w+\.yml)", GATE)
    assert composes == ["docker-compose.test.yml", "docker-compose.mock.yml"]
    variables = {
        name for compose in composes for name in re.findall(r"\$\{(\w+_PORT):-", (DEPLOY / compose).read_text("utf-8"))
    }
    assert GATE_BASES.keys() == variables


def test_the_gate_ports_are_below_the_ephemeral_range() -> None:
    """In every slot: the slot number is added to the base."""
    assert max(GATE_BASES.values()) + GATE_SLOTS - 1 < EPHEMERAL_START


def test_no_slot_of_the_gate_meets_another_port() -> None:
    """Gates run beside each other and beside every compose project of this repository."""
    default_slots = re.search(r"ECLUME_GATE_SLOTS:-(\d+)", GATE)
    assert default_slots
    assert int(default_slots[1]) <= GATE_SLOTS
    ports = [base + slot for base in GATE_BASES.values() for slot in range(GATE_SLOTS)]
    assert len(set(ports)) == len(ports)
    defaults = {port for compose in DEPLOY.glob("docker-compose.*.yml") for port in _default_ports(compose).values()}
    assert not defaults & set(ports)
