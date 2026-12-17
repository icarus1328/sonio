"""Several agents at the same time.

Each task gets a working copy of the project, so that nobody sees half-finished files of others or changes what they are
testing. Finished work goes into the project one task at a time: first it takes over what others finished meanwhile, and
is checked again together with that. Every verified commit of the project was therefore tested as it is.

Where everything stands is in the database and in the working copies, so the work continues after a restart.
"""

import os
import threading
from collections.abc import Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import replace
from pathlib import Path

from aep.database.models import Task, Workflow
from aep.domain.errors import OperationCancelled
from aep.domain.states import TaskState
from aep.execution.run_folder import is_link, link_folder, package_folders, remove_tree
from aep.git_integration.repository import GitRepository
from aep.orchestration.context import RunContext
from aep.orchestration.engineering import EngineeringNodes
from aep.orchestration.services import Services, State

S = TaskState


class Places:
    """The working copies of a project. There is one for each agent, and it is used again for the next task.

    Windows remembers for every place which packages its code may read, which takes a while to set up.
    """

    def __init__(self, services: Services, ctx: RunContext, count: int) -> None:
        self._broker = services.broker
        self._home = ctx.workspace
        self._root = services.broker.worktrees(ctx.workspace)
        self._free = [self._root / str(n) for n in range(1, count + 1)]
        self._taken: dict[str, Path] = {}

    def _note(self, place: Path) -> Path:
        return place.with_name(f"{place.name}.task")

    def resume(self, begun: Iterable[str]) -> None:
        """Give tasks that were interrupted the working copy that they had, and remove all others."""
        begun = set(begun)
        self._root.mkdir(parents=True, exist_ok=True)
        for place in sorted(p for p in self._root.iterdir() if p.is_dir()):
            note = self._note(place)
            task = note.read_text("utf-8").strip() if note.is_file() else ""
            if task in begun and place in self._free and self._works(place):
                self._free.remove(place)
                self._taken[task] = place
            else:
                self._remove(place)

    @staticmethod
    def _works(place: Path) -> bool:
        return (place / ".git").is_file() and bool(GitRepository(place)._git("rev-parse", "HEAD", check=False).strip())

    def open(self, task_id: str) -> Path:
        place = self._taken.get(task_id)
        if place is None:
            place = self._taken[task_id] = self._free.pop(0)
            self._remove(place)
            GitRepository(self._home).add_worktree(place)
            self._note(place).write_text(task_id, "utf-8")
        for installed in package_folders(self._home):
            link = place / installed.relative_to(self._home)
            if not link.exists() and link.parent.is_dir():
                link_folder(installed, link)
        self._broker.adopt(place, self._home)
        return place

    def close(self, task_id: str) -> None:
        place = self._taken.pop(task_id)
        self._remove(place)
        self._free.append(place)

    def _remove(self, place: Path) -> None:
        self._note(place).unlink(missing_ok=True)
        if place.exists():
            for link in package_folders(place):  # only the link, never what it leads to
                if is_link(str(link)):
                    os.rmdir(link)
            remove_tree(place)
        GitRepository(self._home).prune_worktrees()


class TeamNodes:
    def __init__(self, services: Services, engineering: EngineeringNodes) -> None:
        self._s = services
        self._engineering = engineering

    def team(self, state: State) -> State:
        """Work on every task that can start, up to the number of agents that the developer chose."""
        ctx = self._s.context(state)
        agents = max(self._s.parallel(ctx), 1)
        stop = threading.Event()  # set when the work has to end; everybody finishes the current step
        ended: list[BaseException] = []
        working: dict[Future[None], str] = {}
        with self._s.db.session() as s:
            begun = [t.id for t in self._s.tasks.begun(s, ctx.workflow.id, self._s.max_repair_attempts)]
        places = Places(self._s, ctx, agents)
        places.resume(begun)
        with ThreadPoolExecutor(agents, thread_name_prefix="agent") as pool:
            while True:
                try:
                    if not stop.is_set():
                        for task_id in self._next(ctx, set(working.values()))[: agents - len(working)]:
                            with self._engineering.merging(ctx):  # not while packages are being installed
                                place = places.open(task_id)
                            own = replace(ctx, workspace=place, home=ctx.workspace)
                            working[pool.submit(self._work, own, task_id, stop)] = task_id
                except Exception as exc:  # noqa: BLE001 - raised again when everybody has stopped
                    stop.set()
                    ended.append(exc)
                if not working:
                    break
                done, _ = wait(working, return_when=FIRST_COMPLETED)
                for future in done:
                    task_id = working.pop(future)
                    if failed := future.exception():
                        stop.set()
                        ended.append(failed)
                    elif not stop.is_set():
                        places.close(task_id)
        if ended:
            with self._s.db.session() as s:
                if s.get_one(Workflow, ctx.workflow.id).control_request == "cancel":
                    places.resume([])
            if ctx.cancelled():  # whatever else went wrong while everything was stopped
                raise OperationCancelled("Stopped.")
            raise ended[0]
        return {"task_id": None, "failure": None}

    def _next(self, ctx: RunContext, working: set[str]) -> list[str]:
        """Tasks to start now: first those that were interrupted."""
        with self._s.db.session() as s:
            begun = [t.id for t in self._s.tasks.begun(s, ctx.workflow.id, self._s.max_repair_attempts)]
            ready = [t.id for t in self._s.tasks.ready(s, ctx.workflow.id, {*begun, *working})]
        return [t for t in dict.fromkeys([*begun, *ready]) if t not in working]

    def _work(self, ctx: RunContext, task_id: str, stop: threading.Event) -> None:
        """Take one task through its steps. The state of the task says which one is next."""
        most = self._s.max_repair_attempts
        while not stop.is_set():
            self._s.may_continue(ctx.workflow.id)
            with self._s.db.session() as s:
                task = s.get_one(Task, task_id)
            step: State = {"workflow_id": ctx.workflow.id, "task_id": task_id, "failure": task.last_error}
            if task.state == S.REVIEW_REQUIRED:
                self._verify(ctx, task)
            elif task.state in (S.COMPLETED, S.CANCELLED) or (task.state == S.FAILED and task.attempts >= most):
                return
            elif not task.attempts and task.state != S.FAILED:
                self._engineering.implement_in(ctx, step)
            elif task.attempts < most:
                self._engineering.repair_in(ctx, step)
            else:  # the last repair was interrupted
                self._engineering.submit(task_id, "The last repair was interrupted.")

    def _verify(self, ctx: RunContext, task: Task) -> None:
        checks, failure = self._engineering.check(ctx, task)
        last = task.attempts >= self._s.max_repair_attempts
        if failure and not last:
            self._engineering.fail(task.id, failure)
            return
        home = ctx.home or ctx.workspace
        project = GitRepository(home)
        with self._engineering.merging(ctx):
            self._engineering.commit(ctx, task, failure)
            before = project.head()
            if not ctx.repo.contains(before):
                managed = ctx.toolchain.managed()
                clashes = ctx.repo.take_over(before, lambda p: p in task.owned_paths and p not in managed)
                if clashes:
                    message = f"Two agents changed {', '.join(clashes)}. The version of the one it belongs to stays"
                    self._s.events.emit("task.clash", message[:500], ctx.scope(task.id), level="warning")
                if failure is None:
                    checks, failure = self._engineering.check(ctx, task)
                    if failure and not last:
                        failure = f"This works alone, but not together with what others finished:\n{failure}"
                        self._engineering.fail(task.id, failure)
                        return
            commit = ctx.repo.head()
            project.fast_forward(commit)
            self._engineering.store(replace(ctx, workspace=home), task, checks, failure, before, commit)
