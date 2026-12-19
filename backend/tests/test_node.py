"""What Sonio still knows about Python and JavaScript projects of earlier versions: where their parts are."""

import pytest

from aep.domain.errors import PolicyViolationError
from aep.execution.policy import CommandPolicy, Program
from aep.testing.toolchains import TOOLCHAINS, Stack, detect_stack

JS = TOOLCHAINS["javascript"]


def write(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, "utf-8")


def test_languages_of_existing_code_are_found(tmp_path):
    write(tmp_path / "a", {"app.py": "", "static/page.js": ""})  # scripts of its web pages
    write(tmp_path / "b", {"package.json": "{}", "tsconfig.json": "{}", "src/a.ts": ""})
    write(tmp_path / "c", {"api/app.py": "", "web/package.json": "{}", "web/a.js": ""})
    write(tmp_path / "d", {"main.rs": ""})
    found = [detect_stack(tmp_path / n) for n in "abcd"]
    assert [s and s.name for s in found] == ["python", "typescript", "python+javascript", None]


def test_an_application_gets_folders_for_its_server_its_pages_and_its_tables(tmp_path):
    new, old = tmp_path / "new", tmp_path / "old"
    new.mkdir()
    write(old, {"pyproject.toml": "", "package.json": "{}"})  # a project that began with everything at the top
    stack = Stack("python+javascript")
    assert stack.separate(new) == {"python": "backend", "javascript": "frontend"}
    assert stack.separate(old) == Stack("python").separate(new) == Stack("javascript").separate(new) == {}
    write(tmp_path / "other", {"api/app.py": "", "web/package.json": "{}"})
    assert stack.separate(tmp_path / "other") == {}
    write(new, {"backend/pyproject.toml": "", "frontend/package.json": "{}"})
    assert detect_stack(new).name == "python+javascript" and stack.separate(new)
    assert TOOLCHAINS["python"].parts(new) == ["backend"] and JS.parts(new) == ["frontend"]
    assert stack.import_paths(new) == ["backend"]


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
    npm = Program(tmp_path / "node.exe", ("npm-cli.js",), tuple(JS.profile.programs["npm"]))
    policy = CommandPolicy(tmp_path, {"node": program, "npm": npm})
    if allowed:
        assert policy.check(argv).executable == program.path
    else:
        with pytest.raises(PolicyViolationError):
            policy.check(argv)
