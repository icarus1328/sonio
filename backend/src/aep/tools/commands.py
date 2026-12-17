"""Reading the commands that agents write. They become argument lists: no shell ever sees them."""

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


def parse_command(text: str) -> list[str]:
    """Split a command into its arguments. Refuses everything that only a shell could do."""
    text = text.strip().removeprefix("$ ")
    if "\n" in text:
        raise PolicyViolationError("Give one command at a time, on one line.")
    lexer = shlex.shlex(text, posix=True, punctuation_chars="&|<>;()")
    lexer.whitespace_split, lexer.commenters, lexer.escape = True, "", ""  # a backslash is part of a Windows path
    try:
        argv = list(lexer)
    except ValueError as exc:
        raise PolicyViolationError(f"The command cannot be read: {exc}.") from exc
    if any(_OPERATORS.fullmatch(a) for a in argv):
        raise PolicyViolationError(
            "There is no shell, so && | > < ; do not work. Give one program with its arguments. Its output is returned "
            "to you. To combine steps, use run_script."
        )
    if not argv:
        raise PolicyViolationError("The command is empty.")
    if argv[0] == "cd":
        raise PolicyViolationError("Name the folder in the argument `folder` instead of using cd.")
    if (argv[0] in ("npx", "npm") and argv[1:2] in (["exec"], ["x"])) or argv[0] == "npx":
        rest = argv[1:] if argv[0] == "npx" else argv[2:]
        while rest and rest[0].startswith("-"):
            rest = rest[1:]
        return rest or ["npx"]
    return argv


def requested_packages(argv: Sequence[str]) -> list[str] | None:
    """The packages that a command wants to install. Empty if it installs what is declared, None for other commands."""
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
