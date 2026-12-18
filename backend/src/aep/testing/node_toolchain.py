"""JavaScript and TypeScript: npm packages, and the tools that a project itself uses for building and testing."""

import json
import re
import shutil
import subprocess
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

from aep.domain.errors import InvalidInputError
from aep.execution.access import HELPERS
from aep.execution.broker import InstallError
from aep.execution.policy import Program
from aep.security.static_scan import StaticFinding
from aep.testing import node_source
from aep.testing.acceptance import AcceptanceReport
from aep.testing.junit import TestCase, parse_jest, parse_node_junit
from aep.testing.profile import Installer, Job, Profile, ToolchainError

_SYNTAX = HELPERS / "node_syntax.mjs"
_REGISTRY = "https://registry.npmjs.org/"
_SECTIONS = ("dependencies", "devDependencies", "optionalDependencies")
_SKIPPED = {"node_modules", "dist", "build", "out", "coverage", "vendor", "tests", "test", "docs"}
_NAME = r"(?:@[a-z0-9~-][a-z0-9._~-]*/)?[a-z0-9~-][a-z0-9._~-]*"
_VERSION = r"[\w.^~<>=*| +-]+"
_REQUIREMENT = re.compile(rf"({_NAME})(?:@({_VERSION}))?", re.IGNORECASE)
_DEV = re.compile(
    r"typescript|@types/.*|vite|@vitejs/.*|vitest|jsdom|@testing-library/.*|jest|mocha|chai|supertest|eslint|prettier"
)
_BUILT_IN = frozenset(
    "assert async_hooks buffer child_process cluster crypto dns events fs http http2 https module net os path "
    "perf_hooks process readline sqlite stream string_decoder test timers tls tty url util v8 vm worker_threads "
    "zlib".split()
)
_MISSING = [
    re.compile(r"Cannot find (?:package|module) '([^'./][^']*)'"),
    re.compile(r"Failed to resolve import \"([^\"./][^\"]*)\""),
    re.compile(r"Could not find a declaration file for module '([^'./][^']*)'"),
]
_TEST_FILE = re.compile(r"\.(?:test|spec)\.[cm]?[jt]sx?$")
_CONFIG_FILE = re.compile(r"(?:^|/)(?:[\w.-]+\.config|\.[\w.-]+rc)\.[cm]?[jt]s$")
_PACKAGE_OF = {"tsc": "typescript"}

_VITE_CONFIG = """\
{imports}import {{ defineConfig }} from "vitest/config";

export default defineConfig({{
  {plugins}cacheDir: ".vite",
  test: {{ environment: "{environment}", globals: true, include: ["tests/**/*.test.{{js,jsx,ts,tsx}}"] }},
}});
"""


@lru_cache(1)
def _node() -> Path:
    found = shutil.which("node")
    if not found:
        raise ToolchainError(
            "JavaScript and TypeScript need Node.js 22.18 or newer. Install it from https://nodejs.org, restart Sonio "
            "and continue."
        )
    return Path(found).resolve()


def _npm() -> tuple[str, ...]:
    script = _node().parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
    if not script.is_file():
        raise ToolchainError(f"npm was not found next to {_node()}. Install Node.js from https://nodejs.org.")
    return (str(script),)


def _folders(workspace: Path, depth: int = 2, prefix: str = "") -> Iterator[str]:
    """Folders in which projects can be, not deeper than in apps/web."""
    if depth:
        for folder in sorted(f for f in (workspace / prefix).iterdir() if f.is_dir()):
            if not folder.name.startswith(".") and folder.name not in _SKIPPED:
                yield f"{prefix}{folder.name}"
                yield from _folders(workspace, depth - 1, f"{prefix}{folder.name}/")


def _packages(workspace: Path) -> list[str]:
    """Folders with a package.json. The project itself is an empty text."""
    return [f for f in ["", *_folders(workspace)] if (workspace / f / "package.json").is_file()]


def _manifest(folder: Path) -> dict[str, Any]:
    path = folder / "package.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text("utf-8-sig"))
    except ValueError as exc:
        raise ToolchainError(f"{path.name} in {folder.name} is not valid: {exc}") from exc
    if not isinstance(data, dict):
        raise ToolchainError(f"{path.name} in {folder.name} is not valid.")
    return data


def _section(manifest: Mapping[str, Any], name: str) -> dict[str, str]:
    found = manifest.get(name)
    return {k: v for k, v in found.items() if isinstance(v, str)} if isinstance(found, dict) else {}


def _dependencies(manifest: Mapping[str, Any]) -> dict[str, str]:
    return {k: v for section in _SECTIONS for k, v in _section(manifest, section).items()}


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", "utf-8", newline="\n")


def _sources(folder: Path) -> Iterator[Path]:
    for path in folder.iterdir():
        if path.is_dir():
            if path.name not in {"node_modules", "dist", "build", "out", "coverage"} and path.name[0] != ".":
                yield from _sources(path)
        elif re.search(r"\.[cm]?[jt]sx?$", path.name):
            yield path


class NodeToolchain:
    def __init__(self, name: str) -> None:
        self.profile = Profile.load(name)
        self._typed = name == "typescript"

    def detect(self, workspace: Path) -> bool:
        packages = _packages(workspace)
        if packages:
            typed = any((workspace / p / "tsconfig.json").is_file() for p in packages)
        else:
            found = [f.suffix for f in _sources(workspace) if not f.name.startswith("_aep_")]
            if not found:
                return False
            typed = any(s in (".ts", ".mts", ".cts", ".tsx") for s in found)
        return typed == self._typed

    def parts(self, workspace: Path) -> list[str]:
        return [p for p in _packages(workspace) if p]

    def import_paths(self, workspace: Path) -> list[str]:
        return []

    def scaffold(self, workspace: Path, title: str) -> None:
        if (workspace / "package.json").exists():
            return
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "project"
        _write_json(
            workspace / "package.json",
            {"name": slug, "version": "0.1.0", "private": True, "type": "module", "scripts": {"test": "node --test"}},
        )
        if self._typed:
            options = {
                "target": "ES2024",
                "lib": ["ES2024", "DOM", "DOM.Iterable"],
                "module": "ESNext",
                "moduleResolution": "bundler",
                "jsx": "react-jsx",
                "types": ["node"],
                "strict": True,
                "noEmit": True,
                "skipLibCheck": True,
                "allowImportingTsExtensions": True,
                "verbatimModuleSyntax": True,
                "erasableSyntaxOnly": True,
            }
            _write_json(workspace / "tsconfig.json", {"compilerOptions": options, "include": ["src", "tests", "*.ts"]})

    # Packages

    def package_name(self, requirement: str) -> str:
        match = _REQUIREMENT.fullmatch(requirement.strip())
        return (match[1] if match else requirement.strip()).lower()

    def declared_packages(self, workspace: Path) -> list[str]:
        """An alias counts as the package that it stands for, since that is what would be installed."""
        found: dict[str, None] = {}
        for folder in _packages(workspace):
            for name, spec in _dependencies(_manifest(workspace / folder)).items():
                alias = re.match(rf"npm:({_NAME})", spec, re.IGNORECASE)
                found[alias[1] if alias else name] = None
        return list(found)

    def needed(self, packages: Sequence[str]) -> list[str]:
        wanted = [p for p in packages if not p.startswith("node:") and p not in _BUILT_IN]
        for package in list(wanted):
            wanted += self.profile.companions.get(self.package_name(package), [])
        return list(dict.fromkeys(wanted))

    def declare(self, workspace: Path, packages: Sequence[str]) -> None:
        """Nothing to do: installing enters packages into package.json, with the version that was installed."""

    def install(self, workspace: Path, packages: Sequence[str], installer: Installer | None = None) -> None:
        """Install what every package.json asks for, and add the rest of `packages` to the first of them.

        npm and everything it downloads is kept away from the project and the computer, see ExecutionBroker.install.
        """
        if installer is None:
            raise ToolchainError("npm packages can only be installed in isolation.")
        for package in packages:
            if not _REQUIREMENT.fullmatch(package):
                raise InvalidInputError(f"'{package}' is not the plain name of an npm package.")
        declared = {p.lower() for p in self.declared_packages(workspace)}
        new = [p for p in packages if self.package_name(p) not in declared]
        for folder in _packages(workspace):
            self._install_in(workspace / folder, new, installer)
            new = []

    def _install_in(self, folder: Path, new: list[str], installer: Installer) -> None:
        manifest = _manifest(folder)
        if manifest.get("workspaces"):
            raise ToolchainError(
                "This repository uses npm workspaces, which Sonio cannot install yet. Import the part that you want "
                "to change as a repository of its own."
            )
        stage: dict[str, Any] = {"name": "project", "version": "0.0.0", "private": True}
        for section in _SECTIONS:
            stage[section] = _section(manifest, section)
            for name, spec in stage[section].items():
                if not re.fullmatch(rf"npm:{_NAME}(?:@{_VERSION})?|{_VERSION}|", spec, re.IGNORECASE):
                    raise ToolchainError(
                        f"{name} comes from '{spec[:100]}'. Only packages from npmjs.com are supported."
                    )
        overrides = _section(manifest, "overrides")
        stage["overrides"] = {k: v for k, v in overrides.items() if re.fullmatch(_VERSION, v)}
        added: dict[str, str] = {}
        for package in new:
            name, _, version = package.lower().rpartition("@") if "@" in package[1:] else (package.lower(), "", "")
            section = "devDependencies" if _DEV.fullmatch(name) else "dependencies"
            stage[section][name] = version or "latest"
            added[name] = section
        if not _dependencies(stage):
            return
        files = {"package.json": json.dumps(stage).encode()}
        lock = self._usable_lock(folder)
        if lock:
            files["package-lock.json"] = lock
        result = self._npm_install(files, folder / "node_modules", installer, exact=bool(lock) and not added)
        if added:
            self._enter(folder, manifest, added, result.get("package-lock.json"))

    @staticmethod
    def _usable_lock(folder: Path) -> bytes | None:
        """The lock file, unless it names other places to download from."""
        try:
            raw = (folder / "package-lock.json").read_bytes()
            entries = json.loads(raw)["packages"].values()
            safe = all(not e.get("link") and e.get("resolved", _REGISTRY).startswith(_REGISTRY) for e in entries)
        except (OSError, ValueError, KeyError, AttributeError):
            return None
        return raw if safe else None

    @staticmethod
    def _npm_install(
        files: dict[str, bytes], target: Path, installer: Installer, *, exact: bool
    ) -> Mapping[str, bytes]:
        options = ["--ignore-scripts", "--no-audit", "--no-fund", "--no-progress", "--loglevel=error"]
        options.append(f"--registry={_REGISTRY}")
        # Older projects often have packages that disagree about each other's versions.
        attempts = [["ci"]] if exact else []
        attempts += [["install"], ["install", "--legacy-peer-deps"]]
        npm, left = Program(_node(), _npm()), ["package-lock.json"]
        for attempt in attempts[:-1]:
            try:
                return installer(npm, [*attempt, *options], files, target, left)
            except InstallError:
                continue
        return installer(npm, [*attempts[-1], *options], files, target, left)

    def _enter(self, folder: Path, manifest: dict[str, Any], added: dict[str, str], raw_lock: bytes | None) -> None:
        """Add new packages to package.json and the lock file, with the versions that npm chose."""
        lock = json.loads(raw_lock or b"{}")
        entries = lock.get("packages", {})
        for name, section in added.items():
            version = entries.get(f"node_modules/{name}", {}).get("version")
            spec = f"^{version}" if version else "latest"
            manifest[section] = dict(sorted({**_section(manifest, section), name: spec}.items()))
        if "vite" in added and not any(folder.glob("vite.config.*")):
            self._configure_vite(folder, manifest)
        _write_json(folder / "package.json", manifest)
        if entries:
            lock["name"] = manifest.get("name", folder.name)
            lock["version"] = manifest.get("version", "0.0.0")
            entries[""] = {k: manifest[k] for k in ("name", "version", "license", *_SECTIONS) if manifest.get(k)}
            _write_json(folder / "package-lock.json", lock)

    @staticmethod
    def _configure_vite(folder: Path, manifest: dict[str, Any]) -> None:
        declared = _dependencies(manifest)
        react = "@vitejs/plugin-react" in declared
        config = _VITE_CONFIG.format(
            imports='import react from "@vitejs/plugin-react";\n' if react else "",
            plugins="plugins: [react()],\n  " if react else "",
            environment="jsdom" if "jsdom" in declared else "node",
        )
        (folder / "vite.config.js").write_text(config, "utf-8", newline="\n")
        scripts = {"dev": "vite", "build": "vite build", "test": "vitest run"}
        manifest["scripts"] = {**_section(manifest, "scripts"), **scripts}
        tsconfig = folder / "tsconfig.json"
        if tsconfig.is_file():
            settings = json.loads(tsconfig.read_text("utf-8"))
            settings["compilerOptions"]["types"] = ["node", "vite/client"]
            _write_json(tsconfig, settings)

    def missing_package(self, workspace: Path, failure: str) -> str | None:
        for pattern in _MISSING:
            if match := pattern.search(failure):
                name = "/".join(match[1].split("/")[: 2 if match[1].startswith("@") else 1])
                return name if _REQUIREMENT.fullmatch(name) and name not in _BUILT_IN else None
        return None

    # Commands

    def executables(self, workspace: Path, folder: str = "") -> dict[str, Program]:
        node = _node()
        found = {}
        for name, rules in self.profile.programs.items():
            only = tuple(rules["subcommands"]) if "subcommands" in rules else None
            if name == "node":
                found[name] = Program(node)
            elif name == "npm":
                found[name] = Program(node, _npm(), only)
            elif script := self._script_of(workspace / folder / "node_modules", name):
                found[name] = Program(node, (str(script),), only)
        return found

    @staticmethod
    def _script_of(installed: Path, name: str) -> Path | None:
        package = installed / _PACKAGE_OF.get(name, name)
        try:
            start = json.loads((package / "package.json").read_text("utf-8")).get("bin")
        except (OSError, ValueError):
            return None
        script = start.get(name) if isinstance(start, dict) else start
        return (package / script).resolve() if isinstance(script, str) and (package / script).is_file() else None

    def _runner(self, folder: Path) -> str:
        manifest = _manifest(folder)
        declared = _dependencies(manifest)
        for name in ("vitest", "jest"):
            if name in declared:
                return name
        script = _section(manifest, "scripts").get("test", "")
        own = script and "no test specified" not in script and not script.startswith("node --test")
        return "npm" if own else "node"

    def builds(self, workspace: Path) -> list[Job]:
        syntax = Program(_node(), ("--experimental-vm-modules", str(_SYNTAX), "."))
        jobs = [Job(["syntax"], title=f"reading {self.profile.title}", programs={"syntax": syntax})]
        for folder in _packages(workspace):
            path = workspace / folder
            if self._script_of(path / "node_modules", "tsc") and (path / "tsconfig.json").is_file():
                jobs.append(Job(self.profile.commands["types"], folder))
            script = _section(_manifest(path), "scripts").get("build", "")
            if script and not script.startswith("tsc --noEmit") and self._can_build(path, script):
                jobs.append(Job(self.profile.commands["build"], folder))
        return jobs

    @staticmethod
    def _can_build(folder: Path, script: str) -> bool:
        """While a web page is being written, its parts appear one after the other."""
        if not script.startswith("vite build"):
            return True
        page = folder / "index.html"
        if not page.is_file():
            return False
        text = page.read_text("utf-8", errors="replace")
        wanted = re.findall(r"<script[^>]*\ssrc=[\"']\.?/?(?!/|https?:)([^\"']+)", text)
        return all((folder / w).is_file() for w in wanted)

    def tests(self, workspace: Path) -> list[Job]:
        jobs = []
        packages = _packages(workspace) or [""]
        for folder in packages:
            prefix = f"{folder}/" if folder else ""
            others = [p for p in packages if p != folder and p.startswith(prefix)]
            files = [f.relative_to(workspace).as_posix() for f in _sources(workspace / folder)]
            files = [f for f in files if _TEST_FILE.search(f) or "__tests__" in f.split("/")]
            files = [f for f in files if not f.startswith(tuple(f"{o}/" for o in others))]
            runner = self._runner(workspace / folder)
            if runner == "npm":
                jobs.append(Job(["npm", "test"], folder))
                files = [f for f in files if f.startswith(f"{prefix}tests/")]
            if not files:
                continue
            if runner == "jest":
                jobs.append(Job(self.profile.commands["test_jest"], folder, f"{prefix}.aep-jest.json", parse_jest))
                continue
            command = list(self.profile.commands["test_vitest" if runner == "vitest" else "test_node"])
            if runner == "npm" or (runner == "node" and others):
                command.append("tests/**/*.test.*")

            def read(raw: bytes | None, root: Path, prefix: str = prefix) -> list[TestCase] | None:
                return parse_node_junit(raw, root, prefix)

            title = "vitest" if runner == "vitest" else "node --test"
            jobs.append(Job(command, folder, f"{prefix}.aep-junit.xml", read, title))
        return jobs

    def scripts(self, workspace: Path) -> dict[str, dict[str, str]]:
        """The scripts in the package.json of every package."""
        return {p: _section(_manifest(workspace / p), "scripts") for p in _packages(workspace)}

    def programs(self, workspace: Path, files: list[str]) -> dict[str, str]:
        start = " ".join(self.profile.commands["start"])
        found = {}
        for file in files:
            if re.search(r"\.[cm]?[jt]s$", file) and not _CONFIG_FILE.search(file):
                if node_source.is_program((workspace / file).read_text("utf-8", errors="replace")):
                    found[f"{start} {file}"] = file
        return found

    # Source code

    def root_of(self, workspace: Path, paths: Sequence[str]) -> str:
        """The package that most of these files belong to. Its tests are in it, where they find what is installed."""
        packages = sorted(_packages(workspace), key=len, reverse=True)
        owners = Counter(next((p for p in packages if not p or f.startswith(f"{p}/")), "") for f in paths)
        if owners:
            return owners.most_common(1)[0][0]
        return min(packages, key=len, default="")

    def _extension(self, workspace: Path, root: str, source: str = "") -> str:
        markup = source.endswith("x") if source else "react" in _dependencies(_manifest(workspace / root))
        typed = bool(re.search(r"\.[cm]?tsx?$", source)) if source else self._typed
        return ("ts" if typed else "js") + ("x" if markup else "")

    def unit_test(self, workspace: Path, source: str, label: str) -> str:
        root = self.root_of(workspace, [source])
        stem = re.sub(r"\W+", "_", source.rsplit("/", 1)[-1].split(".")[0]).strip("_") or "file"
        name = f"{label}_{stem}.test.{self._extension(workspace, root, source)}"
        return f"{root}/tests/unit/{name}" if root else f"tests/unit/{name}"

    def acceptance_test(self, workspace: Path, root: str, name: str) -> str:
        return f"{name}.test.{self._extension(workspace, root)}"

    def needs_unit_test(self, path: str) -> bool:
        """Configuration, types, and the file that only puts a page together have nothing to test."""
        if not path.endswith(tuple(self.profile.extensions)) or _CONFIG_FILE.search(path) or path.endswith(".d.ts"):
            return False
        return not re.search(r"(?:^|/)(?:(?:main|index)\.[jt]sx|types?\.ts)$", path)

    def guide(self, workspace: Path, part: str) -> str:
        text = self.profile.guide[part].strip()
        packages = _packages(workspace)
        if packages and "" not in packages:
            folder = packages[0]
            text += (
                f"\n- The {self.profile.title} of this project is in {folder}/, with its own package.json. Its files "
                f"are {folder}/index.html and those in {folder}/{self.profile.source_folder}, for example "
                f"{folder}/{self.profile.source_folder}api.js. Its tests are in {folder}/tests/."
            )
        if part == "design" or not packages:
            return text
        runners = {self._runner(workspace / p) for p in packages}
        if "jest" in runners:
            text += (
                "\n- This project uses Jest instead of node:test: test and expect exist in test files without import."
            )
        if not self._typed and not any(_manifest(workspace / p).get("type") == "module" for p in packages):
            if "vitest" not in runners:
                text += "\n- This project uses CommonJS, not ES modules: require() and module.exports, also in tests."
        return text

    def syntax_problem(self, path: str, content: str) -> str | None:
        if not re.search(r"\.[cm]?[jt]s$", path):
            return None  # files with markup are checked by the build
        try:
            done = subprocess.run(
                [str(_node()), "--no-warnings", "--experimental-vm-modules", str(_SYNTAX)],
                input=json.dumps({path: content}),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
                cwd=_SYNTAX.parent,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            found = json.loads(done.stdout).get(path)
        except (OSError, ValueError, subprocess.SubprocessError):
            return None  # the build check reports it
        return f"a syntax error:\n{found}" if found else None

    def inspect_tests(
        self, workspace: Path, directory: str, criteria: set[int], programs: Sequence[str], file: str | None
    ) -> AcceptanceReport:
        return node_source.inspect_tests(workspace, directory, criteria, programs, _TEST_FILE, file)

    def careless_edits(self, path: str, before: str | None, after: str) -> list[str]:
        return node_source.careless_edits(before, after)

    def unused_offers(self, sources: dict[str, str], programs: Mapping[str, str]) -> list[str]:
        return node_source.unused_offers(sources, set(programs.values())) if programs else []

    def scan(self, workspace: Path, files: list[str]) -> list[StaticFinding]:
        chosen = [f for f in files if f.endswith(tuple(self.profile.extensions)) and (workspace / f).is_file()]
        return [x for f in chosen for x in node_source.scan(f, (workspace / f).read_text("utf-8", errors="replace"))]
