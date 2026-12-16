"""Model runtime tests with mocked HTTP. See test_live_model.py for real inference."""

import json
import threading
import time

import httpx
import pytest
from pydantic import BaseModel, Field
from scripted import ScriptedProvider

from aep.database.models import ModelConfiguration, ModelEvaluation, RoleModel
from aep.domain.errors import (
    ConflictError,
    DegenerateOutputError,
    InvalidInputError,
    ModelOutputError,
    OperationCancelled,
    ProviderError,
    ProviderUnavailableError,
    ResourceError,
)
from aep.model_runtime.gateway import ModelGateway, effort_after
from aep.model_runtime.llamacpp import LlamaCppProvider
from aep.model_runtime.ollama import OllamaProvider, kv_bytes_per_token
from aep.model_runtime.registry import ModelRegistry
from aep.model_runtime.resources import GpuStatus, ResourceSnapshot, estimate_fit
from aep.model_runtime.scheduler import InferenceScheduler
from aep.model_runtime.types import ChatRequest, ChatResult, Message, ModelInfo, ToolInvocation, ToolSpec

REQUEST = ChatRequest("m", [Message("user", "hi")], 4096, 100, 0.2, 0.9, reasoning_effort="low", gpu_layers=20, seed=7)
TOOL = ToolSpec("f", "d", {"type": "object", "properties": {}})


def never():
    return False


def ollama(handler):
    return OllamaProvider("http://x", 5, httpx.MockTransport(handler))


def lines(*items):
    return httpx.Response(200, content="\n".join(json.dumps(i) for i in items))


def test_ollama_reports_how_a_model_reasons():
    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "r", "size": 1}]})
        info = {"general.architecture": "q", "q.block_count": 65, "q.full_attention_interval": 4}
        info |= {"q.attention.head_count": 24, "q.attention.head_count_kv": 4, "q.attention.key_length": 256}
        shown = {
            "capabilities": ["completion", "tools", "thinking"],
            "thinking": {"values": [False, "low", "xhigh"]},
            "parameters": "min_p      0\ntop_p      0.95\ntemperature      1",
            "model_info": info,
        }
        return httpx.Response(200, json=shown)

    model = ollama(handler).list_models()[0]
    assert model.thinking_levels == ["off", "low", "xhigh"] and (model.temperature, model.top_p) == (1, 0.95)
    assert model.kv_bytes_per_token == 2 * 17 * 4 * 256 * 2  # only every fourth layer keeps a growing cache


@pytest.mark.parametrize(("family", "levels"), [("gptoss", ["low", "medium", "high"]), ("qwen3", ["off", "on"])])
def test_older_ollama_versions_do_not_report_levels(family, levels):
    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "r", "size": 1}]})
        return httpx.Response(200, json={"capabilities": ["completion", "thinking"], "details": {"family": family}})

    assert ollama(handler).list_models()[0].thinking_levels == levels


@pytest.mark.parametrize(("effort", "sent"), [("off", False), ("on", True), ("xhigh", "xhigh")])
def test_ollama_receives_the_reasoning_level_and_earlier_reasoning(effort, sent):
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return lines({"done": True})

    call = Message("assistant", "", tool_calls=[ToolInvocation("f", {})], thinking="because")
    history = [Message("user", "hi"), call]
    ollama(handler).chat(ChatRequest(**{**REQUEST.__dict__, "messages": history, "reasoning_effort": effort}), never)
    assert seen["think"] is sent or seen["think"] == sent
    assert seen["messages"][1]["thinking"] == "because" and "thinking" not in seen["messages"][0]


def test_ollama_chat_sends_options_and_assembles_the_stream():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return lines(
            {"message": {"content": "he", "thinking": "hm"}},
            {"message": {"content": "y", "tool_calls": [{"function": {"name": "f", "arguments": {"a": 1}}}]}},
            {"done": True, "done_reason": "stop", "prompt_eval_count": 3, "eval_count": 4, "eval_duration": 2 * 10**9},
        )

    request = ChatRequest(**{**REQUEST.__dict__, "tools": [TOOL], "json_schema": {"type": "object"}})
    result = ollama(handler).chat(request, never)
    assert (result.content, result.thinking, result.prompt_tokens) == ("hey", "hm", 3)
    assert result.tool_calls[0].arguments == {"a": 1} and result.tokens_per_second == 2
    assert seen["options"]["num_ctx"] == 4096 and seen["options"]["num_gpu"] == 20 and seen["options"]["seed"] == 7
    assert (
        seen["think"] == "low" and seen["format"] == {"type": "object"} and seen["tools"][0]["function"]["name"] == "f"
    )


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(404, json={"error": "model not found"}), ProviderError),
        (lines({"message": {"content": "x"}}), ProviderUnavailableError),
        (lines({"error": "boom"}), ProviderError),
        (lines({"error": "prediction aborted, token repeat limit reached"}), DegenerateOutputError),
        (httpx.Response(200, content="not json"), ProviderUnavailableError),
    ],
)
def test_ollama_failures_are_reported(response, error):
    with pytest.raises(error):
        ollama(lambda _: response).chat(REQUEST, never)


@pytest.mark.parametrize("response", [httpx.Response(500, json={"error": "no }"}), lines({"error": "bad call"})])
def test_a_malformed_tool_call_is_the_models_mistake(response):
    request = ChatRequest(**{**REQUEST.__dict__, "tools": [TOOL]})
    with pytest.raises(DegenerateOutputError):  # the gateway tries these again
        ollama(lambda _: response).chat(request, never)


def test_ollama_cancellation_and_outage():
    with pytest.raises(OperationCancelled):
        ollama(lambda _: lines({"message": {"content": "x"}})).chat(REQUEST, lambda: True)

    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    assert ollama(refuse).health().ok is False


def test_llamacpp_assembles_fragmented_tool_calls():
    def event(delta, **extra):
        return "data: " + json.dumps({"choices": [{"delta": delta}], **extra})

    def part(**fn):
        return {"tool_calls": [{"index": 0, "id": "c1", "function": fn}]}

    body = [event({"content": "a"}), event(part(name="f", arguments='{"x":')), event(part(arguments="1}"))]
    body += ["data: " + json.dumps({"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 6}})]
    complete = "\n\n".join([*body, "data: [DONE]"])
    provider = LlamaCppProvider("http://x", 5, httpx.MockTransport(lambda _: httpx.Response(200, content=complete)))
    result = provider.chat(REQUEST, never)
    assert (result.content, result.completion_tokens) == ("a", 6)
    assert (result.tool_calls[0].name, result.tool_calls[0].arguments, result.tool_calls[0].id) == ("f", {"x": 1}, "c1")
    cut = httpx.MockTransport(lambda _: httpx.Response(200, content="\n\n".join(body)))
    with pytest.raises(ProviderUnavailableError):
        LlamaCppProvider("http://x", 5, cut).chat(REQUEST, never)


def test_kv_cache_size():
    info = {
        "q.block_count": 48,
        "q.attention.head_count": 40,
        "q.attention.head_count_kv": 8,
        "q.embedding_length": 5120,
    }
    assert kv_bytes_per_token(info, "q") == 196_608
    assert kv_bytes_per_token({}, "q") is None


@pytest.mark.parametrize(
    ("gigabytes", "gpus", "ram_free", "placement"),
    [
        (9, [16384], 30000, "gpu"),
        (20, [16384], 30000, "partial"),
        (60, [16384], 30000, "too_large"),
        (9, [], 30000, "cpu"),
        (9, [], 9000, "too_large"),
    ],
)
def test_fit_estimates(gigabytes, gpus, ram_free, placement):
    model = ModelConfiguration(weights_bytes=gigabytes * 2**30, kv_bytes_per_token=1000)
    resources = ResourceSnapshot(64000, ram_free, [GpuStatus("g", m, 0) for m in gpus])
    assert estimate_fit(model, 8192, resources, 6000).placement == placement


def test_scheduler_limits_concurrency_and_honours_priority():
    scheduler, order, release = InferenceScheduler(1), [], threading.Event()

    def work(name, priority, hold=False):
        with scheduler.slot("m", name, priority, never):
            order.append(name)
            if hold:
                release.wait(5)

    threads = [threading.Thread(target=work, args=("first", 10, True))]
    threads[0].start()
    while not scheduler.status()["active"]:
        time.sleep(0.01)
    for count, (name, priority) in enumerate([("low", 20), ("normal", 10), ("urgent", 1)], 1):
        threads.append(threading.Thread(target=work, args=(name, priority)))
        threads[-1].start()
        while len(scheduler.status()["waiting"]) < count:
            time.sleep(0.01)
    release.set()
    for thread in threads:
        thread.join(5)
    assert order == ["first", "urgent", "normal", "low"]


def test_scheduler_cancels_waiters_and_bounds_the_queue():
    scheduler = InferenceScheduler(1, max_queue=1)
    with scheduler.slot("m", "a", 1, never):
        with pytest.raises(OperationCancelled), scheduler.slot("m", "b", 1, lambda: True):
            pass
        assert scheduler.status()["waiting"] == []
        stop = threading.Event()

        def wait():
            with pytest.raises(OperationCancelled), scheduler.slot("m", "c", 1, stop.is_set):
                pass

        thread = threading.Thread(target=wait)
        thread.start()
        while not scheduler.status()["waiting"]:
            time.sleep(0.01)
        with pytest.raises(ResourceError), scheduler.slot("m", "d", 1, never):
            pass
        stop.set()
        thread.join(5)


class Catalogue(ScriptedProvider):
    def __init__(self, *models):
        super().__init__()
        self.models = list(models)

    def list_models(self):
        return self.models


def info(ref, gigabytes, tools=True, **extra):
    return ModelInfo(ref, weights_bytes=int(gigabytes * 2**30), max_context=32768, supports_tools=tools, **extra)


@pytest.fixture
def machine(monkeypatch):
    fixed = ResourceSnapshot(64000, 30000, [GpuStatus("g", 16384, 0)])
    monkeypatch.setattr("aep.model_runtime.registry.snapshot", lambda: fixed)


def test_registry_default_is_provisional_and_follows_installed_models(db, machine):
    provider = Catalogue(info("big", 60), info("good", 9), info("small", 2), info("no-tools", 12, tools=False))
    registry = ModelRegistry(db, {"scripted": provider}, 6000)
    with pytest.raises(ConflictError):
        registry.for_role("default")
    registry.refresh()
    assert registry.for_role("qa_engineer").model_ref == "good"
    assert registry.assignments()[0].provisional is True
    provider.models = [info("small", 2)]
    registry.refresh()
    assert registry.for_role("default").model_ref == "small"


def test_registry_assignment_and_settings(db, machine):
    registry = ModelRegistry(db, {"scripted": Catalogue(info("a", 9), info("b", 2), info("c", 1, tools=False))}, 6000)
    registry.refresh()
    ids = {m.model_ref: m.id for m in registry.all_models()}
    registry.assign("qa_engineer", ids["b"])
    assert (registry.for_role("qa_engineer").model_ref, registry.for_role("x").model_ref) == ("b", "a")
    registry.assign("qa_engineer", None)
    assert registry.for_role("qa_engineer").model_ref == "a"
    with pytest.raises(InvalidInputError):
        registry.assign("default", ids["c"])
    assert registry.configure(ids["a"], {"context_length": 8192}).context_length == 8192
    for bad in [{"context_length": 99999}, {"temperature": 5}, {"model_ref": "x"}, {"reasoning_effort": "high"}]:
        with pytest.raises(InvalidInputError):
            registry.configure(ids["a"], bad)
    registry.refresh()
    assert registry.get(ids["a"]).context_length == 8192  # discovery keeps the developer's settings


def test_a_reasoning_model_gets_room_and_its_own_sampling(db, machine):
    thinker = info("t", 2, supports_thinking=True, thinking_levels=["off", "low"], temperature=1.0, top_p=0.95)
    registry = ModelRegistry(db, {"scripted": Catalogue(thinker, info("plain", 1))}, 6000)
    registry.refresh()
    model, plain = registry.all_models()
    assert (model.context_length, model.max_output_tokens, model.temperature, model.top_p) == (32768, 12288, 1.0, 0.95)
    assert (plain.context_length, plain.max_output_tokens, plain.temperature) == (16384, 4096, 0.2)
    assert registry.configure(model.id, {"reasoning_effort": "low"}).reasoning_effort == "low"
    with pytest.raises(InvalidInputError, match="off, low"):
        registry.configure(model.id, {"reasoning_effort": "xhigh"})


def test_settings_that_leave_no_room_are_refused(db, machine):
    registry = ModelRegistry(db, {"scripted": Catalogue(info("a", 2))}, 6000)
    registry.refresh()
    model = registry.all_models()[0]
    with pytest.raises(InvalidInputError, match="at most half"):
        registry.configure(model.id, {"context_length": 4096})
    changed = registry.configure(model.id, {"context_length": 4096, "max_output_tokens": 2048})
    assert (changed.context_length, changed.max_output_tokens) == (4096, 2048)


def test_memory_is_only_judged_when_memory_settings_change(db, monkeypatch):
    full = ResourceSnapshot(64000, 100, [])
    monkeypatch.setattr("aep.model_runtime.registry.snapshot", lambda: full)
    registry = ModelRegistry(db, {"scripted": Catalogue(info("a", 9))}, 6000)
    registry.refresh()
    model = registry.all_models()[0]
    assert registry.configure(model.id, {"use_skills": True}).use_skills is True
    with pytest.raises(InvalidInputError, match="more than"):
        registry.configure(model.id, {"context_length": 8192})
    for bad in [{"use_skills": None}, {"use_skills": "yes"}]:
        with pytest.raises(InvalidInputError):
            registry.configure(model.id, bad)


def test_a_form_that_sends_every_field_changes_only_what_differs(db, monkeypatch):
    monkeypatch.setattr("aep.model_runtime.registry.snapshot", lambda: ResourceSnapshot(64000, 100, []))
    registry = ModelRegistry(db, {"scripted": Catalogue(info("a", 9))}, 6000)
    registry.refresh()
    model = registry.all_models()[0]
    form = {"context_length": model.context_length, "max_output_tokens": model.max_output_tokens}
    assert registry.configure(model.id, {**form, "temperature": 0.2, "use_skills": True}).use_skills is True


def test_small_models_leave_room_for_the_task(db, machine):
    small = ModelInfo("s", weights_bytes=1, max_context=2048, supports_tools=True)
    registry = ModelRegistry(db, {"scripted": Catalogue(small)}, 6000)
    registry.refresh()
    model = registry.all_models()[0]
    assert (model.context_length, model.max_output_tokens) == (2048, 1024)


def test_more_context_never_moves_a_reasoning_model_to_slower_memory(db, machine):
    thinker = info("t", 9, supports_thinking=True, thinking_levels=["off", "low"], kv_bytes_per_token=250_000)
    registry = ModelRegistry(db, {"scripted": Catalogue(thinker)}, 6000)
    registry.refresh()
    model = registry.all_models()[0]
    assert registry.fit(model).placement == "gpu" and model.context_length < 32768
    assert model.max_output_tokens <= model.context_length // 2


@pytest.mark.parametrize(
    ("levels", "least"), [(["on", "off"], "off"), (["high", "medium", "low"], "low"), (["x"], "x"), ([], None)]
)
def test_the_least_reasoning_is_found_in_any_order(levels, least):
    spent = ChatResult("", [], "long", 1, 1, 0, 1, 1, "length")
    assert effort_after(spent, ModelConfiguration(thinking_levels=levels)) == least


def test_a_model_from_an_earlier_version_gets_reasoning_defaults_once(db, machine):
    registry = ModelRegistry(db, {"scripted": Catalogue(info("t", 2))}, 6000)
    registry.refresh()  # that version did not know that the model reasons
    reasoning = {"supports_thinking": True, "thinking_levels": ["off", "low"], "temperature": 1.0}
    registry.providers["scripted"].models = [info("t", 2, **reasoning)]
    registry.refresh()
    model = registry.all_models()[0]
    assert (model.context_length, model.max_output_tokens, model.temperature) == (32768, 12288, 1.0)
    registry.configure(model.id, {"temperature": 0.2, "reasoning_effort": "low"})
    registry.refresh()
    assert registry.get(model.id).temperature == 0.2
    registry.providers["scripted"].models = [info("t", 2, **{**reasoning, "thinking_levels": ["off", "on"]})]
    registry.refresh()
    assert registry.get(model.id).reasoning_effort is None  # this level no longer exists


def test_recommendation_uses_latest_measurements_only(db, machine):
    registry = ModelRegistry(db, {"scripted": Catalogue(info("a", 9), info("b", 2))}, 6000)
    registry.refresh()
    assert registry.recommendation() is None
    ids = {m.model_ref: m.id for m in registry.all_models()}
    for ref, score in [("a", 0.9), ("b", 0.6), ("a", 0.5)]:
        with db.session() as s:
            s.add(ModelEvaluation(model_id=ids[ref], suite_version="1", status="COMPLETED", score=score))
    assert registry.recommendation()["model_ref"] == "b"


class Answer(BaseModel):
    value: int


@pytest.fixture
def gateway(settings, db):
    provider = ScriptedProvider()
    registry = ModelRegistry(db, {"scripted": provider}, 0)
    registry.refresh()
    fast = settings.model_copy(update={"inference_retry_delay_s": 0})
    return ModelGateway(fast, registry, InferenceScheduler()), provider, registry.for_role("default")


def test_limits_of_the_answer_format_are_checked_but_not_shown(gateway):
    class Titled(BaseModel):
        title: str = Field(min_length=3, max_length=120, description="Short")

    gate, provider, model = gateway
    provider.script("Titled", {"title": "x" * 121}, {"title": "ok!"})
    gate.structured(model, [Message("user", "q")], Titled, label="t")
    first, second = provider.requests
    assert "120" not in first.messages[-1].content and "Short" in first.messages[-1].content
    assert "maxLength" not in first.json_schema["properties"]["title"]  # decoding would cut the text off there
    assert "120" in second.messages[-1].content  # reported once it is exceeded


def test_reasoning_that_leaves_no_room_for_the_answer_is_reduced(gateway):
    gate, provider, model = gateway
    model.thinking_levels, model.reasoning_effort = ["off", "low", "medium"], "medium"
    cut_off = ChatResult("", [], "so long", 1, 1, 0, 1, 1, "length")
    provider.script("Answer", cut_off, {"value": 1})
    assert gate.structured(model, [Message("user", "q")], Answer, label="t").value == 1
    assert [r.reasoning_effort for r in provider.requests] == ["medium", "off"]


def test_typographic_hyphens_become_ones_that_can_be_typed(gateway):
    class Command(BaseModel):
        name: str

    gate, provider, model = gateway
    provider.script("Command", '{"name": "log\u202fsign\u2011in"}')
    assert gate.structured(model, [Message("user", "q")], Command, label="t").name == "log sign-in"


def test_structured_output_is_corrected_with_the_reason(gateway):
    gate, provider, model = gateway

    def positive(answer):
        if answer.value < 0:
            raise ValueError("value must not be negative")

    provider.script("Answer", "not json", {"value": -1}, {"value": 3})
    assert gate.structured(model, [Message("user", "q")], Answer, label="t", validate=positive).value == 3
    assert "value must not be negative" in provider.requests[-1].messages[-1].content
    assert '"value"' in provider.requests[0].messages[0].content  # the model is shown the schema
    provider.script("Answer", "x", "x")
    with pytest.raises(ModelOutputError):
        gate.structured(model, [Message("user", "q")], Answer, label="t", attempts=2)


def test_repetition_is_retried_with_more_variety(gateway):
    gate, provider, model = gateway
    provider.script("hello", DegenerateOutputError("loop"), ProviderUnavailableError("down"), "fine")
    assert gate.chat(model, [Message("user", "hello")], label="t").content == "fine"
    first, second, _ = [r.temperature for r in provider.requests]
    assert second > first


def test_model_that_would_exhaust_memory_is_not_loaded(settings, db, monkeypatch):
    provider = Catalogue(info("huge", 9))
    registry = ModelRegistry(db, {"scripted": provider}, 6000)
    tiny = ResourceSnapshot(8000, 7000, [])
    monkeypatch.setattr("aep.model_runtime.registry.snapshot", lambda: tiny)
    registry.refresh()
    with db.session() as s:
        assert s.get(RoleModel, "default") is None
    gate = ModelGateway(settings, registry, InferenceScheduler())
    with pytest.raises(ResourceError, match="Reduce its context length"):
        gate.chat(registry.all_models()[0], [Message("user", "hello")], label="t")
    assert provider.requests == []
