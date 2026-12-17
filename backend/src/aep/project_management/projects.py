"""Creating, importing and reading projects and their workspaces."""

import re
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any

from sqlalchemy import select, text

from aep.config import Settings
from aep.database.models import AgentRun, CommandRun, Project, Workflow, new_id
from aep.database.session import Database
from aep.domain.errors import AepError, ConflictError, InvalidInputError, NotFoundError
from aep.domain.states import ACTIVE_WORKFLOW
from aep.execution.broker import ExecutionBroker
from aep.execution.paths import PROTECTED, is_secret, resolve_in_workspace
from aep.execution.run_folder import remove_tree
from aep.git_integration.github import GitHubConnection
from aep.git_integration.repository import GitError, GitRepository
from aep.observability.events import EventLog, Scope
from aep.project_management.sources import Source, parse_sources
from aep.testing.any_toolchain import is_code
from aep.testing.toolchains import TOOLCHAINS, Stack, detect_stack

_MAX_VIEW_BYTES = 400_000
_EXCLUDES = "\n# Added by Sonio\n.aep/\n.venv/\n__pycache__/\nnode_modules/\n.node_modules.new/\n_aep_*\n"


def _copy(source: Source, target: Path, github: GitHubConnection) -> GitRepository:
    if source.remote:
        access = github.address(source.address)
        repo = GitRepository.download(source.address, source.branch, target, access)
    else:
        repo = GitRepository.clone(Path(source.address), target)
    try:
        repo.head()
    except GitError as exc:
        raise InvalidInputError(f"{source.location} contains no commits yet.") from exc
    return repo


def _origin(source: Source, repo: GitRepository, folder: str) -> dict[str, Any]:
    """What is remembered about a repository, so that everybody can see which state was copied."""
    return {
        "location": source.location,
        "folder": folder,
        "branch": repo.current_branch(),
        "commit": repo.head(),
        "languages": _languages(repo, folder),
    }


def _languages(repo: GitRepository, folder: str) -> list[str]:
    """The languages that Sonio knows in a repository, or "any" if agents have to find out how it is built."""
    stack = detect_stack(repo.path)
    found = stack.name.split("+") if stack else []
    # Next to others, only a package.json shows that scripts are a project of their own.
    packages = (repo.path / "package.json").is_file() or bool(TOOLCHAINS["javascript"].parts(repo.path))
    known = [n for n in found if n == "python" or packages or not folder]
    return known or (["any"] if any(is_code(f) for f in repo.tracked_files()) else [])


def _stack_of(workspace: Path, origins: list[dict[str, Any]]) -> Stack | None:
    names = (found.name.split("+") if (found := detect_stack(workspace)) else []) + [
        "any" for o in origins if "any" in o["languages"]
    ]
    return Stack("+".join(dict.fromkeys(names))) if names else None


def _rename(folder: Path, target: Path, patience_s: float = 10) -> None:
    """Windows refuses while any program runs in the folder, such as a short git command for an open page."""
    end = time.monotonic() + patience_s
    while True:
        try:
            folder.rename(target)
            return
        except PermissionError:
            if time.monotonic() > end:
                raise
            time.sleep(0.2)


class ProjectService:
    def __init__(
        self, settings: Settings, db: Database, events: EventLog, broker: ExecutionBroker, github: GitHubConnection
    ) -> None:
        self._settings = settings
        self._db = db
        self._events = events
        self._broker = broker
        self._github = github

    def workspace(self, project: Project) -> Path:
        return self._settings.projects_dir / project.slug

    def get(self, project_id: str) -> Project:
        with self._db.session() as s:
            project = s.get(Project, project_id)
        if project is None:
            raise NotFoundError("This project does not exist.")
        return project

    def all_projects(self) -> list[Project]:
        with self._db.session() as s:
            query = select(Project).where(Project.archived_at.is_(None)).order_by(Project.created_at.desc())
            return list(s.scalars(query))

    def create(
        self,
        name: str,
        objective: str = "",
        sources: list[tuple[str, str]] | None = None,
        language: str | None = None,
    ) -> Project:
        """Create a project: empty, as a copy of one repository, or of several, each in its own folder.

        `sources` are pairs of a GitHub link or local folder, and a wished folder name, which can be empty.
        `language` is for an empty project. Without it, the first request decides.
        """
        if language:
            Stack(language)  # refuses unknown ones
        name = name.strip()
        if not name:
            raise InvalidInputError("The project needs a name.")
        parsed = parse_sources(sources or [])
        root = self._settings.projects_dir.resolve()
        if any(not s.remote and Path(s.address).is_relative_to(root) for s in parsed):
            raise InvalidInputError("That folder is already a platform workspace.")
        project_id = new_id()
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "project"
        slug = f"{base}-{project_id[:6]}"
        workspace = self._settings.projects_dir / slug
        self._settings.projects_dir.mkdir(parents=True, exist_ok=True)
        try:
            if parsed:
                repo, origins = self._import(parsed, workspace, name)
            else:
                workspace.mkdir()
                repo, origins = GitRepository(workspace), []
                repo.init("main")
                (workspace / "README.md").write_text(f"# {name}\n\n{objective}".rstrip() + "\n", "utf-8", newline="\n")
                repo.commit_all("Create project")
            # info/exclude keeps platform files out of commits without editing the project's own .gitignore.
            exclude = workspace / ".git" / "info" / "exclude"
            exclude.parent.mkdir(exist_ok=True)
            with exclude.open("a", encoding="utf-8", newline="\n") as f:
                f.write(_EXCLUDES)
            self._broker.prepare_workspace(workspace)
            toolchain = _stack_of(workspace, origins) if parsed else None
            project = Project(
                id=project_id,
                name=name,
                slug=slug,
                objective=objective,
                origin="imported" if parsed else "new",
                sources=origins,
                base_branch=repo.current_branch(),
                toolchain=toolchain.name if toolchain else language,
            )
            with self._db.session() as s:
                s.add(project)
                s.flush()
                verb = "Imported" if parsed else "Created"
                self._events.emit("project.created", f"{verb} {name}", Scope(project_id=project_id), session=s)
        except (AepError, OSError, subprocess.SubprocessError):
            remove_tree(workspace)  # created by this call, so safe to remove
            raise
        return project

    def _import(self, sources: list[Source], workspace: Path, name: str) -> tuple[GitRepository, list[dict[str, Any]]]:
        if len(sources) == 1:
            repo = _copy(sources[0], workspace, self._github)
            origins = [_origin(sources[0], repo, "")]
        else:
            # Outside the projects folder, where an interrupted import would look like a project.
            with tempfile.TemporaryDirectory(prefix="sonio-import-", ignore_cleanup_errors=True) as folder:
                targets = [Path(folder) / str(n) for n in range(len(sources))]
                with ThreadPoolExecutor(4, "clone") as pool:
                    copies = list(pool.map(partial(_copy, github=self._github), sources, targets))
                origins = [_origin(s, c, s.folder) for s, c in zip(sources, copies, strict=True)]
                workspace.mkdir()
                repo = GitRepository(workspace)
                repo.init("main")
                parts = "\n".join(f"- `{s.folder}`: {s.location}" for s in sources)
                (workspace / "README.md").write_text(f"# {name}\n\nConsists of:\n\n{parts}\n", "utf-8", newline="\n")
                repo.commit_all("Create project")
                for source, copy in zip(sources, copies, strict=True):
                    repo.add_repository(copy.path, source.folder, f"Add {source.location} as {source.folder}")
        return repo, origins

    def delete(self, project_id: str) -> None:
        """Delete a project with its files, its history and everything recorded about it. There is no way back."""
        workspace = self.workspace(self.get(project_id))
        leftover = self._settings.projects_dir / f"_deleted-{project_id[:12]}"
        moved = False
        try:
            with self._db.session() as s:
                project = s.get(Project, project_id, with_for_update=True)
                if project is None:
                    raise NotFoundError("This project does not exist.")
                name = project.name
                mine = Workflow.project_id == project_id
                if s.scalar(select(Workflow.id).where(mine, Workflow.status.in_(ACTIVE_WORKFLOW)).limit(1)):
                    raise ConflictError("Something is still being built in this project. Cancel it first.")
                workflows = list(s.scalars(select(Workflow.id).where(mine)))
                logs = list(s.scalars(select(CommandRun.log_path).where(CommandRun.project_id == project_id)))
                logs += s.scalars(select(AgentRun.transcript_path).where(AgentRun.workflow_id.in_(workflows)))
                for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):  # made by LangGraph
                    if s.scalar(text("SELECT to_regclass(:t)"), {"t": table}):
                        s.execute(text(f"DELETE FROM {table} WHERE thread_id = ANY(:w)"), {"w": workflows})  # noqa: S608
                s.delete(project)
                s.flush()
                # Last, because only this can fail when another program uses the files. Nothing is lost then.
                if workspace.exists():
                    try:
                        _rename(workspace, leftover)
                    except OSError as exc:
                        message = (
                            f"The folder {workspace} is in use. Close the programs that have it open, then try again."
                        )
                        raise ConflictError(message) from exc
                    moved = True
        except Exception:
            if moved:
                leftover.rename(workspace)
            raise
        self._events.emit("project.deleted", f"Deleted {name}", Scope())
        if moved:
            remove_tree(leftover)
        self._broker.forget(workspace)
        for log in filter(None, logs):
            Path(log).unlink(missing_ok=True)

    def update_settings(self, project_id: str, changes: dict[str, Any]) -> Project:
        with self._db.session() as s:
            project = s.get(Project, project_id)
            if project is None:
                raise NotFoundError("This project does not exist.")
            project.settings = {**project.settings, **changes}
            return project

    def files(self, project_id: str) -> list[dict[str, Any]]:
        workspace = self.workspace(self.get(project_id))
        tracked = GitRepository(workspace).tracked_files()
        return [
            {"path": f, "size": (workspace / f).stat().st_size}
            for f in tracked
            if not is_secret(Path(f).name) and not set(Path(f).parts) & PROTECTED
        ]

    def read_file(self, project_id: str, path: str) -> dict[str, Any]:
        target = resolve_in_workspace(self.workspace(self.get(project_id)), path)
        if not target.is_file():
            raise NotFoundError(f"{path} does not exist.")
        raw = target.read_bytes()[: _MAX_VIEW_BYTES + 1]
        if b"\0" in raw[:8000]:
            return {"path": path, "binary": True, "content": "", "truncated": False}
        content = raw[:_MAX_VIEW_BYTES].decode("utf-8", errors="replace")
        return {"path": path, "binary": False, "content": content, "truncated": len(raw) > _MAX_VIEW_BYTES}
