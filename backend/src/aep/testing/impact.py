"""Which files a change touches: who imports what, followed from file to file.

Read from the imports of Python, JavaScript and TypeScript. Connections that a program only makes while it runs stay
unseen, so this says where to look first, never that something is unaffected.
"""

import ast
import posixpath
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from aep.testing.node_source import exported, without_comments

_JS = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx", ".vue", ".svelte")
_FROM = re.compile(r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\(\s*)["']([^"'\n]+)["']""")
_ALIAS = re.compile(r"^[@~]/")  # the usual short name of the source folder
_WORD = re.compile(r"[A-Za-z]{3,}")
_MAX_BYTES = 500_000


@dataclass(frozen=True)
class CodeMap:
    imports: Mapping[str, frozenset[str]]  # file -> files of the project that it imports
    names: Mapping[str, tuple[str, ...]]  # file -> functions and classes that others can use

    def importers(self, files: Iterable[str]) -> dict[str, int]:
        """Everything that uses these files, also indirectly, with the number of steps. The nearest come first."""
        users: dict[str, set[str]] = {}
        for file, used in self.imports.items():
            for other in used:
                users.setdefault(other, set()).add(file)
        start = set(files)
        found: dict[str, int] = {}
        now, steps = start, 0
        while now:
            steps += 1
            now = {u for f in now for u in users.get(f, ())} - start - found.keys()
            found |= dict.fromkeys(sorted(now), steps)
        return found

    def imported(self, files: Iterable[str]) -> list[str]:
        start = set(files)
        return sorted({i for f in start for i in self.imports.get(f, ())} - start)

    def affected(self, files: Iterable[str], is_test: Callable[[str], bool]) -> tuple[list[str], list[str]]:
        """The code and the tests that can break when these files change."""
        users = list(self.importers(files))
        return [f for f in users if not is_test(f)], [f for f in users if is_test(f)]

    def render(self, files: Iterable[str], limit: int) -> str:
        """One line for each file: what it offers and who uses it."""
        lines, size = [], 0
        for file in files:
            users = [u for u, steps in self.importers([file]).items() if steps == 1]
            line = file
            if names := self.names.get(file):
                line += f": {', '.join(names[:12])}{' ...' if len(names) > 12 else ''}"
            if users:
                line += f" (used by {', '.join(users[:5])}{f' and {len(users) - 5} more' if len(users) > 5 else ''})"
            size += len(line) + 1
            if size > limit:
                lines.append("...")
                break
            lines.append(line)
        return "\n".join(lines)


def read_code(workspace: Path, files: Iterable[str]) -> CodeMap:
    known = {f for f in files if f.endswith((".py", *_JS))}
    modules = _modules(known)
    imports: dict[str, frozenset[str]] = {}
    names: dict[str, tuple[str, ...]] = {}
    for file in sorted(known):
        path = workspace / file
        if not path.is_file() or path.stat().st_size > _MAX_BYTES:
            continue
        text = path.read_text("utf-8", errors="replace")
        used, offered = _python(text, file, modules) if file.endswith(".py") else _script(text, file, known)
        imports[file] = frozenset(used - {file})
        names[file] = tuple(offered)
    return CodeMap(imports, names)


def _modules(files: Iterable[str]) -> dict[str, list[str]]:
    """Every name under which a Python file can be imported. It does not have to start at the top of the project."""
    found: dict[str, list[str]] = {}
    for file in files:
        if not file.endswith(".py"):
            continue
        parts = file.removesuffix(".py").split("/")
        if parts[-1] == "__init__":
            parts.pop()
        for start in range(len(parts)):
            found.setdefault(".".join(parts[start:]), []).append(file)
    return found


def _python(text: str, file: str, modules: Mapping[str, list[str]]) -> tuple[set[str], list[str]]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return set(), []
    wanted: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            wanted |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                folder = file.split("/")[: -node.level]
                base = ".".join([*folder, *([base] if base else [])])
            wanted |= {base, *(f"{base}.{a.name}".strip(".") for a in node.names)}
    used = set()
    for name in wanted:
        candidates = modules.get(name, [])
        if candidates:  # of several with the same name, the one that is nearest
            used.add(max(candidates, key=lambda c: (len(posixpath.commonprefix([c, file])), -len(c))))
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    return used, [n.name for n in tree.body if isinstance(n, kinds) and not n.name.startswith("_")]


def _script(text: str, file: str, files: set[str]) -> tuple[set[str], list[str]]:
    code = without_comments(text)
    used = set()
    for target in _FROM.findall(code):
        if target.startswith("."):
            places = [posixpath.normpath(posixpath.join(posixpath.dirname(file), target))]
        elif _ALIAS.match(target):
            parts = file.split("/")[:-1]
            places = [
                "/".join([*parts[:n], *more, target[2:]]) for n in range(len(parts), -1, -1) for more in ([], ["src"])
            ]
        else:
            continue
        if found := next((f for p in places if (f := _resolve(p, files))), None):
            used.add(found)
    return used, sorted(exported(text))


def _resolve(place: str, files: set[str]) -> str | None:
    stem = re.sub(r"\.[cm]?jsx?$", "", place)  # TypeScript names the file that it will become
    options = [place, *(f"{s}{e}" for s in dict.fromkeys((place, stem)) for e in _JS)]
    return next((o for o in [*options, *(f"{place}/index{e}" for e in _JS)] if o in files), None)


def most_relevant(files: Iterable[str], wish: str, code: CodeMap, is_test: Callable[[str], bool]) -> list[str]:
    """The files that a wish is most likely about first: their names and what they offer are compared with its words."""
    words = {w.lower() for w in _WORD.findall(wish)}

    def score(file: str) -> float:
        own = " ".join([file, *code.names.get(file, ())])
        parts = {p.lower() for p in _WORD.findall(re.sub(r"([a-z])([A-Z])", r"\1 \2", own))}
        hits = sum(
            any(p == w or (len(p) > 3 and w.startswith(p)) or (len(w) > 3 and p.startswith(w)) for w in words)
            for p in parts
        )
        return hits + (3 if file in wish else 0)

    scores = {f: score(f) for f in files}
    for file in [f for f, s in scores.items() if s >= 2]:  # whoever uses a likely file is likely as well
        for neighbour in [*code.imported([file]), *(u for u, n in code.importers([file]).items() if n == 1)]:
            if neighbour in scores:
                scores[neighbour] += 0.5
    return sorted(scores, key=lambda f: (is_test(f), -scores[f], f))
