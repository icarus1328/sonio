"""Python: installed with pip into an environment of the project, tested with pytest."""

import ast
from pathlib import Path

from aep.execution.policy import Program
from aep.testing.profile import Profile
from aep.testing.programs import find_programs


class PythonToolchain:
    def __init__(self) -> None:
        self.profile = Profile("python", "Python", "python", (".py",), "python -m")

    def detect(self, workspace: Path) -> bool:
        return self._is_python(workspace) or bool(self.parts(workspace))

    @staticmethod
    def _is_package(folder: Path) -> bool:
        return any((folder / m).exists() for m in ("pyproject.toml", "requirements.txt", "setup.py", "setup.cfg"))

    def _is_python(self, folder: Path) -> bool:
        return self._is_package(folder) or any(not f.name.startswith("_aep_") for f in folder.glob("*.py"))

    def parts(self, workspace: Path) -> list[str]:
        """Folders that are Python projects of their own, if the workspace itself is not one.

        Code in them imports its modules as if its folder were the root.
        """
        if self._is_package(workspace):
            return []
        folders = [f for f in workspace.iterdir() if f.is_dir() and not f.name.startswith(".")]
        return sorted(f.name for f in folders if f.name not in ("tests", "node_modules") and self._is_python(f))

    def import_paths(self, workspace: Path) -> list[str]:
        """Folders whose modules are imported directly, besides the workspace: parts, and src/ where it is used."""
        parts = self.parts(workspace)
        sources = [f"{p}/src" if p else "src" for p in ["", *parts]]
        return [*parts, *(s for s in sources if (workspace / s).is_dir())]

    def executables(self, workspace: Path, folder: str = "") -> dict[str, Program]:
        return {"python": Program(workspace / ".venv" / "Scripts" / "python.exe")}

    def programs(self, workspace: Path, files: list[str]) -> dict[str, str]:
        start = self.profile.start
        found = {}
        for module in find_programs(workspace, files):
            base = module.replace(".", "/")
            found[f"{start} {module}"] = f"{base}.py" if f"{base}.py" in files else f"{base}/__main__.py"
        return found


def python_syntax_problem(path: str, content: str) -> str | None:
    try:
        ast.parse(content)
    except SyntaxError as exc:
        line = (content.splitlines() or [""])[min(exc.lineno or 1, content.count("\n") + 1) - 1]
        return f"a syntax error on line {exc.lineno}: {exc.msg}\nThat line is: {line.strip()[:200]}"
    except ValueError as exc:
        return str(exc)
    return None
