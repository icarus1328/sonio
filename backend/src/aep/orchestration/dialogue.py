"""What the developer tells the agents while they work.

Whoever is at work reads it before the next step, and whoever starts later finds it in the specification. For parts that
were finished already, an engineer makes the change before the review.
"""

from aep.database.models import Instruction, Task, Workflow
from aep.database.session import Database
from aep.domain.errors import ConflictError, InvalidInputError, NotFoundError
from aep.domain.states import ACTIVE_WORKFLOW
from aep.observability.events import EventLog, Scope

_TOO_LATE = ("final_verify", "report")
_ATTEMPTS = 2
_PURPOSE = "Do what you said meanwhile"


def tell(db: Database, events: EventLog, workflow_id: str, text: str, task_id: str | None) -> Instruction:
    """Pass something on to the agents. It is kept, so that it also counts for those who start later."""
    text = text.strip()
    if not text:
        raise InvalidInputError("Write what the agents should know.")
    with db.session() as s:
        workflow = s.get(Workflow, workflow_id, with_for_update=True)  # so that it cannot end at the same moment
        if workflow is None:
            raise NotFoundError("This workflow does not exist.")
        if workflow.status not in ACTIVE_WORKFLOW or workflow.stage in _TOO_LATE:
            raise ConflictError("The agents have finished. Start more work in this project instead.")
        if task_id:
            task = s.get(Task, task_id)
            if task is None or task.workflow_id != workflow_id:
                raise NotFoundError("This task does not exist.")
        row = Instruction(workflow_id=workflow_id, task_id=task_id, text=text)
        s.add(row)
        s.flush()
        scope = Scope(project_id=workflow.project_id, workflow_id=workflow_id, task_id=task_id)
        events.emit("developer.said", f"You: {text}"[:500], scope, session=s)
        return row
