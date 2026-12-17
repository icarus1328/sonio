"""Inference scheduling: a bounded priority queue in front of a limited number of inference slots."""

import heapq
import itertools
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from aep.domain.errors import OperationCancelled, ResourceError


@dataclass(order=True)
class _Ticket:
    priority: int
    sequence: int
    model: str = field(compare=False)
    local: bool = field(compare=False)
    label: str = field(compare=False)
    since: float = field(compare=False, default_factory=time.monotonic)  # when it was queued, then when it started


class InferenceScheduler:
    """Lower priority numbers go first; equal priorities are first come, first served.

    Several calls can run at once if they use the same model. Different local models wait for each other, because
    loading one can push another out of the memory while it is answering.
    """

    def __init__(self, slots: int = 1, max_queue: int = 64) -> None:
        self._slots = slots
        self._max_queue = max_queue
        self._waiting: list[_Ticket] = []
        self._active: list[_Ticket] = []
        self._changed = threading.Condition()
        self._sequence = itertools.count()

    @contextmanager
    def slot(
        self, model: str, label: str, priority: int, cancelled: Callable[[], bool], local: bool = True
    ) -> Iterator[None]:
        ticket = _Ticket(priority, next(self._sequence), model, local, label)
        with self._changed:
            if len(self._waiting) >= self._max_queue:
                raise ResourceError("The inference queue is full. Try again when current work has finished.")
            heapq.heappush(self._waiting, ticket)
            try:
                while not (self._waiting[0] is ticket and self._fits(ticket)):
                    if cancelled():
                        raise OperationCancelled("Cancelled while waiting for the model.")
                    self._changed.wait(0.25)
            except BaseException:
                self._waiting.remove(ticket)
                heapq.heapify(self._waiting)
                self._changed.notify_all()
                raise
            heapq.heappop(self._waiting)
            ticket.since = time.monotonic()
            self._active.append(ticket)
            self._changed.notify_all()
        try:
            yield
        finally:
            with self._changed:
                self._active.remove(ticket)
                self._changed.notify_all()

    def _fits(self, ticket: _Ticket) -> bool:
        others = {t.model for t in self._active if t.local and ticket.local}
        return len(self._active) < self._slots and others <= {ticket.model}

    def status(self) -> dict[str, object]:
        now = time.monotonic()

        def view(t: _Ticket) -> dict[str, object]:
            return {"model": t.model, "label": t.label, "seconds": round(now - t.since, 1)}

        with self._changed:
            return {
                "slots": self._slots,
                "active": [view(t) for t in self._active],
                "waiting": [view(t) for t in sorted(self._waiting)],
            }
