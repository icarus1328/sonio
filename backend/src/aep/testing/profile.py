"""Language profiles: short files in shared/languages that say how a kind of project is built, tested and started."""

from __future__ import annotations

import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any, Protocol

from aep.config import REPO_ROOT
from aep.domain.errors import AepError
from aep.execution.policy import Program
from aep.security.static_scan import StaticFinding
from aep.testing.acceptance import AcceptanceReport
from aep.testing.junit import TestCase

SHARED = REPO_ROOT / "shared"


class ToolchainError(AepError):
    code = "toolchain_error"


@dataclass(frozen=True)
class Job:
    """One command that decides something, and how to read its report."""

    argv: list[str]
    folder: str = ""  # where it runs, from the project root
    report: str | None = None  # from the project root
    # Reads the test results from the report. The second value is the folder of the project in which the code ran.
    read: Callable[[bytes | None, Path], list[TestCase] | None] | None = None
    title: str = ""  # how to call it in messages
    no_tests: int | None = None  # the exit code for "there are no tests"
    programs: Mapping[str, Program] = field(default_factory=dict)  # needed besides those of the language
    lines: Sequence[str] = ()  # instead of `argv`: commands that an agent chose, in the project's sandbox

    @property
    def name(self) -> str:
        return (self.title or " ".join(self.argv)) + (f" in {self.folder}/" if self.folder else "")


class Installer(Protocol):
    """Runs a package manager that has to be confined, see ExecutionBroker.install."""

    def __call__(
        self, program: Program, args: Sequence[str], files: Mapping[str, bytes], result: Path, collect: Sequence[str]
    ) -> Mapping[str, bytes]: ...


class Toolchain(Protocol):
    """What the platform has to know about a language. Paths are relative to the workspace and use slashes."""

    profile: Profile

    def detect(self, workspace: Path) -> bool: ...
    def scaffold(self, workspace: Path, title: str) -> None: ...
    def parts(self, workspace: Path) -> list[str]: ...
    def import_paths(self, workspace: Path) -> list[str]: ...

    # Packages
    def package_name(self, requirement: str) -> str: ...
    def declared_packages(self, workspace: Path) -> list[str]: ...
    def needed(self, packages: Sequence[str]) -> list[str]: ...
    def declare(self, workspace: Path, packages: Sequence[str]) -> None: ...
    def install(self, workspace: Path, packages: Sequence[str], installer: Installer | None = None) -> None: ...
    def missing_package(self, workspace: Path, failure: str) -> str | None: ...

    # Commands
    def executables(self, workspace: Path, folder: str = "") -> dict[str, Program]: ...
    def builds(self, workspace: Path) -> list[Job]: ...
    def tests(self, workspace: Path) -> list[Job]: ...
    def programs(self, workspace: Path, files: list[str]) -> dict[str, str]: ...

    # Source code
    def root_of(self, workspace: Path, paths: Sequence[str]) -> str: ...
    def unit_test(self, workspace: Path, source: str, label: str) -> str: ...
    def acceptance_test(self, workspace: Path, root: str, name: str) -> str: ...
    def needs_unit_test(self, path: str) -> bool: ...
    def guide(self, workspace: Path, part: str) -> str: ...
    def syntax_problem(self, path: str, content: str) -> str | None: ...
    def inspect_tests(
        self, workspace: Path, directory: str, criteria: set[int], programs: Sequence[str], file: str | None
    ) -> AcceptanceReport: ...
    def careless_edits(self, path: str, before: str | None, after: str) -> list[str]: ...
    def unused_offers(self, sources: dict[str, str], programs: Mapping[str, str]) -> list[str]: ...
    def scan(self, workspace: Path, files: list[str]) -> list[StaticFinding]: ...


@dataclass
class Profile:
    name: str
    title: str
    engine: str
    description: str
    keywords: list[str]
    extensions: list[str]
    source_folder: str
    managed: list[str]
    approved_packages: str
    base_packages: list[str]  # for every new project
    suggests: list[str]
    test_file: str
    criterion_test: str
    scratch: str
    programs: dict[str, dict[str, Any]]
    commands: dict[str, list[str]]
    companions: dict[str, list[str]] = field(default_factory=dict)
    guide: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, name: str) -> Profile:
        return cls(**tomllib.loads((SHARED / "languages" / f"{name}.toml").read_text("utf-8")))

    @cached_property
    def approved(self) -> set[str]:
        lines = (SHARED / self.approved_packages).read_text("utf-8").splitlines()
        return {x.strip() for x in lines if x.strip() and not x.startswith("#")}
