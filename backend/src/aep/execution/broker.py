"""The execution broker: the only component that runs project code."""

import logging
import os
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from aep.config import Settings
from aep.database.models import CommandRun, new_id
from aep.database.session import Database
from aep.domain.errors import OperationCancelled, PolicyViolationError
from aep.execution.isolation import Isolation, IsolationMode, Limits, WindowsIsolation
from aep.execution.policy import CommandPolicy
from aep.execution.run_folder import RunFolder, remove_tree
from aep.observability.events import EventLog, Scope

log = logging.getLogger(__name__)

# Everything else in the platform's environment, secrets included, is withheld from project code.
_PASSED_ENV = (
    "SystemRoot",
    "SystemDrive",
    "windir",
    "COMSPEC",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
)


@dataclass(frozen=True)
class CommandResult:
    id: str
    argv: list[str]
    exit_code: int
    outcome: str
    duration_ms: int
    truncated: bool
    isolation: str
    log_path: Path
    folder: Path  # where the code ran; it no longer exists
    files: dict[str, bytes]  # what was collected from there

    @property
    def ok(self) -> bool:
        return self.outcome == "exited" and self.exit_code == 0

    def output(self, limit: int = 8000) -> str:
        """The output, keeping the head and the (more informative) tail when it is long."""
        text = self.log_path.read_text("utf-8", errors="replace").replace("\r\n", "\n")
        for separator in ("\\\\", "\\", "/"):  # paths as they are in the project, not in the temporary copy
            text = text.replace(str(self.folder).replace("\\", separator) + separator, "")
        if len(text) <= limit:
            return text
        head = limit // 4
        return f"{text[:head]}\n... [{len(text) - limit} characters omitted] ...\n{text[-(limit - head) :]}"


class ExecutionBroker:
    def __init__(self, settings: Settings, db: Database, events: EventLog, isolation: Isolation | None = None) -> None:
        self._settings = settings
        self._db = db
        self._events = events
        mode = IsolationMode.JOB_ONLY if settings.allow_unisolated else IsolationMode.LOW_INTEGRITY
        self._isolation: Isolation = isolation or WindowsIsolation(mode)
        # Confined processes can write to each other's folders, so that one project could forge the test report of
        # another. Only one runs at a time. That costs little, because agents mostly wait for the model.
        self._turn = threading.Lock()

    @property
    def isolation_mode(self) -> str:
        return self._isolation.mode

    def prepare_workspace(self, workspace: Path) -> None:
        self._isolation.protect(workspace)

    def recover(self) -> None:
        """Remove what interrupted runs left, and protect projects of earlier versions. Nothing may be running."""
        for folder in self._settings.runs_dir.glob("*"):
            remove_tree(folder)
        for workspace in self._settings.projects_dir.glob("*"):
            if workspace.is_dir():
                self._isolation.protect(workspace)

    def run(
        self,
        workspace: Path,
        argv: Sequence[str],
        executables: dict[str, Path],
        scope: Scope,
        purpose: str,
        *,
        timeout_s: float | None = None,
        cancelled: Callable[[], bool] = lambda: False,
        record: bool = True,
        collect: Sequence[str] = (),
        python_path: Sequence[str] = (),
    ) -> CommandResult:
        """Validate one command, run it in a temporary copy of the workspace, and record it.

        Returns the files named in `collect`, if the code wrote them. Everything else it changed is discarded.
        Raises PolicyViolationError if the command is not allowed.
        """
        run_id = new_id()
        try:
            command = CommandPolicy(workspace, executables).check(argv)
        except PolicyViolationError as exc:
            if record:
                self._record(run_id, scope, purpose, argv, decision="denied", decision_reason=exc.message)
                self._events.emit(
                    "command.denied",
                    f"Denied: {' '.join(argv)[:200]}",
                    scope,
                    level="warning",
                    reason=exc.message,
                )
            raise
        log_path = self._settings.logs_dir / "commands" / time.strftime("%Y-%m-%d") / f"{run_id}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        limits = Limits(
            timeout_s=min(timeout_s or self._settings.command_timeout_s, self._settings.command_timeout_s),
            memory_mb=self._settings.command_memory_mb,
            max_processes=self._settings.command_max_processes,
            max_output_bytes=self._settings.command_max_output_bytes,
        )
        with self._my_turn(cancelled):
            folder = RunFolder(self._settings.runs_dir.resolve() / run_id[:12])
            folder.root.mkdir(parents=True)
            try:
                self._isolation.open(folder.root)
                folder.fill(workspace, cancelled)
                environment = self._environment(folder, command.executable)
                if python_path:  # folders of the workspace whose modules can be imported directly
                    environment["PYTHONPATH"] = ";".join(str(folder.files / p) for p in python_path)
                with log_path.open("wb") as sink:
                    result = self._isolation.run(
                        command.executable,
                        command.args,
                        folder.files,
                        environment,
                        limits,
                        sink,
                        cancelled,
                    )
                files = folder.collect(collect)
            finally:
                folder.remove()
        if record:
            self._record(
                run_id,
                scope,
                purpose,
                argv,
                decision="allowed",
                isolation=str(self._isolation.mode),
                exit_code=result.exit_code,
                outcome=result.outcome,
                duration_ms=result.duration_ms,
                output_bytes=result.output_bytes,
                truncated=result.truncated,
                log_path=str(log_path),
            )
            ok = result.outcome == "exited" and result.exit_code == 0
            status = f"exit {result.exit_code}" if result.outcome == "exited" else result.outcome.replace("_", " ")
            self._events.emit(
                "command.finished",
                f"{' '.join(argv)[:160]} ({status})",
                scope,
                level="info" if ok else "warning",
                command_id=run_id,
                exit_code=result.exit_code,
                outcome=result.outcome,
                purpose=purpose,
            )
        if result.outcome == "cancelled":
            raise OperationCancelled("The command was stopped because the run was cancelled.")
        return CommandResult(
            run_id,
            list(argv),
            result.exit_code,
            result.outcome,
            result.duration_ms,
            result.truncated,
            str(self._isolation.mode),
            log_path,
            folder.files,
            files,
        )

    def run_tool(
        self,
        executable: Path,
        args: Sequence[str],
        *,
        files: dict[str, Path],
        collect: Sequence[str],
        timeout_s: float,
        memory_mb: int,
        environment: dict[str, str],
        cancelled: Callable[[], bool] = lambda: False,
    ) -> CommandResult:
        """Run a program of the platform on untrusted `files`, confined like the code of a project.

        The caller chooses the program, so there is no policy to check, and no project to record it for.
        """
        run_id = new_id()
        log_path = self._settings.logs_dir / "tools" / time.strftime("%Y-%m-%d") / f"{run_id}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        limits = Limits(
            timeout_s=timeout_s,
            memory_mb=memory_mb,
            max_processes=self._settings.command_max_processes,
            max_output_bytes=self._settings.command_max_output_bytes,
        )
        with self._my_turn(cancelled):
            folder = RunFolder(self._settings.runs_dir.resolve() / run_id[:12])
            folder.root.mkdir(parents=True)
            try:
                self._isolation.open(folder.root)
                folder.fill_with(files)
                env = {**self._environment(folder, executable), **environment}
                with log_path.open("wb") as sink:
                    result = self._isolation.run(executable, args, folder.files, env, limits, sink, cancelled)
                collected = folder.collect(collect)
            finally:
                folder.remove()
        if result.outcome == "cancelled":
            raise OperationCancelled("Stopped.")
        return CommandResult(
            run_id,
            [str(executable), *args],
            result.exit_code,
            result.outcome,
            result.duration_ms,
            result.truncated,
            str(self._isolation.mode),
            log_path,
            folder.files,
            collected,
        )

    @contextmanager
    def _my_turn(self, cancelled: Callable[[], bool]) -> Iterator[None]:
        while not self._turn.acquire(timeout=0.2):
            if cancelled():
                raise OperationCancelled("The command was stopped because the run was cancelled.")
        try:
            yield
        finally:
            self._turn.release()

    def _record(self, run_id: str, scope: Scope, purpose: str, argv: Sequence[str], **fields: object) -> None:
        if scope.project_id is None:
            raise ValueError("Recorded commands need a project.")
        with self._db.session() as s:
            s.add(
                CommandRun(
                    id=run_id,
                    project_id=scope.project_id,
                    workflow_id=scope.workflow_id,
                    task_id=scope.task_id,
                    purpose=purpose,
                    argv=list(argv),
                    **fields,
                )
            )

    @staticmethod
    def _environment(folder: RunFolder, executable: Path) -> dict[str, str]:
        env = {k: os.environ[k] for k in _PASSED_ENV if k in os.environ}
        system = Path(env.get("SystemRoot", r"C:\Windows")) / "System32"
        private = folder.home
        env.update(
            PATH=f"{executable.parent};{system}",
            TEMP=str(private / "tmp"),
            TMP=str(private / "tmp"),
            USERPROFILE=str(private),
            HOME=str(private),
            APPDATA=str(private),
            LOCALAPPDATA=str(private),
            PYTHONUTF8="1",
            PYTHONUNBUFFERED="1",
            PYTHONDONTWRITEBYTECODE="1",
            NO_COLOR="1",
            GIT_CEILING_DIRECTORIES=str(folder.root),  # git must not find the platform's own repository
        )
        return env
