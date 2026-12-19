"""JavaScript and TypeScript: npm packages, and the tools that a project itself uses for building and testing."""

import json
import re
import shutil
from collections.abc import Iterator, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from aep.execution.policy import Program
from aep.testing import node_source
from aep.testing.profile import Profile, ToolchainError

_SKIPPED = {"node_modules", "dist", "build", "out", "coverage", "vendor", "tests", "test", "docs"}
_NAME = r"(?:@[a-z0-9~-][a-z0-9._~-]*/)?[a-z0-9~-][a-z0-9._~-]*"
_VERSION = r"[\w.^~<>=*| +-]+"
_CONFIG_FILE = re.compile(r"(?:^|/)(?:[\w.-]+\.config|\.[\w.-]+rc)\.[cm]?[jt]s$")
_PACKAGE_OF = {"tsc": "typescript"}


@lru_cache(1)
def _node() -> Path:
    found = shutil.which("node")
    if not found:
        raise ToolchainError(
            "JavaScript and TypeScript need Node.js 22.18 or newer. Install it from https://nodejs.org, restart Sonio "
            "and continue."
        )
    return Path(found).resolve()


def _npm() -> tuple[str, ...]:
    script = _node().parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
    if not script.is_file():
        raise ToolchainError(f"npm was not found next to {_node()}. Install Node.js from https://nodejs.org.")
    return (str(script),)


def _folders(workspace: Path, depth: int = 2, prefix: str = "") -> Iterator[str]:
    """Folders in which projects can be, not deeper than in apps/web."""
    if depth:
        for folder in sorted(f for f in (workspace / prefix).iterdir() if f.is_dir()):
            if not folder.name.startswith(".") and folder.name not in _SKIPPED:
                yield f"{prefix}{folder.name}"
                yield from _folders(workspace, depth - 1, f"{prefix}{folder.name}/")


def _packages(workspace: Path) -> list[str]:
    """Folders with a package.json. The project itself is an empty text."""
    return [f for f in ["", *_folders(workspace)] if (workspace / f / "package.json").is_file()]


def _manifest(folder: Path) -> dict[str, Any]:
    path = folder / "package.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text("utf-8-sig"))
    except ValueError as exc:
        raise ToolchainError(f"{path.name} in {folder.name} is not valid: {exc}") from exc
    if not isinstance(data, dict):
        raise ToolchainError(f"{path.name} in {folder.name} is not valid.")
    return data


def _section(manifest: Mapping[str, Any], name: str) -> dict[str, str]:
    found = manifest.get(name)
    return {k: v for k, v in found.items() if isinstance(v, str)} if isinstance(found, dict) else {}


def _sources(folder: Path) -> Iterator[Path]:
    for path in folder.iterdir():
        if path.is_dir():
            if path.name not in {"node_modules", "dist", "build", "out", "coverage"} and path.name[0] != ".":
                yield from _sources(path)
        elif re.search(r"\.[cm]?[jt]sx?$", path.name):
            yield path


_EXTENSIONS = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx")
_PROGRAMS: dict[str, tuple[str, ...] | None] = {
    "node": None,
    "npm": ("test", "run", "run-script", "ls", "start"),
    "tsc": None,
    "vitest": ("run",),
    "vite": ("build",),
    "jest": None,
    "mocha": None,
    "eslint": None,
}


class NodeToolchain:
    def __init__(self, name: str) -> None:
        title = "TypeScript" if name == "typescript" else "JavaScript"
        self.profile = Profile(name, title, "node", _EXTENSIONS, "node", _PROGRAMS)
        self._typed = name == "typescript"

    def detect(self, workspace: Path) -> bool:
        packages = _packages(workspace)
        if packages:
            typed = any((workspace / p / "tsconfig.json").is_file() for p in packages)
        else:
            found = [f.suffix for f in _sources(workspace) if not f.name.startswith("_aep_")]
            if not found:
                return False
            typed = any(s in (".ts", ".mts", ".cts", ".tsx") for s in found)
        return typed == self._typed

    def parts(self, workspace: Path) -> list[str]:
        return [p for p in _packages(workspace) if p]

    def import_paths(self, workspace: Path) -> list[str]:
        return []

    def executables(self, workspace: Path, folder: str = "") -> dict[str, Program]:
        node = _node()
        found = {}
        for name, allowed in self.profile.programs.items():
            only = tuple(allowed) if allowed else None
            if name == "node":
                found[name] = Program(node)
            elif name == "npm":
                found[name] = Program(node, _npm(), only)
            elif script := self._script_of(workspace / folder / "node_modules", name):
                found[name] = Program(node, (str(script),), only)
        return found

    @staticmethod
    def _script_of(installed: Path, name: str) -> Path | None:
        package = installed / _PACKAGE_OF.get(name, name)
        try:
            start = json.loads((package / "package.json").read_text("utf-8")).get("bin")
        except (OSError, ValueError):
            return None
        script = start.get(name) if isinstance(start, dict) else start
        return (package / script).resolve() if isinstance(script, str) and (package / script).is_file() else None

    def scripts(self, workspace: Path) -> dict[str, dict[str, str]]:
        """The scripts in the package.json of every package."""
        return {p: _section(_manifest(workspace / p), "scripts") for p in _packages(workspace)}

    def programs(self, workspace: Path, files: list[str]) -> dict[str, str]:
        start = self.profile.start
        found = {}
        for file in files:
            if re.search(r"\.[cm]?[jt]s$", file) and not _CONFIG_FILE.search(file):
                if node_source.is_program((workspace / file).read_text("utf-8", errors="replace")):
                    found[f"{start} {file}"] = file
        return found
