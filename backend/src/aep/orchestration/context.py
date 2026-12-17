"""What a workflow node needs to know about its run, and helpers to show project material to a model."""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aep.database.models import AcceptanceCriterion, Project, Requirement, Workflow
from aep.execution.paths import PROTECTED, is_secret
from aep.git_integration.repository import GitRepository
from aep.observability.events import Scope
from aep.testing.profile import Toolchain
from aep.testing.toolchains import Stack

_TEXT = {".py", ".md", ".toml", ".txt", ".json", ".yaml", ".yml", ".ini", ".cfg", ".sql", ".html", ".css"}
_TEXT |= {".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx", ".vue", ".svelte"}
_LOCK_FILES = {"package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml"}  # long, and nothing to learn from them


@dataclass(frozen=True)
class RunContext:
    workflow: Workflow
    project: Project
    workspace: Path
    toolchain: Stack
    cancelled: Callable[[], bool]

    @property
    def repo(self) -> GitRepository:
        return GitRepository(self.workspace)

    @property
    def designed(self) -> list[str]:
        """The files that the design creates or changes."""
        return [m["path"] for m in (self.workflow.architecture or {}).get("modules", [])]

    @property
    def main_language(self) -> Toolchain:
        """The language of the acceptance tests and scripts: the one that most of the work is in."""
        return self.toolchain.main(self.designed)

    @property
    def test_root(self) -> str:
        """Tests belong to the part of the project that they test, with a slash at the end, or an empty text."""
        root = self.main_language.root_of(self.workspace, self.designed)
        return f"{root}/" if root else ""

    @property
    def acceptance_dir(self) -> str:
        """Each workflow numbers its criteria from 1, so its tests live in their own directory."""
        return f"{self.test_root}tests/acceptance/wf_{self.workflow.id[:8]}"

    @property
    def unit_tests(self) -> list[str]:
        roots = {t.root_of(self.workspace, [p]) for p in self.designed if (t := self.toolchain.of(p))}
        return [f"{r}/tests/unit/**" if r else "tests/unit/**" for r in sorted(roots | {""})]

    def programs(self) -> dict[str, str]:
        """How to start the command line programs, and their files.

        In an existing JavaScript project only those that this work is about: many files there are scripts of some kind.
        """
        found = self.toolchain.programs(self.workspace, self.product_files())
        if self.project.origin == "new":
            return found
        return {c: f for c, f in found.items() if f.endswith(".py") or f in self.designed}

    @property
    def read_only(self) -> list[str]:
        """Folders of repositories that nothing here can test, so nobody may change them."""
        return [s["folder"] for s in self.project.sources if s["folder"] and not languages_of(s)]

    def writable(self, paths: Iterable[str]) -> list[str]:
        # Upper and lower case name the same folder on Windows.
        closed = tuple(f"{folder.lower()}/" for folder in self.read_only)
        return [p for p in paths if not p.lower().startswith(closed)] if closed else list(paths)

    def check_writable(self, paths: Iterable[str]) -> None:
        paths = list(paths)
        if refused := sorted(set(paths) - set(self.writable(paths))):
            raise ValueError(f"{', '.join(refused)}: files in {', '.join(self.read_only)} must not be changed.")

    def scope(self, task_id: str | None = None) -> Scope:
        return Scope(project_id=self.project.id, workflow_id=self.workflow.id, task_id=task_id)

    def product_files(self) -> list[str]:
        return [f for f in self.repo.tracked_files() if not is_test(f) and visible(f)]


def languages_of(source: dict[str, Any]) -> list[str]:
    """Projects of earlier versions only know whether a repository contains Python."""
    found: list[str] = source.get("languages", ["python"] if source.get("python") else [])
    return found


def is_test(path: str) -> bool:
    *folders, name = path.split("/")
    return "tests" in folders or "__tests__" in folders or bool(re.search(r"\.(test|spec)\.[cm]?[jt]sx?$", name))


def visible(path: str) -> bool:
    parts = Path(path).parts
    if set(parts) & PROTECTED or is_secret(parts[-1]) or parts[-1] in _LOCK_FILES:
        return False
    return Path(path).suffix in _TEXT


def render_files(workspace: Path, paths: Iterable[str], budget: int) -> str:
    """File contents for a prompt, in priority order, within a character budget. Omissions are stated."""
    shown, omitted = [], []
    for path in dict.fromkeys(paths):
        file = workspace / path
        if not visible(path) or not file.is_file():
            continue
        text = file.read_text("utf-8", errors="replace")
        if len(text) > budget:
            omitted.append(path)
            continue
        budget -= len(text) + 40
        shown.append(f"--- {path} ---\n{text.rstrip()}\n")
    if omitted:
        shown.append(f"(Not shown for lack of space: {', '.join(omitted[:40])})")
    return "\n".join(shown) or "(none)"


def is_shown(path: str | None, rendered: str) -> bool:
    """Whether render_files had space for this file."""
    return f"--- {path} ---\n" in rendered


def render_tree(paths: list[str], limit: int = 200) -> str:
    more = f"\n... and {len(paths) - limit} more files" if len(paths) > limit else ""
    return "\n".join(paths[:limit]) + more if paths else "(no files)"


def render_specification(requirements: list[Requirement], criteria: list[AcceptanceCriterion]) -> str:
    lines = []
    for requirement in requirements:
        if requirement.kind == "functional":
            lines.append(f"\nR{requirement.number}. {requirement.title}: {requirement.description}")
            lines += [f"  AC {c.number}: {c.statement}" for c in criteria if c.requirement_id == requirement.id]
    for kind, title in (("non_functional", "Quality requirements"), ("assumption", "Assumptions")):
        items = [r.description for r in requirements if r.kind == kind]
        if items:
            lines += [f"\n{title}:", *(f"- {item}" for item in items)]
    return "\n".join(lines).strip()


def files_in_output(output: str, known: Iterable[str]) -> list[str]:
    """Project files mentioned in command output, most recently mentioned first."""
    by_path = set(known)
    found = re.findall(r"[\w./\\-]+\.(?:py|[cm]?[jt]sx?|html|css|json)\b", output)
    normalised = [f.replace("\\", "/").lstrip("./") for f in reversed(found)]
    return list(dict.fromkeys(f for f in normalised if f in by_path))
