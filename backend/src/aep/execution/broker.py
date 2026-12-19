"""The execution broker: the only component that runs project code."""

import hashlib
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO

from aep.config import REPO_ROOT, Settings
from aep.database.models import CommandRun, new_id
from aep.database.session import Database
from aep.domain.errors import AepError, OperationCancelled, PolicyViolationError
from aep.execution import appcontainer, relay
from aep.execution.access import base_python, java_home
from aep.execution.drive import is_java
from aep.execution.isolation import Attached, Isolation, IsolationMode, Limits, ProcessResult, WindowsIsolation
from aep.execution.paths import resolve_in_workspace
from aep.execution.policy import CommandPolicy, Program, check_line
from aep.execution.run_folder import RunFolder, package_folders, remove_tree
from aep.execution.sandbox import Sandbox, Synced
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


# Where the tools of a computer are, for commands that agents choose.
_TOOL_ENV = (
    "JAVA_HOME",
    "GOROOT",
    "DOTNET_ROOT",
    "ANDROID_HOME",
    "RUSTUP_HOME",
    "PATHEXT",
    "OS",
    "PROCESSOR_ARCHITECTURE",
    "NUMBER_OF_PROCESSORS",
    "ProgramData",
    "ProgramFiles",
    "ProgramFiles(x86)",
    "ProgramW6432",
    "CommonProgramFiles",
    "CommonProgramFiles(x86)",
)
_INSTALL_ENV = ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS")


# The line is in a variable, because the quotation marks of cmd and of other programs do not go together.
SHELL_ARGS = ("/d", "/c", "%SONIO_COMMAND%")


def fill_in(line: str, environment: Mapping[str, str]) -> str:
    """Windows does not look for variables inside the value of another one."""
    known = {k.upper(): v for k, v in environment.items()}
    return re.sub(r"%(\w+)%", lambda m: known.get(m[1].upper(), m[0]), line)


def command_prompt() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "cmd.exe"


_TOOL = "tool-"  # owners that are not a project
_EVERYTHING = "everything"
_FOREVER = 10.0**9


def _owner(workspace: Path) -> str:
    """Names the container of a project. It depends on the place, so that no two installations share one."""
    return "project-" + hashlib.sha256(str(workspace.resolve()).lower().encode()).hexdigest()[:24]


def _in_copy(args: Sequence[str], workspace: Path, place: RunFolder | Sandbox) -> list[str]:
    """Start packages from their place in the copy, so that Node does not load them a second time from the project."""
    root = str(workspace.resolve()).lower() + "\\"
    return [
        str(place.files / a[len(root) :]) if a.lower().startswith(root) and "node_modules" in a else a for a in args
    ]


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
    kept: tuple[str, ...] = ()  # files that went from there into the project

    @property
    def ok(self) -> bool:
        return self.outcome == "exited" and self.exit_code == 0

    def output(self, limit: int = 8000) -> str:
        """The output, keeping the head and the (more informative) tail when it is long."""
        text = self.log_path.read_text("utf-8", errors="replace").replace("\r\n", "\n")
        text = text.replace(self.folder.as_uri() + "/", "")
        tail = f"\\{self.folder.parent.parent.name}\\{self.folder.parent.name}\\{self.folder.name}"
        for separator in ("\\\\", "\\", "/"):  # as Java sees it, through a drive letter
            text = re.sub(rf"\b[A-Z]:{re.escape((tail + chr(92)).replace(chr(92), separator))}", "", text)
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
        mode = IsolationMode.CONTAINER
        if settings.allow_low_integrity:
            mode = IsolationMode.LOW_INTEGRITY
        if settings.allow_unisolated:
            mode = IsolationMode.JOB_ONLY
        self._isolation: Isolation = isolation or WindowsIsolation(mode, REPO_ROOT, settings.programs_dir)
        # Code of one project can write to every folder that this project is using, so that it could forge a test
        # report. Only one thing at a time runs for a project, and for all of them if Windows does not separate them.
        self._turns: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)
        self._sharing = threading.Lock()
        self._seen: dict[str, tuple[str, Synced]] = {}  # per sandbox: the shell that last used it
        self._seen_lock = threading.Lock()
        self._homes: dict[Path, Path] = {}  # working copy of an agent -> its project
        self._opened: set[tuple[str, Path]] = set()  # who was let into the tools of which project

    @property
    def isolation_mode(self) -> str:
        return self._isolation.mode

    @property
    def separates_projects(self) -> bool:
        """Whether projects run in containers of their own. Nothing outside can connect to programs in one."""
        return self._isolation.separates

    def prepare_workspace(self, workspace: Path) -> None:
        self._isolation.protect(workspace)
        self._isolation.share(workspace, _owner(workspace))

    # Working copies, in which several agents work on one project at the same time. Each one has a container of its own,
    # so that code of one agent cannot change what another one is testing.

    def worktrees(self, workspace: Path) -> Path:
        """The folder for the working copies of a project."""
        return self._settings.worktrees_dir.resolve() / _owner(workspace).removeprefix("project-")[:12]

    def adopt(self, worktree: Path, home: Path) -> None:
        """Let code in a working copy read the packages that are installed in the project."""
        self._homes[worktree.resolve()] = home.resolve()

    @contextmanager
    def quiet(self, home: Path, cancelled: Callable[[], bool]) -> Iterator[None]:
        """Keep the whole project from running, to change packages that all of its working copies use."""
        places = sorted({home.resolve(), *(w for w, h in self._homes.items() if h == home.resolve())})
        with ExitStack() as taken:
            for place in places if self._isolation.separates else places[:1]:
                taken.enter_context(self.turn(place, cancelled))
            yield

    def _share(self, workspace: Path) -> None:
        home = self._homes.get(workspace.resolve())
        if home is None:
            return self._isolation.share(workspace, _owner(workspace))
        with self._sharing:  # two changes of the same permissions at once would undo each other
            for link in package_folders(workspace):
                self._isolation.share(link.resolve(), _owner(workspace))

    def _project_tools(self, workspace: Path, environment: dict[str, str]) -> None:
        """Let the working copy of an agent use the tools that were downloaded for its project.

        Each working copy has a sandbox of its own, so that agents do not build into the same folders. The tools are
        set up once, in the sandbox of the project, and every agent of the project may use and extend them.
        """
        home = self._homes.get(workspace.resolve())
        if home is None:
            return
        shared = self.sandbox(home)
        tools = shared.home / "tools"
        tools.mkdir(parents=True, exist_ok=True)
        owner = _owner(workspace)
        with self._sharing:
            if (owner, tools) not in self._opened:
                self._isolation.share(shared.home, owner)
                self._isolation.open(tools, owner)
                self._opened.add((owner, tools))
        found = [p for p in shared.search_path() if p not in environment["PATH"].split(";")]
        environment["PATH"] = ";".join([*found, environment["PATH"]])
        environment["SONIO_TOOLS"] = str(tools)

    def _links(self, workspace: Path, place: RunFolder | Sandbox) -> dict[str, str]:
        """Where links to packages lead, and where they are. Read by node_paths.cjs."""
        root = workspace.resolve()
        return {"SONIO_LINKS": f"{self._homes.get(root, root)}|{place.files}"}

    def forget(self, workspace: Path) -> None:
        """Remove everything that was kept for a project."""
        for worktree in self.worktrees(workspace).glob("*"):
            if worktree.is_dir():
                self._homes.pop(worktree, None)
                self._isolation.forget(_owner(worktree))
        if self.worktrees(workspace).exists():
            remove_tree(self.worktrees(workspace))
        self.sandbox_of(workspace).remove()
        self._isolation.forget(_owner(workspace))

    def close(self) -> None:
        self._isolation.close()

    def recover(self) -> None:
        """Remove what interrupted runs left, and protect projects of earlier versions. Nothing may be running."""
        for folder in [*self._settings.runs_dir.glob("*"), *self._settings.projects_dir.glob("_deleted-*")]:
            remove_tree(folder)
        for workspace in self._settings.projects_dir.glob("*"):
            if workspace.is_dir():
                self._isolation.protect(workspace)
        for owner in appcontainer.registered(f"sonio.{_TOOL}"):
            self._isolation.forget(owner.removeprefix("sonio."))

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
        with self.turn(workspace, cancelled):
            copy = self.copy(workspace, cancelled)
            try:
                used = [p.path if isinstance(p, Program) else p for p in programs.values()]
                environment = self._environment(copy, command.executable, *used)
                environment.update(self._links(workspace, copy))
                if python_path:  # folders of the workspace whose modules can be imported directly
                    environment["PYTHONPATH"] = ";".join(str(copy.files / p) for p in python_path)
                with log_path.open("wb") as sink:
                    result = self._isolation.run(
                        command.executable,
                        _in_copy(command.args, workspace, copy),
                        copy.files / folder,
                        environment,
                        limits,
                        sink,
                        cancelled,
                        owner=_owner(workspace),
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

    def sandbox_of(self, workspace: Path) -> Sandbox:
        # The name says nothing about the project, because other projects may see it.
        return Sandbox(self._settings.sandboxes_dir.resolve() / _owner(workspace))

    def unix_shell(self, workspace: Path) -> str | None:
        """A Unix shell that starts in a container, where the one of Git for Windows cannot. None if it is missing."""
        program = self._settings.busybox
        if not program.is_file():
            return None
        folder = self._isolation.search_path(str(program.parent), _owner(workspace))
        return str(Path(folder) / program.name)

    def sandbox(self, workspace: Path) -> Sandbox:
        """The lasting work folder of a project. It is made when it is needed for the first time."""
        sandbox = self.sandbox_of(workspace)
        if not sandbox.root.exists():
            sandbox.root.mkdir(parents=True)
            self._isolation.open(sandbox.root, _owner(workspace))
        return sandbox

    def shell(
        self,
        workspace: Path,
        line: str,
        scope: Scope,
        purpose: str,
        *,
        programs: Mapping[str, Program] | None = None,
        lasting: bool = False,
        fresh: bool = False,
        keep: Callable[[str], bool] | None = None,
        timeout_s: float | None = None,
        cancelled: Callable[[], bool] = lambda: False,
        collect: Sequence[str] = (),
        python_path: Sequence[str] = (),
        folder: str = "",
        shown: str | None = None,
        in_turn: bool = False,
        forever: bool = False,
        session: str | None = None,
    ) -> CommandResult:
        """Run a command line as an agent wrote it, with any program of this computer. The isolation confines it.

        `in_turn` is for an agent that has a program running in the background: the caller holds the turn of the
        project, and nothing of what that program uses is cleared. `forever` is for such a program itself.
        `session` names the shell of one agent: what its programs wrote in the sandbox stays for its next commands.

        Normally it runs in a temporary copy. With `lasting`, the project has a sandbox, where downloaded packages and
        compiled files stay. `keep` then says which new files go into the project. `fresh` takes only the downloads
        from there and runs in a new copy, so that nothing left by an earlier command can make a check succeed.

        Only projects with a sandbox have the internet, because their commands download packages.
        """
        run_id, shown = new_id(), shown or line
        try:
            check_line(line)
            if folder and not resolve_in_workspace(workspace, folder).is_dir():
                raise PolicyViolationError(f"The folder {folder} does not exist.")
        except PolicyViolationError as exc:
            self._record(run_id, scope, purpose, [shown], decision="denied", decision_reason=exc.message)
            message = f"Denied: {shown[:200]}"
            self._events.emit("command.denied", message, scope, level="warning", reason=exc.message)
            raise
        log_path = self._settings.logs_dir / "commands" / time.strftime("%Y-%m-%d") / f"{run_id}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        limits = self._long_limits(timeout_s)
        if forever:
            limits = replace(limits, timeout_s=_FOREVER, max_output_bytes=2**62)
        kept: list[str] = []
        with nullcontext() if in_turn else self.turn(workspace, cancelled):
            self._share(workspace)
            sandbox = self.sandbox(workspace) if lasting else None
            if sandbox and not in_turn:
                sandbox.prepare()
            place: RunFolder | Sandbox
            seen = self._seen_by(sandbox, session) if sandbox else None
            if sandbox and not fresh:
                sandbox.update(workspace, cancelled, seen)
                if history := sandbox.repository(workspace):  # agents use git there, and it reads the history
                    self._isolation.share(history, _owner(workspace))
                place = sandbox
            else:
                place = self.copy(workspace, cancelled)
            try:
                environment = self.shell_environment(place, sandbox, programs or {}, python_path)
                if sandbox:
                    self._project_tools(workspace, environment)
                environment.update(self._links(workspace, place))
                environment["PATH"] = self._isolation.search_path(environment["PATH"], _owner(workspace))
                where = place.files / folder
                if is_java(workspace, shown):
                    used = [place.root, *([sandbox.root] if sandbox else [])]
                    where, environment = self._isolation.for_java(where, environment, used)
                environment["SONIO_COMMAND"] = fill_in(line, environment)
                with log_path.open("wb") as sink:
                    result = self._isolation.run(
                        command_prompt(),
                        SHELL_ARGS,
                        where,
                        environment,
                        limits,
                        sink,
                        cancelled,
                        owner=_owner(workspace),
                        network=lasting,
                    )
                files = RunFolder(place.root).collect(collect)
                if sandbox and keep and result.outcome != "cancelled":
                    kept = sandbox.bring_back(workspace, keep, seen)
            finally:
                if isinstance(place, RunFolder):
                    place.remove()
        self._record(
            run_id,
            scope,
            purpose,
            [shown],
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
            f"{shown[:160]} ({status})",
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
            [shown],
            result.exit_code,
            result.outcome,
            result.duration_ms,
            result.truncated,
            str(self._isolation.mode),
            log_path,
            place.files,
            files,
            tuple(kept),
        )

    def _seen_by(self, sandbox: Sandbox, session: str | None) -> Synced | None:
        """What this shell last saw of the sandbox. Another shell, or a command without one, starts anew."""
        key = str(sandbox.root)
        with self._seen_lock:
            if session is None:
                self._seen.pop(key, None)
                return None
            owner, seen = self._seen.get(key, ("", Synced()))
            if owner != session:
                seen = Synced()
                self._seen[key] = (session, seen)
            return seen

    def _long_limits(self, timeout_s: float | None = None) -> Limits:
        longest = self._settings.long_command_timeout_s
        return Limits(
            timeout_s=min(timeout_s or longest, longest),
            memory_mb=max(self._settings.command_memory_mb, 4096),  # compilers and their servers need more
            max_processes=max(self._settings.command_max_processes, 64),
            max_output_bytes=self._settings.command_max_output_bytes,
        )

    def shell_environment(
        self,
        place: RunFolder | Sandbox,
        sandbox: Sandbox | None,
        programs: Mapping[str, Program],
        python_path: Sequence[str] = (),
    ) -> dict[str, str]:
        """The variables for `shell`: programs of the project first, then what was installed, then the computer's."""
        home = (sandbox or place).home
        env = self._environment(sandbox or place, *(p.path for p in programs.values()))
        own = env["PATH"].split(";")
        local = [str(place.files / "node_modules" / ".bin"), *(sandbox.search_path() if sandbox else [])]
        computer = os.environ.get("PATH", "").split(";")
        env["PATH"] = ";".join(dict.fromkeys(p for p in [*own[:-1], *local, own[-1], *computer] if p))
        env.update({k: os.environ[k] for k in (*_TOOL_ENV, *_INSTALL_ENV) if k in os.environ})
        rustup = Path.home() / ".rustup"  # its programs look for the installed versions in the profile
        if rustup.is_dir():
            env.setdefault("RUSTUP_HOME", str(rustup))
        if java := java_home():  # build tools need it, and an agent can install another one
            env.setdefault("JAVA_HOME", str(java))
        env.update(
            SONIO_TOOLS=str(home / "tools"),
            # The copy of a project has a repository of its own, see Sandbox.repository.
            GIT_AUTHOR_NAME="Sonio agent",
            GIT_AUTHOR_EMAIL="agent@sonio.invalid",
            GIT_COMMITTER_NAME="Sonio agent",
            GIT_COMMITTER_EMAIL="agent@sonio.invalid",
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0="safe.directory",
            GIT_CONFIG_VALUE_0="*",
            # These ask Windows for the profile instead of looking at USERPROFILE, and may not write there.
            DOTNET_CLI_HOME=str(home),
            NUGET_PACKAGES=str(home / ".nuget" / "packages"),
            MAVEN_OPTS=f'"-Duser.home={home}"',
            GRADLE_USER_HOME=str(home / ".gradle"),
            DOTNET_CLI_TELEMETRY_OPTOUT="1",
            DOTNET_NOLOGO="1",
            DOTNET_ADD_GLOBAL_TOOLS_TO_PATH="false",
            DOTNET_GENERATE_ASPNET_CERTIFICATE="false",
            DOTNET_CLI_USE_MSBUILD_SERVER="0",
            MSBUILDDISABLENODEREUSE="1",
            GRADLE_OPTS="-Dorg.gradle.daemon=false",
        )
        if python_path:
            env["PYTHONPATH"] = ";".join(str(place.files / p) for p in python_path)
        return env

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
        network: bool = False,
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
        owner = f"{_TOOL}{run_id[:12]}"  # every run is on its own
        with self._taken("" if self._isolation.separates else _EVERYTHING, cancelled):
            folder = RunFolder(self._settings.runs_dir.resolve() / run_id[:12])
            folder.root.mkdir(parents=True)
            try:
                self._isolation.open(folder.root, owner)
                folder.fill_with(files)
                env = {**self._environment(folder, executable), **environment}
                with log_path.open("wb") as sink:
                    result = self._isolation.run(
                        executable, args, folder.files, env, limits, sink, cancelled, owner=owner, network=network
                    )
                collected = folder.collect(collect)
                if take and result.outcome == "exited" and result.exit_code == 0 and (folder.files / take[0]).is_dir():
                    folder.take(*take)
            finally:
                folder.remove()
                self._isolation.forget(owner)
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

    def copy(self, workspace: Path, cancelled: Callable[[], bool]) -> RunFolder:
        """A copy of a project for somebody who uses its programs. Whoever asks for it has to remove it."""
        copy = RunFolder(self._settings.runs_dir.resolve() / new_id()[:12])
        copy.root.mkdir(parents=True)
        try:
            self._share(workspace)
            self._isolation.open(copy.root, _owner(workspace))
            copy.fill(workspace, cancelled)
        except BaseException:
            copy.remove()
            raise
        return copy

    def use(
        self,
        copy: RunFolder,
        program: Program | None,
        args: Sequence[str],
        shown: Sequence[str],
        scope: Scope,
        *,
        workspace: Path,
        folder: str,
        environment: Mapping[str, str],
        timeout_s: float,
        sink: BinaryIO,
        attach: Callable[[Attached], None],
        cancelled: Callable[[], bool],
    ) -> ProcessResult:
        """Run a program for the developer, who sees its output and can type. Confined like everything else.

        The platform chooses the program and the developer its arguments, so there is no policy to check. The caller
        has the turn of the project, in which several of its programs can run together, and prepared the sandbox.
        Programs may use the internet here, since some are made for it.

        Without a `program`, `shown` starts with a command line that an agent chose. It uses the project's downloads.
        """
        limits, where = replace(self._long_limits(), timeout_s=timeout_s), copy.files / folder
        if program:
            env = self._environment(copy, program.path)
        else:
            sandbox = self.sandbox(workspace)
            env = self.shell_environment(copy, sandbox, {})
            self._project_tools(workspace, env)
            program = Program(command_prompt(), SHELL_ARGS)
            line = f"{shown[0]} {subprocess.list2cmdline(args)}".strip()
            if is_java(workspace, line):
                where, env = self._isolation.for_java(where, env, [copy.root, sandbox.root])
            args = []
            env["PATH"] = self._isolation.search_path(env["PATH"], _owner(workspace))
            env["SONIO_COMMAND"] = fill_in(line, {**env, **environment})
        del env["CI"]
        env.update({**self._links(workspace, copy), **environment})
        result = self._isolation.run(
            program.path,
            _in_copy([*program.prefix, *args], workspace, copy),
            where,
            env,
            limits,
            sink,
            cancelled,
            attach,
            owner=_owner(workspace),
            network=True,
        )
        self._record(
            new_id(),
            scope,
            "use",
            shown,
            decision="allowed",
            isolation=str(self._isolation.mode),
            exit_code=result.exit_code,
            outcome=result.outcome,
            duration_ms=result.duration_ms,
            output_bytes=result.output_bytes,
            truncated=result.truncated,
        )
        return result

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
            network=True,
        )
        if not done.ok:
            reason = "took too long" if done.outcome == "timed_out" else "failed"
            raise InstallError(f"Installing packages {reason}:\n{done.output(3000).strip()}")
        if result.exists():
            remove_tree(result)
        if new.exists():
            new.rename(result)
        return done.files

    def relay(
        self,
        copy: RunFolder,
        workspace: Path,
        sink: BinaryIO,
        attach: Callable[[Attached], None],
        cancelled: Callable[[], bool],
    ) -> None:
        """Run the part of a tunnel that is in the container of a project, see tunnel.py."""
        limits = Limits(timeout_s=_FOREVER, memory_mb=512, max_processes=4, max_output_bytes=2**62)
        script = copy.home / "relay.py"
        shutil.copyfile(relay.__file__, script)
        python = base_python()
        self._isolation.run(
            python,
            ["-I", "-S", str(script)],
            copy.home,
            self._environment(copy, python),
            limits,
            sink,
            cancelled,
            attach,
            owner=_owner(workspace),
        )

    def turn(self, workspace: Path, cancelled: Callable[[], bool]) -> AbstractContextManager[None]:
        """Keep everything else of a project from running meanwhile."""
        return self._taken(_owner(workspace) if self._isolation.separates else _EVERYTHING, cancelled)

    @contextmanager
    def _taken(self, name: str, cancelled: Callable[[], bool]) -> Iterator[None]:
        turn = self._turns[name]
        while not turn.acquire(timeout=0.2):
            if cancelled():
                raise OperationCancelled("The command was stopped because the run was cancelled.")
        try:
            yield
        finally:
            turn.release()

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
    def _environment(folder: RunFolder | Sandbox, *programs: Path) -> dict[str, str]:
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
