"""The shell of one agent: commands whose folder and environment carry over, and programs that keep running.

Every command is a new process in the sandbox of the project, because that is what the isolation offers. What an agent
expects of a shell is kept between them: the folder it changed to and the variables it set. A program in the background,
such as a server under test, runs until the agent stops it or its work ends, and the agent reads its output meanwhile.
"""

import contextlib
import re
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path

from aep.domain.errors import AepError, OperationCancelled, PolicyViolationError
from aep.execution.broker import ExecutionBroker
from aep.execution.paths import resolve_in_workspace
from aep.execution.policy import check_line
from aep.git_integration.repository import GitRepository
from aep.observability.events import Scope
from aep.tools.toolbox import ToolResult

_OUTPUT = 12_000
_VOLATILE = {"SONIO_RC", "ERRORLEVEL", "CMDCMDLINE", "RANDOM", "TIME", "DATE", "CD", "PROMPT", "SONIO_COMMAND", "_"}
_VOLATILE |= {"PWD", "OLDPWD", "SHLVL"}  # what a Unix shell keeps for itself
_SH_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_EXTENSION = {"powershell": "ps1", "bash": "sh"}
_NO_UNIX = "There is no Unix shell here. Use cmd, or give shell=powershell."
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,30}")
_UNKNOWN = "is not recognized as an internal or external command"
_COULD_NOT_START = -1073741502  # 0xC0000142: a library of the program refused to start
_OTHER_SYSTEM = (
    "\n(This is the Windows command prompt. Commands of other systems such as ls, cat, rm, cp, mv and pwd work in "
    "PowerShell: give shell=powershell. grep is findstr here, or the tool search. A file is written with the file "
    "tools, not with a here-document.)"
)
_OTHER_SYSTEM_UNIX = (
    "\n(This is the Windows command prompt. Commands of other systems such as ls, cat, grep, sed, rm, cp and mv, "
    "and here-documents, work in the Unix shell: give shell=bash.)"
)
# `dir` in the command prompt asks Windows for the name of the drive, which code in a container may not read, so it
# only says "Access is denied". Listing the folder itself is allowed, and PowerShell does just that.
_DIR = re.compile(r"(^\s*@?|[&|(]\s*@?)dir(?=$|[\s/])", re.IGNORECASE)
_DIR_SCRIPT = """\
$names = $false; $deep = $false; $all = $false; $paths = @()
foreach ($a in $args) {
  if ($a.StartsWith('/')) {
    foreach ($part in $a.Split('/')) {
      if ($part) {
        switch ($part.Substring(0, 1).ToLower()) { 'b' { $names = $true } 's' { $deep = $true } 'a' { $all = $true } }
      }
    }
  } else { $paths += $a }
}
if ($paths.Count -eq 0) { $paths = @('.') }
try {
  $found = Get-ChildItem -Path $paths -Force:$all -Recurse:$deep -ErrorAction Stop
  if ($names -and $deep) { $found | ForEach-Object { $_.FullName } }
  elseif ($names) { $found | ForEach-Object { $_.Name } }
  else { $found | Out-String -Width 200 }
} catch { Write-Output "File Not Found: $($_.Exception.Message)"; exit 1 }
"""


@dataclass
class _Process:
    command: str
    log: Path
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    ended: str | None = None  # how it ended, once it has
    read: int = 0  # how much of its output the agent has seen


def _lines(command: str, whole: bool = False) -> list[str]:
    """The lines of a command. `whole` keeps the empty ones, which are part of a here-document."""
    every = command.replace("\r\n", "\n").split("\n")
    lines = [line for line in every if line.strip()]
    if not lines:
        raise PolicyViolationError("The command is empty.")
    for line in lines:
        check_line(line)
    return every if whole else lines


def _env_of(file: Path) -> dict[str, str]:
    if not file.is_file():
        return {}
    found = {}
    for line in file.read_text("utf-8", errors="replace").lstrip("﻿").splitlines():
        name, equals, value = line.partition("=")
        if equals and name and not name.startswith("="):
            found[name] = value
    return found


class AgentShell:
    def __init__(
        self,
        broker: ExecutionBroker,
        workspace: Path,
        scope: Scope,
        cancelled: Callable[[], bool],
        key: str,
        keep: Callable[[str], bool] | None,
    ) -> None:
        """`keep` says which files that a command made go into the project. Without it, none do."""
        self._broker = broker
        self._workspace = workspace
        self._scope = scope
        self._cancelled = cancelled
        self._key = key
        self._keep = keep
        self._session = uuid.uuid4().hex  # what its programs write stays between its commands
        self._number = 0
        self._folder = ""  # where the agent is, from the root of the project
        self._variables: dict[str, str] = {}  # what it set
        self._processes: dict[str, _Process] = {}
        self._turn: AbstractContextManager[None] | None = None
        self._lock = threading.Lock()

    # One command

    def run(self, command: str, shell: str = "cmd", seconds: float = 120) -> ToolResult:
        if shell == "bash" and not self.unix:
            return ToolResult(False, _NO_UNIX)
        try:
            lines = _lines(command, shell == "bash")
        except PolicyViolationError as exc:
            return ToolResult(False, exc.message)
        place, root = self._place(), self._broker.sandbox(self._workspace).files
        self._number += 1  # a new file each time: the last one can still be open for a moment
        name = f"run-{self._number}.{_EXTENSION.get(shell, 'cmd')}"
        line = self._script(place / name, lines, shell, place, root)
        for old in [*place.glob("run-*"), place / "before.env", place / "after.env", place / "after.cwd"]:
            if old.name != name:
                with contextlib.suppress(OSError):
                    old.unlink(missing_ok=True)
        result = self._broker.shell(
            self._workspace,
            line,
            self._scope,
            "command",
            lasting=True,
            keep=self._keep,
            timeout_s=seconds,
            cancelled=self._cancelled,
            shown=command,
            in_turn=self._turn is not None,
            session=self._session,
        )
        self._remember(place, root)
        self._adopt_commit()
        output = result.output(_OUTPUT).strip() or "(no output)"
        where = f"\n(now in the folder {self._folder})" if self._folder else ""
        if result.ok:
            return ToolResult(True, output + where)
        other = _OTHER_SYSTEM_UNIX if self.unix else _OTHER_SYSTEM
        if shell == "cmd" and _UNKNOWN in output:
            output += other
        if result.exit_code == _COULD_NOT_START:
            output += (
                "\n(The program could not start in this closed-off place. That happens to the Unix tools that come "
                "with Git for Windows, such as bash, sh, ls, cat, grep and sed." + other[2:]
            )
        if result.outcome == "timed_out":
            end = (
                f"stopped after {seconds:.0f} seconds. Give more with `seconds`, or use start_process for a program "
                "that keeps running, such as a server"
            )
        else:
            end = f"exit code {result.exit_code}"
        return ToolResult(False, f"{output}\n({end}){where}")

    def _adopt_commit(self) -> None:
        """If the agent made a commit in its copy, make the same one in the project, with its message.

        The commit of the copy itself is not taken over: nothing that code in a container did to a repository is
        trusted. Its files are read one by one and committed here, so the commit holds what the agent staged and
        nothing else.
        """
        if self._keep is None:
            return
        sandbox = self._broker.sandbox(self._workspace)
        commit = sandbox.agent_commit()
        if commit is None:
            return
        repository = GitRepository(self._workspace)
        # Exactly what the agent committed, built again from the files it stored. What it left out stays uncommitted.
        files = sandbox.committed(commit.tree, repository.files_of) if commit.tree else None
        before = repository.files_of("HEAD") or {}
        removed = before.keys() - (files or {}).keys()
        changed = {path for path, entry in (files or {}).items() if before.get(path) != entry} | removed
        if files is not None and all(self._keep(path) for path in changed):
            if repository.commit_exactly(commit.message, commit.tree or "", files, lambda n: sandbox.stored(n, "blob")):
                for path in removed:  # what it removed with the commit is gone here as well
                    try:
                        resolve_in_workspace(self._workspace, path).unlink(missing_ok=True)
                    except (OSError, PolicyViolationError):
                        pass
                return
        repository.commit_all(commit.message)  # it could not be read, for example after `git gc`: everything then

    @property
    def unix(self) -> bool:
        """Whether the agent can ask for a Unix shell."""
        return self._broker.unix_shell(self._workspace) is not None

    def _place(self) -> Path:
        place = self._broker.sandbox(self._workspace).home / "sonio" / self._key
        place.mkdir(parents=True, exist_ok=True)
        return place

    def _script(self, file: Path, lines: list[str], shell: str, place: Path, root: Path) -> str:
        """Write the command as a script that restores what earlier commands left and records what this one leaves."""
        # The command starts in the root of the project. A path from there needs no right to look at the folders
        # above it, which code in a container does not have.
        here = self._folder.replace("/", "\\")
        if shell == "powershell":

            def quoted(text: object) -> str:
                return "'" + str(text).replace("'", "''") + "'"

            names = 'Get-ChildItem Env: | ForEach-Object { "$($_.Name)=$($_.Value)" }'
            save = f"{names} | Set-Content -Encoding UTF8 -LiteralPath "
            text = [
                *(f"$env:{name} = {quoted(value)}" for name, value in self._variables.items()),
                *([f"Set-Location -LiteralPath {quoted(here)}"] if here else []),
                save + quoted(place / "before.env"),
                "$global:LASTEXITCODE = 0",
                *lines,
                "$sonioOk = $?",
                "$sonioCode = if ($LASTEXITCODE) { $LASTEXITCODE } elseif ($sonioOk) { 0 } else { 1 }",
                f"(Get-Location).Path | Set-Content -Encoding UTF8 -LiteralPath {quoted(place / 'after.cwd')}",
                save + quoted(place / "after.env"),
                "exit $sonioCode",
            ]
            file.write_text("\r\n".join(text) + "\r\n", "utf-8-sig")
            return f'powershell -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{file}"'
        if shell == "bash":

            def single(text: object) -> str:
                return "'" + str(text).replace("'", "'\\''") + "'"

            def path(file: Path | str) -> str:
                return single(str(file).replace("\\", "/"))

            text = [
                *(f"export {n}={single(v)}" for n, v in self._variables.items() if _SH_NAME.fullmatch(n)),
                *([f"cd {path(here)}"] if here else []),
                f"env > {path(place / 'before.env')}",
                # At the end of the shell, however it ends: also after `exit` and `set -e`.
                f"sonio_end() {{ sonio_rc=$?; pwd > {path(place / 'after.cwd')}; env > {path(place / 'after.env')}; "
                "exit $sonio_rc; }",
                "trap sonio_end EXIT",
                *lines,
            ]
            file.write_bytes(("\n".join(text) + "\n").encode("utf-8"))
            return f'"{self._broker.unix_shell(self._workspace)}" sh "{file}"'
        if any(_DIR.search(line) for line in lines):
            helper = place / "dir.ps1"
            helper.write_text(_DIR_SCRIPT, "utf-8-sig")
            listing = f'powershell -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{helper}"'
            lines = [_DIR.sub(lambda m: m[1] + listing, line) for line in lines]
        text = [
            "@echo off",
            *(f'set "{name}={value.replace("%", "%%")}"' for name, value in self._variables.items()),
            *([f'cd "{here}"'] if here else []),
            f'set > "{place}\\before.env"',
            *lines,
            "set SONIO_RC=%ERRORLEVEL%",
            f'cd > "{place}\\after.cwd"',
            f'set > "{place}\\after.env"',
            "exit /b %SONIO_RC%",
        ]
        file.write_text("\r\n".join(text) + "\r\n", "mbcs", errors="replace")
        return f'call "{file}"'

    def _remember(self, place: Path, root: Path) -> None:
        before, after = _env_of(place / "before.env"), _env_of(place / "after.env")
        if not after:
            return  # it was stopped or ended the shell itself: what it left is unknown
        for name, value in after.items():
            if before.get(name) != value and name.upper() not in _VOLATILE:
                self._variables[name] = value
        folder = (place / "after.cwd").read_text("utf-8", errors="replace").lstrip("﻿").strip()
        with contextlib.suppress(ValueError):
            self._folder = Path(folder).resolve().relative_to(root.resolve()).as_posix().strip(".")

    # Programs that keep running

    def start(self, name: str, command: str, shell: str = "cmd") -> ToolResult:
        if not _NAME.fullmatch(name):
            return ToolResult(False, "Give the program a short name of letters, digits, - and _.")
        if shell == "bash" and not self.unix:
            return ToolResult(False, _NO_UNIX)
        try:
            lines = _lines(command, shell == "bash")
        except PolicyViolationError as exc:
            return ToolResult(False, exc.message)
        with self._lock:
            old = self._processes.get(name)
            if old and old.ended is None:
                return ToolResult(False, f"{name} is running already. Stop it first, or choose another name.")
            place, root = self._place(), self._broker.sandbox(self._workspace).files
            log = place / f"{name}.log"
            log.write_bytes(b"")
            extension = _EXTENSION.get(shell, "cmd")
            inner = self._script(place / f"{name}.{extension}", lines, shell, place, root)
            outer = place / f"{name}-start.cmd"
            outer.write_text(f'@echo off\r\n{inner} > "{log}" 2>&1\r\n', "mbcs", errors="replace")
            process = self._processes[name] = _Process(command, log)
            if self._turn is None:  # from now on this agent's commands run beside its programs
                self._turn = self._broker.turn(self._workspace, self._cancelled)
                self._turn.__enter__()
                self._broker.sandbox(self._workspace).prepare()
            process.thread = threading.Thread(
                target=self._serve, args=(process, f'call "{outer}"'), daemon=True, name=f"process-{name}"
            )
            process.thread.start()
        end = time.monotonic() + 15  # until it prints something or ends, and a moment more for the rest
        while time.monotonic() < end and process.ended is None and not log.stat().st_size:
            time.sleep(0.2)
        time.sleep(1)
        return self.read(name, started=True)

    def _serve(self, process: _Process, line: str) -> None:
        try:
            result = self._broker.shell(
                self._workspace,
                line,
                self._scope,
                "process",
                lasting=True,
                cancelled=lambda: process.stop.is_set() or self._cancelled(),
                shown=process.command,
                in_turn=True,
                forever=True,
                session=self._session,
            )
            process.ended = (
                "It was stopped." if process.stop.is_set() else f"It ended with exit code {result.exit_code}."
            )
        except OperationCancelled:
            process.ended = "It was stopped."
        except AepError as exc:
            process.ended = f"It could not run: {exc.message}"
        except Exception as exc:  # noqa: BLE001 - the agent has to learn that its program is gone
            process.ended = f"It could not run: {type(exc).__name__}: {exc}"

    def read(self, name: str, started: bool = False) -> ToolResult:
        process = self._processes.get(name)
        if process is None:
            known = ", ".join(self._processes) or "none"
            return ToolResult(False, f"There is no program '{name}'. Started: {known}.")
        text = process.log.read_text("utf-8", errors="replace").replace("\r\n", "\n") if process.log.is_file() else ""
        new, process.read = text[process.read :], len(text)
        if len(new) > _OUTPUT:
            new = f"... [{len(new) - _OUTPUT} characters before this are left out]\n{new[-_OUTPUT:]}"
        state = process.ended or "It is running."
        first = f"Started {name}. " if started else ""
        return ToolResult(process.ended is None or not started, f"{first}{state}\n{new.strip() or '(no new output)'}")

    def stop(self, name: str) -> ToolResult:
        process = self._processes.get(name)
        if process is None:
            return ToolResult(False, f"There is no program '{name}'.")
        self._end(process)
        result = self.read(name)
        self._release()
        return ToolResult(True, result.text)

    def running(self) -> list[str]:
        return [name for name, p in self._processes.items() if p.ended is None]

    def _end(self, process: _Process) -> None:
        process.stop.set()
        if process.thread:
            process.thread.join(30)
        process.ended = process.ended or "It was stopped."

    def _release(self) -> None:
        with self._lock:
            if self._turn is not None and not self.running():
                self._turn.__exit__(None, None, None)
                self._turn = None

    def close(self) -> None:
        """End every program of the agent. Called when its work ends, however it ends."""
        for process in self._processes.values():
            if process.ended is None:
                self._end(process)
        self._release()
