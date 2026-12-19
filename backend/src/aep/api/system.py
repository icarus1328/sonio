import shutil
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError

from aep import __version__
from aep.agents.roles import BUILDERS
from aep.agents.skills import GUIDES
from aep.api.common import ContainerDep, as_dict
from aep.git_integration.repository import GitError, run_git
from aep.model_runtime.resources import snapshot

router = APIRouter(tags=["system"])
_ISOLATION = {
    "container": (
        "The code of each project runs in a Windows container of its own. It cannot open your files, stored sign-ins, "
        "other projects or programs on this computer. Installing packages, languages without "
        "built-in support, and programs that you start can use the internet."
    ),
    "low-integrity": (
        "Weak isolation: Windows only blocks writes outside of a temporary copy. Project code can read your files and "
        "use the network."
    ),
    "job-only": "Isolation is off: project code runs with your full user rights.",
}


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
    mode = c.broker.isolation_mode
    add("Execution broker", mode == "container", _ISOLATION[mode])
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
            "copyable": d.role in BUILDERS,
            "guides": [
                {"activity": activity, "skill": guide.skill, "text": guide.text}
                for activity, guide in GUIDES.items()
                if (d.base_role or d.role) in guide.roles
            ],
        }
        for d in c.roles.definitions()
    ]


class AgentIn(BaseModel):
    base_role: str = Field(max_length=100)
    name: str = Field(min_length=1, max_length=40)
    extra: str = Field("", max_length=4000)  # what only this agent is told


class AgentChange(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    extra: str = Field("", max_length=4000)


@router.post("/agents", status_code=201)
def make_agent(body: AgentIn, c: ContainerDep) -> dict[str, Any]:
    """Copy one of the agents that write code or tests."""
    return as_dict(c.roles.make(body.base_role, body.name, body.extra))


@router.put("/agents/{role}")
def change_agent(role: str, body: AgentChange, c: ContainerDep) -> dict[str, Any]:
    return as_dict(c.roles.change(role, body.name, body.extra))


@router.delete("/agents/{role}", status_code=204)
def remove_agent(role: str, c: ContainerDep) -> None:
    c.roles.remove(role)


@router.get("/settings")
def settings(c: ContainerDep) -> dict[str, Any]:
    """Effective configuration, without anything secret. Change it in .env and restart."""
    secret = {"database_url", "test_database_url"}
    return {k: v for k, v in c.settings.model_dump(mode="json").items() if k not in secret and v is not None}
