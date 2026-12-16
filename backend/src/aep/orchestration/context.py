"""What a workflow node needs to know about its run, and helpers to show project material to a model."""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from aep.database.models import AcceptanceCriterion, Project, Requirement, Workflow
from aep.execution.paths import PROTECTED, is_secret
from aep.git_integration.repository import GitRepository
from aep.observability.events import Scope
from aep.testing.toolchains import Toolchain

_TEXT = {".py", ".md", ".toml", ".txt", ".json", ".yaml", ".yml", ".ini", ".cfg", ".sql", ".html", ".css", ".js"}


@dataclass(frozen=True)
class RunContext:
    workflow: Workflow
    project: Project
    workspace: Path
    toolchain: Toolchain
    cancelled: Callable[[], bool]

    @property
    def repo(self) -> GitRepository:
        return GitRepository(self.workspace)

    @property
    def acceptance_dir(self) -> str:
        """Each workflow numbers its criteria from 1, so its tests live in their own directory."""
        return f"{self.toolchain.acceptance_dir}/wf_{self.workflow.id[:8]}"

    @property
    def read_only(self) -> list[str]:
        """Folders of repositories that nothing here can test, so nobody may change them."""
        return [s["folder"] for s in self.project.sources if s["folder"] and not s["python"]]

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


def is_test(path: str) -> bool:
    return "tests" in path.split("/")[:-1]


def visible(path: str) -> bool:
    parts = Path(path).parts
    return not set(parts) & PROTECTED and not is_secret(parts[-1]) and Path(path).suffix in _TEXT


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
    found = re.findall(r"[\w./\\-]+\.py", output)
    normalised = [f.replace("\\", "/").lstrip("./") for f in reversed(found)]
    return list(dict.fromkeys(f for f in normalised if f in by_path))
