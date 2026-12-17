"""The only code that changes task states."""

from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.orm import Session

from aep.database.models import Evidence, Task, TaskDependency, TaskTransition
from aep.domain.errors import ConflictError
from aep.domain.states import TaskState, check_task_transition
from aep.observability.events import EventLog, Scope

S = TaskState


class TaskService:
    def __init__(self, events: EventLog) -> None:
        self._events = events

    def transition(
        self, session: Session, task: Task, target: TaskState, actor: str, reason: str = "", evidence: str | None = None
    ) -> None:
        current = TaskState(task.state)
        check_task_transition(current, target)
        if target is S.COMPLETED:
            record = session.get(Evidence, evidence) if evidence else None
            if record is None or record.task_id != task.id or not record.passed:
                raise ConflictError("A task can only be completed with its own passing evidence.")
            task.evidence_id = record.id
        task.state = target
        session.add(TaskTransition(task_id=task.id, from_state=current, to_state=target, actor=actor, reason=reason))
        scope = Scope(workflow_id=task.workflow_id, task_id=task.id)
        data = {"from": str(current), "to": str(target), "reason": reason[:500]}
        message = f"Task {task.number} {target.lower().replace('_', ' ')}: {task.title}"
        level = "warning" if target in (S.FAILED, S.BLOCKED) else "info"
        self._events.emit("task.state", message, scope, level=level, session=session, **data)

    def begin_work(self, session: Session, task: Task, actor: str) -> None:
        """Bring a task to IN_PROGRESS, including one that a crash left part-way through."""
        if task.state in (S.IN_PROGRESS, S.REVIEW_REQUIRED):
            self.transition(session, task, S.FAILED, "recovery", "The previous attempt was interrupted.")
        if task.state == S.FAILED:
            self.transition(session, task, S.RETRYING, actor)
        if task.state == S.READY:
            self.transition(session, task, S.ASSIGNED, actor, f"Assigned to {task.role}")
        self.transition(session, task, S.IN_PROGRESS, actor)

    def next_ready(self, session: Session, workflow_id: str) -> Task | None:
        """The first task that can start."""
        return next(iter(self.ready(session, workflow_id)), None)

    def begun(self, session: Session, workflow_id: str, attempts: int) -> list[Task]:
        """Tasks that somebody works on or has to continue, when several run at the same time."""
        tasks = session.scalars(select(Task).where(Task.workflow_id == workflow_id).order_by(Task.number))
        return [
            t
            for t in tasks
            if t.state in (S.ASSIGNED, S.IN_PROGRESS, S.REVIEW_REQUIRED, S.RETRYING)
            or (t.state == S.FAILED and t.attempts < attempts)
        ]

    def ready(self, session: Session, workflow_id: str, begun: Collection[str] = ()) -> list[Task]:
        """Update readiness from dependencies, then return every task that can start.

        Nothing is decided about tasks that depend on one of `begun`. Such a task can have failed and still be repaired.
        """
        tasks = list(session.scalars(select(Task).where(Task.workflow_id == workflow_id).order_by(Task.number)))
        by_id = {t.id: t for t in tasks}
        dependencies: dict[str, list[Task]] = {t.id: [] for t in tasks}
        for link in session.scalars(select(TaskDependency).where(TaskDependency.task_id.in_(by_id))):
            dependencies[link.task_id].append(by_id[link.depends_on_id])
        for task in tasks:  # numbered in dependency order, so one pass is enough
            if task.state != S.PLANNED or any(d.id in begun for d in dependencies[task.id]):
                continue
            states = {d.state for d in dependencies[task.id]}
            # Acceptance tests still run when some tasks failed: they show which criteria hold regardless.
            must_complete = task.kind != "acceptance_tests"
            if must_complete and states & {S.FAILED, S.BLOCKED, S.CANCELLED}:
                self.transition(session, task, S.BLOCKED, "orchestrator", "A task it depends on failed.")
            elif states <= {S.COMPLETED} or (
                not must_complete and states <= {S.COMPLETED, S.FAILED, S.BLOCKED} and S.COMPLETED in states
            ):
                self.transition(session, task, S.READY, "orchestrator", "Dependencies are settled.")
        return [t for t in tasks if t.state == S.READY]

    def cancel_open(self, session: Session, workflow_id: str) -> None:
        for task in session.scalars(select(Task).where(Task.workflow_id == workflow_id)):
            if task.state not in (S.COMPLETED, S.CANCELLED):
                self.transition(session, task, S.CANCELLED, "developer", "The workflow was cancelled.")
