"""Any other language: an agent sets the project up and writes down its commands, which are then all that is needed.

The platform knows nothing about these languages. It runs the commands, looks at their exit codes, and finds in the
output of the tests which acceptance criteria were really tested.
"""

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from aep.domain.errors import PolicyViolationError
from aep.execution.policy import Program, check_line
from aep.git_integration.repository import GitRepository
from aep.security.static_scan import StaticFinding
from aep.testing.acceptance import AcceptanceReport
from aep.testing.junit import TestCase
from aep.testing.profile import Installer, Job, Profile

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
_TAGGED = re.compile(r"\w*AC[_-]?(\d+)[_-]([0-9a-f]{8})\w*", re.IGNORECASE)
_SHOWN = "$ "
_BAD = re.compile(r"(?<![a-z0-9])(fail(ed|ure|s)?|errors?|not ok|panicked)(?![a-z0-9])|[✗✘×✖]", re.IGNORECASE)
_GOOD = re.compile(r"(?<![a-z0-9])(pass(ed|es)?|ok|success(ful)?|succeeded)(?![a-z0-9])|[✓✔√]", re.IGNORECASE)
_SKIPPED = re.compile(r"(?<![a-z0-9])(skip(ped)?|ignored|pending|todo|disabled)(?![a-z0-9])", re.IGNORECASE)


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


def tag(number: int, directory: str) -> str:
    """What the name of a test contains, so that its criterion is found in the output of any test tool."""
    return f"AC{number}_{directory.rsplit('_', 1)[-1]}"


def read_tests(output: str, ok: bool, title: str, duration_s: float) -> list[TestCase]:
    """Find the tests of the acceptance criteria in what a test tool printed.

    If the tool reports success, every test that it names has passed, unless the line says that it was skipped. If it
    fails, only lines that say so count.
    """
    states: dict[str, str] = {}
    lines: dict[str, list[str]] = {}
    order = ["passed", "skipped", "failed"]
    for line in output.splitlines():
        if line.startswith(_SHOWN):
            continue  # a command, which may name a test without running it
        for match in _TAGGED.finditer(line):
            rest = line.replace(match[0], "")
            if not ok and _BAD.search(rest):
                state = "failed"
            elif _SKIPPED.search(rest):
                state = "skipped"
            elif ok or _GOOD.search(rest):
                state = "passed"
            else:
                state = ""
            name = match[0]
            lines.setdefault(name, []).append(line.strip()[:500])
            if state and (name not in states or order.index(state) > order.index(states[name])):
                states[name] = state
    cases = [TestCase(title, "passed" if ok else "failed", duration_s, None if ok else output[-4000:])]
    for name, state in states.items():
        number, workflow = _TAGGED.findall(name)[0]
        place = f"tests/acceptance/wf_{workflow.lower()}/{title}"
        message = "\n".join(lines[name][:10]) if state == "failed" else None
        cases.append(TestCase(f"{place}::AC {number} ({name})", state, 0, message))
    return cases


def is_code(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return "." in name.lstrip(".") and Path(name).suffix.lower() not in _TEXT_FILES | _BINARY


class AnyToolchain:
    def __init__(self) -> None:
        self.profile = Profile.load("any")

    def detect(self, workspace: Path) -> bool:
        return (workspace / MANIFEST).is_file()

    def scaffold(self, workspace: Path, title: str) -> None: ...

    def parts(self, workspace: Path) -> list[str]:
        return []

    def import_paths(self, workspace: Path) -> list[str]:
        return []

    # Packages: the agents use the package manager of the language

    def package_name(self, requirement: str) -> str:
        return requirement

    def declared_packages(self, workspace: Path) -> list[str]:
        return []

    def needed(self, packages: Sequence[str]) -> list[str]:
        return []

    def declare(self, workspace: Path, packages: Sequence[str]) -> None: ...

    def install(self, workspace: Path, packages: Sequence[str], installer: Installer | None = None) -> None: ...

    def missing_package(self, workspace: Path, failure: str) -> str | None:
        return None

    # Commands

    def executables(self, workspace: Path, folder: str = "") -> dict[str, Program]:
        return {}

    def builds(self, workspace: Path) -> list[Job]:
        found = read_manifest(workspace)
        if isinstance(found, str) or not found.ready():
            return []
        return [Job([], title=f"building {found.language}", lines=found.ready())]

    def tests(self, workspace: Path) -> list[Job]:
        found = read_manifest(workspace)
        if isinstance(found, str):
            return []
        return [Job([], title=line, lines=[*found.ready(), line]) for line in found.test]

    def programs(self, workspace: Path, files: list[str]) -> dict[str, str]:
        found = read_manifest(workspace)
        if isinstance(found, str):
            return {}
        return {s.command: MANIFEST for s in found.start if s.kind == "program"}

    # Source code

    def root_of(self, workspace: Path, paths: Sequence[str]) -> str:
        return ""

    def unit_test(self, workspace: Path, source: str, label: str) -> str:
        return f"tests/unit/{label}"

    def acceptance_test(self, workspace: Path, root: str, name: str) -> str:
        return name

    def needs_unit_test(self, path: str) -> bool:
        return False

    def guide(self, workspace: Path, part: str) -> str:
        return self.profile.guide[part].strip()

    def syntax_problem(self, path: str, content: str) -> str | None:
        if path != MANIFEST:
            return None
        try:
            json.loads(content)
        except ValueError as exc:
            return f"invalid JSON: {exc}"
        return None

    def inspect_tests(
        self, workspace: Path, directory: str, criteria: set[int], programs: Sequence[str], file: str | None
    ) -> AcceptanceReport:
        """Every criterion needs a test that is named after it. Whether it ran, the output of the tests shows."""
        report = AcceptanceReport()
        for path in GitRepository(workspace).tracked_files():
            target = workspace / path
            if is_code(path) and target.stat().st_size < 1_000_000:
                for match in _TAGGED.finditer(target.read_text("utf-8", errors="replace")):
                    if directory.endswith(f"_{match[2].lower()}"):
                        report.covered.add(int(match[1]))
        report.covered &= criteria
        if missing := sorted(criteria - report.covered):
            names = ", ".join(tag(n, directory) for n in missing)
            report.problems.append(f"No test has a name that contains: {names}")
        return report

    def careless_edits(self, path: str, before: str | None, after: str) -> list[str]:
        return []

    def unused_offers(self, sources: dict[str, str], programs: Mapping[str, str]) -> list[str]:
        return []

    def scan(self, workspace: Path, files: list[str]) -> list[StaticFinding]:
        return []
