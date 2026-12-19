"""Patches in the format that OpenAI's models are trained to write.

    *** Begin Patch
    *** Update File: src/app.py
    @@ def total(items):
     context line
    -old line
    +new line
    *** Add File: notes.txt
    +first line
    *** Delete File: old.txt
    *** End Patch

Models such as gpt-oss reach for this format by themselves, and make fewer mistakes with it than with a tool that
replaces one exact text. A patch is read completely and applied in memory first: either every file changes or none.
"""

import re
from dataclasses import dataclass, field

_HEADER = re.compile(r"\*\*\* (Add File|Delete File|Update File|Move to|End Patch|End of File|Begin Patch):?\s*(.*)")
_NUMBERS = re.compile(r"-\d+(?:,\d+)? \+\d+(?:,\d+)? @@\s?(.*)")  # the head of a hunk as `diff -u` writes it


class PatchError(Exception):
    """What does not fit, in words that let the model write the patch again."""


@dataclass
class Hunk:
    anchor: str = ""  # a line above the change, such as the head of its function
    old: list[str] = field(default_factory=list)
    new: list[str] = field(default_factory=list)
    at_end: bool = False


@dataclass
class Change:
    kind: str  # add | delete | update
    path: str
    move_to: str | None = None
    content: list[str] = field(default_factory=list)  # of a new file
    hunks: list[Hunk] = field(default_factory=list)


def parse(text: str) -> list[Change]:
    lines = text.replace("\r\n", "\n").split("\n")
    starts = [n for n, line in enumerate(lines) if line.strip() == "*** Begin Patch"]
    if starts:
        lines = lines[starts[0] + 1 :]  # what is before it is how a shell would have been given the patch
    elif not any(_HEADER.fullmatch(line.strip()) for line in lines):
        raise PatchError(
            "This is not a patch. A patch starts with the line *** Begin Patch, names each file with "
            "*** Update File: path, *** Add File: path or *** Delete File: path, and ends with *** End Patch."
        )
    changes: list[Change] = []
    current: Change | None = None
    hunk: Hunk | None = None
    for line in lines:
        head = _HEADER.fullmatch(line.strip()) if line.startswith("***") else None
        if head:
            kind, rest = head[1], head[2].strip()
            if kind == "End Patch":
                break
            if kind == "End of File":
                if hunk:
                    hunk.at_end = True
                continue
            if kind == "Move to":
                if current is None or current.kind != "update" or not rest:
                    raise PatchError("*** Move to: belongs directly under *** Update File: and names the new path.")
                current.move_to = rest
                continue
            if kind == "Begin Patch":
                continue
            if not rest:
                raise PatchError(f"*** {kind}: needs the path of the file.")
            current = Change({"Add File": "add", "Delete File": "delete", "Update File": "update"}[kind], rest)
            changes.append(current)
            hunk = None
            continue
        if current is None:
            if line.strip():
                raise PatchError(f"Before the first file is named, the patch has this line: {line[:120]}")
            continue
        if current.kind == "delete":
            continue
        if current.kind == "add":
            if line.startswith("+"):
                current.content.append(line[1:])
            elif line.strip():
                raise PatchError(
                    f"Every line of the new file {current.path} starts with +. This one does not: {line[:120]}"
                )
            continue
        if line.startswith("@@"):
            anchor = line[2:].strip()
            if numbers := _NUMBERS.fullmatch(anchor):
                anchor = numbers[1].strip()
            hunk = Hunk(anchor.removesuffix("@@").strip())
            current.hunks.append(hunk)
            continue
        if hunk is None:
            if not line.strip():
                continue
            hunk = Hunk()
            current.hunks.append(hunk)
        if line.startswith("+"):
            hunk.new.append(line[1:])
        elif line.startswith("-"):
            hunk.old.append(line[1:])
        else:  # a line of the file as it is; some models leave out the space in front of it
            kept = line[1:] if line.startswith(" ") else line
            hunk.old.append(kept)
            hunk.new.append(kept)
    for change in changes:
        if change.kind == "update":
            change.hunks = [h for h in change.hunks if h.old or h.new]
            if not change.hunks and not change.move_to:
                raise PatchError(f"The patch names {change.path} but changes nothing in it.")
    if not changes:
        raise PatchError(
            "The patch names no file. Use *** Update File: path, *** Add File: path or *** Delete File: path."
        )
    return changes


def _find(lines: list[str], wanted: list[str], start: int, at_end: bool) -> int | None:
    """Where these lines are, from `start` on. Exactly if possible, else without regard to spaces at the ends."""
    if at_end and len(wanted) <= len(lines):
        start = max(start, len(lines) - len(wanted))
    forms = (lambda s: s, str.rstrip, str.strip)
    for form in forms:
        target = [form(w) for w in wanted]
        for at in range(start, len(lines) - len(wanted) + 1):
            if [form(line) for line in lines[at : at + len(wanted)]] == target:
                return at
    return None


def apply(content: str, change: Change) -> str:
    """The new content of a file. Raises PatchError if a part of the patch does not fit the file."""
    lines = content.replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    cursor = 0
    for number, hunk in enumerate(change.hunks, 1):
        anchored = None
        if hunk.anchor:
            anchored = next((n for n in range(cursor, len(lines)) if lines[n].strip() == hunk.anchor), None)
            if anchored is None:
                anchored = next((n for n in range(len(lines)) if lines[n].strip() == hunk.anchor), None)
        if not hunk.old:
            at = anchored + 1 if anchored is not None else len(lines)
            lines[at:at] = hunk.new
            cursor = at + len(hunk.new)
            continue
        old = hunk.old
        while old and not old[-1].strip() and len(old) > 1 and _find(lines, old, 0, False) is None:
            old = old[:-1]  # an empty line at the end that the file does not have
        dropped = len(hunk.old) - len(old)
        new = (
            hunk.new[: len(hunk.new) - dropped] if dropped and hunk.new[-dropped:] == hunk.old[-dropped:] else hunk.new
        )
        found = _find(lines, old, anchored if anchored is not None else cursor, hunk.at_end)
        if found is None:
            found = _find(lines, old, 0, hunk.at_end)
        if found is None:
            shown = "\n".join(old[:8])
            raise PatchError(
                f"Part {number} of the patch for {change.path} does not fit: the file has no such lines:\n{shown}\n"
                "Read the file again and copy the lines around the change exactly."
            )
        lines[found : found + len(old)] = new
        cursor = found + len(new)
    return "\n".join(lines) + "\n" if lines else ""
