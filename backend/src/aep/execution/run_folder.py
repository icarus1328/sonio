"""A temporary copy of a project, in which its code runs.

Code never runs in the project folder itself, and Windows does not let it write there. Whatever it does to files,
including its own source and the tests, happens to a copy that is thrown away afterwards. The copy has no Git
repository.
"""

import _winapi
import logging
import os
import shutil
import stat
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from aep.domain.errors import OperationCancelled
from aep.execution.paths import PROTECTED, is_secret

log = logging.getLogger(__name__)

SKIPPED = PROTECTED | {"__pycache__"}  # compiled files could differ from the source next to them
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
            packages: list[str] = []
            for source, relative in entries(workspace, packages):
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
        for relative in packages:
            link_packages((workspace / relative).resolve(), self.files / relative)

    def fill_with(self, files: Mapping[str, Path | bytes]) -> None:
        """Only these files, under the given names."""
        (self.home / "tmp").mkdir(parents=True)
        self.files.mkdir()
        for name, source in files.items():
            if isinstance(source, bytes):
                (self.files / name).write_bytes(source)
            else:
                shutil.copyfile(source, self.files / name)

    def take(self, folder: str, target: Path) -> None:
        """Copy a folder that the code made to a new place. Copies get the permissions of that place, and links stay."""
        root = f"\\\\?\\{os.path.abspath(self.files / folder)}"
        to = f"\\\\?\\{os.path.abspath(target)}"
        with ThreadPoolExecutor(16, "take") as pool:
            jobs = []
            for path, folders, names in os.walk(root, followlinks=False):
                here = to + path[len(root) :]
                os.makedirs(here)
                folders[:] = [f for f in folders if not is_link(os.path.join(path, f))]
                for name in names:
                    if not is_link(os.path.join(path, name)):
                        jobs.append(pool.submit(shutil.copyfile, os.path.join(path, name), os.path.join(here, name)))
            for job in jobs:
                job.result()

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


def is_link(path: str) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def package_folders(workspace: Path) -> list[Path]:
    """Folders with installed packages: an environment of Python, or npm packages. Projects can have several parts."""
    found = []
    for folder, inside, _ in os.walk(workspace):
        found += [Path(folder, name) for name in (".venv", "node_modules") if name in inside]
        inside[:] = [f for f in inside if f.lower() not in SKIPPED and not is_link(os.path.join(folder, f))]
    return found


def link_folder(folder: Path, link: Path) -> None:
    _winapi.CreateJunction(str(folder), str(link))


def link_packages(installed: Path, target: Path) -> None:
    """Link every installed package into a folder of its own, where tools can also put their temporary files.

    Packages can be tens of thousands of files. The code can read them through the links, and Windows does not let it
    write to where they really are.
    """
    target.mkdir()
    for entry in os.scandir(installed):
        if not entry.is_dir() or is_link(entry.path) or (entry.name.startswith(".") and entry.name != ".bin"):
            continue
        if entry.name.startswith("@"):
            link_packages(Path(entry.path), target / entry.name)
        else:
            _winapi.CreateJunction(entry.path, str(target / entry.name))


def entries(workspace: Path, packages: list[str]) -> Iterator[tuple[os.DirEntry[str], str]]:
    """Files and folders to copy, each folder before its content. Links are left out, because they can lead anywhere,
    and so are files that hold credentials, such as .env.

    Folders with installed npm packages are added to `packages` instead.
    """
    pending = [(str(workspace), "")]
    while pending:
        folder, prefix = pending.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                packed = entry.name.lower() == "node_modules" and entry.is_dir()
                # Working copies of several agents share the packages of the project through a junction.
                if entry.is_symlink() or (entry.is_junction() and not packed):
                    continue
                if packed:
                    packages.append(prefix + entry.name)
                if entry.name.lower() in SKIPPED:
                    continue
                # Keys and passwords of the developer stay out of every copy: what an agent can read there, it can
                # print, and what it prints is sent to its model.
                if is_secret(entry.name) and not entry.is_dir():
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
