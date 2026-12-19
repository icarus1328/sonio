"""Claude models through Anthropic's own SDK. Optional, see cloud.py."""

import base64
import ssl
import time
from typing import Any

import anthropic
import httpx2
from pydantic import BaseModel

from aep.domain.errors import (
    DegenerateOutputError,
    OperationCancelled,
    ProviderError,
    ProviderUnavailableError,
)
from aep.model_runtime.cloud import CloudPreset, CloudProvider, image_type, paired
from aep.model_runtime.types import Cancelled, ChatRequest, ChatResult, Message, ModelInfo, ToolInvocation

_EFFORTS = ("low", "medium", "high", "xhigh", "max")


class ClaudeProvider(CloudProvider):
    def __init__(
        self, preset: CloudPreset, key: str, timeout_s: float, transport: httpx2.BaseTransport | None = None
    ) -> None:
        super().__init__(preset)
        # The certificates of Windows, which include those of a company proxy.
        http = anthropic.DefaultHttpxClient(verify=ssl.create_default_context(), transport=transport)
        self._client = anthropic.Anthropic(
            api_key=key,
            base_url=preset.url,  # not from the environment: the key belongs to this address
            timeout=anthropic.Timeout(timeout_s, connect=15),
            http_client=http,
        )

    def list_models(self) -> list[ModelInfo]:
        try:
            found = [_describe(m) for m in self._client.models.list(limit=100)]
        except anthropic.APIError as exc:
            raise self._failure(exc) from exc
        self.problem = None
        return found

    def chat(self, request: ChatRequest, cancelled: Cancelled) -> ChatResult:
        started = time.monotonic()
        options = _options(request)
        for _ in range(3):
            try:
                message, first = self._stream(options, cancelled)
                break
            except anthropic.BadRequestError as exc:
                text = str(exc.message).lower()
                if "thinking" in text and "block" in text and _has_thinking(options["messages"]):
                    # The history was shortened, and thoughts only count in the conversation that produced them.
                    options["messages"] = _messages(request.messages, keep_thoughts=False)
                elif "format" in options.get("output_config", {}) and ("schema" in text or "grammar" in text):
                    del options["output_config"]["format"]  # the prompt shows the format as well, and it is checked
                else:
                    raise self._failure(exc, request.model) from exc
            except anthropic.APIError as exc:
                raise self._failure(exc, request.model) from exc
        else:
            raise ProviderError(f"Anthropic rejected the request to {request.model}.")
        self.problem = None
        if message.stop_reason == "refusal":
            why = message.stop_details.explanation if message.stop_details else None
            raise ProviderError(f"{request.model} refused to answer. {why or 'Choose another model for this work.'}")
        cut_off = message.stop_reason in ("max_tokens", "model_context_window_exceeded")
        texts = [b.text for b in message.content if b.type == "text"]
        # An answer that was cut off can end in the middle of a call, so none of its calls is carried out.
        calls = [
            ToolInvocation(b.name, b.input if isinstance(b.input, dict) else {}, b.id)
            for b in message.content
            if b.type == "tool_use" and not cut_off
        ]
        usage, now = message.usage, time.monotonic()
        read, written = usage.cache_read_input_tokens or 0, usage.cache_creation_input_tokens or 0
        return ChatResult(
            content="".join(texts),
            tool_calls=calls,
            thinking="\n".join(b.thinking for b in message.content if b.type == "thinking"),
            prompt_tokens=usage.input_tokens + read + written,
            completion_tokens=usage.output_tokens,
            load_ms=0,
            eval_ms=int((now - first) * 1000),
            total_ms=int((now - started) * 1000),
            finish_reason="length" if cut_off else "stop",
            state=[b.to_dict() for b in message.content] if calls else None,
            cache_read_tokens=read,
            cache_write_tokens=written,
        )

    def _stream(self, options: dict[str, Any], cancelled: Cancelled) -> tuple[anthropic.types.Message, float]:
        first: float | None = None
        try:
            with self._client.messages.stream(**options) as stream:
                for _ in stream:
                    first = first or time.monotonic()
                    if cancelled():
                        raise OperationCancelled("Inference was cancelled.")
                return stream.get_final_message(), first or time.monotonic()
        except httpx2.HTTPError as exc:
            raise ProviderUnavailableError(f"The connection to Anthropic failed: {type(exc).__name__}") from exc
        except ValueError as exc:
            raise DegenerateOutputError("The model wrote a tool call that cannot be read.") from exc

    def _failure(self, exc: anthropic.APIError, model: str = "") -> ProviderError:
        detail = _detail(exc)
        match exc:
            case anthropic.AuthenticationError():
                return self.refused("Anthropic rejected the API key. Enter a valid one in Neural Core.")
            case anthropic.PermissionDeniedError():
                return ProviderError(f"Anthropic does not allow this for your key: {detail}")
            case anthropic.NotFoundError():
                return ProviderError(f"Anthropic does not offer {model or 'this'}: {detail}")
            case anthropic.APIStatusError() if exc.status_code == 402 or "credit balance" in detail.lower():
                return self.refused(f"The Anthropic account has no credit left: {detail}")
            case anthropic.RateLimitError() | anthropic.InternalServerError():
                return ProviderUnavailableError(f"Anthropic is busy or out of order: {detail}")
            case anthropic.APIConnectionError():
                return ProviderUnavailableError("Anthropic could not be reached. Check the internet connection.")
            case anthropic.APIStatusError() if exc.status_code >= 500:
                return ProviderUnavailableError(f"Anthropic is busy or out of order: {detail}")
        return ProviderError(f"Anthropic rejected the request: {detail}")


def _detail(exc: anthropic.APIError) -> str:
    body = exc.body
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])[:400]
    return str(exc.message)[:400]


def _describe(model: anthropic.types.ModelInfo) -> ModelInfo:
    can = _plain(model.capabilities)

    def supports(*path: str) -> bool:
        value: Any = can
        for name in path:
            value = value.get(name) if isinstance(value, dict) else None
        return isinstance(value, dict) and bool(value.get("supported"))

    reasons = supports("thinking", "types", "adaptive")
    return ModelInfo(
        model_ref=model.id,
        max_context=model.max_input_tokens,
        max_output=model.max_tokens,
        supports_tools=True,
        supports_structured=supports("structured_outputs"),
        supports_thinking=reasons,
        thinking_levels=[e for e in _EFFORTS if supports("effort", e)] if reasons else [],
        supports_vision=supports("image_input"),
    )


def _plain(value: Any) -> dict[str, Any]:
    if isinstance(value, BaseModel):
        return value.model_dump()
    return value if isinstance(value, dict) else {}


def _options(request: ChatRequest) -> dict[str, Any]:
    """Temperature is left out: the API does not accept it any more."""
    options: dict[str, Any] = {
        "model": request.model,
        "max_tokens": request.max_output_tokens,
        "messages": _messages(request.messages),
        # An agent sends the same beginning again with every step. Reading it from the cache costs a fraction.
        "cache_control": {"type": "ephemeral"},
    }
    if system := "\n\n".join(m.content for m in request.messages if m.role == "system"):
        # A fixed point after the tools and the instructions, which stay the same for the whole work of an agent. The
        # moving point above can lose the earlier entry when one step adds much; this one is always found again.
        options["system"] = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
    if request.tools:
        options["tools"] = [
            {"name": t.name, "description": t.description, "input_schema": t.parameters} for t in request.tools
        ]
    output: dict[str, Any] = {}
    if request.supports_thinking:
        options["thinking"] = {"type": "adaptive", "display": "summarized"}
        if request.reasoning_effort:
            output["effort"] = request.reasoning_effort
    if request.json_schema:
        output["format"] = {"type": "json_schema", "schema": anthropic.transform_schema(request.json_schema)}
    if output:
        options["output_config"] = output
    return options


def _has_thinking(messages: list[dict[str, Any]]) -> bool:
    return any(
        b.get("type") in ("thinking", "redacted_thinking")
        for m in messages
        if isinstance(m["content"], list)
        for b in m["content"]
    )


def _messages(messages: list[Message], *, keep_thoughts: bool = True) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for message in paired([m for m in messages if m.role != "system"]):
        blocks: list[dict[str, Any]]
        if message.role == "tool":
            blocks = [{"type": "tool_result", "tool_use_id": message.tool_call_id, "content": message.content}]
            if out and out[-1]["role"] == "user" and out[-1]["content"][0]["type"] == "tool_result":
                out[-1]["content"] += blocks  # the results of one answer belong together
                continue
        elif message.role == "assistant" and message.state and keep_thoughts:
            blocks = list(message.state)  # exactly as it came, which its thoughts depend on
        else:
            pictures = [
                {"type": "base64", "media_type": image_type(i), "data": base64.standard_b64encode(i).decode()}
                for i in message.images
            ]
            blocks = [{"type": "image", "source": p} for p in pictures]
            if message.content.strip():
                blocks.append({"type": "text", "text": message.content})
            blocks += [
                {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments} for c in message.tool_calls
            ]
            blocks = blocks or [{"type": "text", "text": "(no answer)"}]
        out.append({"role": "assistant" if message.role == "assistant" else "user", "content": blocks})
    return out
