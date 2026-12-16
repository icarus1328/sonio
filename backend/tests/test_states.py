import pytest

from aep.domain.errors import InvalidTransitionError
from aep.domain.states import (
    TASK_TRANSITIONS,
    WORKFLOW_TRANSITIONS,
    TaskState,
    WorkflowStatus,
    check_task_transition,
    check_workflow_transition,
)


def test_every_state_has_a_transition_rule():
    assert set(TASK_TRANSITIONS) == set(TaskState)
    assert set(WORKFLOW_TRANSITIONS) == set(WorkflowStatus)


def test_completed_is_only_reachable_from_review():
    sources = {s for s, targets in TASK_TRANSITIONS.items() if TaskState.COMPLETED in targets}
    assert sources == {TaskState.REVIEW_REQUIRED}


@pytest.mark.parametrize("state", [TaskState.COMPLETED, TaskState.CANCELLED])
def test_terminal_states_are_terminal(state):
    for target in TaskState:
        with pytest.raises(InvalidTransitionError):
            check_task_transition(state, target)


def test_all_states_are_reachable_from_created():
    seen, frontier = {TaskState.CREATED}, [TaskState.CREATED]
    while frontier:
        new = TASK_TRANSITIONS[frontier.pop()] - seen
        seen |= new
        frontier += new
    assert seen == set(TaskState)


def test_finished_workflow_cannot_restart():
    with pytest.raises(InvalidTransitionError):
        check_workflow_transition(WorkflowStatus.COMPLETED, WorkflowStatus.QUEUED)
