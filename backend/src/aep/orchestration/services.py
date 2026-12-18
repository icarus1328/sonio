"""Shared collaborators of the workflow nodes."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

from sqlalchemy import func, select

from aep.agents.runner import AgentRunner
from aep.database.models import (
    AcceptanceCriterion,
    AgentRun,
    Approval,
    Instruction,
    Project,
    Requirement,
    Stage,
    TestResult,
    TestRun,
    Workflow,
)
from aep.database.session import Database
from aep.domain.errors import ApprovalRequired, ConflictError, NotFoundError
from aep.execution.broker import ExecutionBroker
from aep.model_runtime.prices import Usage, cost_of, priced
from aep.observability.events import EventLog
from aep.orchestration.context import RunContext, languages_of, render_specification
from aep.orchestration.tasks import TaskService
from aep.orchestration.verification import Verifier
from aep.project_management.live import LiveRuns
from aep.project_management.projects import ProjectService
from aep.testing.toolchains import DATABASE, Stack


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
    live: LiveRuns
    logs_dir: Path
    max_repair_attempts: int
    agent_max_steps: int
    max_parallel_agents: int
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

    def stage(self, ctx: RunContext) -> Stage | None:
        """The user story that this work builds, if the application is built story by story."""
        with self.db.session() as s:
            return s.scalar(select(Stage).where(Stage.workflow_id == ctx.workflow.id))

    def parallel(self, ctx: RunContext) -> int:
        """How many agents work at the same time."""
        wished = int(ctx.project.settings.get("parallel") or self.max_parallel_agents)
        return max(1, min(wished, self.max_parallel_agents))

    def requirements(self, ctx: RunContext) -> tuple[list[Requirement], list[AcceptanceCriterion]]:
        with self.db.session() as s:
            requirements = select(Requirement).where(Requirement.workflow_id == ctx.workflow.id)
            criteria = select(AcceptanceCriterion).where(AcceptanceCriterion.workflow_id == ctx.workflow.id)
            return (
                list(s.scalars(requirements.order_by(Requirement.number))),
                list(s.scalars(criteria.order_by(AcceptanceCriterion.number))),
            )

    def specification(self, ctx: RunContext, task_id: str | None = None) -> str:
        """For prompts. The request itself comes first, so that nobody depends on how well it was summarised."""
        principles = str(ctx.project.settings.get("principles") or "").strip()
        rules = (
            f"Principles of this project, which come before everything else:\n{principles}\n\n" if principles else ""
        )
        return (
            f'{rules}What the developer asked for:\n"""\n{ctx.workflow.request}\n"""\n\n'
            "Requirements and acceptance criteria:\n"
            f"{render_specification(*self.requirements(ctx))}{self.parts(ctx)}{self.said(ctx, task_id)}"
        )

    def said(self, ctx: RunContext, task_id: str | None = None) -> str:
        """What the developer told the agents since the work started."""
        with self.db.session() as s:
            mine = Instruction.task_id.is_(None) | (Instruction.task_id == task_id)
            query = select(Instruction.text).where(Instruction.workflow_id == ctx.workflow.id, mine)
            told = list(s.scalars(query.order_by(Instruction.created_at)))
        if not told:
            return ""
        listed = "\n".join(f"- {t}" for t in told)
        return f"\n\nThe developer said later, and this comes before everything above where they differ:\n{listed}"

    def unsettled(self, workflow_id: str) -> list[Instruction]:
        """What the developer said and nobody has looked after for certain."""
        with self.db.session() as s:
            query = select(Instruction).where(Instruction.workflow_id == workflow_id, Instruction.done.is_(None))
            return list(s.scalars(query.order_by(Instruction.created_at)))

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
        if ctx.project.origin == "new" and ctx.toolchain.separate(ctx.workspace):
            lines.append(
                f"- {DATABASE}/ holds the tables as SQL. The server creates a new database from {DATABASE}/schema.sql."
            )
            lines.append(
                "- The pages get and change all data through the routes of the server, at http://localhost:8000."
            )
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
        for title, key in (("Data model", "data_model"), ("Contracts between the parts", "contracts")):
            if architecture.get(key):
                lines.append(f"\n{title}:\n{architecture[key]}")
        return "\n".join(lines)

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


def spent(db: Database, registry: Any, workflow_id: str) -> dict[str, Any]:
    """What a piece of work has cost so far and how long it has taken. Input that a provider read from its cache or
    wrote to it is counted at its own price."""
    models = {m.model_ref: m for m in registry.all_models()}
    with db.session() as s:
        runs = s.execute(
            select(
                AgentRun.model_ref,
                AgentRun.prompt_tokens,
                AgentRun.completion_tokens,
                AgentRun.cache_read_tokens,
                AgentRun.cache_write_tokens,
            ).where(AgentRun.workflow_id == workflow_id)
        ).all()
        started = s.scalar(select(func.min(AgentRun.created_at)).where(AgentRun.workflow_id == workflow_id))
        ended = s.scalar(
            select(func.max(func.coalesce(AgentRun.finished_at, func.now()))).where(AgentRun.workflow_id == workflow_id)
        )
    used = []
    for run in runs:
        model = models.get(run.model_ref)
        own = (model.price_input, model.price_output, model.price_cache_read, model.price_cache_write) if model else ()
        used.append(
            Usage(
                run.model_ref or "",
                model.provider in registry.cloud if model else True,
                run.prompt_tokens,
                run.completion_tokens,
                run.cache_read_tokens,
                run.cache_write_tokens,
                priced(run.model_ref or "", own) if own else None,
            )
        )
    usd, unknown = cost_of(used)
    minutes = (ended - started).total_seconds() / 60 if started and ended else 0.0
    return {
        "usd": round(usd, 4),
        "minutes": round(minutes, 4),
        "tokens": sum(u.prompt + u.completion for u in used),
        "input_tokens": sum(u.prompt for u in used),
        "cached_tokens": sum(u.cache_read for u in used),
        "cache_write_tokens": sum(u.cache_write for u in used),
        "output_tokens": sum(u.completion for u in used),
        "unpriced": unknown,
    }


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
