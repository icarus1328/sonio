"""A lasting work folder for projects whose tools the agents choose themselves.

Package managers and compilers keep what they download and build next to the project or in the user's profile. Both
places are here and stay between commands: `files` is a copy of the project, `home` stands for the user's profile.
Confined programs can write to both, so nothing in them is trusted: before every command the copy is made equal to the
project, and what a command made is only taken over as plain files that the agent may write.
"""

import os
import re
import shutil
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from aep.domain.errors import AepError, OperationCancelled, PolicyViolationError
from aep.execution.paths import resolve_in_workspace
from aep.execution.run_folder import SKIPPED, entries, is_link, link_packages, remove_tree
from aep.git_integration.repository import GitRepository

_MAX_FILE_BYTES = 5_000_000
_MAX_FILES = 500
_STATE = "sonio-state"  # which state of the project the copy's repository shows
_GIT_CONFIG = "[core]\n\trepositoryformatversion = 0\n\tfilemode = false\n\tbare = false\n\tignorecase = true\n"


@dataclass(frozen=True)
class AgentCommit:
    """A commit that code in a container made in its copy."""

    message: str
    tree: str | None  # what it committed, if that could be read


Sig = tuple[int, int]  # size and time of the last change of a file


@dataclass
class Synced:
    """What one agent's shell last saw: every file of the project, in the project and in the copy.

    With it, a file that a program of the agent wrote in the copy is told apart from one that the agent changed in
    the project. Without it, or for another shell, the copy is made equal to the project again.
    """

    files: dict[str, tuple[Sig, Sig]] = field(default_factory=dict)
    known: bool = False  # only after the first time the copy was made equal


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

    def update(self, workspace: Path, cancelled: Callable[[], bool], seen: Synced | None = None) -> None:
        """Make the copy equal to the project. What Git ignores stays, such as compiled files and packages.

        With `seen`, the commands of one agent follow each other. What its programs wrote in the copy since the last
        command then stays, such as the data file of a server: only what changed in the project is copied again.
        """
        old = seen.files if seen and seen.known else None
        new: dict[str, tuple[Sig, Sig]] = {}
        packages: list[str] = []
        for entry, relative in entries(workspace, packages):
            if cancelled():
                raise OperationCancelled("The command was stopped because the run was cancelled.")
            target = self.files / relative
            if entry.is_dir():
                _real_folder(target)
                continue
            project, before = _sig(Path(entry.path)), (old or {}).get(relative)
            if before and before[0] == project and self._plain(target) and _sig(target) != before[1]:
                new[relative] = before  # a program wrote it, and the project has not changed since
                continue
            if is_link(str(target)) or not target.is_file() or not _same(Path(entry.path), target):
                _delete(target)  # never written into, because it could be a link
                shutil.copy2(entry.path, target)
            new[relative] = (project, _sig(target))
        for relative in packages:  # installed by the platform itself, for JavaScript
            _delete(self.files / relative)
            link_packages((workspace / relative).resolve(), self.files / relative)
        for relative in self._new(workspace):
            # A file that a program made stays for the agent's next commands. One that was in the project is gone
            # because the agent deleted it there.
            if old is None or relative in old or not self._plain(self.files / relative):
                _delete(self.files / relative)
        if seen:
            seen.files, seen.known = new, True

    def bring_back(self, workspace: Path, allowed: Callable[[str], bool], seen: Synced | None = None) -> list[str]:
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
            mark = _sig(source)  # before it is read: what a program writes meanwhile is seen the next time
            shutil.copyfile(source, target)
            taken.append(relative)
            if seen:
                seen.files[relative] = (_sig(target), mark)

        for entry, relative in entries(workspace, []):
            inside = self.files / relative
            if entry.is_file() and self._inside(inside) and inside.is_file() and not _same(Path(entry.path), inside):
                take(relative)
        for relative in self._new(workspace, take):
            if (self.files / relative).is_file():
                take(relative)
        return taken

    # Git. The copy has a repository of its own, so that agents can use git status, diff, log and commit.
    #
    # The repository of the project itself is never given to code in a container: its settings and hooks decide which
    # programs Git starts, and the platform runs Git there. The platform in turn never runs Git in the copy's
    # repository, for the same reason. It only writes a few plain files into it and reads a few back.

    def repository(self, workspace: Path) -> Path | None:
        """Make the copy's repository show the state of the project. Returns the folder with the project's history,
        which code in the container must be able to read, or nothing if the project has no commit yet."""
        real = workspace / ".git"
        if real.is_file():  # a working copy of one agent: its own state, and the history of the project
            own = (workspace / real.read_text("utf-8").partition(":")[2].strip()).resolve()
            common = (own / (own / "commondir").read_text("utf-8").strip()).resolve()
        else:
            own = common = real
        try:
            head = GitRepository(workspace).head()
        except AepError:
            return None
        index = own / "index"
        state = f"{head} {index.stat().st_mtime_ns if index.is_file() else 0}"
        git = self.files / ".git"
        marker = git / _STATE
        if not is_link(str(git)) and marker.is_file() and not is_link(str(marker)):
            if marker.read_text("utf-8", errors="replace").strip() == state:
                return common / "objects"
        _delete(git)  # whatever the code in the container made of it
        (git / "objects" / "info").mkdir(parents=True)
        (git / "refs" / "heads").mkdir(parents=True)
        (git / "HEAD").write_text("ref: refs/heads/work\n", "utf-8", newline="\n")
        (git / "refs" / "heads" / "work").write_text(f"{head}\n", "utf-8", newline="\n")
        (git / "config").write_text(_GIT_CONFIG, "utf-8", newline="\n")
        alternates = (common / "objects").as_posix()
        (git / "objects" / "info" / "alternates").write_text(f"{alternates}\n", "utf-8", newline="\n")
        if index.is_file():
            shutil.copyfile(index, git / "index")
        marker.write_text(state, "utf-8")
        return common / "objects"

    def agent_commit(self) -> AgentCommit | None:
        """The commit that code in the container made since `repository`, if there is one."""
        git = self.files / ".git"
        try:
            if not self._plain(git / _STATE) or not self._plain(git / "HEAD"):
                return None
            known = (git / _STATE).read_text("utf-8", errors="replace").split(" ")[0]
            head = (git / "HEAD").read_text("utf-8", errors="replace").strip()
            if head.startswith("ref: "):
                name = head[5:].strip()
                if ".." in name or not name.startswith("refs/") or not self._plain(git / name):
                    return None
                head = (git / name).read_text("utf-8", errors="replace").strip()
            if not re.fullmatch(r"[0-9a-f]{40}", head) or head == known:
                return None
            content = self.stored(head, "commit", 1_000_000)
            if content is None:
                return AgentCommit("Work of the agent", None)
            top, _, text = content.partition(b"\n\n")
            message = text.decode("utf-8", errors="replace").strip()[:2000] or "Work of the agent"
            tree = re.match(rb"tree ([0-9a-f]{40})\n", top)
            return AgentCommit(message, tree[1].decode() if tree else None)
        except OSError:
            return None

    def stored(self, name: str, kind: str, limit: int = 20_000_000) -> bytes | None:
        """An object of the copy's repository, read as a plain file: Git is never run there. None if it is not
        there as a file of its own, is of another kind, or is larger than the limit."""
        if not re.fullmatch(r"[0-9a-f]{40}", name):
            return None
        file = self.files / ".git" / "objects" / name[:2] / name[2:]
        try:
            if not self._plain(file) or file.stat().st_size > limit:
                return None
            reader = zlib.decompressobj()
            data = reader.decompress(file.read_bytes(), limit + 64)
            if reader.unconsumed_tail:
                return None  # more than the limit
        except (OSError, zlib.error):
            return None
        head, found, content = data.partition(b"\0")
        if not found or head != f"{kind} {len(content)}".encode():
            return None
        return content

    def committed(
        self, tree: str, known: Callable[[str], dict[str, tuple[str, str]] | None]
    ) -> dict[str, tuple[str, str]] | None:
        """Every file of a tree that code in the container committed, as path: (mode, object). Folders that the
        commit did not change are not in the copy: `known` lists those from the history of the project."""
        files: dict[str, tuple[str, str]] = {}
        todo = [("", tree)]
        while todo:
            folder, name = todo.pop()
            data = self.stored(name, "tree", 5_000_000)
            if data is None:
                rest = known(name)
                if rest is None:
                    return None
                files |= {f"{folder}{path}": entry for path, entry in rest.items()}
                continue
            while data:
                head, found, more = data.partition(b"\0")
                mode, _, raw = head.partition(b" ")
                if not found or len(more) < 20 or not raw:
                    return None
                try:
                    path = folder + raw.decode("utf-8")
                except UnicodeDecodeError:
                    return None
                entry, data = more[:20].hex(), more[20:]
                if mode == b"40000":
                    todo.append((f"{path}/", entry))
                else:
                    files[path] = (mode.decode("ascii", errors="replace"), entry)
                if len(files) > 200_000:
                    return None
        return files

    def _plain(self, path: Path) -> bool:
        """Whether a file is really in the copy, and not a link that leads somewhere else."""
        return path.is_file() and not is_link(str(path)) and self._inside(path)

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


def _sig(path: Path) -> Sig:
    found = path.stat()
    return found.st_size, found.st_mtime_ns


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
