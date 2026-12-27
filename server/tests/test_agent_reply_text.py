"""What an agent writes and the database cannot store: U+0000 and lone surrogates go, the rest of the reply stays."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from eclume_server import summaries, summary_chat
from eclume_server.agents.base import PROVIDER_AUTH, PROVIDER_UNAVAILABLE, Completion, ProviderError
from eclume_server.agents.chat import parse_action
from eclume_server.agents.extraction import FieldSpec, clean, parse_object
from eclume_server.input_limits import drop_unstorable
from eclume_server_testing.api import audio_bytes, upload_file
from eclume_server_testing.fakes import FakeAgents, run_cpu, run_gpu

if TYPE_CHECKING:
    from collections.abc import Callable

    from eclume_server_testing.api import Account, Api
    from eclume_server_testing.harness import Services

CLAUDE = {"name": "Claude (servidor)", "kind": "claude-cli", "model": "sonnet"}
# Unusual, and stored as any other; the last one is a text about the escape, not the character.
KEPT = "\x01\t\ufffe\U0001f600 e\u0301 \u200b '; -- \\u0000"
BAD = "\x00\ud83d"


def _json(**action: Any) -> str:  # noqa: ANN401
    """The JSON an agent writes, with the characters as escapes: plain ASCII until it is read."""
    return json.dumps(action)


def test_only_what_postgres_refuses_is_taken_out():
    assert drop_unstorable(f"{BAD}a{BAD}{KEPT}{BAD}") == f"a{KEPT}"
    value = {"a\x00": [f"b{BAD}", 1, None, True, 0.5, {"c": BAD}]}
    assert drop_unstorable(value) == {"a": ["b", 1, None, True, 0.5, {"c": ""}]}


def test_a_reply_is_clean_before_it_is_read():
    completion = Completion(text=f"a{BAD}b", model=f"sonnet{BAD}")
    assert (completion.text, completion.model) == ("ab", "sonnet")
    assert Completion(text=f"{BAD} ab{BAD}\n", model="sonnet").text == "ab"
    for nothing in ("", " \n", BAD, f" {BAD}\n"):
        with pytest.raises(ProviderError) as refused:
            Completion(text=nothing, model="sonnet")
        assert (refused.value.code, refused.value.retryable) == (PROVIDER_UNAVAILABLE, True)
    assert ProviderError(PROVIDER_AUTH, f"Not{BAD} logged in").message == "Not logged in"
    # Before the empty check, the match with an option and the cut at the longest value.
    answer = parse_object(_json(empty=BAD, option=f"A{BAD}urora", long=BAD * 300 + "x" * 300, pair="\U0001f600"))
    text_field, choice = FieldSpec("f", "text", ""), FieldSpec("f", "choice", "", options=("Aurora",))
    assert clean(text_field, answer["empty"]) is None
    assert clean(choice, answer["option"]) == "Aurora"
    assert clean(text_field, answer["long"]) == "x" * 300
    assert answer["pair"] == "\U0001f600"
    assert parse_action(_json(action="search_transcript", query=BAD)) is None


@pytest.fixture
def user(admin: Api, as_user: Callable[[Account], Api], make_user: Callable[..., Account]) -> Api:
    assert admin.post("/api/v1/admin/agent-providers", json=CLAUDE).status_code == 201
    return as_user(make_user())


def _process(api: Api, services: Services, agents: FakeAgents) -> tuple[dict[str, Any], dict[str, tuple[str, Any]]]:
    """An upload whose agent chain runs with `agents`: the recording, and the state and error of each step."""
    recording = upload_file(api, audio_bytes(1000))
    run_gpu(services.settings)
    run_cpu(services.settings, agents)
    stored = api.get(f"/api/v1/recordings/{recording['id']}").json()
    return stored, {step["step"]: (step["state"], (step["error"] or {}).get("code")) for step in stored["pipeline"]}


def test_every_place_that_stores_a_reply(user: Api, services: Services):
    user.post("/api/v1/fields", json={"name": "Cliente", "kind": "text"})
    user.patch("/api/v1/me/tag-assignment", json={"mode": "auto"})
    fields = _json(titulo=f"Turma{BAD} nova", tags=[f"obra{BAD}s", BAD], cliente=f"Aurora{BAD}{KEPT}")
    pipeline = {
        "agenda_detection": [_json(tipo="T1", confianca=0.9, motivo=f"porque{BAD} sim")],
        "fields": [fields],
        "summaries": [f"# Resumo{BAD}\n\n{KEPT}"],
    }
    recording, steps = _process(user, services, FakeAgents(replies=pipeline))
    assert [steps[name] for name in ("agenda_type", "fields", "summary")] == [("done", None)] * 3
    rid = recording["id"]
    assert recording["title"].endswith("Turma nova")
    assert recording["tags"][0] == "obras"
    values = {i["field"]["key"]: i["value"] for i in user.get(f"/api/v1/recordings/{rid}/fields").json()["items"]}
    assert values["cliente"] == f"Aurora{KEPT}"
    assert user.get(f"/api/v1/recordings/{rid}/summary").json()["current"]["content_md"] == f"# Resumo\n\n{KEPT}"

    chat = user.post(f"/api/v1/recordings/{rid}/summary/chat", json={"message": "Encurte"}).json()["reply"]
    session = user.post("/api/v1/agent/sessions", json={}).json()["id"]
    asked = user.post(f"/api/v1/agent/sessions/{session}/messages", json={"message": "Marque"}).json()["answer"]
    question = user.post("/api/v1/base-chat", json={"message": "O que houve?"}).json()
    say = f"Pron{BAD}to."
    replies = {
        "chat": [
            _json(action="search_transcript", query=f"tur{BAD}mas"),
            _json(action="reply", message=say, summary_md=f"# Cur{BAD}to"),
        ],
        "agent": [
            _json(action="search_summaries", query=f"cur{BAD}to"),
            _json(action="write_file", name=f"no{BAD}ta", format="txt", content=f"li{BAD}nha"),
            _json(action="write_file", name="ata", format="docx", content=f"li{BAD}{KEPT}"),
            _json(action="tag_recordings", targets={"recording_ids": [rid]}, add=[f"audi{BAD}toria"]),
            _json(action="reply", message=say),
        ],
        "base_chat": [_json(action="search_summaries", query=f"cur{BAD}to"), _json(action="reply", message=say)],
    }
    run_cpu(services.settings, FakeAgents(replies=replies))
    done = user.get(f"/api/v1/summary-chat-messages/{chat['id']}").json()
    assert (done["status"], done["content"], done["error"]) == ("done", "Pronto.", None)
    assert done["reads"][0]["query"] == "turmas"
    assert user.get(f"/api/v1/recordings/{rid}/summary").json()["current"]["content_md"] == "# Curto"
    answer = user.get(f"/api/v1/agent/sessions/{session}/messages/{asked['id']}").json()
    assert (answer["status"], answer["content"], answer["error"]) == ("done", "Pronto.", None)
    assert [file["name"] for file in answer["files"]] == ["nota.txt", "ata.docx"]
    assert user.get(f"/api/v1/agent/files/{answer['files'][0]['id']}/content").content == b"linha"
    assert "auditoria" in answer["actions"][0]["summary"]
    found = user.get(f"/api/v1/base-chat/{question['id']}").json()
    assert (found["status"], found["answer"]) == ("done", "Pronto.")


def test_a_reply_with_nothing_left_is_an_empty_reply(user: Api, services: Services):
    replies = [BAD, f" {BAD}", BAD]
    recording, steps = _process(user, services, FakeAgents(replies={"summaries": replies}))
    assert steps["summary"] == ("failed", PROVIDER_UNAVAILABLE)
    # Every attempt was made.
    assert replies == []
    assert user.get(f"/api/v1/recordings/{recording['id']}/summary").json()["current"] is None


async def _refused(*_: Any, **__: Any) -> None:  # noqa: ANN401
    raise RuntimeError("the database refused the write")


def test_a_write_that_fails_ends_the_summary_and_the_chat_reply(
    user: Api, services: Services, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(summaries, "touch_recording", _refused)
    recording, steps = _process(user, services, FakeAgents())
    assert steps["summary"] == ("failed", "internal_error")
    listed = user.get(f"/api/v1/transcripts/{recording['transcript_id']}/summaries").json()["items"]
    assert [(item["status"], item["error"]["code"]) for item in listed] == [("failed", "internal_error")]

    asked = user.post(f"/api/v1/recordings/{recording['id']}/summary/chat", json={"message": "Encurte"}).json()
    monkeypatch.setattr(summary_chat, "lock_versions", _refused)
    run_cpu(services.settings)
    reply = user.get(f"/api/v1/summary-chat-messages/{asked['reply']['id']}").json()
    assert (reply["status"], reply["error"]["code"]) == ("failed", "internal_error")
