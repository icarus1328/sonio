from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on

from aep.api.common import ContainerDep, as_dict
from aep.database.models import AcceptanceCriterion, ArchitectureDecision, Lesson, Stage, Workflow
from aep.domain.errors import InvalidInputError, NotFoundError
from aep.git_integration.repository import GitRepository

router = APIRouter(prefix="/projects", tags=["projects"])


class SourceIn(BaseModel):
    location: str = Field(min_length=1, max_length=1000)  # a GitHub link, or the full path of a local folder
    folder: str = Field("", max_length=60)


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    objective: str = Field("", max_length=400_000)
    sources: list[SourceIn] = []
    language: Literal["python", "javascript", "typescript", "python+javascript", "python+typescript", "any"] | None = (
        None  # None: the agents decide
    )


class ModelSteps(BaseModel):
    """Which models take turns. Ids of models, or None."""

    escalate: bool = False  # go on with a larger local model when one fails
    start: str | None = None  # a small local model for the easy tasks
    cloud: str | None = None  # the last resort. Prompts and code go there, so only the developer can allow it


class ProjectSettings(BaseModel):
    require_plan_approval: bool | None = None
    team: bool | None = None  # always several agents, also for small work
    parallel: int | None = Field(None, ge=1, le=8)  # how many of them work at the same time
    race: bool | None = None  # two agents compete for each difficult task
    principles: str | None = Field(None, max_length=20_000)  # the constitution: rules that every agent follows
    budget_usd: float | None = Field(None, ge=0)  # for one piece of work. 0 or nothing: no limit
    budget_minutes: float | None = Field(None, ge=0)
    stages: bool | None = None  # build a requirement with several user stories one story after the other
    # Which model an agent uses in this project, as role: id of the model. "default" is for agents without their own.
    agent_models: dict[str, str] | None = None
    local_only: bool | None = None  # nothing of this project is sent to a cloud model
    models: ModelSteps | None = None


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
        built = {w["id"]: w for w in workflows}
        stages: list[dict[str, Any]] = [
            {
                "number": x.number,
                "title": x.title,
                "criteria": len(x.criteria),
                "workflow_id": x.workflow_id,
                "status": built.get(x.workflow_id, {}).get("status"),
                "verdict": built.get(x.workflow_id, {}).get("verdict"),
                "merged": bool(built.get(x.workflow_id, {}).get("merged_commit")),
                "unconfirmed": [],
            }
            for x in s.scalars(select(Stage).where(Stage.project_id == project_id).order_by(Stage.number))
        ]
        for stage in stages:  # a finished stage that waits for the developer: what was not confirmed in it
            if stage["status"] == "COMPLETED" and not stage["merged"]:
                criteria = select(AcceptanceCriterion).where(AcceptanceCriterion.workflow_id == stage["workflow_id"])
                stage["unconfirmed"] = [
                    {"number": c.number, "statement": c.statement, "evidence": c.evidence}
                    for c in s.scalars(criteria.order_by(AcceptanceCriterion.number))
                    if c.status != "VERIFIED"
                ]
    workspace = str(c.projects.workspace(project))
    return {**as_dict(project), "workspace": workspace, "workflows": workflows, "decisions": records, "stages": stages}


@router.post("/{project_id}/stages/continue")
def continue_build(project_id: str, c: ContainerDep, again: bool = False) -> dict[str, Any]:
    """Build the next stage of an application, or again the one whose work failed or was stopped. With `again`, also
    one that is finished but was not merged."""
    c.live.close(project_id)
    workflow = c.workflows.continue_build(project_id, again)
    return {"workflow": as_dict(workflow) if workflow else None}


@router.delete("/{project_id}", status_code=204)
def delete_project(project_id: str, c: ContainerDep) -> None:
    c.live.close(project_id)  # a program that still runs would keep the folder busy
    c.projects.delete(project_id)


@router.patch("/{project_id}/settings")
def update_settings(project_id: str, body: ProjectSettings, c: ContainerDep) -> dict[str, Any]:
    changes = {k: v for k, v in body.model_dump().items() if v is not None}
    if steps := body.models:
        if steps.start and c.models.get(steps.start).provider in c.models.cloud:
            raise InvalidInputError("Only a model on this computer can do the easy tasks here.")
        if steps.cloud and c.models.get(steps.cloud).provider not in c.models.cloud:
            raise InvalidInputError("Choose a model of a connected cloud provider.")
    chosen = body.agent_models
    if chosen is not None:
        roles = {d.role for d in c.roles.definitions()} | {"default"}
        chosen = changes["agent_models"] = {role: model for role, model in chosen.items() if model}
        for role, model_id in chosen.items():
            model = c.models.get(model_id)
            if role not in roles:
                raise InvalidInputError(f"There is no agent '{role}'.")
            if not model.installed or not model.supports_tools:
                raise InvalidInputError(f"{model.model_ref} is not installed or cannot call tools, which agents need.")
    settings = {**c.projects.get(project_id).settings, **changes}
    if settings.get("local_only"):
        for role, model_id in (settings.get("agent_models") or {}).items():
            model = c.models.get(model_id)
            if model.provider in c.models.cloud:
                raise InvalidInputError(
                    f"This project uses only models on this computer, and {model.model_ref} for {role} is not one. "
                    "Choose another model for it first."
                )
    return as_dict(c.projects.update_settings(project_id, changes))


@router.get("/{project_id}/lessons")
def lessons(project_id: str, c: ContainerDep) -> list[dict[str, Any]]:
    """What went wrong in this project and what helped. Only its own agents are told."""
    with c.db.session() as s:
        known = (Lesson.project_id == project_id) & Lesson.solved.is_not(None)
        return [
            as_dict(x) for x in s.scalars(select(Lesson).where(known).order_by(Lesson.created_at.desc()).limit(200))
        ]


@router.delete("/{project_id}/lessons/{lesson_id}", status_code=204)
def forget_lesson(project_id: str, lesson_id: str, c: ContainerDep) -> None:
    with c.db.session() as s:
        lesson = s.get(Lesson, lesson_id)
        if lesson is None or lesson.project_id != project_id:
            raise NotFoundError("This lesson does not exist.")
        s.delete(lesson)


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
