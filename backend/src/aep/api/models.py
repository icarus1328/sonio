from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from aep.api.common import ContainerDep, as_dict
from aep.domain.errors import ProviderError
from aep.model_runtime.prices import list_price
from aep.model_runtime.registry import edit_format
from aep.model_runtime.types import Message

router = APIRouter(prefix="/models", tags=["models"])


class ModelSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    context_length: int | None = None
    max_output_tokens: int | None = None
    temperature: float | None = None
    top_p: float | None = None
    gpu_layers: int | None = None
    reasoning_effort: str | None = None
    careful_effort: str | None = None
    use_skills: bool | None = None
    # US dollars for a million tokens. null: the list price, where one is known
    price_input: float | None = None
    price_output: float | None = None
    price_cache_read: float | None = None
    price_cache_write: float | None = None
    edit_format: str | None = None  # replace | patch. null: by the name of the model


class Assignment(BaseModel):
    model_id: str | None


@router.get("")
def list_models(c: ContainerDep) -> dict[str, Any]:
    loaded: dict[tuple[str, str], dict[str, Any]] = {}
    errors: dict[str, str] = {}
    for name, provider in c.models.providers.items():
        try:
            loaded.update({(name, m.model_ref): m.__dict__ for m in provider.loaded_models()})
        except ProviderError as exc:
            errors[name] = exc.message
    models = []
    for model, fit in c.models.with_fit():
        state = loaded.get((model.provider, model.model_ref))
        more = {"fit": fit.__dict__, "loaded": state, "cloud": c.models.cloud.get(model.provider)}
        listed = list_price(model.model_ref) if model.provider in c.models.cloud else None
        more["list_price"] = listed.__dict__ if listed else None  # what counts where the developer set nothing
        more["edits_with"] = edit_format(model)  # what counts where the developer set nothing
        models.append({**as_dict(model, "chat_template"), **more})
    return {
        "models": models,
        "assignments": [as_dict(a) for a in c.models.assignments()],
        "recommendation": c.models.recommendation(),
        "provider_errors": errors,
    }


@router.post("/refresh")
def refresh(c: ContainerDep) -> dict[str, Any]:
    return {"errors": c.models.refresh()}


class Wanted(BaseModel):
    model: str = Field(max_length=200)


@router.get("/library")
def library(c: ContainerDep, fresh: bool = False) -> dict[str, Any]:
    """The open models on ollama.com, and which sizes of them should run on this computer."""
    return c.store.catalogue(fresh=fresh)


@router.get("/library/{name}")
def library_model(name: str, c: ContainerDep) -> list[dict[str, Any]]:
    return c.store.variants(name)


@router.get("/downloads")
def downloads(c: ContainerDep) -> list[dict[str, Any]]:
    return c.store.downloads()


@router.post("/downloads", status_code=202)
def download(body: Wanted, c: ContainerDep) -> list[dict[str, Any]]:
    c.store.download(body.model)
    return c.store.downloads()


@router.delete("/downloads/{ref}", status_code=204)
def cancel_download(ref: str, c: ContainerDep) -> None:
    c.store.cancel(ref)


class CloudKey(BaseModel):
    key: SecretStr = SecretStr("")
    url: str = Field("", max_length=500)  # only for a service that is not in the list


class CloudChoice(BaseModel):
    models: list[str] = Field(max_length=50)


@router.get("/cloud")
def cloud_providers(c: ContainerDep) -> list[dict[str, Any]]:
    return c.cloud.overview()


@router.put("/cloud/{provider}")
def connect_cloud(provider: str, body: CloudKey, c: ContainerDep) -> list[dict[str, Any]]:
    """Check the key with the provider, store it, and answer with the models it gives access to."""
    c.cloud.connect(provider, body.key.get_secret_value(), body.url)
    return c.cloud.available(provider)


@router.delete("/cloud/{provider}", status_code=204)
def disconnect_cloud(provider: str, c: ContainerDep) -> None:
    c.cloud.disconnect(provider)


@router.get("/cloud/{provider}/models")
def cloud_models(provider: str, c: ContainerDep) -> list[dict[str, Any]]:
    return c.cloud.available(provider)


@router.put("/cloud/{provider}/models")
def choose_cloud_models(provider: str, body: CloudChoice, c: ContainerDep) -> dict[str, Any]:
    c.cloud.choose(provider, body.models)
    return {"ok": True}


@router.put("/roles/{role}")
def assign(role: str, body: Assignment, c: ContainerDep) -> dict[str, Any]:
    if role != "default":
        c.roles.get(role)
    c.models.assign(role, body.model_id)
    return {"ok": True}


@router.get("/evaluations")
def evaluations(c: ContainerDep) -> list[dict[str, Any]]:
    return [{**as_dict(e), "cases": [as_dict(x) for x in cases]} for e, cases in c.evaluations.history()]


@router.post("/evaluations/cancel")
def cancel_evaluation(c: ContainerDep) -> dict[str, Any]:
    c.evaluations.cancel()
    return {"ok": True}


@router.delete("/{model_id}", status_code=204)
def delete(model_id: str, c: ContainerDep) -> None:
    """Delete a local model from this computer."""
    c.store.delete(model_id)


@router.patch("/{model_id}")
def configure(model_id: str, body: ModelSettings, c: ContainerDep) -> dict[str, Any]:
    return as_dict(c.models.configure(model_id, body.model_dump(exclude_unset=True)), "chat_template")


@router.post("/{model_id}/evaluate", status_code=202)
def evaluate(model_id: str, c: ContainerDep) -> dict[str, Any]:
    return as_dict(c.evaluations.start(model_id))


@router.post("/{model_id}/unload")
def unload(model_id: str, c: ContainerDep) -> dict[str, Any]:
    model = c.models.get(model_id)
    c.models.providers[model.provider].unload(model.model_ref)
    return {"ok": True}


@router.post("/{model_id}/check")
def check(model_id: str, c: ContainerDep) -> dict[str, Any]:
    """Send one short real prompt, to prove that the model answers."""
    model = c.models.get(model_id)
    result = c.gateway.chat(model, [Message("user", "Reply with the single word: ready")], label="Check", priority=1)
    return {**result.__dict__, "tokens_per_second": result.tokens_per_second}
