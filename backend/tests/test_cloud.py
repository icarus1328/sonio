"""Cloud providers with simulated servers. Nothing here contacts a real provider or uses a real key."""

import json
import logging
import subprocess

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient
from scripted import ScriptedProvider

from aep.agents.loop import fit_context
from aep.api.app import create_app
from aep.application.container import Container
from aep.database.models import RoleModel
from aep.domain.errors import InvalidInputError, OperationCancelled, ProviderError, ProviderUnavailableError
from aep.execution.access import base_python
from aep.model_runtime.claude import ClaudeProvider
from aep.model_runtime.cloud import PRESETS, OpenAICompatibleProvider, check_address
from aep.model_runtime.keystore import Connection, KeyStore
from aep.model_runtime.types import ChatRequest, Message, ModelInfo, ToolInvocation, ToolSpec
from aep.observability.events import Scope

KEY = "sk-not-a-real-key-0123456789-WXYZ"
ORIGIN = {"Origin": "http://127.0.0.1:3400"}
TOOL = ToolSpec("save", "Save a file", {"type": "object", "properties": {"path": {"type": "string"}}})
SCHEMA = {
    "title": "Out",
    "type": "object",
    "properties": {"n": {"type": "integer", "minimum": 1}},
    "required": ["n"],
}


def never():
    return False


def request(*messages, model="m", **more):
    return ChatRequest(model, list(messages) or [Message("user", "hi")], 4096, 100, 0.2, 0.9, **more)


def sse(*chunks, done=True):
    parts = [f"data: {json.dumps(c)}\n\n" for c in chunks] + (["data: [DONE]\n\n"] if done else [])
    return httpx.Response(200, text="".join(parts))


def says(text, finish="stop"):
    return {"choices": [{"delta": {"content": text}, "finish_reason": finish}]}


def compatible(handler, name="openai"):
    preset = PRESETS[name]
    url = preset.url or "https://models.example/v1"
    return OpenAICompatibleProvider(preset, KEY, url, 5, httpx.MockTransport(handler), pause_s=0.01)


# The format of OpenAI


def test_an_answer_with_tool_calls_and_usage():
    seen = []

    def handler(r):
        seen.append((r.url, r.headers["authorization"], json.loads(r.content)))
        part = {
            "index": 0,
            "id": "c1",
            "function": {"name": "save", "arguments": '{"path":'},
            "extra_content": {"s": 1},
        }
        return sse(
            {"choices": [{"delta": {"role": "assistant", "tool_calls": [part]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": '"a.py"}'}}]}}]},
            {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3}},
        )

    provider = compatible(handler)
    result = provider.chat(request(tools=[TOOL], reasoning_effort="low"), never)
    assert result.tool_calls == [ToolInvocation("save", {"path": "a.py"}, "c1", {"s": 1})]
    assert (result.prompt_tokens, result.completion_tokens) == (7, 3)
    url, auth, body = seen[0]
    assert str(url) == "https://api.openai.com/v1/chat/completions" and auth == f"Bearer {KEY}"
    assert body["max_completion_tokens"] == 100 and body["reasoning_effort"] == "low"
    assert "temperature" not in body

    # The next request returns the identifier and what came with the call.
    said = Message("assistant", "", tool_calls=result.tool_calls, state=result.state)
    provider.chat(request(Message("user", "hi"), said, Message("tool", "ok", tool_name="save")), never)
    _, assistant, outcome = seen[1][2]["messages"]
    assert assistant["tool_calls"][0]["extra_content"] == {"s": 1} and assistant["content"] is None
    assert outcome["tool_call_id"] == "c1"


def test_calls_without_identifiers_get_matching_ones():
    bodies = []

    def handler(r):
        bodies.append(json.loads(r.content))
        return sse(says("ok"))

    calls = [ToolInvocation("save", {}), ToolInvocation("save", {})]
    results = [Message("tool", "1"), Message("tool", "2")]
    compatible(handler).chat(
        request(Message("user", "hi"), Message("assistant", "", tool_calls=calls), *results), never
    )
    sent = bodies[0]["messages"]
    ids = [c["id"] for c in sent[1]["tool_calls"]]
    assert len(set(ids)) == 2 and [m["tool_call_id"] for m in sent[2:]] == ids


def test_options_that_a_model_refuses_are_left_out_and_remembered():
    bodies = []

    def handler(r):
        body = json.loads(r.content)
        bodies.append(body)
        for option in ("reasoning_effort", "max_completion_tokens"):
            if option in body:
                return httpx.Response(400, json={"error": {"message": f"Unsupported parameter: '{option}'"}})
        if body.get("response_format", {}).get("type") == "json_schema":
            return httpx.Response(400, json={"error": {"message": "This response_format type is unavailable"}})
        return sse(says('```json\n{"n": 1}\n```'))

    provider = compatible(handler)
    wanted = request(json_schema=SCHEMA, reasoning_effort="high")
    assert provider.chat(wanted, never).content == '{"n": 1}'
    assert bodies[-1]["max_tokens"] == 100 and bodies[-1]["response_format"] == {"type": "json_object"}
    tried = len(bodies)
    provider.chat(wanted, never)
    assert len(bodies) == tried + 1


def test_a_request_that_stays_wrong_is_not_repeated_forever():
    count = []

    def handler(r):
        count.append(1)
        return httpx.Response(400, json={"error": {"message": "json schema thinking max_tokens stream_options"}})

    with pytest.raises(ProviderError, match="rejected the request"):
        compatible(handler).chat(request(json_schema=SCHEMA, reasoning_effort="low"), never)
    assert len(count) < 10


@pytest.mark.parametrize(
    ("status", "body", "expected", "words"),
    [
        (401, {"error": {"message": f"Incorrect API key provided: {KEY}"}}, ProviderError, "rejected the API key"),
        (
            400,
            [{"error": {"code": 400, "message": "Please pass a valid API key"}}],
            ProviderError,
            "rejected the API key",
        ),
        (402, {"error": {"message": "Insufficient Balance"}}, ProviderError, "no credit"),
        (429, {"error": {"message": "You exceeded your current quota"}}, ProviderError, "no credit"),
        (404, {"error": {"message": f"no model for {KEY}"}}, ProviderError, "does not offer"),
        (503, "overloaded", ProviderUnavailableError, "busy"),
    ],
)
def test_errors_are_explained_without_the_key(status, body, expected, words):
    with pytest.raises(expected, match=words) as caught:
        compatible(lambda r: httpx.Response(status, json=body)).chat(request(), never)
    assert KEY not in str(caught.value) and type(caught.value) is expected


def test_too_many_requests_waits_and_continues():
    answers = [httpx.Response(429, headers={"retry-after": "0.01"}, text="slow down"), sse(says("done"))]
    assert compatible(lambda r: answers.pop(0)).chat(request(), never).content == "done"


def test_waiting_for_a_busy_provider_can_be_cancelled():
    with pytest.raises(OperationCancelled):
        compatible(lambda r: httpx.Response(429, headers={"retry-after": "30"})).chat(request(), lambda: True)


def test_an_answer_that_breaks_off_is_not_taken_as_complete():
    broken = sse({"choices": [{"delta": {"content": "half"}}]}, done=False)
    with pytest.raises(ProviderUnavailableError, match="before it was complete"):
        compatible(lambda r: broken).chat(request(), never)
    assert compatible(lambda r: sse(says("whole"), done=False)).chat(request(), never).content == "whole"


def test_model_lists_leave_out_what_cannot_chat():
    listed = {"data": [{"id": "gpt-5.5"}, {"id": "text-embedding-3"}, {"id": "gpt-image-2"}, {"id": "gpt-4o"}]}
    found = {m.model_ref: m for m in compatible(lambda r: httpx.Response(200, json=listed)).list_models()}
    assert set(found) == {"gpt-5.5", "gpt-4o"}
    assert found["gpt-5.5"].thinking_levels and not found["gpt-4o"].thinking_levels


def test_openrouter_checks_the_key_although_its_list_is_public():
    def handler(r):
        return httpx.Response(401 if r.url.path.endswith("/key") else 200, json={"data": [{"id": "a/b"}]})

    with pytest.raises(ProviderError, match="rejected the API key"):
        compatible(handler, "openrouter").list_models()


@pytest.mark.parametrize(
    "url",
    ["http://example.com/v1", "ftp://x", "example.com", "https://me:pw@example.com", "https://e.com/v1?key=1", ""],
)
def test_a_key_never_travels_to_an_unsafe_address(url):
    with pytest.raises(InvalidInputError):
        check_address(url)


def test_safe_addresses():
    assert check_address(" https://e.com/v1/chat/completions ") == "https://e.com/v1"
    assert check_address("http://127.0.0.1:1234/v1/") == "http://127.0.0.1:1234/v1"


# Claude


def events(*blocks, stop="end_turn", details=None):
    usage = {"input_tokens": 5, "cache_read_input_tokens": 100, "output_tokens": 1}
    start = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-x", "content": []}
    out = [{"type": "message_start", "message": {**start, "stop_reason": None, "stop_sequence": None, "usage": usage}}]
    for i, (block, *deltas) in enumerate(blocks):
        out.append({"type": "content_block_start", "index": i, "content_block": block})
        out += [{"type": "content_block_delta", "index": i, "delta": d} for d in deltas]
        out.append({"type": "content_block_stop", "index": i})
    end = {"stop_reason": stop, "stop_sequence": None, "stop_details": details}
    out += [{"type": "message_delta", "delta": end, "usage": {"output_tokens": 9}}, {"type": "message_stop"}]
    text = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in out)
    return httpx2.Response(200, text=text, headers={"content-type": "text/event-stream"})


THOUGHT = (
    {"type": "thinking", "thinking": "", "signature": ""},
    {"type": "thinking_delta", "thinking": "Hmm"},
    {"type": "signature_delta", "signature": "sig"},
)
CALL = (
    {"type": "tool_use", "id": "t1", "name": "save", "input": {}},
    {"type": "input_json_delta", "partial_json": '{"path": "a.py"}'},
)
TEXT = ({"type": "text", "text": ""}, {"type": "text_delta", "text": "hello"})


def claude(handler):
    return ClaudeProvider(PRESETS["anthropic"], KEY, 5, httpx2.MockTransport(handler))


def claude_error(status, message, kind="invalid_request_error"):
    return httpx2.Response(status, json={"type": "error", "error": {"type": kind, "message": message}})


def test_claude_uses_tools_and_gets_its_thoughts_back(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "token-of-another-program")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.example")
    seen = []

    def handler(r):
        seen.append((r, json.loads(r.content)))
        return events(THOUGHT, CALL, stop="tool_use")

    provider = claude(handler)
    start = [Message("system", "Be good"), Message("user", "hi")]
    result = provider.chat(request(*start, tools=[TOOL], supports_thinking=True, reasoning_effort="high"), never)
    assert result.tool_calls == [ToolInvocation("save", {"path": "a.py"}, "t1")]
    assert result.thinking == "Hmm" and (result.prompt_tokens, result.completion_tokens) == (105, 9)
    sent, body = seen[0]
    assert sent.url.host == "api.anthropic.com" and sent.headers["authorization"] == f"Bearer {KEY}"
    assert (result.cache_read_tokens, result.cache_write_tokens) == (100, 0)
    assert body["system"] == [{"type": "text", "text": "Be good", "cache_control": {"type": "ephemeral"}}]
    assert body["cache_control"] == {"type": "ephemeral"} and body["output_config"] == {"effort": "high"}
    assert body["thinking"]["type"] == "adaptive" and not {"temperature", "top_p"} & body.keys()

    said = Message("assistant", "", tool_calls=result.tool_calls, state=result.state)
    provider.chat(request(*start, said, Message("tool", "ok", tool_call_id="t1"), supports_thinking=True), never)
    _, assistant, outcome = seen[1][1]["messages"]
    assert [b["type"] for b in assistant["content"]] == ["thinking", "tool_use"]
    assert assistant["content"][0]["signature"] == "sig"
    assert outcome["content"] == [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]


def test_claude_answers_in_the_requested_format():
    bodies = []

    def handler(r):
        bodies.append(json.loads(r.content))
        return events(TEXT)

    assert claude(handler).chat(request(json_schema=SCHEMA), never).content == "hello"
    schema = bodies[0]["output_config"]["format"]["schema"]
    assert schema["additionalProperties"] is False and "minimum" not in schema["properties"]["n"]


def test_claude_continues_without_thoughts_that_no_longer_fit():
    bodies = []

    def handler(r):
        bodies.append(json.loads(r.content))
        if "signature" in r.content.decode():
            return claude_error(400, "messages.1.content.0: Invalid `signature` in `thinking` block.")
        return events(TEXT)

    state = [
        {"type": "thinking", "thinking": "x", "signature": "s"},
        {"type": "tool_use", "id": "t1", "name": "save", "input": {}},
    ]
    said = Message("assistant", "", tool_calls=[ToolInvocation("save", {}, "t1")], state=state)
    assert claude(handler).chat(request(Message("user", "hi"), said, Message("tool", "ok")), never).content == "hello"
    assert [b["type"] for b in bodies[1]["messages"][1]["content"]] == ["tool_use"]


def test_calls_of_a_claude_answer_that_was_cut_off_are_not_carried_out():
    result = claude(lambda r: events(CALL, stop="max_tokens")).chat(request(), never)
    assert result.finish_reason == "length" and not result.tool_calls


def test_a_refusal_is_reported():
    details = {"type": "refusal", "category": "cyber", "explanation": "Not allowed."}
    with pytest.raises(ProviderError, match="refused to answer"):
        claude(lambda r: events(stop="refusal", details=details)).chat(request(), never)


@pytest.mark.parametrize(
    ("status", "message", "expected", "words"),
    [
        (401, "invalid x-api-key", ProviderError, "rejected the API key"),
        (400, "Your credit balance is too low", ProviderError, "no credit"),
        (404, "model: m", ProviderError, "does not offer m"),
        (529, "Overloaded", ProviderUnavailableError, "busy"),
    ],
)
def test_claude_errors_are_explained(status, message, expected, words, monkeypatch):
    monkeypatch.setattr("anthropic._base_client.BaseClient._calculate_retry_timeout", lambda *a, **k: 0)
    with pytest.raises(expected, match=words) as caught:
        claude(lambda r: claude_error(status, message)).chat(request(), never)
    assert type(caught.value) is expected


def test_claude_models_describe_themselves():
    yes, no = {"supported": True}, {"supported": False}
    can = {"image_input": yes, "structured_outputs": yes}
    can["thinking"] = {"supported": True, "types": {"adaptive": yes, "enabled": no}}
    can["effort"] = {"supported": True, "low": yes, "medium": yes, "high": yes, "xhigh": no, "max": no}
    row = {"type": "model", "id": "claude-x", "display_name": "X", "created_at": "2026-01-01T00:00:00Z"}
    row |= {"max_input_tokens": 1000000, "max_tokens": 128000, "capabilities": can}
    page = {"data": [row], "has_more": False, "first_id": "claude-x", "last_id": "claude-x"}
    (model,) = claude(lambda r: httpx2.Response(200, json=page)).list_models()
    assert model.thinking_levels == ["low", "medium", "high"] and model.supports_vision
    assert (model.max_context, model.max_output) == (1000000, 128000)


def test_shortening_a_conversation_drops_the_providers_own_form():
    long = [Message("system", "s"), Message("user", "u")]
    for _ in range(10):
        long += [Message("assistant", "", state=["x"]), Message("tool", "y" * 4000)]
    fit_context(long, 100_000)
    assert any(m.state for m in long)
    fit_context(long, 5_000)
    assert not any(m.state for m in long)


# Keys


def test_keys_are_encrypted_at_rest(tmp_path):
    store = KeyStore(tmp_path / "secrets")
    connection = Connection(KEY, "https://e.com")
    store.save({"openai": connection})
    data = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    assert data and KEY.encode() not in data and b"openai" not in data
    assert KeyStore(tmp_path / "secrets").load() == {"openai": connection}
    assert KEY not in repr(connection) and connection.hint == "…WXYZ"


def test_a_damaged_key_file_does_not_stop_the_platform(tmp_path):
    store = KeyStore(tmp_path)
    store.save({"openai": Connection(KEY, "")})
    (tmp_path / "providers.bin").write_bytes(b"damaged")
    assert store.load() == {}


@pytest.mark.parametrize("drive", ["profile", "other"])
def test_project_code_cannot_read_the_keys(broker, projects, tmp_path, drive):
    folder = tmp_path / "keys" / "secrets"
    folder.parent.mkdir()
    if drive == "other":  # folders outside the user profile usually grant no more than this, but to everybody
        grants = ["/grant:r", "*S-1-5-11:(OI)(CI)M", "*S-1-5-18:(OI)(CI)F"]
        subprocess.run(["icacls", str(folder.parent), "/inheritance:r", *grants], check=True, capture_output=True)
    KeyStore(folder).save({"openai": Connection(KEY, "")})
    KeyStore(folder).save({"openai": Connection(KEY, "new")})  # replacing the file keeps the protection
    shown = subprocess.run(["icacls", str(folder / "providers.bin")], check=True, capture_output=True, text=True)
    assert "Authenticated Users" not in shown.stdout and "BUILTIN" not in shown.stdout
    (tmp_path / "other.txt").write_text("x")
    project = projects.create("Curious")
    root = projects.workspace(project)
    (root / "look.py").write_text(
        f"for p in ({str(folder / 'providers.bin')!r}, {str(tmp_path / 'other.txt')!r}):\n"
        "    try: open(p, 'rb').read(); print('read')\n"
        "    except PermissionError: print('blocked')\n"
    )
    result = broker.run(root, ["python", "look.py"], {"python": base_python()}, Scope(project_id=project.id), "test")
    assert result.output().split() == ["blocked", "blocked"]


# Choosing models, through the API


class Simulated(ScriptedProvider):
    """A provider that knows one key."""

    def __init__(self, key):
        super().__init__()
        self.key = key

    def list_models(self):
        if self.key != KEY:
            raise ProviderError("OpenAI rejected the API key. Enter a valid one in Neural Core.")
        return [
            ModelInfo("big", max_context=400_000, supports_tools=True, supports_thinking=True, thinking_levels=["low"]),
            ModelInfo("plain", supports_tools=False),
        ]


@pytest.fixture
def container(settings, db):
    c = Container(settings, {"scripted": ScriptedProvider()})
    c.cloud._factory = lambda preset, connection, timeout: Simulated(connection.key)
    return c


@pytest.fixture
def client(container):
    with TestClient(create_app(container=container), base_url="http://127.0.0.1", headers=ORIGIN) as c:
        yield c


def test_connecting_choosing_and_removing(client, container, caplog, settings):
    caplog.set_level(logging.DEBUG)
    answers = []

    def ask(method, path, **kw):
        response = client.request(method, f"/api/models{path}", **kw)
        answers.append(response.text)
        return response

    overview = {p["id"]: p for p in ask("GET", "/cloud").json()}
    assert next(iter(overview)) == "anthropic" and not any(p["connected"] for p in overview.values())

    wrong = ask("PUT", "/cloud/openai", json={"key": "wrong-key"})
    assert wrong.status_code == 502 and "rejected the API key" in wrong.text
    assert not container.cloud.overview()[1]["connected"] and not (settings.secrets_dir / "providers.bin").exists()

    offered = ask("PUT", "/cloud/openai", json={"key": f" {KEY}\n"}).json()
    assert [(m["ref"], m["chosen"], m["tools"]) for m in offered] == [("big", False, True), ("plain", False, False)]
    # Connecting alone offers nothing to the agents.
    assert [m["model_ref"] for m in ask("GET", "").json()["models"]] == ["scripted-model"]

    ask("PUT", "/cloud/openai/models", json={"models": ["big"]})
    listed = ask("GET", "").json()
    big = next(m for m in listed["models"] if m["model_ref"] == "big")
    local = next(m for m in listed["models"] if m["model_ref"] == "scripted-model")
    assert big["fit"]["placement"] == "cloud" and "sent there" in big["fit"]["message"]
    assert big["context_length"] == 131_072
    default = next(a for a in listed["assignments"] if a["role"] == "default")
    assert default["model_id"] == local["id"], "a cloud model is never chosen automatically"

    ask("PUT", "/roles/default", json={"model_id": big["id"]})
    ask("PUT", "/roles/backend_engineer", json={"model_id": big["id"]})
    ask("POST", "/refresh")
    assert container.models.for_role("default").model_ref == "big"
    container.cloud.restore()  # as after a restart
    assert container.models.for_role("default").model_ref == "big"
    shown = next(p for p in ask("GET", "/cloud").json() if p["id"] == "openai")
    assert shown["connected"] and shown["chosen"] == 1 and shown["key_hint"] == "…WXYZ"

    assert ask("DELETE", "/cloud/openai").status_code == 204
    assert container.models.for_role("default").model_ref == "scripted-model"
    with container.db.session() as s:
        assert s.get(RoleModel, "backend_engineer") is None
    assert container.cloud._store.load() == {}
    assert KEY not in "".join(answers) and KEY not in caplog.text


@pytest.mark.parametrize("body", [{"key": ""}, {"key": "two words"}, {"key": "x" * 3000}])
def test_what_is_not_a_key_is_refused(client, body):
    response = client.put("/api/models/cloud/openai", json=body)
    assert response.status_code == 422 and ("x" * 50) not in response.text


def test_unknown_providers_and_unconnected_ones(client):
    assert client.put("/api/models/cloud/nobody", json={"key": KEY}).status_code == 404
    assert client.get("/api/models/cloud/openai/models").status_code == 422


def test_other_websites_cannot_set_a_key(client):
    response = client.put("/api/models/cloud/openai", json={"key": KEY}, headers={"Origin": "https://evil.example"})
    assert response.status_code == 403


def test_a_service_of_ones_own_needs_an_address(client, container):
    assert client.put("/api/models/cloud/custom", json={"key": KEY}).status_code == 422
    sent = client.put("/api/models/cloud/custom", json={"key": KEY, "url": "http://e.com/v1"})
    assert sent.status_code == 422 and "https" in sent.text
    assert client.put("/api/models/cloud/custom", json={"key": KEY, "url": "https://e.com/v1"}).status_code == 200
    # A name that the service does not list can be typed.
    client.put("/api/models/cloud/custom/models", json={"models": ["my/model"]})
    assert any(m["ref"] == "my/model" and m["chosen"] for m in container.cloud.available("custom"))


def test_images_go_to_the_cloud_only_if_its_model_writes_the_requirement(client, container):
    class Seeing(Simulated):
        def list_models(self):
            return [ModelInfo("eyes", supports_tools=True, supports_vision=True)]

    container.cloud._factory = lambda preset, connection, timeout: Seeing(connection.key)
    container.cloud.connect("openai", KEY)
    container.cloud.choose("openai", ["eyes"])
    assert container.models.for_images() is None
    eyes = next(m for m in container.models.all_models() if m.model_ref == "eyes")
    container.models.assign("requirements_writer", eyes.id)
    assert container.models.for_images().model_ref == "eyes"
