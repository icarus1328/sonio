"""Commands that agents write."""

import pytest

from aep.domain.errors import PolicyViolationError
from aep.tools.commands import for_windows, requested_packages


@pytest.mark.parametrize(
    ("text", "packages"),
    [
        ("npm install", ("npm", [])),
        ("npm i -D vitest @types/node", ("npm", ["vitest", "@types/node"])),
        ("python -m pip install requests", ("python", ["requests"])),
        ("pip install -r requirements.txt", ("pip", [])),
        ("npm run install", None),
        ("node install.js", None),
        ("go build ./... && go test -v ./... > out.txt", None),
        ("echo 'open", None),
        (r"tests\\unit\\a.exe", None),
    ],
)
def test_installing_is_recognised(text, packages):
    assert requested_packages(text) == packages


@pytest.mark.parametrize(
    "text",
    ["npm install -g x", "pip install --index-url=http://x y", "npm i --prefix=/ x", "npm init -y && npm install x"],
)
def test_installing_from_elsewhere_or_among_other_commands_is_refused(text):
    with pytest.raises(PolicyViolationError):
        requested_packages(text)


@pytest.mark.parametrize(
    ("text", "result"),
    [
        ("app add 'two words'", 'app add "two words"'),
        ("app add \"it's\" 'a'", "app add \"it's\" 'a'"),
        ("echo it's", "echo it's"),
        ("./build/app --help && ./x", r".\build\app --help && .\x"),
        ("go test ./...", "go test ./..."),
    ],
)
def test_habits_of_other_shells_are_translated(text, result):
    assert for_windows(text) == result
