"""Shared API helpers."""

from typing import Annotated, Any

from fastapi import Depends, Request

from aep.application.container import Container
from aep.database.models import Base


def get_container(request: Request) -> Container:
    return request.app.state.container


ContainerDep = Annotated[Container, Depends(get_container)]


def as_dict(row: Base, *exclude: str) -> dict[str, Any]:
    return {c.key: getattr(row, c.key) for c in row.__table__.columns if c.key not in exclude}
