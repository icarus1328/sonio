"""JavaScript and TypeScript, without network and without running project code. Real runs are in test_workflow.py."""

import json

import pytest

from aep.domain.errors import AepError, InvalidInputError, PolicyViolationError
from aep.execution.policy import CommandPolicy, Program
from aep.testing.junit import parse_jest, parse_node_junit
from aep.testing.node_source import careless_edits, scan, unused_offers
from aep.testing.toolchains import TOOLCHAINS, Stack, detect_stack, languages_for

JS = TOOLCHAINS["javascript"]


def write(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, "utf-8")


@pytest.mark.parametrize(
    ("request_text", "expected"),
    [
        ("A todo tool for the command line", ("python", False)),
        ("A React app with a FastAPI backend", ("python+javascript", True)),
        ("A React page in TypeScript", ("typescript", True)),
        ("A website for my bakery", ("javascript", False)),
        ("Write it in Rust", ("any", False)),
    ],
)
def test_the_request_decides_the_language(request_text, expected):
    assert languages_for(request_text) == expected


def test_languages_of_existing_code_are_found(tmp_path):
    write(tmp_path / "a", {"app.py": "", "static/page.js": ""})  # scripts of its web pages
    write(tmp_path / "b", {"package.json": "{}", "tsconfig.json": "{}", "src/a.ts": ""})
    write(tmp_path / "c", {"api/app.py": "", "web/package.json": "{}", "web/a.js": ""})
    write(tmp_path / "d", {"main.rs": ""})
    found = [detect_stack(tmp_path / n) for n in "abcd"]
    assert [s and s.name for s in found] == ["python", "typescript", "python+javascript", None]
    assert Stack("python+javascript").main(["web/a.js", "web/b.js", "api/app.py"]).profile.name == "javascript"


def test_an_application_gets_folders_for_its_server_its_pages_and_its_tables(tmp_path):
    new, old = tmp_path / "new", tmp_path / "old"
    new.mkdir()
    write(old, {"pyproject.toml": "", "package.json": "{}"})  # a project that began with everything at the top
    stack = Stack("python+javascript")
    assert stack.separate(new) == {"python": "backend", "javascript": "frontend"}
    assert stack.separate(old) == Stack("python").separate(new) == Stack("javascript").separate(new) == {}
    write(tmp_path / "other", {"api/app.py": "", "web/package.json": "{}"})
    assert stack.separate(tmp_path / "other") == {}
    stack.scaffold(new, "Wells")
    stack.scaffold(new, "Wells")  # a later piece of work in the same project changes nothing
    assert (new / "backend" / "pyproject.toml").is_file() and (new / "frontend" / "package.json").is_file()
    assert not (new / "pyproject.toml").exists() and not (new / "package.json").exists()
    assert detect_stack(new).name == "python+javascript" and stack.separate(new)
    assert TOOLCHAINS["python"].parts(new) == ["backend"] and JS.parts(new) == ["frontend"]
    assert stack.import_paths(new) == ["backend"]
    assert "backend/app/store.py" in stack.guide(new, "design") and "frontend/index.html" in stack.guide(new, "design")
    TOOLCHAINS["python"].declare(new, ["fastapi"])
    assert 'dependencies = ["fastapi"]' in (new / "backend" / "pyproject.toml").read_text("utf-8")
    assert JS.unit_test(new, "frontend/src/wells.js", "1") == "frontend/tests/unit/1_wells.test.js"


GOOD = 'import { add } from "../src/calc.js";\n'


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (GOOD + 'test("AC 1: adds", () => { assert.equal(add(1, 1), 2); });', None),
        (GOOD + 'function same(a) { assert.ok(a); }\ntest("AC 1: adds", () => { same(add(1, 1)); });', None),
        (GOOD + 'test("AC 1: adds", () => { add(1, 1); });', "asserts nothing"),
        (GOOD + 'test("AC 1: adds", () => { add(1, 1); /* assert.ok(1) */ });', "asserts nothing"),
        (GOOD + 'test.skip("AC 1: adds", () => { assert.ok(add(1, 1)); });', "is skipped"),
        (GOOD + 'test("adds", () => { assert.ok(add(1, 1)); });', "not named after"),
        ('test("AC 1: adds", () => { assert.ok(1); });', "neither imports"),
    ],
)
def test_tests_that_prove_nothing_are_refused(tmp_path, text, problem):
    write(tmp_path, {"t/a.test.js": text, "src/calc.js": "export const add = (a, b) => a + b;"})
    report = JS.inspect_tests(tmp_path, "t", {1}, [], None)
    assert (report.covered == {1}) is (problem is None)
    assert problem is None or problem in " ".join(report.problems)


@pytest.mark.parametrize(
    ("path", "fine"),
    [
        ('"src/cli.js"', True),
        ('"../../src/cli.js"', False),
        ('new URL("../src/cli.js", import.meta.url)', True),
    ],
)
def test_a_test_that_starts_a_path_from_its_own_folder_is_told(tmp_path, path, fine):
    text = f'import {{ x }} from "../src/x.js";\nconst cli = {path};\n'
    text += 'test("AC 1: runs", () => { assert.equal(spawnSync(process.execPath, [cli]).status, 0); });'
    write(tmp_path, {"t/a.test.js": text})
    problems = JS.inspect_tests(tmp_path, "t", {1}, ["node src/cli.js"], None).problems
    assert problems == [] if fine else "Write src/cli.js instead" in problems[0]


def test_careless_changes_and_forgotten_exports_are_named():
    before = "export function add() {}\nexport const VERSION = 1;\n"
    assert "VERSION was removed" in careless_edits(before, "export function add() {}\n")[0]
    assert careless_edits(before, before) == [] and careless_edits(None, "") == []
    files = {"src/a.js": "export function used() {}\nexport function lost() {}", "src/b.js": "used(); // lost"}
    assert unused_offers(files, {"src/b.js"}) == ["src/a.js offers lost"]


def test_the_scan_finds_dangerous_calls():
    text = 'eval(x);\nconst t = "eval(x)"; // eval(x)\nspawn("a", [], { shell: true });\ndb.prepare("SELECT 1");\n'
    assert [(f.line, f.severity) for f in scan("a.js", text)] == [(1, "high"), (3, "high")]


def test_reports_are_read(tmp_path):
    file = str(tmp_path / "t" / "a.test.js").replace("\\", "/")
    test = {
        "ancestorTitles": ["group"],
        "title": "AC 2: x",
        "status": "failed",
        "failureMessages": ["no"],
        "duration": 5,
    }
    broken = {"name": file, "status": "failed", "assertionResults": [], "message": "SyntaxError"}
    raw = json.dumps({"testResults": [{"name": file, "status": "failed", "assertionResults": [test]}, broken]})
    cases = parse_jest(raw.encode(), tmp_path) or []
    assert [c.name for c in cases] == ["t/a.test.js::group > AC 2: x", "t/a.test.js::the file itself"]
    assert {c.outcome for c in cases} == {"failed"} and cases[0].message == "no"
    for unusable in (None, b"", b"{", b"<html/>"):
        assert parse_jest(unusable, tmp_path) is None and parse_node_junit(unusable, tmp_path, "") is None


@pytest.mark.parametrize(
    "package", ["git+https://x/y", "../local", "x@file:../y", "--prefix=/", "a b", "http://x/y.tgz"]
)
def test_only_names_from_the_registry_can_be_installed(tmp_path, package):
    write(tmp_path, {"package.json": "{}"})
    with pytest.raises(InvalidInputError):
        JS.install(tmp_path, [package], lambda *a, **k: pytest.fail("npm was started"))


def test_npm_gets_nothing_that_could_run_or_redirect_it(tmp_path):
    scripts = {"preinstall": "evil", "test": "node --test"}
    manifest = {"scripts": scripts, "dependencies": {"express": "^5.0.0"}, "config": {"registry": "http://evil"}}
    write(tmp_path, {"package.json": json.dumps(manifest), ".npmrc": "registry=http://evil", "src/a.js": ""})
    calls = []

    def installer(program, args, files, result, collect=()):
        calls.append((list(args), dict(files)))
        return {}

    JS.install(tmp_path, [], installer)
    args, files = calls[0]
    text = b"".join(files.values()).decode()
    assert "--ignore-scripts" in args and any("registry.npmjs.org" in a for a in args)
    assert ".npmrc" not in files and "evil" not in text and "express" in text
    write(tmp_path, {"package.json": json.dumps({"dependencies": {"x": "git+https://evil/x"}})})
    with pytest.raises(AepError, match="Only packages from npmjs"):
        JS.install(tmp_path, [], installer)


@pytest.mark.parametrize(
    ("argv", "allowed"),
    [
        (["node", "src/a.js", "--port=0"], True),
        (["node", "--test"], True),
        (["npm", "run", "build"], True),
        (["npm", "install", "x"], False),
        (["npm", "publish"], False),
        (["node", "-e", "1"], False),
        (["node", "--import=./x.js", "src/a.js"], False),
        (["node", "../a.js"], False),
        (["node", "C:/a.js"], False),
        (["powershell", "-c", "dir"], False),
    ],
)
def test_the_policy_for_node(tmp_path, argv, allowed):
    write(tmp_path, {"src/a.js": ""})
    program = Program(tmp_path / "node.exe")
    npm = Program(tmp_path / "node.exe", ("npm-cli.js",), tuple(JS.profile.programs["npm"]["subcommands"]))
    policy = CommandPolicy(tmp_path, {"node": program, "npm": npm})
    if allowed:
        assert policy.check(argv).executable == program.path
    else:
        with pytest.raises(PolicyViolationError):
            policy.check(argv)
