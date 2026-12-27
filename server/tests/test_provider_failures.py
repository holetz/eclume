"""What the failure of an agent provider leaves behind: a sentence of ours, in every place it is stored, shown or logged."""

from __future__ import annotations

import errno
import io
import socket
import ssl
from typing import TYPE_CHECKING, Any

import httpx
import httpx2
import pytest
from sqlalchemy import text

from eclume_engines.registro import configurar_logs
from eclume_server.agents import Provider, ProviderConfig, ProviderError, build_provider
from eclume_server.agents.anthropic_api import AnthropicProvider
from eclume_server.agents.base import PROVIDER_NOT_CONFIGURED, PROVIDER_UNAVAILABLE
from eclume_server.agents.claude_cli import ClaudeCliProvider
from eclume_server.agents.ollama import OllamaProvider
from eclume_server.agents.openai_compat import OpenAICompatibleProvider
from eclume_server.crypto import encrypt
from eclume_server_testing.api import audio_bytes, upload_file
from eclume_server_testing.fakes import run_cpu, run_gpu, transcribed
from eclume_server_testing.harness import run

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

PROVIDERS = "/api/v1/admin/agent-providers"
MARK = "made-up-0123"
BAD_KEY = f"sk-{MARK}\n"
SAVE_AGAIN = "save it again in the admin panel"
CLIENT = {"name": "Cliente", "kind": "text", "instructions": "Quem contratou."}


@pytest.fixture(autouse=True)
def _release_the_streams(capsys: pytest.CaptureFixture[str]) -> Iterator[None]:  # noqa: ARG001 — torn down after
    """The handler of the workers must not outlive the captured stdout it writes to."""
    yield
    configurar_logs(stream=io.StringIO())


@pytest.fixture
def listener() -> Iterator[socket.socket]:
    """A server of this machine that takes a connection and says nothing; it stands for every provider."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(0)
        yield server


async def _idle() -> bool:
    return True


def _real(config: ProviderConfig) -> Provider:
    """The factory of the worker, with no `claude` to run."""
    return build_provider(config, claude_bin="/does/not/exist/claude", gpu_idle=_idle)


def _error(provider: Provider) -> ProviderError:
    with pytest.raises(ProviderError) as info:
        run(provider.complete("system", "prompt"))
    return info.value


# --- a stored key that no request can carry ------------------------------------------------------


@pytest.mark.parametrize("kind", ["openai-compatible", "anthropic", "claude-cli"])
@pytest.mark.parametrize("key", [BAD_KEY, f"sk-{MARK}\x00", f"sk-{MARK}\u00e9"])
def test_a_key_that_cannot_be_sent_is_not_used(kind: str, key: str):
    with pytest.raises(ProviderError) as refused:
        _real(ProviderConfig(kind=kind, model="m", base_url="http://127.0.0.1:9", api_key=key))
    assert (refused.value.code, refused.value.retryable) == (PROVIDER_NOT_CONFIGURED, False)
    assert SAVE_AGAIN in refused.value.message
    assert MARK not in refused.value.message


def test_ollama_sends_no_key_so_none_stops_it():
    assert isinstance(_real(ProviderConfig(kind="ollama", model="m", api_key=BAD_KEY)), OllamaProvider)


def _store_bad_keys(services: Services) -> None:
    """In the database, as from before the rule: the routes refuse them."""
    sealed = encrypt(services.settings, BAD_KEY)

    async def go(conn: Any) -> None:  # noqa: ANN401
        await conn.execute(
            text("UPDATE agent_providers SET api_key_encrypted = :k WHERE name <> 'platform'"), {"k": sealed}
        )
        await conn.execute(
            text("INSERT INTO platform_secrets (name, value_encrypted) VALUES ('anthropic_api_key', :k)"), {"k": sealed}
        )

    run(services.sql(go))


def _tables_with(services: Services, found: str) -> list[str]:
    """The tables with `found` in any column, whatever its type."""

    async def go(conn: Any) -> list[str]:  # noqa: ANN401
        names = await conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
        holds = 'SELECT EXISTS (SELECT 1 FROM "{}" AS x WHERE x::text LIKE :found)'
        return [
            name
            for name in names.scalars().all()
            if (await conn.execute(text(holds.format(name)), {"found": f"%{found}%"})).scalar_one()
        ]

    return run(services.sql(go))


def test_a_bad_stored_key_fails_everywhere_with_the_same_words(  # noqa: PLR0913, PLR0917 — fixtures
    admin: Api,
    as_user: Callable[[Account], Api],
    make_user: Callable[..., Account],
    services: Services,
    listener: socket.socket,
    capsys: pytest.CaptureFixture[str],
):
    url = f"http://127.0.0.1:{listener.getsockname()[1]}"
    kinds = {
        "openai": {"kind": "openai-compatible", "base_url": url},  # the first one takes every purpose
        "anthropic": {"kind": "anthropic", "base_url": url},
        "platform": {"kind": "anthropic", "base_url": url},  # with no key of its own
        "claude": {"kind": "claude-cli"},
    }
    ids = {}
    for name, body in kinds.items():
        created = admin.post(PROVIDERS, json={"name": name, "model": "m", **body})
        assert created.status_code == 201, created.text
        ids[name] = created.json()["id"]
    member = as_user(make_user())
    ready = transcribed(member, services.settings)
    _store_bad_keys(services)
    capsys.readouterr()

    recording = upload_file(member, audio_bytes(1100))
    run_gpu(services.settings)
    session = member.post("/api/v1/agent/sessions", json={"title": ""}).json()["id"]
    asked = [
        member.post(f"/api/v1/transcripts/{ready['transcript_id']}/summaries", json={"provider_id": provider})
        for name, provider in ids.items()
        if name != "openai"  # the one of the steps, and of the summary they open
    ]
    asked += [
        member.post(f"/api/v1/recordings/{ready['id']}/summary/chat", json={"message": "Quem?"}),
        member.post("/api/v1/base-chat", json={"message": "Quem?"}),
        member.post("/api/v1/fields/preview", json={"field": CLIENT}),
        member.post(f"/api/v1/agent/sessions/{session}/messages", json={"message": "Quem?", "attachments": []}),
    ]
    assert [answer.status_code for answer in asked] == [202] * 7, [answer.text for answer in asked]
    run_cpu(services.settings, _real)  # type: ignore[arg-type] — a factory, as the worker's own

    summaries = [member.get(f"/api/v1/summaries/{answer.json()['id']}") for answer in asked[:3]]
    others = [
        member.get(f"/api/v1/summary-chat-messages/{asked[3].json()['reply']['id']}"),
        member.get(f"/api/v1/base-chat/{asked[4].json()['id']}"),
        member.get(f"/api/v1/previews/{asked[5].json()['id']}"),
    ]
    answer = member.get(f"/api/v1/agent/sessions/{session}")
    failed = member.get(f"/api/v1/recordings/{recording['id']}")
    health = admin.get("/api/v1/admin/health")
    errors = [item.json()["error"] for item in (*summaries, *others)]
    errors += [message["error"] for message in answer.json()["messages"] if message["role"] == "assistant"]
    errors += [step["error"] for step in failed.json()["pipeline"] if step["state"] == "failed"]
    errors += [item for item in health.json()["recent_failures"] if item["recording_id"] == recording["id"]]
    assert len(errors) == 3 + 3 + 1 + 3 + 3  # each step of the recording, and again on the Health screen
    assert {error["code"] for error in errors} == {PROVIDER_NOT_CONFIGURED}
    assert all(SAVE_AGAIN in error["message"] for error in errors)

    with pytest.raises(BlockingIOError):  # nobody connected
        listener.accept()
    shown = [
        *asked,
        *summaries,
        *others,
        answer,
        failed,
        health,
        admin.get(PROVIDERS),
        admin.get("/api/v1/admin/secrets"),
    ]
    assert [item.request.url for item in shown if MARK in item.text] == []
    assert _tables_with(services, MARK) == []
    logged = "".join(capsys.readouterr())
    assert PROVIDER_NOT_CONFIGURED in logged
    assert MARK not in logged


# --- a connection that failed ----------------------------------------------------------------------


def _caused(cause: BaseException | None) -> Callable[[Any], Any]:
    """What the transport of either library does when `cause` stops it, the library's own text included."""

    def handler(request: Any) -> Any:  # noqa: ANN401
        library = httpx if isinstance(request, httpx.Request) else httpx2
        raise library.ConnectError(MARK, request=request) from cause

    return handler


def _providers(url: str, handler: Callable[[Any], Any] | None = None) -> list[Provider]:
    """One of each kind that speaks HTTP: to `url` or, with a `handler`, to no network at all."""
    transport = httpx.MockTransport(handler) if handler else None
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) if handler else None
    config = {"model": "m", "base_url": url, "api_key": "sk-x", "options": {"timeout_s": 5}}
    return [
        OpenAICompatibleProvider(ProviderConfig(kind="openai-compatible", name="Local", **config), transport=transport),
        OllamaProvider(ProviderConfig(kind="ollama", **config), gpu_idle=_idle, transport=transport),
        AnthropicProvider(ProviderConfig(kind="anthropic", **config), http_client=client),
    ]


@pytest.mark.parametrize(
    ("cause", "words"),
    [
        (socket.gaierror(-2, MARK), "the name in its address was not found"),
        (ConnectionRefusedError(errno.ECONNREFUSED, MARK), "it refused the connection"),
        (ExceptionGroup(MARK, [OSError(errno.ENETUNREACH, MARK)]), "the network does not reach it"),
        (ssl.SSLCertVerificationError(1, MARK), "its certificate was not accepted"),
        (ssl.SSLError(1, MARK), "the TLS handshake failed"),
        (ConnectionResetError(errno.ECONNRESET, MARK), "the connection was closed halfway"),
        (None, "the network failed"),
    ],
)
def test_a_failed_connection_is_told_by_its_kind(cause: BaseException | None, words: str):
    errors = [_error(provider) for provider in _providers("https://provider.example", _caused(cause))]
    assert [(error.code, error.message) for error in errors] == [
        (PROVIDER_UNAVAILABLE, f"No connection to {who}: {words}.") for who in ("Local", "Ollama", "the Anthropic API")
    ]


def test_the_kinds_are_the_ones_of_a_real_connection():
    with socket.create_server(("127.0.0.1", 0)) as closed:
        url = f"http://127.0.0.1:{closed.getsockname()[1]}"
    assert all("it refused the connection" in _error(provider).message for provider in _providers(url))


def test_a_request_the_client_cannot_write_is_told_the_same_way(listener: socket.socket):
    config = ProviderConfig(
        kind="openai-compatible", model="m", base_url=f"http://127.0.0.1:{listener.getsockname()[1]}", api_key=BAD_KEY
    )
    error = _error(OpenAICompatibleProvider(config))
    assert error.message == "No connection to the provider: the request could not be written in HTTP."


def test_a_command_that_does_not_start_says_why(tmp_path: Any):  # noqa: ANN401
    script = tmp_path / "claude"
    script.write_text("#!/bin/sh\n")
    config = ProviderConfig(kind="claude-cli", model="m", api_key="sk-x")
    messages = [
        _error(ClaudeCliProvider(config, claude_bin=str(command), env={})).message
        for command in (tmp_path / "missing", script)
    ]
    assert messages == [
        f"The command {tmp_path}/missing did not run: it is not installed in the worker.",
        f"The command {script} did not run: the worker has no permission to run it.",
    ]
