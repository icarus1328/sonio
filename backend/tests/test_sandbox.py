"""Commands that agents write themselves, under real Windows isolation."""

import _winapi
import shutil

import pytest

from aep.domain.errors import PolicyViolationError
from aep.execution.policy import check_line
from aep.observability.events import Scope


@pytest.fixture
def ws(projects):
    project = projects.create("Tool")
    return projects.workspace(project), Scope(project_id=project.id)


def test_what_a_command_makes_is_kept_and_ignored_files_stay_in_the_sandbox(broker, ws):
    workspace, scope = ws
    (workspace / ".gitignore").write_text("build/\n")

    def run(line, keep=lambda p: True, **more):
        return broker.shell(workspace, line, scope, "command", lasting=True, keep=keep, **more)

    done = run('mkdir src build && echo "a b">src\\a.txt && echo x>build\\out.txt && echo y>"%HOME%\\cache.txt"')
    assert done.ok, done.output()
    assert done.kept == ("src/a.txt",) and (workspace / "src/a.txt").read_text().strip() == '"a b"'
    assert not (workspace / "build").exists()
    assert "x" in run("type build\\out.txt").output()  # still there for the next command
    # Without permission nothing is kept, and nothing of it is left for the next command.
    assert run("echo z>stray.txt && echo changed>README.md", keep=None).ok
    assert not (workspace / "stray.txt").exists() and "changed" not in (workspace / "README.md").read_text()
    assert not run("type stray.txt").ok and "changed" not in run("type README.md").output()
    # A check in a new copy has the downloads, but not what earlier commands built.
    assert not run("type build\\out.txt", fresh=True).ok
    assert run('type "%HOME%\\cache.txt"', fresh=True).ok


def test_a_generated_gitignore_counts_at_once(broker, ws):
    line = "mkdir target && echo target/>.gitignore && echo x>target\\big.bin && echo m>main.rs"
    done = broker.shell(ws[0], line, ws[1], "command", lasting=True, keep=lambda p: True)
    assert sorted(done.kept) == [".gitignore", "main.rs"]


def test_a_gitignore_with_windows_line_endings_does_not_hide_new_folders(broker, ws):
    """As `dotnet new gitignore` writes it. Everything that agents made in new folders was lost."""
    (ws[0] / ".gitignore").write_bytes(b"[Bb]in/\r\n*.log\r\n\r\n# end\r\n\r\n*.swp\r\n")
    line = "mkdir App App\\bin && echo c>App\\a.cs && echo b>App\\bin\\a.dll && echo l>App\\a.log"
    done = broker.shell(ws[0], line, ws[1], "command", lasting=True, keep=lambda p: True)
    assert done.kept == ("App/a.cs",)


def test_links_in_the_sandbox_lead_nowhere(broker, ws, tmp_path):
    workspace, scope = ws
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "private.txt").write_text("mine")
    (workspace / "src").mkdir()
    (workspace / "src/a.txt").write_text("a")
    broker.shell(workspace, "ver", scope, "command", lasting=True)
    files = broker.sandbox(workspace).files
    (files / "src/a.txt").unlink()
    (files / "src").rmdir()
    _winapi.CreateJunction(str(outside), str(files / "src"))
    _winapi.CreateJunction(str(outside), str(files / "new"))
    assert broker.sandbox(workspace).bring_back(workspace, lambda p: True) == []
    done = broker.shell(workspace, "type src\\a.txt", scope, "command", lasting=True, keep=lambda p: True)
    assert done.ok and done.kept == ()
    assert [f.name for f in outside.iterdir()] == ["private.txt"]


def test_it_cannot_write_to_the_project_or_elsewhere(broker, ws, tmp_path):
    workspace, scope = ws
    for target in (workspace / "README.md", tmp_path / "x.txt"):
        assert not broker.shell(workspace, f'echo hacked>"{target}"', scope, "command", lasting=True).ok
    assert "hacked" not in (workspace / "README.md").read_text() and not (tmp_path / "x.txt").exists()


@pytest.mark.skipif(not shutil.which("dotnet"), reason="needs the .NET SDK")
def test_a_tool_that_asks_windows_for_the_profile_uses_the_sandbox(broker, ws):
    done = broker.shell(ws[0], "dotnet new gitignore", ws[1], "command", lasting=True, keep=lambda p: True)
    assert done.ok and done.kept == (".gitignore",), done.output()


def test_quotation_marks_and_exit_codes_arrive(broker, ws):
    done = broker.shell(ws[0], 'echo "one  two" && cmd /c exit 7', ws[1], "command")
    assert (done.exit_code, done.output().strip()) == (7, '"one  two"')


@pytest.mark.parametrize("line", ["go build ./...", "cargo add serde && cargo test", "git init", "npm run deploy"])
def test_building_is_free(line):
    check_line(line)


@pytest.mark.parametrize(
    "line",
    ["", "gh repo create", "dir && winget install Go.Go", "git push origin main", "cargo publish", "a\nb",
     r'"C:\Windows\System32\shutdown.exe" /s', "npm login"],
)  # fmt: skip
def test_the_computer_and_accounts_are_off_limits(line):
    with pytest.raises(PolicyViolationError):
        check_line(line)
