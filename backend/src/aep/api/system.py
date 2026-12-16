import shutil
from typing import Any

from fastapi import APIRouter
from sqlalchemy.exc import SQLAlchemyError

from aep import __version__
from aep.agents.skills import GUIDES
from aep.api.common import ContainerDep, as_dict
from aep.git_integration.repository import GitError, run_git
from aep.model_runtime.resources import snapshot

router = APIRouter(tags=["system"])
_ISOLATED = (
    "Project code runs in a temporary copy, and Windows blocks writes elsewhere. "
    "Reading files and network access are not blocked."
)
_UNISOLATED = "Isolation is off: project code runs with your full user rights."


@router.get("/health")
def health(c: ContainerDep) -> dict[str, Any]:
    """Live checks of everything the platform depends on."""
    checks: list[dict[str, Any]] = [{"name": "Backend", "ok": True, "detail": f"Version {__version__}"}]

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    try:
        add("PostgreSQL", True, f"Version {c.db.ping()}")
    except SQLAlchemyError as exc:
        add("PostgreSQL", False, f"Not reachable ({type(exc).__name__}). Run scripts\\db.ps1 start.")
    for name, provider in c.models.providers.items():
        state = provider.health()
        add(
            f"Model runtime: {c.models.cloud.get(name, name)}",
            state.ok,
            state.detail + (f" Version {state.version}" if state.version else ""),
        )
    isolated = c.broker.isolation_mode == "low-integrity"
    add("Execution broker", isolated, _ISOLATED if isolated else _UNISOLATED)
    reading = c.requirements.reader.available()
    missing = "Attachments cannot be read. Run scripts\\docling.ps1."
    add("Document reader", reading, "docling reads attached PDFs and images." if reading else missing)
    root = c.settings.projects_dir
    try:
        root.mkdir(parents=True, exist_ok=True)
        probe = root / ".write-probe"
        probe.write_text("")
        probe.unlink()
        free = shutil.disk_usage(root).free // 2**30
        add("Workspace", free >= 5, f"{free} GB free in {root}")
        add("Git", True, run_git(root, "--version").strip())
    except GitError as exc:
        add("Git", False, f"Git is not usable: {exc}")
    except OSError as exc:
        add("Workspace", False, str(exc))
    return {"ok": all(x["ok"] for x in checks), "checks": checks}


@router.get("/resources")
def resources(c: ContainerDep) -> dict[str, Any]:
    now = snapshot()
    return {**now.__dict__, "gpus": [g.__dict__ for g in now.gpus], "inference": c.scheduler.status()}


@router.get("/agents")
def agents(c: ContainerDep) -> list[dict[str, Any]]:
    """Role definitions, with the working methods that are added when the model in use has skills turned on."""
    return [
        {
            **as_dict(d),
            "guides": [
                {"activity": activity, "skill": guide.skill, "text": guide.text}
                for activity, guide in GUIDES.items()
                if d.role in guide.roles
            ],
        }
        for d in c.roles.definitions()
    ]


@router.get("/settings")
def settings(c: ContainerDep) -> dict[str, Any]:
    """Effective configuration, without anything secret. Change it in .env and restart."""
    secret = {"database_url", "test_database_url"}
    return {k: v for k, v in c.settings.model_dump(mode="json").items() if k not in secret and v is not None}
