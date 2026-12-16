"""Tests with REAL inference through a local Ollama. Nothing is mocked. Run with: pytest -m live_model"""

import json

import pytest
from pydantic import BaseModel

from aep.application.container import default_providers
from aep.domain.errors import OperationCancelled
from aep.model_runtime.cloud import PRESETS, OpenAICompatibleProvider
from aep.model_runtime.gateway import ModelGateway
from aep.model_runtime.registry import ModelRegistry
from aep.model_runtime.scheduler import InferenceScheduler
from aep.model_runtime.types import ChatRequest, Message, ToolSpec

pytestmark = pytest.mark.live_model


@pytest.fixture
def live(settings, db):
    providers = default_providers(settings)
    if not providers["ollama"].health().ok:
        pytest.skip("Ollama is not running")
    registry = ModelRegistry(db, providers, settings.ram_reserve_mb)
    registry.refresh()
    if not registry.assignments():
        pytest.skip("No installed model supports tools")
    return ModelGateway(settings, registry, InferenceScheduler()), registry.for_role("default")


def test_chat_reports_real_usage(live):
    gateway, model = live
    result = gateway.chat(model, [Message("user", "Reply with the single word: ready")], label="t")
    assert "ready" in result.content.lower() and result.prompt_tokens > 0 and result.tokens_per_second


def test_structured_output(live):
    class City(BaseModel):
        city: str
        country: str

    gateway, model = live
    answer = gateway.structured(model, [Message("user", "The Eiffel Tower: which city and country?")], City, label="t")
    assert (answer.city, answer.country) == ("Paris", "France")


def test_tool_call(live):
    gateway, model = live
    schema = {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}
    tool = ToolSpec("get_weather", "Current weather in a city", schema)
    result = gateway.chat(model, [Message("user", "What is the weather in Oslo?")], label="t", tools=[tool])
    assert result.tool_calls[0].name == "get_weather" and result.tool_calls[0].arguments == {"city": "Oslo"}


def test_generation_can_be_cancelled(live):
    gateway, model = live
    calls = iter(range(1000))
    with pytest.raises(OperationCancelled):
        prompt = [Message("user", "Count from 1 to 5000 in words.")]
        gateway.chat(model, prompt, label="t", cancelled=lambda: next(calls) > 20)


def test_the_way_cloud_models_are_used(live, settings):
    """Ollama also speaks the format of OpenAI, so it stands in for a cloud provider. Nothing leaves this computer."""
    _, model = live
    cloud = OpenAICompatibleProvider(PRESETS["custom"], "", f"{settings.ollama_url}/v1", 600)
    assert model.model_ref in {m.model_ref for m in cloud.list_models()}
    schema = {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}
    tool = ToolSpec("get_weather", "Current weather in a city", schema)
    question = Message("user", "What is the weather in Oslo? Use the tool, then answer in one sentence.")

    def ask(messages, **more):
        return cloud.chat(ChatRequest(model.model_ref, messages, 8192, 2000, 0.2, 0.9, **more), lambda: False)

    first = ask([question], tools=[tool])
    assert [(c.name, c.arguments) for c in first.tool_calls] == [("get_weather", {"city": "Oslo"})]
    said = Message("assistant", first.content, tool_calls=first.tool_calls, state=first.state)
    outcome = Message("tool", "-7 degrees, snow", tool_name="get_weather", tool_call_id=first.tool_calls[0].id)
    second = ask([question, said, outcome], tools=[tool])
    assert "7" in second.content and second.prompt_tokens > first.prompt_tokens > 0
    answer = ask([Message("user", "The city of the Eiffel Tower, as JSON with the key city.")], json_schema=schema)
    assert json.loads(answer.content)["city"] == "Paris"
