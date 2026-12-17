"""Connecting a GitHub account."""

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from aep.api.common import ContainerDep

router = APIRouter(prefix="/github", tags=["github"])


class AccountIn(BaseModel):
    account: str = Field(min_length=1, max_length=100)


@router.get("")
def status(c: ContainerDep) -> dict[str, Any]:
    return c.github.status()


@router.put("")
def choose(body: AccountIn, c: ContainerDep) -> dict[str, Any]:
    c.github.choose(body.account)
    return c.github.status()


@router.delete("", status_code=204)
def disconnect(c: ContainerDep) -> None:
    c.github.disconnect()


@router.post("/sign-in", status_code=202)
def sign_in(c: ContainerDep) -> dict[str, Any]:
    c.github.sign_in()
    return c.github.status()


@router.delete("/sign-in", status_code=204)
def cancel_sign_in(c: ContainerDep) -> None:
    c.github.cancel()


@router.get("/repositories")
def repositories(c: ContainerDep) -> list[dict[str, Any]]:
    return c.github.repositories()
