"""The Requirement Generator."""

from typing import Annotated, Any

from fastapi import APIRouter, File, Form, UploadFile

from aep.api.common import ContainerDep, as_dict

router = APIRouter(prefix="/requirements", tags=["requirements"])


@router.get("/chats")
def chats(c: ContainerDep) -> list[dict[str, Any]]:
    return [as_dict(x) for x in c.requirements.chats()]


@router.post("/chats", status_code=201)
def create_chat(c: ContainerDep) -> dict[str, Any]:
    return as_dict(c.requirements.create_chat())


@router.delete("/chats/{chat_id}", status_code=204)
def delete_chat(chat_id: str, c: ContainerDep) -> None:
    c.requirements.delete_chat(chat_id)


@router.get("/chats/{chat_id}/messages")
def messages(chat_id: str, c: ContainerDep) -> list[dict[str, Any]]:
    return [
        {**as_dict(m), "attachments": [as_dict(f, "path", "text", "description") for f in files]}
        for m, files in c.requirements.messages(chat_id)
    ]


@router.post("/chats/{chat_id}/messages", status_code=202)
def send(
    chat_id: str,
    c: ContainerDep,
    text: Annotated[str, Form()] = "",
    files: Annotated[list[UploadFile] | None, File()] = None,
) -> dict[str, Any]:
    """Send a wish with optional PDFs and images. The answer is written in the background."""
    limit = c.settings.upload_max_mb * 2**20 + 1  # one byte more shows that a file is too large
    read = [(f.filename or "attachment", f.file.read(limit)) for f in files or []]
    return as_dict(c.requirements.send(chat_id, text, read))


@router.get("/messages/{message_id}")
def message(message_id: str, c: ContainerDep) -> dict[str, Any]:
    return as_dict(c.requirements.message(message_id))


@router.post("/messages/{message_id}/retry", status_code=202)
def retry(message_id: str, c: ContainerDep) -> dict[str, Any]:
    return as_dict(c.requirements.retry(message_id))


@router.post("/messages/{message_id}/cancel")
def cancel(message_id: str, c: ContainerDep) -> dict[str, Any]:
    c.requirements.cancel(message_id)
    return {"ok": True}
