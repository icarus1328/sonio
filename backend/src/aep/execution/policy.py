"""Command policy: which argument lists project code may be run with."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from aep.domain.errors import PolicyViolationError
from aep.execution.paths import resolve_in_workspace

_PYTHON_MODULES = {"pytest", "compileall", "unittest"}
_MAX_ARGS = 64
_MAX_ARG_LENGTH = 2000


_NODE_OPTIONS = {"--test", "--check", "-c", "--test-only", "--no-warnings", "--enable-source-maps"}


@dataclass(frozen=True)
class Program:
    """Something that may be started. `prefix` are arguments that always come first, such as a script of a package."""

    path: Path
    prefix: tuple[str, ...] = ()
    subcommands: tuple[str, ...] | None = None  # None allows everything


@dataclass(frozen=True)
class ApprovedCommand:
    executable: Path
    args: tuple[str, ...]


class CommandPolicy:
    """Allowlist validation. Commands are argument lists, and the platform itself never uses a shell.

    It keeps agents to what makes sense and gives them useful messages. What contains the code is the isolation:
    a program of the project can start others, but only under the same limits.
    """

    def __init__(self, workspace: Path, programs: Mapping[str, Program | Path], folder: str = "") -> None:
        self._folder = resolve_in_workspace(workspace, folder) if folder else workspace
        if not self._folder.is_dir():
            raise PolicyViolationError(f"The folder {folder} does not exist.")
        self._programs = {k: p if isinstance(p, Program) else Program(p) for k, p in programs.items()}

    def check(self, argv: Sequence[str]) -> ApprovedCommand:
        if not argv or len(argv) > _MAX_ARGS or any(len(a) > _MAX_ARG_LENGTH or "\0" in a for a in argv):
            raise PolicyViolationError("The command is empty or too long.")
        name, args = argv[0].lower().removesuffix(".exe").removesuffix(".cmd"), list(argv[1:])
        if name == "pytest" and "python" in self._programs:
            name, args = "python", ["-m", "pytest", *args]
        if name not in self._programs:
            allowed = ", ".join(sorted({*self._programs, *(["pytest"] if "python" in self._programs else [])}))
            raise PolicyViolationError(f"'{argv[0]}' is not an allowed program. Allowed: {allowed}.")
        program = self._programs[name]
        if name == "python":
            self._check_python(args)
        elif name == "node":
            self._check_node(args)
        if program.subcommands is not None:
            first = next((a for a in args if not a.startswith("-")), "")
            if first not in program.subcommands:
                allowed = ", ".join(f"{name} {c}" for c in program.subcommands)
                raise PolicyViolationError(
                    f"'{name} {first}'".replace(" '", "'") + f" is not allowed. Allowed: {allowed}."
                )
        self._check_paths(args)
        return ApprovedCommand(program.path, (*program.prefix, *args))

    def _check_node(self, args: list[str]) -> None:
        script = next((a for a in args if not a.startswith("-")), None)
        options = args[: args.index(script)] if script else args
        for option in options:
            if option not in _NODE_OPTIONS and not option.startswith("--test-"):
                raise PolicyViolationError(f"The Node option {option} is not allowed. Run a script of the project.")
        if "--test" in options:
            return
        if script is None:
            raise PolicyViolationError("Interactive Node is not allowed. Run a script of the project.")
        if not resolve_in_workspace(self._folder, script).is_file():
            raise PolicyViolationError(f"The script {script} does not exist.")

    def _check_python(self, args: list[str]) -> None:
        if not args:
            raise PolicyViolationError("Interactive Python is not allowed. Run a script or a module.")
        if args[0] == "-m":
            module = args[1] if len(args) > 1 else ""
            if module not in _PYTHON_MODULES and not self._is_project_module(module):
                raise PolicyViolationError(f"python -m {module or '<none>'} is not allowed.")
        elif args[0].startswith("-"):
            raise PolicyViolationError(f"The Python option {args[0]} is not allowed. Run a script or a module.")
        else:
            script = resolve_in_workspace(self._folder, args[0])
            if not script.is_file():
                raise PolicyViolationError(f"The script {args[0]} does not exist.")

    def _is_project_module(self, module: str) -> bool:
        if not module or not all(part.isidentifier() for part in module.split(".")):
            return False
        base = self._folder.joinpath(*module.split("."))
        return base.with_suffix(".py").is_file() or (base / "__main__.py").is_file()

    def _check_paths(self, args: list[str]) -> None:
        for arg in args:
            value = arg.split("=", 1)[-1].replace("\\", "/")
            if value.startswith("/") or value[1:3] == ":/" or ".." in value.split("/"):
                raise PolicyViolationError(f"The argument '{arg}' refers to a location outside the project.")


_OUTSIDE = {
    *("gh", "docker", "podman", "ollama", "wsl", "ssh", "scp", "sftp", "ftp"),
    *("winget", "choco", "scoop", "msiexec", "shutdown", "reg", "sc", "schtasks", "runas", "taskkill", "net", "netsh"),
}
_PUBLISHES = re.compile(
    r"\b(git\s+(push|credential\S*|remote)|(npm|pnpm|yarn|cargo|gem|twine|poetry|pub)\s+(publish|login|push|upload|yank)|"
    r"nuget\s+push|mvn\s+(\S+\s+)*deploy)\b",
    re.IGNORECASE,
)


def check_line(line: str) -> None:
    """Refuse commands that act on the computer or on online accounts instead of the project.

    A guard against mistakes of the model with a helpful message, not a boundary: that is the isolation.
    """
    if not line.strip() or len(line) > 8000 or "\0" in line or "\n" in line:
        raise PolicyViolationError("Give one command line, with at most 8000 characters. Join steps with &&.")
    for part in re.split(r"&&|\|\||[&|()]", line):
        words = part.replace('"', " ").split()
        name = re.split(r"[\\/]", words[0])[-1].lower() if words else ""
        if re.sub(r"\.(exe|cmd|bat)$", "", name) in _OUTSIDE:
            raise PolicyViolationError(
                f"'{words[0]}' acts on the computer or on accounts of the developer, which is not yours to change. To "
                "get a missing tool, download a portable version into the folder %SONIO_TOOLS% and unpack it there."
            )
    if found := _PUBLISHES.search(line):
        raise PolicyViolationError(f"'{found[0]}' publishes something or uses accounts. Only the developer does that.")
