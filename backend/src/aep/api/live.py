"""Using the programs of a project: start, output, input, stop."""

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from aep.api.common import ContainerDep

router = APIRouter(prefix="/projects/{project_id}/run", tags=["run"])


class RunIn(BaseModel):
    program: str = Field(max_length=500)  # the title of one of the programs
    arguments: str = Field("", max_length=2000)


class StopIn(BaseModel):
    program: str | None = Field(None, max_length=500)  # or all of them


class InputIn(BaseModel):
    program: str = Field(max_length=500)
    text: str = Field(max_length=2000)


@router.get("/programs")
def programs(project_id: str, c: ContainerDep) -> list[dict[str, Any]]:
    found = c.live.programs(project_id)
    together = c.live.together(found)
    return [{"title": p.title, "web": p.web, "first": p.title in together} for p in found]


@router.post("", status_code=204)
def start(project_id: str, body: RunIn, c: ContainerDep) -> None:
    c.live.start(project_id, body.program, body.arguments)


@router.get("")
def state(project_id: str, c: ContainerDep, program: str = "", since: int = 0) -> dict[str, Any]:
    return c.live.state(project_id, program, max(0, since))


@router.post("/input", status_code=204)
def send(project_id: str, body: InputIn, c: ContainerDep) -> None:
    c.live.send(project_id, body.program, body.text)


@router.post("/stop", status_code=204)
def stop(project_id: str, body: StopIn, c: ContainerDep) -> None:
    c.live.end(project_id, body.program)


@router.delete("", status_code=204)
def close(project_id: str, c: ContainerDep) -> None:
    c.live.close(project_id)
