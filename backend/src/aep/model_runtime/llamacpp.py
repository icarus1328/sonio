"""llama.cpp provider, for a llama-server process the developer runs.

llama-server loads one model with a fixed context when it starts, so per-request context length, GPU layers and
unloading are controlled by its command line and not from here.
"""

import json
import time
from typing import Any

import httpx

from aep.domain.errors import OperationCancelled, ProviderError, ProviderUnavailableError
from aep.model_runtime.types import (
    Cancelled,
    ChatRequest,
    ChatResult,
    LoadedModel,
    Message,
    ModelInfo,
    ProviderHealth,
    ToolInvocation,
)


class LlamaCppProvider:
    name = "llamacpp"

    def __init__(self, url: str, timeout_s: float, transport: httpx.BaseTransport | None = None) -> None:
        timeout = httpx.Timeout(timeout_s, connect=5)
        self._http = httpx.Client(base_url=url, timeout=timeout, trust_env=False, transport=transport)

    def _get(self, path: str) -> dict[str, Any]:
        try:
            response = self._http.get(path, timeout=10)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderUnavailableError(f"llama-server is not reachable at {self._http.base_url}: {exc}") from exc

    def health(self) -> ProviderHealth:
        try:
            status = self._get("/health").get("status")
        except ProviderError as exc:
            return ProviderHealth(False, exc.message)
        return ProviderHealth(status == "ok", f"llama-server reports '{status}'.")

    def list_models(self) -> list[ModelInfo]:
        props = self._get("/props")
        template = props.get("chat_template")
        switchable = "enable_thinking" in (template or "")
        models = []
        for entry in self._get("/v1/models").get("data", []):
            meta = entry.get("meta") or {}
            models.append(
                ModelInfo(
                    model_ref=entry["id"],
                    weights_bytes=meta.get("size"),
                    max_context=props.get("default_generation_settings", {}).get("n_ctx"),
                    supports_tools=bool(template and "tools" in template),
                    supports_structured=True,
                    supports_thinking=switchable,
                    thinking_levels=["off", "on"] if switchable else [],
                    chat_template=template,
                )
            )
        return models

    def loaded_models(self) -> list[LoadedModel]:
        # llama-server does not report how its memory is split between GPU and CPU.
        return [LoadedModel(m.model_ref, m.weights_bytes or 0, 0, m.max_context) for m in self.list_models()]

    def unload(self, model_ref: str) -> None:
        """Not supported: the model lives as long as the llama-server process."""

    def chat(self, request: ChatRequest, cancelled: Cancelled) -> ChatResult:
        started = time.monotonic()
        stream = _StreamState()
        try:
            with self._http.stream("POST", "/v1/chat/completions", json=_chat_body(request)) as response:
                if response.status_code >= 400:
                    response.read()
                    raise ProviderError(f"llama-server rejected the request: {response.text[:500]}")
                for line in response.iter_lines():
                    if cancelled():
                        raise OperationCancelled("Inference was cancelled.")
                    if line.startswith("data:") and stream.feed(line[5:].strip()):
                        break
        except (httpx.HTTPError, json.JSONDecodeError) as exc:
            raise ProviderUnavailableError(
                f"The connection to llama-server failed: {exc or type(exc).__name__}"
            ) from exc
        if not stream.done:
            raise ProviderUnavailableError("llama-server ended the response before it was complete.")
        return ChatResult(
            content="".join(stream.content),
            tool_calls=[_decode_call(c) for _, c in sorted(stream.calls.items())],
            thinking="".join(stream.thinking),
            prompt_tokens=stream.usage.get("prompt_tokens", 0),
            completion_tokens=stream.usage.get("completion_tokens", 0),
            load_ms=0,
            eval_ms=int(stream.timings.get("predicted_ms", 0)),
            total_ms=int((time.monotonic() - started) * 1000),
            finish_reason=stream.finish,
        )


class _StreamState:
    """Accumulates an OpenAI-style event stream, in which tool calls arrive in fragments."""

    def __init__(self) -> None:
        self.content: list[str] = []
        self.thinking: list[str] = []
        self.calls: dict[int, dict[str, str]] = {}
        self.finish = "stop"
        self.usage: dict[str, Any] = {}
        self.timings: dict[str, Any] = {}
        self.done = False

    def feed(self, payload: str) -> bool:
        if payload == "[DONE]":
            self.done = True
            return True
        chunk = json.loads(payload)
        if "error" in chunk:
            raise ProviderError(f"llama-server failed while generating: {chunk['error']}")
        self.usage = chunk.get("usage") or self.usage
        self.timings = chunk.get("timings") or self.timings
        for choice in chunk.get("choices", []):
            self.finish = choice.get("finish_reason") or self.finish
            delta = choice.get("delta", {})
            self.content.append(delta.get("content") or "")
            self.thinking.append(delta.get("reasoning_content") or "")
            for part in delta.get("tool_calls") or []:
                call = self.calls.setdefault(part.get("index", 0), {"id": "", "name": "", "arguments": ""})
                call["id"] = part.get("id") or call["id"]
                call["name"] += part.get("function", {}).get("name") or ""
                call["arguments"] += part.get("function", {}).get("arguments") or ""
        return False


def _chat_body(request: ChatRequest) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": request.model,
        "messages": [_encode(m) for m in request.messages],
        "max_tokens": request.max_output_tokens,
        "temperature": request.temperature,
        "top_p": request.top_p,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if request.tools:
        body["tools"] = [{"type": "function", "function": t.__dict__} for t in request.tools]
    if request.json_schema:
        schema = {"name": "output", "schema": request.json_schema, "strict": True}
        body["response_format"] = {"type": "json_schema", "json_schema": schema}
    if request.reasoning_effort in ("off", "on"):
        body["chat_template_kwargs"] = {"enable_thinking": request.reasoning_effort == "on"}
    elif request.reasoning_effort:
        body["reasoning_effort"] = request.reasoning_effort
    if request.seed is not None:
        body["seed"] = request.seed
    return body


def _decode_call(call: dict[str, str]) -> ToolInvocation:
    try:
        arguments = json.loads(call["arguments"] or "{}")
    except json.JSONDecodeError:
        arguments = {"_invalid_json": call["arguments"]}  # rejected by the tool's own validation
    return ToolInvocation(call["name"], arguments if isinstance(arguments, dict) else {}, call["id"])


def _encode(message: Message) -> dict[str, Any]:
    out: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        out["tool_calls"] = [
            {
                "id": c.id,
                "type": "function",
                "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
            }
            for c in message.tool_calls
        ]
    if message.thinking:
        out["reasoning_content"] = message.thinking
    if message.tool_call_id:
        out["tool_call_id"] = message.tool_call_id
    return out
