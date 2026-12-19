"""The tools of an agent: files, its shell, programs that keep running, the todo list and the web."""

import time
from pathlib import Path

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


def test_what_a_running_program_writes_is_not_lost_at_the_next_command(broker, ws):
    """A server keeps its data in a file of the project. Between two commands of the agent it writes there."""
    server = (
        "import http.server, json, pathlib\n"
        "data = pathlib.Path('tasks.json')\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        tasks = json.loads(data.read_text()) + [self.path]\n"
        "        data.write_text(json.dumps(tasks))\n"
        "        pathlib.Path('made.log').write_text('by the server')\n"
        "        self.send_response(200); self.end_headers(); self.wfile.write(json.dumps(tasks).encode())\n"
        "print('listening', flush=True)\n"
        "http.server.HTTPServer(('127.0.0.1', 8766), H).serve_forever()\n"
    )
    commit(ws[0], {"server.py": server, "tasks.json": "[]", "notes.txt": "old"})
    call = "python -c \"import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8766/%s').read())\""

    looking = shell_of(broker, ws, None)  # an agent that may not change the project, such as the one that checks
    assert looking.start("server", "python server.py").ok
    assert "/one" in looking.run(call % "one").text
    # Between the two commands the program wrote its file. The next command must not put the old one back.
    assert looking.run("type tasks.json").text.strip() == '["/one"]'
    assert looking.run("type made.log").text.strip() == "by the server"  # a file that it made, too
    looking.stop("server")
    assert looking.start("server", "python server.py").ok  # and the data is still there after a restart
    again = looking.run(call % "two").text
    assert "/one" in again and "/two" in again, again
    (ws[0] / "notes.txt").write_text("new")  # what changes in the project still reaches the copy
    assert looking.run("type notes.txt").text.strip() == "new"
    looking.close()
    assert (ws[0] / "tasks.json").read_text() == "[]" and not (ws[0] / "made.log").exists()  # it kept nothing

    working = shell_of(broker, ws)  # the next agent starts from the project, not from what the last one left
    assert working.run("type tasks.json").text.strip() == "[]"
    assert not working.run("type made.log").ok
    assert working.start("server", "python server.py").ok
    assert "/three" in working.run(call % "three").text
    assert working.run("type tasks.json").text.strip() == '["/three"]'
    assert (ws[0] / "tasks.json").read_text() == '["/three"]'  # an agent that writes gets the data into the project
    (ws[0] / "tasks.json").write_text("[]")  # the agent empties the file itself: its change wins
    assert working.run("type tasks.json").text.strip() == "[]"
    working.close()


def test_dir_lists_the_folder_and_commands_of_other_systems_get_a_hint(platform_broker, ws):
    commit(ws[0], {"src/a.txt": "a", "b.txt": "b"})
    shell = shell_of(platform_broker, ws)
    plain = shell.run("dir")
    assert plain.ok and "b.txt" in plain.text and "src" in plain.text, plain.text
    names = shell.run("dir /b src & echo after").text.split()
    assert names[:2] == ["a.txt", "after"]
    assert "a.txt" in shell.run("cd src && dir /b").text
    assert "src\\a.txt" in shell.run("dir /s /b *.txt").text
    missing = shell.run("dir nothing-here")
    assert not missing.ok and "File Not Found" in missing.text
    assert shell.run("mkdir dir && echo made").ok  # only the command is replaced, not the word
    unknown = shell.run("lsx -la")
    assert not unknown.ok and ("shell=bash" if shell.unix else "shell=powershell") in unknown.text
    bash = Path(r"C:\Program Files\Git\usr\bin\ls.exe")
    if bash.is_file():  # the Unix tools of Git cannot start in a container, and end without a word
        silent = shell.run(f'"{bash}"')
        assert not silent.ok and "could not start in this closed-off place" in silent.text
    assert "a.txt" in shell.run("ls", "powershell").text  # it is still in src


def test_a_unix_shell_runs_in_the_sandbox(platform_broker, ws, settings, monkeypatch):
    if not settings.busybox.is_file():
        pytest.skip("busybox is not installed: scripts/busybox.ps1")
    commit(ws[0], {"src/a.txt": "one\ntwo\n", "b.txt": "b"})
    shell = shell_of(platform_broker, ws)
    listed = shell.run("ls src; cat src/a.txt | grep -c o; echo rc=$?", "bash")
    assert listed.ok and listed.text.split() == ["a.txt", "2", "rc=0"], listed.text
    # A here-document keeps its empty lines, and the folder and the variables carry over to the other shells.
    script = "export COLOUR=green\ncd src\ncat > note.txt <<'END'\nfirst\n\nlast $HOME\nEND\nwc -l < note.txt"
    made = shell.run(script, "bash")
    assert made.ok and made.text.split()[0] == "3" and "(now in the folder src)" in made.text, made.text
    assert (ws[0] / "src/note.txt").read_text() == "first\n\nlast $HOME\n"
    assert "green" in shell.run("echo %COLOUR%").text
    assert "green in" in shell.run('echo "$COLOUR in $(pwd)" > /dev/null; echo "$COLOUR in $(pwd)"', "bash").text
    failed = shell.run("false || exit 7", "bash")
    assert not failed.ok and "(exit code 7)" in failed.text
    assert "note.txt" in shell.run("ls", "bash").text  # still in src after the command that left the shell
    assert "python" in shell.run("python --version 2>&1 | tr A-Z a-z", "bash").text  # other programs start from it
    refused = shell.run("echo a\ntaskkill /im python.exe", "bash")
    assert not refused.ok and "taskkill" in refused.text
    assert "shell=bash" in shell.run("lsx").text  # the hint names it
    started = shell.start("ticker", "while true; do echo tick; sleep 1; done", "bash")
    assert started.ok and "tick" in started.text, started.text
    assert shell.stop("ticker").ok
    tools = agent_tools(shell, lambda items: None)
    assert "bash" in tools["run_command"][0].parameters["properties"]["shell"]["enum"]
    monkeypatch.setattr(platform_broker, "unix_shell", lambda workspace: None)  # a computer without it
    assert "no Unix shell" in shell.run("ls", "bash").text
    assert "shell=powershell" in shell.run("lsx").text
    assert agent_tools(shell, lambda items: None)["run_command"][0].parameters["properties"]["shell"]["enum"] == [
        "cmd",
        "powershell",
    ]
    shell.close()


PATCH = """*** Begin Patch
*** Update File: src/sums.py
@@ def add(a, b):
-    return a - b
+    return a + b
@@
 def double(a):
-    return a
+    return a * 2
*** Add File: notes/new.txt
+first
+second
*** Delete File: old.txt
*** End Patch"""
SUMS = "def add(a, b):\n    return a - b\n\n\ndef double(a):\n    return a\n"


def test_a_patch_changes_adds_and_deletes_files_or_does_nothing(ws):
    commit(ws[0], {"src/sums.py": SUMS, "old.txt": "x\n"})
    tools = Toolbox(ws[0], Permissions(frozenset({"read_file", "apply_patch"}), ("**",)), Actions(None, None))
    assert "apply_patch" in {s.name for s in tools.specs}
    done = tools.execute("apply_patch", {"patch": PATCH})
    assert done.ok and "deleted old.txt" in done.text and "saved src/sums.py" in done.text, done.text
    assert (ws[0] / "src/sums.py").read_text() == SUMS.replace("a - b", "a + b").replace("return a\n", "return a * 2\n")
    assert (ws[0] / "notes/new.txt").read_text() == "first\nsecond\n" and not (ws[0] / "old.txt").exists()
    # As a shell would have been given it, with another name for the argument, and with a part that does not fit.
    wrapped = (
        "apply_patch <<'EOF'\n*** Begin Patch\n*** Update File: src/sums.py\n@@\n"
        "-    return a * 2\n+    return 2 * a\n*** End Patch\nEOF"
    )
    assert tools.execute("apply_patch", {"input": wrapped}).ok and "2 * a" in (ws[0] / "src/sums.py").read_text()
    before = (ws[0] / "src/sums.py").read_text()
    bad = PATCH.replace("*** Delete File: old.txt", "*** Update File: notes/new.txt\n@@\n-third\n+3")
    refused = tools.execute("apply_patch", {"patch": bad})
    assert not refused.ok and "does not fit" in refused.text and "Nothing was changed." in refused.text
    assert (ws[0] / "src/sums.py").read_text() == before  # not even the parts that would have fitted
    assert "not a patch" in tools.execute("apply_patch", {"patch": "return a + b"}).text
    assert not tools.execute("apply_patch", {"patch": PATCH.replace("src/sums.py", "../outside.py")}).ok
    only_some = Toolbox(ws[0], Permissions(frozenset({"apply_patch"}), ("docs/**",)), Actions(None, None))
    assert "You may not change" in only_some.execute("apply_patch", {"patch": PATCH}).text
    others = Toolbox(ws[0], Permissions(frozenset({"read_file", "write_file"}), ("**",)), Actions(None, None))
    assert (
        "apply_patch" not in {s.name for s in others.specs} and not others.execute("apply_patch", {"patch": PATCH}).ok
    )


def test_a_file_is_read_by_a_range_of_lines_too(ws):
    commit(ws[0], {"long.txt": "".join(f"line {n}\n" for n in range(1, 301))})
    tools = box(ws[0])
    part = tools.execute("read_file", {"path": "long.txt", "lines": "120-122"}).text
    assert [line.split("\t")[1] for line in part.splitlines()[:3]] == ["line 120", "line 121", "line 122"]
    assert "Read on with start=123" in part
    assert tools.execute("read_file", {"path": "long.txt", "start": "299:300"}).text.count("\n") == 1
    assert "line 5" in tools.execute("read_file", {"path": "long.txt", "start": "5", "lines": "2"}).text
    assert not tools.execute("read_file", {"path": "long.txt", "lines": "a few"}).ok


def test_the_todo_list_is_saved_whole(broker, ws):
    saved = []
    tools = box(ws[0], agent_tools(shell_of(broker, ws), saved.append))
    assert {"run_command", "start_process", "read_process", "stop_process", "todo", "web_fetch"} <= {
        s.name for s in tools.specs
    }
    items = [
        {"text": "Write the server", "state": "done"},
        {"text": "Write the page", "state": "doing"},
        {"text": "", "state": "done"},
    ]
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


def test_arguments_of_the_wrong_kind_are_refused_in_words_the_model_can_act_on():
    """A list that came as one text was once read character by character: 487 criteria."""
    from aep.model_runtime.types import ToolSpec
    from aep.tools.extras import TODO
    from aep.tools.toolbox import wrong_arguments

    texts = ToolSpec(
        "set",
        "",
        {
            "type": "object",
            "properties": {"criteria": {"type": "array", "items": {"type": "string"}}},
            "required": ["criteria"],
        },
    )
    assert wrong_arguments(texts, {"criteria": ["a", "b"]}) is None
    assert wrong_arguments(texts, {"criteria": '["a", "b"]'}) == (
        "`criteria` must be a list, written as a JSON array such as [..., ...], not a text. Call set again."
    )
    assert wrong_arguments(texts, {}) == "set needs: criteria. Call it again with all of them."
    assert "Item 2 of `criteria` must be one text, not a list." in wrong_arguments(texts, {"criteria": ["a", ["b"]]})
    assert wrong_arguments(TODO, {"items": [{"text": "x", "state": "done"}]}) is None
    assert "Item 1 of `items` must be an object" in wrong_arguments(TODO, {"items": ["x"]})
    assert "Item 1 of `items` needs: state." in wrong_arguments(TODO, {"items": [{"text": "x"}]})
    assert "`text` in item 1 of `items` must be one text, not a list." in wrong_arguments(
        TODO, {"items": [{"text": ["x"], "state": "done"}]}
    )
    number = ToolSpec("judge", "", {"type": "object", "properties": {"criterion": {"type": "integer"}}, "required": []})
    assert wrong_arguments(number, {"criterion": "2"}) is None  # a tool reads a number from a text
    assert wrong_arguments(number, {"criterion": [2]}) == "`criterion` cannot be a list. Call judge again."


def test_a_commit_of_an_agent_holds_what_it_staged_and_nothing_else(broker, ws):
    from aep.git_integration.repository import GitRepository

    commit(ws[0], {"a.txt": "one\n", "src/deep/b.txt": "b\n", "gone.txt": "x\n"})
    repo = GitRepository(ws[0])
    shell = shell_of(broker, ws)
    made = shell.run("echo two>>a.txt & echo new>src\\deep\\c.txt & echo later>d.txt")
    assert made.ok, made.text
    done = shell.run('git add a.txt src/deep/c.txt && git commit -q -m "Only two of them"')
    assert done.ok, done.text
    assert repo._git("log", "-1", "--format=%s").strip() == "Only two of them"
    assert sorted(repo._git("show", "--name-only", "--format=", "HEAD").split()) == ["a.txt", "src/deep/c.txt"]
    assert "two" in repo.committed_text("a.txt") and repo.committed_text("d.txt") is None
    assert any("d.txt" in line for line in repo.status()), repo.status()  # written, and left out of the commit
    gone = shell.run('git rm -q gone.txt && git commit -q -m "Without gone"')
    assert gone.ok, gone.text
    assert repo._git("show", "--name-only", "--format=", "HEAD").split() == ["gone.txt"]
    assert repo.committed_text("gone.txt") is None and repo.committed_text("d.txt") is None
    assert shell.run('git add -A && git commit -q -m "The rest"').ok
    assert repo._git("show", "--name-only", "--format=", "HEAD").split() == ["d.txt"]


def test_cost_counts_cached_input_at_its_own_price():
    from aep.model_runtime.prices import Price, Usage, cost_of, priced

    plain = Usage("claude-fable-5-2", True, 1_000_000, 100_000)
    cached = Usage("claude-fable-5-2", True, 1_000_000, 100_000, cache_read=800_000, cache_write=100_000)
    assert cost_of([plain]) == (12.0, [])
    assert cost_of([cached])[0] == pytest.approx(0.1 * 8 + 0.8 * 0.2 + 0.1 * 10 + 0.1 * 40)  # 5.96
    assert cost_of([Usage("qwen3.8:27b", False, 10**9, 10**9)]) == (0.0, [])  # on this computer
    assert cost_of([Usage("deepseek-v4.1-flash", True, 1, 1)]) == (0.0, ["deepseek-v4.1-flash"])  # no price known
    own = priced("deepseek-v4.1-flash", (0.5, 2.0, 0.05, None))
    assert own == Price(0.5, 2.0, 0.05, 0.5)
    assert cost_of([Usage("deepseek-v4.1-flash", True, 2_000_000, 0, 1_000_000, 0, own)]) == (0.55, [])
    assert priced("deepseek-v4.1-flash", (None, 2.0, None, None)) is None
    assert priced("claude-fable-5-2", (None, None, None, None)) == Price(8, 40, 0.2, 10)


def test_a_model_is_told_in_words_what_the_items_of_a_list_look_like():
    from aep.model_runtime.ollama import spelled_out
    from aep.orchestration.lead import _TASKS
    from aep.tools.extras import RUN, TODO

    said = spelled_out(_TASKS).description
    assert 'Each item of `tasks` is an object with these fields: "title" (string: A few words); "agent"' in said
    assert '"state" ("pending" or "in_progress" or "done")' in spelled_out(TODO).description
    assert spelled_out(RUN) is RUN  # nothing to add where no list of objects is taken


PAGE = """<!doctype html><title>Names</title>
<form><label>Name <input id="name"></label><button>Add</button></form>
<label>Show <select id="who"><option>All</option><option>Mia</option></select></label>
<label>Sort <select id="sort"><option>Newest</option><option>Oldest</option></select></label>
<ul id="list"></ul><p id="said"></p>
<script>
document.getElementById('sort').addEventListener('change', e => { e.target.selectedIndex = 0; });
const show = async () => {
  const names = await (await fetch('/api')).json();
  const who = document.getElementById('who').value;
  document.getElementById('list').innerHTML =
    names.filter(n => who === 'All' || n === who).map(n => `<li>${n}</li>`).join('');
};
document.querySelector('form').addEventListener('submit', async e => {
  e.preventDefault();
  const name = document.getElementById('name').value;
  if (!name) { document.getElementById('said').textContent = 'A name is needed'; return; }
  await fetch('/api?add=' + encodeURIComponent(name));
  show();
});
document.getElementById('who').addEventListener('change', show);
show();
</script>"""
PAGE_SERVER = """import http.server, json, pathlib, urllib.parse
names = []
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        if url.path == '/api':
            names.extend(urllib.parse.parse_qs(url.query).get('add', []))
            body, kind = json.dumps(names).encode(), 'application/json'
        else:
            body, kind = pathlib.Path('page.html').read_bytes(), 'text/html'
        self.send_response(200); self.send_header('Content-Type', kind); self.end_headers(); self.wfile.write(body)
print('listening', flush=True)
http.server.ThreadingHTTPServer(('127.0.0.1', 8767), H).serve_forever()
"""


def test_an_agent_uses_a_page_of_its_server_in_a_browser(platform_broker, ws):
    from aep.testing.browser import find_browser
    from aep.tools.browsing import AgentBrowser

    if find_browser() is None:
        pytest.skip("needs Microsoft Edge or Chrome")
    commit(ws[0], {"server.py": PAGE_SERVER, "page.html": PAGE})
    shell = shell_of(platform_broker, ws, None)
    browser = AgentBrowser(platform_broker, ws[0], lambda: False)
    try:
        assert "No page is open" in browser.use({"action": "look"}).text
        assert not browser.use({"action": "open", "url": "https://example.com/"}).ok  # only servers of the project
        assert shell.start("server", "python server.py").ok
        page = browser.use({"action": "open", "url": "http://127.0.0.1:8767/"})
        assert page.ok and 'Page "Names" at http://127.0.0.1:8767/' in page.text, page.text
        numbers = {
            line.rsplit(": ", 1)[1]: int(line[1 : line.index("]")])
            for line in page.text.splitlines()
            if line[:1] == "["
        }
        assert "A name is needed" in browser.use({"action": "click", "number": numbers["Add"]}).text
        for name in ("Mia", "Ben"):
            assert browser.use({"action": "fill", "number": numbers["Name"], "text": name}).ok
            added = browser.use({"action": "click", "number": numbers["Add"]})
        assert "Mia\nBen" in added.text
        show = next(n for label, n in numbers.items() if label.startswith("Show"))
        chosen = browser.use({"action": "fill", "number": show, "text": "Mia"})  # a list of choices
        text = chosen.text.split("What can be used:")[0]
        assert "Mia" in text and "Ben" not in text, chosen.text  # what the page shows after the choice
        assert '(chosen now: "Mia")' in chosen.text and '(chosen now: "All")' in added.text
        sort = next(n for label, n in numbers.items() if label.startswith("Sort"))
        undone = browser.use({"action": "fill", "number": sort, "text": "Oldest"})  # a choice that the page undoes
        assert undone.ok and 'put the list back to "Newest"' in undone.text and "put the list back" not in chosen.text
        assert "no such choice" in browser.use({"action": "fill", "number": show, "text": "Zoe"}).text
        assert "browser needs an action" in browser.use({"action": "dance"}).text
    finally:
        browser.close()
        shell.close()
    assert "browser" in agent_tools(shell, lambda i: None, True, browser)


def test_a_step_in_the_browser_is_named_as_a_whole():
    from aep.database.models import ToolCall
    from aep.orchestration.lead import _said

    step = ToolCall(tool="browser", arguments={"action": "fill", "number": 3, "text": "Mia"})
    assert _said(step) == ["browser fill 3 Mia", "fill 3 Mia"]
    assert _said(ToolCall(tool="browser", arguments={"action": "look"})) == ["browser look", "look"]
    assert _said(ToolCall(tool="run_command", arguments={"command": "dir", "seconds": 5})) == ["dir", 5]


def test_what_a_tool_reports_as_a_problem_is_found_in_its_answer():
    from aep.orchestration.lead import reported_problems

    undone = '"Mia" was chosen, and the page then put the list back to "All". The page did that itself: x'
    page = 'Page "T" at http://127.0.0.1:1/\n\nText of the page:\n- not a problem\n\nWhat can be used:\n[1] button: Add'
    assert reported_problems(page) == []
    assert reported_problems(
        f"{undone}\n\n{page}\n\nWhat is wrong:\n- /api answers with the error 500\n- The page is empty"
    ) == [
        undone,
        "/api answers with the error 500",
        "The page is empty",
    ]
    assert reported_problems("") == [] and reported_problems("exit code 1") == []


def test_a_call_named_as_an_object_is_understood():
    from aep.orchestration.lead import _named

    assert _named(" browser fill 4 Mia ") == "browser fill 4 Mia"
    assert _named({"command": "browser fill 4", "args": "Mia"}) == "browser fill 4 Mia"
    assert _named({"action": "fill", "number": 4, "text": "Mia"}) == "fill 4 Mia"
    assert _named({"type": "browser", "args": {"action": "look"}}) == "browser look"
    assert _named({}) == ""
    from aep.orchestration.lead import _JUDGE
    from aep.tools.toolbox import wrong_arguments

    given = {"criterion": 1, "expected": "a", "observed": "b", "verdict": "confirmed"}
    assert wrong_arguments(_JUDGE, {**given, "calls": [{"action": "fill", "number": 4, "text": "Mia"}, "dir"]}) is None
    assert "must be a list" in wrong_arguments(_JUDGE, {**given, "calls": "dir"})
