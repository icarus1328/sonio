"""Toolchains: how a kind of project is scaffolded, installed, built and tested."""

import re
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from aep.config import REPO_ROOT
from aep.domain.errors import AepError, InvalidInputError


class ToolchainError(AepError):
    code = "toolchain_error"


class Toolchain(Protocol):
    name: str
    description: str
    acceptance_dir: str

    def detect(self, workspace: Path) -> bool: ...
    def scaffold(self, workspace: Path, title: str) -> None: ...
    def parts(self, workspace: Path) -> list[str]: ...
    def import_paths(self, workspace: Path) -> list[str]: ...
    def declared_packages(self, workspace: Path) -> list[str]: ...
    def unapproved(self, packages: Sequence[str]) -> list[str]: ...
    def declare(self, workspace: Path, packages: Sequence[str]) -> None: ...
    def install(self, workspace: Path, packages: Sequence[str]) -> str: ...
    def executables(self, workspace: Path) -> dict[str, Path]: ...
    def build_command(self, workspace: Path) -> list[str]: ...
    def test_command(self, junit: str, paths: Sequence[str] = ()) -> list[str]: ...


_PYPROJECT = """\
[project]
name = "{name}"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = []

[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["."]
addopts = "--import-mode=importlib"
"""
_REQUIREMENT = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[A-Za-z0-9,._-]+\])?\s*([<>=!~][<>=!~0-9A-Za-z.,*+ -]*)?$")


def normalise(package: str) -> str:
    return re.sub(r"[-_.]+", "-", re.split(r"[\[<>=!~; ]", package.strip(), maxsplit=1)[0]).lower()


@dataclass
class PythonToolchain:
    name: str = "python"
    description: str = "Python package with pytest (standard library, FastAPI, SQLAlchemy, SQLite and similar)"
    acceptance_dir: str = "tests/acceptance"
    approved_file: Path = REPO_ROOT / "shared" / "approved-python-packages.txt"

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

    def scaffold(self, workspace: Path, title: str) -> None:
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "project"
        files = {
            "pyproject.toml": _PYPROJECT.format(name=slug),
            ".gitignore": ".venv/\n.aep/\n__pycache__/\n*.pyc\n.pytest_cache/\n.env\n*.db\n",
            "README.md": f"# {title}\n",
        }
        for path, content in files.items():
            if not (workspace / path).exists():
                (workspace / path).write_text(content, "utf-8", newline="\n")

    def import_paths(self, workspace: Path) -> list[str]:
        """Folders whose modules are imported directly, besides the workspace: parts, and src/ where it is used."""
        parts = self.parts(workspace)
        sources = [f"{p}/src" if p else "src" for p in ["", *parts]]
        return [*parts, *(s for s in sources if (workspace / s).is_dir())]

    def declared_packages(self, workspace: Path) -> list[str]:
        folders = [workspace, *(workspace / p for p in self.parts(workspace))]
        return list(dict.fromkeys(p for f in folders for p in self._declared_in(f)))

    @staticmethod
    def _declared_in(workspace: Path) -> list[str]:
        found: list[str] = []
        pyproject = workspace / "pyproject.toml"
        if pyproject.is_file():
            try:
                data = tomllib.loads(pyproject.read_text("utf-8"))
            except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
                raise ToolchainError(f"{pyproject} is not valid: {exc}") from exc
            found += data.get("project", {}).get("dependencies", [])
        requirements = workspace / "requirements.txt"
        if requirements.is_file():
            for line in requirements.read_text("utf-8", errors="replace").splitlines():
                line = line.split("#", 1)[0].strip()
                if line and not line.startswith("-"):
                    found.append(line.split(";", 1)[0].strip())
        return list(dict.fromkeys(found))

    def unapproved(self, packages: Sequence[str]) -> list[str]:
        lines = self.approved_file.read_text("utf-8").splitlines()
        approved = {normalise(x) for x in lines if x.strip() and not x.startswith("#")}
        return [p for p in packages if normalise(p) not in approved]

    def declare(self, workspace: Path, packages: Sequence[str]) -> None:
        """Add packages to the generated pyproject.toml, so the project installs elsewhere too."""
        declared = self.declared_packages(workspace)
        known = {normalise(p) for p in declared}
        new = [p for p in packages if normalise(p) not in known and normalise(p) != "pytest"]
        path = workspace / "pyproject.toml"
        text = path.read_text("utf-8") if path.is_file() else ""
        if new and "dependencies = []" in text:
            listed = ", ".join(f'"{p}"' for p in new)
            path.write_text(text.replace("dependencies = []", f"dependencies = [{listed}]"), "utf-8", newline="\n")

    def install(self, workspace: Path, packages: Sequence[str]) -> str:
        """Create the project's environment. Runs trusted tools only: wheels execute no code on install."""
        for package in packages:
            if not _REQUIREMENT.match(package):
                raise InvalidInputError(f"'{package}' is not a plain package requirement.")
        python = workspace / ".venv" / "Scripts" / "python.exe"
        log = ""
        if not python.exists():
            base = getattr(sys, "_base_executable", sys.executable)
            log += self._trusted([base, "-m", "venv", "--without-pip", str(workspace / ".venv")], workspace)
        # The platform's own pip installs into the project: much faster than giving each project a pip.
        pip = [sys.executable, "-I", "-m", "pip", "--python", str(python), "install"]
        pip += ["--disable-pip-version-check", "--no-input"]
        wanted = list(dict.fromkeys(["pytest", "tzdata", *packages]))
        return log + self._trusted([*pip, "--only-binary", ":all:", *wanted], workspace)

    @staticmethod
    def _trusted(argv: list[str], workspace: Path) -> str:
        # cwd is the parent so files in the project cannot shadow modules that Python imports.
        done = subprocess.run(
            argv,
            cwd=workspace.parent,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=900,
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if done.returncode != 0:
            raise ToolchainError(f"Environment setup failed: {(done.stderr or done.stdout).strip()[-1500:]}")
        return done.stdout

    def executables(self, workspace: Path) -> dict[str, Path]:
        return {"python": workspace / ".venv" / "Scripts" / "python.exe"}

    def build_command(self, workspace: Path) -> list[str]:
        return ["python", "-m", "compileall", "-q", "-x", "[.]venv|[.]aep|node_modules", "."]

    def test_command(self, junit: str, paths: Sequence[str] = ()) -> list[str]:
        options = ["-q", "--tb=short", "-p", "no:cacheprovider", f"--junitxml={junit}"]
        return ["python", "-m", "pytest", *options, *paths]


TOOLCHAINS: dict[str, Toolchain] = {"python": PythonToolchain()}


def detect_toolchain(workspace: Path) -> Toolchain | None:
    return next((t for t in TOOLCHAINS.values() if t.detect(workspace)), None)
