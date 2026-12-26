"""Every number and text the API and the MCP tools take, against a real Postgres: what it cannot hold is 422, never 500.

The rule is one for numbers and one for text (`input_limits`). `test_every_input_*` reads the parameters and bodies
of the app itself, so a field added without the rule fails here; the others send the values.
"""

from __future__ import annotations

import itertools
import json
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest

from eclume_server_testing.api import PASSWORD, Account, Api, audio_bytes, upload_file
from eclume_server_testing.fakes import run_cpu, transcribed
from eclume_server_testing.tracks import RECORDED_AT, turn_of

from .test_mcp import call, token_of

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    import httpx
    from fastapi.testclient import TestClient

    from eclume_server_testing.harness import Services

INT4, INT8 = 2**31, 2**63
DEFAULT_TYPES = "/admin/default-agenda-types"
NOT_STORABLE = "a character the database cannot store"
# U+0000 is in no Postgres text, and a lone surrogate in no UTF-8.
NOT_TEXT = ["\x00", "\ud800"]
# Unusual, and stored as any other.
ODD_TEXT = "\x01\x1f\ufffe\uffff\U0010ffff e\u0301 \u202e \u200b '; -- \\u0000"
_serial = itertools.count()

# Method, address and body.
type Request = tuple[str, str, Any]


def _answer(ask: Callable[[], httpx.Response]) -> str:
    """The status and, of a 422, the fields; or the error that is a 500 (the test client raises it)."""
    try:
        response = ask()
    except Exception as failure:  # noqa: BLE001
        return f"500 {type(getattr(failure, 'orig', None) or failure).__name__}"
    if response.status_code == 422:
        return f"422 {sorted({error['field'] for error in response.json()['errors']})}"
    return str(response.status_code)


def _ask(api: Api, method: str, url: str, body: Any = None) -> str:  # noqa: ANN401
    """Send the body as JSON escapes, the only way to write U+0000 and a lone surrogate."""
    sent = {} if body is None else {"content": json.dumps(body), "headers": {"Content-Type": "application/json"}}
    return _answer(lambda: api.request(method, url, **sent))


def _name() -> str:
    """A text no other request of the session used."""
    return f"name {next(_serial)}"


# --- what the app declares -----------------------------------------------------------------------

# Text that never reaches the database as sent: hashed or encrypted, compared in Python with what is stored, or kept in
# Redis. It may hold U+0000. A lone surrogate it may not, as every one of these is encoded: a limit in its field refuses
# it, and `NEVER_ENCODED` names the ones without a limit.
NOT_STORED_TEXT = {
    "password",
    "current_password",
    "new_password",
    "token",
    "code",
    "sig",
    "etag",
    "api_key",
    "notice_version",
    "PUT /api/v1/admin/secrets/{secret_name} value",
    "POST /api/v1/recordings/{recording_id}/meeting-names/accept name",
    "POST /api/v1/recordings/{recording_id}/meeting-names/refuse name",
    "POST /api/v1/base-chat message",
    "POST /api/v1/base-chat history[].content",
    "POST /api/v1/dictation/rewrite text",
    # Its bytes: the text extracted from them, and its name, lose what the database cannot store.
    "POST /api/v1/agent/sessions/{session_id}/files file",
    # `pagination` applies the rule to what is inside it.
    "cursor",
}
# Compared as it came with the stored one; the address, where a lone surrogate cannot be written; and bytes.
NEVER_ENCODED = {"etag", "sig", "cursor", "POST /api/v1/agent/sessions/{session_id}/files file"}
# Numbers only compared in Python, or kept in a JSON column, which holds any integer.
ANY_NUMBER = {
    "base_revision",
    "at_word",
    "base_version",
    "expires",
    "asr.batch_size",
    "options{}",
    *(f"quotas.{name}" for name in ("storage_bytes", "file_bytes", "open_uploads")),
    *(f"quotas.{name}" for name in ("gpu_minutes_24h", "agent_requests_24h")),
}


def _leaves(schemas: dict[str, Any], node: dict[str, Any], path: str = "") -> Iterator[tuple[str, dict[str, Any]]]:
    """Each value of a schema, with its path: `tags[]`, `metadata{}` and, for the keys, `metadata{key}`."""
    if "$ref" in node:
        yield from _leaves(schemas, schemas[node["$ref"].rsplit("/", 1)[1]], path)
        return
    options = [option for key in ("anyOf", "oneOf", "allOf") for option in node.get(key, [])]
    for option in options:
        yield from _leaves(schemas, option, path)
    for name, value in node.get("properties", {}).items():
        yield from _leaves(schemas, value, f"{path}.{name}" if path else name)
    if "items" in node:
        yield from _leaves(schemas, node["items"], f"{path}[]")
    if isinstance(node.get("additionalProperties"), dict):
        yield from _leaves(schemas, node["additionalProperties"], f"{path}{{}}")
        yield f"{path}{{key}}", {"type": "string", **node.get("propertyNames", {})}
    if not options:
        yield path, node


def _inputs(client: TestClient) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """`(operation, path, schema)` of each value the API takes."""
    document = client.app.openapi()  # type: ignore[attr-defined]
    schemas = document["components"]["schemas"]
    for url, item in document["paths"].items():
        for method, operation in item.items():
            taken = [(parameter["name"], parameter["schema"]) for parameter in operation.get("parameters", [])]
            content = operation.get("requestBody", {}).get("content", {})
            taken += [("", body["schema"]) for body in content.values()]
            for name, schema in taken:
                for path, leaf in _leaves(schemas, schema, name):
                    yield f"{method.upper()} {url}", path, leaf


def _exempt(names: set[str], operation: str, path: str) -> bool:
    return bool({path, path.rsplit(".", 1)[-1], f"{operation} {path}"} & names)


def test_every_input_of_text_has_the_rule(client: TestClient):
    closed = {"enum", "const", "pattern"}
    missing = [
        f"{operation} {path}"
        for operation, path, leaf in _inputs(client)
        if leaf.get("type") == "string"
        and not closed & leaf.keys()
        and leaf.get("format") not in {"uuid", "date-time"}
        and not _exempt(NOT_STORED_TEXT, operation, path)
    ]
    assert missing == []


def test_every_text_that_is_not_stored_refuses_a_lone_surrogate(client: TestClient):
    limits = {"minLength", "maxLength", "pattern"}
    missing = [
        f"{operation} {path}"
        for operation, path, leaf in _inputs(client)
        if leaf.get("type") == "string"
        and _exempt(NOT_STORED_TEXT, operation, path)
        and not limits & leaf.keys()
        and not _exempt(NEVER_ENCODED, operation, path)
    ]
    assert missing == []


def test_every_input_of_a_whole_number_has_the_rule(client: TestClient):
    missing = [
        f"{operation} {path}"
        for operation, path, leaf in _inputs(client)
        # A number that also refuses a boolean carries its limits as validators, outside the schema.
        if leaf.get("type") == "integer"
        and "maximum" not in leaf
        and not path.endswith(("_speakers", "audio_max_days"))
        and not _exempt(ANY_NUMBER, operation, path)
    ]
    assert missing == []


# --- bodies --------------------------------------------------------------------------------------


@pytest.fixture
def api(as_user: Callable[[Account], Api], make_user: Callable[..., Account]) -> Api:
    return as_user(make_user())


def _created(api: Api, url: str, body: dict[str, Any]) -> str:
    response = api.post(f"/api/v1{url}", json=body)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _person() -> dict[str, Any]:
    attributes = dict.fromkeys(("notes", "company", "department", "job_title", "phone"), "text")
    return {"name": _name(), "email": f"person{next(_serial)}@example.com", "tags": ["tag"], **attributes}


def _agenda_type() -> dict[str, Any]:
    texts = dict.fromkeys(("title_pattern", "title_instructions", "identify", "summary_instructions"), "text")
    return {"name": _name(), "default_tags": ["tag"], "glossary": ["term"], "position": 1, **texts}


def _choice() -> dict[str, Any]:
    return {"name": _name(), "kind": "choice", "options": ["one"], "instructions": "text", "position": 1}


def _catalogue(api: Api) -> Iterator[Request]:
    """People, collections, tags, fields, agenda types, templates and tokens: create and edit each."""
    described = {"description": "text", "instructions": "text"}
    template = {"name": "text", "instruction": "text", "position": 1}
    for url, body in [
        ("/people", _person),
        ("/collections", lambda: {"name": _name(), **described}),
        ("/tags", lambda: {"name": _name(), "description": "text"}),
        ("/fields", _choice),
        ("/agenda-types", _agenda_type),
        ("/dictation/templates", lambda: template),
    ]:
        yield "POST", url, body()
        yield "PATCH", f"{url}/{_created(api, url, body())}", body()
    yield "POST", "/tokens", {"name": "text", "scopes": ["recordings:read"]}
    yield "PATCH", "/me/tag-assignment", {"instructions": "text"}


def _agent(api: Api) -> Iterator[Request]:
    skill = {"description": "text", "instructions": "text"}
    session = _created(api, "/agent/sessions", {})
    created = _created(api, "/agent/skills", {"name": f"skill-{next(_serial)}", **skill})
    yield "POST", "/agent/sessions", {"title": "text"}
    yield "PATCH", f"/agent/sessions/{session}", {"title": "text"}
    yield "POST", f"/agent/sessions/{session}/messages", {"message": "text"}
    yield "POST", "/agent/skills", {"name": f"skill-{next(_serial)}", **skill}
    yield "PATCH", f"/agent/skills/{created}", skill


def _meeting(api: Api) -> Iterator[Request]:
    track = f"/meeting-tracks/{uuid4()}"
    opened = {"platform": "teams", "title": "text", "started_at": RECORDED_AT}
    assert api.put(f"/api/v1{track}", json=opened).status_code == 201
    yield "PUT", track, opened
    yield "PUT", f"{track}/parts/1", {"turns": [turn_of()]}


def _recording(api: Api, settings: Any) -> Iterator[Request]:  # noqa: ANN401
    recording = transcribed(api, settings)
    url, transcript = f"/recordings/{recording['id']}", f"/transcripts/{recording['transcript_id']}"
    marker = {"client_id": str(uuid4()), "at_ms": 10, "note": "text"}
    marked = api.post(f"/api/v1{url}/markers", json={"markers": [marker]}).json()["items"][0]["id"]
    fields = {kind: _created(api, "/fields", {"name": _name(), "kind": kind}) for kind in ("text", "list")}
    yield "PATCH", url, {"title": "text", "tags": ["tag"], "metadata": {"key": "text"}}
    yield "POST", f"{url}/markers", {"markers": [marker], "device_name": "text"}
    yield "PATCH", f"/markers/{marked}", {"note": "text"}
    yield "PUT", f"{url}/fields/{fields['text']}", {"value": "text"}
    yield "PUT", f"{url}/fields/{fields['list']}", {"value": ["text"]}
    yield "PATCH", f"{transcript}/speakers/S1", {"label": "text"}
    yield "PATCH", f"{transcript}/segments/seg-0001", {"text": "text"}
    yield "PUT", f"{url}/summary", {"content_md": "text", "base_version": 0}
    yield "POST", f"{url}/summary/chat", {"message": "text"}


def _upload(_: Api) -> Iterator[Request]:
    marker = {"client_id": str(uuid4()), "at_ms": 10, "note": "text"}
    yield (
        "POST",
        "/uploads",
        {
            "filename": "call.ogg",
            "content_type": "audio/ogg; codecs=opus",
            "size_bytes": 100,
            "sha256": uuid4().hex * 2,
            "title": "text",
            "markers": [marker],
            "duration_ms": 10,
            "capture": {"device_name": "text", "client_version": "1"},
            "tags": ["tag"],
            "metadata": {"key": "text"},
        },
    )


def _platform(admin: Api) -> Iterator[Request]:
    agent = {"name": "text", "kind": "ollama", "base_url": "http://192.0.2.1/a", "model": "text", "used_for": []}
    agent["options"] = {"text": "text", "number": 0.5}
    default = _created(admin, DEFAULT_TYPES, _agenda_type())
    provider = _created(admin, "/admin/agent-providers", agent)
    asr = {"model": "text", "fallback_model": "text", "endpoint_url": "http://192.0.2.1/a"}
    yield "POST", DEFAULT_TYPES, _agenda_type()
    yield "PATCH", f"{DEFAULT_TYPES}/{default}", _agenda_type()
    yield "POST", "/admin/agent-providers", agent
    yield "PATCH", f"/admin/agent-providers/{provider}", {k: v for k, v in agent.items() if k != "kind"}
    yield "PATCH", "/admin/settings", {"asr": asr}


def _paths(body: Any, at: tuple[Any, ...] = ()) -> Iterator[tuple[tuple[Any, ...], Any]]:  # noqa: ANN401
    if isinstance(body, (dict, list)):
        for key, value in body.items() if isinstance(body, dict) else enumerate(body):
            yield from _paths(value, (*at, key))
    else:
        yield at, body


def _with(body: Any, at: tuple[Any, ...], value: Any) -> Any:  # noqa: ANN401
    """A copy of the body with another value at that path."""
    if not at:
        return value
    copy = dict(body) if isinstance(body, dict) else list(body)
    copy[at[0]] = _with(copy[at[0]], at[1:], value)
    return copy


def _field(at: tuple[Any, ...]) -> str:
    return "".join(f"[{key}]" if isinstance(key, int) else f".{key}" for key in at).lstrip(".")


# Closed sets, dates, ids and formats that no character of `NOT_TEXT` fits: another rule's 422.
CLOSED = {"kind", "platform", "client_id", "started_at", "sha256", "scopes"}
WHOLE = {"position": INT4, "duration_ms": INT8, "size_bytes": INT8, "at_ms": INT8}


def _values(at: tuple[Any, ...], value: Any) -> list[Any]:  # noqa: ANN401
    """What the field must refuse."""
    if CLOSED & set(at):
        return []
    if isinstance(value, str):
        # Inside the value, so that a format it also has (an e-mail, an address, a media type) still holds.
        return [value[:-1] + character + value[-1] for character in NOT_TEXT]
    if isinstance(value, float):
        return [float("inf"), float("nan")]
    over = WHOLE.get(at[-1])
    return [] if over is None else [over, 10**400]


GROUPS: dict[str, Callable[..., Iterator[Request]]] = {
    "catalogue": _catalogue,
    "agent": _agent,
    "meeting": _meeting,
    "recording": _recording,
    "upload": _upload,
    "platform": _platform,
}


@pytest.fixture
def answered(services: Services) -> Iterator[None]:
    """Afterwards, answer the chats: a later test counts the open replies of the whole session."""
    yield
    run_cpu(services.settings)


@pytest.fixture
def default_types(admin: Api) -> Iterator[None]:
    """Afterwards, delete the default agenda types the test added: every later account would get them."""

    def listed() -> set[str]:
        return {item["id"] for item in admin.get(f"/api/v1{DEFAULT_TYPES}", params={"limit": 200}).json()["items"]}

    before = listed()
    yield
    for added in listed() - before:
        assert admin.delete(f"/api/v1{DEFAULT_TYPES}/{added}").status_code == 204


@pytest.fixture
def requests_of(
    request: pytest.FixtureRequest, api: Api, services: Services, answered: None
) -> tuple[Api, Iterator[Request]]:
    """Who sends the group's requests, and each request in a form that is accepted."""
    del answered
    group = request.param
    if group == "platform":
        request.getfixturevalue("default_types")
    who = request.getfixturevalue("admin") if group == "platform" else api
    return who, GROUPS[group](*((who, services.settings) if group == "recording" else (who,)))


@pytest.mark.parametrize("requests_of", GROUPS, indirect=True)
def test_a_body_with_what_postgres_cannot_hold(requests_of: tuple[Api, Iterator[Request]]):
    who, requests = requests_of
    answers, expected = {}, {}
    for method, url, body in requests:
        for at, value in _paths(body):
            for number, refused in enumerate(_values(at, value)):
                name = f"{method} {url} {_field(at)} {number}"
                answers[name] = _ask(who, method, f"/api/v1{url}", _with(body, at, refused))
                # The value of a field of the user is one field, whatever its shape.
                expected[name] = f"422 {['value' if at[0] == 'value' else _field(at)]}"
        # Last, as it may leave something open: the same request goes through without them.
        accepted = _ask(who, method, f"/api/v1{url}", body)
        assert accepted[0] == "2", f"{method} {url}: {accepted}"
    assert answers == expected


def test_no_secret_with_a_lone_surrogate(client: TestClient, api: Api, admin: Api):
    """A password, a code, a token or a key is refused on its field, and never changed."""
    anyone, bad = Api(client), "long enough \ud800 to be one"
    account = {"email": f"{uuid4().hex}@example.com", "name": "text", "notice_version": "1"}
    device = {"device_name": "text", "platform": "linux"}
    new = {"name": "text", "kind": "anthropic", "model": "text", "used_for": []}
    provider = _created(admin, "/admin/agent-providers", new)
    requests = [
        (anyone, "POST", "/auth/login", {"email": account["email"]}, "password"),
        (anyone, "POST", "/admin/auth/login", {"email": account["email"]}, "password"),
        (anyone, "POST", "/auth/signup", account, "password"),
        (anyone, "POST", "/auth/password-reset/check", {}, "token"),
        (anyone, "POST", "/auth/password-reset", {"new_password": PASSWORD}, "token"),
        (anyone, "POST", "/auth/password-reset", {"token": "text"}, "new_password"),
        (anyone, "POST", "/devices/login", {"email": account["email"], **device}, "password"),
        (anyone, "POST", "/devices/pair", device, "code"),
        (api, "POST", "/me/password", {"new_password": PASSWORD}, "current_password"),
        (api, "POST", "/me/password", {"current_password": PASSWORD}, "new_password"),
        (admin, "PUT", "/admin/secrets/hf_token", {}, "value"),
        (admin, "POST", "/admin/agent-providers", new, "api_key"),
        (admin, "PATCH", f"/admin/agent-providers/{provider}", {}, "api_key"),
    ]
    answers = [_ask(who, method, f"/api/v1{url}", {**body, field: bad}) for who, method, url, body, field in requests]
    assert answers == [f"422 {[field]}" for *_, field in requests]
    assert _ask(admin, "PATCH", f"/api/v1/admin/agent-providers/{provider}", {"api_key": ""}) == "422 ['api_key']"
    listed = admin.get("/api/v1/admin/agent-providers", params={"limit": 200}).json()["items"]
    assert [item["api_key_set"] for item in listed if item["id"] == provider] == [False]


def test_the_accounts_e_mail_and_names(client: TestClient, api: Api):
    """The routes that open a session or issue a credential, without one."""
    anyone = Api(client)
    credentials = {"email": "a\x00b@example.com", "password": PASSWORD}
    device = {"device_name": "text", "platform": "linux"}
    account = {"name": "text", "email": f"{uuid4().hex}@example.com", "password": PASSWORD, "notice_version": "1"}
    code = api.post("/api/v1/devices/pairing-codes").json()["code"]
    answers = [
        _ask(anyone, "POST", f"/api/v1{url}", body)
        for url, body in [
            ("/auth/login", credentials),
            ("/admin/auth/login", credentials),
            ("/devices/login", {**credentials, **device}),
            ("/auth/signup", {**account, "email": credentials["email"]}),
            ("/auth/signup", {**account, "name": "a\x00b"}),
            ("/devices/login", {**credentials, **device, "email": "a@example.com", "device_name": "a\x00b"}),
            ("/devices/pair", {**device, "code": code, "device_name": "a\x00b"}),
        ]
    ]
    assert answers == ["422 ['email']"] * 4 + ["422 ['name']"] + ["422 ['device_name']"] * 2


# --- queries and paths ---------------------------------------------------------------------------

QUERIES = [
    ("/people", "q", "q"),
    ("/search", "q", "q"),
    ("/search", "tag", "tag"),
    ("/search", "field", "field[0]"),
    *(("/recordings", name, f"{name}[0]") for name in ("tag", "field", "person_company")),
    *(("/recordings", name, f"{name}[0]") for name in ("person_department", "person_tag")),
]


@pytest.mark.parametrize(("url", "name", "field"), QUERIES)
def test_a_text_in_the_query(api: Api, url: str, name: str, field: str):
    fields = {item["builtin"] or "own": item["id"] for item in api.get("/api/v1/fields").json()["items"]}
    fields["own"] = _created(api, "/fields", {"name": _name(), "kind": "text"})
    prefixes = [f"{field_id}:" for field_id in fields.values()] if name == "field" else [""]
    others = {"q": "word"} if url == "/search" else {}
    for prefix in prefixes:
        answers = [
            _answer(lambda t=text: api.get(f"/api/v1{url}", params={**others, name: prefix + t}))  # noqa: B023
            for text in ("a\x00b", "\x00", ODD_TEXT)
        ]
        assert answers == [f"422 {[field]}"] * 2 + ["200"]


def test_a_text_in_the_path(api: Api, admin: Api, services: Services):
    transcript = f"/api/v1/transcripts/{transcribed(api, services.settings)['transcript_id']}"
    split = {"base_revision": 1, "at_word": 1}
    for segment, answer in [("a%00b", "422 ['segment_id']"), ("%01%C3%A9", "404")]:
        assert _ask(api, "PATCH", f"{transcript}/segments/{segment}", {"text": "text"}) == answer
        assert _ask(api, "POST", f"{transcript}/segments/{segment}/split", split) == answer
    for secret, answer in [("a%00b", "422 ['secret_name']"), ("a%01b", "404")]:
        assert _ask(admin, "DELETE", f"/api/v1/admin/secrets/{secret}") == answer


# --- /mcp ----------------------------------------------------------------------------------------


def test_the_texts_of_the_mcp_tools(client: TestClient, api: Api, services: Services, answered: None):
    del answered
    recording = transcribed(api, services.settings)["id"]
    own = _created(api, "/fields", {"name": _name(), "kind": "text"})
    token = token_of(
        api.pat("recordings:read", "recordings:write", "transcripts:read", "summaries:read", "summaries:write")
    )

    def tool(name: str, arguments: dict[str, Any]) -> str:
        try:
            result = call(client, token, name, **arguments)
        except Exception as failure:  # noqa: BLE001
            return f"500 {type(failure).__name__}"
        return "refused" if result["isError"] else "taken"

    calls: dict[str, tuple[str, Callable[[str], dict[str, Any]]]] = {
        "query": ("search_recordings", lambda text: {"query": text}),
        "tag of a search": ("search_recordings", lambda text: {"query": "word", "tags": [text]}),
        "tag of the library": ("search_recordings", lambda text: {"tags": [text]}),
        "title": ("update_fields", lambda text: {"recording_id": recording, "title": text}),
        "tags": ("update_fields", lambda text: {"recording_id": recording, "tags": [text]}),
        "fields": ("update_fields", lambda text: {"recording_id": recording, "fields": {own: text}}),
        "content_md": ("update_summary", lambda text: {"recording_id": recording, "content_md": text}),
        "instruction": ("request_summary", lambda text: {"recording_id": recording, "instruction": text}),
    }
    refused = {name: tool(which, arguments("a\x00b")) for name, (which, arguments) in calls.items()}
    messages = [
        call(client, token, which, **arguments("a\x00b"))["content"][0]["text"] for which, arguments in calls.values()
    ]
    taken = {name: tool(which, arguments(ODD_TEXT)) for name, (which, arguments) in calls.items()}
    assert refused == dict.fromkeys(calls, "refused")
    assert taken == dict.fromkeys(calls, "taken")
    assert [message for message in messages if NOT_STORABLE not in message] == []


# --- what is still taken -------------------------------------------------------------------------


def test_what_postgres_holds_is_taken(api: Api, admin: Api):
    person = {**_person(), "name": ODD_TEXT, "notes": ODD_TEXT, "tags": [ODD_TEXT.strip()]}
    created = api.post("/api/v1/people", json=person)
    assert created.status_code == 201, created.text
    assert (created.json()["name"], created.json()["notes"]) == (ODD_TEXT, ODD_TEXT)
    for kind, body in (("/fields", _choice), ("/agenda-types", _agenda_type)):
        assert api.post(f"/api/v1{kind}", json={**body(), "position": INT4 - 1}).json()["position"] == INT4 - 1
    recording = upload_file(api, audio_bytes(300), duration_ms=INT8 - 1, metadata={ODD_TEXT: ODD_TEXT})
    assert (recording["duration_ms"], recording["metadata"]) == (INT8 - 1, {ODD_TEXT: ODD_TEXT})
    # A JSON column holds any integer.
    quotas = {"storage_bytes": 10**30, "agent_requests_24h": 10**30}
    assert admin.patch("/api/v1/admin/settings", json={"quotas": quotas}).status_code == 200
    usage = api.get("/api/v1/me/usage")
    assert usage.status_code == 200, usage.text


def test_a_password_and_a_secret_take_any_character(client: TestClient, api: Api, admin: Api):
    """They are hashed or encrypted: no text of theirs reaches the database."""
    password = "a\x00long\x01password"
    email = api.get("/api/v1/me").json()["user"]["email"]
    changed = api.post("/api/v1/me/password", json={"current_password": PASSWORD, "new_password": password})
    assert changed.status_code == 204, changed.text
    signed_in = _ask(Api(client), "POST", "/api/v1/auth/login", {"email": email, "password": password})
    secret = _ask(admin, "PUT", "/api/v1/admin/secrets/hf_token", {"value": "a\x00b"})
    provider = {"name": "text", "kind": "anthropic", "model": "text", "api_key": "a\x00b", "used_for": []}
    keyed = _created(admin, "/admin/agent-providers", provider)
    rekeyed = _ask(admin, "PATCH", f"/api/v1/admin/agent-providers/{keyed}", {"api_key": "c\x00d"})
    chat = _ask(api, "POST", "/api/v1/base-chat", {"message": "a\x00b"})
    assert (signed_in, secret, rekeyed, chat) == ("204", "204", "200", "202")


@pytest.mark.parametrize(("url", "body"), [("/fields", _choice), ("/agenda-types", _agenda_type)])
def test_the_end_of_a_list_whose_last_position_is_the_highest(api: Api, url: str, body: Callable[[], dict[str, Any]]):
    first = _created(api, url, {**body(), "position": INT4 - 1})
    added = api.post(f"/api/v1{url}", json={k: v for k, v in body().items() if k != "position"})
    assert added.status_code == 201, added.text
    assert added.json()["position"] == INT4 - 1
    listed = [item["id"] for item in api.get(f"/api/v1{url}", params={"limit": 200}).json()["items"]]
    assert {first, added.json()["id"]} == set(listed[-2:])
