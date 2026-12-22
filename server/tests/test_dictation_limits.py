"""The limits a dictation crosses, from the microphone to the GPU worker: seconds of speech, bytes and waits.

Each wait has to be longer than the one inside it: otherwise the outer one gives up first, the person
reads the wrong reason, and a text that was on its way is lost. The clip a client may record has to fit
every ceiling on its way: otherwise five minutes of speech end in a refusal. They live in a dozen files
of five languages, so only a test that reads them all notices one that moved alone. Contract:
docs/standards/api/dictation.md.
"""

from __future__ import annotations

import re
from itertools import pairwise
from pathlib import Path

import pytest
import yaml

from eclume_engines import rpc
from eclume_server.config import Settings
from eclume_server.context import CLIPS_AT_ONCE
from eclume_server.dictation import CLIPS_IN_MEMORY, REWRITE_MAX_S
from eclume_server.limits import DICTATION_AUDIO_LIMIT

REPO = Path(__file__).resolve().parents[2]
PROTOCOL = "desktop/crates/sync/src/protocol.rs"
PLUGIN = "desktop/opencode-plugin/lib/dictation.js"
WORKER = "worker-gpu/src/eclume_worker"
PRODUCTION = "deploy/docker-compose.prod.yml"
MIB = 1024 * 1024
# The worst cold load measured in production (spec 774).
SLOWEST_LOAD_S = 95
# 16 kHz, mono, 16 bits, and the header of a WAV: what every client sends.
WAV_BYTES_PER_S, WAV_HEADER = 32_000, 44
# The OpenCode host clamps a capture to this (v2.6.6).
OPENCODE_MAX_CAPTURE_S = 600


def _number(path: str, pattern: str) -> float:
    found = re.findall(pattern, (REPO / path).read_text(encoding="utf-8"), re.MULTILINE)
    assert len(found) == 1, f"{path}: {pattern!r} matched {len(found)} times"
    return float(found[0].replace("_", ""))


def _api_wait() -> float:
    return float(Settings.model_fields["dictation_asr_timeout_s"].default)


def _clip_seconds() -> dict[str, float]:
    return {
        "desktop app": _number(
            "desktop/crates/dictation/src/clip.rs", r"^pub const MAX_CLIP: Duration = Duration::from_secs\((\d+)\);"
        ),
        "OpenCode plugin": _number(PLUGIN, r"^const MAX_SECONDS = (\d+)$"),
        "GPU worker": _number(f"{WORKER}/dictation.py", r"^MAX_CLIP_S = (\d+)$"),
    }


def _longest_taken() -> float:
    return max(_clip_seconds().values()) + _number(f"{WORKER}/dictation.py", r"^TOLERANCE_S = ([\d.]+)$")


def _production_bytes(pattern: str) -> float:
    return _number(PRODUCTION, pattern) * MIB


def test_every_client_and_the_worker_agree_on_five_minutes():
    clips = _clip_seconds()
    assert set(clips.values()) == {300}, clips
    assert clips["OpenCode plugin"] <= OPENCODE_MAX_CAPTURE_S
    # The app ends the clip; the extension's watchdog is for the app that did not.
    watchdog = _number("desktop/gnome-extension/lib/hold.js", r"^export const WATCHDOG_MS = ([\d_]+)\b")
    assert watchdog > clips["desktop app"] * 1000


@pytest.mark.parametrize("compose", [PRODUCTION, "deploy/docker-compose.e2e.yml"])
def test_the_longest_clip_fits_every_ceiling_on_its_way(compose: str):
    """The worker takes a few seconds more than the clients record, and those have to get to it."""
    longest = _longest_taken()
    binary = _number(
        "desktop/src-tauri/src/dictate_cli.rs", r"^pub const MAX_AUDIO_BYTES: usize = (\d+) \* 1024 \* 1024;"
    )
    edge = _number(
        compose, r"handle /api/v1/dictation/transcriptions \{\n(?:\s*#.*\n)*\s*request_body \{\n\s*max_size (\d+)MiB$"
    )
    assert WAV_HEADER + longest * WAV_BYTES_PER_S <= DICTATION_AUDIO_LIMIT
    assert binary * MIB == DICTATION_AUDIO_LIMIT
    # Above the server's, which answers with a reason.
    assert edge * MIB > DICTATION_AUDIO_LIMIT


def test_redis_holds_the_clips_nobody_read_yet_and_still_writes_the_queue():
    """By size alone: a cold load spends time, and the default's limit of 60 s dropped the worker's subscription."""
    unread = _production_bytes(r"^\s*client-output-buffer-limit pubsub (\d+)mb 0 0$")
    memory = _production_bytes(r"^\s*maxmemory \$\{ECLUME_REDIS_MAXMEMORY:-(\d+)mb\}$")
    assert unread > 6 * DICTATION_AUDIO_LIMIT
    # A clip on its way is in Redis twice, as the request it read and as the message it hands over.
    assert unread + 2 * CLIPS_AT_ONCE * DICTATION_AUDIO_LIMIT < memory


def test_the_clips_the_api_holds_fit_its_container():
    """Reading a body and packing it for Redis each take a copy, one clip at a time or two."""
    container = _production_bytes(r"^\s*mem_limit: \$\{ECLUME_MEM_SERVER:-(\d+)m\}$")
    assert container > 2 * CLIPS_IN_MEMORY


def test_the_clip_and_its_converted_copy_fit_the_workers_shared_memory():
    """Docker gives a container 64 MB of /dev/shm unless the compose says otherwise."""
    worker = yaml.safe_load((REPO / PRODUCTION).read_text(encoding="utf-8"))["services"]["worker-gpu"]
    assert "shm_size" not in worker, "count with its value here"
    converted = WAV_HEADER + (_longest_taken() + 1) * WAV_BYTES_PER_S
    assert DICTATION_AUDIO_LIMIT + converted < 64 * MIB


def test_the_worker_keeps_the_model_for_the_longest_clip_and_a_deploy_lets_it_finish():
    longest = max(_clip_seconds().values())
    assert _number(f"{WORKER}/jobs.py", r"^WARM_HOLD_S = ([\d.]+)$") > longest
    drain = _number(f"{WORKER}/worker.py", r"^DICTATION_DRAIN_S = ([\d.]+)$")
    grace = _number(PRODUCTION, r"^\s*stop_grace_period: (\d+)m\b") * 60
    assert _api_wait() <= drain < grace


def test_the_rewrite_of_a_long_text_ends_before_the_client_gives_up():
    client = _number(PROTOCOL, r"^const DICTATION_TIMEOUT: Duration = Duration::from_secs\((\d+)\);")
    assert Settings.model_fields["dictation_rewrite_timeout_s"].default < REWRITE_MAX_S < client


def test_each_limit_outlives_the_one_inside_it():
    chain = {
        "slowest load": SLOWEST_LOAD_S,
        "API": _api_wait(),
        "desktop HTTP client": _number(PROTOCOL, r"^const DICTATION_TIMEOUT: Duration = Duration::from_secs\((\d+)\);"),
        "OpenCode host": _number(PLUGIN, r"^const TIMEOUT_SECONDS = (\d+)$"),
        "OpenCode plugin": _number(PLUGIN, r"^const ANSWER_TIMEOUT_SECONDS = (\d+)$"),
    }
    assert all(inner < outer for inner, outer in pairwise(chain.values())), chain


def test_a_message_claimed_by_one_listener_stays_claimed_while_the_api_waits():
    assert _api_wait() < rpc.CLAIM_TTL_S


def test_the_warm_up_process_outlives_its_own_request():
    request = _number(PROTOCOL, r"^const WARM_UP_TIMEOUT: Duration = Duration::from_secs\((\d+)\);")
    assert request < _number(PLUGIN, r"^const WARM_UP_TIMEOUT_SECONDS = (\d+)$")
