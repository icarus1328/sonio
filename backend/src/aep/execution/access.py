"""Which files a container may open, and installed programs that it could not open by itself.

Windows lets containers read installed programs only in some places, such as most of C:\\Program Files. Programs in
other places are copied once to a folder of the platform. Nothing is changed where they are installed.

Two programs are always copied, because they have to change a little. Node talks to the programs it starts through
pipes with names of its own, and a container may only make pipes whose names start with LOCAL: it would try again for
ever. Python makes temporary folders that only the account may open, which shuts out the container itself.
"""

import functools
import hashlib
import itertools
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PureWindowsPath

from aep.domain.errors import IsolationUnavailableError
from aep.execution.run_folder import is_link, remove_tree

log = logging.getLogger(__name__)

ALL_CONTAINERS = "S-1-15-2-1"
_READ, _READ_ATTRIBUTES, _SYNCHRONIZE = 0x1, 0x80, 0x100000
_GENERIC_READ = 0x80000000 | 0x10000000  # or everything
_ALLOWED, _INHERIT_ONLY = 0, 0x8
_KEEP_INHERITING = 0x100 | 0x400  # SE_DACL_AUTO_INHERIT_REQ and SE_DACL_AUTO_INHERITED
_MAX_NEEDED_BYTES = 2_000_000_000
_SAMPLE = 5
_PIPE_OF_NODE = rb"\\?\pipe\uv\%llu-%lu"
_PIPE_IN_CONTAINER = rb"\\?\pipe\LOCAL\%llu".ljust(len(_PIPE_OF_NODE), b"\0")
_ADMINISTRATORS = {"S-1-5-18", "S-1-5-32-544"}
_MAX_PROGRAM_BYTES = 300_000_000  # editors are in the search path, too, and nobody needs them in a container

# Node and Python need small changes to work in a container. The files say which.
HELPERS = Path(__file__).with_name("in_container")


def current_user_sid() -> str:
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    user, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
    return str(win32security.ConvertSidToStringSid(user))


def may_read(path: Path, *sids: str) -> bool:
    """Whether the permissions of a file or folder name one of these identities."""
    import pywintypes
    import win32security

    try:
        security = win32security.GetFileSecurity(str(path), win32security.DACL_SECURITY_INFORMATION)
    except pywintypes.error:
        return False
    acl = security.GetSecurityDescriptorDacl()
    for index in range(acl.GetAceCount() if acl else 0):
        try:
            ace = acl.GetAce(index)
        except NotImplementedError:  # a kind that pywin32 does not know, which names no container
            continue
        (kind, flags), mask, sid = ace[0], ace[1], ace[-1]
        if kind == _ALLOWED and not flags & _INHERIT_ONLY and mask & (_READ | _GENERIC_READ):
            if win32security.ConvertSidToStringSid(sid) in sids:
                return True
    return False


def grant(folder: Path, sid: str, rights: str) -> None:
    """Give an identity access to a folder and everything in it, now and later."""
    done = subprocess.run(
        ["icacls", str(folder), "/grant", f"*{sid}:(OI)(CI){rights}", "/Q"],
        capture_output=True,
        text=True,
        timeout=900,
    )
    # icacls can report success although it changed nothing, so look at the result.
    if done.returncode or not may_read(folder, sid):
        detail = (done.stderr or done.stdout).strip()
        raise IsolationUnavailableError(f"Could not set permissions on {folder}: {detail}")


def show_existence(folder: Path) -> None:
    """Let containers see that a folder exists, but not what is in it. Many tools ask that of the folders above."""
    _allow_here(folder, _READ_ATTRIBUTES | _SYNCHRONIZE)


def show_names(folder: Path) -> None:
    """Let containers see the names of what is in a folder, but open nothing of it."""
    _allow_here(folder, _READ | _READ_ATTRIBUTES | _SYNCHRONIZE)


def _allow_here(folder: Path, rights: int) -> None:
    """Give all containers rights to a folder itself, and not to anything in it."""
    import pywintypes
    import win32security

    part = win32security.DACL_SECURITY_INFORMATION
    try:
        old = win32security.ConvertSecurityDescriptorToStringSecurityDescriptor(
            win32security.GetFileSecurity(str(folder), part), win32security.SDDL_REVISION_1, part
        )
        mine = re.search(r"\(A;;(0x[0-9a-f]+);;;AC\)", old)
        if "(" not in old or (mine and int(mine[1], 16) & rights == rights) or may_read(folder, ALL_CONTAINERS):
            return
        if mine:
            old = old.replace(mine[0], "")
        # What is inherited has to come last, and stays marked as inherited.
        inherited = re.search(r"\(\w+;\w*ID\w*;", old)
        place = inherited.start() if inherited else len(old)
        new = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f"{old[:place]}(A;;{rights:#x};;;AC){old[place:]}", win32security.SDDL_REVISION_1
        )
        new.SetSecurityDescriptorControl(_KEEP_INHERITING, _KEEP_INHERITING)
        # Unlike icacls, this leaves everything below the folder alone.
        win32security.SetFileSecurity(str(folder), part, new)
    except pywintypes.error as exc:
        log.info("containers cannot see a folder", extra={"path": str(folder), "error": exc.strerror})


class Programs:
    """Finds a place from which a container can start an installed program."""

    def __init__(self, copies: Path, own: Path) -> None:
        self._copies = copies
        self._own = own  # programs that the platform installed itself, which can be opened where they are
        self._lock = threading.Lock()
        self._known: dict[str, str] = {}
        self._readable: dict[str, bool] = {}

    def reachable(self, path: str, sid: str) -> str:
        """The same file or folder in a place that can be read, or the given one if there is none."""
        if not PureWindowsPath(path).is_absolute():
            return path
        real = Path(path)
        if real.is_relative_to(HELPERS):
            return str(self.helpers() / real.relative_to(HELPERS))
        if not real.exists() or real.is_relative_to(self._copies):
            return path
        if real.name.lower() == "javapath" and (java := java_home()):
            return str(java / "bin")  # what is in the folder only looks for Java, which never ends in a container
        if not _has_to_change(real if real.is_dir() else real.parent) and self._opens(real, sid):
            return path
        root = self._root(real)
        if root is None:
            return path
        where = self._place_of(root)
        return os.path.join(where, os.path.relpath(real, root)).removesuffix("\\.") if where else path

    def java(self) -> str:
        """A copy of the installed Java. It can be used where it is, but not through the drive of the platform."""
        installed = java_home()
        return self._place_of(installed) if installed else ""

    def _place_of(self, root: Path) -> str:
        with self._lock:
            where = self._known.get(str(root).lower())
            if where is None or (where and not Path(where).is_dir()):
                where = self._known[str(root).lower()] = str(self._open(root) or "")
            return where

    def _opens(self, path: Path, sid: str) -> bool:
        """Some folders of installed programs can be read, but not what is in them."""
        if not may_read(path, sid, ALL_CONTAINERS):
            return False
        if path.is_file() or path.is_relative_to(os.environ.get("SystemRoot", r"C:\Windows")):
            return True
        key = str(path).lower()
        if key not in self._readable:
            self._readable[key] = all(
                may_read(f, sid, ALL_CONTAINERS) for f in itertools.islice(path.glob("*.exe"), _SAMPLE)
            )
        return self._readable[key]

    def helpers(self) -> Path:
        """A folder with the files of the platform that containers use, such as what Node and Python load first."""
        target = self._folder() / "helpers"
        with self._lock:
            target.mkdir(exist_ok=True)
            for source in HELPERS.glob("*.*"):
                file = target / source.name
                if not file.is_file() or file.read_bytes() != source.read_bytes():
                    shutil.copyfile(source, file)
        return target

    def _folder(self) -> Path:
        self._copies.mkdir(parents=True, exist_ok=True)
        if not may_read(self._copies, ALL_CONTAINERS):
            grant(self._copies, ALL_CONTAINERS, "RX")
        return self._copies

    def _root(self, path: Path) -> Path | None:
        """The folder of the program that a file belongs to. Nothing that could hold private files."""
        home = Path.home()
        if path.is_relative_to(self._own):
            parts = path.relative_to(self._own).parts
            return self._own / parts[0] if parts else None
        if path.is_relative_to(home):
            for parent in (home / "AppData/Local/Programs", home / "AppData/Local/Programs/Python"):
                if path.is_relative_to(parent) and path != parent and path.relative_to(parent).parts[0] != "Python":
                    return parent / path.relative_to(parent).parts[0]
            return None
        folder = path if path.is_dir() else path.parent
        for parent in (folder, *folder.parents):
            if (parent / "pyvenv.cfg").is_file():
                return None  # an environment only works where it is
        if folder.name.lower() in ("bin", "scripts", "cmd"):
            folder = folder.parent
        npm = path.parts[: path.parts.index("node_modules")] if "node_modules" in path.parts else None
        if npm:
            folder = Path(*npm)
        tops = {Path(os.environ[k]) for k in ("SystemRoot", "ProgramFiles", "ProgramData") if k in os.environ}
        if folder.parent == folder or folder in tops or not _is_installed(folder):
            return None
        return folder

    def _open(self, root: Path) -> Path | None:
        own = root.is_relative_to(self._own) or root.is_relative_to(Path.home())
        if own and not _has_to_change(root):
            grant(root, ALL_CONTAINERS, "RX")  # a folder of this account, where only programs are
            return root
        name = hashlib.sha256(str(root).lower().encode()).hexdigest()[:8]
        state = sorted((e.name, e.stat().st_size, e.stat().st_mtime_ns) for e in os.scandir(root))
        version = hashlib.sha256(repr(state).encode()).hexdigest()[:8]
        target = self._folder() / f"{root.name}-{name}-{version}"
        if not target.is_dir():
            log.info("copying a program for containers", extra={"path": str(root)})
            new = target.with_name(f".{target.name}")
            if new.exists():
                remove_tree(new)
            needed = _has_to_change(root) or root == java_home()
            if not _copy(root, new, _MAX_NEEDED_BYTES if needed else _MAX_PROGRAM_BYTES):
                log.info("a program is too large to be copied", extra={"path": str(root)})
                return None
            if (new / "node.exe").is_file():
                _adapt_node(new / "node.exe")
            if (new / "python.exe").is_file():
                shutil.copyfile(HELPERS / "sitecustomize.py", new / "Lib/sitecustomize.py")
            for old in self._copies.glob(f"*-{name}-*"):  # an earlier version of it
                if old != new:
                    remove_tree(old)
            new.rename(target)
        return target


def _has_to_change(folder: Path) -> bool:
    if (folder / "pyvenv.cfg").is_file():
        return False
    return (folder / "node.exe").is_file() or ((folder / "python.exe").is_file() and (folder / "Lib/os.py").is_file())


@functools.cache
def _administrators() -> set[str]:
    """Accounts that may install programs, without the one that the platform runs as: its files can be private."""
    import win32net
    import win32security

    group, _, _ = win32security.LookupAccountSid(None, win32security.ConvertStringSidToSid("S-1-5-32-544"))
    members, _, _ = win32net.NetLocalGroupGetMembers(None, group, 0)
    return {win32security.ConvertSidToStringSid(m["sid"]) for m in members} - {current_user_sid()}


def _is_installed(folder: Path) -> bool:
    """Whether an administrator put it there. A folder of the user in the search path could hold anything."""
    import pywintypes
    import win32security

    try:
        security = win32security.GetFileSecurity(str(folder), win32security.OWNER_SECURITY_INFORMATION)
        owner = win32security.ConvertSidToStringSid(security.GetSecurityDescriptorOwner())
    except pywintypes.error:
        return False
    return owner in _ADMINISTRATORS | _administrators() or owner.startswith(
        "S-1-5-80-"
    )  # the second are services, such as the installer


def _adapt_node(program: Path) -> None:
    content = program.read_bytes()
    if content.count(_PIPE_OF_NODE) != 1:
        log.warning("this version of Node cannot start other programs in a container", extra={"path": str(program)})
        return
    program.write_bytes(content.replace(_PIPE_OF_NODE, _PIPE_IN_CONTAINER))


def _copy(root: Path, target: Path, limit: int) -> bool:
    folders, jobs, size = [target], [], 0
    for path, inside, names in os.walk(root):
        here = target / os.path.relpath(path, root)
        inside[:] = [f for f in inside if not is_link(os.path.join(path, f))]
        folders += [here / f for f in inside]
        for name in names:
            jobs.append((os.path.join(path, name), here / name))
            size += os.path.getsize(jobs[-1][0])
        if size > limit:
            return False
    for folder in folders:
        folder.mkdir()
    with ThreadPoolExecutor(16, "program-copy") as pool:
        for job in [pool.submit(shutil.copy2, source, to) for source, to in jobs]:
            job.result()
    return True


@functools.cache
def java_home() -> Path | None:
    """The newest Java in the usual place."""
    found = Path(os.environ.get("ProgramFiles", r"C:\Program Files"), "Java").glob("*/bin/java.exe")
    return max((f.parent.parent for f in found), key=lambda f: f.stat().st_mtime, default=None)


def base_python() -> Path:
    """The Python that the platform runs on, outside of its environment."""
    return Path(getattr(sys, "_base_executable", sys.executable))
