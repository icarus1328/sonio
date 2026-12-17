"""Carries network connections over a pair of pipes. Uses nothing but Python itself.

Windows does not let a browser connect to a program in a container. A small program in the same container can, so it
runs this file and takes connections from the platform through its input and output, see tunnel.py.

Both sides use `Connections`. A message is a kind, the number of a connection, a length, and data:
open (data is "host port"), data, or closed.
"""

import contextlib
import os
import queue
import socket
import struct
import sys
import threading
from collections.abc import Callable

_HEADER = struct.Struct("!cII")
OPEN, DATA, CLOSED = b"o", b"d", b"c"
_PIECE = 65536
_MAX_WAITING = 1000  # messages for somebody who does not read them


class Connections:
    """`send` writes to the other side. `connect` is missing where the other side may not ask for connections."""

    def __init__(self, send: Callable[[bytes], None], connect: Callable[[str], socket.socket] | None = None) -> None:
        self._send = send
        self._connect = connect
        self._sending = threading.Lock()
        self._lock = threading.Lock()
        self._open: dict[int, queue.Queue[bytes | None]] = {}
        self._last = 0
        self._buffer = bytearray()

    def add(self, connection: socket.socket, target: str) -> None:
        """Pass a new connection on to `target` on the other side."""
        with self._lock:
            self._last += 1
            number = self._last
            waiting = self._open[number] = queue.Queue(_MAX_WAITING)
        self._message(OPEN, number, target.encode())
        self._serve(number, connection, waiting)

    def receive(self, data: bytes) -> None:
        """Take what came from the other side, in pieces of any size."""
        self._buffer += data
        while len(self._buffer) >= _HEADER.size:
            kind, number, length = _HEADER.unpack_from(self._buffer)
            if kind not in (OPEN, DATA, CLOSED) or length > _PIECE:
                raise ValueError("The other side sent something that is not a message.")
            end = _HEADER.size + length
            if len(self._buffer) < end:
                return
            content = bytes(self._buffer[_HEADER.size : end])
            del self._buffer[:end]
            self._handle(kind, number, content)

    def close(self) -> None:
        with self._lock:
            waiting, self._open = list(self._open.values()), {}
        for entry in waiting:
            _end(entry)

    def _handle(self, kind: bytes, number: int, content: bytes) -> None:
        if kind == OPEN:
            if self._connect:
                with self._lock:
                    waiting = self._open[number] = queue.Queue(_MAX_WAITING)
                args = (self._connect, number, content.decode(), waiting)
                threading.Thread(target=self._reach, args=args, daemon=True).start()
            return
        with self._lock:
            found = self._open.get(number)
        if found is None:
            return
        try:
            found.put_nowait(content if kind == DATA else None)
        except queue.Full:
            self._forget(number)
            _end(found)

    def _reach(
        self,
        connect: Callable[[str], socket.socket],
        number: int,
        target: str,
        waiting: "queue.Queue[bytes | None]",
    ) -> None:
        try:
            connection = connect(target)
        except OSError:
            self._forget(number)
            self._message(CLOSED, number)
            return
        self._serve(number, connection, waiting)

    def _serve(self, number: int, connection: socket.socket, waiting: "queue.Queue[bytes | None]") -> None:
        connection.settimeout(None)
        threads = [
            threading.Thread(target=self._read, args=(number, connection), daemon=True),
            threading.Thread(target=self._write, args=(connection, waiting), daemon=True),
        ]
        for thread in threads:
            thread.start()

        def finish() -> None:
            for thread in threads:
                thread.join()
            self._forget(number)
            connection.close()

        threading.Thread(target=finish, daemon=True).start()

    def _read(self, number: int, connection: socket.socket) -> None:
        with contextlib.suppress(OSError):
            while data := connection.recv(_PIECE):
                self._message(DATA, number, data)
        self._message(CLOSED, number)  # an answer can still come from the other side

    @staticmethod
    def _write(connection: socket.socket, waiting: "queue.Queue[bytes | None]") -> None:
        try:
            while (data := waiting.get()) is not None:
                connection.sendall(data)
            connection.shutdown(socket.SHUT_WR)
        except OSError:
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)  # also ends the reading

    def _forget(self, number: int) -> None:
        with self._lock:
            self._open.pop(number, None)

    def _message(self, kind: bytes, number: int, content: bytes = b"") -> None:
        with self._sending:
            self._send(_HEADER.pack(kind, number, len(content)) + content)


def _end(waiting: "queue.Queue[bytes | None]") -> None:
    while True:
        try:
            waiting.put_nowait(None)
            return
        except queue.Full:
            waiting.get_nowait()


def _local(target: str) -> socket.socket:
    host, port = target.split()
    return socket.create_connection((host, int(port)), 10)


def main() -> None:
    out = sys.stdout.buffer

    def send(data: bytes) -> None:
        out.write(data)
        out.flush()

    connections = Connections(send, _local)
    while data := os.read(sys.stdin.fileno(), _PIECE):
        connections.receive(data)


if __name__ == "__main__":
    main()
