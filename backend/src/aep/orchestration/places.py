"""The working copies of a project, one for each agent that works at the same time as others."""

import os
import threading
from collections.abc import Iterable
from pathlib import Path

from aep.execution.broker import ExecutionBroker
from aep.execution.run_folder import is_link, link_folder, package_folders, remove_tree
from aep.git_integration.repository import GitRepository


class Places:
    """The working copies of a project. There is one for each agent, and it is used again for the next task.

    Windows remembers for every place which packages its code may read, which takes a while to set up.
    """

    def __init__(self, broker: ExecutionBroker, home: Path, count: int) -> None:
        self._broker = broker
        self._home = home
        self._root = broker.worktrees(home)
        self._free = [self._root / str(n) for n in range(1, count + 1)]
        self._taken: dict[str, Path] = {}

        self._lock = threading.RLock()  # agents that compete open places of their own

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
        with self._lock:
            return self._open(task_id)

    def _open(self, task_id: str) -> Path:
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
        with self._lock:
            place = self._taken.pop(task_id)
            self._remove(place)
            self._free.insert(0, place)

    def choose(self, task_id: str, winner: str) -> Path:
        """Go on with the working copy of the one who won, instead of the first one."""
        with self._lock:
            if winner != task_id:
                self.close(task_id)
                self._taken[task_id] = self._taken.pop(winner)
                self._note(self._taken[task_id]).write_text(task_id, "utf-8")
            return self._taken[task_id]

    def _remove(self, place: Path) -> None:
        self._note(place).unlink(missing_ok=True)
        if place.exists():
            for link in package_folders(place):  # only the link, never what it leads to
                if is_link(str(link)):
                    os.rmdir(link)
            remove_tree(place)
        GitRepository(self._home).prune_worktrees()
