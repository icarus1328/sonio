"""The tools an agent can call. Every call is checked against the permissions of that particular run."""

import ast
import fnmatch
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aep.domain.errors import OperationCancelled, PolicyViolationError
from aep.execution.paths import PROTECTED, is_secret, resolve_in_workspace
from aep.git_integration.repository import GitRepository
from aep.model_runtime.types import ToolSpec
from aep.testing.python_toolchain import python_syntax_problem
from aep.tools.patch import PatchError
from aep.tools.patch import apply as apply_patch
from aep.tools.patch import parse as parse_patch

_MAX_READ_CHARS = 60_000
_READ_LINES = 600
_MAX_FILES = 300
_MAX_WRITE_CHARS = 200_000
_MAX_MATCHES = 60
_MAX_EARLY_FINISHES = 2
_RANGE = re.compile(r"(\d+)\s*(?:-|:|\.\.|,|to)\s*(\d+)")


def _spec(name: str, description: str, optional: tuple[str, ...] = (), **properties: str) -> ToolSpec:
    schema = {
        "type": "object",
        "properties": {k: {"type": "string", "description": v} for k, v in properties.items()},
        "required": [k for k in properties if k not in optional],
    }
    return ToolSpec(name, description, schema)


SPECS = {
    s.name: s
    for s in [
        _spec(
            "find_files",
            "List files of the project whose path fits a pattern, the newest first. Leave the pattern out for all.",
            optional=("pattern",),
            pattern="A pattern such as src/**/*.ts or *.md. ** also goes through folders",
        ),
        _spec(
            "read_file",
            "Read a text file. Every line comes with its number. Long files come in parts: ask for the next one.",
            optional=("start", "lines"),
            path="File path from the project root",
            start="The first line to read. Default 1",
            lines="How many lines to read, default 600. Or a range of lines such as 120-200",
        ),
        _spec(
            "search",
            "Find lines that fit a regular expression, in the files of the project. Each match comes with its file "
            "and line number.",
            optional=("files", "ignore_case", "limit"),
            pattern="A regular expression, as in Python. Escape characters such as ( and . to find them as they are",
            files="Only look in files whose path fits this pattern, such as src/**/*.py",
            ignore_case="true to ignore the difference between capital and small letters",
            limit="The most matches to return. Default 60",
        ),
        _spec(
            "write_file",
            "Create a file or replace its whole content.",
            path="File path from the project root",
            content="The complete new content of the file",
        ),
        _spec(
            "replace_in_file",
            "Replace one exact piece of text in a file. Use it for small changes.",
            path="File path from the project root",
            old_text="Exact existing text, including indentation. It must occur exactly once",
            new_text="The text to put in its place",
        ),
        _spec(
            "delete_file",
            "Delete a file of the project.",
            path="File path from the project root",
        ),
        _spec(
            "run_script",
            "Run a short Python script and return what it prints. Use it to calculate expected values and to see what "
            "code really does, instead of working things out in your head. It runs where your commands run, so it "
            "reaches a server that you started.",
            code="The script, as if it were a file in the project root. Print what you want to know",
        ),
        _spec(
            "apply_patch",
            "Change, create and delete files with one patch. It starts with the line *** Begin Patch and ends with "
            "*** End Patch. Between them, each file has a line *** Update File: path, *** Add File: path or "
            "*** Delete File: path. Under Update File, a part starts with @@ (optionally followed by a line above the "
            "change, such as the head of its function), then lines of the file with a space in front, lines to remove "
            "with - and lines to add with +. Every line of an added file starts with +. Either the whole patch is "
            "applied or nothing.",
            patch="The whole patch, from *** Begin Patch to *** End Patch",
        ),
        _spec("finish", "Report that the task is done.", summary="What you did, in one or two sentences"),
    ]
}


_REQUIRE = 'import { createRequire as _aepRequire } from "node:module"; const require = _aepRequire(import.meta.url);'


def _renamed(spec: ToolSpec, arguments: dict[str, Any]) -> dict[str, Any]:
    """Accept a wrong argument name, such as `cmd` for `command`, if only one meaning is possible."""
    missing = [k for k in spec.parameters["required"] if k not in arguments]
    unknown = [k for k, v in arguments.items() if k not in spec.parameters["properties"] and isinstance(v, str)]
    if len(missing) == 1 and len(unknown) == 1:
        return {missing[0] if k == unknown[0] else k: v for k, v in arguments.items()}
    return arguments


_KINDS: dict[str, tuple[type, str]] = {
    "array": (list, "a list, written as a JSON array such as [..., ...]"),
    "object": (dict, "an object with named values"),
    "string": (str, "one text"),
}


def _named(value: object) -> str:
    return {str: "a text", list: "a list", dict: "an object", bool: "true or false"}.get(type(value), "a number")


def wrong_arguments(spec: ToolSpec, arguments: dict[str, Any]) -> str | None:
    """What is wrong with the arguments of a call, in words that let the model call again correctly. None if nothing.

    A list that arrives as text is refused and not guessed at: read as it is, every character would be an item.
    """
    properties = spec.parameters.get("properties", {})
    missing = [k for k in spec.parameters.get("required", []) if arguments.get(k) is None]
    if missing:
        return f"{spec.name} needs: {', '.join(missing)}. Call it again with all of them."
    for name, value in arguments.items():
        schema = properties.get(name)
        if schema is None or value is None:
            continue
        if problem := _wrong(f"`{name}`", value, schema):
            return f"{problem} Call {spec.name} again."
    return None


def _wrong(name: str, value: object, schema: dict[str, Any]) -> str | None:
    kind = schema.get("type")
    if kind is None:
        return None  # the tool takes anything here and reads it itself
    wanted = _KINDS.get(str(kind))
    if wanted is None:  # numbers and true or false: a tool reads them from a text as well
        return f"{name} cannot be {_named(value)}." if isinstance(value, list | dict) else None
    if not isinstance(value, wanted[0]):
        if kind == "string" and isinstance(value, int | float):
            return None
        return f"{name} must be {wanted[1]}, not {_named(value)}."
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for number, item in enumerate(value, 1):
            if problem := _wrong(f"Item {number} of {name}", item, schema["items"]):
                return problem
    if isinstance(value, dict):
        if missing := [k for k in schema.get("required", []) if value.get(k) is None]:
            return f"{name} needs: {', '.join(missing)}."
        for key, inner in value.items():
            if key in schema.get("properties", {}) and inner is not None:
                if problem := _wrong(f"`{key}` in {name[0].lower()}{name[1:]}", inner, schema["properties"][key]):
                    return problem
    return None


def _glob(pattern: str) -> re.Pattern[str]:
    """A pattern for paths with forward slashes: * stays in a folder, ** goes through folders."""
    parts = re.split(r"(\*\*/|\*\*|\*|\?)", pattern)
    found = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    return re.compile("".join(found.get(p, re.escape(p)) for p in parts))


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    text: str
    finished: bool = False


@dataclass(frozen=True)
class Permissions:
    tools: frozenset[str]
    write: tuple[str, ...]  # exact paths or globs; ** also matches across directories

    def may_write(self, path: str) -> bool:
        return any(path == p or fnmatch.fnmatchcase(path, p.replace("**", "*")) for p in self.write)


@dataclass(frozen=True)
class Actions:
    """What the tools that run something are connected to."""

    run_tests: Callable[[], ToolResult]
    run_script: Callable[[str], ToolResult]  # takes the path of a script in the project
    check_finish: Callable[[], str | None] = lambda: None  # always refuses
    check_quality: Callable[[], str | None] = lambda: None  # refuses a limited number of times
    affected: Callable[[str], ToolResult] = lambda _: ToolResult(False, "Not available.")
    run_command: Callable[[str, str, float], ToolResult] = lambda *_: ToolResult(False, "Not available.")
    syntax_problem: Callable[[str, str], str | None] = lambda path, content: (
        python_syntax_problem(path, content) if path.endswith(".py") else None
    )
    is_new: Callable[[str], bool] = lambda path: False  # whether a file was created in this task
    scratch: str = "_aep_scratch.py"  # where run_script puts its script


Extra = Mapping[str, tuple[ToolSpec, Callable[[dict[str, Any]], ToolResult]]]


class Toolbox:
    def __init__(self, workspace: Path, permissions: Permissions, actions: Actions, extra: Extra | None = None) -> None:
        """`extra` are tools of one kind of agent, such as handing out tasks. Their arguments are checked against
        what the tool says it takes, and then given to it as they are."""
        self._workspace = workspace
        self._permissions = permissions
        self._actions = actions
        self._extra = dict(extra or {})
        self._unchanged_result: ToolResult | None = None
        self._early_finishes = {"checks": 0, "quality": 0}

    @property
    def specs(self) -> list[ToolSpec]:
        own = [s for n, s in SPECS.items() if n in self._permissions.tools and n not in self._extra]
        return [*own, *(spec for spec, _ in self._extra.values())]

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        """Run one tool call. Problems the model can fix are returned to it, not raised."""
        if name in self._extra:
            spec, run = self._extra[name]
            arguments = _renamed(spec, arguments)
            if problem := wrong_arguments(spec, arguments):
                return ToolResult(False, problem)
            try:
                return run(arguments)
            except PolicyViolationError as exc:
                return ToolResult(False, exc.message)
        if name not in SPECS or name not in self._permissions.tools:
            return ToolResult(False, f"There is no tool '{name}'. Available: {', '.join(s.name for s in self.specs)}.")
        arguments = _renamed(SPECS[name], arguments)
        required = SPECS[name].parameters["required"]
        arguments = {k: str(v) if isinstance(v, int) else v for k, v in arguments.items()}
        missing = [k for k in required if not isinstance(arguments.get(k), str)]
        if missing:
            return ToolResult(False, f"{name} needs these text arguments: {', '.join(missing)}.")
        try:
            given = {k: v for k, v in arguments.items() if k in SPECS[name].parameters["properties"]}
            return getattr(self, f"_{name}")(**{k: v for k, v in given.items() if isinstance(v, str)})
        except PolicyViolationError as exc:
            return ToolResult(False, exc.message)
        except OperationCancelled:
            raise
        except (OSError, UnicodeError) as exc:
            return ToolResult(False, f"{type(exc).__name__}: {exc}")

    def _files(self) -> list[str]:
        files = GitRepository(self._workspace).tracked_files()
        return [f for f in files if not set(Path(f).parts) & PROTECTED and not is_secret(Path(f).name)]

    def _relative(self, target: Path) -> str:
        return target.relative_to(Path(self._workspace).resolve()).as_posix()

    def _fitting(self, pattern: str) -> list[str]:
        """Files whose path fits a pattern. A pattern without a folder is looked for in every folder."""
        files = self._files()
        if not pattern.strip():
            return files
        wanted = pattern.strip().replace("\\", "/").lstrip("./")
        expression = _glob(wanted if "/" in wanted else f"**/{wanted}")
        return [f for f in files if expression.fullmatch(f)]

    def _find_files(self, pattern: str = "") -> ToolResult:
        found = self._fitting(pattern)
        if not found:
            return ToolResult(True, "No file fits." if pattern.strip() else "The project has no files.")

        def changed(file: str) -> float:
            try:
                return (self._workspace / file).stat().st_mtime
            except OSError:
                return 0.0

        found.sort(key=changed, reverse=True)
        more = f"\n... and {len(found) - _MAX_FILES} more. Use a narrower pattern." if len(found) > _MAX_FILES else ""
        return ToolResult(True, "\n".join(found[:_MAX_FILES]) + more)

    def _read_file(self, path: str, start: str = "1", lines: str = "") -> ToolResult:
        target = resolve_in_workspace(self._workspace, path)
        if not target.is_file():
            return ToolResult(False, f"{path} does not exist. Use find_files to see what is there.")
        try:
            # A range such as 1-200 or 1:200, in either argument, is what many models write.
            if span := next((m for v in (lines, start) if (m := _RANGE.fullmatch(v.strip()))), None):
                first = max(int(span[1]), 1)
                count = max(int(span[2]) - first + 1, 1)
            else:
                first, count = max(int(start or 1), 1), max(int(lines or _READ_LINES), 1)
        except ValueError:
            return ToolResult(False, "start and lines are whole numbers, or lines is a range such as 120-200.")
        text = target.read_text("utf-8", errors="replace").splitlines()
        if not text:
            return ToolResult(True, "(the file is empty)")
        if first > len(text):
            return ToolResult(False, f"{path} has only {len(text)} lines.")
        shown, size = [], 0
        for number, line in enumerate(text[first - 1 : first - 1 + count], first):
            line = line if len(line) <= 1000 else f"{line[:1000]} ... [line cut, {len(line)} characters]"
            size += len(line) + 8
            if size > _MAX_READ_CHARS:
                break
            shown.append(f"{number:>5}\t{line}")
        last = first + len(shown) - 1
        rest = f"\n[lines {first} to {last} of {len(text)}. Read on with start={last + 1}]" if last < len(text) else ""
        return ToolResult(True, "\n".join(shown) + rest)

    def _search(self, pattern: str, files: str = "", ignore_case: str = "", limit: str = "") -> ToolResult:
        try:
            expression = re.compile(pattern, re.IGNORECASE if ignore_case.strip().lower() == "true" else 0)
            most = min(max(int(limit or _MAX_MATCHES), 1), 500)
        except (re.error, ValueError) as exc:
            return ToolResult(False, f"The pattern or the limit is not valid: {exc}")
        matches: list[str] = []
        for file in self._fitting(files):
            path = self._workspace / file
            try:
                if path.stat().st_size > 2_000_000:
                    continue
                content = path.read_text("utf-8")
            except (OSError, UnicodeError):
                continue  # not a text file
            for number, line in enumerate(content.splitlines(), 1):
                if expression.search(line):
                    matches.append(f"{file}:{number}: {line.strip()[:200]}")
                    if len(matches) >= most:
                        return ToolResult(True, "\n".join([*matches, f"... stopped after {most} matches"]))
        return ToolResult(True, "\n".join(matches) or "No matches.")

    def _check_write(self, path: str) -> tuple[Path, str]:
        target = resolve_in_workspace(self._workspace, path)
        relative = self._relative(target)
        if not self._permissions.may_write(relative):
            allowed = ", ".join(self._permissions.write)
            raise PolicyViolationError(f"You may not change {relative}. You may change: {allowed}.")
        return target, relative

    def _write_file(self, path: str, content: str) -> ToolResult:
        target, relative = self._check_write(path)
        if len(content) > _MAX_WRITE_CHARS:
            return ToolResult(False, "The content is too long. Split it into smaller files.")
        if not content.strip() and not relative.endswith("__init__.py"):
            return ToolResult(False, "The content is empty.")
        return self._store(target, relative, strip_code_fence(content))

    def _replace_in_file(self, path: str, old_text: str, new_text: str) -> ToolResult:
        target, relative = self._check_write(path)
        if not target.is_file():
            return ToolResult(False, f"{relative} does not exist. Use write_file to create it.")
        text = target.read_text("utf-8")
        count = text.count(old_text) if old_text else 0
        if count != 1:
            hint = "Read the file and copy the text exactly, or use write_file."
            found = "does not occur" if count == 0 else f"occurs {count} times"
            return ToolResult(False, f"old_text {found} in {relative}. {hint}")
        return self._store(target, relative, text.replace(old_text, new_text))

    def _delete_file(self, path: str) -> ToolResult:
        target, relative = self._check_write(path)
        if not target.is_file():
            return ToolResult(False, f"{relative} does not exist.")
        target.unlink()
        self._unchanged_result = None
        return ToolResult(True, f"Deleted {relative}.")

    def _store(self, target: Path, relative: str, content: str) -> ToolResult:
        self._unchanged_result = None
        note = ""
        if relative.endswith(".py") and (tidy := without_patch_remains(content)):
            content, note = tidy, " Stray patch markers were removed."
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content if content.endswith("\n") or not content else content + "\n", "utf-8", newline="\n")
        if problem := self._actions.syntax_problem(relative, content):
            return ToolResult(False, f"{relative} was saved but has {problem}")
        return ToolResult(True, f"Saved {relative} ({content.count(chr(10)) + 1} lines).{note}")

    def _apply_patch(self, patch: str) -> ToolResult:
        """Everything is worked out first, and written only if every part fits and may be written."""
        try:
            changes = parse_patch(strip_code_fence(patch))
            writes: list[tuple[Path, str, str]] = []
            deletes: list[tuple[Path, str]] = []
            for change in changes:
                target, relative = self._check_write(change.path)
                if change.kind == "add":
                    content = "\n".join(change.content) + "\n"
                    if len(content) > _MAX_WRITE_CHARS:
                        raise PatchError(f"{relative} is too long. Split it into smaller files.")
                    writes.append((target, relative, content))
                    continue
                if not target.is_file():
                    raise PatchError(f"{relative} does not exist. Use *** Add File: for a new file.")
                if change.kind == "delete":
                    deletes.append((target, relative))
                    continue
                content = apply_patch(target.read_text("utf-8"), change)
                if change.move_to:
                    moved, new_name = self._check_write(change.move_to)
                    deletes.append((target, relative))
                    target, relative = moved, new_name
                writes.append((target, relative, content))
        except PatchError as exc:
            return ToolResult(False, f"{exc} Nothing was changed.")
        done, problems = [], []
        for target, relative in deletes:
            target.unlink()
            done.append(f"deleted {relative}")
        for target, relative, content in writes:
            saved = self._store(target, relative, content)
            done.append(saved.text.removesuffix(".").replace("Saved", "saved", 1) if saved.ok else f"saved {relative}")
            if not saved.ok:
                problems.append(saved.text)
        self._unchanged_result = None
        text = "Applied: " + "; ".join(done) + "."
        return ToolResult(not problems, text + "".join(f"\n{p}" for p in problems))

    def _run_tests(self) -> ToolResult:
        if self._unchanged_result:
            note = "No file has changed since the last test run, so the result is the same. Change something first."
            return ToolResult(self._unchanged_result.ok, f"{note}\n\n{self._unchanged_result.text}")
        self._unchanged_result = self._actions.run_tests()
        return self._unchanged_result

    def _run_command(self, command: str, folder: str = "", seconds: str = "") -> ToolResult:
        limit = float(seconds) if seconds.strip().isdecimal() and int(seconds) else 120.0
        self._unchanged_result = None  # it may install a package
        folder = folder.strip().replace("\\", "/").strip("/")
        return self._actions.run_command(command.strip().removeprefix("$ "), "" if folder == "." else folder, limit)

    def _run_script(self, code: str) -> ToolResult:
        # A workspace file, so that it runs under the same isolation and can import the project.
        script = self._workspace / self._actions.scratch
        code = strip_code_fence(code)
        if script.suffix in (".mjs", ".mts") and re.search(r"\brequire\(", code) and "createRequire" not in code:
            code = f"{_REQUIRE} {code}"  # models mix both module systems; on one line, so that line numbers stay right
        script.write_text(code, "utf-8", newline="\n")
        try:
            return self._actions.run_script(self._actions.scratch)
        finally:
            script.unlink(missing_ok=True)

    def _finish(self, summary: str) -> ToolResult:
        problem = self._actions.check_finish()
        if problem:
            return ToolResult(False, f"Not finished: {problem}")
        if "run_tests" in self._permissions.tools:
            result = self._unchanged_result or self._run_tests()
            if not result.ok and self._refuse("checks"):
                advice = (
                    "Fix the cause first. Only if the remaining failure is a real defect in files you may not change, "
                    "call finish again and describe that defect."
                )
                return ToolResult(False, f"Not finished: checks fail. {advice}\n\n{result.text}")
            if (careless := self._actions.check_quality()) and self._refuse("quality"):
                return ToolResult(False, f"Not finished yet: {careless}.")
        return ToolResult(True, summary.strip()[:2000] or "Done.", finished=True)

    def _refuse(self, reason: str) -> bool:
        """Objections that the agent may overrule by insisting."""
        self._early_finishes[reason] += 1
        return self._early_finishes[reason] <= _MAX_EARLY_FINISHES


_PATCH_LINE = re.compile(r"\+?\*\*\* ?\w.*")  # never valid as a line of code of its own


def without_patch_remains(content: str) -> str | None:
    """Some models are trained to write patches and leave parts of that format in a Python file.

    Returns a repaired text only if the original is not valid Python and the repaired one is.
    """

    def valid(text: str) -> bool:
        try:
            ast.parse(text)
        except (SyntaxError, ValueError):
            return False
        return True

    if valid(content):
        return None
    lines = [line for line in content.splitlines() if not _PATCH_LINE.fullmatch(line.strip())]
    while lines and not lines[-1].strip():
        lines.pop()
    added = [line.removeprefix("+") for line in lines]
    for candidate in (lines, lines[:-1], added, added[:-1]):
        # Only a last line that closes nothing may be dropped, never code.
        dropped = candidate in (lines[:-1], added[:-1])
        if dropped and (not lines or lines[-1].strip("+ ") not in {'"""', "'''", "}", "```", "EOF"}):
            continue
        text = "\n".join(candidate) + "\n"
        if text.strip() and valid(text):
            return text
    return None


def strip_code_fence(content: str) -> str:
    """Models sometimes wrap file content in a Markdown fence."""
    match = re.fullmatch(r"\s*```[\w+-]*\n(.*?)\n?```\s*", content, re.DOTALL)
    return match[1] if match else content
