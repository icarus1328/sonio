"""Recording of activity events, in the caller's transaction when one is given."""

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from aep.database.models import Event
from aep.database.session import Database

log = logging.getLogger("aep.events")


@dataclass(frozen=True)
class Scope:
    """Identifiers attached to everything that happens inside a run."""

    project_id: str | None = None
    workflow_id: str | None = None
    task_id: str | None = None
    agent_run_id: str | None = None


class EventLog:
    def __init__(self, db: Database) -> None:
        self._db = db

    def emit(
        self,
        type_: str,
        message: str,
        scope: Scope | None = None,
        *,
        level: str = "info",
        session: Session | None = None,
        **data: Any,
    ) -> None:
        scope = scope or Scope()
        event = Event(type=type_, message=message, level=level, data=data, **scope.__dict__)
        if session is not None:
            session.add(event)
        else:
            with self._db.session() as own:
                own.add(event)
        log.log(
            logging.ERROR if level == "error" else logging.INFO,
            message,
            extra={"event": type_, **scope.__dict__},
        )
