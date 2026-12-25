# ruff: noqa: INP001, S101  # loose test of the compose files; deploy/ is not a Python package
"""The composes of development and tests cap memory and swap on every service (spec 870).

Their containers can run on the computer production runs on (docs/project/host-setup.md). A `memswap_limit`
equal to `mem_limit` leaves no swap, and a container without the pair can take the host's memory.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

DEPLOY = Path(__file__).parent


@pytest.mark.parametrize("name", ["test", "dev", "mock"])
def test_every_service_caps_memory_and_swap(name: str) -> None:
    """Each service states `mem_limit` and the same value as `memswap_limit`."""
    compose = yaml.safe_load((DEPLOY / f"docker-compose.{name}.yml").read_text(encoding="utf-8"))
    for service, definition in compose["services"].items():
        assert definition.get("mem_limit"), service
        assert definition.get("memswap_limit") == definition["mem_limit"], service
