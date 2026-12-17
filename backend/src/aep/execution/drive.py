"""A drive letter for the folder of the platform, only for Java.

To find out where a path really is, Java lists every folder above it. A container may not list a drive, and only an
administrator could allow that, so Maven, Gradle and the compiler fail. Seen through a drive letter of its own, nothing
is above the folder of the platform. Such a letter needs no rights, and is gone after signing out.
"""

import ctypes
import logging
import os
import re
import string
import threading
from pathlib import Path

from aep.execution.access import show_names

log = logging.getLogger(__name__)

_REMOVE = 0x2
_COMMANDS = re.compile(r"\b(?:java|javac|jar|jshell|mvnw?|gradlew?|kotlinc?|scalac?|sbt)\b", re.IGNORECASE)
_FILES = ("pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "build.sbt")


def is_java(workspace: Path, line: str) -> bool:
    if _COMMANDS.search(line):
        return True
    folders = [workspace, *(f for f in workspace.iterdir() if f.is_dir() and not f.name.startswith("."))]
    return any((f / name).is_file() for f in folders for name in _FILES)


class Drive:
    def __init__(self, folder: Path) -> None:
        self._folder = folder.resolve()
        self._lock = threading.Lock()
        self._letter: str | None = None

    def through(self, path: str) -> str:
        """The same path as seen through the drive, in every place where it is in a text."""
        letter = self._open()
        if not letter:
            return path
        return re.sub(re.escape(str(self._folder)) + r"(?=\\)", lambda _: letter, path, flags=re.IGNORECASE)

    def _open(self) -> str | None:
        with self._lock:
            if self._letter:
                return self._letter
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            found = ctypes.create_unicode_buffer(1024)
            for name in reversed(string.ascii_uppercase[3:]):
                letter = f"{name}:"
                used = kernel.QueryDosDeviceW(ctypes.c_wchar_p(letter), found, 1024)
                # The same folder comes from another Sonio. Windows then counts both, so that each can close its own.
                same = used and found.value.lower() == f"\\??\\{self._folder}".lower()
                if same or (not used and not os.path.exists(f"{letter}\\")):
                    place = ctypes.c_wchar_p(str(self._folder))
                    if kernel.DefineDosDeviceW(0, ctypes.c_wchar_p(letter), place):
                        self._letter = letter
                        break
            if self._letter is None:
                log.warning("there is no free drive letter for Java")
                return None
            return self._letter

    def allow(self, folder: Path) -> None:
        """Let containers see the names in the folders above one that is used. They say nothing about projects."""
        for parent in folder.parents:
            if not parent.is_relative_to(self._folder):
                break
            show_names(parent)

    def close(self) -> None:
        with self._lock:
            if self._letter:
                ctypes.WinDLL("kernel32").DefineDosDeviceW(_REMOVE, ctypes.c_wchar_p(self._letter), None)
            self._letter = None
