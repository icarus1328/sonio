"""Static checks on acceptance tests, so that a criterion cannot be "verified" by an empty or self-referential test."""

import ast
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

_AC_NAME = re.compile(r"^test_ac_(\d+)(_|$)")


_BATCH = 8
_BATCH_FILE = re.compile(r"/(?:test_)?criteria_(\d+)_to_(\d+)\.[\w.]+$")


def acceptance_batches(criteria: int) -> list[tuple[str, str]]:
    """Titles and file names, without what the language adds, of the tasks that write acceptance tests.

    An agent loses track of too many tests at once.
    """
    if criteria <= _BATCH + 2:
        return [("Write and run acceptance tests", "acceptance")]
    starts = range(1, criteria + 1, _BATCH)
    ranges = [(first, min(first + _BATCH - 1, criteria)) for first in starts]
    return [(f"Acceptance tests for criteria {a} to {b}", f"criteria_{a}_to_{b}") for a, b in ranges]


def batch_of(path: str, criteria: set[int]) -> set[int]:
    """The criteria that a file written by one of these tasks has to cover."""
    match = _BATCH_FILE.search(path)
    return criteria & set(range(int(match[1]), int(match[2]) + 1)) if match else criteria


@dataclass
class AcceptanceReport:
    covered: set[int] = field(default_factory=set)
    problems: list[str] = field(default_factory=list)


def criterion_number(function: str) -> int | None:
    match = _AC_NAME.match(function)
    return int(match[1]) if match else None


def inspect_acceptance_tests(
    workspace: Path, directory: str, criteria: set[int], programs: Sequence[str] = (), file: str | None = None
) -> AcceptanceReport:
    """Judge all test files in a directory, or only one `file`.

    If the project has command line programs, every test has to start one: a user cannot call its functions.
    """
    report = AcceptanceReport()
    files = [workspace / file] if file else sorted((workspace / directory).rglob("test_*.py"))
    for path in files:
        relative = path.relative_to(workspace).as_posix()
        try:
            tree = ast.parse(path.read_text("utf-8"))
        except (SyntaxError, UnicodeDecodeError) as exc:
            report.problems.append(f"{relative} cannot be parsed: {exc}")
            continue
        starters = _starting_helpers(tree)
        if not programs and not _imports_project(tree, workspace):
            report.problems.append(f"{relative} does not import any project module, so it cannot test the project.")
            continue
        helpers = _asserting_helpers(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) or not node.name.startswith("test"):
                continue
            number = criterion_number(node.name)
            if number is None or number not in criteria:
                report.problems.append(f"{relative}: {node.name} is not named after an existing criterion.")
            elif _skipped(node):
                report.problems.append(f"{relative}: {node.name} is skipped.")
            elif programs and not _names(node) & starters:
                report.problems.append(
                    f"{relative}: {node.name} does not start the program. Run it as a user does: "
                    f'subprocess.run([sys.executable, "-m", "{programs[0]}", ...]), without calling its functions.'
                )
            elif not _asserts(node, helpers):
                report.problems.append(f"{relative}: {node.name} asserts nothing.")
            else:
                report.covered.add(number)
    missing = sorted(criteria - report.covered)
    if missing:
        names = ", ".join(f"test_ac_{n}_..." for n in missing)
        report.problems.append(f"No usable test exists for these criteria: {names}")
    return report


def _imports_project(tree: ast.Module, workspace: Path) -> bool:
    folders = [f for f in workspace.iterdir() if f.is_dir() and not f.name.startswith((".", "node_modules"))]
    roots = [workspace, *folders, *(f / "src" for f in folders)]  # a project can consist of several parts
    for node in ast.walk(tree):
        modules: list[str] = []
        if isinstance(node, ast.Import):
            modules = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            modules = [node.module]
        for module in modules:
            places = [r.joinpath(*module.split(".")) for r in roots]
            if any(b.is_dir() or b.with_suffix(".py").is_file() for b in places) and not module.startswith("tests"):
                return True
    return False


def _names(node: ast.AST) -> set[str]:
    found = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        found |= {a.arg for a in node.args.args}  # fixtures
    return found


def _starting_helpers(tree: ast.Module) -> set[str]:
    """Names whose use starts a program: subprocess, and functions of this file that use it, directly or not."""
    found = {"subprocess"}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            found |= {a.asname or a.name for a in node.names}
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and not n.name.startswith("test")]
    for _ in functions:
        found |= {f.name for f in functions if _names(f) & found}
    return found


def _has_assertion(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Assert) and not isinstance(child.test, ast.Constant):
            return True
        if isinstance(child, ast.Attribute) and (child.attr in {"raises", "fail"} or child.attr.startswith("assert")):
            return True
    return False


def _asserting_helpers(tree: ast.Module) -> set[str]:
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
    return {f.name for f in functions if not f.name.startswith("test") and _has_assertion(f)}


def _asserts(node: ast.AST, helpers: set[str]) -> bool:
    called = {c.func.id for c in ast.walk(node) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
    return _has_assertion(node) or bool(called & helpers)


def _skipped(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    source = " ".join(ast.unparse(d) for d in node.decorator_list)
    calls = {ast.unparse(c.func) for c in ast.walk(node) if isinstance(c, ast.Call)}
    return "skip" in source or "xfail" in source or bool(calls & {"pytest.skip", "pytest.xfail"})
