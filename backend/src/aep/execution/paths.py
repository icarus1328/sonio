"""Resolving agent-supplied paths inside a workspace.

This stops honest mistakes and simple traversal in the platform's own file tools. Containment of *running code*
does not depend on it: that is enforced by Windows with a container for each project (see isolation.py).
"""

import os
import re
from pathlib import Path

from aep.domain.errors import PolicyViolationError

PROTECTED = {".git", ".venv", ".aep", "node_modules"}
_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.IGNORECASE)
_SECRET = re.compile(r"^\.env($|\.(?!example$))|\.(pem|pfx|key)$|^id_(rsa|ed25519)", re.IGNORECASE)


def is_secret(name: str) -> bool:
    return bool(_SECRET.search(name))


def resolve_in_workspace(workspace: Path, relative: str) -> Path:
    raw = relative.strip().replace("\\", "/")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or raw.startswith("/") or ":" in raw or "\0" in raw:
        raise PolicyViolationError(f"'{relative}' is not a path relative to the project root.")
    for part in parts:
        if part == ".." or _RESERVED.match(part) or part != part.rstrip(". "):
            raise PolicyViolationError(f"'{relative}' contains a forbidden path segment.")
    if any(part.lower() in PROTECTED for part in parts):
        raise PolicyViolationError(f"'{relative}' is inside a directory managed by the platform.")
    if is_secret(parts[-1]):
        raise PolicyViolationError(f"'{relative}' looks like a credentials file.")
    root = Path(os.path.realpath(workspace))
    target = Path(os.path.realpath(root.joinpath(*parts)))
    if not target.is_relative_to(root):  # a symlink or junction led outside
        raise PolicyViolationError(f"'{relative}' leaves the project workspace.")
    return target
