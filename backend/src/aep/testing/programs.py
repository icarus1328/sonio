"""Finding the command line programs of a project, so that the platform can start them as a user would."""

import ast
from pathlib import Path

_FRAMEWORKS = {"click", "typer"}


def find_programs(workspace: Path, files: list[str]) -> list[str]:
    """Modules to start with `python -m`. Empty if the project has no command line program.

    A module that reads the command line but has no way to be started is included: starting it will show the defect.
    """
    trees = {}
    for file in files:
        if file.endswith(".py"):
            try:
                trees[file] = ast.parse((workspace / file).read_text("utf-8"))
            except (OSError, SyntaxError, ValueError):
                continue  # the build check reports this
    readers = [f for f, tree in trees.items() if _reads_command_line(tree)]
    if not readers:
        return []
    names = {module_of(f).rsplit(".", 1)[-1] for f in readers}
    starters = [f for f, tree in trees.items() if f.endswith("__main__.py") or has_guard(tree)]
    started = [f for f in starters if f in readers or _imported(trees[f]) & names]
    # A package's __main__.py is the intended way to start it.
    ordered = sorted(started or readers, key=lambda f: (not f.endswith("__main__.py"), f))
    return [module_of(f) for f in ordered]


def module_of(file: str) -> str:
    return file.removesuffix(".py").removesuffix("/__main__").replace("/", ".")


def _reads_command_line(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in {"parse_args", "parse_known_args"}:
            return True
        if isinstance(node, ast.Import) and any(a.name in _FRAMEWORKS for a in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and node.module in _FRAMEWORKS:
            return True
    return False


def has_guard(tree: ast.Module) -> bool:
    return any(isinstance(n, ast.If) and "__name__" in ast.unparse(n.test) for n in tree.body)


def _imported(tree: ast.Module) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            found |= {a.name for a in node.names} | {(node.module or "").rsplit(".", 1)[-1]}
        elif isinstance(node, ast.Import):
            found |= {a.name.rsplit(".", 1)[-1] for a in node.names}
    return found
