"""The model registry: discovered models, their settings, and which role uses which."""

import re
from typing import Any

from sqlalchemy import func, select

from aep.database.models import AgentDefinition, ModelConfiguration, ModelEvaluation, RoleModel
from aep.database.session import Database
from aep.domain.errors import ConflictError, InvalidInputError, NotFoundError, ProviderError
from aep.model_runtime.cloud import PRESETS
from aep.model_runtime.resources import FitEstimate, ResourceSnapshot, estimate_fit, snapshot
from aep.model_runtime.types import ModelInfo, ModelProvider

DEFAULT_ROLE = "default"
_DISCOVERED = (
    "family",
    "parameter_size",
    "quantization",
    "weights_bytes",
    "kv_bytes_per_token",
    "max_context",
    "supports_tools",
    "supports_structured",
    "supports_thinking",
    "supports_vision",
    "thinking_levels",
    "chat_template",
)
_CLOUD_CONTEXT, _CLOUD_OUTPUT = 131_072, 32_768  # enough for the work; more would only cost more
_EDITABLE = {
    "context_length": (1024, 1_048_576),
    "max_output_tokens": (128, 65_536),
    "temperature": (0.0, 2.0),
    "top_p": (0.01, 1.0),
    "gpu_layers": (0, 999),
}


_PRICES = ("price_input", "price_output", "price_cache_read", "price_cache_write")
EDIT_FORMATS = ("replace", "patch")
_PATCHES = re.compile(r"(gpt|codex|o\d)", re.IGNORECASE)  # OpenAI's models, also the open ones such as gpt-oss


def edit_format(model: ModelConfiguration) -> str:
    """How this model changes files: by replacing an exact text, or also with patches in the format that OpenAI's
    models are trained on. The developer can set it for a model; otherwise the name of the model decides."""
    if model.edit_format in EDIT_FORMATS:
        return str(model.edit_format)
    return "patch" if _PATCHES.match(model.model_ref.rsplit("/", 1)[-1]) else "replace"


def _is_untouched(row: ModelConfiguration) -> bool:
    """Whether a model that was registered by an earlier version still has that version's general settings."""
    return (row.context_length, row.max_output_tokens, row.temperature, row.top_p) == (16384, 4096, 0.2, 0.9)


class ModelRegistry:
    def __init__(self, db: Database, providers: dict[str, ModelProvider], ram_reserve_mb: int) -> None:
        self._db = db
        self.providers = providers
        self._ram_reserve_mb = ram_reserve_mb
        self.cloud: dict[str, str] = {}  # connected cloud providers and their names

    def connect(self, provider: str, name: str, runtime: ModelProvider) -> None:
        # Replaced, not changed, because other threads may be going through them.
        self.providers = {**self.providers, provider: runtime}
        self.cloud = {**self.cloud, provider: name}

    def disconnect(self, provider: str) -> None:
        self.providers = {k: v for k, v in self.providers.items() if k != provider}
        self._store(provider, [])
        self.cloud = {k: v for k, v in self.cloud.items() if k != provider}
        self.forget_removed()

    def choose(self, provider: str, models: list[ModelInfo]) -> None:
        """Cloud models are offered to agents only after the developer chose them."""
        self._store(provider, models)
        self.forget_removed()

    def forget_removed(self) -> None:
        """After the developer removed a model: roles that used it go back to the default, and that to a local model."""
        with self._db.session() as s:
            query = select(RoleModel).join(ModelConfiguration, ModelConfiguration.id == RoleModel.model_id)
            for row in s.scalars(query.where(ModelConfiguration.installed.is_(False), RoleModel.role != DEFAULT_ROLE)):
                s.delete(row)
        self._ensure_default()

    def refresh(self) -> dict[str, str]:
        """Synchronise with every provider. Returns the errors of providers that could not be reached."""
        errors: dict[str, str] = {}
        for name, provider in self.providers.items():
            if name in self.cloud:
                continue  # the developer chooses these
            try:
                found = [m for m in provider.list_models() if m.supports_completion]
            except ProviderError as exc:
                errors[name] = exc.message
                continue
            self._store(name, found)
        self._ensure_default()
        return errors

    def _store(self, provider: str, found: list[ModelInfo]) -> None:
        refs = {m.model_ref for m in found}
        with self._db.session() as s:
            query = select(ModelConfiguration).where(ModelConfiguration.provider == provider)
            rows = {r.model_ref: r for r in s.scalars(query)}
            for ref, row in rows.items():
                row.installed = ref in refs
            for info in found:
                existing = rows.get(info.model_ref)
                row = existing or ModelConfiguration(provider=provider, model_ref=info.model_ref)
                if existing is None:
                    row.context_length = min(16384, info.max_context or 8192)
                    row.max_output_tokens = min(4096, row.context_length // 2)
                    if provider in self.cloud:
                        row.context_length = min(_CLOUD_CONTEXT, info.max_context or _CLOUD_CONTEXT)
                        most = info.max_output or _CLOUD_OUTPUT
                        row.max_output_tokens = min(_CLOUD_OUTPUT, most, row.context_length // 2)
                if provider in self.cloud:
                    pass  # decides about its sampling itself
                elif info.supports_thinking and not row.thinking_levels and (existing is None or _is_untouched(row)):
                    # Reasoning counts towards the answer, and such models are tuned for their own sampling. At the low
                    # temperature that suits other models, reasoning tends to go round in circles.
                    row.context_length = self._roomy_context(row, info)
                    row.max_output_tokens = min(12288, row.context_length // 2)
                    row.temperature = info.temperature if info.temperature is not None else 0.6
                    row.top_p = info.top_p if info.top_p is not None else 0.95
                if existing is None:
                    s.add(row)
                for name in _DISCOVERED:
                    setattr(row, name, getattr(info, name))
                for name in ("reasoning_effort", "careful_effort"):
                    if getattr(row, name) not in row.thinking_levels:
                        setattr(row, name, None)  # the runtime no longer offers this level

    def _roomy_context(self, row: ModelConfiguration, info: ModelInfo) -> int:
        """The largest useful context that does not move the model to slower memory, compared with the usual one."""
        ranks = {"gpu": 0, "partial": 1, "cpu": 1, "too_large": 2, "unknown": 0}
        row.weights_bytes, row.kv_bytes_per_token = info.weights_bytes, info.kv_bytes_per_token
        now = snapshot()

        def rank(context: int) -> int:
            return ranks[estimate_fit(row, context, now, self._ram_reserve_mb).placement]

        usual = min(16384, info.max_context or 8192)
        sizes = [c for c in (32768, 24576) if c <= (info.max_context or 8192)]
        return next((c for c in sizes if rank(c) <= rank(usual)), usual)

    def _ensure_default(self) -> None:
        with self._db.session() as s:
            current = s.get(RoleModel, DEFAULT_ROLE)
            if current:
                model = s.get(ModelConfiguration, current.model_id)
                if model and model.installed:
                    return
            query = select(ModelConfiguration).where(ModelConfiguration.installed, ModelConfiguration.supports_tools)
            # Never a cloud model: that costs money and sends code away, so only the developer may choose it.
            fits = [(m, self.fit(m).placement) for m in s.scalars(query) if m.provider not in PRESETS]
            on_gpu = [m for m, placement in fits if placement == "gpu"]
            elsewhere = [m for m, placement in fits if placement != "too_large"]
            if on_gpu:
                # Derived copies of a model share its size; the shortest name is the original.
                best = max(on_gpu, key=lambda m: (m.weights_bytes or 0, -len(m.model_ref)))
            elif elsewhere:
                best = min(elsewhere, key=lambda m: m.weights_bytes or 0)
            else:
                return
            reason = "Largest installed model with tool support that fits this machine. Not yet benchmarked."
            s.merge(RoleModel(role=DEFAULT_ROLE, model_id=best.id, provisional=True, reason=reason))

    def fit(self, model: ModelConfiguration) -> FitEstimate:
        return self._fit(model, snapshot())

    def _fit(self, model: ModelConfiguration, now: ResourceSnapshot) -> FitEstimate:
        if name := self.cloud.get(model.provider):
            return FitEstimate("cloud", None, f"Runs at {name}. Prompts, code and test output are sent there.")
        return estimate_fit(model, model.context_length, now, self._ram_reserve_mb)

    def with_fit(self) -> list[tuple[ModelConfiguration, FitEstimate]]:
        """Every model with its estimate, from a single measurement of this machine."""
        now = snapshot()
        return [(m, self._fit(m, now)) for m in self.all_models()]

    def all_models(self) -> list[ModelConfiguration]:
        with self._db.session() as s:
            query = select(ModelConfiguration).order_by(
                ModelConfiguration.weights_bytes.desc().nulls_last(), ModelConfiguration.model_ref
            )
            return list(s.scalars(query))

    def get(self, model_id: str) -> ModelConfiguration:
        with self._db.session() as s:
            row = s.get(ModelConfiguration, model_id)
        if row is None:
            raise NotFoundError("This model is not registered.")
        return row

    def assignments(self) -> list[RoleModel]:
        with self._db.session() as s:
            return list(s.scalars(select(RoleModel).order_by(RoleModel.role)))

    def for_role(self, role: str) -> ModelConfiguration:
        with self._db.session() as s:
            own = select(AgentDefinition.base_role).where(AgentDefinition.role == role, AgentDefinition.active)
            base = s.scalar(own)  # a copy uses the model of its original, unless it has its own
            chosen = s.get(RoleModel, role) or (s.get(RoleModel, base) if base else None)
            assigned = chosen or s.get(RoleModel, DEFAULT_ROLE)
            row = s.get(ModelConfiguration, assigned.model_id) if assigned else None
        if row is None:
            raise ConflictError("No model is selected. Install one with tool support, then refresh the model list.")
        if not row.installed:
            raise ConflictError(f"The selected model {row.model_ref} is no longer installed. Select another one.")
        return row

    def for_images(self) -> ModelConfiguration | None:
        """The installed model to look at images with, preferably one that fits the GPU and does not reason first.

        A cloud model sees images only if it writes the requirement too, and so gets their content anyway.
        """
        try:
            writer = self.for_role("requirements_writer")
        except ConflictError:
            return None
        if writer.provider in self.cloud and writer.supports_vision:
            return writer
        ranks = {"gpu": 0, "partial": 1, "cpu": 2}
        seeing = [
            (ranks[fit.placement], m.supports_thinking, -(m.weights_bytes or 0), len(m.model_ref), m)
            for m, fit in self.with_fit()
            if m.installed and m.supports_vision and fit.placement in ranks
        ]
        return min(seeing, key=lambda x: x[:4])[-1] if seeing else None

    def stronger(self, first: ModelConfiguration) -> list[ModelConfiguration]:
        """Local models to go on with when this one fails: larger ones that run here, the smallest first."""
        if first.provider in self.cloud:
            return []
        with self._db.session() as s:
            done = select(ModelEvaluation).where(ModelEvaluation.status == "COMPLETED")
            scores = {e.model_id: e.score or 0 for e in s.scalars(done.order_by(ModelEvaluation.created_at))}
        least = scores.get(first.id, 0)
        found: dict[int, ModelConfiguration] = {}
        for model, fit in self.with_fit():
            size = model.weights_bytes or 0
            usable = model.installed and model.supports_tools and model.provider not in PRESETS
            if not usable or model.provider in self.cloud or fit.placement == "too_large":
                continue
            if size <= (first.weights_bytes or 0) or scores.get(model.id, least) < least:
                continue
            # Derived copies of a model share its size; the shortest name is the original.
            if size not in found or len(model.model_ref) < len(found[size].model_ref):
                found[size] = model
        return [found[size] for size in sorted(found)]

    def assign(self, role: str, model_id: str | None) -> None:
        with self._db.session() as s:
            if model_id is None:
                if role == DEFAULT_ROLE:
                    raise InvalidInputError("The default model cannot be removed, only replaced.")
                if row := s.get(RoleModel, role):
                    s.delete(row)
                return
            model = s.get(ModelConfiguration, model_id)
            if model is None or not model.installed:
                raise NotFoundError("This model is not installed.")
            if not model.supports_tools:
                raise InvalidInputError(f"{model.model_ref} does not support tool calls, which agents need.")
            s.merge(RoleModel(role=role, model_id=model_id, provisional=False, reason="Chosen by the developer."))

    def configure(self, model_id: str, changes: dict[str, Any]) -> ModelConfiguration:
        with self._db.session() as s:
            row = s.get(ModelConfiguration, model_id)
            if row is None:
                raise NotFoundError("This model is not registered.")
            for key, value in changes.items():
                self._check(row, key, value)
            # A form sends every field, so only real changes count below.
            changes = {key: value for key, value in changes.items() if getattr(row, key) != value}
            for key, value in changes.items():
                setattr(row, key, value)
            # Raising an error rolls the changes back.
            sizes_changed = {"context_length", "max_output_tokens"} & changes.keys()
            if sizes_changed and row.max_output_tokens > row.context_length // 2:
                raise InvalidInputError(
                    f"The longest answer ({row.max_output_tokens:,}) may take at most half of the context length "
                    f"({row.context_length:,}). Otherwise no room is left for the task and the code."
                )
            if {"context_length", "gpu_layers"} & changes.keys():
                fit = self.fit(row)
                if fit.placement == "too_large":
                    raise InvalidInputError(fit.message)
            return row

    @staticmethod
    def _check(row: ModelConfiguration, key: str, value: Any) -> None:
        if key in ("reasoning_effort", "careful_effort"):
            if value is not None and value not in row.thinking_levels:
                levels = ", ".join(row.thinking_levels) or "none, because it does not reason"
                raise InvalidInputError(f"Reasoning levels of {row.model_ref}: {levels}.")
            return
        if key == "use_skills":
            if not isinstance(value, bool):
                raise InvalidInputError("use_skills must be true or false.")
            return
        if key == "edit_format":
            if value is not None and value not in EDIT_FORMATS:
                raise InvalidInputError(f"edit_format is one of: {', '.join(EDIT_FORMATS)}.")
            return
        if key in _PRICES:
            if value is not None and not 0 <= value <= 100_000:
                raise InvalidInputError("A price is in US dollars for a million tokens, and not negative.")
            return
        if key not in _EDITABLE:
            raise InvalidInputError(f"{key} cannot be changed.")
        if value is None:
            if key != "gpu_layers":
                raise InvalidInputError(f"{key} needs a value.")
            return
        low, high = _EDITABLE[key]
        if not low <= value <= high:
            raise InvalidInputError(f"{key} must be between {low} and {high}.")
        if key == "context_length" and row.max_context and value > row.max_context:
            raise InvalidInputError(f"{row.model_ref} supports at most {row.max_context} tokens.")

    def recommendation(self) -> dict[str, Any] | None:
        """The installed local model with the best measured score; speed breaks ties.

        Only one that runs on the graphics card alone, if there is any: a model that spills over into the main memory
        is several times slower, whatever its score.
        """
        with self._db.session() as s:
            latest = (
                select(ModelEvaluation.model_id, func.max(ModelEvaluation.created_at).label("at"))
                .where(ModelEvaluation.status == "COMPLETED")
                .group_by(ModelEvaluation.model_id)
                .subquery()
            )
            same = (latest.c.model_id == ModelEvaluation.model_id) & (latest.c.at == ModelEvaluation.created_at)
            rows = s.execute(
                select(ModelEvaluation, ModelConfiguration)
                .join(latest, same)
                .join(ModelConfiguration, ModelConfiguration.id == ModelEvaluation.model_id)
                .where(ModelConfiguration.installed, ModelConfiguration.supports_tools)
                .where(ModelConfiguration.provider.not_in(PRESETS))
                .order_by(ModelEvaluation.score.desc(), ModelEvaluation.tokens_per_second.desc().nulls_last())
            ).all()
        if not rows:
            return None
        now = snapshot()
        fits = [row for row in rows if self._fit(row[1], now).placement == "gpu"]
        evaluation, model = (fits or rows)[0]
        return {"model_id": model.id, "model_ref": model.model_ref, "score": evaluation.score}
