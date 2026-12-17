from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on

from aep.api.common import ContainerDep, as_dict
from aep.database.models import ArchitectureDecision, Workflow
from aep.git_integration.repository import GitRepository

router = APIRouter(prefix="/projects", tags=["projects"])


class SourceIn(BaseModel):
    location: str = Field(min_length=1, max_length=1000)  # a GitHub link, or the full path of a local folder
    folder: str = Field("", max_length=60)


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    objective: str = Field("", max_length=20_000)
    sources: list[SourceIn] = []
    language: Literal["python", "javascript", "typescript", "any"] | None = None  # None lets the request decide


class ProjectSettings(BaseModel):
    require_plan_approval: bool | None = None
    team: bool | None = None  # always several agents, also for small work
    parallel: int | None = Field(None, ge=1, le=8)  # how many of them work at the same time


@router.get("")
def list_projects(c: ContainerDep) -> list[dict[str, Any]]:
    with c.db.session() as s:
        order = (Workflow.project_id, Workflow.created_at.desc())
        latest = select(Workflow).ext(distinct_on(Workflow.project_id)).order_by(*order)
        by_project = {w.project_id: as_dict(w, "architecture") for w in s.scalars(latest)}
    return [{**as_dict(p), "latest_workflow": by_project.get(p.id)} for p in c.projects.all_projects()]


@router.post("", status_code=201)
def create_project(body: ProjectIn, c: ContainerDep) -> dict[str, Any]:
    sources = [(s.location, s.folder) for s in body.sources]
    return as_dict(c.projects.create(body.name, body.objective, sources, body.language))


@router.get("/{project_id}")
def get_project(project_id: str, c: ContainerDep) -> dict[str, Any]:
    project = c.projects.get(project_id)
    with c.db.session() as s:
        query = select(Workflow).where(Workflow.project_id == project_id).order_by(Workflow.created_at.desc())
        workflows = [as_dict(w, "architecture") for w in s.scalars(query)]
        decisions = select(ArchitectureDecision).where(ArchitectureDecision.project_id == project_id)
        records = [as_dict(d) for d in s.scalars(decisions.order_by(ArchitectureDecision.number))]
    workspace = str(c.projects.workspace(project))
    return {**as_dict(project), "workspace": workspace, "workflows": workflows, "decisions": records}


@router.delete("/{project_id}", status_code=204)
def delete_project(project_id: str, c: ContainerDep) -> None:
    c.live.close(project_id)  # a program that still runs would keep the folder busy
    c.projects.delete(project_id)


@router.patch("/{project_id}/settings")
def update_settings(project_id: str, body: ProjectSettings, c: ContainerDep) -> dict[str, Any]:
    return as_dict(c.projects.update_settings(project_id, body.model_dump(exclude_none=True)))


@router.get("/{project_id}/files")
def files(project_id: str, c: ContainerDep) -> list[dict[str, Any]]:
    return c.projects.files(project_id)


@router.get("/{project_id}/files/content")
def file_content(project_id: str, path: str, c: ContainerDep) -> dict[str, Any]:
    return c.projects.read_file(project_id, path)


@router.get("/{project_id}/git")
def git(project_id: str, c: ContainerDep) -> dict[str, Any]:
    repo = GitRepository(c.projects.workspace(c.projects.get(project_id)))
    return {"branch": repo.current_branch(), "status": repo.status(), "log": repo.log()}
