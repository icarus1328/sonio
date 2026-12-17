"""A lasting work folder for projects whose tools the agents choose themselves.

Package managers and compilers keep what they download and build next to the project or in the user's profile. Both
places are here and stay between commands: `files` is a copy of the project, `home` stands for the user's profile.
Confined programs can write to both, so nothing in them is trusted: before every command the copy is made equal to the
project, and what a command made is only taken over as plain files that the agent may write.
"""

import os
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

from aep.domain.errors import OperationCancelled, PolicyViolationError
from aep.execution.paths import resolve_in_workspace
from aep.execution.run_folder import SKIPPED, entries, is_link, link_packages, remove_tree
from aep.git_integration.repository import GitRepository

_MAX_FILE_BYTES = 5_000_000
_MAX_FILES = 500


class Sandbox:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.files = root / "files"
        self.home = root / "home"

    def prepare(self) -> None:
        """Empty the place for temporary files. The folders themselves must not lead anywhere else."""
        for folder in (self.files, self.home, self.home / "tools"):
            _real_folder(folder)
        _delete(self.files / ".aep")  # reports of earlier commands
        _delete(self.home / "tmp")
        _delete(self.home / "Packages")  # where Windows makes the folder for temporary files of a container
        (self.home / "tmp").mkdir()

    def update(self, workspace: Path, cancelled: Callable[[], bool]) -> None:
        """Make the copy equal to the project. What Git ignores stays, such as compiled files and packages."""
        packages: list[str] = []
        for entry, relative in entries(workspace, packages):
            if cancelled():
                raise OperationCancelled("The command was stopped because the run was cancelled.")
            target = self.files / relative
            if entry.is_dir():
                _real_folder(target)
            elif is_link(str(target)) or not target.is_file() or not _same(Path(entry.path), target):
                _delete(target)  # never written into, because it could be a link
                shutil.copy2(entry.path, target)
        for relative in packages:  # installed by the platform itself, for JavaScript
            _delete(self.files / relative)
            link_packages((workspace / relative).resolve(), self.files / relative)
        for relative in self._new(workspace):
            _delete(self.files / relative)

    def bring_back(self, workspace: Path, allowed: Callable[[str], bool]) -> list[str]:
        """Take over the files that a command made or changed. Returns their paths."""
        taken: list[str] = []

        def take(relative: str) -> None:
            source = self.files / relative
            if is_link(str(source)) or not source.is_file() or not allowed(relative):
                return
            try:
                target = resolve_in_workspace(workspace, relative)
            except PolicyViolationError:
                return
            if source.stat().st_size > _MAX_FILE_BYTES:
                return
            if len(taken) >= _MAX_FILES:
                raise PolicyViolationError(
                    f"The command made more than {_MAX_FILES} files. Only the first ones were kept. Put folders with "
                    "packages and compiled files into .gitignore."
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            taken.append(relative)

        for entry, relative in entries(workspace, []):
            inside = self.files / relative
            if entry.is_file() and self._inside(inside) and inside.is_file() and not _same(Path(entry.path), inside):
                take(relative)
        for relative in self._new(workspace, take):
            if (self.files / relative).is_file():
                take(relative)
        return taken

    def _inside(self, path: Path) -> bool:
        wanted = os.path.join(os.path.realpath(self.files), path.relative_to(self.files))
        return os.path.normcase(os.path.realpath(path)) == os.path.normcase(wanted)

    def _new(self, workspace: Path, take: Callable[[str], None] | None = None) -> Iterator[str]:
        """What is only in the copy and not ignored by Git: files, links, and folders that contain nothing else.

        A .gitignore that a command made counts from the level of folders where it is.
        """
        repository = GitRepository(workspace)
        level = [""]
        while level:
            found: list[tuple[str, bool]] = []
            for folder in level:
                with os.scandir(self.files / folder) as listed:
                    for entry in listed:
                        if entry.name.lower() not in SKIPPED:
                            relative = f"{folder}/{entry.name}".lstrip("/")
                            found.append((relative, entry.is_dir() and not is_link(entry.path)))
            if take:
                for relative, _ in found:
                    if relative.rsplit("/", 1)[-1] == ".gitignore" and not (workspace / relative).exists():
                        take(relative)
            unknown = [(p, folder) for p, folder in found if not (workspace / p).exists()]
            ignored = repository.ignored([f"{p}/" if folder else p for p, folder in unknown])
            level = [p for p, folder in found if folder and f"{p}/" not in ignored]
            for path, is_folder in unknown:
                if not is_folder and path not in ignored:
                    yield path

    def search_path(self) -> list[str]:
        """Where programs are found that were installed here."""
        tools = self.home / "tools"
        unpacked = [p for p in sorted(tools.iterdir()) if p.is_dir() and not is_link(str(p))]
        folders = [tools, tools / "bin", *(f for p in unpacked for f in (p / "bin", p))]
        folders += [self.home / p for p in ("go/bin", ".cargo/bin", ".local/bin", ".dotnet/tools", "npm")]
        return [str(f) for f in folders if f.is_dir()]

    def clear(self) -> None:
        """Forget what commands built. Downloads stay."""
        if self.root.exists():
            _delete(self.files)

    def remove(self) -> None:
        if self.root.exists():
            remove_tree(self.root)


def _same(a: Path, b: Path) -> bool:
    return a.stat().st_size == b.stat().st_size and a.read_bytes() == b.read_bytes()


def _delete(path: Path) -> None:
    if is_link(str(path)):
        if path.is_dir():
            path.rmdir()
        else:
            path.unlink()
    elif path.is_dir():
        remove_tree(path)
    elif path.exists():
        path.chmod(0o666)
        path.unlink()


def _real_folder(path: Path) -> None:
    if is_link(str(path)) or not path.is_dir():
        _delete(path)
        path.mkdir()
