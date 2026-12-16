"""Versioned agent definitions."""

from sqlalchemy import select

from aep.agents.roles import ROLES
from aep.database.models import AgentDefinition
from aep.database.session import Database
from aep.domain.errors import NotFoundError

_FIELDS = ("title", "description", "instructions", "tools", "write_globs")


class AgentRegistry:
    def __init__(self, db: Database) -> None:
        self._db = db

    def sync_builtin(self) -> None:
        """Store shipped roles. A changed role becomes a new version, so old runs stay reproducible."""
        with self._db.session() as s:
            active = {d.role: d for d in s.scalars(select(AgentDefinition).where(AgentDefinition.active))}
            for template in ROLES:
                current = active.get(template.role)
                if current and all(getattr(current, f) == getattr(template, f) for f in _FIELDS):
                    continue
                if current:
                    current.active = False
                values = {f: getattr(template, f) for f in _FIELDS}
                s.add(AgentDefinition(role=template.role, version=(current.version if current else 0) + 1, **values))

    def definitions(self) -> list[AgentDefinition]:
        with self._db.session() as s:
            found = list(s.scalars(select(AgentDefinition).where(AgentDefinition.active)))
        order = {template.role: n for n, template in enumerate(ROLES)}  # the order in which they work
        return sorted(found, key=lambda d: (order.get(d.role, len(order)), d.title))

    def get(self, role: str) -> AgentDefinition:
        with self._db.session() as s:
            found = s.scalar(select(AgentDefinition).where(AgentDefinition.role == role, AgentDefinition.active))
        if found is None:
            raise NotFoundError(f"There is no agent role '{role}'.")
        return found
