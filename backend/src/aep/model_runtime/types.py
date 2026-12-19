"""Provider-independent inference types."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Role = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True)
class ToolInvocation:
    name: str
    arguments: dict[str, Any]
    id: str = ""
    extra: dict[str, Any] | None = None  # returned to the provider unchanged


@dataclass
class Message:
    role: Role
    content: str
    tool_calls: list[ToolInvocation] = field(default_factory=list)
    tool_name: str | None = None
    tool_call_id: str | None = None
    images: list[bytes] = field(default_factory=list)  # for models with supports_vision
    thinking: str = ""  # reasoning that led to these tool calls; reasoning models continue from it
    state: Any = None  # the same in a cloud provider's own form. Only valid while earlier messages are unchanged


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True)
class ChatRequest:
    model: str
    messages: list[Message]
    context_length: int
    max_output_tokens: int
    temperature: float
    top_p: float
    tools: list[ToolSpec] = field(default_factory=list)
    json_schema: dict[str, Any] | None = None
    reasoning_effort: str | None = None
    gpu_layers: int | None = None
    keep_alive: str = "10m"
    seed: int | None = None
    supports_thinking: bool = False
    # Called with every piece of the answer while it is written: its kind (text, thinking or tool) and the piece.
    on_piece: Callable[[str, str], None] | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class ChatResult:
    content: str
    tool_calls: list[ToolInvocation]
    thinking: str
    prompt_tokens: int
    completion_tokens: int
    load_ms: int
    eval_ms: int
    total_ms: int
    finish_reason: str
    state: Any = None  # see Message.state
    # Parts of prompt_tokens that a provider read from its cache, or wrote to it. Both have a price of their own.
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    @property
    def tokens_per_second(self) -> float | None:
        return self.completion_tokens / (self.eval_ms / 1000) if self.eval_ms and self.completion_tokens else None


@dataclass(frozen=True)
class ModelInfo:
    """What a provider reports about one model. Unknown values stay None rather than being guessed."""

    model_ref: str
    family: str | None = None
    parameter_size: str | None = None
    quantization: str | None = None
    weights_bytes: int | None = None
    kv_bytes_per_token: int | None = None
    max_context: int | None = None
    max_output: int | None = None
    supports_tools: bool = False
    supports_structured: bool = False
    supports_thinking: bool = False
    supports_completion: bool = True
    supports_vision: bool = False
    thinking_levels: list[str] = field(default_factory=list)  # "off" and "on" where the model has no grades
    temperature: float | None = None  # sampling that the model's publisher recommends
    top_p: float | None = None
    chat_template: str | None = None


@dataclass(frozen=True)
class LoadedModel:
    model_ref: str
    total_bytes: int
    gpu_bytes: int
    context_length: int | None


@dataclass(frozen=True)
class ProviderHealth:
    ok: bool
    detail: str
    version: str | None = None


Cancelled = Callable[[], bool]


class ModelProvider(Protocol):
    """Implement this to add an inference runtime. Cloud providers build on CloudProvider in cloud.py."""

    name: str

    def health(self) -> ProviderHealth: ...
    def list_models(self) -> list[ModelInfo]: ...
    def loaded_models(self) -> list[LoadedModel]: ...
    def unload(self, model_ref: str) -> None: ...
    def chat(self, request: ChatRequest, cancelled: Cancelled) -> ChatResult: ...
