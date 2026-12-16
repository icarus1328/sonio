"""Deterministic checks for careless edits that tests do not notice."""

import ast


def careless_edits(path: str, before: str | None, after: str) -> list[str]:
    """What an edit to a Python file left behind or lost. `before` is None for a new file."""
    try:
        new = ast.parse(after)
        old = ast.parse(before or "")
    except SyntaxError:
        return []  # the build check reports this
    problems = []
    old_docs, new_docs = _docstrings(old), _docstrings(new)
    lost = [name for name, doc in old_docs.items() if doc and name in new_docs and not new_docs[name]]
    if lost:
        problems.append(f"the docstring of {', '.join(lost)} was removed; restore it")
    gone = _removed(old, new)
    if gone:
        problems.append(f"{', '.join(gone)} was removed; restore it unless your task asks for its removal")
    if not _starts(new) and _parses_arguments(new):
        problems.append(
            "this is a command line program, but nothing happens when it is started with python -m; end the file with "
            'if __name__ == "__main__": and a call of its main function'
        )
    lines = _prints(new)
    if lines and not _prints(old) and not _is_program(path, new):
        where = ", ".join(map(str, lines))
        problems.append(f"line {where} prints to the console; remove that unless the specification asks for it")
    return problems


def unused_offers(sources: dict[str, str]) -> list[str]:
    """Public functions and classes of one module that no other code of a program uses.

    Parts are written by different agents, and nobody notices if one provides something that the next never calls.
    """
    trees = {}
    for path, text in sources.items():
        try:
            trees[path] = ast.parse(text)
        except SyntaxError:
            return []  # the build check reports this
    used: set[str] = set()
    for tree in trees.values():
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                used.add(node.id)
            elif isinstance(node, ast.Attribute):
                used.add(node.attr)
    found = []
    for path, tree in trees.items():
        for node in tree.body:
            # Decorated functions are used by the framework that provides the decorator.
            if isinstance(node, _DEFINITIONS) and not node.name.startswith("_") and not node.decorator_list:
                if node.name not in used and node.name != "main":
                    found.append(f"{path} offers {node.name}")
    return found


def _removed(old: ast.Module, new: ast.Module) -> list[str]:
    """Public functions, classes and methods that can no longer be reached under their name."""
    before, after = _bound(old.body), _bound(new.body)
    gone = []
    for name, node in before.items():
        if name.startswith("_") or not isinstance(node, _DEFINITIONS):
            continue
        if name not in after:
            gone += [] if "*" in after else [name]
            continue
        now = after[name]
        # With other base classes, a method may have moved to one of them.
        if not isinstance(node, ast.ClassDef) or not isinstance(now, ast.ClassDef) or _bases(node) != _bases(now):
            continue
        members, left = _bound(node.body), _bound(now.body)
        methods = [m for m, d in members.items() if isinstance(d, _DEFINITIONS) and not m.startswith("_")]
        gone += [f"{name}.{m}" for m in methods if m not in left]
    return gone


_DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _bases(node: ast.ClassDef) -> list[str]:
    return [ast.unparse(b) for b in node.bases]


def _bound(body: list[ast.stmt]) -> dict[str, ast.AST]:
    """Names that a module or class body defines, including those in if, try and with blocks."""
    found: dict[str, ast.AST] = {}
    for node in body:
        if isinstance(node, _DEFINITIONS):
            found[node.name] = node
        elif isinstance(node, ast.Import | ast.ImportFrom):
            found.update({a.asname or a.name: node for a in node.names})
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            found.update({n.id: node for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)})
        else:
            for field in ("body", "orelse", "finalbody"):
                found.update(_bound(getattr(node, field, [])))
            for handler in getattr(node, "handlers", []):
                found.update(_bound(handler.body))
    return found


def _docstrings(tree: ast.Module) -> dict[str, str | None]:
    found = {"the module": ast.get_docstring(tree)}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                # A property has several definitions of one name; its documentation is on the first.
                found[prefix + child.name] = found.get(prefix + child.name) or ast.get_docstring(child)
                visit(child, f"{prefix}{child.name}.")

    visit(tree, "")
    return found


def _prints(tree: ast.Module) -> list[int]:
    calls = (n for n in ast.walk(tree) if isinstance(n, ast.Call))
    printing = [c for c in calls if isinstance(c.func, ast.Name) and c.func.id == "print"]
    return sorted(c.lineno for c in printing if not any(k.arg == "file" for k in c.keywords))


def _starts(tree: ast.Module) -> bool:
    return any(isinstance(n, ast.If) and "__name__" in ast.unparse(n.test) for n in tree.body)


def _parses_arguments(tree: ast.Module) -> bool:
    """Whether the module reads the command line itself and defines a main function to be started with."""
    names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)}
    return "main" in names and any(isinstance(n, ast.Attribute) and n.attr == "parse_args" for n in ast.walk(tree))


_PROGRAM_MODULES = {"argparse", "cmd", "click", "typer"}


def _is_program(path: str, tree: ast.Module) -> bool:
    """Command line modules print on purpose."""
    if path.rsplit("/", 1)[-1] in {"__main__.py", "cli.py", "main.py"}:
        return True
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and "__name__" in ast.unparse(node.test):
            return True
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == "main":
            return True
        if isinstance(node, ast.Import) and any(a.name in _PROGRAM_MODULES for a in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and node.module in _PROGRAM_MODULES:
            return True
    return False
