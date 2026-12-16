"""Windows process isolation: a low-integrity token plus a Job Object, without administrator rights.

Enforced by the operating system: no writes outside locations labelled low integrity, bounded memory and process
count, and termination of the whole process tree. Not enforced: reading files the user can read, and network use.
In job-only mode, which the developer has to allow explicitly, writes are not restricted either.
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

_LOW, MEDIUM = 0x1000, 0x2000


def current_user_sid() -> str:
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    user, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
    return str(win32security.ConvertSidToStringSid(user))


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


class Isolation(Protocol):
    mode: IsolationMode

    def open(self, folder: Path) -> None: ...
    def protect(self, folder: Path) -> None: ...

    def run(
        self,
        executable: Path,
        args: Sequence[str],
        cwd: Path,
        env: Mapping[str, str],
        limits: Limits,
        sink: BinaryIO,
        cancelled: Callable[[], bool],
    ) -> ProcessResult: ...


class WindowsIsolation:
    def __init__(self, mode: IsolationMode = IsolationMode.LOW_INTEGRITY) -> None:
        if sys.platform != "win32":
            raise IsolationUnavailableError("Windows process isolation requires Windows.")
        self.mode = mode
        # Handles are inheritable while a process is being created; serialise so none leaks into another child.
        self._create_lock = threading.Lock()

    def open(self, folder: Path) -> None:
        """Let confined code write to an empty folder."""
        if self.mode is IsolationMode.LOW_INTEGRITY:
            self._label(folder, "L")

    def protect(self, folder: Path) -> None:
        """Make sure that confined code cannot write to a folder. Earlier versions let it write to projects."""
        if self.mode is IsolationMode.LOW_INTEGRITY and integrity_level(folder) == _LOW:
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
    ) -> ProcessResult:
        import win32event
        import win32process

        started = time.monotonic()
        job = _create_job(limits)
        with self._create_lock:
            process, reader = self._spawn(executable, args, cwd, env, job)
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
            win32event.WaitForSingleObject(process, 5000)
            pump.join(5)
        return ProcessResult(
            exit_code=win32process.GetExitCodeProcess(process),
            outcome=outcome,
            duration_ms=int((time.monotonic() - started) * 1000),
            output_bytes=pump.total,
            truncated=pump.truncated,
        )

    def _spawn(
        self, executable: Path, args: Sequence[str], cwd: Path, env: Mapping[str, str], job: Any
    ) -> tuple[Any, Any]:
        import pywintypes
        import win32api
        import win32con
        import win32file
        import win32job
        import win32pipe
        import win32process
        import win32security

        inherit = win32security.SECURITY_ATTRIBUTES()
        inherit.bInheritHandle = True
        reader, writer = win32pipe.CreatePipe(inherit, 0)
        win32api.SetHandleInformation(reader, win32con.HANDLE_FLAG_INHERIT, 0)
        nul = win32file.CreateFile("NUL", win32con.GENERIC_READ, 3, inherit, win32con.OPEN_EXISTING, 0, None)
        startup = win32process.STARTUPINFO()
        startup.dwFlags = win32con.STARTF_USESTDHANDLES
        startup.hStdInput, startup.hStdOutput, startup.hStdError = nul, writer, writer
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
            nul.Close()
        try:
            win32job.AssignProcessToJobObject(job, process)
        except pywintypes.error as exc:
            win32process.TerminateProcess(process, 1)
            raise IsolationUnavailableError(f"Could not confine the process: {exc.strerror}") from exc
        win32process.ResumeThread(thread)
        return process, reader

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
