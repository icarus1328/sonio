"""Task and workflow lifecycles. This is the only definition of which transitions are legal."""

from enum import StrEnum

from aep.domain.errors import InvalidTransitionError


class TaskState(StrEnum):
    CREATED = "CREATED"
    PLANNED = "PLANNED"
    READY = "READY"
    ASSIGNED = "ASSIGNED"
    IN_PROGRESS = "IN_PROGRESS"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    BLOCKED = "BLOCKED"
    FAILED = "FAILED"
    RETRYING = "RETRYING"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


_T = TaskState
TASK_TRANSITIONS: dict[TaskState, frozenset[TaskState]] = {
    _T.CREATED: frozenset({_T.PLANNED, _T.CANCELLED}),
    _T.PLANNED: frozenset({_T.READY, _T.BLOCKED, _T.CANCELLED}),
    _T.READY: frozenset({_T.ASSIGNED, _T.BLOCKED, _T.CANCELLED}),
    _T.ASSIGNED: frozenset({_T.IN_PROGRESS, _T.READY, _T.CANCELLED}),
    # An agent can only ever reach REVIEW_REQUIRED. COMPLETED is reserved for verification.
    _T.IN_PROGRESS: frozenset({_T.REVIEW_REQUIRED, _T.BLOCKED, _T.FAILED, _T.CANCELLED}),
    _T.REVIEW_REQUIRED: frozenset({_T.COMPLETED, _T.FAILED, _T.CANCELLED}),
    _T.BLOCKED: frozenset({_T.READY, _T.FAILED, _T.CANCELLED}),
    _T.FAILED: frozenset({_T.RETRYING, _T.CANCELLED}),
    _T.RETRYING: frozenset({_T.IN_PROGRESS, _T.FAILED, _T.CANCELLED}),
    _T.COMPLETED: frozenset(),
    _T.CANCELLED: frozenset(),
}


class WorkflowStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    INTERRUPTED = "INTERRUPTED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


_W = WorkflowStatus
_LEAVE_RUNNING = {_W.PAUSED, _W.AWAITING_APPROVAL, _W.INTERRUPTED, _W.COMPLETED, _W.FAILED, _W.CANCELLED}
WORKFLOW_TRANSITIONS: dict[WorkflowStatus, frozenset[WorkflowStatus]] = {
    _W.QUEUED: frozenset({_W.RUNNING, _W.CANCELLED, _W.INTERRUPTED, _W.PAUSED}),
    _W.RUNNING: frozenset(_LEAVE_RUNNING),
    _W.PAUSED: frozenset({_W.QUEUED, _W.CANCELLED}),
    _W.AWAITING_APPROVAL: frozenset({_W.QUEUED, _W.CANCELLED}),
    _W.INTERRUPTED: frozenset({_W.QUEUED, _W.CANCELLED}),
    _W.FAILED: frozenset({_W.QUEUED}),
    _W.COMPLETED: frozenset(),
    _W.CANCELLED: frozenset(),
}
ACTIVE_WORKFLOW = {_W.QUEUED, _W.RUNNING, _W.PAUSED, _W.AWAITING_APPROVAL, _W.INTERRUPTED}


class Verdict(StrEnum):
    VERIFIED = "VERIFIED"
    PARTIALLY_VERIFIED = "PARTIALLY_VERIFIED"
    NOT_VERIFIED = "NOT_VERIFIED"
    BLOCKED = "BLOCKED"
    FAILED = "FAILED"


def check_task_transition(current: TaskState, target: TaskState) -> None:
    if target not in TASK_TRANSITIONS[current]:
        raise InvalidTransitionError(f"A task cannot move from {current} to {target}.")


def check_workflow_transition(current: WorkflowStatus, target: WorkflowStatus) -> None:
    if target not in WORKFLOW_TRANSITIONS[current]:
        raise InvalidTransitionError(f"A workflow cannot move from {current} to {target}.")
