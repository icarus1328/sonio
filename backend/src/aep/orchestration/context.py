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
from aep.testing.any_toolchain import is_code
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
    # The folder of the project, if this is the working copy of one of several agents. Packages are installed there.
    home: Path | None = None

    @property
    def repo(self) -> GitRepository:
        return GitRepository(self.workspace)

    def scope(self, task_id: str | None = None) -> Scope:
        return Scope(project_id=self.project.id, workflow_id=self.workflow.id, task_id=task_id)


def languages_of(source: dict[str, Any]) -> list[str]:
    """Projects of earlier versions can miss this, or only know whether a repository contains Python."""
    found: list[str] = source.get("languages", ["python"] if source.get("python") else [])
    return found


def is_test(path: str) -> bool:
    *folders, name = path.split("/")
    if {"tests", "__tests__"} & set(folders) or "src/test/" in path:
        return True
    return bool(
        re.search(r"\.(test|spec)\.[cm]?[jt]sx?$|_test\.\w+$|_spec\.rb$|Tests?\.(java|kt|cs|fs|scala|swift|php)$", name)
    )


def visible(path: str) -> bool:
    parts = Path(path).parts
    if set(parts) & PROTECTED or is_secret(parts[-1]) or parts[-1] in _LOCK_FILES:
        return False
    return Path(path).suffix in _TEXT or is_code(path)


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
