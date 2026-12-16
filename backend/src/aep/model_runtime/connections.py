"""Connecting cloud providers and choosing which of their models the agents may use."""

import threading
from collections.abc import Callable
from typing import Any

from aep.domain.errors import InvalidInputError, NotFoundError, ProviderError
from aep.model_runtime.claude import ClaudeProvider
from aep.model_runtime.cloud import (
    PRESETS,
    CloudPreset,
    CloudProvider,
    OpenAICompatibleProvider,
    check_address,
)
from aep.model_runtime.keystore import Connection, KeyStore
from aep.model_runtime.registry import ModelRegistry
from aep.model_runtime.types import ModelInfo, ModelProvider

Factory = Callable[[CloudPreset, Connection, float], ModelProvider]


def make_provider(preset: CloudPreset, connection: Connection, timeout_s: float) -> ModelProvider:
    if preset.id == "anthropic":
        return ClaudeProvider(preset, connection.key, timeout_s)
    return OpenAICompatibleProvider(preset, connection.key, connection.url, timeout_s)


class CloudConnections:
    def __init__(
        self, registry: ModelRegistry, store: KeyStore, timeout_s: float, factory: Factory = make_provider
    ) -> None:
        self._registry = registry
        self._store = store
        self._timeout_s = timeout_s
        self._factory = factory
        self._lock = threading.Lock()
        self._connections: dict[str, Connection] = {}

    def restore(self) -> None:
        """Use the stored keys again. Does not contact anybody."""
        with self._lock:
            self._connections = {n: c for n, c in self._store.load().items() if n in PRESETS}
            for name, preset in PRESETS.items():
                if connection := self._connections.get(name):
                    self._registry.connect(name, preset.name, self._factory(preset, connection, self._timeout_s))
                else:
                    self._registry.disconnect(name)

    def overview(self) -> list[dict[str, Any]]:
        """Everything the interface may know. The key itself never leaves this process again."""
        chosen: dict[str, int] = {}
        for model in self._registry.all_models():
            if model.installed:
                chosen[model.provider] = chosen.get(model.provider, 0) + 1
        rows = []
        for name, preset in PRESETS.items():
            connection = self._connections.get(name)
            provider = self._registry.providers.get(name)
            rows.append(
                {
                    "id": name,
                    "name": preset.name,
                    "models": preset.models,
                    "key_page": preset.key_page,
                    "needs_url": not preset.url,
                    "url": connection.url if connection and not preset.url else "",
                    "connected": connection is not None,
                    "key_hint": connection.hint if connection else "",
                    "chosen": chosen.get(name, 0) if connection else 0,
                    "problem": provider.problem if isinstance(provider, CloudProvider) else None,
                }
            )
        return rows

    def connect(self, name: str, key: str, url: str = "") -> None:
        """Store a key after the provider accepted it. A key always belongs to the address it was entered with."""
        preset = self._preset(name)
        key = key.strip()
        if not key and preset.url:
            raise InvalidInputError("Enter the API key.")
        if len(key) > 2000 or any(c.isspace() or not c.isprintable() or not c.isascii() for c in key):
            raise InvalidInputError("This is not an API key: it is too long, or contains spaces or special characters.")
        connection = Connection(key, preset.url or check_address(url))
        provider = self._factory(preset, connection, self._timeout_s)
        try:
            provider.list_models()
        except ProviderError as exc:
            # A service of one's own may not be able to list its models. Their names can be typed instead.
            if preset.url or "does not offer" not in exc.message:
                raise
        with self._lock:
            self._store.save({**self._connections, name: connection})
            self._connections = {**self._connections, name: connection}
            self._registry.connect(name, preset.name, provider)

    def disconnect(self, name: str) -> None:
        self._preset(name)
        with self._lock:
            rest = {n: c for n, c in self._connections.items() if n != name}
            self._store.save(rest)
            self._connections = rest
            self._registry.disconnect(name)

    def available(self, name: str) -> list[dict[str, Any]]:
        chosen = {m.model_ref: m for m in self._registry.all_models() if m.provider == name and m.installed}
        offered = {m.model_ref: m for m in self._offered(name)}
        rows = [
            {"ref": ref, "chosen": ref in chosen, "tools": m.supports_tools, "max_context": m.max_context}
            for ref, m in sorted(offered.items())
        ]
        # Typed by the developer, or no longer listed by the provider.
        extra = [
            {"ref": ref, "chosen": True, "tools": m.supports_tools, "max_context": m.max_context}
            for ref, m in chosen.items()
            if ref not in offered
        ]
        return [*extra, *rows]

    def choose(self, name: str, refs: list[str]) -> None:
        refs = list(dict.fromkeys(r.strip() for r in refs if r.strip()))
        if any(len(r) > 200 or any(c.isspace() for c in r) for r in refs):
            raise InvalidInputError("The name of a model has no spaces.")
        offered = {m.model_ref: m for m in self._offered(name)} if refs else {}
        self._registry.choose(name, [offered.get(r) or ModelInfo(r, supports_tools=True) for r in refs])

    def _offered(self, name: str) -> list[ModelInfo]:
        self._preset(name)
        provider = self._registry.providers.get(name)
        if provider is None or name not in self._connections:
            raise InvalidInputError("Connect this provider first.")
        try:
            return provider.list_models()
        except ProviderError as exc:
            if name == "custom" and "does not offer" in exc.message:
                return []
            raise

    @staticmethod
    def _preset(name: str) -> CloudPreset:
        if name not in PRESETS:
            raise NotFoundError("There is no such provider.")
        return PRESETS[name]
