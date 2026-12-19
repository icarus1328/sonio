"""Any other language: an agent sets the project up and writes down its commands, which are then all that is needed.

The platform knows nothing about these languages. It runs the commands, looks at their exit codes, and finds in the
output of the tests which acceptance criteria were really tested.
"""

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from aep.domain.errors import PolicyViolationError
from aep.execution.policy import Program, check_line
from aep.testing.profile import Profile

MANIFEST = "sonio.json"
EXAMPLE = """\
{
  "language": "Go",
  "setup": ["go mod download"],
  "build": ["go build ./..."],
  "test": ["go test -v ./..."],
  "start": [{"command": "go run .", "kind": "program"}]
}"""
_TEXT_FILES = {".md", ".txt", ".rst", ".json", ".toml", ".yaml", ".yml", ".xml", ".lock", ".sum", ".mod", ".cfg"}
_TEXT_FILES |= {".ini", ".csv", ".svg", ".properties"}
_BINARY = set(
    ".png .jpg .jpeg .gif .bmp .ico .webp .pdf .zip .gz .tar .7z .jar .war .exe .dll .so .dylib .lib .a .o .obj .class "
    ".pdb .wasm .bin .dat .db .sqlite .ttf .otf .woff .woff2 .mp3 .mp4 .wav .ogg .gguf .safetensors .nupkg .log".split()
)
_SHOWN = "$ "


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Start(_Part):
    command: str = Field(min_length=1)
    kind: Literal["program", "web", "window"] = "program"


class Manifest(_Part):
    """How a project is set up, built, tested and started."""

    language: str = Field(min_length=1, max_length=80)
    setup: list[str] = []  # installs what the project needs; repeated in every new copy
    build: list[str] = []
    test: list[str] = Field(min_length=1)
    start: list[Start] = []

    def ready(self) -> list[str]:
        return [*self.setup, *self.build]


def in_order(lines: Sequence[str]) -> str:
    """One line that stops at the first failure, and shows every command before its output.

    Without the brackets, `if` would take all that follows with it.
    """
    return " && ".join(f"(echo {_SHOWN}{_plain(line)}) && ({line})" for line in lines)


def _plain(line: str) -> str:
    """The text of a command for `echo`: what has a meaning outside quotation marks gets a ^ in front."""
    parts = line.split('"')
    return '"'.join(re.sub(r"([&|<>()^])", r"^\1", p) if i % 2 == 0 else p for i, p in enumerate(parts))


def read_manifest(workspace: Path) -> Manifest | str:
    """The commands of a project, or what is wrong with them."""
    file = workspace / MANIFEST
    if not file.is_file():
        return f"{MANIFEST} does not exist."
    try:
        found = Manifest.model_validate(json.loads(file.read_text("utf-8")))
        for line in [*found.setup, *found.build, *found.test, *(s.command for s in found.start)]:
            check_line(line)
    except ValidationError as exc:
        wrong = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'content'}: {e['msg']}" for e in exc.errors()[:5])
        return f"{MANIFEST} is not valid: {wrong}. An example:\n{EXAMPLE}"
    except PolicyViolationError as exc:
        return f"{MANIFEST}: {exc.message}"
    except (ValueError, OSError) as exc:
        return f"{MANIFEST} cannot be read: {exc}. An example:\n{EXAMPLE}"
    return found


def is_code(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return "." in name.lstrip(".") and Path(name).suffix.lower() not in _TEXT_FILES | _BINARY


class AnyToolchain:
    def __init__(self) -> None:
        self.profile = Profile("any", "Any language", "any")

    def detect(self, workspace: Path) -> bool:
        return (workspace / MANIFEST).is_file()

    def parts(self, workspace: Path) -> list[str]:
        return []

    def import_paths(self, workspace: Path) -> list[str]:
        return []

    def executables(self, workspace: Path, folder: str = "") -> dict[str, Program]:
        return {}

    def programs(self, workspace: Path, files: list[str]) -> dict[str, str]:
        found = read_manifest(workspace)
        if isinstance(found, str):
            return {}
        return {s.command: MANIFEST for s in found.start if s.kind == "program"}
