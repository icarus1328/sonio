"""Offering finished work to the repository that it came from, as a pull request on GitHub.

Nothing happens by itself: the developer sees what will be published and where, and starts it.
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from aep.database.models import Deliverable, Project, Workflow
from aep.database.session import Database
from aep.domain.errors import ConflictError, InvalidInputError, NotFoundError
from aep.domain.states import WorkflowStatus
from aep.git_integration.github import GitHubConnection
from aep.git_integration.repository import GitRepository
from aep.observability.events import EventLog, Scope
from aep.project_management.projects import ProjectService
from aep.project_management.sources import parse_source

_MOST_CRITERIA = 60


@dataclass(frozen=True)
class _Target:
    repository: str  # owner/name
    address: str
    base: str


class PullRequests:
    def __init__(self, db: Database, events: EventLog, projects: ProjectService, github: GitHubConnection) -> None:
        self._db = db
        self._events = events
        self._projects = projects
        self._github = github

    def _read(self, workflow_id: str) -> tuple[Workflow, Project, dict[str, Any]]:
        with self._db.session() as s:
            workflow = s.get(Workflow, workflow_id)
            if workflow is None:
                raise NotFoundError("This workflow does not exist.")
            report = s.scalar(select(Deliverable.report).where(Deliverable.workflow_id == workflow_id))
            return workflow, s.get_one(Project, workflow.project_id), report or {}

    @staticmethod
    def _target(workflow: Workflow, project: Project) -> _Target:
        if workflow.status != WorkflowStatus.COMPLETED or not workflow.branch:
            raise ConflictError("Only finished work can become a pull request.")
        if len(project.sources) != 1 or not str(project.sources[0]["location"]).startswith("https://github.com/"):
            raise ConflictError("A pull request needs a project that was started from one repository on GitHub.")
        source = parse_source(project.sources[0]["location"])
        repository = source.address.removeprefix("https://github.com/").removesuffix(".git")
        return _Target(repository, source.address, project.sources[0]["branch"])

    @staticmethod
    def branch_of(workflow: Workflow) -> str:
        return f"sonio/{workflow.id[:8]}"

    def preview(self, workflow_id: str) -> dict[str, Any]:
        """What would be published, or why that is not possible."""
        workflow, project, report = self._read(workflow_id)
        try:
            target = self._target(workflow, project)
        except ConflictError as exc:
            return {"possible": False, "reason": exc.message, "url": workflow.pull_request}
        repo = GitRepository(self._projects.workspace(project))
        commits = repo.count(project.sources[0]["commit"], str(workflow.branch))
        first = next((line for line in workflow.request.splitlines() if line.strip()), project.name)
        return {
            "possible": True,
            "reason": None,
            "url": workflow.pull_request,
            "repository": target.repository,
            "base": target.base,
            "branch": self.branch_of(workflow),
            "account": self._github.account,
            "commits": commits,
            "title": first.strip()[:100],
            "body": describe(report),
        }

    def open(self, workflow_id: str, title: str, body: str) -> str:
        """Push the branch of the work, never anything else, and ask for it to be merged."""
        workflow, project, _ = self._read(workflow_id)
        target = self._target(workflow, project)
        if workflow.pull_request:
            raise ConflictError("There is a pull request for this work already.")
        if not title.strip():
            raise InvalidInputError("The pull request needs a title.")
        if self._github.account is None:
            raise ConflictError("No GitHub account is connected. Connect one in Protocols.")
        repo = GitRepository(self._projects.workspace(project))
        branch = self.branch_of(workflow)
        repo.push(str(workflow.branch), self._github.address(target.address), branch)
        address = self._github.request_merge(target.repository, branch, target.base, title.strip(), body)
        with self._db.session() as s:
            s.get_one(Workflow, workflow_id).pull_request = address
            scope = Scope(project_id=project.id, workflow_id=workflow_id)
            self._events.emit("github.pull_request", f"Pull request opened: {address}", scope, session=s)
        return address


def _cell(text: object) -> str:
    return str(text or "").replace("|", "\\|").replace("\n", " ")


def describe(report: dict[str, Any]) -> str:
    """The text of the pull request, from what was recorded when the work was verified."""
    if not report:
        return ""
    criteria = report["criteria"]
    confirmed = sum(c["status"] == "VERIFIED" for c in criteria)
    lines = [report["request"].strip(), "", "## Checked", ""]
    lines.append(f"{confirmed} of {len(criteria)} acceptance criteria were confirmed by a test that was run.")
    if tests := report["tests"]:
        lines.append(f"All tests: {tests['passed']} passed, {tests['failed']} failed, {tests['skipped']} skipped.")
    lines += ["", "| Criterion | Result | Test |", "|---|---|---|"]
    lines += [
        f"| {_cell(c['statement'])} | {_cell(str(c['status']).replace('_', ' ').lower())} | {_cell(c['evidence'])} |"
        for c in criteria[:_MOST_CRITERIA]
    ]
    if len(criteria) > _MOST_CRITERIA:
        lines.append(f"\n{len(criteria) - _MOST_CRITERIA} more are in the delivery report in `docs/delivery`.")
    lines += ["", "Written by language models with Sonio. Please review it before merging."]
    return "\n".join(lines)
