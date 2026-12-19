"""The languages of a project. A project can have several, for example a server in Python and a page in JavaScript."""

from pathlib import Path

from aep.domain.errors import InvalidInputError
from aep.execution.policy import Program
from aep.testing.any_toolchain import AnyToolchain, Manifest, is_code, read_manifest
from aep.testing.node_toolchain import NodeToolchain
from aep.testing.profile import Toolchain
from aep.testing.python_toolchain import PythonToolchain

TOOLCHAINS: dict[str, Toolchain] = {
    "python": PythonToolchain(),
    "typescript": NodeToolchain("typescript"),
    "javascript": NodeToolchain("javascript"),
    "any": AnyToolchain(),  # last, because it takes what no other language wants
}
SEPARATE = {"python": "backend", "node": "frontend"}  # by engine
DATABASE = "database"  # the tables of such an application, as SQL


class Stack:
    """All languages of one project, the most important one first."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.languages = [TOOLCHAINS[n] for n in name.split("+") if n in TOOLCHAINS]
        if not self.languages:
            raise InvalidInputError(f"Sonio does not know the language '{name}'.")

    @property
    def title(self) -> str:
        return " and ".join(t.profile.title for t in self.languages)

    def of(self, path: str) -> Toolchain | None:
        """The language that a file is written in, if it is code."""
        known = (t for t in self.languages if path.endswith(tuple(t.profile.extensions)))
        return next(known, TOOLCHAINS["any"] if self.any and is_code(path) else None)

    @property
    def any(self) -> bool:
        """Whether agents choose tools and commands themselves, at least for a part of the project."""
        return TOOLCHAINS["any"] in self.languages

    def manifest(self, workspace: Path) -> Manifest | str | None:
        """The commands that an agent wrote down, or what is wrong with them. None if they are not needed."""
        return read_manifest(workspace) if self.any else None

    def title_in(self, workspace: Path) -> str:
        manifest = self.manifest(workspace)
        named = manifest.language if isinstance(manifest, Manifest) else TOOLCHAINS["any"].profile.title
        return " and ".join(named if t is TOOLCHAINS["any"] else t.profile.title for t in self.languages)

    def separate(self, workspace: Path) -> dict[str, str]:
        """The folder of each language in an application with a server and pages, and nothing for other projects.

        Such an application has backend/, frontend/ and database/. A project that has its files at the top keeps them
        there.
        """
        engines = [t.profile.engine for t in self.languages]
        at_top = any((workspace / f).is_file() for f in ("pyproject.toml", "requirements.txt", "package.json"))
        if sorted(engines) != ["node", "python"] or at_top:
            return {}
        folders = {t.profile.name: SEPARATE[t.profile.engine] for t in self.languages}
        there = all((workspace / f).is_dir() for f in folders.values())
        empty = not any(f.is_dir() and not f.name.startswith(".") for f in workspace.iterdir())
        return folders if there or empty else {}  # a project with other folders keeps those

    def executables(self, workspace: Path, folder: str = "") -> dict[str, Program]:
        return {name: p for t in self.languages for name, p in t.executables(workspace, folder).items()}

    def import_paths(self, workspace: Path) -> list[str]:
        return [p for t in self.languages for p in t.import_paths(workspace)]

    def programs(self, workspace: Path, files: list[str]) -> dict[str, str]:
        """Command line programs: how each one is started, and its file."""
        return {c: f for t in self.languages for c, f in t.programs(workspace, files).items()}


def detect_stack(workspace: Path) -> Stack | None:
    """The languages of existing code."""
    found = [n for n, t in TOOLCHAINS.items() if n != "any" and t.detect(workspace)]
    manifests = ["package.json", *(f"{p}/package.json" for p in TOOLCHAINS["javascript"].parts(workspace))]
    if "python" in found and not any((workspace / f).is_file() for f in manifests):
        found = ["python"]  # any JavaScript only belongs to its web pages
    if TOOLCHAINS["any"].detect(workspace):
        found.append("any")
    return Stack("+".join(found)) if found else None
