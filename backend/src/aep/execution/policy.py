"""Command policy: which argument lists project code may be run with."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from aep.domain.errors import PolicyViolationError
from aep.execution.paths import resolve_in_workspace

_PYTHON_MODULES = {"pytest", "compileall", "unittest"}
_MAX_ARGS = 64
_MAX_ARG_LENGTH = 2000


@dataclass(frozen=True)
class ApprovedCommand:
    executable: Path
    args: tuple[str, ...]


class CommandPolicy:
    """Allowlist validation. Commands are argument lists; no shell is ever involved."""

    def __init__(self, workspace: Path, executables: dict[str, Path]) -> None:
        self._workspace = workspace
        self._executables = executables

    def check(self, argv: Sequence[str]) -> ApprovedCommand:
        if not argv or len(argv) > _MAX_ARGS or any(len(a) > _MAX_ARG_LENGTH or "\0" in a for a in argv):
            raise PolicyViolationError("The command is empty or too long.")
        name, args = argv[0].lower().removesuffix(".exe"), list(argv[1:])
        if name == "pytest":
            name, args = "python", ["-m", "pytest", *args]
        if name not in self._executables:
            allowed = ", ".join(sorted({*self._executables, "pytest"}))
            raise PolicyViolationError(f"'{argv[0]}' is not an allowed program. Allowed: {allowed}.")
        if name == "python":
            self._check_python(args)
        self._check_paths(args)
        return ApprovedCommand(self._executables[name], tuple(args))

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
            script = resolve_in_workspace(self._workspace, args[0])
            if not script.is_file():
                raise PolicyViolationError(f"The script {args[0]} does not exist.")

    def _is_project_module(self, module: str) -> bool:
        if not module or not all(part.isidentifier() for part in module.split(".")):
            return False
        base = self._workspace.joinpath(*module.split("."))
        return base.with_suffix(".py").is_file() or (base / "__main__.py").is_file()

    def _check_paths(self, args: list[str]) -> None:
        for arg in args:
            value = arg.split("=", 1)[-1].replace("\\", "/")
            if value.startswith("/") or value[1:3] == ":/" or ".." in value.split("/"):
                raise PolicyViolationError(f"The argument '{arg}' refers to a location outside the project.")
