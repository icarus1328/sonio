"""Recognising the commands with which agents install packages."""

import re
import shlex
from collections.abc import Sequence

from aep.domain.errors import PolicyViolationError

_OPERATORS = re.compile(r"[&|<>;()]+")
_MANAGERS = {
    "npm": {"install", "i", "add", "ci"},
    "pnpm": {"install", "i", "add"},
    "yarn": {"install", "add"},
    "pip": {"install"},
    "pip3": {"install"},
}
_HARMLESS = {"-D", "-S", "-U", "--save", "--save-dev", "--dev", "--upgrade", "--save-exact", "-E"}


def for_windows(line: str) -> str:
    """Models often write commands for a Unix shell. These two habits have a clear meaning for the command prompt."""
    if '"' not in line:
        line = re.sub(r"(?<![\w'])'([^']*)'(?![\w'])", r'"\1"', line)
    return re.sub(r"(^|&&\s*|\|\s*)\./(\S+)", lambda m: f"{m[1]}.\\{m[2].replace('/', chr(92))}", line)


def requested_packages(line: str) -> tuple[str, list[str]] | None:
    """The package manager and the packages, if a command line installs some.

    For Python and JavaScript projects, whose packages the platform installs. An empty list means what is declared.
    """
    lexer = shlex.shlex(line, posix=True, punctuation_chars="&|<>;()")
    lexer.whitespace_split, lexer.commenters, lexer.escape = True, "", ""  # a backslash is part of a Windows path
    try:
        words = list(lexer)
    except ValueError:
        return None  # the command prompt explains what is wrong
    parts: list[list[str]] = [[]]
    for word in words:
        if _OPERATORS.fullmatch(word):
            parts.append([])
        else:
            parts[-1].append(word)
    found = [(p[0], packages) for p in parts if p and (packages := _packages(p)) is not None]
    if found and len(parts) > 1:
        raise PolicyViolationError("Install packages in a command of its own, without && or other operators.")
    return found[0] if found else None


def _packages(argv: Sequence[str]) -> list[str] | None:
    """What one command wants to install, or None if it does something else."""
    argv = [a for a in argv]
    if argv[:3] in (["python", "-m", "pip"], ["py", "-m", "pip"]):
        argv = argv[2:]
    if argv[:2] == ["uv", "pip"]:
        argv = argv[1:]
    if len(argv) < 2 or argv[1] not in _MANAGERS.get(argv[0], set()):
        return None
    wanted = [a for a in argv[2:] if a not in _HARMLESS]
    if bad := [a for a in wanted if a.startswith("-")]:
        if argv[0].startswith("pip") and bad[0] in ("-r", "-e"):
            return []
        raise PolicyViolationError(f"The option {bad[0]} is not possible. Only name the packages to install.")
    return wanted
