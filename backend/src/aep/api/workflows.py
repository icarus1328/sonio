from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from aep.api.common import ContainerDep, as_dict
from aep.application.container import Container
from aep.database.models import (
    AcceptanceCriterion,
    AgentDefinition,
    AgentRun,
    Approval,
    ChangeSet,
    CommandRun,
    Deliverable,
    Evidence,
    Finding,
    Instruction,
    Milestone,
    ModelCall,
    Requirement,
    Task,
    TaskDependency,
    TaskTransition,
    TestResult,
    TestRun,
    ToolCall,
    Workflow,
)
from aep.domain.errors import NotFoundError
from aep.domain.states import ACTIVE_WORKFLOW
from aep.git_integration.repository import GitRepository
from aep.orchestration.dialogue import tell
from aep.orchestration.proof import render_proof
from aep.orchestration.services import spent

router = APIRouter(tags=["workflows"])


class WorkflowIn(BaseModel):
    request: str = Field(max_length=400_000)


class DecisionIn(BaseModel):
    approved: bool
    comment: str | None = Field(None, max_length=2000)


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    task_id: str | None = None  # None tells everybody


class PullRequestIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field("", max_length=60_000)


@router.post("/projects/{project_id}/workflows", status_code=201)
def create_workflow(project_id: str, body: WorkflowIn, c: ContainerDep) -> dict[str, Any]:
    c.live.close(project_id)  # the work may install packages that a running program uses
    return as_dict(c.workflows.create(project_id, body.request))


def _workflow(c: Container, workflow_id: str) -> Workflow:
    with c.db.session() as s:
        workflow = s.get(Workflow, workflow_id)
    if workflow is None:
        raise NotFoundError("This workflow does not exist.")
    return workflow


@router.get("/workflows/{workflow_id}")
def get_workflow(workflow_id: str, c: ContainerDep) -> dict[str, Any]:
    """Everything recorded about a workflow except bulky output, which has its own endpoints."""
    result = as_dict(_workflow(c, workflow_id))
    sections: list[tuple[str, Any, Any]] = [
        ("requirements", Requirement, Requirement.number),
        ("criteria", AcceptanceCriterion, AcceptanceCriterion.number),
        ("milestones", Milestone, Milestone.number),
        ("tasks", Task, Task.number),
        ("agent_runs", AgentRun, AgentRun.created_at),
        ("commands", CommandRun, CommandRun.created_at),
        ("test_runs", TestRun, TestRun.created_at),
        ("evidence", Evidence, Evidence.created_at),
        ("changes", ChangeSet, ChangeSet.created_at),
        ("findings", Finding, Finding.created_at),
        ("approvals", Approval, Approval.created_at),
        ("instructions", Instruction, Instruction.created_at),
    ]
    with c.db.session() as s:
        for name, model, order in sections:
            query = select(model).where(model.workflow_id == workflow_id).order_by(order)
            result[name] = [as_dict(r, "transcript_path", "log_path", "conversation") for r in s.scalars(query)]
        links = select(TaskDependency).where(TaskDependency.task_id.in_([t["id"] for t in result["tasks"]]))
        depends: dict[str, list[str]] = {}
        for link in s.scalars(links):
            depends.setdefault(link.task_id, []).append(link.depends_on_id)
        for task in result["tasks"]:
            task["depends_on"] = depends.get(task["id"], [])
        titles = {(d.role, d.version): d.title for d in s.scalars(select(AgentDefinition))}
        for run in result["agent_runs"]:
            run["title"] = titles.get((run["role"], run["definition_version"]))
        deliverable = s.scalar(select(Deliverable).where(Deliverable.workflow_id == workflow_id))
        result["deliverable"] = as_dict(deliverable) if deliverable else None
    result["picture"] = False
    result["spent"] = spent(c.db, c.models, workflow_id)
    return result


@router.get("/workflows/{workflow_id}/live")
def live(workflow_id: str, c: ContainerDep) -> list[dict[str, Any]]:
    """What every agent of this work is doing right now: the answer that its model is writing, the tool call that
    runs, its todo list and its last calls. Only agents that are at work are listed."""
    found = []
    with c.db.session() as s:
        running = select(AgentRun).where(AgentRun.workflow_id == workflow_id, AgentRun.status == "RUNNING")
        titles = {(d.role, d.version): d.title for d in s.scalars(select(AgentDefinition))}
        for run in s.scalars(running.order_by(AgentRun.created_at)):
            calls = select(ToolCall).where(ToolCall.agent_run_id == run.id).order_by(ToolCall.created_at.desc())
            last = [
                {
                    "tool": call.tool,
                    "shown": next(
                        (str(call.arguments[k])[:200] for k in ("path", "command", "name") if call.arguments.get(k)), ""
                    ),
                    "ok": call.ok,
                }
                for call in s.scalars(calls.limit(8))
            ]
            watched = c.agents.watched(run.id)
            found.append(
                {
                    "run_id": run.id,
                    "role": run.role,
                    "title": titles.get((run.role, run.definition_version)),
                    "purpose": run.purpose,
                    "task_id": run.task_id,
                    "model_ref": run.model_ref,
                    "model_calls": run.inference_calls,
                    "todo": run.todo or [],
                    "calls": last[::-1],
                    "writing": bool(watched and watched.writing),
                    "text": watched.text if watched else "",
                    "thinking": watched.thinking if watched else "",
                    "calling": watched.calling if watched else None,
                    "doing": watched.doing if watched else None,
                }
            )
    return found


@router.get("/workflows/{workflow_id}/usage")
def usage(workflow_id: str, c: ContainerDep) -> dict[str, Any]:
    """What every call of a model used in this work, with what was read from the cache of the provider."""
    _workflow(c, workflow_id)
    with c.db.session() as s:
        runs = {r.id: r for r in s.scalars(select(AgentRun).where(AgentRun.workflow_id == workflow_id))}
        query = select(ModelCall).where(ModelCall.workflow_id == workflow_id)
        calls = [
            {**as_dict(call), "role": runs[call.agent_run_id].role, "purpose": runs[call.agent_run_id].purpose}
            for call in s.scalars(query.order_by(ModelCall.created_at, ModelCall.sequence))
        ]
    return {"spent": spent(c.db, c.models, workflow_id), "calls": calls}


@router.post("/workflows/{workflow_id}/messages", status_code=201)
def send_message(workflow_id: str, body: MessageIn, c: ContainerDep) -> dict[str, Any]:
    return as_dict(tell(c.db, c.events, workflow_id, body.text, body.task_id))


@router.get("/workflows/{workflow_id}/proof")
def proof(workflow_id: str, c: ContainerDep, download: bool = False) -> HTMLResponse:
    """One page to pass on: every requirement, its test and the result."""
    workflow = _workflow(c, workflow_id)
    with c.db.session() as s:
        report = s.scalar(select(Deliverable.report).where(Deliverable.workflow_id == workflow_id))
    if report is None:
        raise NotFoundError("There is no report yet. It is written when the work is finished.")
    headers = {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="proof-{workflow.id[:8]}.html"'
    return HTMLResponse(render_proof(report, None), headers=headers)


@router.get("/workflows/{workflow_id}/pull-request")
def preview_pull_request(workflow_id: str, c: ContainerDep) -> dict[str, Any]:
    return c.pull_requests.preview(workflow_id)


@router.post("/workflows/{workflow_id}/pull-request", status_code=201)
def open_pull_request(workflow_id: str, body: PullRequestIn, c: ContainerDep) -> dict[str, Any]:
    return {"url": c.pull_requests.open(workflow_id, body.title, body.body)}


@router.post("/workflows/{workflow_id}/{action}")
def control(
    workflow_id: str, action: Literal["pause", "resume", "cancel", "accept"], c: ContainerDep
) -> dict[str, Any]:
    if action in ("resume", "accept"):
        c.live.close(_workflow(c, workflow_id).project_id)
    getattr(c.workflows, action)(workflow_id)
    if action == "accept":  # its downloads only take space now, and are made again when needed
        project = c.projects.get(_workflow(c, workflow_id).project_id)
        with c.db.session() as s:
            active = select(Workflow.id).where(Workflow.project_id == project.id, Workflow.status.in_(ACTIVE_WORKFLOW))
            busy = s.scalar(active.limit(1)) is not None  # the next stage of an application has begun already
        if not busy:
            c.broker.sandbox_of(c.projects.workspace(project)).remove()
    return as_dict(_workflow(c, workflow_id))


@router.post("/approvals/{approval_id}")
def decide(approval_id: str, body: DecisionIn, c: ContainerDep) -> dict[str, Any]:
    return as_dict(c.workflows.decide(approval_id, body.approved, body.comment))


@router.get("/workflows/{workflow_id}/diff")
def diff(workflow_id: str, c: ContainerDep) -> dict[str, Any]:
    workflow = _workflow(c, workflow_id)
    if not workflow.base_commit or not workflow.branch:
        return {"files": [], "diff": "", "truncated": False}
    repo = GitRepository(c.projects.workspace(c.projects.get(workflow.project_id)))
    text = repo.diff(workflow.base_commit, workflow.branch)
    files = repo.changed_files(workflow.base_commit, workflow.branch)
    return {"files": files, "diff": text[:1_000_000], "truncated": len(text) > 1_000_000}


def _children(c: Container, model: Any, parent: Any, parent_id: str, order: Any) -> list[dict[str, Any]]:
    with c.db.session() as s:
        return [as_dict(r) for r in s.scalars(select(model).where(parent == parent_id).order_by(order))]


@router.get("/tasks/{task_id}/history")
def task_history(task_id: str, c: ContainerDep) -> list[dict[str, Any]]:
    return _children(c, TaskTransition, TaskTransition.task_id, task_id, TaskTransition.id)


@router.get("/agent-runs/{run_id}/tool-calls")
def tool_calls(run_id: str, c: ContainerDep) -> list[dict[str, Any]]:
    return _children(c, ToolCall, ToolCall.agent_run_id, run_id, ToolCall.sequence)


@router.get("/test-runs/{run_id}/results")
def test_results(run_id: str, c: ContainerDep) -> list[dict[str, Any]]:
    return _children(c, TestResult, TestResult.test_run_id, run_id, TestResult.name)


@router.get("/commands/{command_id}/output")
def command_output(command_id: str, c: ContainerDep) -> dict[str, Any]:
    with c.db.session() as s:
        command = s.get(CommandRun, command_id)
    if command is None:
        raise NotFoundError("This command does not exist.")
    path = Path(command.log_path) if command.log_path else None
    if path is None or not path.is_file():
        return {"output": "", "available": False}
    return {"output": path.read_text("utf-8", errors="replace")[:500_000], "available": True}
