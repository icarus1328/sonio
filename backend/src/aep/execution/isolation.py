"""Windows process isolation without administrator rights: an AppContainer, a Job Object, and nothing else.

Enforced by the operating system: code opens only its own folder, the project it belongs to (reading) and installed
programs. It cannot open the user's files, stored sign-ins, the folders of other projects, or anything that listens on
this computer, and it has the internet only when asked for. Memory and processes are bounded, and a run ends with its
whole process tree.

The developer can allow weaker modes explicitly. A low-integrity token only prevents writing elsewhere, and job-only
restricts nothing but resources.
"""

import contextlib
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from aep.domain.errors import IsolationUnavailableError
from aep.execution import appcontainer
from aep.execution.access import ALL_CONTAINERS, Programs, current_user_sid, grant, java_home, may_read, show_existence
from aep.execution.drive import Drive

_LOW, MEDIUM = 0x1000, 0x2000


def integrity_level(path: Path) -> int | None:
    """The explicit integrity label of a file, or None if it has none (which Windows treats as medium)."""
    import win32security

    label = win32security.LABEL_SECURITY_INFORMATION
    descriptor = win32security.GetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, label)
    acl = descriptor.GetSecurityDescriptorSacl()
    if acl is None or not acl.GetAceCount():
        return None
    sid = acl.GetAce(0)[-1]
    return int(sid.GetSubAuthority(sid.GetSubAuthorityCount() - 1))


class IsolationMode(StrEnum):
    CONTAINER = "container"
    LOW_INTEGRITY = "low-integrity"
    JOB_ONLY = "job-only"


@dataclass(frozen=True)
class Limits:
    timeout_s: float
    memory_mb: int
    max_processes: int
    max_output_bytes: int


@dataclass(frozen=True)
class ProcessResult:
    exit_code: int
    outcome: str  # exited | timed_out | cancelled
    duration_ms: int
    output_bytes: int
    truncated: bool


class Attached:
    """A running process that somebody uses: it gets input, and shows which processes belong to it."""

    def __init__(self, writer: Any, job: Any) -> None:
        self._writer, self._job = writer, job
        self._lock = threading.Lock()
        self._open = True

    def send(self, data: bytes) -> None:
        import pywintypes
        import win32file

        with self._lock:
            if self._open:
                with contextlib.suppress(pywintypes.error):  # it no longer reads
                    win32file.WriteFile(self._writer, data)

    def processes(self) -> set[int]:
        import win32job

        with self._lock:
            if not self._open:
                return set()
            return set(win32job.QueryInformationJobObject(self._job, win32job.JobObjectBasicProcessIdList))

    def close(self) -> None:
        """Afterwards nothing is sent any more. The process has ended, so that no sender is waiting for it."""
        with self._lock:
            self._open = False
            self._writer.Close()


class Isolation(Protocol):
    """`owner` is whom code belongs to. Code of different owners is separated if `separates` is set."""

    mode: IsolationMode
    separates: bool

    def open(self, folder: Path, owner: str) -> None: ...
    def share(self, folder: Path, owner: str) -> None: ...
    def protect(self, folder: Path) -> None: ...
    def forget(self, owner: str) -> None: ...
    def search_path(self, path: str, owner: str) -> str: ...
    def for_java(self, cwd: Path, env: Mapping[str, str], folders: Sequence[Path]) -> tuple[Path, dict[str, str]]: ...
    def close(self) -> None: ...

    def run(
        self,
        executable: Path,
        args: Sequence[str],
        cwd: Path,
        env: Mapping[str, str],
        limits: Limits,
        sink: BinaryIO,
        cancelled: Callable[[], bool],
        attach: Callable[[Attached], None] | None = None,
        *,
        owner: str,
        network: bool = False,
    ) -> ProcessResult: ...


class WindowsIsolation:
    """`platform` is the folder of the platform itself, and `programs` one in it for copies of installed programs."""

    def __init__(self, mode: IsolationMode, platform: Path, programs: Path) -> None:
        if sys.platform != "win32":
            raise IsolationUnavailableError("Windows process isolation requires Windows.")
        self.mode = mode
        self.separates = mode is IsolationMode.CONTAINER
        self._platform = platform
        self._programs = Programs(programs, platform / "tools")
        self._drive = Drive(platform)
        self._sids: dict[str, str] = {}
        # Handles are inheritable while a process is being created; serialise so none leaks into another child.
        self._create_lock = threading.Lock()

    def _sid(self, owner: str) -> str:
        if owner not in self._sids:
            self._sids[owner] = appcontainer.register(f"sonio.{owner}")
        return self._sids[owner]

    def open(self, folder: Path, owner: str) -> None:
        """Let confined code of an owner write to an empty folder."""
        if self.mode is IsolationMode.CONTAINER:
            grant(folder, self._sid(owner), "M")
            if folder.is_relative_to(self._platform):
                for parent in folder.parents:
                    show_existence(parent)
                    if parent == self._platform:
                        break
        elif self.mode is IsolationMode.LOW_INTEGRITY:
            self._label(folder, "L")

    def share(self, folder: Path, owner: str) -> None:
        """Let confined code of an owner read a folder, such as installed packages. Other modes allow that anyway."""
        if self.mode is IsolationMode.CONTAINER and not may_read(folder, self._sid(owner)):
            grant(folder, self._sid(owner), "RX")

    def forget(self, owner: str) -> None:
        if self.mode is IsolationMode.CONTAINER:
            self._sids.pop(owner, None)
            appcontainer.unregister(f"sonio.{owner}")

    def protect(self, folder: Path) -> None:
        """Make sure that confined code cannot write to a folder. Earlier versions let it write to projects."""
        if self.mode is not IsolationMode.JOB_ONLY and integrity_level(folder) == _LOW:
            self._label(folder, "M")

    @staticmethod
    def _label(path: Path, level: str) -> None:
        # Setting a label needs more than the "Modify" right that folders outside the user profile usually give.
        # /T also relabels files that already exist.
        steps = [
            ["/grant", f"*{current_user_sid()}:(OI)(CI)F", "/Q"],
            ["/setintegritylevel", f"(OI)(CI){level}", "/T", "/C", "/Q"],
        ]
        for step in steps:
            done = subprocess.run(["icacls", str(path), *step], capture_output=True, text=True, timeout=600)
            if done.returncode != 0:
                detail = (done.stderr or done.stdout).strip()
                raise IsolationUnavailableError(f"Could not set permissions on {path}: {detail}")
        # icacls can report success although it changed nothing, so look at the result.
        if integrity_level(path) != {"L": _LOW, "M": MEDIUM}[level]:
            raise IsolationUnavailableError(f"Windows did not apply the integrity label to {path}.")

    def run(
        self,
        executable: Path,
        args: Sequence[str],
        cwd: Path,
        env: Mapping[str, str],
        limits: Limits,
        sink: BinaryIO,
        cancelled: Callable[[], bool],
        attach: Callable[[Attached], None] | None = None,
        *,
        owner: str,
        network: bool = False,
    ) -> ProcessResult:
        import win32event
        import win32process

        sid = None
        if self.mode is IsolationMode.CONTAINER:
            sid = self._sid(owner)
            executable = Path(self._programs.reachable(str(executable), sid))
            if not may_read(executable, sid, ALL_CONTAINERS):
                raise IsolationUnavailableError(
                    f"Confined code may not open {executable}. Install the program for all users, in C:\\Program Files."
                )
            args = [self._programs.reachable(a, sid) for a in args]
            env = self._in_container(env, sid)
            # Windows sets the folder for temporary files of a container to this one, whatever TEMP says, and does
            # not make it. Without it programs put their temporary files into the folder they run in: the project.
            if local := env.get("LOCALAPPDATA"):
                with contextlib.suppress(OSError):
                    (Path(local) / "Packages" / f"sonio.{owner}" / "AC" / "Temp").mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        job = _create_job(limits)
        with self._create_lock:
            process, reader, writer = self._spawn(executable, args, cwd, env, job, attach is not None, sid, network)
        attached = Attached(writer, job) if writer else None
        if attach and attached:
            attach(attached)
        pump = _OutputPump(reader, sink, limits.max_output_bytes)
        pump.start()
        outcome = "exited"
        try:
            while win32event.WaitForSingleObject(process, 100) == win32event.WAIT_TIMEOUT:
                if cancelled():
                    outcome = "cancelled"
                elif time.monotonic() - started > limits.timeout_s:
                    outcome = "timed_out"
                else:
                    continue
                break
        finally:
            # Also ends children that outlive the main process, which would otherwise hold the pipe open.
            _terminate(job)
            if attached:
                attached.close()
            win32event.WaitForSingleObject(process, 5000)
            pump.join(5)
        return ProcessResult(
            exit_code=win32process.GetExitCodeProcess(process),
            outcome=outcome,
            duration_ms=int((time.monotonic() - started) * 1000),
            output_bytes=pump.total,
            truncated=pump.truncated,
        )

    def search_path(self, path: str, owner: str) -> str:
        """Places from which code can start the programs in a search path."""
        return self._search_path(path, self._sid(owner)) if self.mode is IsolationMode.CONTAINER else path

    def for_java(self, cwd: Path, env: Mapping[str, str], folders: Sequence[Path]) -> tuple[Path, dict[str, str]]:
        """The working directory and variables with which Java works in a container. `folders` are those it uses."""
        if self.mode is not IsolationMode.CONTAINER or not cwd.is_relative_to(self._platform):
            return cwd, dict(env)
        installed, copied = java_home(), self._programs.java()
        for folder in (*folders, Path(copied or cwd)):
            self._drive.allow(folder)
        changed = {k: v.replace(str(installed), copied) if copied else v for k, v in env.items()}
        return Path(self._drive.through(str(cwd))), {k: self._drive.through(v) for k, v in changed.items()}

    def close(self) -> None:
        self._drive.close()

    def _search_path(self, path: str, sid: str) -> str:
        return ";".join(dict.fromkeys(self._programs.reachable(p, sid) for p in path.split(";") if p))

    def _in_container(self, env: Mapping[str, str], sid: str) -> dict[str, str]:
        helpers = self._programs.helpers()
        node = f'--preserve-symlinks --preserve-symlinks-main --require "{(helpers / "node_paths.cjs").as_posix()}"'
        return {
            **env,
            "PATH": self._search_path(env.get("PATH", ""), sid),
            "NODE_OPTIONS": f"{env.get('NODE_OPTIONS', '')} {node}".strip(),
            "PYTHONPATH": ";".join(filter(None, [env.get("PYTHONPATH"), str(helpers)])),
        }

    def _spawn(
        self,
        executable: Path,
        args: Sequence[str],
        cwd: Path,
        env: Mapping[str, str],
        job: Any,
        takes_input: bool,
        sid: str | None,
        network: bool,
    ) -> tuple[Any, Any, Any]:
        import pywintypes
        import win32api
        import win32con
        import win32file
        import win32pipe
        import win32process
        import win32security

        inherit = win32security.SECURITY_ATTRIBUTES()
        inherit.bInheritHandle = True
        reader, writer = win32pipe.CreatePipe(inherit, 0)
        win32api.SetHandleInformation(reader, win32con.HANDLE_FLAG_INHERIT, 0)
        keyboard = None
        if takes_input:
            source, keyboard = win32pipe.CreatePipe(inherit, 2**20)  # room, so that sending never has to wait
            win32api.SetHandleInformation(keyboard, win32con.HANDLE_FLAG_INHERIT, 0)
        else:
            source = win32file.CreateFile("NUL", win32con.GENERIC_READ, 3, inherit, win32con.OPEN_EXISTING, 0, None)
        if sid:
            try:
                process, thread = appcontainer.create_process(
                    sid, executable, args, cwd, env, (int(source), int(writer)), network=network
                )
            except IsolationUnavailableError:
                reader.Close()
                raise
            finally:
                writer.Close()
                source.Close()
            return self._confine(job, pywintypes.HANDLE(process), pywintypes.HANDLE(thread)), reader, keyboard
        startup = win32process.STARTUPINFO()
        startup.dwFlags = win32con.STARTF_USESTDHANDLES
        startup.hStdInput, startup.hStdOutput, startup.hStdError = source, writer, writer
        flags = win32con.CREATE_SUSPENDED | win32con.CREATE_NO_WINDOW | win32con.CREATE_UNICODE_ENVIRONMENT
        command = subprocess.list2cmdline([str(executable), *args])
        try:
            process, thread, _, _ = win32process.CreateProcessAsUser(
                self._token(), str(executable), command, None, None, True, flags, dict(env), str(cwd), startup
            )
        except pywintypes.error as exc:
            reader.Close()
            raise IsolationUnavailableError(f"Could not start {executable.name}: {exc.strerror}") from exc
        finally:
            writer.Close()
            source.Close()
        return self._confine(job, process, thread), reader, keyboard

    @staticmethod
    def _confine(job: Any, process: Any, thread: Any) -> Any:
        """Put a suspended process into its job before it runs."""
        import pywintypes
        import win32job
        import win32process

        try:
            win32job.AssignProcessToJobObject(job, process)
        except pywintypes.error as exc:
            win32process.TerminateProcess(process, 1)
            raise IsolationUnavailableError(f"Could not confine the process: {exc.strerror}") from exc
        win32process.ResumeThread(thread)
        return process

    def _token(self) -> Any:
        import ntsecuritycon
        import win32api
        import win32con
        import win32security

        access = (
            win32con.TOKEN_DUPLICATE
            | win32con.TOKEN_QUERY
            | win32con.TOKEN_ADJUST_DEFAULT
            | win32con.TOKEN_ASSIGN_PRIMARY
        )
        own = win32security.OpenProcessToken(win32api.GetCurrentProcess(), access)
        token = win32security.DuplicateTokenEx(
            own, win32security.SecurityImpersonation, win32con.MAXIMUM_ALLOWED, win32security.TokenPrimary
        )
        if self.mode is IsolationMode.LOW_INTEGRITY:
            low = win32security.ConvertStringSidToSid("S-1-16-4096")
            win32security.SetTokenInformation(
                token, win32security.TokenIntegrityLevel, (low, ntsecuritycon.SE_GROUP_INTEGRITY)
            )
        return token


def _create_job(limits: Limits) -> Any:
    import win32job

    job = win32job.CreateJobObject(None, "")
    info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    info["BasicLimitInformation"]["LimitFlags"] = (
        win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        | win32job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        | win32job.JOB_OBJECT_LIMIT_JOB_MEMORY
        | win32job.JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
    )
    info["BasicLimitInformation"]["ActiveProcessLimit"] = limits.max_processes
    info["JobMemoryLimit"] = limits.memory_mb * 2**20
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
    # Deny clipboard, desktop and shutdown access.
    win32job.SetInformationJobObject(job, win32job.JobObjectBasicUIRestrictions, {"UIRestrictionsClass": 0xFF})
    return job


def _terminate(job: Any) -> None:
    import pywintypes
    import win32job

    with contextlib.suppress(pywintypes.error):  # everything already exited
        win32job.TerminateJobObject(job, 1)


class _OutputPump(threading.Thread):
    """Copies process output to the sink. Keeps draining past the limit so the process never blocks."""

    def __init__(self, reader: Any, sink: BinaryIO, limit: int) -> None:
        super().__init__(daemon=True, name="output-pump")
        self._reader, self._sink, self._limit = reader, sink, limit
        self.total = 0
        self.truncated = False

    def run(self) -> None:
        import pywintypes
        import win32file

        try:
            while True:
                _, chunk = win32file.ReadFile(self._reader, 65536)
                room = self._limit - self.total
                self.total += len(chunk)
                if room > 0:
                    self._sink.write(chunk[:room])
                    self._sink.flush()
                if self.total > self._limit:
                    self.truncated = True
        except pywintypes.error:
            pass  # broken pipe: all writers have exited
        finally:
            self._reader.Close()
