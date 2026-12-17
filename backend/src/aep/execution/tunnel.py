"""Makes servers that run in the container of a project available to the browser of the developer.

The platform listens on this computer and passes connections to a relay in the container. What comes back from there is
untrusted: it can only be an answer to a connection that the browser made.

Pages often contain the fixed address of their own server, such as http://localhost:3001. So the platform uses the same
port if it can: programs usually listen on 127.0.0.1, which leaves ::1, the other address of localhost.
"""

import contextlib
import logging
import socket
import threading
from collections.abc import Callable
from typing import BinaryIO, cast

from aep.execution.isolation import Attached
from aep.execution.relay import Connections

log = logging.getLogger(__name__)


class _Answers:
    """The output of the relay."""

    def __init__(self, connections: Connections) -> None:
        self._connections = connections

    def write(self, data: bytes) -> int:
        self._connections.receive(data)
        return len(data)

    def flush(self) -> None:
        pass


class Tunnel:
    """`run` starts the relay and returns when it ended: see ExecutionBroker.relay."""

    def __init__(
        self, run: Callable[[BinaryIO, Callable[[Attached], None], Callable[[], bool]], None], stopped: threading.Event
    ) -> None:
        self._run = run
        self._stopped = stopped
        self._over = False
        self._relay: Attached | None = None
        self._ready = threading.Event()
        self._connections = Connections(self._send)
        self._listeners: dict[int, tuple[socket.socket, str]] = {}
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._serve, daemon=True, name="tunnel")
        self._thread.start()

    def _serve(self) -> None:
        try:
            self._run(cast(BinaryIO, _Answers(self._connections)), self._attach, self._stopped.is_set)
        except Exception:
            log.exception("the relay to a running program failed")
        finally:
            with self._lock:
                self._over = True
                listeners, self._listeners = list(self._listeners.values()), {}
            for listener, _ in listeners:
                listener.close()
            self._connections.close()

    def _attach(self, relay: Attached) -> None:
        self._relay = relay
        self._ready.set()

    def _send(self, data: bytes) -> None:
        if self._relay:
            self._relay.send(data)

    def address(self, host: str, port: int) -> str | None:
        """Where the browser reaches what listens on `host` and `port` in the container."""
        with self._lock:
            if self._over or not self._ready.is_set():
                return None
            if port not in self._listeners:
                inside = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)  # noqa: S104
                outside = "127.0.0.1" if ":" in host else "::1"
                listener, address = _listen(outside, port)
                self._listeners[port] = listener, address
                accept = threading.Thread(target=self._accept, args=(listener, f"{inside} {port}"), daemon=True)
                accept.start()
            return self._listeners[port][1]

    def _accept(self, listener: socket.socket, target: str) -> None:
        with contextlib.suppress(OSError):  # closed
            while True:
                connection, _ = listener.accept()
                self._connections.add(connection, target)

    def join(self, seconds: float) -> None:
        self._thread.join(seconds)


def _listen(host: str, port: int) -> tuple[socket.socket, str]:
    """On the same port of the other address of localhost, or else on any free one."""
    for family, place in (
        (socket.AF_INET6 if ":" in host else socket.AF_INET, (host, port)),
        (socket.AF_INET, ("127.0.0.1", 0)),
    ):
        listener = None
        try:
            listener = socket.socket(family)
            listener.bind(place)
            listener.listen()
        except OSError:
            if listener:
                listener.close()
            continue
        name = "localhost" if family == socket.AF_INET6 else "127.0.0.1"  # it has to answer at the first attempt
        return listener, f"http://{name}:{listener.getsockname()[1]}"
    raise OSError("No port of this computer is free.")
