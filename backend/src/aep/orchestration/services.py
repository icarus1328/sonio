"""Shared collaborators of the workflow nodes."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypedDict

from sqlalchemy import select

from aep.agents.roles import MAIN_ENGINEER
from aep.agents.runner import AgentRunner
from aep.database.models import AcceptanceCriterion, Approval, Project, Requirement, Task, TestResult, TestRun, Workflow
from aep.database.session import Database
from aep.domain.errors import ApprovalRequired, ConflictError, NotFoundError
from aep.execution.broker import ExecutionBroker
from aep.observability.events import EventLog
from aep.orchestration.context import RunContext, languages_of, render_specification
from aep.orchestration.tasks import TaskService
from aep.orchestration.verification import Verifier
from aep.project_management.projects import ProjectService
from aep.testing.toolchains import Stack


class State(TypedDict, total=False):
    """Checkpointed graph state. Deliberately small: everything substantial is in the database and in Git."""

    workflow_id: str
    task_id: str | None
    failure: str | None
    parallel: bool
    packages: list[str]


class PlanRejected(Exception):
    pass


@dataclass
class Services:
    db: Database
    events: EventLog
    projects: ProjectService
    broker: ExecutionBroker
    agents: AgentRunner
    tasks: TaskService
    verifier: Verifier
    simple_plan_modules: int
    main_agent_modules: int
    max_repair_attempts: int
    agent_max_steps: int
    max_parallel_agents: int
    ask_for_packages: bool
    cancelled_for: Callable[[str], Callable[[], bool]]
    may_continue: Callable[[str], None]  # raises if the developer paused or cancelled a workflow

    def context(self, state: State) -> RunContext:
        with self.db.session() as s:
            workflow = s.get(Workflow, state["workflow_id"])
            project = s.get(Project, workflow.project_id) if workflow else None
        if workflow is None or project is None:
            raise NotFoundError("The workflow no longer exists.")
        toolchain = Stack(workflow.toolchain or "python")
        return RunContext(
            workflow, project, self.projects.workspace(project), toolchain, self.cancelled_for(workflow.id)
        )

    def parallel(self, ctx: RunContext) -> int:
        """How many agents work at the same time. Where agents set up the tools, they share one folder with them."""
        if ctx.free:
            return 1
        return min(int(ctx.project.settings.get("parallel") or 1), self.max_parallel_agents)

    def requirements(self, ctx: RunContext) -> tuple[list[Requirement], list[AcceptanceCriterion]]:
        with self.db.session() as s:
            requirements = select(Requirement).where(Requirement.workflow_id == ctx.workflow.id)
            criteria = select(AcceptanceCriterion).where(AcceptanceCriterion.workflow_id == ctx.workflow.id)
            return (
                list(s.scalars(requirements.order_by(Requirement.number))),
                list(s.scalars(criteria.order_by(AcceptanceCriterion.number))),
            )

    def specification(self, ctx: RunContext) -> str:
        """For prompts. The request itself comes first, so that nobody depends on how well it was summarised."""
        return (
            f'What the developer asked for:\n"""\n{ctx.workflow.request}\n"""\n\n'
            "Requirements and acceptance criteria:\n"
            f"{render_specification(*self.requirements(ctx))}{self.parts(ctx)}"
        )

    @staticmethod
    def parts(ctx: RunContext) -> str:
        """How a project is organised whose code is not at the top."""
        others = [s["folder"] for s in ctx.project.sources if s["folder"] and "any" in languages_of(s)]
        lines = []
        for language in ctx.toolchain.languages:
            for part in language.parts(ctx.workspace):
                python = language.profile.engine == "python"
                hint = " Inside it, modules are imported without the folder name." if python else ""
                lines.append(f"- {part}/ is {language.profile.title}.{hint}")
        if not lines and not others:
            return ""
        lines += [f"- {o}/ uses other languages. The commands in sonio.json build and test it." for o in others]
        return "\n\nThe project consists of several parts:\n" + "\n".join(lines)

    @staticmethod
    def render_architecture(ctx: RunContext) -> str:
        architecture: dict[str, Any] = ctx.workflow.architecture or {}
        lines = [architecture.get("overview", "")]
        for module in architecture.get("modules", []):
            lines.append(f"\n{module['path']}: {module['purpose']}")
            lines += [f"  {signature}" for signature in module["public_interface"]]
            if module.get("uses"):
                lines.append(f"  imports {', '.join(module['uses'])}")
        return "\n".join(lines)

    def engineer(self, ctx: RunContext) -> str:
        """Who changes the code after the tasks are done: the main engineer, if one worked on it."""
        with self.db.session() as s:
            alone = select(Task.id).where(Task.workflow_id == ctx.workflow.id, Task.role == MAIN_ENGINEER).limit(1)
            return MAIN_ENGINEER if s.scalar(alone) else "backend_engineer"

    def extra_package(self, ctx: RunContext, package: str) -> str | None:
        """Ask the developer for a package that an agent wants while it works. Returns why it is refused, if it is."""
        kind = f"package {package}"
        with self.db.session() as s:
            found = s.scalar(select(Approval).where(Approval.workflow_id == ctx.workflow.id, Approval.kind == kind))
            if found and found.status == "approved":
                return None
            if found and found.status == "rejected":
                reason = f": {found.comment}" if found.comment else ""
                return f"The developer does not want {package} to be installed{reason}. Do without it."
            if found is None:
                ids = {"project_id": ctx.project.id, "workflow_id": ctx.workflow.id}
                title = f"Install package: {package}"
                s.add(Approval(kind=kind, title=title, details={"packages": [package]}, **ids))
                self.events.emit("approval.requested", title, ctx.scope(), level="warning", session=s, kind="package")
        raise ApprovalRequired(f"Install package: {package}")

    def require_approval(self, ctx: RunContext, kind: str, title: str, details: dict[str, Any]) -> None:
        """Returns if approved; otherwise records the request and stops the workflow."""
        with self.db.session() as s:
            query = select(Approval).where(Approval.workflow_id == ctx.workflow.id, Approval.kind == kind)
            approval = s.scalar(query)
            if approval and approval.status == "approved" and approval.details == details:
                return
            if approval and approval.status == "rejected":
                if kind == "plan":
                    raise PlanRejected
                raise ConflictError(f"Rejected by the developer: {title}")
            if approval is None:
                ids = {"project_id": ctx.project.id, "workflow_id": ctx.workflow.id}
                s.add(Approval(kind=kind, title=title, details=details, **ids))
                self.events.emit("approval.requested", title, ctx.scope(), level="warning", session=s, kind=kind)
            elif approval.status == "approved":  # what was approved is not what is being asked now
                approval.title, approval.details, approval.status, approval.decided_at = title, details, "pending", None
        raise ApprovalRequired(title)


def known_failures(services: Services, workflow_id: str) -> frozenset[str]:
    """Tests that already failed before the workflow changed anything."""
    with services.db.session() as s:
        query = (
            select(TestResult.name)
            .join(TestRun)
            .where(TestRun.workflow_id == workflow_id, TestRun.scope == "baseline")
            .where(TestResult.outcome.in_(["failed", "error"]))
        )
        return frozenset(s.scalars(query))
