"""The activity stream, as Server-Sent Events. Every item is a stored event, so a client can resume after a gap."""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Header, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from aep.api.common import ContainerDep, as_dict
from aep.application.container import Container
from aep.database.models import Event

router = APIRouter(prefix="/events", tags=["events"])
_OVERLAP = 100  # ids are handed out before commit, so a lower id can become visible after a higher one


def _read(c: Container, after: int, project_id: str | None, limit: int, latest: bool = False) -> list[dict[str, Any]]:
    query = select(Event).where(Event.id > after)
    if project_id:
        query = query.where(Event.project_id == project_id)
    with c.db.session() as s:
        found = list(s.scalars(query.order_by(Event.id.desc() if latest else Event.id).limit(limit)))
    return [as_dict(e) for e in (reversed(found) if latest else found)]


@router.get("")
def recent(c: ContainerDep, project_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    return _read(c, 0, project_id, max(1, min(limit, 500)), latest=True)


@router.get("/stream")
async def stream(
    request: Request, c: ContainerDep, project_id: str | None = None, last_event_id: str | None = Header(None)
) -> StreamingResponse:
    def newest() -> int:
        with c.db.session() as s:
            return s.scalar(select(func.max(Event.id))) or 0

    resumed = last_event_id is not None and last_event_id.isdigit()
    start = int(last_event_id or 0) if resumed else await run_in_threadpool(newest)

    async def generate() -> AsyncIterator[str]:
        position, idle = start, 0
        sent = {e["id"] for e in await run_in_threadpool(_read, c, start - _OVERLAP, project_id, _OVERLAP)}
        sent = {i for i in sent if i <= start}
        yield "retry: 2000\n\n"
        while not await request.is_disconnected():
            batch = await run_in_threadpool(_read, c, position - _OVERLAP, project_id, 2 * _OVERLAP)
            fresh = [e for e in batch if e["id"] not in sent]
            for event in fresh:
                sent.add(event["id"])
                position = max(position, event["id"])
                yield f"id: {position}\ndata: {json.dumps(event, default=str)}\n\n"
            sent = {i for i in sent if i > position - 2 * _OVERLAP}
            idle = 0 if fresh else idle + 1
            if idle and idle % 30 == 0:
                yield ": keep-alive\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(generate(), media_type="text/event-stream", headers={"cache-control": "no-cache"})
