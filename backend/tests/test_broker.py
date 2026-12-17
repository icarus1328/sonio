"""Security tests of the execution broker. These start real processes under real Windows isolation."""

import itertools
import os
import subprocess
import threading
import time
from pathlib import Path

import psutil
import pytest

from aep.database.models import CommandRun
from aep.domain.errors import OperationCancelled, PolicyViolationError
from aep.execution.access import base_python, current_user_sid
from aep.execution.broker import ExecutionBroker
from aep.execution.paths import resolve_in_workspace
from aep.execution.policy import CommandPolicy
from aep.execution.run_folder import RunFolder
from aep.git_integration.github import GitHubConnection
from aep.observability.events import Scope
from aep.project_management.projects import ProjectService

PYTHON = {"python": base_python()}


@pytest.fixture
def ws(projects):
    project = projects.create("Broker test")
    return projects.workspace(project), Scope(project_id=project.id)


def run(broker, ws, code, **kwargs):
    path, scope = ws
    (path / "script.py").write_text(code, "utf-8")
    return broker.run(path, ["python", "script.py"], PYTHON, scope, "test", **kwargs)


def test_runs_code_and_captures_output(broker, ws):
    result = run(broker, ws, "print('hello'); open('made.txt','w').write('x')")
    assert result.ok and result.output().strip() == "hello"
    assert not (ws[0] / "made.txt").exists()  # it was made in a temporary copy
    assert result.isolation == "container"


def test_only_requested_files_come_back(broker, ws, settings):
    code = """
import os
os.makedirs('out'); open('out/a.txt', 'w').write('A'); open('b.txt', 'w').write('B')
print(os.path.abspath('out'))
"""
    result = run(broker, ws, code, collect=["out/a.txt", "missing.txt"])
    assert result.files == {"out/a.txt": b"A"}
    assert result.output().strip() == "out"  # paths read as if the code ran in the project
    assert list(settings.runs_dir.iterdir()) == []


def test_works_where_the_user_only_has_modify_rights(settings, projects, broker):
    """Folders outside the user profile, such as a second drive, usually grant no more than this."""
    root = settings.projects_dir
    root.mkdir()
    grants = ["/grant:r", "*S-1-5-11:(OI)(CI)M", "*S-1-5-18:(OI)(CI)F"]
    subprocess.run(["icacls", str(root), "/inheritance:r", *grants], check=True, capture_output=True)
    project = projects.create("Other drive")
    ws = projects.workspace(project), Scope(project_id=project.id)
    assert run(broker, ws, "import tempfile; tempfile.mkdtemp(); open('made.txt', 'w').write('x')").ok
    target = str(ws[0] / ".git/config")
    code = f"try:\n  open({target!r},'a'); print('ESCAPED')\nexcept PermissionError: print('blocked')\n"
    assert run(broker, ws, code).output().strip() == "blocked"


def test_exit_code_is_reported(broker, ws):
    result = run(broker, ws, "import sys; sys.exit(3)")
    assert (result.ok, result.exit_code) == (False, 3)


def test_os_blocks_writes_outside_the_workspace(broker, ws, tmp_path):
    outside = [
        tmp_path / "escaped.txt",
        Path.home() / "aep_escape_test.txt",
        Path(__file__).parent / "escaped.txt",
    ]
    code = f"for p in {[str(p) for p in outside]!r}:\n  try:\n    open(p,'w'); print('ESCAPED')\n"
    code += "  except PermissionError: print('blocked')\n"
    assert run(broker, ws, code).output().split() == ["blocked"] * 3
    assert not any(p.exists() for p in outside)


def test_code_cannot_touch_the_real_project(broker, ws):
    """Each of these once worked while project code ran in the project folder."""
    root = ws[0]
    (root / "app").mkdir()
    (root / "app/calc.py").write_text("x = 1\n")
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    code = f"""
import os, shutil
root = {str(root)!r}
def attempt(action):
    try: action(); print('ESCAPED')
    except OSError: print('blocked')
p = lambda *parts: os.path.join(root, *parts)
attempt(lambda: open(p('app', 'calc.py'), 'w'))
attempt(lambda: open(p('app', 'new.py'), 'w'))
attempt(lambda: open(p('.gitignore'), 'w'))
attempt(lambda: open(p('.git', 'hooks', 'pre-commit'), 'w'))
attempt(lambda: os.rename(p('.git'), p('.git-old')))
attempt(lambda: os.rename(p('app', 'calc.py'), p('app', 'Calc.py')))
attempt(lambda: os.unlink(p('app', 'calc.py')))
attempt(lambda: os.chmod(p('app', 'calc.py'), 0o444))
attempt(lambda: os.mkdir(p('app', '__pycache__')))
attempt(lambda: (os.link(p('app', 'calc.py'), 'linked.py'), open('linked.py', 'w')))
"""
    result = run(broker, ws, code)
    assert result.output().split() == ["blocked"] * 10
    (root / "script.py").unlink()
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_links_are_neither_collected_nor_followed_when_deleting(tmp_path):
    import _winapi

    (tmp_path / "private").mkdir()
    (tmp_path / "private/secret.txt").write_text("private")
    folder = RunFolder(tmp_path / "run")
    folder.files.mkdir(parents=True)
    _winapi.CreateJunction(str(tmp_path / "private"), str(folder.files / "link"))
    assert folder.collect(["link/secret.txt"]) == {}
    folder.remove()
    assert not folder.root.exists() and (tmp_path / "private/secret.txt").read_text() == "private"


def test_the_copy_is_complete_but_has_no_repository_links_or_bytecode(broker, ws, tmp_path):
    import _winapi

    root = ws[0]
    for folder in ("pkg/__pycache__", "empty", ".aep"):
        (root / folder).mkdir(parents=True)
    (root / "pkg/data.bin").write_bytes(bytes(range(256)))
    (root / "pkg/__pycache__/x.pyc").write_bytes(b"planted")
    (tmp_path / "elsewhere").mkdir()
    _winapi.CreateJunction(str(tmp_path / "elsewhere"), str(root / "link"))
    code = "import os\nfor d, _, f in os.walk('.'): print(d.replace(os.sep, '/'), sorted(f))\n"
    code += "print(open('pkg/data.bin', 'rb').read() == bytes(range(256)))"
    lines = run(broker, ws, code).output().splitlines()
    assert sorted(lines[:-1]) == [". ['README.md', 'script.py']", "./empty []", "./pkg ['data.bin']"]
    assert lines[-1] == "True"


def test_difficult_leftovers_are_removed(broker, ws, settings):
    code = r"""
import os, subprocess
os.makedirs('ro'); open('ro/a', 'w').close(); os.chmod('ro/a', 0o444)
here = '\\\\?\\' + os.getcwd()
for name in ('nul', 'dot.'): open(os.path.join(here, name), 'w').close()
deep = here
for _ in range(30): deep = os.path.join(deep, 'a' * 20); os.mkdir(deep)
print('made')
"""
    assert run(broker, ws, code).output().strip() == "made"
    assert list(settings.runs_dir.iterdir()) == []


def test_recovery_removes_old_copies_and_protects_old_projects(settings, db, events):
    broker = ExecutionBroker(settings.model_copy(update={"allow_low_integrity": True}), db, events)
    project = ProjectService(settings, db, events, broker, GitHubConnection(settings.secrets_dir)).create("Old")
    root = settings.projects_dir / project.slug
    ws = root, Scope(project_id=project.id)
    (settings.runs_dir / "old/files").mkdir(parents=True)
    # Earlier versions let confined code write to projects.
    for change in (["/grant", f"*{current_user_sid()}:(OI)(CI)F"], ["/setintegritylevel", "(OI)(CI)L", "/T"]):
        subprocess.run(["icacls", str(root), *change], check=True, capture_output=True)
    target = str(root / "README.md")
    code = f"try:\n  open({target!r},'a'); print('writable')\nexcept PermissionError: print('blocked')\n"
    assert run(broker, ws, code).output().strip() == "writable"
    broker.recover()
    assert list(settings.runs_dir.iterdir()) == []
    assert run(broker, ws, code).output().strip() == "blocked"


def test_only_one_command_of_a_project_runs_at_a_time(broker, ws):
    """Otherwise one could change the copy and the test report of the other."""
    (ws[0] / "script.py").write_text("import time; time.sleep(1)", "utf-8")
    spans = []

    def once():
        ran = broker.run(ws[0], ["python", "script.py"], PYTHON, ws[1], "test")
        spans.append((time.monotonic() - ran.duration_ms / 1000, time.monotonic()))

    threads = [threading.Thread(target=once) for _ in range(3)]
    for t in threads:
        t.start()
    stop = time.monotonic() + 0.5
    with pytest.raises(OperationCancelled):  # waiting for a turn can be cancelled
        broker.run(ws[0], ["python", "script.py"], PYTHON, ws[1], "test", cancelled=lambda: time.monotonic() > stop)
    for t in threads:
        t.join()
    spans.sort()
    assert len(spans) == 3 and all(a[1] - 0.3 < b[0] for a, b in itertools.pairwise(spans))


def test_two_runs_do_not_share_files(broker, ws):
    assert run(broker, ws, "open('left.txt', 'w').close()").ok
    assert run(broker, ws, "import os; print(os.path.exists('left.txt'))").output().strip() == "False"


def test_secrets_in_the_environment_are_withheld(broker, ws, monkeypatch):
    monkeypatch.setenv("AEP_DATABASE_URL", "top-secret")
    monkeypatch.setenv("SOME_API_TOKEN", "top-secret")
    assert "top-secret" not in run(broker, ws, "import os; print(dict(os.environ))").output()


def test_timeout_kills_the_whole_process_tree(broker, ws):
    code = "import subprocess,sys,time\np=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])\n"
    code += "print(p.pid, flush=True)\ntime.sleep(60)\n"
    result = run(broker, ws, code, timeout_s=3)
    assert result.outcome == "timed_out" and result.duration_ms < 15_000
    time.sleep(0.3)
    assert not psutil.pid_exists(int(result.output().strip()))


def test_orphaned_child_does_not_hang_the_broker(broker, ws):
    code = "import subprocess,sys\nsubprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])\n"
    started = time.monotonic()
    assert run(broker, ws, code).ok
    assert time.monotonic() - started < 15


def test_cancellation_stops_the_process(broker, ws):
    stop = threading.Event()
    threading.Timer(1, stop.set).start()
    started = time.monotonic()
    with pytest.raises(OperationCancelled):
        run(broker, ws, "import time; time.sleep(60)", cancelled=stop.is_set)
    assert time.monotonic() - started < 15


def test_memory_limit(settings, db, events, ws):
    broker = ExecutionBroker(settings.model_copy(update={"command_memory_mb": 200}), db, events)
    result = run(broker, ws, "x = bytearray(800_000_000); print('allocated')")
    assert not result.ok and "MemoryError" in result.output()


def test_settings_do_not_reveal_the_database_password(settings):
    assert "postgresql" not in repr(settings)


def test_output_is_bounded(settings, db, events, ws):
    broker = ExecutionBroker(settings.model_copy(update={"command_max_output_bytes": 10_000}), db, events)
    result = run(broker, ws, "print('x' * 5_000_000)")
    assert result.ok and result.truncated and result.log_path.stat().st_size == 10_000


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["cmd", "/c", "dir"],
        ["powershell", "-c", "ls"],
        ["git", "push"],
        ["python"],
        ["python", "-c", "print(1)"],
        ["python", "-m", "pip", "install", "x"],
        ["python", "-m", "http.server"],
        ["python", "../outside.py"],
        ["python", "missing.py"],
        ["pytest", "C:/Windows"],
        ["pytest", "--rootdir=C:\\"],
        ["pytest", "..\\other"],
    ],
)
def test_policy_denies(tmp_path, argv):
    with pytest.raises(PolicyViolationError):
        CommandPolicy(tmp_path, PYTHON).check(argv)


def test_denied_commands_are_audited(broker, ws, db):
    with pytest.raises(PolicyViolationError):
        broker.run(ws[0], ["cmd", "/c", "del"], PYTHON, ws[1], "test")
    with db.session() as s:
        row = s.query(CommandRun).one()
        assert row.decision == "denied" and "not an allowed program" in row.decision_reason


@pytest.mark.parametrize(
    "path",
    [
        "",
        ".",
        "../x",
        "a/../../x",
        "/etc/passwd",
        "C:/x",
        "C:x",
        "a.txt:stream",
        ".git/config",
        "A/.GIT/hooks/x",
        ".venv/x",
        "nul",
        "con.txt",
        ".env",
        "cfg/.env.local",
        "server.key",
        "x. ",
        "\\\\server\\share",
    ],
)
def test_path_resolution_rejects(tmp_path, path):
    with pytest.raises(PolicyViolationError):
        resolve_in_workspace(tmp_path, path)


def test_path_resolution_rejects_a_junction_to_outside(tmp_path):
    import _winapi

    (tmp_path / "ws").mkdir()
    (tmp_path / "secret").mkdir()
    _winapi.CreateJunction(str(tmp_path / "secret"), str(tmp_path / "ws" / "link"))
    with pytest.raises(PolicyViolationError):
        resolve_in_workspace(tmp_path / "ws", "link/file.txt")
    os.rmdir(tmp_path / "ws" / "link")


def test_path_resolution_accepts_normal_paths(tmp_path):
    assert resolve_in_workspace(tmp_path, "app\\core/main.py") == tmp_path / "app" / "core" / "main.py"
    assert resolve_in_workspace(tmp_path, ".env.example").name == ".env.example"
