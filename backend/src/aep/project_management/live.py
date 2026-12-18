"""The developer uses what was built: programs run confined, and their output and input are passed on.

Several programs of a project can run together, such as a server and the pages that use it.

It works in a copy of the project that stays until the window is closed, so that what one start saves is there for the
next one. The project itself never changes.
"""

import codecs
import logging
import re
import shlex
import socket
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, BinaryIO, cast

import psutil
from sqlalchemy import select

from aep.database.models import Workflow
from aep.database.session import Database
from aep.domain.errors import AepError, ConflictError, InvalidInputError, OperationCancelled
from aep.domain.states import ACTIVE_WORKFLOW
from aep.execution.broker import ExecutionBroker
from aep.execution.isolation import Attached
from aep.execution.run_folder import RunFolder
from aep.execution.tunnel import Tunnel
from aep.observability.events import Scope
from aep.orchestration.context import is_test
from aep.project_management.projects import ProjectService
from aep.testing.launch import Launch, belong_together, find_launches
from aep.testing.toolchains import Stack

log = logging.getLogger(__name__)

_LONGEST_S = 4 * 3600
_FORGOTTEN_S = 300  # an open window asks every second, and at least once a minute when it is in the background
_ESCAPES = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07]*\x07)")


class _Screen:
    """Collects what the program prints. Written by one thread and read by others."""

    def __init__(self) -> None:
        self.text = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._lock = threading.Lock()

    def add(self, text: str) -> None:
        with self._lock:
            self.text += text

    def write(self, data: bytes) -> int:
        self.add(_ESCAPES.sub("", self._decoder.decode(data)).replace("\r\n", "\n"))
        return len(data)

    def flush(self) -> None:
        pass


@dataclass
class _Run:
    """One start of a program. `state` is preparing, waiting (other code is running), running or ended."""

    state: str = "preparing"
    screen: _Screen = field(default_factory=_Screen)
    attached: Attached | None = None
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    tunnel: Tunnel | None = None
    exit_code: int | None = None
    outcome: str | None = None
    port: int | None = None  # that it is asked to use
    address: str | None = None


class _Session:
    """One window, in which several programs of a project can run. They share a copy of it."""

    def __init__(self, broker: ExecutionBroker, workspace: Path) -> None:
        self._broker = broker
        self.workspace = workspace
        self.runs: dict[str, _Run] = {}
        self.copy: RunFolder | None = None
        self.seen = time.monotonic()
        self.preparing = threading.Lock()  # building happens once, and not while another program does it
        self.done: set[str] = set()
        self._users = 0
        self._sandbox_ready = False
        self.looking = threading.Lock()
        self.looked = 0.0
        self._turn: AbstractContextManager[None] | None = None

    def enter(self, sandbox: bool, stopped: Callable[[], bool]) -> RunFolder:
        """The first program waits for the turn of the project, and the others run in the same one."""
        with _acquired(self.preparing, stopped):
            if not self._users:
                turn = self._broker.turn(self.workspace, stopped)
                turn.__enter__()
                self._turn = turn
            self._users += 1
            try:
                if self.copy is None:
                    self.copy = self._broker.copy(self.workspace, stopped)
                if sandbox and not self._sandbox_ready:
                    self._broker.sandbox(self.workspace).prepare()
                    self._sandbox_ready = True
            except BaseException:
                self._leave()
                raise
            return self.copy

    def leave(self) -> None:
        with self.preparing:
            self._leave()

    def _leave(self) -> None:
        self._users -= 1
        if not self._users and self._turn:
            self._turn.__exit__(None, None, None)
            self._turn, self._sandbox_ready = None, False


@dataclass
class Served:
    """Servers of a project that run while an agent looks at their pages."""

    addresses: list[str]
    runs: dict[str, _Run]

    def output(self) -> str:
        return "\n".join(f"{title}:\n{run.screen.text.strip()}" for title, run in self.runs.items())


class LiveRuns:
    def __init__(self, db: Database, broker: ExecutionBroker, projects: ProjectService) -> None:
        self._db = db
        self._broker = broker
        self._projects = projects
        self._sessions: dict[str, _Session] = {}
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._reaper: threading.Thread | None = None

    def programs(self, project_id: str) -> list[Launch]:
        project = self._projects.get(project_id)
        if not project.toolchain:
            return []
        files = [f["path"] for f in self._projects.files(project_id) if not is_test(f["path"])]
        return find_launches(Stack(project.toolchain), self._projects.workspace(project), files)

    def together(self, launches: Sequence[Launch]) -> set[str]:
        """The programs that the play button starts: all servers that belong together, or else the first program."""
        return {p.title for p in belong_together(launches) or launches[:1]}

    def start(self, project_id: str, title: str, arguments: str) -> None:
        launches = self.programs(project_id)
        launch = next((p for p in launches if p.title == title), None)
        if launch is None:
            raise InvalidInputError("This program does not exist any more. Open the window again.")
        args = _split(arguments)
        stack = Stack(str(self._projects.get(project_id).toolchain))
        with self._db.session() as s:
            active = select(Workflow.id).where(Workflow.project_id == project_id, Workflow.status.in_(ACTIVE_WORKFLOW))
            if s.scalar(active.limit(1)):
                raise ConflictError("Something is still being built in this project. Wait for it or cancel it first.")
        with self._lock:
            session = self._sessions.get(project_id)
            if session is None:
                workspace = self._projects.workspace(self._projects.get(project_id))
                session = self._sessions[project_id] = _Session(self._broker, workspace)
            before = session.runs.get(title)
            if before and before.thread and before.thread.is_alive():
                raise ConflictError("This program is running already. Stop it first.")
            run = session.runs[title] = _Run()
            session.seen = time.monotonic()
            taken = {p.port for p in session.runs.values() if p is not run}
            run.port = launch.port if launch.port not in taken and _is_free(launch.port) else _free_port()
            if launch.lines and len(self.together(launches)) > 1:
                run.port = None  # they know each other by the ports that their agent gave them
            run.thread = threading.Thread(
                target=self._run,
                args=(Scope(project_id=project_id), stack, session, run, launch, args),
                daemon=True,
                name="live-run",
            )
            run.thread.start()
            if self._reaper is None:
                self._reaper = threading.Thread(target=self._reap, daemon=True, name="live-reaper")
                self._reaper.start()

    @contextmanager
    def serving(
        self,
        workspace: Path,
        stack: Stack,
        launches: Sequence[Launch],
        scope: Scope,
        cancelled: Callable[[], bool],
        longest: float = 300,
    ) -> Iterator[Served]:
        """Run the servers of a project that is being worked on, in a copy of its own that is deleted afterwards."""
        session = _Session(self._broker, workspace)
        runs: dict[str, _Run] = {}
        taken: set[int | None] = set()
        try:
            for launch in launches:
                run = runs[launch.title] = _Run()
                run.port = launch.port if launch.port not in taken and _is_free(launch.port) else _free_port()
                taken.add(run.port)
                if launch.lines and len(launches) > 1:
                    run.port = None
                run.thread = threading.Thread(
                    target=self._run, args=(scope, stack, session, run, launch, ()), daemon=True, name="served"
                )
                run.thread.start()
            end = time.monotonic() + longest
            while any(not r.address and r.state != "ended" for r in runs.values()) and time.monotonic() < end:
                if cancelled():
                    raise OperationCancelled("Stopped.")
                self._find_addresses(session, runs.values())
                time.sleep(0.3)
            yield Served([r.address for r in runs.values() if r.address], runs)
        finally:
            self._end(list(runs.values()))
            if session.copy:
                session.copy.remove()

    def _run(
        self, scope: Scope, stack: Stack, session: _Session, run: _Run, launch: Launch, arguments: Sequence[str]
    ) -> None:
        stopped = run.stop.is_set
        entered = False
        try:
            run.state = "waiting"
            copy = session.enter(bool(launch.lines), stopped)
            entered = True
            run.state = "preparing"
            programs = {**stack.executables(session.workspace, launch.folder), **launch.programs}
            environment = {"HOST": "127.0.0.1"}
            if run.port:
                environment["PORT"] = str(run.port)
            if paths := stack.import_paths(session.workspace):
                environment["PYTHONPATH"] = ";".join(str(copy.files / p) for p in paths)

            def attach(process: Attached) -> None:
                run.attached, run.state = process, "running"

            def execute(step: Sequence[str], more: Sequence[str] = ()) -> bool:
                argv = [a.replace("{port}", str(run.port)) for a in step] + list(more)
                result = self._broker.use(
                    copy,
                    None if launch.lines else programs[argv[0]],
                    argv[1:],
                    argv,
                    scope,
                    workspace=session.workspace,
                    folder=launch.folder,
                    environment=environment,
                    timeout_s=_LONGEST_S,
                    sink=cast(BinaryIO, run.screen),
                    attach=attach,
                    cancelled=stopped,
                )
                run.attached = None
                run.exit_code, run.outcome = result.exit_code, result.outcome
                return result.outcome == "exited" and result.exit_code == 0

            *before, program = [[line] for line in launch.lines] or launch.steps
            for step in before:
                with _acquired(session.preparing, stopped):
                    name = f"{launch.folder}>{step}"
                    if name not in session.done:
                        if not execute(step):
                            return
                        session.done.add(name)
            execute(program, arguments)
        except OperationCancelled:
            run.outcome = "cancelled"
        except AepError as exc:
            run.outcome = "failed"
            run.screen.add(f"{exc.message}\n")
        except Exception:
            log.exception("a program could not be run")
            run.outcome = "failed"
            run.screen.add("The program could not be started. The log of the backend says why.\n")
        finally:
            run.stop.set()  # also ends the tunnel
            if run.tunnel:
                run.tunnel.join(10)
            if entered:
                session.leave()
            run.attached = run.address = None
            run.state = "ended"

    def state(self, project_id: str, title: str = "", since: int = 0) -> dict[str, Any]:
        """Every program that was started, and what `title` printed since the character `since` of its output."""
        session = self._sessions.get(project_id)
        runs = dict(session.runs) if session else {}
        shown = runs.get(title) or _Run(state="ended")
        state = shown.state  # before the output, so that the end of the output is never missed
        if session:
            session.seen = time.monotonic()
            waiting = any(r.attached and not r.address for r in runs.values())
            if session.looking.acquire(blocking=False):
                try:
                    if waiting or time.monotonic() - session.looked > 3:
                        self._find_addresses(session, runs.values())
                        session.looked = time.monotonic()
                finally:
                    session.looking.release()
        text = shown.screen.text
        return {
            "state": state,
            "output": text[since:],
            "length": len(text),
            "exit_code": shown.exit_code,
            "outcome": shown.outcome,
            "address": shown.address if state == "running" else None,
            "programs": [{"title": t, "state": r.state, "address": r.address} for t, r in runs.items()],
        }

    def _find_addresses(self, session: _Session, runs: Iterable[_Run]) -> None:
        """Where programs can be reached, as soon as one of their processes accepts connections."""
        running = [(r, a) for r in runs if (a := r.attached)]
        if not running:
            return
        listening = [c for c in psutil.net_connections("tcp") if c.status == psutil.CONN_LISTEN]
        for run, attached in running:
            processes = attached.processes()
            # A server for both kinds of addresses is listed twice, and "::" says more about it than "0.0.0.0".
            mine = sorted((c for c in listening if c.pid in processes), key=lambda c: c.laddr.ip == "::")
            found = {c.laddr.port: c.laddr.ip for c in mine}
            if not found:
                continue
            if not self._broker.separates_projects:
                run.address = _address(min(found), found[min(found)])
                continue
            copy = session.copy
            if run.tunnel is None and copy and not run.stop.is_set():
                run.tunnel = Tunnel(partial(self._broker.relay, copy, session.workspace), run.stop)
            if run.tunnel:
                # Every port, because a program can start several servers that need each other.
                addresses = {port: run.tunnel.address(host, port) for port, host in sorted(found.items())}
                run.address = addresses.get(run.port or 0) or next(iter(addresses.values()))

    def send(self, project_id: str, title: str, text: str) -> None:
        session = self._sessions.get(project_id)
        run = session.runs.get(title) if session else None
        attached = run.attached if run else None
        if run is None or attached is None:
            raise ConflictError("The program is not running.")
        run.screen.add(f"{text}\n")  # as a terminal shows it
        attached.send(f"{text}\n".encode())

    def end(self, project_id: str, title: str | None = None) -> None:
        """Stop one program, or all of them."""
        if session := self._sessions.get(project_id):
            self._end([r for t, r in session.runs.items() if title in (None, t)])

    @staticmethod
    def _end(runs: list[_Run]) -> None:
        for run in runs:
            run.stop.set()
        for run in runs:
            if run.thread:
                run.thread.join(15)

    def close(self, project_id: str) -> None:
        """Stop the programs and forget what they saved."""
        with self._lock:
            session = self._sessions.pop(project_id, None)
        if session:
            self._end(list(session.runs.values()))
            if session.copy:
                session.copy.remove()

    def stop(self) -> None:
        self._stopped.set()
        for project_id in list(self._sessions):
            self.close(project_id)

    def _reap(self) -> None:
        """A closed browser cannot say goodbye, and a forgotten program would keep everybody else waiting."""
        while not self._stopped.wait(10):
            for project_id, session in list(self._sessions.items()):
                if time.monotonic() - session.seen > _FORGOTTEN_S:
                    self.close(project_id)


def _split(arguments: str) -> list[str]:
    lexer = shlex.shlex(arguments, posix=True)
    lexer.whitespace_split, lexer.commenters, lexer.escape = True, "", ""  # a backslash is part of a Windows path
    try:
        return list(lexer)
    except ValueError as exc:
        raise InvalidInputError("A quotation mark in the arguments is not closed.") from exc


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _is_free(port: int | None) -> bool:
    if port is None:
        return False
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        with socket.socket(family) as s:
            try:
                s.bind((host, port))
            except OSError:
                return False
    return True


@contextmanager
def _acquired(lock: threading.Lock, stopped: Callable[[], bool]) -> Iterator[None]:
    while not lock.acquire(timeout=0.2):
        if stopped():
            raise OperationCancelled("Stopped.")
    try:
        yield
    finally:
        lock.release()


def _address(port: int, host: str) -> str:
    shown = {"::": "localhost", "0.0.0.0": "127.0.0.1", "::1": "[::1]"}.get(host, host)  # noqa: S104
    return f"http://{shown}:{port}"
