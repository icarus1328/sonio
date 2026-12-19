"""What Sonio knows about the languages of earlier projects, so that their programs can still be started.

New work needs none of this: agents choose the language and write the project's commands to sonio.json.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from aep.domain.errors import AepError
from aep.execution.policy import Program


class ToolchainError(AepError):
    code = "toolchain_error"


@dataclass(frozen=True)
class Profile:
    name: str
    title: str
    engine: str  # python, node or any
    extensions: Sequence[str] = ()
    start: str = ""  # what comes before the name of a command line program
    # Programs that a start command may name, and the subcommands that it may give them. None: any.
    programs: Mapping[str, Sequence[str] | None] = field(default_factory=dict)


class Toolchain(Protocol):
    """One language. Paths are relative to the workspace and use slashes."""

    profile: Profile

    def detect(self, workspace: Path) -> bool: ...
    def parts(self, workspace: Path) -> list[str]: ...
    def import_paths(self, workspace: Path) -> list[str]: ...
    def executables(self, workspace: Path, folder: str = "") -> dict[str, Program]: ...
    def programs(self, workspace: Path, files: list[str]) -> dict[str, str]: ...
