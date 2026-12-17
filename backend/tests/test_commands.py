"""Commands that agents write."""

import pytest

from aep.domain.errors import PolicyViolationError
from aep.tools.commands import parse_command, requested_packages


@pytest.mark.parametrize(
    ("text", "argv"),
    [
        ("npm test", ["npm", "test"]),
        ("$ python -m app.cli add 'two words'", ["python", "-m", "app.cli", "add", "two words"]),
        ('node -e "console.log(1); console.log(2)"', ["node", "-e", "console.log(1); console.log(2)"]),
        (r"pytest tests\unit\test_a.py", ["pytest", r"tests\unit\test_a.py"]),
        ("npx --yes vitest run", ["vitest", "run"]),
        ("npm exec tsc", ["tsc"]),
    ],
)
def test_commands_become_arguments(text, argv):
    assert parse_command(text) == argv


@pytest.mark.parametrize(
    "text",
    ["", "a && b", "a; b", "a | b", "a > file", "a\nb", "cd src", "echo 'open", "python x.py&whoami"],
)
def test_what_needs_a_shell_is_refused(text):
    with pytest.raises(PolicyViolationError):
        parse_command(text)


@pytest.mark.parametrize(
    ("text", "packages"),
    [
        ("npm install", []),
        ("npm i -D vitest @types/node", ["vitest", "@types/node"]),
        ("python -m pip install requests", ["requests"]),
        ("pip install -r requirements.txt", []),
        ("npm run install", None),
        ("node install.js", None),
    ],
)
def test_installing_is_recognised(text, packages):
    assert requested_packages(parse_command(text)) == packages


@pytest.mark.parametrize("text", ["npm install -g x", "pip install --index-url=http://x y", "npm i --prefix=/ x"])
def test_options_that_change_where_packages_come_from_are_refused(text):
    with pytest.raises(PolicyViolationError):
        requested_packages(parse_command(text))
