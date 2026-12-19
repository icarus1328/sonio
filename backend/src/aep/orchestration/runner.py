"""Running workflows durably: worker threads, developer control, and recovery after a restart."""

import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from aep.config import Settings
from aep.database.models import AcceptanceCriterion, AgentRun, Approval, Project, Stage, Workflow, utcnow
from aep.database.session import Database
from aep.domain.errors import (
    AepError,
    ApprovalRequired,
    ConflictError,
    InvalidInputError,
    NotFoundError,
    OperationCancelled,
    WaitsForDeveloper,
)
from aep.domain.states import ACTIVE_WORKFLOW, Verdict, WorkflowStatus, check_workflow_transition
from aep.git_integration.repository import GitRepository
from aep.observability.events import EventLog, Scope
from aep.orchestration.graph import STAGES, Node, build_graph
from aep.orchestration.services import PlanRejected, Services, State
from aep.orchestration.stages import split_into_stages, title_of

log = logging.getLogger(__name__)
W = WorkflowStatus
_INSTANCE_LOCK = 0x4145_5001  # arbitrary constant naming the PostgreSQL advisory lock


_PAUSED = "Workflow paused"


class _Paused(Exception):
    pauses = True  # agents go on from where they were


class WorkflowRunner:
    def __init__(
        self, settings: Settings, db: Database, events: EventLog, make_services: Callable[..., Services]
    ) -> None:
        self._settings = settings
        self._db = db
        self._events = events
        self._services = make_services(cancelled_for=self._cancelled_for, may_continue=self._may_continue)
        self._stops: dict[str, threading.Event] = {}
        self._running: set[str] = set()
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self._shutdown = threading.Event()
        self._pool: ThreadPoolExecutor | None = None
        self._checkpoints: ConnectionPool[Any] | None = None
        self._instance: Any = None
        self._graph: Any = None

    # Lifecycle

    def start(self) -> None:
        from langgraph.checkpoint.postgres import PostgresSaver

        self._instance = self._db.engine.connect()
        locked = self._instance.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": _INSTANCE_LOCK}).scalar_one()
        self._instance.commit()
        if not locked:
            self._instance.close()
            raise ConflictError("Another backend is already running on this database. Stop it first.")
        kwargs = {"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row}
        self._checkpoints = ConnectionPool(self._db.psycopg_url, min_size=1, max_size=8, kwargs=kwargs, open=True)
        saver = PostgresSaver(self._checkpoints)
        saver.setup()
        self._graph = build_graph(self._services, saver, self._wrap)
        self._pool = ThreadPoolExecutor(self._settings.max_active_workflows, thread_name_prefix="workflow")
        self._recover()

    def stop(self) -> None:
        """Interrupt running work. It continues from its last checkpoint at the next start."""
        self._shutdown.set()
        if self._pool:
            self._pool.shutdown(wait=True, cancel_futures=True)
        if self._checkpoints:
            self._checkpoints.close()
        if self._instance is not None:
            self._instance.close()

    def _recover(self) -> None:
        self._services.broker.recover()
        with self._db.session() as s:
            # Nothing can be running yet: the advisory lock guarantees this is the only instance.
            s.execute(
                update(AgentRun)
                .where(AgentRun.status == "RUNNING")
                .values(status="INTERRUPTED", finished_at=utcnow(), error="The backend stopped.")
            )
            stuck = s.scalars(select(Workflow).where(Workflow.status.in_([W.RUNNING, W.QUEUED])))
            for workflow in stuck:
                self._set_status(s, workflow, W.INTERRUPTED, "Interrupted by a backend restart")
            interrupted = list(s.scalars(select(Workflow.id).where(Workflow.status == W.INTERRUPTED)))
        if self._settings.auto_resume:
            for workflow_id in interrupted:
                self._enqueue(workflow_id, "Resumed after a restart")

    # Developer control

    def create(self, project_id: str, request: str) -> Workflow:
        request = request.strip()
        if len(request) < 10:
            raise InvalidInputError("Describe what should be built or changed in at least a sentence.")
        self._services.agents.gateway.registry.for_role("default")  # fails early if no model is usable
        try:
            with self._db.session() as s:
                project = s.get(Project, project_id)
                if project is None or project.archived_at:
                    raise NotFoundError("This project does not exist.")
                # A requirement with several user stories is built one story after the other, see stages.py.
                plans = split_into_stages(request) if project.settings.get("stages", True) else []
                stages = [
                    Stage(
                        project_id=project_id,
                        number=number,
                        title=plan.title,
                        description=plan.description,
                        request=plan.request(number, len(plans), title_of(request)),
                        criteria=plan.criteria,
                        notes=plan.notes,
                        document=request,
                    )
                    for number, plan in enumerate(plans, 1)
                ]
                if stages:
                    s.execute(delete(Stage).where(Stage.project_id == project_id))  # of an earlier requirement
                    s.add_all(stages)
                    request = stages[0].request
                workflow = Workflow(project_id=project_id, request=request, toolchain=project.toolchain)
                s.add(workflow)
                s.flush()
                scope = Scope(project_id=project_id, workflow_id=workflow.id)
                self._events.emit("workflow.created", "Workflow created", scope, session=s)
                if stages:
                    stages[0].workflow_id = workflow.id
                    message = f"The application is built in {len(stages)} stages, one for each user story"
                    self._events.emit("build.staged", message, scope, session=s, stages=[x.title for x in stages])
        except IntegrityError as exc:
            raise ConflictError("This project already has an active workflow. Finish or cancel it first.") from exc
        self._submit(workflow.id)
        return workflow

    def pause(self, workflow_id: str) -> None:
        with self._db.session() as s:
            workflow = self._get(s, workflow_id)
            if workflow.status not in (W.RUNNING, W.QUEUED):
                raise ConflictError(f"A workflow that is {workflow.status.lower()} cannot be paused.")
            workflow.control_request = "pause"
            message = "Pause requested. The current step finishes first."
            self._events.emit("workflow.pausing", message, self._scope(workflow), session=s)

    def resume(self, workflow_id: str) -> None:
        self._enqueue(workflow_id, "Resumed by the developer")

    def cancel(self, workflow_id: str) -> None:
        with self._db.session() as s:
            workflow = self._get(s, workflow_id, lock=True)
            if workflow.status not in ACTIVE_WORKFLOW:
                raise ConflictError(f"This workflow is already {workflow.status.lower()}.")
            workflow.control_request = "cancel"
            with self._lock:
                active = workflow_id in self._running
                if active:
                    self._stops[workflow_id].set()
            if not active:
                self._cancelled(s, workflow)

    def decide(self, approval_id: str, approved: bool, comment: str | None) -> Approval:
        with self._db.session() as s:
            approval = s.get(Approval, approval_id, with_for_update=True)
            if approval is None:
                raise NotFoundError("This approval request does not exist.")
            if approval.status != "pending":
                raise ConflictError(f"This request was already {approval.status}.")
            approval.status = "approved" if approved else "rejected"
            approval.comment, approval.decided_at = comment, utcnow()
            scope = Scope(project_id=approval.project_id, workflow_id=approval.workflow_id)
            self._events.emit("approval.decided", f"{approval.status.title()}: {approval.title}", scope, session=s)
            waiting = self._get(s, approval.workflow_id).status == W.AWAITING_APPROVAL
        if waiting:
            self._enqueue(approval.workflow_id, "Continuing after the decision")
        return approval

    def accept(self, workflow_id: str) -> str:
        """Merge the workflow's branch into the project's base branch, on the developer's instruction."""
        with self._db.session() as s:
            workflow = self._get(s, workflow_id, lock=True)
            if workflow.status != W.COMPLETED or not workflow.branch:
                raise ConflictError("Only a completed workflow can be accepted.")
            if workflow.merged_commit:
                raise ConflictError("This workflow was already accepted.")
            project = s.get_one(Project, workflow.project_id)
            active = select(Workflow.id).where(Workflow.project_id == project.id, Workflow.status.in_(ACTIVE_WORKFLOW))
            if s.scalar(active.limit(1)):
                raise ConflictError("Another workflow is using this workspace. Wait for it or cancel it.")
            repo = GitRepository(self._services.projects.workspace(project))
            message = f"Accept workflow {workflow.id[:8]} ({workflow.verdict})"
            merged = workflow.merged_commit = repo.merge(workflow.branch, project.base_branch, message)
            text_ = f"Merged into {project.base_branch}"
            self._events.emit("workflow.accepted", text_, self._scope(workflow), session=s)
            staged = s.scalar(select(Stage.id).where(Stage.workflow_id == workflow_id)) is not None
            project_id = project.id
        if staged:
            try:
                self.continue_build(project_id)
            except AepError as exc:  # the merge itself is done
                self._events.emit("build.waiting", exc.message, Scope(project_id=project_id), level="warning")
        return merged

    def continue_build(self, project_id: str, again: bool = False) -> Workflow | None:
        """Start the next stage of an application: the first that is not built, or whose work failed or was stopped.

        `again` builds a stage anew that is finished but was not merged, because not everything was confirmed. Its
        earlier work stays on its own branch.
        """
        try:
            with self._db.session() as s:
                project = s.get(Project, project_id)
                if project is None or project.archived_at:
                    raise NotFoundError("This project does not exist.")
                stages = list(s.scalars(select(Stage).where(Stage.project_id == project_id).order_by(Stage.number)))
                if not stages:
                    raise ConflictError("This project is not built in stages.")
                for stage in stages:
                    last = s.get(Workflow, stage.workflow_id) if stage.workflow_id else None
                    if last is None or last.status in (W.FAILED, W.CANCELLED):
                        break
                    if again and last.status == W.COMPLETED and not last.merged_commit:
                        break
                    if last.status != W.COMPLETED:
                        raise ConflictError(f"Stage {stage.number} is still being built.")
                    if not last.merged_commit:
                        raise ConflictError(
                            f"Stage {stage.number} is finished but not merged. Look at it and merge it, or cancel it."
                        )
                else:
                    self._events.emit("build.finished", "All stages are built", Scope(project_id=project_id), session=s)
                    return None
                workflow = Workflow(project_id=project_id, request=stage.request, toolchain=project.toolchain)
                s.add(workflow)
                s.flush()
                stage.workflow_id = workflow.id
                scope = Scope(project_id=project_id, workflow_id=workflow.id)
                message = f"Stage {stage.number} of {len(stages)}: {stage.title}"
                self._events.emit("workflow.created", message, scope, session=s)
        except IntegrityError as exc:
            raise ConflictError("This project already has an active workflow. Finish or cancel it first.") from exc
        self._submit(workflow.id)
        return workflow

    def _after_stage(self, workflow_id: str) -> None:
        """Merge a stage in which everything was confirmed, and go on with the next one. Any other stage waits for
        the developer, who is told what was not confirmed: whether such work is good enough is not for Sonio to say."""
        with self._db.session() as s:
            workflow = self._get(s, workflow_id)
            stage = s.scalar(select(Stage).where(Stage.workflow_id == workflow_id))
            if stage is None or workflow.status != W.COMPLETED or workflow.merged_commit:
                return
            scope, verdict, number = self._scope(workflow), workflow.verdict, stage.number
            criteria = select(AcceptanceCriterion).where(AcceptanceCriterion.workflow_id == workflow_id)
            unconfirmed = [
                {"number": c.number, "statement": c.statement, "evidence": c.evidence}
                for c in s.scalars(criteria.order_by(AcceptanceCriterion.number))
                if c.status != Verdict.VERIFIED
            ]
        if verdict != Verdict.VERIFIED:
            listed = "".join(f"\nAC {c['number']}: {c['statement']}" for c in unconfirmed)
            message = (
                f"Stage {number} ended as {str(verdict).replace('_', ' ').lower()} and was not merged. Your decision: "
                f"merge it as it is, or build the stage again. Not confirmed:{listed or ' see the report.'}"
            )
            self._events.emit("build.waiting", message, scope, level="warning", unconfirmed=unconfirmed)
            return
        try:
            self.accept(workflow_id)
        except AepError as exc:
            self._events.emit(
                "build.waiting", f"Stage {number} could not be merged: {exc.message}", scope, level="warning"
            )

    # Execution

    def _cancelled_for(self, workflow_id: str) -> Callable[[], bool]:
        stop = self._stops.setdefault(workflow_id, threading.Event())
        return lambda: stop.is_set() or self._shutdown.is_set()

    def _enqueue(self, workflow_id: str, message: str) -> None:
        try:
            with self._db.session() as s:
                workflow = self._get(s, workflow_id, lock=True)
                self._set_status(s, workflow, W.QUEUED, message)
                workflow.control_request, workflow.error, workflow.finished_at = None, None, None
        except IntegrityError as exc:
            raise ConflictError("This project already has another active workflow.") from exc
        self._submit(workflow_id)

    def _submit(self, workflow_id: str) -> None:
        if self._pool is None:
            raise ConflictError("The workflow engine is not running.")
        self._pool.submit(self._run, workflow_id)

    def _may_continue(self, workflow_id: str) -> None:
        if self._cancelled_for(workflow_id)():
            raise OperationCancelled("Stopped.")
        with self._db.session() as s:
            if self._get(s, workflow_id).control_request == "pause":
                raise _Paused

    def _wrap(self, name: str, node: Node) -> Node:
        def run(state: State) -> State:
            workflow_id = state["workflow_id"]
            self._may_continue(workflow_id)
            with self._db.session() as s:
                workflow = self._get(s, workflow_id)
                if workflow.stage != name:
                    workflow.stage = name
                    self._events.emit("workflow.stage", STAGES[name], self._scope(workflow), session=s, stage=name)
            return node(state)

        run.__name__ = name
        return run

    def _run(self, workflow_id: str) -> None:
        with self._idle:
            # A resume can arrive while the previous run is still winding down.
            self._idle.wait_for(lambda: workflow_id not in self._running, timeout=30)
            if workflow_id in self._running or self._shutdown.is_set():
                return
            self._running.add(workflow_id)
            self._stops[workflow_id] = threading.Event()
        try:
            with self._db.session() as s:
                workflow = self._get(s, workflow_id, lock=True)
                if workflow.status != W.QUEUED:
                    return  # cancelled while it was waiting
                self._set_status(s, workflow, W.RUNNING, "Workflow running")
                workflow.started_at = workflow.started_at or utcnow()
            status, message = self._execute(workflow_id)
            with self._db.session() as s:
                workflow = self._get(s, workflow_id, lock=True)
                if status is W.CANCELLED:
                    self._cancelled(s, workflow)
                    return
                workflow.control_request = None
                # Also why it waits, when that is not the developer's own pause: a budget, or a model that fails.
                waits = status is W.PAUSED and message != _PAUSED
                workflow.error = message if status is W.FAILED or waits else None
                if status in (W.COMPLETED, W.FAILED):
                    workflow.finished_at = utcnow()
                self._set_status(s, workflow, status, message)
            if status is W.COMPLETED:
                self._after_stage(workflow_id)
        except Exception:
            log.exception("workflow runner failed", extra={"workflow_id": workflow_id})
        finally:
            with self._idle:
                self._running.discard(workflow_id)
                self._stops.pop(workflow_id, None)
                self._idle.notify_all()

    def _execute(self, workflow_id: str) -> tuple[WorkflowStatus, str]:
        config = {"configurable": {"thread_id": workflow_id}, "recursion_limit": 1000}
        started = bool(self._graph.get_state(config).values)
        try:
            # None continues from the last checkpoint, repeating the step that did not finish.
            self._graph.invoke(None if started else {"workflow_id": workflow_id}, config)
            return W.COMPLETED, "Workflow completed"
        except _Paused:
            return W.PAUSED, _PAUSED
        except WaitsForDeveloper as exc:  # a budget is used up, or a model keeps failing
            return W.PAUSED, exc.message
        except ApprovalRequired as exc:
            return W.AWAITING_APPROVAL, f"Waiting for approval: {exc}"
        except PlanRejected:
            return W.CANCELLED, "The plan was rejected"
        except OperationCancelled:
            if self._shutdown.is_set() and not self._stops[workflow_id].is_set():
                return W.INTERRUPTED, "Interrupted by shutdown"
            return W.CANCELLED, "Workflow cancelled"
        except AepError as exc:
            log.warning("workflow failed", extra={"workflow_id": workflow_id, "error": exc.message})
            return W.FAILED, exc.message
        except Exception as exc:
            log.exception("workflow crashed", extra={"workflow_id": workflow_id})
            return W.FAILED, f"Internal error: {type(exc).__name__}: {exc}"

    # Helpers

    @staticmethod
    def _get(session: Session, workflow_id: str, *, lock: bool = False) -> Workflow:
        workflow = session.get(Workflow, workflow_id, with_for_update=lock or None)
        if workflow is None:
            raise NotFoundError("This workflow does not exist.")
        return workflow

    @staticmethod
    def _scope(workflow: Workflow) -> Scope:
        return Scope(project_id=workflow.project_id, workflow_id=workflow.id)

    def _set_status(self, s: Session, workflow: Workflow, status: WorkflowStatus, message: str) -> None:
        check_workflow_transition(WorkflowStatus(workflow.status), status)
        workflow.status = status
        level = "error" if status is W.FAILED else "info"
        self._events.emit(
            "workflow.status", message[:500], self._scope(workflow), level=level, session=s, status=str(status)
        )

    def _cancelled(self, s: Session, workflow: Workflow) -> None:
        self._services.tasks.cancel_open(s, workflow.id)
        pending = (Approval.workflow_id == workflow.id) & (Approval.status == "pending")
        s.execute(update(Approval).where(pending).values(status="rejected", comment="Workflow cancelled"))
        workflow.finished_at, workflow.control_request = utcnow(), None
        self._set_status(s, workflow, W.CANCELLED, "Workflow cancelled")
