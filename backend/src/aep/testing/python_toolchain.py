"""Python: installed with pip into an environment of the project, tested with pytest."""

import ast
import re
import subprocess
import sys
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path

from aep.domain.errors import InvalidInputError
from aep.execution.policy import Program
from aep.orchestration.quality import careless_edits, unused_offers
from aep.security.static_scan import StaticFinding, scan_python
from aep.testing.acceptance import AcceptanceReport, inspect_acceptance_tests
from aep.testing.junit import parse_junit
from aep.testing.profile import Installer, Job, Profile, ToolchainError
from aep.testing.programs import find_programs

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
_GENERATED_LIST = re.compile(r"^dependencies = \[(.*)\]$", re.MULTILINE)
_REQUIREMENT = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[A-Za-z0-9,._-]+\])?\s*([<>=!~][<>=!~0-9A-Za-z.,*+ -]*)?$")
_IMPORT_TO_PACKAGE = {"yaml": "pyyaml", "dateutil": "python-dateutil", "multipart": "python-multipart"}
_NO_TESTS_COLLECTED = 5


def normalise(package: str) -> str:
    return re.sub(r"[-_.]+", "-", re.split(r"[\[<>=!~; ]", package.strip(), maxsplit=1)[0]).lower()


class PythonToolchain:
    def __init__(self) -> None:
        self.profile = Profile.load("python")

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
        path = workspace / "pyproject.toml"
        if not path.exists():
            path.write_text(_PYPROJECT.format(name=slug), "utf-8", newline="\n")

    def import_paths(self, workspace: Path) -> list[str]:
        """Folders whose modules are imported directly, besides the workspace: parts, and src/ where it is used."""
        parts = self.parts(workspace)
        sources = [f"{p}/src" if p else "src" for p in ["", *parts]]
        return [*parts, *(s for s in sources if (workspace / s).is_dir())]

    # Packages

    def package_name(self, requirement: str) -> str:
        return normalise(requirement)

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

    def needed(self, packages: Sequence[str]) -> list[str]:
        # Models often list standard library modules as packages.
        wanted = [p for p in packages if normalise(p).replace("-", "_") not in sys.stdlib_module_names]
        for package in list(wanted):
            wanted += self.profile.companions.get(normalise(package), [])
        return list(dict.fromkeys(wanted))

    def declare(self, workspace: Path, packages: Sequence[str]) -> None:
        """Add packages to the generated pyproject.toml, so the project installs elsewhere too."""
        known = {normalise(p) for p in self.declared_packages(workspace)} | {"pytest"}
        new = [p for p in packages if normalise(p) not in known]
        folder = workspace if self._is_package(workspace) else workspace / next(iter(self.parts(workspace)), "")
        path = folder / "pyproject.toml"
        text = path.read_text("utf-8") if path.is_file() else ""
        if new and (match := _GENERATED_LIST.search(text)):
            listed = ", ".join([*([match[1]] if match[1] else []), *(f'"{p}"' for p in new)])
            text = f"{text[: match.start(1)]}{listed}{text[match.end(1) :]}"
            path.write_text(text, "utf-8", newline="\n")

    def install(self, workspace: Path, packages: Sequence[str], installer: Installer | None = None) -> None:
        """Create the project's environment. Runs trusted tools only: wheels execute no code on install."""
        for package in packages:
            if not _REQUIREMENT.match(package):
                raise InvalidInputError(f"'{package}' is not a plain package requirement.")
        python = workspace / ".venv" / "Scripts" / "python.exe"
        if not python.exists():
            base = getattr(sys, "_base_executable", sys.executable)
            self._trusted([base, "-m", "venv", "--without-pip", str(workspace / ".venv")], workspace)
        # The platform's own pip installs into the project: much faster than giving each project a pip.
        pip = [sys.executable, "-I", "-m", "pip", "--python", str(python), "install"]
        pip += ["--disable-pip-version-check", "--no-input"]
        wanted = list(dict.fromkeys(["pytest", "tzdata", *packages]))
        self._trusted([*pip, "--only-binary", ":all:", *wanted], workspace)

    @staticmethod
    def _trusted(argv: list[str], workspace: Path) -> None:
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

    def missing_package(self, workspace: Path, failure: str) -> str | None:
        match = re.search(r"No module named '([\w]+)", failure)
        if not match or (workspace / match[1]).exists() or (workspace / f"{match[1]}.py").exists():
            return None
        return _IMPORT_TO_PACKAGE.get(match[1], match[1].replace("_", "-"))

    # Commands

    def executables(self, workspace: Path, folder: str = "") -> dict[str, Program]:
        return {"python": Program(workspace / ".venv" / "Scripts" / "python.exe")}

    def builds(self, workspace: Path) -> list[Job]:
        return [Job(self.profile.commands["build"], title="compiling Python")]

    def tests(self, workspace: Path) -> list[Job]:
        command = list(self.profile.commands["test"])
        if self.parts(workspace):  # test files in different parts can have the same name
            command.append("--import-mode=importlib")
        report = ".aep/junit.xml"
        return [Job(command, "", report, lambda raw, _: parse_junit(raw), "pytest", _NO_TESTS_COLLECTED)]

    def programs(self, workspace: Path, files: list[str]) -> dict[str, str]:
        start = " ".join(self.profile.commands["start"])
        found = {}
        for module in find_programs(workspace, files):
            base = module.replace(".", "/")
            found[f"{start} {module}"] = f"{base}.py" if f"{base}.py" in files else f"{base}/__main__.py"
        return found

    # Source code

    def root_of(self, workspace: Path, paths: Sequence[str]) -> str:
        return ""  # tests of all parts are at the top

    def unit_test(self, workspace: Path, source: str, label: str) -> str:
        stem = re.sub(r"\W+", "_", source.rsplit("/", 1)[-1].removesuffix(".py")).strip("_")
        return "tests/unit/" + self.profile.test_file.format(name=f"{label}_{stem}")

    def acceptance_test(self, workspace: Path, root: str, name: str) -> str:
        return self.profile.test_file.format(name=name)

    def needs_unit_test(self, path: str) -> bool:
        return path.endswith(".py") and not path.endswith("__init__.py")

    def guide(self, workspace: Path, part: str) -> str:
        text = self.profile.guide[part].strip()
        if folders := self.parts(workspace):
            folder = folders[0]
            text += (
                f"\n- The Python code of this project is in {folder}/. A module path looks like "
                f"{folder}/{self.profile.source_folder}store.py, and other modules import it without the folder name: "
                f"`from {self.profile.source_folder.strip('/')}.store import Store`."
            )
        return text

    def syntax_problem(self, path: str, content: str) -> str | None:
        return python_syntax_problem(path, content)

    def inspect_tests(
        self, workspace: Path, directory: str, criteria: set[int], programs: Sequence[str], file: str | None
    ) -> AcceptanceReport:
        return inspect_acceptance_tests(workspace, directory, criteria, [p.split()[-1] for p in programs], file)

    def careless_edits(self, path: str, before: str | None, after: str) -> list[str]:
        return careless_edits(path, before, after)

    def unused_offers(self, sources: dict[str, str], programs: Mapping[str, str]) -> list[str]:
        return unused_offers(sources) if programs else []  # a library is there to be used by others

    def scan(self, workspace: Path, files: list[str]) -> list[StaticFinding]:
        return scan_python(workspace, files)


def python_syntax_problem(path: str, content: str) -> str | None:
    try:
        ast.parse(content)
    except SyntaxError as exc:
        line = (content.splitlines() or [""])[min(exc.lineno or 1, content.count("\n") + 1) - 1]
        return f"a syntax error on line {exc.lineno}: {exc.msg}\nThat line is: {line.strip()[:200]}"
    except ValueError as exc:
        return str(exc)
    return None
