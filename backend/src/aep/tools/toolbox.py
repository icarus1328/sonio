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

_MAX_READ_CHARS = 16_000
_MAX_WRITE_CHARS = 200_000
_MAX_MATCHES = 40
_MAX_EARLY_FINISHES = 2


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
        _spec("list_files", "List all files in the project."),
        _spec("read_file", "Read a text file.", path="File path from the project root"),
        _spec(
            "find_affected",
            "Show which other files and tests use a file, directly or through others. Ask before you change something "
            "that exists.",
            path="File path from the project root",
        ),
        _spec("search_text", "Find lines containing some text, in all files.", text="Text to find, not a pattern"),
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
            "Delete a file that was created in this task and is not needed. Older files cannot be deleted.",
            path="File path from the project root",
        ),
        _spec(
            "run_command",
            "Run one command in the project and return its output and exit code, for example to start the program as "
            "its user would, to install packages, or to run one test file. Any program of this computer can be used, "
            "in the command prompt of Windows, so && and > work. Python and JavaScript projects run in a copy: "
            "only packages installed with `pip install <name>` or `npm install <name>` stay, so change files with "
            "the other tools. In projects with a sonio.json, files that a command makes stay. Nothing outside the "
            "project can be changed. It ends after 2 minutes, unless you allow more. Do not start "
            "servers that never end.",
            optional=("folder", "seconds"),
            command="The command line",
            seconds="How long it may take, at most 900, for long downloads and builds",
            folder="Folder of the project to run it in. Leave it out for the project root",
        ),
        _spec(
            "run_script",
            "Run a short script in the project's language and return what it prints. Use it to calculate expected "
            "values and to see what code really does, instead of working things out in your head. It runs in a "
            "temporary copy of the project: changes it makes to files are discarded.",
            code="The script, as if it were a file in the project root. Print what you want to know",
        ),
        _spec("run_tests", "Build the project and run its tests. Returns the real output."),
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
        """`extra` are tools of one kind of agent, such as handing out tasks. They get their arguments as they are."""
        self._workspace = workspace
        self._permissions = permissions
        self._actions = actions
        self._extra = dict(extra or {})
        self._unchanged_result: ToolResult | None = None
        self._early_finishes = {"checks": 0, "quality": 0}

    @property
    def specs(self) -> list[ToolSpec]:
        own = [spec for name, spec in SPECS.items() if name in self._permissions.tools]
        return [*own, *(spec for spec, _ in self._extra.values())]

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        """Run one tool call. Problems the model can fix are returned to it, not raised."""
        if name in self._extra:
            try:
                return self._extra[name][1](arguments)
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

    def _list_files(self) -> ToolResult:
        files = self._files()
        more = f"\n... and {len(files) - 400} more" if len(files) > 400 else ""
        return ToolResult(True, "\n".join(files[:400]) + more if files else "The project has no files.")

    def _read_file(self, path: str) -> ToolResult:
        target = resolve_in_workspace(self._workspace, path)
        if not target.is_file():
            return ToolResult(False, f"{path} does not exist.")
        text = target.read_text("utf-8")
        if len(text) > _MAX_READ_CHARS:
            text = f"{text[:_MAX_READ_CHARS]}\n... [file continues, {len(text)} characters in total]"
        return ToolResult(True, text or "(the file is empty)")

    def _find_affected(self, path: str) -> ToolResult:
        target = resolve_in_workspace(self._workspace, path)
        if not target.is_file():
            return ToolResult(False, f"{path} does not exist.")
        return self._actions.affected(self._relative(target))

    def _search_text(self, text: str) -> ToolResult:
        if not text.strip():
            return ToolResult(False, "The search text is empty.")
        matches = []
        for file in self._files():
            path = self._workspace / file
            if path.stat().st_size > 1_000_000:
                continue
            for number, line in enumerate(path.read_text("utf-8", errors="replace").splitlines(), 1):
                if text in line:
                    matches.append(f"{file}:{number}: {line.strip()[:200]}")
                    if len(matches) >= _MAX_MATCHES:
                        return ToolResult(True, "\n".join([*matches, "... more matches omitted"]))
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
        if not self._actions.is_new(relative):
            return ToolResult(False, f"{relative} is older than this task and cannot be deleted.")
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
