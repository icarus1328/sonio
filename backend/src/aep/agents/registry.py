"""Versioned agent definitions."""

import re
from typing import Any

from sqlalchemy import select

from aep.agents.roles import BUILDERS, ROLES
from aep.database.models import AgentDefinition, RoleModel, new_id
from aep.database.session import Database
from aep.domain.errors import InvalidInputError, NotFoundError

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
            shipped = {template.role for template in ROLES}
            for gone in [d for d in active.values() if not d.base_role and d.role not in shipped]:
                gone.active = False  # a role of an earlier version. Its runs keep their record
            s.flush()
            for own in [d for d in active.values() if d.base_role]:  # copies follow the role that they come from
                base = s.scalar(
                    select(AgentDefinition).where(AgentDefinition.role == own.base_role, AgentDefinition.active)
                )
                wanted = _copied(base, own.title, own.extra) if base else {}
                if any(getattr(own, k) != v for k, v in wanted.items()):
                    self._replace(s, own, wanted)

    def definitions(self) -> list[AgentDefinition]:
        with self._db.session() as s:
            found = list(s.scalars(select(AgentDefinition).where(AgentDefinition.active)))
        order = {template.role: n for n, template in enumerate(ROLES)}  # the order in which they work
        return sorted(found, key=lambda d: (order.get(d.base_role or d.role, len(order)), bool(d.base_role), d.title))

    def get(self, role: str) -> AgentDefinition:
        with self._db.session() as s:
            found = s.scalar(select(AgentDefinition).where(AgentDefinition.role == role, AgentDefinition.active))
        if found is None:
            raise NotFoundError(f"There is no agent role '{role}'.")
        return found

    # Agents that the developer made

    @staticmethod
    def _replace(s: Any, old: AgentDefinition, values: dict[str, Any]) -> AgentDefinition:
        old.active = False
        new = AgentDefinition(role=old.role, version=old.version + 1, base_role=old.base_role, **values)
        s.add(new)
        return new

    def make(self, base_role: str, name: str, extra: str) -> AgentDefinition:
        """A copy of a shipped role with a name of its own, and something that only this agent is told."""
        if base_role not in BUILDERS:
            raise InvalidInputError("Only agents that the lead can give tasks to can be copied.")
        base = self.get(base_role)
        with self._db.session() as s:
            title = self._title(s, base, name)
            made = AgentDefinition(
                role=f"own_{new_id()[:12]}", version=1, base_role=base_role, **_copied(base, title, extra)
            )
            s.add(made)
            return made

    def change(self, role: str, name: str, extra: str) -> AgentDefinition:
        own = self._own(role)
        base = self.get(str(own.base_role))
        with self._db.session() as s:
            current = s.get_one(AgentDefinition, own.id)
            return self._replace(s, current, _copied(base, self._title(s, base, name, role), extra))

    def remove(self, role: str) -> None:
        """Its earlier runs keep their definition. Tasks that were given to it go back to its role."""
        own = self._own(role)
        with self._db.session() as s:
            s.get_one(AgentDefinition, own.id).active = False
            if chosen := s.get(RoleModel, role):
                s.delete(chosen)

    def _own(self, role: str) -> AgentDefinition:
        found = self.get(role)
        if not found.base_role:
            raise InvalidInputError("This agent belongs to Sonio and cannot be changed. Make a copy of it.")
        return found

    @staticmethod
    def _title(s: Any, base: AgentDefinition, name: str, role: str = "") -> str:
        name = re.sub(r"\s+", " ", name).strip()
        if not name:
            raise InvalidInputError("The agent needs a name.")
        job = base.title.partition("(")[2].rstrip(")")
        title = f"{name} ({job})"
        others = select(AgentDefinition.id).where(
            AgentDefinition.title == title, AgentDefinition.active, AgentDefinition.role != role
        )
        if s.scalar(others.limit(1)):
            raise InvalidInputError(f"There is already an agent called {title}.")
        return title


def _with_extra(base: AgentDefinition, extra: str | None) -> str:
    if not extra:
        return base.instructions
    return f"{base.instructions}\nThe developer wants this from you in particular:\n{extra}\n"


def _copied(base: AgentDefinition, title: str, extra: str | None) -> dict[str, Any]:
    extra = (extra or "").strip()
    return {
        "title": title,
        "description": f"Your copy of {base.title}.",
        "instructions": _with_extra(base, extra),
        "tools": base.tools,
        "write_globs": base.write_globs,
        "extra": extra,
    }
