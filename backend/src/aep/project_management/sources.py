"""Where the code of an imported project comes from: folders on this computer and repositories on GitHub."""

import re
from dataclasses import dataclass
from pathlib import Path

from aep.domain.errors import InvalidInputError

MAX_SOURCES = 8
_NAME = r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}"
_LINK = re.compile(
    rf"(?:https?://)?(?:www\.)?github\.com/(?P<owner>{_NAME})/(?P<repo>{_NAME}?)(?:\.git)?"
    r"(?:/tree/(?P<branch>[\w./-]+?))?/?",
    re.IGNORECASE,
)
_SSH = re.compile(rf"git@github\.com:(?P<owner>{_NAME})/(?P<repo>{_NAME}?)(?:\.git)?", re.IGNORECASE)
_FOLDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
_TAKEN = {"tests", "docs", "con", "prn", "aux", "nul"}  # used by the platform, or reserved by Windows


@dataclass(frozen=True)
class Source:
    """One repository. `folder` is where it goes in a project that consists of several."""

    location: str  # shown to the developer
    address: str  # given to git
    name: str
    remote: bool
    branch: str | None = None
    folder: str = ""


def parse_source(text: str) -> Source:
    text = text.strip().strip('"')
    if match := _LINK.fullmatch(text.split("?", 1)[0].split("#", 1)[0]) or _SSH.fullmatch(text):
        owner, repo = match["owner"], match["repo"]
        address = f"https://github.com/{owner}/{repo}"
        branch = match.groupdict().get("branch")
        if branch and (branch.startswith("-") or ".." in branch):
            raise InvalidInputError(f"'{branch}' is not the name of a branch.")
        return Source(f"{address}/tree/{branch}" if branch else address, f"{address}.git", repo, True, branch)
    if re.match(r"\w+://|git@", text) or "github.com" in text.lower():
        raise InvalidInputError(
            f"'{text[:200]}' is not a link to a GitHub repository. It looks like https://github.com/owner/repository."
        )
    folder = Path(text).expanduser()
    if not folder.is_absolute() or not folder.is_dir():
        raise InvalidInputError(f"'{text[:200]}' is neither a GitHub link nor the full path of an existing folder.")
    if not (folder / ".git").exists():
        raise InvalidInputError(f"{folder} is not the root of a Git repository.")
    folder = folder.resolve()
    return Source(str(folder), str(folder), folder.name, False)


def parse_sources(given: list[tuple[str, str]]) -> list[Source]:
    """Check pairs of location and wished folder. Folders are only needed, and only used, if there are several."""
    if len(given) > MAX_SOURCES:
        raise InvalidInputError(f"A project can consist of at most {MAX_SOURCES} repositories.")
    found: list[Source] = []
    for location, wish in given:
        source = parse_source(location)
        if source.location.lower() in {s.location.lower() for s in found}:
            raise InvalidInputError(f"{source.location} is listed twice.")
        wish = wish.strip()
        if wish and not _FOLDER.fullmatch(wish):
            raise InvalidInputError(f"'{wish[:60]}' cannot be a folder name. Use letters, digits, - and _.")
        name = wish or re.sub(r"[^A-Za-z0-9_-]+", "-", source.name).strip("-_")[:40] or "repository"
        taken = {s.folder.lower() for s in found} | _TAKEN
        if wish and wish.lower() in taken:
            raise InvalidInputError(f"The folder name '{wish}' is already used. Choose another one.")
        folder, n = name, 2
        while folder.lower() in taken:
            folder, n = f"{name}-{n}", n + 1
        found.append(Source(**{**source.__dict__, "folder": folder}))
    return found
