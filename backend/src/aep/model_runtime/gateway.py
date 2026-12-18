"""The single entry point for inference: resolves the model, checks memory, queues, and calls the provider."""

import json
import logging
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from aep.config import Settings
from aep.database.models import ModelConfiguration
from aep.domain.errors import (
    DegenerateOutputError,
    ModelOutputError,
    OperationCancelled,
    ProviderError,
    ProviderUnavailableError,
    ResourceError,
)
from aep.model_runtime.registry import ModelRegistry
from aep.model_runtime.scheduler import InferenceScheduler
from aep.model_runtime.types import Cancelled, ChatRequest, ChatResult, Message, ModelProvider, ToolSpec

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)
Observer = Callable[[ChatResult], None]
_ATTEMPTS = 3


def _wait(seconds: float, cancelled: Cancelled) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if cancelled():
            raise OperationCancelled("Cancelled while waiting for the model runtime.")
        time.sleep(0.2)


def effort_after(result: ChatResult, model: ModelConfiguration) -> str | None:
    """If reasoning used up the whole answer, the next one gets by with the least of it. None means as configured."""
    spent = result.finish_reason == "length" and result.thinking and not result.tool_calls
    if not spent or not model.thinking_levels:
        return None
    return next((x for x in ("off", "minimal", "low") if x in model.thinking_levels), model.thinking_levels[0])


def warmer(temperature: float, by: float) -> float:
    """More variety for a retry, without going beyond 1.0 or below the model's own setting."""
    return max(temperature, min(temperature + by, 1.0))


def _without_text_limits(schema: Any) -> Any:
    """Limits on our own answer format must not be shown: models copy them into the product as requirements."""
    if isinstance(schema, dict):
        return {k: _without_text_limits(v) for k, v in schema.items() if k not in ("minLength", "maxLength")}
    return [_without_text_limits(v) for v in schema] if isinstance(schema, list) else schema


# Some models write typographic hyphens and spaces, also inside names of commands, where nobody could type them.
_PLAIN = str.maketrans({"\u2010": "-", "\u2011": "-", "\u00a0": " ", "\u202f": " "})


class ModelGateway:
    def __init__(self, settings: Settings, registry: ModelRegistry, scheduler: InferenceScheduler) -> None:
        self._settings = settings
        self.registry = registry
        self.scheduler = scheduler

    def chat(
        self,
        model: ModelConfiguration,
        messages: list[Message],
        *,
        label: str,
        cancelled: Cancelled = lambda: False,
        tools: list[ToolSpec] | None = None,
        json_schema: dict[str, Any] | None = None,
        temperature: float | None = None,
        seed: int | None = None,
        priority: int = 10,
        reasoning_effort: str | None = None,
        on_piece: Callable[[str, str], None] | None = None,
    ) -> ChatResult:
        provider = self.registry.providers.get(model.provider)
        if provider is None:
            raise ProviderError(f"The provider '{model.provider}' is not configured.")
        request = ChatRequest(
            model=model.model_ref,
            messages=messages,
            context_length=model.context_length,
            max_output_tokens=model.max_output_tokens,
            temperature=model.temperature if temperature is None else temperature,
            top_p=model.top_p,
            tools=tools or [],
            json_schema=json_schema,
            reasoning_effort=reasoning_effort or model.reasoning_effort,
            gpu_layers=model.gpu_layers,
            keep_alive=self._settings.model_keep_alive,
            seed=seed,
            supports_thinking=model.supports_thinking,
            on_piece=on_piece,
        )
        local = model.provider not in self.registry.cloud
        with self.scheduler.slot(model.model_ref, label, priority, cancelled, local):
            result = self._attempt(model, provider, request, cancelled)
        extra = {"model": model.model_ref, "label": label, "total_ms": result.total_ms}
        log.info("inference finished", extra={**extra, "completion_tokens": result.completion_tokens})
        return result

    def _attempt(
        self, model: ModelConfiguration, provider: ModelProvider, request: ChatRequest, cancelled: Cancelled
    ) -> ChatResult:
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                self._admit(model)
                return provider.chat(request, cancelled)
            except (DegenerateOutputError, ProviderUnavailableError) as exc:
                if attempt == _ATTEMPTS:
                    raise
                log.warning("inference retried", extra={"model": model.model_ref, "error": exc.message})
                if isinstance(exc, DegenerateOutputError):
                    request = replace(request, temperature=warmer(request.temperature, 0.3), seed=None)
                else:
                    _wait(self._settings.inference_retry_delay_s * attempt, cancelled)
        raise AssertionError("unreachable")

    def _admit(self, model: ModelConfiguration) -> None:
        """Refuse to load a model that would exhaust memory. A model that is already loaded passes."""
        loaded = self.registry.providers[model.provider].loaded_models()
        if any(m.model_ref == model.model_ref for m in loaded):
            return
        fit = self.registry.fit(model)
        if fit.placement == "too_large":
            raise ResourceError(f"{model.model_ref} was not loaded. {fit.message} Reduce its context length.")

    def structured(
        self,
        model: ModelConfiguration,
        messages: list[Message],
        schema: type[T],
        *,
        label: str,
        validate: Callable[[T], None] | None = None,
        cancelled: Cancelled = lambda: False,
        observe: Observer = lambda _: None,
        attempts: int = 4,
        reasoning_effort: str | None = None,
        priority: int = 10,
    ) -> T:
        """Schema-constrained output. Rejected output is returned to the model with the reason, a few times."""
        # Nor are the limits enforced while decoding, which would cut a text in the middle. Validation reports them.
        json_schema = _without_text_limits(schema.model_json_schema())
        # Constrained decoding enforces the shape, but the runtime does not show the schema to the model.
        shown = json.dumps(json_schema)
        described = f"{messages[-1].content}\n\nAnswer with JSON that follows this schema:\n{shown}"
        messages = [*messages[:-1], replace(messages[-1], content=described)]
        conversation = list(messages)
        problem = ""
        effort = reasoning_effort or model.reasoning_effort
        for attempt in range(attempts):
            result = self.chat(
                model,
                conversation,
                label=label,
                cancelled=cancelled,
                json_schema=json_schema,
                temperature=warmer(model.temperature, 0.15 * attempt),
                reasoning_effort=effort,
                priority=priority,
            )
            observe(result)
            try:
                parsed = schema.model_validate_json(result.content.translate(_PLAIN))
                if validate:
                    validate(parsed)
                return parsed
            except ValidationError as exc:
                errors = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:8])
                cut_off = result.finish_reason == "length"
                problem = "It was cut off because it was too long. Be more concise." if cut_off else errors
                effort = effort_after(result, model) or effort
            except ValueError as exc:
                problem = str(exc)
            log.warning("structured output rejected", extra={"label": label, "attempt": attempt, "problem": problem})
            # Only the latest rejected output is kept, so retries do not consume the context window.
            conversation = [
                *messages,
                Message("assistant", result.content[:6000]),
                Message("user", f"That output was rejected: {problem}\nReturn the complete corrected JSON."),
            ]
        raise ModelOutputError(f"{model.model_ref} did not produce valid output for {label}: {problem}")
