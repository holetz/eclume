"""Dictation: templates, the synchronous transcription and the rewrite (holetz/eclume#433).

End to end through the real Redis: the API publishes, a fake GPU worker answers on the GPU channel and
the real rewrite listener of the CPU worker answers with fake agents.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest
import redis as redis_sync
from redis.asyncio import Redis
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import create_async_engine

from eclume_engines import rpc
from eclume_server import dictation
from eclume_server.agents import base as codes
from eclume_server.agents.base import ProviderError
from eclume_server.agents.prompting import REWRITE_SYSTEM
from eclume_server.db.session import make_engine
from eclume_server.limits import DICTATION_AUDIO_LIMIT
from eclume_server.queue import GPU_HEALTH_KEY
from eclume_server_testing.api import override_quotas
from eclume_server_testing.fakes import FakeAgents
from eclume_server_testing.harness import DATABASE_URL, migrate, run

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from fastapi.testclient import TestClient

    from eclume_server.config import Settings
    from eclume_server.context import AppContext
    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

TRANSCRIPTIONS = "/api/v1/dictation/transcriptions"
TEMPLATES = "/api/v1/dictation/templates"
REWRITE = "/api/v1/dictation/rewrite"
WARM_UP = "/api/v1/dictation/warm-up"
CLIP = b"OggS" + b"\x01" * 2000
WAV = {"content-type": "audio/wav"}
SAID = "manda pro time que a reunião mudou"
PROVIDER = {"name": "Claude (servidor)", "kind": "claude-cli", "model": "sonnet"}


@dataclass
class Gpu:
    """The fake GPU worker: records the requests and answers `reply`."""

    reply: dict[str, Any] = field(
        default_factory=lambda: {"ok": True, "text": SAID, "language": "pt", "duration_ms": 4200}
    )
    calls: list[tuple[dict[str, Any], bytes]] = field(default_factory=list)
    warmed: list[dict[str, Any]] = field(default_factory=list)

    async def warm_up(self, header: dict[str, Any], body: bytes) -> dict[str, Any]:
        """Take a warm-up."""
        assert body == b""
        self.warmed.append(header["options"])
        return {}

    async def handle(self, header: dict[str, Any], body: bytes) -> dict[str, Any]:
        """Answer a GPU request."""
        self.calls.append((header["options"], body))
        return self.reply


@contextlib.contextmanager
def listening(settings: Settings, *, gpu: Gpu | None = None, agents: FakeAgents | None = None) -> Iterator[None]:
    """Run the given listeners in a thread, over the session's Redis, until the block ends."""
    ready, stop = threading.Event(), threading.Event()

    async def main() -> None:
        redis = Redis.from_url(settings.redis_url)
        engine = make_engine(settings.database_url)
        done = asyncio.Event()
        tasks: list[asyncio.Task[None]] = []
        channels = []
        rewrites = None
        try:
            if gpu is not None:
                served = {dictation.ASR_CHANNEL: gpu.handle, dictation.WARM_UP_CHANNEL: gpu.warm_up}
                for channel, handler in served.items():
                    tasks.append(asyncio.create_task(rpc.serve(redis, channel, handler, stop=done)))
                    channels.append(channel)
            if agents is not None:
                ctx = {"redis": redis, "engine": engine, "settings": settings, "provider_factory": agents}
                rewrites = dictation.RewriteListener(ctx)
                channels.append(dictation.REWRITE_CHANNEL)
            while not all(count for _, count in await redis.pubsub_numsub(*channels)):  # noqa: ASYNC110 — polls Redis
                await asyncio.sleep(0.02)
            ready.set()
            await asyncio.to_thread(stop.wait)
        finally:
            done.set()
            await asyncio.gather(*tasks)
            if rewrites is not None:
                await rewrites.close()
            await redis.aclose()
            await engine.dispose()

    thread = threading.Thread(target=lambda: asyncio.run(main()))
    thread.start()
    try:
        assert ready.wait(10), "the listeners did not subscribe"
        yield
    finally:
        stop.set()
        thread.join(30)


@pytest.fixture
def member(make_user: Callable[..., Account]) -> Account:
    return make_user()


@pytest.fixture
def api(admin: Api, member: Account, as_user: Callable[[Account], Api]) -> Api:
    """A user's session on a platform with a provider that holds the `dictation` purpose."""
    created = admin.post("/api/v1/admin/agent-providers", json={**PROVIDER, "used_for": ["dictation"]})
    assert created.status_code == 201, created.text
    return as_user(member)


def _templates(api: Api, **headers: str) -> list[dict[str, Any]]:
    response = api.get(TEMPLATES, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _agent_requests(api: Api) -> int:
    return api.get("/api/v1/me/usage").json()["usage"]["agent_requests_24h"]


def test_defaults_are_seeded_once_in_the_account_locale(api: Api):
    assert api.patch("/api/v1/me/locale", json={"locale": "pt-BR"}).status_code == 200
    seeded = _templates(api)
    assert [(t["name"], t["shortcut"], t["position"]) for t in seeded] == [
        ("E-mail corporativo", 2, 0),
        ("Prompt para uma LLM", 3, 1),
    ]
    assert _templates(api) == seeded
    for template in seeded:
        assert api.delete(f"{TEMPLATES}/{template['id']}").status_code == 204
    assert _templates(api) == []


def test_defaults_follow_accept_language_and_leave_a_taken_shortcut(api: Api):
    mine = api.post(TEMPLATES, json={"name": "Mine", "instruction": "Shorten it.", "shortcut": 2})
    assert mine.status_code == 201, mine.text
    names = [(t["name"], t["shortcut"]) for t in _templates(api, **{"Accept-Language": "en-US"})]
    assert names == [("Mine", 2), ("Corporate e-mail", None), ("Prompt for an LLM", 3)]


def test_template_crud_and_shortcut_conflicts(api: Api):
    first, second = _templates(api)
    created = api.post(TEMPLATES, json={"name": " Ata ", "instruction": "Em tópicos.", "shortcut": 4})
    assert created.status_code == 201, created.text
    assert (created.json()["name"], created.json()["position"]) == ("Ata", 2)
    taken = api.post(TEMPLATES, json={"name": "Outra", "instruction": "x", "shortcut": first["shortcut"]})
    assert (taken.status_code, taken.json()["code"]) == (409, "shortcut_taken")
    url = f"{TEMPLATES}/{second['id']}"
    taken = api.patch(url, json={"shortcut": 4})
    assert (taken.status_code, taken.json()["code"]) == (409, "shortcut_taken")
    changed = api.patch(url, json={"shortcut": None, "name": "Prompt"})
    assert (changed.json()["shortcut"], changed.json()["name"]) == (None, "Prompt")
    for body in ({}, {"name": None}, {"name": "  "}, {"shortcut": 1}, {"outro": 1}):
        assert api.patch(url, json=body).status_code == 422, body
    for body in ({"name": "a"}, {"name": " ", "instruction": "x"}, {"name": "a", "instruction": "x" * 4001}):
        assert api.post(TEMPLATES, json=body).status_code == 422, body


def test_template_ceiling(api: Api, services: Services, member: Account):
    async def fill(conn: Any) -> None:  # noqa: ANN401
        await conn.execute(
            text(
                "INSERT INTO dictation_templates (owner_id, name, instruction, position) "
                "SELECT :owner, 'n' || n, 'i', n FROM generate_series(1, 50) n"
            ),
            {"owner": member.user_id},
        )

    run(services.sql(fill))
    over = api.post(TEMPLATES, json={"name": "a", "instruction": "x"})
    assert (over.status_code, over.json()["code"]) == (409, "conflict")


def test_templates_belong_to_their_account_and_follow_the_scopes(
    api: Api, make_user: Callable[..., Account], as_user: Callable[[Account], Api]
):
    template = _templates(api)[0]
    stranger = as_user(make_user())
    url = f"{TEMPLATES}/{template['id']}"
    assert stranger.patch(url, json={"name": "x"}).status_code == 404
    assert stranger.delete(url).status_code == 404
    assert stranger.post(REWRITE, json={"template_id": template["id"], "text": "a"}).status_code == 404
    assert template["id"] not in {item["id"] for item in _templates(stranger)}
    reader = api.pat("recordings:read")
    assert len(_templates(reader)) == 2
    assert reader.post(TEMPLATES, json={"name": "a", "instruction": "x"}).status_code == 403
    assert reader.post(TRANSCRIPTIONS, content=CLIP, headers=WAV).status_code == 403
    assert api.pat("people:read").get(TEMPLATES).status_code == 403


def test_transcribes_with_the_account_language_and_vocabulary_and_stores_nothing(
    api: Api, services: Services, member: Account
):
    api.patch("/api/v1/me/transcription", json={"language": "pt-BR"})
    assert api.post("/api/v1/people", json={"name": "Fulana Teste"}).status_code == 201
    gpu = Gpu()
    with listening(services.settings, gpu=gpu):
        response = api.pat("recordings:write").post(TRANSCRIPTIONS, content=CLIP, headers=WAV)
        assert response.status_code == 200, response.text
        api.patch("/api/v1/me/transcription", json={"language": "auto"})
        assert api.post(TRANSCRIPTIONS, content=CLIP, headers=WAV).status_code == 200
    body = response.json()
    assert body.pop("processing_ms") >= 0
    assert body == {
        "text": SAID,
        "language": "pt",
        "duration_ms": 4200,
        "template_id": None,
        "rewritten_text": None,
        "rewrite_error": None,
    }
    (options, audio), (automatic, _) = gpu.calls
    assert audio == CLIP
    assert options["language"] == "pt"
    assert automatic["language"] is None
    assert options["vocabulary"] == ["Fulana Teste"]
    assert set(options) == {"engine", "language", "model", "compute_type", "endpoint_url", "vocabulary"}

    async def count(conn: Any) -> int:  # noqa: ANN401
        query = text("SELECT count(*) FROM recordings WHERE owner_id = :owner")
        return (await conn.execute(query, {"owner": member.user_id})).scalar_one()

    assert run(services.sql(count)) == 0


@pytest.mark.parametrize(
    ("error_code", "status", "code"),
    [
        ("audio_decode_failed", 415, "unsupported_media_type"),
        ("audio_too_long", 422, "audio_too_long"),
        ("engine_busy", 503, "dictation_unavailable"),
        ("asr_failed", 503, "dictation_unavailable"),
    ],
)
def test_gpu_failures_become_problems(api: Api, services: Services, error_code: str, status: int, code: str):
    with listening(services.settings, gpu=Gpu(reply={"ok": False, "error_code": error_code})):
        response = api.post(TRANSCRIPTIONS, content=CLIP, headers=WAV)
    assert (response.status_code, response.json()["code"]) == (status, code)


def test_without_a_gpu_worker_the_answer_is_immediate_503(api: Api):
    response = api.post(TRANSCRIPTIONS, content=CLIP, headers=WAV)
    assert (response.status_code, response.json()["code"]) == (503, "dictation_unavailable")


def test_refuses_what_is_not_a_short_clip(api: Api, client: TestClient):
    del client
    for content, headers in ((CLIP, {"content-type": "application/octet-stream"}), (b"", WAV)):
        response = api.post(TRANSCRIPTIONS, content=content, headers=headers)
        assert response.status_code == 415, response.text
    large = api.post(TRANSCRIPTIONS, content=b"x" * (DICTATION_AUDIO_LIMIT + 1), headers=WAV)
    assert (large.status_code, large.json()["code"]) == (413, "payload_too_large")
    unknown = api.post(f"{TRANSCRIPTIONS}?template_id={'0' * 32}", content=CLIP, headers=WAV)
    assert unknown.status_code == 404


def test_a_clip_above_the_default_body_ceiling_is_accepted(api: Api, services: Services):
    gpu = Gpu()
    # Five minutes of 16 kHz mono 16-bit WAV, with a little to spare.
    assert DICTATION_AUDIO_LIMIT > 44 + 300 * 32_000
    clip = b"x" * DICTATION_AUDIO_LIMIT
    with listening(services.settings, gpu=gpu):
        assert api.post(TRANSCRIPTIONS, content=clip, headers=WAV).status_code == 200
    assert len(gpu.calls[0][1]) == DICTATION_AUDIO_LIMIT


def test_out_of_gpu_minutes_is_403(api: Api, services: Services):
    override_quotas(services, api, {"gpu_minutes_24h": 0})
    response = api.post(TRANSCRIPTIONS, content=CLIP, headers=WAV)
    assert (response.status_code, response.json()["quota"]) == (403, "gpu_minutes_24h")


def test_transcribes_and_rewrites_in_one_request(api: Api, services: Services):
    template = _templates(api)[0]
    agents = FakeAgents(replies={"summaries": ["  Prezados, a reunião mudou.  "]})
    with listening(services.settings, gpu=Gpu(), agents=agents):
        response = api.post(f"{TRANSCRIPTIONS}?template_id={template['id']}", content=CLIP, headers=WAV)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["text"], body["rewritten_text"]) == (SAID, "Prezados, a reunião mudou.")
    assert (body["template_id"], body["rewrite_error"]) == (template["id"], None)
    [(config, system, prompt)] = agents.calls
    assert (config.name, system) == (PROVIDER["name"], REWRITE_SYSTEM)
    assert template["instruction"] in prompt
    assert SAID in prompt
    assert _agent_requests(api) == 1


def test_silence_is_not_rewritten(api: Api, services: Services):
    template = _templates(api)[0]
    gpu = Gpu(reply={"ok": True, "text": " ", "language": "pt", "duration_ms": 900})
    with listening(services.settings, gpu=gpu):
        body = api.post(f"{TRANSCRIPTIONS}?template_id={template['id']}", content=CLIP, headers=WAV).json()
    assert (body["text"], body["rewritten_text"], body["rewrite_error"]) == ("", None, None)
    assert _agent_requests(api) == 0


def test_a_character_that_cannot_be_encoded_does_not_cost_the_dictation(api: Api, services: Services):
    url = f"{TRANSCRIPTIONS}?template_id={_templates(api)[0]['id']}"
    bad = "\x00\ud83d"
    gpu = Gpu(
        reply={"ok": True, "text": f"{bad} manda{bad} \ufffe\U0001f600", "language": f"pt{bad}", "duration_ms": 9}
    )
    agents = FakeAgents(replies={"summaries": [f"Preza{bad}dos."]})
    with listening(services.settings, gpu=gpu, agents=agents):
        response = api.post(url, content=CLIP, headers=WAV)
        gpu.reply = {**gpu.reply, "text": bad}
        nothing = api.post(url, content=CLIP, headers=WAV)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["text"], body["language"]) == ("manda \ufffe\U0001f600", "pt")
    assert (body["rewritten_text"], body["rewrite_error"]) == ("Prezados.", None)
    # The text that went to be rewritten is the clean one, and one with nothing left is silence.
    [(_, _, prompt)] = agents.calls
    assert "manda \ufffe\U0001f600" in prompt
    assert (nothing.status_code, nothing.json()["text"], nothing.json()["rewritten_text"]) == (200, "", None)


@pytest.mark.parametrize(
    ("provider_code", "status", "code"),
    [
        (codes.PROVIDER_UNAVAILABLE, 502, "rewrite_failed"),
        (codes.PROVIDER_NOT_CONFIGURED, 503, "rewrite_unavailable"),
    ],
)
def test_a_failed_rewrite_is_refunded_and_keeps_the_raw_text(
    api: Api, services: Services, provider_code: str, status: int, code: str
):
    template = _templates(api)[0]
    agents = FakeAgents(errors=[ProviderError(provider_code, "x"), ProviderError(provider_code, "x")])
    with listening(services.settings, gpu=Gpu(), agents=agents):
        alone = api.post(REWRITE, json={"template_id": template["id"], "text": "oi"})
        combined = api.post(f"{TRANSCRIPTIONS}?template_id={template['id']}", content=CLIP, headers=WAV)
    assert (alone.status_code, alone.json()["code"]) == (status, code)
    assert combined.status_code == 200, combined.text
    assert (combined.json()["text"], combined.json()["rewritten_text"]) == (SAID, None)
    assert combined.json()["rewrite_error"] == code
    assert _agent_requests(api) == 0


def test_rewrite(api: Api, services: Services):
    template = _templates(api)[0]
    with listening(services.settings, agents=FakeAgents(replies={"summaries": ["Prezados."]})):
        response = api.post(REWRITE, json={"template_id": template["id"], "text": "oi pessoal"})
    assert response.json() == {"template_id": template["id"], "text": "Prezados."}
    assert _agent_requests(api) == 1
    for body in ({"template_id": template["id"], "text": " "}, {"template_id": template["id"], "text": "x" * 20001}):
        assert api.post(REWRITE, json=body).status_code == 422


def test_a_database_that_refuses_the_connection_keeps_the_text_and_is_not_called_redis(
    api: Api, services: Services, client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    template = _templates(api)[0]
    nowhere = make_url(services.settings.database_url).set(port=1)
    closed = make_engine(nowhere.render_as_string(hide_password=False))

    class LosesTheDatabase(Gpu):
        async def handle(self, header: dict[str, Any], body: bytes) -> dict[str, Any]:
            monkeypatch.setattr(client.app.state.ctx, "engine", closed)
            return await super().handle(header, body)

    with listening(services.settings, gpu=LosesTheDatabase()):
        response = api.post(f"{TRANSCRIPTIONS}?template_id={template['id']}", content=CLIP, headers=WAV)
    assert response.status_code == 200, response.text
    assert (response.json()["text"], response.json()["rewrite_error"]) == (SAID, "rewrite_unavailable")
    [line] = [record.getMessage() for record in caplog.records if "rewrite unavailable" in record.getMessage()]
    assert "Connect" in line
    assert "Redis" not in line


def test_rewrite_without_listener_or_provider_or_quota(api: Api, admin: Api, services: Services):
    template = _templates(api)[0]
    body = {"template_id": template["id"], "text": "oi"}
    silent = api.post(REWRITE, json=body)
    assert (silent.status_code, silent.json()["code"]) == (503, "rewrite_unavailable")
    assert _agent_requests(api) == 0
    override_quotas(services, api, {"agent_requests_24h": 0})
    over = api.post(REWRITE, json=body)
    assert (over.status_code, over.json()["quota"]) == (403, "agent_requests_24h")
    [provider] = admin.get("/api/v1/admin/agent-providers").json()["items"]
    assert admin.delete(f"/api/v1/admin/agent-providers/{provider['id']}").status_code == 204
    missing = api.post(REWRITE, json=body)
    assert (missing.status_code, missing.json()["code"]) == (503, "rewrite_unavailable")


def test_requests_per_minute_are_limited(api: Api, services: Services, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(services.settings, "dictation_requests_per_minute", 2)
    statuses = [api.post(TRANSCRIPTIONS, content=CLIP, headers=WAV).status_code for _ in range(3)]
    assert statuses == [503, 503, 429]


def test_a_clip_that_would_not_fit_in_memory_is_refused_at_once(
    api: Api, services: Services, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """A clip waits for up to 300 s in the API: without a ceiling, one account could fill its container."""
    monkeypatch.setattr(dictation, "CLIPS_IN_MEMORY", len(CLIP) + 10)
    ctx = client.app.state.ctx
    arrived, release = threading.Event(), threading.Event()

    class Slow(Gpu):
        async def handle(self, header: dict[str, Any], body: bytes) -> dict[str, Any]:
            arrived.set()
            await asyncio.to_thread(release.wait, 10)
            return await super().handle(header, body)

    answers: list[Any] = []
    with listening(services.settings, gpu=Slow()):
        first = threading.Thread(
            target=lambda: answers.append(api.post(TRANSCRIPTIONS, content=CLIP, headers=WAV)), daemon=True
        )
        first.start()
        assert arrived.wait(5)
        assert ctx.clip_bytes == len(CLIP)
        second = api.post(TRANSCRIPTIONS, content=CLIP, headers=WAV)
        assert (second.status_code, second.json()["code"]) == (503, "dictation_unavailable")
        assert "Too many" in second.json()["detail"]
        # Without a declared size, it counts as the largest.
        chunked = api.post(TRANSCRIPTIONS, content=iter([b"OggS"]), headers=WAV)
        assert chunked.status_code == 503
        release.set()
        first.join(5)
        assert [answer.status_code for answer in answers] == [200]
        assert ctx.clip_bytes == 0
        assert api.post(TRANSCRIPTIONS, content=CLIP, headers=WAV).status_code == 200


def test_the_clip_leaves_the_memory_before_its_rewrite(
    api: Api, services: Services, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    held: list[int] = []

    async def rewrite(ctx: AppContext, *_args: object) -> str:
        held.append(ctx.clip_bytes)
        return "Pronto."

    monkeypatch.setattr(dictation, "rewrite", rewrite)
    template = api.get(TEMPLATES).json()["items"][0]["id"]
    with listening(services.settings, gpu=Gpu()):
        answer = api.post(f"{TRANSCRIPTIONS}?template_id={template}", content=CLIP, headers=WAV)
    assert (answer.json()["rewritten_text"], held) == ("Pronto.", [0])
    assert client.app.state.ctx.clip_bytes == 0


# --- the model that is not loaded, and the worker that restarts ---------------------------------------

BEAT = {"engine": "whisperx-local", "models": "[]", "busy": "0"}
ASR = {"name": "large-v3-turbo", "kind": "asr", "loaded_at": "2026-12-22T12:00:00Z", "vram_mb": 2210}


@pytest.fixture
def keys(services: Services) -> Iterator[redis_sync.Redis]:
    """The worker's keys, gone before and after the test."""
    client = redis_sync.Redis.from_url(services.settings.redis_url, decode_responses=True)
    names = (GPU_HEALTH_KEY, dictation.RESTARTING_KEY, dictation.PENDING_WARM_UP_KEY)
    client.delete(*names)
    yield client
    client.delete(*names)
    client.close()


def _warm_up(api: Api) -> str:
    response = api.post(WARM_UP)
    assert response.status_code == 202, response.text
    return response.json()["model"]


def _settled(seen: list[Any], count: int) -> list[Any]:
    """`seen` once it holds `count` items, and nothing more came right after."""
    deadline = time.monotonic() + 5
    while len(seen) < count and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.1)
    return seen


def test_a_warm_up_loads_the_model_without_a_name_and_only_once_until_a_dictation(
    api: Api, services: Services, keys: redis_sync.Redis
):
    assert api.post("/api/v1/people", json={"name": "Fulana Teste"}).status_code == 201
    api.patch("/api/v1/me/transcription", json={"language": "pt-BR"})
    keys.hset(GPU_HEALTH_KEY, mapping=BEAT)
    gpu = Gpu()
    with listening(services.settings, gpu=gpu):
        assert [_warm_up(api), _warm_up(api)] == ["loading", "loading"]
        assert len(_settled(gpu.warmed, 1)) == 1, "the first one was followed by no dictation"
        assert api.post(TRANSCRIPTIONS, content=CLIP, headers=WAV).status_code == 200
        assert _warm_up(api) == "loading"
        assert len(_settled(gpu.warmed, 2)) == 2
    assert gpu.warmed[0]["language"] == "pt"
    assert set(gpu.warmed[0]) == {"engine", "language", "model", "compute_type", "endpoint_url"}
    assert gpu.warmed[0] == {key: value for key, value in gpu.calls[0][0].items() if key != "vocabulary"}


def test_a_failed_dictation_does_not_pay_for_a_warm_up(api: Api, services: Services, keys: redis_sync.Redis):
    keys.hset(GPU_HEALTH_KEY, mapping=BEAT)
    gpu = Gpu(reply={"ok": False, "error_code": "audio_decode_failed"})
    with listening(services.settings, gpu=gpu):
        _warm_up(api)
        assert api.post(TRANSCRIPTIONS, content=CLIP, headers=WAV).status_code == 415
        _warm_up(api)
        assert len(_settled(gpu.warmed, 1)) == 1


def test_a_warm_up_of_an_engine_without_a_model_does_nothing(api: Api, services: Services, keys: redis_sync.Redis):
    gpu = Gpu()
    with listening(services.settings, gpu=gpu):
        keys.hset(GPU_HEALTH_KEY, mapping=BEAT | {"engine": "cpu"})
        assert _warm_up(api) == "ready"
        keys.hset(GPU_HEALTH_KEY, mapping=BEAT | {"models": json.dumps([ASR | {"kind": "alignment"}])})
        assert _warm_up(api) == "loading"
        assert len(_settled(gpu.warmed, 1)) == 1


def test_a_warm_up_of_a_loaded_model_asks_the_worker_to_keep_it_once(
    api: Api, services: Services, keys: redis_sync.Redis
):
    keys.hset(GPU_HEALTH_KEY, mapping=BEAT | {"models": json.dumps([ASR])})
    gpu = Gpu()
    with listening(services.settings, gpu=gpu):
        assert [_warm_up(api), _warm_up(api)] == ["ready", "ready"]
        assert len(_settled(gpu.warmed, 1)) == 1, "no dictation followed the first one"


def test_a_warm_up_without_a_worker_says_so_and_waits_for_nothing(api: Api, keys: redis_sync.Redis):
    assert _warm_up(api) == "unavailable"
    assert not keys.exists(dictation.PENDING_WARM_UP_KEY)


def test_a_worker_from_before_the_warm_up_is_left_alone(api: Api, keys: redis_sync.Redis):
    keys.hset(GPU_HEALTH_KEY, mapping=BEAT)
    assert _warm_up(api) == "loading"
    assert not keys.exists(dictation.PENDING_WARM_UP_KEY)


def test_a_warm_up_during_a_restart_waits_for_the_new_process_without_a_name(api: Api, keys: redis_sync.Redis):
    assert api.post("/api/v1/people", json={"name": "Fulana Teste"}).status_code == 201
    keys.set(dictation.RESTARTING_KEY, 1, ex=60)
    assert _warm_up(api) == "loading"
    pending = keys.get(dictation.PENDING_WARM_UP_KEY)
    assert "Fulana" not in pending
    assert set(json.loads(pending)) == {"engine", "language", "model", "compute_type", "endpoint_url"}
    assert 0 < keys.ttl(dictation.PENDING_WARM_UP_KEY) <= dictation.PENDING_WARM_UP_TTL_S


def test_warm_ups_have_the_dictation_limits_and_never_take_its_slot(
    api: Api, services: Services, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(services.settings, "dictation_requests_per_minute", 2)
    assert [api.post(WARM_UP).status_code for _ in range(3)] == [202, 202, 429]
    assert api.post(TRANSCRIPTIONS, content=CLIP, headers=WAV).status_code == 503, "not 429"
    assert api.pat("recordings:read").post(WARM_UP).status_code == 403


def test_a_warm_up_out_of_gpu_minutes_is_403(api: Api, services: Services, keys: redis_sync.Redis):
    keys.hset(GPU_HEALTH_KEY, mapping=BEAT)
    override_quotas(services, api, {"gpu_minutes_24h": 0})
    response = api.post(WARM_UP)
    assert (response.status_code, response.json()["quota"]) == (403, "gpu_minutes_24h")


def test_a_dictation_waits_for_a_worker_that_is_restarting(api: Api, services: Services, keys: redis_sync.Redis):
    keys.set(dictation.RESTARTING_KEY, 1, ex=60)
    answers: list[Any] = []
    request = threading.Thread(
        target=lambda: answers.append(api.post(TRANSCRIPTIONS, content=CLIP, headers=WAV)), daemon=True
    )
    request.start()
    request.join(1.5)
    assert request.is_alive(), "nobody listens yet, and it did not fail"
    with listening(services.settings, gpu=Gpu()):
        request.join(15)
    assert [(a.status_code, a.json().get("text")) for a in answers] == [(200, SAID)]


@contextlib.contextmanager
def _dies_with_the_clip(settings: Settings) -> Iterator[None]:
    """A worker that listens from here on; the block ends when it has read a clip, and it dies with it."""
    client = redis_sync.Redis.from_url(settings.redis_url)
    listener = client.pubsub()
    listener.subscribe(dictation.ASR_CHANNEL)
    assert listener.get_message(timeout=5)["type"] == "subscribe"
    yield
    message = listener.get_message(timeout=30)
    assert message is not None, "the clip did not get to the worker"
    assert rpc.unpack(message["data"])[1] == CLIP
    listener.close()
    client.close()


def test_a_worker_that_dies_with_the_clip_fails_before_the_whole_wait(
    api: Api, services: Services, keys: redis_sync.Redis, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(rpc, "ALIVE_EVERY_S", 0.2)
    keys.hset(GPU_HEALTH_KEY, mapping=BEAT)
    answers: list[Any] = []
    request = threading.Thread(
        target=lambda: answers.append(api.post(TRANSCRIPTIONS, content=CLIP, headers=WAV)), daemon=True
    )
    with _dies_with_the_clip(services.settings):
        request.start()
    request.join(1)
    assert request.is_alive(), "its heartbeat has not expired yet"
    keys.delete(GPU_HEALTH_KEY)
    request.join(10)
    assert [(a.status_code, a.json()["code"]) for a in answers] == [(503, "dictation_unavailable")]


def test_a_worker_that_died_with_the_clip_and_is_back_fails_at_once(
    api: Api, services: Services, keys: redis_sync.Redis, monkeypatch: pytest.MonkeyPatch
):
    """Its heartbeat never expired, so only the new process can say that it does not have the clip."""
    monkeypatch.setattr(rpc, "ALIVE_EVERY_S", 0.2)
    keys.hset(GPU_HEALTH_KEY, mapping=BEAT)
    answers: list[Any] = []
    request = threading.Thread(
        target=lambda: answers.append(api.post(TRANSCRIPTIONS, content=CLIP, headers=WAV)), daemon=True
    )
    with _dies_with_the_clip(services.settings):
        request.start()
    with listening(services.settings, gpu=Gpu()):
        request.join(5)
    assert [(a.status_code, a.json()["code"]) for a in answers] == [(503, "dictation_unavailable")]


@pytest.mark.parametrize(
    ("setting", "characters", "wait"), [(60, 2_400, 60), (60, 7_500, 187.5), (60, 20_000, 240), (400, 20_000, 400)]
)
def test_a_long_text_gets_longer_to_be_rewritten(setting: float, characters: int, wait: float):
    assert dictation.rewrite_wait(setting, "x" * characters) == wait


def test_the_agent_worker_answers_rewrites_while_it_runs(services: Services):
    from eclume_server.worker import agent_worker_settings  # noqa: PLC0415

    async def go() -> list[int]:
        params = agent_worker_settings(services.settings)
        redis = Redis.from_url(services.settings.redis_url)
        ctx = dict(params["ctx"]) | {"redis": redis}
        seen = []
        try:
            await params["on_startup"](ctx)
            for expected in (1, 0):
                for _ in range(200):
                    [(_, count)] = await redis.pubsub_numsub(dictation.REWRITE_CHANNEL)
                    if count == expected:
                        break
                    await asyncio.sleep(0.02)
                seen.append(count)
                if expected:
                    await params["on_shutdown"](ctx)
        finally:
            await redis.aclose()
        return seen

    assert run(go()) == [1, 0]


def test_migration_gives_dictation_to_the_summaries_provider(services: Services):
    database = f"eclume_mig037_{secrets.token_hex(4)}"
    target = DATABASE_URL.rsplit("/", 1)[0] + f"/{database}"
    seed = (
        "INSERT INTO agent_providers (name, kind, model, used_for) VALUES "
        "('resumos', 'claude-cli', 'm', '{summaries,fields}'), ('chat', 'claude-cli', 'm', '{chat}')"
    )

    async def admin(statement: str) -> None:
        engine = create_async_engine(DATABASE_URL, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as conn:
                await conn.execute(text(statement))
        finally:
            await engine.dispose()

    async def go() -> list[tuple[str, list[str]]]:
        await admin(f'CREATE DATABASE "{database}"')
        engine = create_async_engine(target)
        try:
            await migrate(engine, until="036_recording_splits")
            async with engine.begin() as conn:
                await conn.execute(text(seed))
            assert await migrate(engine, until="037_dictation") == ["037_dictation"]
            async with engine.connect() as conn:
                rows = await conn.execute(text("SELECT name, used_for FROM agent_providers ORDER BY name"))
                return [(name, used_for) for name, used_for in rows]
        finally:
            await engine.dispose()
            await admin(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')

    del services  # only for the test services check
    assert run(go()) == [("chat", ["chat"]), ("resumos", ["summaries", "fields", "dictation"])]
