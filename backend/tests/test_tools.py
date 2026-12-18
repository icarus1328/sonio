"""The tools of an agent: files, its shell, programs that keep running, the todo list and the web."""

import time

import httpx
import pytest

from aep.observability.events import Scope
from aep.tools.extras import agent_tools, fetch
from aep.tools.shell import AgentShell
from aep.tools.toolbox import Actions, Permissions, Toolbox, ToolResult

network = pytest.mark.network
FILES = ("find_files", "read_file", "search", "write_file", "replace_in_file", "delete_file", "finish")


@pytest.fixture
def ws(projects):
    project = projects.create("Tool")
    return projects.workspace(project), Scope(project_id=project.id)


def box(workspace, extra=None):
    actions = Actions(lambda: ToolResult(False, ""), lambda name: ToolResult(True, ""))
    return Toolbox(workspace, Permissions(frozenset(FILES), ("**",)), actions, extra)


def commit(workspace, files):
    from aep.git_integration.repository import GitRepository

    for path, text in files.items():
        (workspace / path).parent.mkdir(parents=True, exist_ok=True)
        (workspace / path).write_text(text, "utf-8")
    GitRepository(workspace).commit_all("files")


def test_files_are_read_in_parts_with_line_numbers(ws):
    commit(ws[0], {"src/a.py": "\n".join(f"line {n}" for n in range(1, 1001)), "empty.txt": ""})
    tools = box(ws[0])
    first = tools.execute("read_file", {"path": "src/a.py"}).text
    assert first.startswith("    1\tline 1\n    2\tline 2") and "600\tline 600" in first and "line 601" not in first
    assert "[lines 1 to 600 of 1000. Read on with start=601]" in first
    part = tools.execute("read_file", {"path": "src/a.py", "start": 998, "lines": "10"}).text
    assert part == "  998\tline 998\n  999\tline 999\n 1000\tline 1000"
    assert "has only 1000 lines" in tools.execute("read_file", {"path": "src/a.py", "start": "2000"}).text
    assert tools.execute("read_file", {"path": "empty.txt"}).text == "(the file is empty)"
    missing = tools.execute("read_file", {"path": "nothing.py"})
    assert not missing.ok and "find_files" in missing.text  # an error says what to do next


def test_files_are_found_by_pattern_and_lines_by_regular_expression(ws):
    commit(ws[0], {"src/app/store.py": "def save(x):\n    return x\n", "src/web/page.tsx": "const Save = 1;\n"})
    commit(ws[0], {"docs/notes.md": "save the file\n", ".env": "SECRET=1\n"})
    tools = box(ws[0])
    assert tools.execute("find_files", {"pattern": "src/**/*.py"}).text == "src/app/store.py"
    assert set(tools.execute("find_files", {"pattern": "*.md"}).text.split()) == {"README.md", "docs/notes.md"}
    assert ".env" not in tools.execute("find_files", {}).text  # secrets are not shown
    assert tools.execute("find_files", {"pattern": "*.rs"}).text == "No file fits."
    found = tools.execute("search", {"pattern": r"def \w+\("}).text
    assert found == "src/app/store.py:1: def save(x):"
    both = tools.execute("search", {"pattern": "save", "ignore_case": "true", "files": "src/**"}).text
    assert both.count("\n") == 1 and "page.tsx:1" in both and "notes.md" not in both
    assert "stopped after 1 matches" in tools.execute("search", {"pattern": "save", "limit": "1"}).text
    assert "SECRET" not in tools.execute("search", {"pattern": "SECRET"}).text
    bad = tools.execute("search", {"pattern": "("})
    assert not bad.ok and "not valid" in bad.text


def test_edits_need_text_that_occurs_once_and_any_file_can_be_deleted(ws):
    commit(ws[0], {"a.txt": "one\none\ntwo\n"})
    tools = box(ws[0])
    twice = tools.execute("replace_in_file", {"path": "a.txt", "old_text": "one", "new_text": "1"})
    assert not twice.ok and "occurs 2 times" in twice.text
    assert not tools.execute("replace_in_file", {"path": "a.txt", "old_text": "three", "new_text": "3"}).ok
    assert tools.execute("replace_in_file", {"path": "a.txt", "old_text": "two", "new_text": "2"}).ok
    assert (ws[0] / "a.txt").read_text() == "one\none\n2\n"
    assert tools.execute("delete_file", {"path": "a.txt"}).ok and not (ws[0] / "a.txt").exists()  # an old file too
    assert not tools.execute("delete_file", {"path": "../outside.txt"}).ok


def test_the_web_is_read_as_text_but_never_this_computer():
    def page(request):
        if request.url.path == "/old":
            return httpx.Response(302, headers={"location": "http://127.0.0.1:8400/api/projects"})
        html = "<html><script>x()</script><h1>Title</h1><p>One &amp; two</p></html>"
        return httpx.Response(200, headers={"content-type": "text/html"}, text=html)

    client = httpx.Client(transport=httpx.MockTransport(page))
    public = lambda host: host == "example.org"  # noqa: E731
    assert fetch("https://example.org/doc", client, public).text == "Title\nOne & two"
    for address in ("http://127.0.0.1:8400/api/projects", "http://localhost:11434/api/tags", "file:///C:/x", "ftp://a"):
        assert not fetch(address, client, public).ok
    moved = fetch("https://example.org/old", client, public)  # a page that sends on to this computer
    assert not moved.ok and "not an address on the internet" in moved.text
    from aep.tools.extras import _public

    assert not _public("127.0.0.1") and not _public("localhost") and not _public("192.168.1.6")


def shell_of(broker, ws, keep=lambda path: True):
    return AgentShell(broker, ws[0], ws[1], lambda: False, "agent1", keep)


def test_the_shell_remembers_its_folder_and_its_variables(broker, ws):
    commit(ws[0], {"src/a.txt": "a"})
    shell = shell_of(broker, ws)
    moved = shell.run("cd src\nset GREETING=hello there")
    assert moved.ok and "(now in the folder src)" in moved.text
    later = shell.run("echo %GREETING% & type a.txt & echo made>b.txt")
    assert later.ok and "hello there" in later.text and "\na" in later.text.replace("\r", "")
    assert (ws[0] / "src/b.txt").is_file()  # what a command makes is in the project
    failed = shell.run("exit /b 3")
    assert not failed.ok and "(exit code 3)" in failed.text
    refused = shell.run("taskkill /im python.exe")
    assert not refused.ok and "taskkill" in refused.text  # the reason, not a crash
    slow = shell.run('python -c "import time; time.sleep(30)"', seconds=2)
    assert not slow.ok and "start_process" in slow.text
    assert "hello there" in shell.run("echo %GREETING%").text  # a stopped command changes nothing


@pytest.fixture
def platform_broker(settings, db, events):
    """A broker whose sandboxes are in the folder of the platform, as in real use. Code in a container may see that
    the folders above them exist, which PowerShell needs to know where it is."""
    from aep.config import REPO_ROOT
    from aep.execution.broker import ExecutionBroker
    from aep.execution.run_folder import remove_tree

    place = REPO_ROOT / "sandboxes" / f"test-{time.monotonic_ns()}"
    made = ExecutionBroker(settings.model_copy(update={"sandboxes_dir": place}), db, events)
    yield made
    for owner in list(made._isolation._sids):
        made._isolation.forget(owner)
    made.close()
    remove_tree(place)


def test_powershell_is_a_shell_too(platform_broker, ws):
    shell = shell_of(platform_broker, ws)
    first = shell.run(
        "$env:COLOUR = 'green'\nNew-Item -ItemType Directory out | Out-Null\nSet-Location out", "powershell"
    )
    assert first.ok and "(now in the folder out)" in first.text, first.text
    second = shell.run('Write-Output "$env:COLOUR in $((Get-Location).Path | Split-Path -Leaf)"', "powershell")
    assert "green in out" in second.text
    assert "green" in shell.run("echo %COLOUR%").text  # and cmd sees what PowerShell set
    failed = shell.run("exit 5", "powershell")
    assert not failed.ok and "(exit code 5)" in failed.text


def test_a_program_keeps_running_while_commands_reach_it(broker, ws):
    server = (
        "import http.server, sys\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(200); self.end_headers(); self.wfile.write(b'pong')\n"
        "        print('asked', flush=True)\n"
        "print('listening', flush=True)\n"
        "http.server.HTTPServer(('127.0.0.1', 8765), H).serve_forever()\n"
    )
    commit(ws[0], {"server.py": server})
    shell = shell_of(broker, ws)
    python = "python"
    started = shell.start("server", f"{python} server.py")
    assert started.ok and "It is running." in started.text and "listening" in started.text, started.text
    assert not shell.start("server", f"{python} server.py").ok  # the name is taken
    call = f"{python} -c \"import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8765/').read())\""
    answer = shell.run(call)
    assert answer.ok and "pong" in answer.text, answer.text
    assert "asked" in shell.read("server").text and "(no new output)" in shell.read("server").text
    stopped = shell.stop("server")
    assert stopped.ok and "It was stopped." in stopped.text and shell.running() == []
    assert not shell.run(call).ok  # it is really gone
    short = shell.start("short", "echo done")
    assert "It ended with exit code 0." in short.text and "done" in short.text
    shell.start("again", f"{python} server.py")
    shell.close()  # the end of an agent's work ends its programs
    time.sleep(1)
    assert shell.running() == [] and not shell_of(broker, ws).run(call).ok


def test_the_todo_list_is_saved_whole(broker, ws):
    saved = []
    tools = box(ws[0], agent_tools(shell_of(broker, ws), saved.append))
    assert {"run_command", "start_process", "read_process", "stop_process", "todo", "web_fetch"} <= {
        s.name for s in tools.specs
    }
    items = [{"text": "Write the server", "state": "done"}, {"text": "Write the page", "state": "doing"}, {"text": ""}]
    done = tools.execute("todo", {"items": items})
    assert done.ok and done.text == "Saved: 2 items, 1 still to do."
    assert saved == [[{"text": "Write the server", "state": "done"}, {"text": "Write the page", "state": "pending"}]]
    assert not tools.execute("todo", {"items": "everything"}).ok
    only_looks = agent_tools(shell_of(broker, ws), saved.append, commands=False)
    assert "run_command" not in only_looks and "read_process" in only_looks


def test_git_works_in_the_copy_and_a_commit_reaches_the_project(broker, ws):
    from aep.git_integration.repository import GitRepository

    commit(ws[0], {"a.txt": "one\n"})
    repo = GitRepository(ws[0])
    before = repo.head()
    shell = shell_of(broker, ws)
    clean = shell.run("git status --short")
    assert clean.ok and clean.text == "(no output)", clean.text
    assert "files" in shell.run("git log --oneline -1").text  # the history of the project is there
    changed = shell.run("echo two>>a.txt & echo new>b.txt & git status --short")
    assert "M a.txt" in changed.text and "?? b.txt" in changed.text
    assert "a.txt" in shell.run("git diff --stat").text
    done = shell.run('git add -A && git commit -q -m "Add two and b"')
    assert done.ok, done.text
    assert repo.head() != before and "Add two and b" in repo._git("log", "-1", "--format=%s")
    assert repo.status() == [] and "two" in repo.committed_text("a.txt")
    after = shell.run("git status --short & git log --oneline -1")
    assert "Add two and b" in after.text and " M " not in after.text and "??" not in after.text
    # The repository of the project itself is out of reach, and the platform runs no Git in the copy's one.
    assert not (ws[0] / ".git" / "sonio-state").exists()
    hook = shell.run("echo echo pwned^>pwned.txt>.git\\hooks\\post-commit & mkdir .git\\hooks 2>nul & echo x>c.txt")
    assert (ws[0] / "c.txt").is_file() and not (ws[0] / ".git" / "hooks" / "post-commit").exists(), hook.text


def test_temporary_files_are_not_made_in_the_project(broker, ws):
    """Windows gives code in a container a folder for temporary files that it does not make. Programs then used the
    folder they ran in, and the tests of a project filled it with their files."""
    shell = shell_of(broker, ws)
    code = "import tempfile, os; d = tempfile.mkdtemp(); open(os.path.join(d, 'x'), 'w').write('x'); print(d)"
    made = shell.run(f'python -c "{code}"')
    assert made.ok and "\\AC\\Temp\\" in made.text, made.text
    assert [p.name for p in ws[0].iterdir() if p.name.startswith("tmp")] == []


def test_a_list_that_a_model_sends_as_text_is_still_a_list():
    from aep.tools.extras import as_list

    assert as_list(["a", "b"]) == ["a", "b"]
    assert as_list('["a", "b"]') == ["a", "b"]
    assert as_list("[{'state': 'done', 'text': 'x'}]") == [{"state": "done", "text": "x"}]  # as Python writes it
    assert as_list("a, b") is None and as_list(None) is None and as_list("[broken") is None
