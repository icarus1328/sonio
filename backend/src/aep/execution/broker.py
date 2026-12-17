"""The execution broker: the only component that runs project code."""

import logging
import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from aep.config import Settings
from aep.database.models import CommandRun, new_id
from aep.database.session import Database
from aep.domain.errors import AepError, OperationCancelled, PolicyViolationError
from aep.execution.isolation import Isolation, IsolationMode, Limits, WindowsIsolation
from aep.execution.policy import CommandPolicy, Program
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


_INSTALL_ENV = ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS")


class InstallError(AepError):
    code = "install_failed"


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
        text = text.replace(self.folder.as_uri() + "/", "")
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
        for folder in [*self._settings.runs_dir.glob("*"), *self._settings.projects_dir.glob("_deleted-*")]:
            remove_tree(folder)
        for workspace in self._settings.projects_dir.glob("*"):
            if workspace.is_dir():
                self._isolation.protect(workspace)

    def run(
        self,
        workspace: Path,
        argv: Sequence[str],
        programs: Mapping[str, Program | Path],
        scope: Scope,
        purpose: str,
        *,
        timeout_s: float | None = None,
        cancelled: Callable[[], bool] = lambda: False,
        record: bool = True,
        collect: Sequence[str] = (),
        python_path: Sequence[str] = (),
        folder: str = "",
    ) -> CommandResult:
        """Validate one command, run it in a temporary copy of the workspace, and record it.

        It runs in the root of the project or in a `folder` of it.

        Returns the files named in `collect`, if the code wrote them. Everything else it changed is discarded.
        Raises PolicyViolationError if the command is not allowed.
        """
        run_id = new_id()
        try:
            command = CommandPolicy(workspace, programs, folder).check(argv)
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
            copy = RunFolder(self._settings.runs_dir.resolve() / run_id[:12])
            copy.root.mkdir(parents=True)
            try:
                self._isolation.open(copy.root)
                copy.fill(workspace, cancelled)
                used = [p.path if isinstance(p, Program) else p for p in programs.values()]
                environment = self._environment(copy, command.executable, *used)
                if python_path:  # folders of the workspace whose modules can be imported directly
                    environment["PYTHONPATH"] = ";".join(str(copy.files / p) for p in python_path)
                with log_path.open("wb") as sink:
                    result = self._isolation.run(
                        command.executable,
                        command.args,
                        copy.files / folder,
                        environment,
                        limits,
                        sink,
                        cancelled,
                    )
                files = copy.collect(collect)
            finally:
                copy.remove()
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
            copy.files,
            files,
        )

    def run_tool(
        self,
        executable: Path,
        args: Sequence[str],
        *,
        files: Mapping[str, Path | bytes],
        collect: Sequence[str],
        timeout_s: float,
        memory_mb: int,
        environment: dict[str, str],
        cancelled: Callable[[], bool] = lambda: False,
        take: tuple[str, Path] | None = None,
    ) -> CommandResult:
        """Run a program of the platform on untrusted `files`, confined like the code of a project.

        The caller chooses the program, so there is no policy to check, and no project to record it for. `take` copies
        a folder that the program made to a place that does not exist yet, if it succeeded.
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
                if take and result.outcome == "exited" and result.exit_code == 0 and (folder.files / take[0]).is_dir():
                    folder.take(*take)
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

    def install(
        self,
        program: Program,
        args: Sequence[str],
        files: Mapping[str, bytes],
        result: Path,
        collect: Sequence[str] = (),
        cancelled: Callable[[], bool] = lambda: False,
    ) -> dict[str, bytes]:
        """Run a package manager away from the project. Returns the files named in `collect`.

        Of everything else, only the folder `result.name` is kept, in the place of `result`. The manager gets nothing
        but `files`, because settings in a project could make it start programs.
        """
        new = result.with_name(f".{result.name}.new")
        if new.exists():  # left by an interrupted installation
            remove_tree(new)
        done = self.run_tool(
            program.path,
            [*program.prefix, *args],
            files=files,
            collect=collect,
            timeout_s=self._settings.install_timeout_s,
            memory_mb=self._settings.command_memory_mb,
            environment={k: os.environ[k] for k in _INSTALL_ENV if k in os.environ},
            cancelled=cancelled,
            take=(result.name, new),
        )
        if not done.ok:
            reason = "took too long" if done.outcome == "timed_out" else "failed"
            raise InstallError(f"Installing packages {reason}:\n{done.output(3000).strip()}")
        if result.exists():
            remove_tree(result)
        if new.exists():
            new.rename(result)
        return done.files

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
    def _environment(folder: RunFolder, *programs: Path) -> dict[str, str]:
        env = {k: os.environ[k] for k in _PASSED_ENV if k in os.environ}
        system = Path(env.get("SystemRoot", r"C:\Windows")) / "System32"
        private = folder.home
        env.update(
            PATH=";".join(dict.fromkeys([*(str(p.parent) for p in programs), str(system)])),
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
            CI="true",  # many JavaScript tools otherwise wait for changes instead of ending
            npm_config_update_notifier="false",
            NODE_NO_WARNINGS="1",
            GIT_CEILING_DIRECTORIES=str(folder.root),  # git must not find the platform's own repository
        )
        return env
