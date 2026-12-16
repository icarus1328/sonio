"""Finding, downloading and deleting local models, so nobody needs a terminal for it."""

import logging
import os
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select

from aep.database.models import ModelConfiguration, ModelEvaluation, Workflow
from aep.database.session import Database
from aep.domain.errors import (
    AepError,
    ConflictError,
    InvalidInputError,
    NotFoundError,
    OperationCancelled,
    ResourceError,
)
from aep.domain.states import WorkflowStatus
from aep.model_runtime.library import OllamaLibrary, Variant, usual_bytes
from aep.model_runtime.ollama import OllamaProvider
from aep.model_runtime.registry import ModelRegistry
from aep.model_runtime.resources import FitEstimate, ResourceSnapshot, judge_fit, snapshot
from aep.model_runtime.scheduler import InferenceScheduler
from aep.observability.events import EventLog

log = logging.getLogger(__name__)
_CONTEXT = 16384  # what agents need at least to work well
_SPARE_DISK = 5 * 10**9
_ACTIVE = ("queued", "downloading")


@dataclass
class Download:
    ref: str
    total: int
    done: int = 0
    status: str = "queued"  # queued | downloading | finished | failed | cancelled
    detail: str = ""
    cancelled: bool = False


class ModelStore:
    def __init__(
        self,
        db: Database,
        events: EventLog,
        registry: ModelRegistry,
        scheduler: InferenceScheduler,
        library: OllamaLibrary,
        ram_reserve_mb: int,
    ) -> None:
        self._db = db
        self._events = events
        self._registry = registry
        self._scheduler = scheduler
        self._library = library
        self._ram_reserve_mb = ram_reserve_mb
        self._lock = threading.Lock()
        self._downloads: dict[str, Download] = {}
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="download")  # several at once would only share the line

    def stop(self) -> None:
        with self._lock:
            for download in self._downloads.values():
                download.cancelled = True
        self._pool.shutdown(wait=True, cancel_futures=True)

    def _ollama(self) -> OllamaProvider:
        provider = self._registry.providers.get("ollama")
        if not isinstance(provider, OllamaProvider):
            raise ConflictError("Ollama is not connected, so models cannot be downloaded or deleted.")
        return provider

    def _installed(self) -> dict[str, str]:
        """Names and digests; empty if Ollama does not run, because the list is useful even then."""
        try:
            return self._ollama().digests()
        except AepError:
            return {}

    # What there is

    def catalogue(self, *, fresh: bool = False) -> dict[str, Any]:
        now = snapshot()
        installed = {ref.partition(":")[0] for ref in self._installed()}
        # Embeddings and the like cannot write text.
        listed = [m for m in self._library.models(fresh=fresh) if not {"embedding", "decision"} & set(m.abilities)]
        with ThreadPoolExecutor(8) as pool:
            looked_up = dict(pool.map(self._size_of, [m.name for m in listed if not m.sizes]))
        models = []
        for model in listed:
            sizes = [(x, usual_bytes(x)) for x in model.sizes] or looked_up[model.name]
            if not sizes:
                continue  # runs only in Ollama's own cloud
            fits = [{"label": label, "placement": self._fit(size, now).placement} for label, size in sizes]
            models.append({**asdict(model), "sizes": fits, "installed": model.name in installed})
        gpu = max(now.gpus, key=lambda g: g.total_mb, default=None)
        disk = _free_disk()
        return {
            "models": models,
            "machine": {
                "gpu": gpu.name if gpu else None,
                "gpu_mb": gpu.total_mb if gpu else 0,
                "ram_mb": now.ram_total_mb,
                "ram_free_mb": now.ram_available_mb,
                "disk_free": disk,
            },
            "runtime": self._runtime(),
        }

    def _size_of(self, name: str) -> tuple[str, list[tuple[str, int | None]]]:
        """The list shows no size for models that come in only one. Their own page does."""
        try:
            first = _usable(self._library.variants(name))[:1]
        except AepError:
            return name, []
        return name, [(f"{v.bytes / 1e9:.1f} GB", v.bytes) for v in first]

    def _runtime(self) -> dict[str, Any]:
        try:
            health = self._ollama().health()
        except ConflictError as exc:
            return {"ok": False, "detail": exc.message}
        return {"ok": health.ok, "detail": health.detail}

    def variants(self, name: str) -> list[dict[str, Any]]:
        now, installed = snapshot(), self._installed()
        mine = {digest[:12] for ref, digest in installed.items() if ref.partition(":")[0] == name}
        rows = []
        for variant in _usable(self._library.variants(name)):
            same = variant.digest in mine  # also under another name, such as "latest"
            rows.append(
                {
                    **asdict(variant),
                    "main": "-" not in variant.ref.partition(":")[2],
                    "fit": self._fit(variant.bytes, now).__dict__,
                    "installed": same or variant.ref in installed,
                    "outdated": variant.ref in installed and bool(variant.digest) and not same,
                }
            )
        return rows

    def _fit(self, size: int | None, now: ResourceSnapshot) -> FitEstimate:
        if not size:
            return FitEstimate("unknown", None, "The size is not known.")
        # The memory for the conversation is only known after the download. This is a usual amount.
        cache = int(min(max(size * 0.1, 0.4e9), 4e9))
        return judge_fit(size + cache, _CONTEXT, now, self._ram_reserve_mb)

    # Downloads

    def downloads(self) -> list[dict[str, Any]]:
        with self._lock:
            return [{k: v for k, v in asdict(d).items() if k != "cancelled"} for d in self._downloads.values()]

    def download(self, ref: str) -> None:
        health = self._ollama().health()
        if not health.ok:
            raise ConflictError("Ollama does not run. Start it, or install it from ollama.com/download.")
        variant = self._library.variant(ref)  # only what the library offers, and its size is known then
        free = _free_disk()
        if free is not None and variant.bytes + _SPARE_DISK > free:
            needed = (variant.bytes + _SPARE_DISK) / 1e9
            raise ResourceError(f"{ref} needs {needed:.0f} GB of free disk space. Only {free / 1e9:.0f} GB are free.")
        with self._lock:
            current = self._downloads.get(ref)
            if current and current.status in _ACTIVE:
                raise ConflictError(f"{ref} is already being downloaded.")
            job = self._downloads[ref] = Download(ref, variant.bytes)
        self._pool.submit(self._run, job, variant)

    def cancel(self, ref: str) -> None:
        """Stop a download, or clear a finished one from the list. Ollama keeps the part it has and continues there."""
        with self._lock:
            job = self._downloads.get(ref)
            if job is None:
                raise NotFoundError(f"{ref} is not being downloaded.")
            if job.status in _ACTIVE:
                job.cancelled = True
                if job.status == "queued":
                    job.status = "cancelled"
            else:
                del self._downloads[ref]

    def _run(self, job: Download, variant: Variant) -> None:
        with self._lock:
            if job.cancelled:
                job.status = "cancelled"
                return
            job.status = "downloading"

        def progress(done: int, total: int, detail: str) -> None:
            with self._lock:
                job.done, job.total, job.detail = done, max(total, variant.bytes), detail

        try:
            self._ollama().pull(job.ref, progress, lambda: job.cancelled)
            self._registry.refresh()
            status, detail = "finished", ""
            self._events.emit("model.downloaded", f"{job.ref} was downloaded")
        except OperationCancelled:
            status, detail = "cancelled", ""
        except AepError as exc:
            status, detail = "failed", exc.message
            log.warning("download failed", extra={"model": job.ref, "error": exc.message})
        except Exception:
            log.exception("download failed")
            status, detail = "failed", "The download failed unexpectedly. The log has the details."
        with self._lock:
            job.status, job.detail = status, detail

    # Deleting

    def delete(self, model_id: str) -> None:
        model = self._registry.get(model_id)
        if model.provider != "ollama":
            raise InvalidInputError(f"{model.model_ref} was not installed with Ollama, so it cannot be deleted here.")
        self._refuse_if_used(model)
        self._ollama().delete(model.model_ref)
        self._registry.refresh()
        self._registry.forget_removed()
        self._events.emit("model.deleted", f"{model.model_ref} was deleted")

    def _refuse_if_used(self, model: ModelConfiguration) -> None:
        status = self._scheduler.status()
        tickets: list[Any] = [*status["active"], *status["waiting"]]  # type: ignore[misc]
        assigned = any(a.model_id == model.id for a in self._registry.assignments())
        with self._db.session() as s:
            at_work = select(Workflow.id).where(Workflow.status.in_([WorkflowStatus.RUNNING, WorkflowStatus.QUEUED]))
            measured = select(ModelEvaluation.id).where(
                ModelEvaluation.model_id == model.id, ModelEvaluation.status == "RUNNING"
            )
            busy = (assigned and s.scalar(at_work.limit(1))) or s.scalar(measured.limit(1))
        if busy or any(t["model"] == model.model_ref for t in tickets):
            raise ConflictError(f"{model.model_ref} is in use. Wait until the work has finished, or pause it.")


def _usable(variants: list[Variant]) -> list[Variant]:
    """Without those for Apple computers, and without "latest" if the same model also has a clear name."""
    apple = {v.digest for v in variants if "mlx" in v.ref and v.digest}
    named = {v.digest for v in variants if not v.ref.endswith(":latest") and v.digest}
    return [
        v
        for v in variants
        if "mlx" not in v.ref and v.digest not in apple and not (v.ref.endswith(":latest") and v.digest in named)
    ]


def _free_disk() -> int | None:
    """Free space where Ollama keeps models, as far as this can be known from here."""
    folder = Path(os.environ.get("OLLAMA_MODELS") or Path.home() / ".ollama" / "models")
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    try:
        return shutil.disk_usage(folder).free
    except OSError:
        return None
