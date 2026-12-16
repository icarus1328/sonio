"""A temporary copy of a project, in which its code runs.

Code never runs in the project folder itself, and Windows does not let it write there. Whatever it does to files,
including its own source and the tests, happens to a copy that is thrown away afterwards. The copy has no Git
repository.
"""

import logging
import os
import shutil
import stat
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from aep.domain.errors import OperationCancelled
from aep.execution.paths import PROTECTED

log = logging.getLogger(__name__)

_SKIPPED = PROTECTED | {"__pycache__"}  # compiled files could differ from the source next to them
_MAX_COLLECTED_BYTES = 20_000_000


class RunFolder:
    """`files` holds the copy and is the working directory. `home` is for temporary files and settings."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.files = root / "files"
        self.home = root / "home"

    def fill(self, workspace: Path, cancelled: Callable[[], bool]) -> None:
        (self.home / "tmp").mkdir(parents=True)
        self.files.mkdir()
        with ThreadPoolExecutor(8, "copy") as pool:
            jobs = []
            for source, relative in _entries(workspace):
                if cancelled():
                    pool.shutdown(cancel_futures=True)
                    raise OperationCancelled("The command was stopped because the run was cancelled.")
                target = self.files / relative
                if source.is_dir():
                    target.mkdir()
                else:
                    jobs.append(pool.submit(shutil.copyfile, source.path, target))
            for job in jobs:
                job.result()

    def fill_with(self, files: dict[str, Path]) -> None:
        """Only these files, under the given names."""
        (self.home / "tmp").mkdir(parents=True)
        self.files.mkdir()
        for name, source in files.items():
            shutil.copyfile(source, self.files / name)

    def collect(self, paths: Sequence[str]) -> dict[str, bytes]:
        """Files that the code left behind. They are untrusted."""
        found = {}
        root = os.path.realpath(self.files)
        for path in paths:
            target = os.path.realpath(self.files / path)
            # A link could make the platform read something else.
            if os.path.normcase(target) != os.path.normcase(os.path.join(root, *path.split("/"))):
                continue
            if os.path.isfile(target) and os.path.getsize(target) <= _MAX_COLLECTED_BYTES:
                found[path] = Path(target).read_bytes()
        return found

    def remove(self) -> None:
        remove_tree(self.root)


def _entries(workspace: Path) -> Iterator[tuple[os.DirEntry[str], str]]:
    """Files and folders to copy, each folder before its content. Links are left out, because they can lead anywhere."""
    pending = [(str(workspace), "")]
    while pending:
        folder, prefix = pending.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name.lower() in _SKIPPED or entry.is_symlink() or entry.is_junction():
                    continue
                yield entry, prefix + entry.name
                if entry.is_dir():
                    pending.append((entry.path, f"{prefix}{entry.name}/"))


def remove_tree(folder: Path) -> None:
    """Delete a folder that untrusted code could write to. A remainder is tried again at the next start."""

    def retry(function: Callable[..., Any], path: str, _: BaseException) -> None:
        try:
            os.chmod(path, stat.S_IWRITE)
            function(path)
        except OSError as exc:
            log.warning("could not delete a run folder completely", extra={"path": path, "error": str(exc)})

    # The prefix also reaches names that Windows normally refuses, such as "nul" or very long ones.
    # rmtree removes links themselves and does not follow them.
    shutil.rmtree(f"\\\\?\\{os.path.abspath(folder)}", onexc=retry)
