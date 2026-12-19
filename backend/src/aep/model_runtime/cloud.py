"""Models that run at a provider on the internet. Optional: nothing is sent anywhere until a developer connects one."""

import base64
import json
import re
import ssl
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlsplit

import httpx

from aep.domain.errors import InvalidInputError, OperationCancelled, ProviderError, ProviderUnavailableError
from aep.model_runtime.llamacpp import _decode_call, _StreamState
from aep.model_runtime.types import (
    Cancelled,
    ChatRequest,
    ChatResult,
    LoadedModel,
    Message,
    ModelInfo,
    ProviderHealth,
)


@dataclass(frozen=True)
class CloudPreset:
    id: str
    name: str
    models: str  # what the developer knows them by
    url: str
    key_page: str  # where to get a key
    key_path: str = "/models"  # an address that answers only with a valid key


PRESETS = {
    p.id: p
    for p in (
        CloudPreset(
            "anthropic", "Anthropic", "Claude", "https://api.anthropic.com", "https://platform.claude.com/settings/keys"
        ),
        CloudPreset("openai", "OpenAI", "GPT", "https://api.openai.com/v1", "https://platform.openai.com/api-keys"),
        CloudPreset(
            "google",
            "Google",
            "Gemini",
            "https://generativelanguage.googleapis.com/v1beta/openai",
            "https://aistudio.google.com/apikey",
        ),
        CloudPreset("xai", "xAI", "Grok", "https://api.x.ai/v1", "https://console.x.ai"),
        CloudPreset(
            "deepseek", "DeepSeek", "DeepSeek", "https://api.deepseek.com/v1", "https://platform.deepseek.com/api_keys"
        ),
        CloudPreset(
            "mistral", "Mistral", "Mistral", "https://api.mistral.ai/v1", "https://console.mistral.ai/api-keys"
        ),
        CloudPreset(
            "groq", "Groq", "Open models, fast", "https://api.groq.com/openai/v1", "https://console.groq.com/keys"
        ),
        CloudPreset(
            "openrouter",
            "OpenRouter",
            "Many providers, one key",
            "https://openrouter.ai/api/v1",
            "https://openrouter.ai/settings/keys",
            "/key",
        ),
        CloudPreset("custom", "Another service", "Any address that speaks the OpenAI format", "", ""),
    )
}

_NOT_CHAT = re.compile(
    r"embed|minilm|whisper|tts|dall-e|image|audio|realtime|moderation|transcri|sora|veo|lyria|imagen|rerank|ocr|guard"
    r"|speech|babbage|davinci|-instruct-0914|-live|robotics|aqa",
    re.IGNORECASE,
)
# Providers that only list names leave these open. A wrong guess costs nothing: refused options are left out, see below.
_REASONS = re.compile(r"(^|/)(o\d|gpt-[5-9]|gpt-oss|gemini-(2\.5|[3-9])|grok-[4-9]|magistral)", re.IGNORECASE)
_SEES = re.compile(r"(^|/)(o[134]|gpt-4o|gpt-4\.1|gpt-[5-9]|gemini|grok-[4-9]|pixtral)", re.IGNORECASE)
_LEVELS = ["low", "medium", "high"]


def check_address(url: str) -> str:
    """A key must not travel unencrypted, so http is only accepted for this computer."""
    url = url.strip().rstrip("/").removesuffix("/chat/completions")
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        host = None
    if not host or parts.username or parts.password or parts.query or parts.fragment:
        raise InvalidInputError("The address must look like https://example.com/v1.")
    if parts.scheme != "https" and not (parts.scheme == "http" and host in ("127.0.0.1", "localhost", "::1")):
        raise InvalidInputError("The address must start with https://, so that the key and your code are encrypted.")
    return url


def paired(messages: list[Message]) -> list[Message]:
    """Cloud providers insist that every tool call and its result carry the same identifier."""
    out: list[Message] = []
    waiting: list[str] = []
    for n, message in enumerate(messages):
        if message.tool_calls:
            calls = [c if c.id else replace(c, id=f"call_{n}_{i}") for i, c in enumerate(message.tool_calls)]
            waiting = [c.id for c in calls]
            message = replace(message, tool_calls=calls)
        elif message.role == "tool" and waiting:
            message = replace(message, tool_call_id=waiting.pop(0))
        out.append(message)
    return out


def image_type(data: bytes) -> str:
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/gif" if data.startswith(b"GIF8") else "image/png"


def without_fence(text: str) -> str:
    """Some models wrap JSON in a Markdown block although only JSON was asked for."""
    match = re.fullmatch(r"\s*```(?:json)?\s*\n(.*?)\n?```\s*", text, re.DOTALL)
    return match[1] if match else text


class CloudProvider:
    """What both kinds of cloud providers share: there is nothing to load and no memory to watch."""

    def __init__(self, preset: CloudPreset) -> None:
        self.preset = preset
        self.name = preset.id
        self.problem: str | None = None  # the last time the provider refused the key or the account

    def health(self) -> ProviderHealth:
        # Asking the provider every few seconds would be rude, so this is what the last request showed.
        return ProviderHealth(self.problem is None, self.problem or "Connected. Used only by models you choose.")

    def loaded_models(self) -> list[LoadedModel]:
        return []

    def unload(self, model_ref: str) -> None:
        """Nothing is loaded on this computer."""

    def refused(self, message: str) -> ProviderError:
        self.problem = message
        return ProviderError(message)


def _cached(usage: dict[str, Any]) -> int:
    """Input that the provider read from its cache. OpenAI and DeepSeek name it differently."""
    details = usage.get("prompt_tokens_details")
    found = details.get("cached_tokens") if isinstance(details, dict) else None
    found = found or usage.get("prompt_cache_hit_tokens") or 0
    return found if isinstance(found, int) else 0


class OpenAICompatibleProvider(CloudProvider):
    """The chat format of OpenAI, which most providers also speak, each with its own gaps.

    Options that a model refuses are left out from then on instead of keeping a list of what each model supports.
    """

    def __init__(
        self,
        preset: CloudPreset,
        key: str,
        url: str,
        timeout_s: float,
        transport: httpx.BaseTransport | None = None,
        pause_s: float = 10,
    ) -> None:
        super().__init__(preset)
        self._key = key
        self._pause_s = pause_s
        self._refused: dict[str, frozenset[str]] = {}
        self._http = httpx.Client(
            base_url=url,
            headers={"Authorization": f"Bearer {key}"} if key else {},
            timeout=httpx.Timeout(timeout_s, connect=15),
            verify=ssl.create_default_context(),  # the certificates of Windows, which include those of a company proxy
            transport=transport,
        )

    def _get(self, path: str) -> Any:
        try:
            response = self._http.get(path, timeout=30)
        except httpx.HTTPError as exc:
            raise self._unreachable(exc) from exc
        if response.status_code >= 400:
            raise self._failure(response.status_code, response.text)
        try:
            return response.json()
        except ValueError as exc:
            raise ProviderError(f"{self.preset.name} did not answer in the expected format.") from exc

    def list_models(self) -> list[ModelInfo]:
        if self.preset.key_path != "/models":
            self._get(self.preset.key_path)
        data = self._get("/models")
        entries = data.get("data", []) if isinstance(data, dict) else data
        self.problem = None
        found = [_describe(e) for e in entries if isinstance(e, dict) and e.get("id")]
        return [m for m in found if m.supports_completion]

    def chat(self, request: ChatRequest, cancelled: Cancelled) -> ChatResult:
        started = time.monotonic()
        first: float | None = None
        stream = _CloudStream()
        for payload in self._events(request, cancelled):
            first = first or time.monotonic()
            if stream.feed(payload):
                break
        # Not every provider sends the closing [DONE], but each names the reason why it stopped.
        if not (stream.done or stream.finished):
            raise ProviderUnavailableError(f"{self.preset.name} ended the answer before it was complete.")
        self.problem = None
        now = time.monotonic()
        if stream.finish == "content_filter":
            raise ProviderError(f"{self.preset.name} refused to answer: its content filter stopped {request.model}.")
        content = "".join(stream.content)
        state = {k: v for k, v in stream.state.items() if v}
        return ChatResult(
            content=without_fence(content) if request.json_schema else content,
            tool_calls=[replace(_decode_call(c), extra=stream.extras.get(i)) for i, c in sorted(stream.calls.items())],
            thinking="".join(stream.thinking),
            prompt_tokens=stream.usage.get("prompt_tokens") or 0,
            completion_tokens=stream.usage.get("completion_tokens") or 0,
            load_ms=0,
            eval_ms=int((now - (first or now)) * 1000),
            total_ms=int((now - started) * 1000),
            finish_reason=stream.finish,
            state=state or None,
            cache_read_tokens=_cached(stream.usage),
        )

    def _events(self, request: ChatRequest, cancelled: Cancelled) -> Iterator[str]:
        busy = 0
        while True:
            refused = self._refused.get(request.model, frozenset())
            body = self._body(request, refused)
            try:
                with self._http.stream("POST", "/chat/completions", json=body) as response:
                    if response.status_code < 400:
                        for line in response.iter_lines():
                            if cancelled():
                                raise OperationCancelled("Inference was cancelled.")
                            if line.startswith("data:"):
                                yield line[5:].strip()
                        return
                    response.read()
                    status, text = response.status_code, response.text
                    wait = response.headers.get("retry-after", "")
            except httpx.HTTPError as exc:
                raise self._unreachable(exc) from exc
            if status in (400, 422) and (option := _refused_option(text, body, refused)):
                self._refused[request.model] = refused | {option}
                continue
            if status == 429 and "quota" not in text.lower() and busy < 4:
                busy += 1
                seconds = float(wait) if wait.replace(".", "", 1).isdigit() else self._pause_s * busy
                _pause(min(seconds, 60), cancelled)
                continue
            raise self._failure(status, text, request.model)

    def _body(self, request: ChatRequest, refused: frozenset[str]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": request.model,
            "messages": [self._encode(m) for m in paired(request.messages)],
            "stream": True,
        }
        if "stream_options" not in refused:
            body["stream_options"] = {"include_usage": True}
        names = ["max_completion_tokens", "max_tokens"]
        if self.name != "openai":
            names.reverse()
        if limit := next((n for n in names if n not in refused), None):
            body[limit] = request.max_output_tokens
        if request.tools:
            fields = ("name", "description", "parameters")
            body["tools"] = [
                {"type": "function", "function": {f: getattr(t, f) for f in fields}} for t in request.tools
            ]
        if request.json_schema and "json_schema" not in refused:
            schema = {"name": "output", "schema": request.json_schema}
            body["response_format"] = {"type": "json_schema", "json_schema": schema}
        elif request.json_schema and "json_object" not in refused:
            body["response_format"] = {"type": "json_object"}
        if request.reasoning_effort and "reasoning_effort" not in refused:
            body["reasoning_effort"] = request.reasoning_effort
        return body

    def _encode(self, message: Message) -> dict[str, Any]:
        content: Any = message.content
        if message.images:
            urls = [f"data:{image_type(i)};base64,{base64.b64encode(i).decode()}" for i in message.images]
            pictures = [{"type": "image_url", "image_url": {"url": u}} for u in urls]
            content = [{"type": "text", "text": message.content}, *pictures]
        out: dict[str, Any] = {"role": message.role, "content": content}
        if message.role == "assistant" and not message.content:
            out["content"] = None if message.tool_calls else "(no answer)"
        if message.tool_calls:
            out["tool_calls"] = [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                    **({"extra_content": c.extra} if c.extra else {}),  # Gemini needs its signatures back
                }
                for c in message.tool_calls
            ]
            out.update(message.state or {})
        if message.role == "tool":
            out["tool_call_id"] = message.tool_call_id
        return out

    def _unreachable(self, exc: Exception) -> ProviderUnavailableError:
        return ProviderUnavailableError(
            f"{self.preset.name} could not be reached: {self._clean(str(exc) or type(exc).__name__)}"
        )

    def _clean(self, text: str) -> str:
        return text.replace(self._key, "(key)") if self._key else text

    def _failure(self, status: int, text: str, model: str = "") -> ProviderError:
        name, detail = self.preset.name, self._clean(_message_in(text))
        if status == 401 or (status in (400, 403) and re.search(r"api.?key", detail, re.IGNORECASE)):
            return self.refused(f"{name} rejected the API key. Enter a valid one in Neural Core.")
        if status == 402 or (status == 429 and "quota" in text.lower()):
            return self.refused(f"The {name} account has no credit or quota left: {detail}")
        if status == 403:
            return ProviderError(f"{name} does not allow this for your key: {detail}")
        if status == 404:
            return ProviderError(f"{name} does not offer {model or 'this address'}: {detail}")
        if status == 429 or status >= 500:
            return ProviderUnavailableError(f"{name} is busy or out of order ({status}): {detail}")
        return ProviderError(f"{name} rejected the request ({status}): {detail}")


class _CloudStream(_StreamState):
    """Also keeps what providers want back with the next request, without looking into it."""

    def __init__(self) -> None:
        super().__init__()
        self.extras: dict[int, dict[str, Any]] = {}
        self.state: dict[str, Any] = {}
        self.finished = False

    def feed(self, payload: str) -> bool:
        if payload == "[DONE]" or not payload:
            return super().feed(payload) if payload else False
        try:
            chunk = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise ProviderUnavailableError("The provider sent an answer that cannot be read.") from exc
        for choice in chunk.get("choices") or []:
            self.finished = self.finished or bool(choice.get("finish_reason"))
            delta = choice.get("delta") or {}
            choice["delta"] = delta
            if details := delta.get("reasoning_details"):  # OpenRouter
                self.state.setdefault("reasoning_details", []).extend(details)
            if thought := delta.get("reasoning_content"):  # DeepSeek
                self.state["reasoning_content"] = self.state.get("reasoning_content", "") + thought
            elif thought := delta.get("reasoning"):
                self.thinking.append(thought if isinstance(thought, str) else "")
            for n, part in enumerate(delta.get("tool_calls") or []):
                part.setdefault("index", n)
                if extra := part.get("extra_content"):
                    self.extras[part["index"]] = extra
        chunk["choices"] = chunk.get("choices") or []
        if not chunk.get("error"):
            chunk.pop("error", None)
        return super().feed(json.dumps(chunk))


def _refused_option(text: str, body: dict[str, Any], refused: frozenset[str]) -> str | None:
    """The optional part of a request that the provider complains about, if it can be left out."""
    text = text.lower()
    if "reasoning_effort" in body and re.search(r"reasoning|thinking", text):
        return "reasoning_effort"
    if "response_format" in body and re.search(r"response.?format|json|schema", text):
        return "json_object" if "json_schema" in refused else "json_schema"
    for name in ("max_completion_tokens", "max_tokens"):
        if name in body and re.search(r"max_(completion_)?tokens|max_output", text):
            return name
    return "stream_options" if "stream_options" in body and "stream_options" in text else None


def _message_in(text: str) -> str:
    try:
        data = json.loads(text)
        if isinstance(data, list) and data:
            data = data[0]
        error = data.get("error") or data.get("detail") or data.get("message") or text
        text = error.get("message") or text if isinstance(error, dict) else str(error)
    except (ValueError, AttributeError):
        pass
    return str(text).strip()[:400]


def _describe(entry: dict[str, Any]) -> ModelInfo:
    """Providers report very different things about a model. What is missing is assumed to be the usual."""
    ref = str(entry["id"]).removeprefix("models/")
    told = entry.get("capabilities")
    can: dict[str, Any] = told if isinstance(told, dict) else {}
    options = entry.get("supported_parameters")
    shape = entry.get("architecture") or {}
    top = entry.get("top_provider") or {}
    writes = shape.get("output_modalities", ["text"]) == ["text"] and can.get("completion_chat", True)
    reasons = "reasoning" in options if options else bool(_REASONS.search(ref))
    inputs = shape.get("input_modalities")
    return ModelInfo(
        model_ref=ref,
        max_context=entry.get("context_length") or entry.get("context_window") or entry.get("max_context_length"),
        max_output=top.get("max_completion_tokens") or entry.get("max_completion_tokens"),
        supports_tools="tools" in options if options else bool(can.get("function_calling", True)),
        supports_structured=True,
        supports_thinking=reasons,
        thinking_levels=_LEVELS if reasons else [],
        supports_completion=bool(writes) and not _NOT_CHAT.search(ref),
        supports_vision="image" in inputs if inputs else bool(can.get("vision", _SEES.search(ref))),
    )


def _pause(seconds: float, cancelled: Cancelled) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if cancelled():
            raise OperationCancelled("Cancelled while waiting for the model provider.")
        time.sleep(0.1)
