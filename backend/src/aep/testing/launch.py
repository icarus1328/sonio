"""Finding what a user can start in a project: command line programs, servers and web pages."""

import ast
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from aep.execution.policy import Program
from aep.testing import node_source
from aep.testing.any_toolchain import Manifest, in_order
from aep.testing.node_toolchain import NodeToolchain
from aep.testing.programs import has_guard, module_of
from aep.testing.toolchains import Stack

_PYTHON_APP = re.compile(r"^(\w+)\s*(?::[^=\n]+)?=\s*(?:\w+\.)?(FastAPI|Starlette|Flask)\(", re.M)
_PORT = re.compile(
    r"""process\.env\.PORT\s*(?:\|\||\?\?)\s*["']?(\d{4,5})"""
    r"""|(?:environ\.get|getenv)\(\s*["']PORT["']\s*,\s*["']?(\d{4,5})"""
    r"""|\bport\s*=\s*(\d{4,5})\b|\.listen\(\s*(\d{4,5})\b""",
    re.IGNORECASE,
)
_LOCAL = ["--host", "127.0.0.1", "--port", "{port}"]


@dataclass(frozen=True)
class Launch:
    title: str
    steps: Sequence[Sequence[str]]  # the last one is the program; `{port}` becomes a free port
    folder: str = ""
    web: bool = False
    programs: Mapping[str, Program] = field(default_factory=dict)  # needed besides those of the languages
    lines: Sequence[str] = ()  # instead of `steps`: command lines that an agent chose
    part: str = ""  # of the project: the programs of different parts, such as a server and its pages, belong together
    port: int | None = None  # where other parts expect it, if that is known


def find_launches(stack: Stack, workspace: Path, files: list[str]) -> list[Launch]:
    """What can be started, web applications first. `files` are those that are not tests."""
    found: list[Launch] = []
    manifest = stack.manifest(workspace)
    if isinstance(manifest, Manifest):
        before = [in_order(manifest.ready())] if manifest.ready() else []
        found += [
            Launch(s.command, (), web=s.kind == "web", lines=[*before, s.command], part=s.command)
            for s in manifest.start
        ]
    for language in stack.languages:
        if language.profile.engine == "any":
            continue
        mine = [f for f in files if stack.of(f) is language]
        if isinstance(language, NodeToolchain):
            found += _node(language, workspace, mine)
        else:
            found += _python(workspace, mine, language.programs(workspace, mine), language.import_paths(workspace))
    if not any(x.web for x in found) and not isinstance(manifest, Manifest):
        found += _pages(files)
    else:  # the pages of an application are a part of their own, and are shown beside its server
        parts = {p for t in stack.languages if isinstance(t, NodeToolchain) for p in t.parts(workspace)}
        served = {x.part for x in found if x.web}
        found += [replace(p, part=p.folder) for p in _pages(files) if p.folder in parts - served]
    unique = {x.title: x for x in reversed(found)}  # the first of each title wins
    return sorted(reversed(unique.values()), key=lambda x: not x.web)


def belong_together(launches: Sequence[Launch]) -> list[Launch]:
    """The web application of every part of a project, so that for example pages find their server."""
    first: dict[str, Launch] = {}
    for launch in launches:
        if launch.web:
            first.setdefault(launch.part, launch)
    return list(first.values())


def _port(text: str, usual: int | None = None) -> int | None:
    """The port that a server uses if nobody chooses another one. Pages often contain it."""
    found = _PORT.search(text)
    return int(next(filter(None, found.groups()))) if found else usual


def _python(workspace: Path, files: list[str], commands: Mapping[str, str], paths: list[str]) -> list[Launch]:
    found = []
    if "manage.py" in files:
        serve = ["python", "manage.py", "runserver", "127.0.0.1:{port}", "--noreload"]
        found.append(
            Launch("manage.py", [["python", "manage.py", "migrate"], serve], web=True, part="python", port=8000)
        )
    for file in files:
        text = (workspace / file).read_text("utf-8", errors="replace")
        prefix = next((p for p in sorted(paths, key=len, reverse=True) if file.startswith(f"{p}/")), "")
        module = module_of(file.removeprefix(f"{prefix}/"))
        app, factory = _PYTHON_APP.search(text), _factory(text)
        if (app and app[2] == "Flask") or (factory and not app and "Flask(" in text):
            serve = ["python", "-m", "flask", "--app", module, "run", *_LOCAL]
            found.append(Launch(file, [serve], web=True, part="python", port=_port(text, 5000)))
        elif app:
            serve = ["python", "-m", "uvicorn", f"{module}:{app[1]}", *_LOCAL]
            found.append(Launch(file, [serve], web=True, part="python", port=_port(text, 8000)))
        elif factory and re.search(r"(?:FastAPI|Starlette)\(", text):
            serve = ["python", "-m", "uvicorn", "--factory", f"{module}:{factory}", *_LOCAL]
            found.append(Launch(file, [serve], web=True, part="python", port=_port(text, 8000)))
    served = {x.title for x in found}
    found += [Launch(file, [command.split()]) for command, file in commands.items() if file not in served]
    for file in files:
        if file.endswith("/__main__.py") or _is_guarded(workspace / file):
            found.append(Launch(file, [["python", "-m", module_of(file)]]))
    if not found:  # a script without any structure
        names = ("main.py", "app.py", "game.py", "run.py")
        found += [Launch(f, [["python", f]]) for f in files if f.rsplit("/", 1)[-1] in names]
    return found


def _factory(text: str) -> str | None:
    """The function of a module that creates its web application, if it can be called without arguments."""
    if "create_app" not in text and "make_app" not in text:
        return None
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name in ("create_app", "make_app"):
            arguments = node.args
            required = len(arguments.posonlyargs) + len(arguments.args) - len(arguments.defaults)
            if not required and all(d is not None for d in arguments.kw_defaults):
                return node.name
    return None


def _is_guarded(file: Path) -> bool:
    try:
        return has_guard(ast.parse(file.read_text("utf-8")))
    except (OSError, SyntaxError, ValueError):
        return False


def _node(language: NodeToolchain, workspace: Path, files: list[str]) -> list[Launch]:
    found = []
    started = set()
    for folder, scripts in language.scripts(workspace).items():
        prefix = f"{folder}/" if folder else ""
        build = [["npm", "run", "build"]] if "build" in scripts else []
        if "vite" in language.executables(workspace, folder) and (workspace / folder / "index.html").is_file():
            serve = ["vite", "preview", *_LOCAL, "--strictPort"]
            found.append(
                Launch(f"{prefix}index.html", [["vite", "build"], serve], folder, True, part=folder, port=5173)
            )
        if "start" in scripts:
            title = f"npm start{f' in {folder}' if folder else ''}"
            texts = [node_source.without_comments(_text(workspace / f)) for f in files if f.startswith(prefix)]
            port = next(filter(None, map(_port, texts)), None)
            found.append(Launch(title, [*build, ["npm", "start"]], folder, True, part=folder, port=port))
            started.add(prefix)
    for file in files:
        code = node_source.without_comments(_text(workspace / file))
        if re.search(r"\.listen\s*\(", code) and re.search(r"\.[cm]?[jt]s$", file):
            owner = max(
                (p for p in language.scripts(workspace) if not p or file.startswith(f"{p}/")), key=len, default=""
            )
            if (f"{owner}/" if owner else "") not in started:
                found.append(Launch(file, [["node", file]], web=True, part=owner, port=_port(code)))
    return found + [Launch(f, [c.split()]) for c, f in language.programs(workspace, files).items()]


def _text(file: Path) -> str:
    return file.read_text("utf-8", errors="replace")


def _pages(files: list[str]) -> list[Launch]:
    """Plain web pages. A small server shows them, because browsers refuse modules of pages opened as files."""
    server = {"pages": Program(Path(getattr(sys, "_base_executable", sys.executable)), ("-m", "http.server"))}
    pages = [f for f in files if f.rsplit("/", 1)[-1] == "index.html" and f.count("/") < 2 and "templates/" not in f]
    return [
        Launch(f, [["pages", "{port}", "--bind", "127.0.0.1"]], f.rpartition("/")[0], True, server)
        for f in sorted(pages, key=lambda f: f.count("/"))
    ]
