"""A small, safe wrapper around the git command line."""

import re
import subprocess
from collections.abc import Callable
from pathlib import Path

from aep.domain.errors import AepError, ConflictError

_IDENTITY = ["-c", "user.name=Sonio Agent", "-c", "user.email=sonio-agent@localhost"]
# Repository content is written by models, so nothing in it may make git run a program.
_SAFE = ["-c", "core.hooksPath=NUL", "-c", "core.fsmonitor=false", "-c", "core.quotePath=false"]
_SAFE += ["-c", "commit.gpgsign=false", "-c", "protocol.ext.allow=never"]


class GitError(AepError):
    code = "git_error"


# A repository from the internet may only be fetched over HTTPS, whatever it or the user's settings say.
_REMOTE = ["-c", "protocol.allow=never", "-c", "protocol.https.allow=always", "-c", "core.longpaths=true"]


def run_git(cwd: Path, *args: str, timeout: float = 120, check: bool = True, given: str | bytes = "") -> str:
    result = subprocess.run(
        ["git", *_SAFE, *_IDENTITY, *args],
        cwd=cwd,
        capture_output=True,
        timeout=timeout,
        env=_environment(cwd),
        input=given.encode() if isinstance(given, str) else given,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    out = result.stdout.decode("utf-8", errors="replace")
    if check and result.returncode != 0:
        err = result.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(f"git {args[0]} failed: {err or out.strip()}"[:2000])
    return out


def _environment(cwd: Path) -> dict[str, str]:
    import os

    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    # Without this, git run in a project that lost its .git would silently act on the platform's own repository.
    env["GIT_CEILING_DIRECTORIES"] = str(cwd.parent)
    # Stored sign-ins are used, but nobody may be asked for one in the middle of a request.
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    # Large files would be fetched from whatever server the repository names. Their placeholders stay instead.
    env["GIT_LFS_SKIP_SMUDGE"] = "1"
    return env


def _explain(address: str, branch: str | None, problem: str) -> str:
    lower = problem.lower()
    if "remote branch" in lower and "not found" in lower:
        return f"{address} has no branch '{branch}'."
    if "not found" in lower or "authentication" in lower or "could not read username" in lower or "403" in lower:
        return (
            f"{address} was not found. Check the link. If the repository is private, connect a GitHub account "
            "that can read it in Protocols."
        )
    if "could not resolve host" in lower or "failed to connect" in lower or "timed out" in lower:
        return f"GitHub could not be reached to download {address}. Check the internet connection."
    return f"{address} could not be downloaded: {problem[-600:]}"


class GitRepository:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _git(self, *args: str, check: bool = True) -> str:
        return run_git(self.path, *args, check=check)

    @property
    def exists(self) -> bool:
        return (self.path / ".git").exists()

    def init(self, branch: str = "main") -> None:
        self._git("init", "-q", "-b", branch)

    @staticmethod
    def clone(source: Path, target: Path) -> "GitRepository":
        run_git(target.parent, "clone", "-q", "--no-hardlinks", "--", str(source), str(target), timeout=900)
        repo = GitRepository(target)
        repo._git("remote", "remove", "origin", check=False)  # nothing can be pushed back by accident
        return repo

    @staticmethod
    def download(address: str, branch: str | None, target: Path, access: str | None = None) -> "GitRepository":
        """Clone a repository from GitHub, without submodules and without a way to push back by accident.

        `access` is the same address with the account to use.
        """
        chosen = ["--branch", branch] if branch else []
        options = ["-q", "--single-branch", "--no-tags", *chosen]
        try:
            run_git(target.parent, *_REMOTE, "clone", *options, "--", access or address, str(target), timeout=1800)
        except subprocess.TimeoutExpired as exc:
            raise GitError(f"Downloading {address} took longer than 30 minutes.") from exc
        except GitError as exc:
            raise GitError(_explain(address, branch, exc.message)) from exc
        repo = GitRepository(target)
        repo._git("remote", "remove", "origin", check=False)
        return repo

    def add_repository(self, other: Path, folder: str, title: str) -> None:
        """Put another repository into a folder of this one, with its history, as `git subtree add` does."""
        self._git("fetch", "-q", "--no-tags", str(other), "HEAD")
        commit = self._git("rev-parse", "FETCH_HEAD").strip()
        self._git("merge", "-q", "-s", "ours", "--no-commit", "--allow-unrelated-histories", commit)
        self._git("-c", "core.longpaths=true", "read-tree", f"--prefix={folder}/", "-u", commit)
        head = self.head()
        note = f"git-subtree-dir: {folder}\ngit-subtree-mainline: {head}\ngit-subtree-split: {commit}"
        self._git("commit", "-q", "--no-verify", "-m", f"{title}\n\n{note}")

    def head(self) -> str:
        return self._git("rev-parse", "HEAD").strip()

    def current_branch(self) -> str:
        return self._git("rev-parse", "--abbrev-ref", "HEAD").strip()

    def branch_exists(self, name: str) -> bool:
        return bool(self._git("branch", "--list", name).strip())

    def merge_base(self, a: str, b: str) -> str:
        return self._git("merge-base", a, b).strip()

    def stash(self, message: str) -> None:
        """Set uncommitted changes aside without losing them."""
        self._git("stash", "push", "-q", "--include-untracked", "-m", message)

    def status(self) -> list[str]:
        return [line for line in self._git("status", "--porcelain", "-uall").splitlines() if line]

    def switch(self, branch: str, *, create: bool = False) -> None:
        self._git("switch", "-q", *(["-c"] if create else []), branch)

    def commit_all(self, message: str) -> str | None:
        """Commit every change. Returns the commit, or None if there was nothing to commit."""
        self._git("add", "-A")
        if not self._git("diff", "--cached", "--name-only").strip():
            return None
        self._git("commit", "-q", "--no-verify", "-m", message)
        return self.head()

    def files_of(self, tree: str) -> dict[str, tuple[str, str]] | None:
        """Every file of a tree or commit as path: (mode, object). None if this repository does not have it."""
        if not re.fullmatch(r"[0-9a-f]{40}|HEAD", tree):
            return None
        try:
            listed = self._git("ls-tree", "-r", "-z", tree)
        except GitError:
            return None
        found = {}
        for entry in listed.split("\0"):
            head, _, path = entry.partition("\t")
            if path:
                mode, _, name = head.split(" ")
                found[path] = (mode, name)
        return found

    def commit_exactly(
        self, message: str, tree: str, files: dict[str, tuple[str, str]], content: Callable[[str], bytes | None]
    ) -> bool:
        """Commit these files and nothing else, whatever else has changed in the folder. `content` gives a file that
        this repository does not have yet. Returns False, with nothing changed, if that does not lead to `tree`."""
        before = self.files_of("HEAD") or {}
        lines = [f"0 {'0' * 40}\t{path}" for path in before.keys() - files.keys()]
        try:
            self._git("read-tree", "HEAD")  # the index as it was committed; the files in the folder stay
            for path, (mode, name) in files.items():
                if before.get(path) == (mode, name):
                    continue
                if mode not in ("100644", "100755") or not re.fullmatch(r"[0-9a-f]{40}", name):
                    return False  # a link or another repository: not something to rebuild from pieces
                if not self._has(name):
                    data = content(name)
                    if data is None or run_git(self.path, "hash-object", "-w", "--stdin", given=data).strip() != name:
                        return False
                lines.append(f"{mode} {name}\t{path}")
            if not lines:
                return True  # nothing differs from the last commit
            run_git(self.path, "update-index", "--index-info", given="\n".join(lines) + "\n")
            if self._git("write-tree").strip() != tree:
                self._git("read-tree", "HEAD")
                return False
            self._git("commit", "-q", "--no-verify", "-m", message)
            return True
        except GitError:
            self._git("read-tree", "HEAD", check=False)
            return False

    def _has(self, name: str) -> bool:
        return bool(self._git("cat-file", "-t", name, check=False).strip())

    def changed_files(self, base: str, head: str = "HEAD") -> list[dict[str, object]]:
        files: list[dict[str, object]] = []
        kinds = {
            p[1]: p[0][0]
            for line in self._git("diff", "--no-renames", "--name-status", base, head).splitlines()
            if len(p := line.split("\t")) == 2
        }
        for line in self._git("diff", "--no-renames", "--numstat", base, head).splitlines():
            added, removed, path = line.split("\t", 2)
            files.append(
                {
                    "path": path,
                    "change": {"A": "added", "D": "deleted"}.get(kinds.get(path, "M"), "modified"),
                    "added": int(added) if added.isdigit() else 0,
                    "removed": int(removed) if removed.isdigit() else 0,
                }
            )
        return files

    def diff(self, base: str, head: str = "HEAD") -> str:
        return self._git("diff", "--no-ext-diff", "--no-textconv", "--no-renames", base, head)

    # Working copies for several agents

    def add_worktree(self, path: Path) -> "GitRepository":
        """Another working copy of the current commit. It shares the history and makes commits without a branch."""
        self._git("worktree", "prune")
        path.parent.mkdir(parents=True, exist_ok=True)
        self._git("-c", "core.longpaths=true", "worktree", "add", "-q", "--detach", str(path), "HEAD")
        # Two engineers often write the same file of a package, where the lines of both belong.
        attributes = self.path / ".git" / "info" / "attributes"
        rule = "__init__.py merge=union"
        known = attributes.read_text("utf-8") if attributes.is_file() else ""
        if rule not in known.splitlines():
            attributes.write_text(f"{known.rstrip()}\n{rule}\n".lstrip(), "utf-8", newline="\n")
        return GitRepository(path)

    def prune_worktrees(self) -> None:
        self._git("worktree", "prune")

    def contains(self, commit: str) -> bool:
        return self._git("rev-list", "--count", f"HEAD..{commit}").strip() == "0"

    def fast_forward(self, commit: str) -> None:
        self._git("merge", "-q", "--ff-only", commit)

    def take_over(self, commit: str, mine: Callable[[str], bool]) -> list[str]:
        """Merge the finished work of others. Returns the files that both sides changed in the same place.

        Of those, the whole version of one side stays: this one if `mine` says so, and otherwise the other one.
        """
        message = "Take over the work of others"
        merge = ["merge", "-q", "--no-ff", "--no-verify", "-m", message, commit]
        try:
            self._git(*merge)
            return []
        except GitError:
            unclear = [f for f in self._git("diff", "--name-only", "--diff-filter=U", "-z").split("\0") if f]
            if not unclear:
                raise
        for path in unclear:
            side = "--ours" if mine(path) else "--theirs"
            try:
                self._git("checkout", side, "--", path)
                self._git("add", "--", path)
            except GitError:  # that side deleted it
                self._git("rm", "-q", "--cached", "--ignore-unmatch", "--", path)
                (self.path / path).unlink(missing_ok=True)
        self._git("commit", "-q", "--no-verify", "-m", message)
        return unclear

    def merge_work(self, commit: str, message: str, clashes: str = "stop") -> list[str]:
        """Merge a commit into this branch. Returns the files that both sides changed in the same place.

        What happens to those is said by `clashes`: with "stop" nothing at all is merged, with "markers" they hold
        both versions between the markers of Git, and with "project" or "task" the whole file of that side stays.
        """
        try:
            self._git("merge", "-q", "--no-ff", "--no-verify", "-m", message, commit)
            return []
        except GitError:
            unclear = [f for f in self._git("diff", "--name-only", "--diff-filter=U", "-z").split("\0") if f]
            if not unclear or clashes == "stop":
                self._git("merge", "--abort", check=False)
                if not unclear:
                    raise
                return unclear
        for path in unclear:
            try:
                if clashes != "markers":
                    self._git("checkout", "--ours" if clashes == "project" else "--theirs", "--", path)
                self._git("add", "--", path)
            except GitError:  # that side deleted it
                self._git("rm", "-q", "--cached", "--ignore-unmatch", "--", path)
                (self.path / path).unlink(missing_ok=True)
        self._git("commit", "-q", "--no-verify", "-m", message)
        return unclear

    def keep(self, name: str, commit: str) -> None:
        """Give a commit a name, so that Git does not clear it away while no branch leads to it."""
        self._git("update-ref", f"refs/sonio/{name}", commit)

    def committed_text(self, path: str) -> str | None:
        """The last committed version of a file, or None if it has none."""
        if not self._git("ls-tree", "--name-only", "HEAD", "--", path, check=False).strip():
            return None
        return self._git("show", f"HEAD:{path}")

    def ignored(self, paths: list[str]) -> set[str]:
        """Those that .gitignore excludes. Folders need a slash at the end."""
        if not paths:
            return set()
        rules = self._rules(paths)
        # In a file with Windows line endings, Git takes an empty line for a rule, which excludes every folder with a
        # slash at the end. For those, the rules tell it about something inside of the folder.
        unclear = {f"{p}x": p for p in paths if p.endswith("/") and rules.get(p) == ""}
        inside = self._rules(list(unclear)) if unclear else {}
        found = {p for p, rule in rules.items() if rule and not rule.startswith("!")}
        return found | {unclear[p] for p, rule in inside.items() if rule and not rule.startswith("!")}

    def _rules(self, paths: list[str]) -> dict[str, str]:
        """The last rule of a .gitignore that fits each path."""
        options = ["check-ignore", "-v", "-z", "--stdin", "--no-index"]
        fields = run_git(self.path, *options, check=False, given="\0".join(paths)).split("\0")
        return {fields[i + 3]: fields[i + 2] for i in range(0, len(fields) - 3, 4)}

    def tracked_files(self) -> list[str]:
        listed = self._git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
        return sorted(f for f in listed.split("\0") if f and (self.path / f).is_file())

    def count(self, base: str, head: str) -> int:
        return int(self._git("rev-list", "--count", f"{base}..{head}").strip())

    def push(self, branch: str, address: str, name: str) -> None:
        """Publish one branch under `name`. What is there already is never overwritten."""
        shown = re.sub(r"//[^/@]*@", "//", address)
        try:
            run_git(self.path, *_REMOTE, "push", "-q", address, f"refs/heads/{branch}:refs/heads/{name}", timeout=900)
        except subprocess.TimeoutExpired as exc:
            raise GitError(f"Sending the branch to {shown} took longer than 15 minutes.") from exc
        except GitError as exc:
            lower = exc.message.lower()
            if any(w in lower for w in ("403", "permission", "denied", "not found", "authentication", "username")):
                raise GitError(f"The connected account may not write to {shown}. Nothing was published.") from exc
            if "rejected" in lower:
                raise GitError(f"{shown} has another branch called {name}. Nothing was published.") from exc
            raise GitError(f"The branch could not be sent to {shown}: {exc.message[-600:]}") from exc

    def log(self, limit: int = 50) -> list[dict[str, str]]:
        raw = self._git("log", f"-{limit}", "--format=%H%x1f%an%x1f%aI%x1f%s", check=False)
        keys = ("sha", "author", "at", "subject")
        return [dict(zip(keys, line.split("\x1f"), strict=True)) for line in raw.splitlines() if "\x1f" in line]

    def merge(self, branch: str, into: str, message: str) -> str:
        if self.status():
            raise ConflictError("The workspace has uncommitted changes. Commit or remove them before merging.")
        previous = self.current_branch()
        self.switch(into)
        try:
            self._git("merge", "--no-ff", "--no-verify", "-q", "-m", message, branch)
        except GitError as exc:
            self._git("merge", "--abort", check=False)
            self.switch(previous)
            raise ConflictError(f"The branch could not be merged into {into}. {exc.message}") from exc
        return self.head()
