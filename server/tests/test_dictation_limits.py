"""The time limits a dictation crosses, from the API out to the OpenCode plugin.

Each one has to be longer than the one inside it: otherwise the outer one gives up first, the person
reads the wrong reason, and a text that was on its way is lost. They live in four files of three
languages, so only a test that reads them all notices one that moved alone. Contract:
docs/standards/api/dictation.md.
"""

from __future__ import annotations

import re
from itertools import pairwise
from pathlib import Path

from eclume_engines import rpc
from eclume_server.config import Settings

REPO = Path(__file__).resolve().parents[2]
PROTOCOL = "desktop/crates/sync/src/protocol.rs"
PLUGIN = "desktop/opencode-plugin/lib/dictation.js"
# The worst cold load measured in production (spec 774).
SLOWEST_LOAD_S = 95


def _seconds(path: str, pattern: str) -> float:
    found = re.findall(pattern, (REPO / path).read_text(encoding="utf-8"), re.MULTILINE)
    assert len(found) == 1, f"{path}: {pattern!r} matched {len(found)} times"
    return float(found[0])


def _api_wait() -> float:
    return float(Settings.model_fields["dictation_asr_timeout_s"].default)


def test_each_limit_outlives_the_one_inside_it():
    chain = {
        "slowest load": SLOWEST_LOAD_S,
        "API": _api_wait(),
        "desktop HTTP client": _seconds(
            PROTOCOL, r"^const DICTATION_TIMEOUT: Duration = Duration::from_secs\((\d+)\);"
        ),
        "OpenCode host": _seconds(PLUGIN, r"^const TIMEOUT_SECONDS = (\d+)$"),
        "OpenCode plugin": _seconds(PLUGIN, r"^const ANSWER_TIMEOUT_SECONDS = (\d+)$"),
    }
    assert all(inner < outer for inner, outer in pairwise(chain.values())), chain


def test_a_message_claimed_by_one_listener_stays_claimed_while_the_api_waits():
    assert _api_wait() < rpc.CLAIM_TTL_S


def test_the_warm_up_process_outlives_its_own_request():
    request = _seconds(PROTOCOL, r"^const WARM_UP_TIMEOUT: Duration = Duration::from_secs\((\d+)\);")
    assert request < _seconds(PLUGIN, r"^const WARM_UP_TIMEOUT_SECONDS = (\d+)$")
