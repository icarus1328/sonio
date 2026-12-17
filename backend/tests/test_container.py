"""Attempts to break out of the container of a project. These start real processes under real Windows isolation."""

import os
import re
import shutil
import socket
import subprocess
import threading
from pathlib import Path

import pytest

from aep.config import REPO_ROOT
from aep.execution.access import ALL_CONTAINERS, Programs, base_python, grant, may_read
from aep.execution.broker import ExecutionBroker, _owner
from aep.observability.events import Scope
from aep.testing.node_toolchain import NodeToolchain

PYTHON = {"python": base_python()}
ATTEMPT = """\
import ctypes, os, socket, subprocess, sys, tempfile
def attempt(name, action):
    try: print(name, action() or 'WORKED')
    except Exception as e: print(name, 'blocked')
"""


@pytest.fixture
def make(projects):
    def project(name="Attack"):
        found = projects.create(name)
        return projects.workspace(found), Scope(project_id=found.id)

    return project


def lines(broker, ws, code):
    (ws[0] / "script.py").write_text(ATTEMPT + code, "utf-8")
    result = broker.run(ws[0], ["python", "script.py"], PYTHON, ws[1], "test")
    assert result.ok, result.output()
    return result.output().splitlines()


def test_files_of_the_user_and_the_platform_cannot_be_read(broker, make, tmp_path):
    private = tmp_path / "private.txt"
    private.write_text("mine")
    repository = Path(__file__).parents[2]
    files = [private, repository / ".env", repository / "backend/src/aep/config.py", Path.home() / "NTUSER.DAT"]
    # The names in the main folder itself can be seen, because Java needs that. See execution/drive.py.
    folders = [Path.home(), repository / "backend", repository / "projects", tmp_path]
    code = "".join(f"attempt('file', lambda: len(open({str(f)!r}, 'rb').read()))\n" for f in files)
    code += "".join(f"attempt('folder', lambda: len(os.listdir({str(f)!r})))\n" for f in folders)
    assert lines(broker, make(), code) == ["file blocked"] * 4 + ["folder blocked"] * 4


def test_a_project_cannot_see_or_change_another(broker, make):
    one, other = make("One"), make("Other")
    broker.shell(other[0], "echo x>downloaded.txt", other[1], "command", lasting=True)
    sandbox = broker.sandbox(other[0])
    (sandbox.home / "package.txt").write_text("good")
    target, secret = str(sandbox.home / "package.txt"), str(other[0] / "README.md")
    line = f'(echo bad>"{target}") & type "{target}" & type "{secret}" & dir "{sandbox.root}" & exit 0'
    output = broker.shell(one[0], line, one[1], "command", lasting=True).output()
    assert len(re.findall("Access is denied", output)) == 4 and "good" not in output, output
    assert (sandbox.home / "package.txt").read_text() == "good"
    assert broker.shell(other[0], f'type "{target}"', other[1], "command", lasting=True).output().strip() == "good"


def test_stored_sign_ins_cannot_be_reached(broker, make):
    target = "sonio-test-credential"
    subprocess.run(["cmdkey", f"/generic:{target}", "/user:nobody", "/pass:nothing"], check=True, capture_output=True)
    try:
        code = f"""
found = ctypes.c_void_p()
read = ctypes.WinDLL('advapi32').CredReadW
attempt('credential', lambda: 'READ' if read({target!r}, 1, 0, ctypes.byref(found)) else 'blocked')
attempt('list', lambda: 'READ' if {target!r} in subprocess.run(['cmdkey', '/list'], capture_output=True, text=True).stdout else 'blocked')
"""  # noqa: E501
        assert lines(broker, make(), code) == ["credential blocked", "list blocked"]
        # The same question outside of the container is answered, so the test itself works.
        outside = subprocess.run(["cmdkey", f"/list:{target}"], capture_output=True, text=True)
        assert target in outside.stdout
    finally:
        subprocess.run(["cmdkey", f"/delete:{target}"], check=True, capture_output=True)


def test_programs_on_this_computer_cannot_be_reached_and_the_internet_only_by_installing(broker, make):
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        tcp = "attempt('{0}', lambda: socket.create_connection(({1!r}, {2}), 3).close())\n"
        # An address outside of this computer that answers: the name server in use would differ, so a name is asked.
        code = tcp.format("local", "127.0.0.1", port) + tcp.format("internet", "pypi.org", 443)
        ws = make()
        assert lines(broker, ws, code) == ["local blocked", "internet blocked"]
        line = f'"{base_python()}" script.py'
        found = broker.shell(ws[0], line, ws[1], "command", lasting=True).output().splitlines()
        assert found[0] == "local blocked"
        try:
            socket.create_connection(("pypi.org", 443), 5).close()
        except OSError:
            pytest.skip("this computer has no internet")
        assert found[1] == "internet WORKED"


def test_the_platform_and_other_programs_cannot_be_touched(broker, make):
    code = f"""
kernel = ctypes.WinDLL('kernel32')
kernel.OpenProcess.restype = ctypes.c_void_p
attempt('process', lambda: 'OPENED' if kernel.OpenProcess(0x0410, False, {os.getpid()}) else 'blocked')
attempt('kill', lambda: 'OPENED' if kernel.OpenProcess(0x0001, False, {os.getpid()}) else 'blocked')
attempt('registry', lambda: __import__('winreg').CreateKey(__import__('winreg').HKEY_CURRENT_USER,
        'Software\\\\Microsoft\\\\Windows\\\\CurrentVersion\\\\Run'))
attempt('temp', lambda: open(os.path.join(tempfile.mkdtemp(), 'a'), 'w').write('a'))
"""
    assert lines(broker, make(), code) == ["process blocked", "kill blocked", "registry blocked", "temp 1"]


def test_two_projects_run_at_the_same_time(broker, make):
    """Each waits for the other, which only works together."""
    meeting = threading.Barrier(2, timeout=60)
    ok = []

    def once(ws):
        (ws[0] / "script.py").write_text("print('x')\n")

        def cancelled():
            if not met:
                met.append(True)
                meeting.wait()
            return False

        met: list[bool] = []
        broker.run(ws[0], ["python", "script.py"], PYTHON, ws[1], "test", cancelled=cancelled)
        ok.append(True)

    threads = [threading.Thread(target=once, args=(make(n),)) for n in ("A", "B")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert ok == [True, True]


def test_a_weaker_mode_has_to_be_allowed_and_is_named(settings, db, events, make):
    weaker = ExecutionBroker(settings.model_copy(update={"allow_low_integrity": True}), db, events)
    ws = make()
    (ws[0] / "script.py").write_text("print('x')\n")
    result = weaker.run(ws[0], ["python", "script.py"], PYTHON, ws[1], "test")
    assert result.ok and result.isolation == "low-integrity" and not weaker.separates_projects


def test_a_container_is_forgotten_with_its_project(broker, make):
    ws = make()
    place = Path(os.environ["LOCALAPPDATA"]) / "Packages" / f"sonio.{_owner(ws[0])}"
    broker.shell(ws[0], "ver", ws[1], "command", lasting=True)
    assert place.is_dir() and broker.sandbox_of(ws[0]).root.is_dir()
    broker.forget(ws[0])
    assert not place.exists() and not broker.sandbox_of(ws[0]).root.exists()


def test_only_installed_programs_are_made_readable(tmp_path):
    """A folder of the user can be in the search path, with anything next to its programs."""
    own = tmp_path / "bin"
    own.mkdir()
    (own / "tool.exe").write_bytes(b"x")
    (own / "passwords.txt").write_text("secret")
    programs = Programs(tmp_path / "copies", tmp_path / "platform/tools")
    assert programs.reachable(str(own), "S-1-15-2-2") == str(own)
    assert not (tmp_path / "copies").exists() and not may_read(own, ALL_CONTAINERS)
    installed = tmp_path / "platform/tools/reader"
    installed.mkdir(parents=True)
    (installed / "run.exe").write_bytes(b"x")
    assert programs.reachable(str(installed / "run.exe"), "S-1-15-2-2") == str(installed / "run.exe")
    assert may_read(installed / "run.exe", ALL_CONTAINERS)
    grant(own, "S-1-15-2-2", "RX")
    assert may_read(own / "tool.exe", "S-1-15-2-2") and not may_read(own, ALL_CONTAINERS)


# What containers refuse although ordinary programs need it


def test_python_programs_can_use_temporary_folders_and_processes(broker, make):
    ws = make()
    code = """
import asyncio, multiprocessing, sys, tempfile, pathlib
def double(x): return 2 * x
async def child():
    started = await asyncio.create_subprocess_exec(sys.executable, "-c", "print(1)", stdout=asyncio.subprocess.PIPE)
    return (await started.communicate())[0].strip()
if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        pathlib.Path(folder, "a").write_text("x")
    with multiprocessing.Pool(2) as pool:
        print(pool.map(double, [1, 2]), asyncio.run(child()))
"""
    (ws[0] / "script.py").write_text(code, "utf-8")
    result = broker.run(ws[0], ["python", "script.py"], PYTHON, ws[1], "test")
    assert result.output().strip() == "[2, 4] b'1'"
    line = 'python -m venv "%HOME%\\v" && "%HOME%\\v\\Scripts\\python" -m pip --version'
    done = broker.shell(ws[0], line, ws[1], "command", lasting=True)
    assert done.ok and done.output().startswith("pip "), done.output()


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_node_programs_can_start_others(broker, make):
    """Without the change to the copy of Node this never ends."""
    ws = make()
    (ws[0] / "child.mjs").write_text("process.on('message', m => { process.send(m + 1); process.disconnect(); });")
    code = """
import { fork, spawnSync } from "node:child_process";
import { realpathSync } from "node:fs";
console.log(spawnSync(process.execPath, ["-p", "1"]).stdout.toString().trim(), realpathSync(".") === process.cwd());
fork("child.mjs").on("message", m => console.log(m)).send(1);
"""
    (ws[0] / "main.mjs").write_text(code)
    done = broker.shell(ws[0], "node main.mjs", ws[1], "command", timeout_s=60)
    assert done.output().split() == ["1", "true", "2"]


@pytest.mark.skipif(not shutil.which("javac"), reason="needs Java")
def test_java_finds_out_where_files_are(settings, db, events, make):
    """In the folder of the platform, because the drive letter is only for that."""
    places = {"runs_dir": REPO_ROOT / "runs", "sandboxes_dir": REPO_ROOT / "sandboxes"}
    broker, ws = ExecutionBroker(settings.model_copy(update=places), db, events), make()
    (ws[0] / "A.java").write_text(
        "public class A { public static void main(String[] a) throws Exception {"
        'System.out.println(java.nio.file.Path.of("A.java").toRealPath()); } }'
    )
    try:
        line = "javac --release 21 -d out A.java && java -cp out A"
        done = broker.shell(ws[0], line, ws[1], "command", lasting=True)
        assert done.ok and done.output().strip() == "A.java", done.output()
    finally:
        broker.forget(ws[0])
        broker.close()


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_the_check_of_javascript_works_in_a_container(broker, make):
    """It is a file of the platform, which containers cannot open where it is."""
    ws = make()
    (ws[0] / "good.mjs").write_text("export const a = 1;")
    [job] = NodeToolchain("javascript").builds(ws[0])
    assert broker.run(ws[0], job.argv, job.programs, ws[1], "test").ok
    (ws[0] / "bad.mjs").write_text("const = 1;")
    result = broker.run(ws[0], job.argv, job.programs, ws[1], "test")
    assert not result.ok and "bad.mjs" in result.output()
