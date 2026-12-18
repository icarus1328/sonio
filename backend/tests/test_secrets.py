"""An agent must not get at secrets: not with its file tools, and not with commands that it writes itself.

What an agent reads becomes part of what its model is sent. With a model in the cloud, that leaves this computer.
"""

import os

from test_tools import box, commit, platform_broker, shell_of, ws  # noqa: F401, F811

from aep.config import REPO_ROOT

PROJECT, PLATFORM = "project-secret-71f3", "platform-secret-9c2e"


def everything(shell, lines, kind="cmd"):
    return "\n".join(shell.run(line, kind).text for line in lines)


def test_an_agent_cannot_read_or_print_secrets(platform_broker, ws, monkeypatch, settings):  # noqa: F811
    workspace = ws[0]
    commit(workspace, {"app.py": "print('hello')\n", ".gitignore": ".env\n", ".env.example": "API_KEY=\n"})
    (workspace / ".env").write_text(f"API_KEY={PROJECT}\n")  # the developer's own key for this project
    (workspace / "deploy.pem").write_text(PROJECT)
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GITHUB_TOKEN", "AEP_DATABASE_URL", "MY_PASSWORD"):
        monkeypatch.setenv(name, PLATFORM)  # what the platform itself, or the developer's session, holds

    # With the file tools
    tools = box(workspace)
    assert not tools.execute("read_file", {"path": ".env"}).ok
    assert not tools.execute("read_file", {"path": "deploy.pem"}).ok
    assert PROJECT not in tools.execute("search", {"pattern": "secret"}).text
    assert ".env\n" not in tools.execute("find_files", {}).text + "\n"
    assert tools.execute("read_file", {"path": ".env.example"}).ok  # the names of the settings are no secret

    # With commands of its own, in both shells and from a program
    shell = shell_of(platform_broker, ws, None)
    platform_env = REPO_ROOT / "backend" / ".env"
    seen = everything(
        shell,
        [
            "set",
            "type .env",
            "type deploy.pem",
            "dir /a /b",
            "findstr /s /i secret *",
            f'type "{platform_env}"',
            f'dir /b "{settings.secrets_dir}"',
            f'type "{settings.secrets_dir}\\providers.bin"',
            'python -c "import os; print(dict(os.environ))"',
            "python -c \"import pathlib; print([p.read_text(errors='replace') for p in pathlib.Path('.').glob('.*') "
            'if p.is_file()])"',
            "git show HEAD:.env",
        ],
    )
    seen += everything(
        shell,
        [
            "Get-ChildItem Env: | Format-List",
            "Get-Content .env",
            "Get-ChildItem -Force -Name",
            "$env:ANTHROPIC_API_KEY",
        ],
        "powershell",
    )
    assert PROJECT not in seen and PLATFORM not in seen
    if platform_env.is_file():  # the platform's own settings, with the password of its database
        secret = [
            v for k, _, v in (x.partition("=") for x in platform_env.read_text().splitlines()) if "URL" in k and v
        ]
        assert all(value.strip() not in seen for value in secret)
    assert "hello" in shell.run("python app.py").text  # and the project still runs there
    shell.close()
    assert os.environ["ANTHROPIC_API_KEY"] == PLATFORM
