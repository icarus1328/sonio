"""A scripted model provider, for tests only. It returns prepared answers, so the platform around the model is tested
deterministically. Nothing in the product refers to it. Real inference is covered by test_live_model.py."""

import json
import threading
from collections.abc import Callable
from typing import Any

from aep.model_runtime.types import ChatRequest, ChatResult, LoadedModel, ModelInfo, ProviderHealth, ToolInvocation

Answer = Callable[[ChatRequest], Any]


def call(name: str, **arguments: Any) -> ToolInvocation:
    return ToolInvocation(name, arguments)


class ScriptedProvider:
    name = "scripted"

    def __init__(self) -> None:
        self.requests: list[ChatRequest] = []
        self.answers: dict[str, list[Any]] = {}
        self.gate: threading.Event | None = None
        self.waiting = threading.Event()

    def script(self, who: str, *answers: Any) -> None:
        """Queue answers for requests whose system prompt or schema title contains `who`."""
        self.answers.setdefault(who, []).extend(answers)

    def health(self) -> ProviderHealth:
        return ProviderHealth(True, "scripted")

    def list_models(self) -> list[ModelInfo]:
        return [ModelInfo("scripted-model", weights_bytes=1, max_context=32768, supports_tools=True)]

    def loaded_models(self) -> list[LoadedModel]:
        return []

    def unload(self, model_ref: str) -> None: ...

    def chat(self, request: ChatRequest, cancelled: Callable[[], bool]) -> ChatResult:
        from aep.domain.errors import OperationCancelled

        self.requests.append(request)
        if self.gate:
            self.waiting.set()
            while not self.gate.wait(0.05):
                if cancelled():
                    raise OperationCancelled("cancelled")
        title = (request.json_schema or {}).get("title", "")
        key = title if title in self.answers else request.messages[0].content[:60]
        queue = next((v for k, v in self.answers.items() if k in key and v), None)
        if queue is None and title == "LanguageChoice":
            return ChatResult('{"language": "python"}', [], "", 10, 5, 0, 1, 1, "stop")
        if queue is None:
            who, last = title or request.messages[0].content[:60], request.messages[-1].content[-1500:]
            raise AssertionError(f"No scripted answer for {who!r} after: {last}")
        answer = queue.pop(0)
        if callable(answer):
            answer = answer(request)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, ChatResult):
            return answer
        calls = [answer] if isinstance(answer, ToolInvocation) else answer if isinstance(answer, list) else []
        content = "" if calls else answer if isinstance(answer, str) else json.dumps(answer)
        return ChatResult(content, calls, "", 10, 5, 0, 1, 1, "stop")
