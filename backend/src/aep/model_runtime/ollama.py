"""Ollama provider, using its native API."""

import base64
import json
import re
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import httpx

from aep.domain.errors import DegenerateOutputError, OperationCancelled, ProviderError, ProviderUnavailableError
from aep.model_runtime.types import (
    Cancelled,
    ChatRequest,
    ChatResult,
    LoadedModel,
    Message,
    ModelInfo,
    ProviderHealth,
    ToolInvocation,
    ToolSpec,
)

Progress = Callable[[int, int, str], None]  # bytes done, bytes in total, what is happening


class OllamaProvider:
    name = "ollama"

    def __init__(self, url: str, timeout_s: float, transport: httpx.BaseTransport | None = None) -> None:
        # trust_env=False: a corporate proxy must never see loopback inference traffic.
        timeout = httpx.Timeout(timeout_s, connect=5)
        self._http = httpx.Client(base_url=url, timeout=timeout, trust_env=False, transport=transport)

    def _call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = self._http.request(method, path, **kwargs)
            response.raise_for_status()
            return response.json() if response.content else {}
        except httpx.HTTPStatusError as exc:
            raise ProviderError(f"Ollama rejected the request: {_error_text(exc.response)}") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderUnavailableError(f"Ollama is not reachable at {self._http.base_url}: {exc}") from exc

    def health(self) -> ProviderHealth:
        try:
            version = self._call("GET", "/api/version", timeout=5).get("version")
        except ProviderError as exc:
            return ProviderHealth(False, exc.message)
        return ProviderHealth(True, "Ollama is responding.", version)

    def list_models(self) -> list[ModelInfo]:
        return [self._describe(m) for m in self._call("GET", "/api/tags", timeout=15).get("models", [])]

    def _describe(self, tag: dict[str, Any]) -> ModelInfo:
        shown = self._call("POST", "/api/show", json={"model": tag["name"]}, timeout=15)
        details, info = shown.get("details", {}), shown.get("model_info", {})
        arch = info.get("general.architecture", "")
        capabilities = set(shown.get("capabilities", []))
        completion = "completion" in capabilities
        return ModelInfo(
            model_ref=tag["name"],
            family=details.get("family"),
            parameter_size=details.get("parameter_size"),
            quantization=details.get("quantization_level"),
            weights_bytes=tag.get("size"),
            kv_bytes_per_token=kv_bytes_per_token(info, arch),
            max_context=info.get(f"{arch}.context_length"),
            supports_tools="tools" in capabilities,
            supports_structured=completion,  # Ollama constrains decoding itself, so every chat model qualifies
            supports_thinking="thinking" in capabilities,
            supports_completion=completion,
            supports_vision="vision" in capabilities,
            thinking_levels=_thinking_levels(shown) if "thinking" in capabilities else [],
            temperature=_parameter(shown, "temperature"),
            top_p=_parameter(shown, "top_p"),
            chat_template=shown.get("template"),
        )

    def loaded_models(self) -> list[LoadedModel]:
        return [
            LoadedModel(m["name"], m.get("size", 0), m.get("size_vram", 0), m.get("context_length"))
            for m in self._call("GET", "/api/ps", timeout=10).get("models", [])
        ]

    def unload(self, model_ref: str) -> None:
        self._call("POST", "/api/generate", json={"model": model_ref, "keep_alive": 0}, timeout=60)

    def digests(self) -> dict[str, str]:
        """The exact version of every installed model."""
        models = self._call("GET", "/api/tags", timeout=5).get("models", [])
        return {m["name"]: str(m.get("digest", "")).removeprefix("sha256:") for m in models}

    def delete(self, model_ref: str) -> None:
        self._call("DELETE", "/api/delete", json={"model": model_ref}, timeout=60)

    def pull(self, model_ref: str, progress: Progress, cancelled: Cancelled) -> None:
        """Download a model. Ollama checks the files, and continues an earlier attempt that was interrupted."""
        parts: dict[str, tuple[int, int]] = {}
        try:
            with self._http.stream("POST", "/api/pull", json={"model": model_ref}) as response:
                if response.status_code >= 400:
                    response.read()
                    raise ProviderError(f"Ollama could not download {model_ref}: {_error_text(response)}")
                for line in response.iter_lines():
                    if cancelled():  # leaving the block closes the connection, which stops the download
                        raise OperationCancelled("The download was cancelled.")
                    if not line:
                        continue
                    chunk = json.loads(line)
                    if "error" in chunk:
                        raise ProviderError(f"Ollama could not download {model_ref}: {str(chunk['error'])[:500]}")
                    if chunk.get("status") == "success":
                        return
                    if digest := chunk.get("digest"):
                        parts[digest] = (chunk.get("completed") or 0, chunk.get("total") or 0)
                    waiting = "" if digest else str(chunk.get("status", ""))
                    progress(sum(d for d, _ in parts.values()), sum(t for _, t in parts.values()), waiting)
        except (httpx.HTTPError, json.JSONDecodeError) as exc:
            raise ProviderUnavailableError(f"The connection to Ollama failed: {exc or type(exc).__name__}") from exc
        raise ProviderUnavailableError("Ollama ended the download before it was complete.")

    def chat(self, request: ChatRequest, cancelled: Cancelled) -> ChatResult:
        body = _chat_body(request)
        started = time.monotonic()
        content: list[str] = []
        thinking: list[str] = []
        calls: list[ToolInvocation] = []
        try:
            with self._http.stream("POST", "/api/chat", json=body) as response:
                if response.status_code >= 400:
                    response.read()
                    if response.status_code >= 500 and request.tools:
                        # Usually a malformed tool call by the model, which Ollama reports as its own failure.
                        raise DegenerateOutputError(f"Ollama failed while generating: {_error_text(response)}")
                    raise ProviderError(f"Ollama rejected the request: {_error_text(response)}")
                for line in response.iter_lines():
                    if cancelled():  # leaving the block closes the connection, which stops generation
                        raise OperationCancelled("Inference was cancelled.")
                    if not line:
                        continue
                    chunk = json.loads(line)
                    if "repeat limit" in str(chunk.get("error", "")):
                        raise DegenerateOutputError("The model repeated itself without end.")
                    if "error" in chunk:
                        kind = DegenerateOutputError if request.tools else ProviderError
                        raise kind(f"Ollama failed while generating: {chunk['error']}")
                    message = chunk.get("message", {})
                    content.append(message.get("content") or "")
                    thinking.append(message.get("thinking") or "")
                    for call in message.get("tool_calls") or []:
                        fn = call.get("function", {})
                        calls.append(ToolInvocation(fn.get("name", ""), fn.get("arguments") or {}))
                    if request.on_piece:  # somebody watches the answer being written
                        for part, piece in (("thinking", thinking[-1]), ("text", content[-1])):
                            if piece:
                                request.on_piece(part, piece)
                        for call in message.get("tool_calls") or []:
                            request.on_piece("tool", str(call.get("function", {}).get("name", "")))
                    if chunk.get("done"):
                        return ChatResult(
                            content="".join(content),
                            tool_calls=calls,
                            thinking="".join(thinking),
                            prompt_tokens=chunk.get("prompt_eval_count", 0),
                            completion_tokens=chunk.get("eval_count", 0),
                            load_ms=chunk.get("load_duration", 0) // 1_000_000,
                            eval_ms=chunk.get("eval_duration", 0) // 1_000_000,
                            total_ms=int((time.monotonic() - started) * 1000),
                            finish_reason=chunk.get("done_reason", "stop"),
                        )
        except (httpx.HTTPError, json.JSONDecodeError) as exc:
            raise ProviderUnavailableError(f"The connection to Ollama failed: {exc or type(exc).__name__}") from exc
        raise ProviderUnavailableError("Ollama ended the response before it was complete.")


def spelled_out(tool: ToolSpec) -> ToolSpec:
    """Say in words what the items of a list look like.

    The templates of some models, gpt-oss among them, show the model a list of objects only as "any[]". It then has to
    guess the fields, and one that guesses wrong a few times stops using the tool.
    """
    notes = []
    for name, schema in tool.parameters.get("properties", {}).items():
        items = schema.get("items") if schema.get("type") == "array" else None
        if not isinstance(items, dict) or items.get("type") != "object":
            continue
        required = set(items.get("required", []))
        fields = []
        for field, inner in items.get("properties", {}).items():
            kind = " or ".join(f'"{v}"' for v in inner["enum"]) if inner.get("enum") else inner.get("type", "text")
            what = f": {inner['description']}" if inner.get("description") else ""
            fields.append(f'"{field}" ({kind}{"" if field in required else ", optional"}{what})')
        notes.append(f" Each item of `{name}` is an object with these fields: {'; '.join(fields)}.")
    return replace(tool, description=tool.description + "".join(notes)) if notes else tool


_SWITCH = {"off": False, "on": True}


def _thinking_levels(shown: dict[str, Any]) -> list[str]:
    values = (shown.get("thinking") or {}).get("values")
    if not isinstance(values, list):
        # Older versions do not report levels. They accept grades only for one family, and a switch for the others.
        graded = (shown.get("details") or {}).get("family") in ("gptoss", "gpt-oss")
        return ["low", "medium", "high"] if graded else ["off", "on"]
    return [v if isinstance(v, str) else "on" if v else "off" for v in values]


def _parameter(shown: dict[str, Any], name: str) -> float | None:
    """A default from the model's own settings, which Ollama lists as text."""
    match = re.search(rf"^{name}\s+([\d.]+)\s*$", shown.get("parameters") or "", re.MULTILINE)
    return float(match[1]) if match else None


def _chat_body(request: ChatRequest) -> dict[str, Any]:
    options: dict[str, Any] = {
        "num_ctx": request.context_length,
        "num_predict": request.max_output_tokens,
        "temperature": request.temperature,
        "top_p": request.top_p,
    }
    if request.gpu_layers is not None:
        options["num_gpu"] = request.gpu_layers
    if request.seed is not None:
        options["seed"] = request.seed
    body: dict[str, Any] = {
        "model": request.model,
        "messages": [_encode(m) for m in request.messages],
        "options": options,
        "stream": True,
        "keep_alive": request.keep_alive,
    }
    if request.tools:
        body["tools"] = [{"type": "function", "function": spelled_out(t).__dict__} for t in request.tools]
    if request.json_schema:
        body["format"] = request.json_schema
    if request.reasoning_effort:
        body["think"] = _SWITCH.get(request.reasoning_effort, request.reasoning_effort)
    return body


def kv_bytes_per_token(info: dict[str, Any], arch: str) -> int | None:
    """Size of the attention cache per token at 16-bit precision. Sliding-window models use less than this."""
    info = {**info, f"{arch}.block_count": _attention_layers(info, arch)}
    layers, heads = info.get(f"{arch}.block_count"), info.get(f"{arch}.attention.head_count")
    kv_heads, width = info.get(f"{arch}.attention.head_count_kv", heads), info.get(f"{arch}.embedding_length")
    if not (isinstance(layers, int) and isinstance(heads, int) and isinstance(kv_heads, int)) or not heads:
        return None
    head = info.get(f"{arch}.attention.key_length") or (width // heads if isinstance(width, int) else None)
    return int(2 * layers * kv_heads * head * 2) if head else None


def _attention_layers(info: dict[str, Any], arch: str) -> Any:
    """Hybrid models keep a growing cache only in every n-th layer."""
    layers, interval = info.get(f"{arch}.block_count"), info.get(f"{arch}.full_attention_interval")
    if isinstance(layers, int) and isinstance(interval, int) and interval > 1:
        return -(-layers // interval)
    return layers


def _encode(message: Message) -> dict[str, Any]:
    out: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        out["tool_calls"] = [{"function": {"name": c.name, "arguments": c.arguments}} for c in message.tool_calls]
    if message.images:
        out["images"] = [base64.b64encode(i).decode() for i in message.images]
    if message.thinking:
        out["thinking"] = message.thinking
    if message.tool_name:
        out["tool_name"] = message.tool_name
    return out


def _error_text(response: httpx.Response) -> str:
    try:
        return str(response.json().get("error", response.text))[:500]
    except ValueError:
        return response.text[:500] or f"HTTP {response.status_code}"
