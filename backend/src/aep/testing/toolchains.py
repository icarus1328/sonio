"""The languages of a project. A project can have several, for example a server in Python and a page in JavaScript."""

import json
import re
from collections import Counter
from collections.abc import Sequence
from functools import cached_property
from pathlib import Path

from aep.domain.errors import InvalidInputError
from aep.execution.policy import Program
from aep.security.static_scan import StaticFinding
from aep.testing.node_toolchain import NodeToolchain
from aep.testing.profile import Installer, Job, Profile, Toolchain
from aep.testing.python_toolchain import PythonToolchain, normalise

__all__ = ["TOOLCHAINS", "Stack", "detect_stack", "languages_for", "normalise"]

TOOLCHAINS: dict[str, Toolchain] = {
    "python": PythonToolchain(),
    "typescript": NodeToolchain("typescript"),
    "javascript": NodeToolchain("javascript"),
}
_IGNORED = ".venv/\n.aep/\n__pycache__/\n*.pyc\n.pytest_cache/\nnode_modules/\ndist/\n.vite/\n.env\n*.db\n"
# Asked for often, and not possible yet.
_UNSUPPORTED = re.compile(r"(?<![\w.])(golang|rust|kotlin|swift|ruby|php|java|\.net|c\+\+|c#)(?!\w)", re.IGNORECASE)


class Stack:
    """All languages of one project, the most important one first."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.languages = [TOOLCHAINS[n] for n in name.split("+") if n in TOOLCHAINS]
        if not self.languages:
            raise InvalidInputError(f"Sonio does not know the language '{name}'.")

    @cached_property
    def description(self) -> str:
        return "; and ".join(t.profile.description for t in self.languages)

    @property
    def title(self) -> str:
        return " and ".join(t.profile.title for t in self.languages)

    def of(self, path: str) -> Toolchain | None:
        return next((t for t in self.languages if path.endswith(tuple(t.profile.extensions))), None)

    def is_source(self, path: str) -> bool:
        return self.of(path) is not None

    def main(self, paths: Sequence[str]) -> Toolchain:
        """The language that most of these files are written in."""
        found = Counter(t.profile.name for p in paths if (t := self.of(p)))
        return TOOLCHAINS[found.most_common(1)[0][0]] if found else self.languages[0]

    def managed(self) -> set[str]:
        """Files that the platform itself keeps up to date."""
        return {f for t in self.languages for f in t.profile.managed}

    def scaffold(self, workspace: Path, title: str) -> None:
        for path, content in ((".gitignore", _IGNORED), ("README.md", f"# {title}\n")):
            if not (workspace / path).exists():
                (workspace / path).write_text(content, "utf-8", newline="\n")
        for language in self.languages:
            language.scaffold(workspace, title)

    # Packages

    def owner_of(self, package: str) -> Toolchain:
        """Which language a package is for. Only a question in projects that have several."""
        if len(self.languages) > 1:
            npm = next((t for t in self.languages if t.profile.engine == "node"), None)
            if npm and package.startswith("@"):
                return npm
            for language in self.languages:
                if not _unapproved(language, [package]):
                    return language
        return self.languages[0]

    def declared_packages(self, workspace: Path) -> list[str]:
        return [p for t in self.languages for p in t.declared_packages(workspace)]

    def wanted(self, workspace: Path, proposed: Sequence[str], *, new: bool) -> dict[str, list[str]]:
        """Everything that has to be installed for each language: declared, proposed, and what these need."""
        found = {}
        for language in self.languages:
            mine = [p for p in proposed if self.owner_of(p) is language]
            declared = language.declared_packages(workspace)
            if new:
                listed = language.needed([*declared, *language.profile.base_packages, *mine])
            elif language.profile.engine == "python":
                listed = language.needed([*declared, *mine])
            else:  # an existing JavaScript project has chosen its tools already
                known = {language.package_name(p) for p in language.needed(mine)} & set(
                    map(language.package_name, mine)
                )
                listed = [*declared, *(p for p in mine if language.package_name(p) in known)]
            unique: dict[str, str] = {}
            for package in listed:
                unique.setdefault(language.package_name(package), package)
            found[language.profile.name] = list(unique.values())
        return found

    @staticmethod
    def unapproved(packages: dict[str, list[str]]) -> list[str]:
        """Those that the developer has to agree to."""
        return [p for name, listed in packages.items() for p in _unapproved(TOOLCHAINS[name], listed)]

    @staticmethod
    def install(workspace: Path, packages: dict[str, list[str]], installer: Installer) -> None:
        for name, listed in packages.items():
            TOOLCHAINS[name].install(workspace, listed, installer)

    # Commands

    def executables(self, workspace: Path, folder: str = "") -> dict[str, Program]:
        return {name: p for t in self.languages for name, p in t.executables(workspace, folder).items()}

    def builds(self, workspace: Path) -> list[Job]:
        return [j for t in self.languages for j in t.builds(workspace)]

    def tests(self, workspace: Path) -> list[Job]:
        return [j for t in self.languages for j in t.tests(workspace)]

    def import_paths(self, workspace: Path) -> list[str]:
        return [p for t in self.languages for p in t.import_paths(workspace)]

    def programs(self, workspace: Path, files: list[str]) -> dict[str, str]:
        """Command line programs: how each one is started, and its file."""
        return {c: f for t in self.languages for c, f in t.programs(workspace, files).items()}

    # Source code

    def guide(self, workspace: Path, part: str) -> str:
        return "\n\n".join(t.guide(workspace, part) for t in self.languages)

    def syntax_problem(self, path: str, content: str) -> str | None:
        if path.endswith("package.json"):
            try:
                json.loads(content)
            except ValueError as exc:
                return f"invalid JSON: {exc}"
        language = self.of(path)
        return language.syntax_problem(path, content) if language else None

    def careless_edits(self, path: str, before: str | None, after: str) -> list[str]:
        language = self.of(path)
        return language.careless_edits(path, before, after) if language else []

    def unused_offers(self, workspace: Path, sources: dict[str, str]) -> list[str]:
        found = []
        for language in self.languages:
            mine = {f: text for f, text in sources.items() if self.of(f) is language}
            found += language.unused_offers(mine, language.programs(workspace, list(mine)))
        return found

    def scan(self, workspace: Path, files: list[str]) -> list[StaticFinding]:
        found = [f for t in self.languages for f in t.scan(workspace, [p for p in files if self.of(p) is t])]
        return sorted(found, key=lambda f: (f.path, f.line))

    def missing_package(self, workspace: Path, failure: str) -> tuple[Toolchain, str] | None:
        for language in self.languages:
            if package := language.missing_package(workspace, failure):
                return language, package
        return None


def _unapproved(language: Toolchain, packages: Sequence[str]) -> list[str]:
    approved = {language.package_name(p) for p in language.profile.approved}
    return [p for p in packages if language.package_name(p) not in approved]


def detect_stack(workspace: Path) -> Stack | None:
    """The languages of existing code."""
    found = [n for n, t in TOOLCHAINS.items() if t.detect(workspace)]
    manifests = ["package.json", *(f"{p}/package.json" for p in TOOLCHAINS["javascript"].parts(workspace))]
    if "python" in found and not any((workspace / f).is_file() for f in manifests):
        found = ["python"]  # any JavaScript only belongs to its web pages
    return Stack("+".join(found)) if found else None


def languages_for(request: str) -> tuple[str, str | None]:
    """The languages for a new project that a request asks for, and one that it asks for but Sonio cannot build."""

    def mentions(words: Sequence[str]) -> bool:
        flags = [0 if w[0].isupper() else re.IGNORECASE for w in words]
        return any(re.search(rf"(?<![\w.]){re.escape(w)}(?!\w)", request, f) for w, f in zip(words, flags, strict=True))

    profiles: list[Profile] = [t.profile for t in TOOLCHAINS.values()]
    found = [p.name for p in profiles if mentions(p.keywords)]
    if "typescript" in found and "javascript" in found:
        found.remove("javascript")
    if found:
        return "+".join(found), None
    other = _UNSUPPORTED.search(request)
    suggested = [p.name for p in profiles if mentions(p.suggests)]
    return (suggested or ["python"])[0], other[0] if other else None
