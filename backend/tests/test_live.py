"""Using the programs of a project, under real Windows isolation."""

import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import pytest

from aep.database.models import Workflow
from aep.domain.errors import ConflictError, InvalidInputError
from aep.execution.policy import Program
from aep.observability.events import Scope
from aep.project_management.live import LiveRuns
from aep.testing.launch import belong_together, find_launches
from aep.testing.python_toolchain import PythonToolchain
from aep.testing.toolchains import Stack


@pytest.fixture
def live(db, broker, projects, monkeypatch):
    # Saves the time to create an environment for every project.
    monkeypatch.setattr(PythonToolchain, "executables", lambda *_: {"python": Program(_base())})
    runs = LiveRuns(db, broker, projects)
    yield runs
    runs.stop()


def _base():
    from pathlib import Path

    return Path(getattr(sys, "_base_executable", sys.executable))


@pytest.fixture
def project(projects):
    def make(language, files):
        found = projects.create("Live", "", language=language)
        for path, text in files.items():
            target = projects.workspace(found) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, "utf-8")
        return found.id

    return make


def until(live, project_id, title, ready, seconds=60):
    end = time.monotonic() + seconds
    while not ready(state := live.state(project_id, title)):
        assert time.monotonic() < end, state
        time.sleep(0.1)
    return state


def ended(state):
    return state["state"] == "ended"


NOTES = """\
import argparse, pathlib
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("note", nargs="*")
    file = pathlib.Path("notes.txt")
    old = file.read_text() if file.exists() else ""
    file.write_text(old + " ".join(parser.parse_args().note) + ";")
    print(file.read_text())
"""


def test_what_a_program_saves_is_there_until_the_window_is_closed(live, project, projects, settings):
    p = project("python", {"app/notes.py": NOTES})
    assert [x.title for x in live.programs(p)] == ["app/notes.py"]
    live.start(p, "app/notes.py", 'a "b c"')
    state = until(live, p, "app/notes.py", ended)
    assert (state["output"], state["exit_code"], state["outcome"]) == ("a b c;\n", 0, "exited")
    assert live.state(p, "app/notes.py", 2)["output"] == "b c;\n"
    live.start(p, "app/notes.py", "d")
    assert until(live, p, "app/notes.py", ended)["output"] == "a b c;d;\n"
    assert not (projects.workspace(projects.get(p)) / "notes.txt").exists()
    live.close(p)
    assert list(settings.runs_dir.iterdir()) == []
    live.start(p, "app/notes.py", "e")
    assert until(live, p, "app/notes.py", ended)["output"] == "e;\n"


def test_a_program_gets_input_and_can_be_stopped(live, project):
    code = 'name = input("Name? ")\nprint("Hello", name)\nwhile True:\n    input()\n'
    p = project("python", {"main.py": code})
    live.start(p, "main.py", "")
    until(live, p, "main.py", lambda s: "Name? " in s["output"])
    with pytest.raises(ConflictError):
        live.start(p, "main.py", "")
    live.send(p, "main.py", "Zoë")
    until(live, p, "main.py", lambda s: "Hello Zoë" in s["output"])
    live.end(p)
    state = live.state(p, "main.py")
    assert (state["state"], state["outcome"]) == ("ended", "cancelled")
    with pytest.raises(ConflictError):
        live.send(p, "main.py", "x")


def test_a_server_and_a_page_can_be_opened(live, project):
    server = 'import http from "node:http";\nhttp.createServer((q, r) => r.end("hi")).listen(process.env.PORT);\n'
    p = project("javascript", {"src/server.js": server})
    assert [(x.title, x.web) for x in live.programs(p)] == [("src/server.js", True)]
    live.start(p, "src/server.js", "")
    address = until(live, p, "src/server.js", lambda s: s["address"])["address"]
    assert urllib.request.urlopen(address).read() == b"hi"
    live.end(p)
    with pytest.raises(OSError):
        urllib.request.urlopen(address, timeout=3)

    q = project("javascript", {"index.html": "<h1>Page</h1>"})
    live.start(q, "index.html", "")
    address = until(live, q, "index.html", lambda s: s["address"])["address"]
    assert b"Page" in urllib.request.urlopen(address).read()


SERVER = """\
import http from "node:http";
const port = process.env.PORT || 3917;
http.createServer((q, r) => r.end("from the server")).listen(port);
"""
PAGES = """\
import http from "node:http";
http.createServer(async (q, r) => r.end(`page, ${await (await fetch("http://localhost:3917/")).text()}`))
  .listen(process.env.PORT || 3918, "127.0.0.1");
"""


def test_a_server_and_its_pages_run_together(live, project):
    """Both are confined, reach each other by the ports in their code, and can be opened in a browser."""
    package = '{"type":"module","scripts":{"start":"node index.js"}}'
    files = {"server/package.json": package, "server/index.js": SERVER}
    p = project("javascript", {**files, "client/package.json": package, "client/index.js": PAGES})
    launches = live.programs(p)
    assert {x.title for x in launches} == live.together(launches) == {"npm start in server", "npm start in client"}
    for title in live.together(launches):
        live.start(p, title, "")
    until(live, p, "", lambda s: len([x for x in s["programs"] if x["address"]]) == 2)
    found = {x["title"]: x["address"] for x in live.state(p)["programs"]}
    assert found == {"npm start in server": "http://127.0.0.1:3917", "npm start in client": "http://localhost:3918"}
    assert urllib.request.urlopen(found["npm start in client"]).read() == b"page, from the server"
    with ThreadPoolExecutor(20) as pool:  # browsers open several connections
        answers = list(pool.map(lambda _: urllib.request.urlopen(found["npm start in server"]).read(), range(60)))
    assert answers == [b"from the server"] * 60
    live.end(p, "npm start in client")
    states = {x["title"]: x["state"] for x in live.state(p)["programs"]}
    assert states == {"npm start in server": "running", "npm start in client": "ended"}
    assert urllib.request.urlopen(found["npm start in server"]).read() == b"from the server"


def test_other_projects_go_on_while_a_program_runs(live, broker, project, projects):
    p = project("python", {"main.py": "input()"})
    live.start(p, "main.py", "")
    until(live, p, "main.py", lambda s: s["state"] == "running")
    other = projects.create("Other")
    assert broker.shell(projects.workspace(other), "ver", Scope(project_id=other.id), "command").ok
    assert live.state(p, "main.py")["state"] == "running"


def test_a_program_cannot_change_anything_else(live, project, tmp_path):
    target = tmp_path / "mine.txt"
    p = project("python", {"main.py": f"open({str(target)!r}, 'w')\n"})
    live.start(p, "main.py", "")
    assert "PermissionError" in until(live, p, "main.py", ended)["output"] and not target.exists()


def test_it_does_not_run_while_the_project_is_being_built(live, project, db):
    p = project("python", {"main.py": ""})
    with db.session() as s:
        s.add(Workflow(project_id=p, request="x", toolchain="python", status="RUNNING"))
    with pytest.raises(ConflictError, match="still being built"):
        live.start(p, "main.py", "")
    for title, arguments in (("other.py", ""), ("main.py", '"')):
        with pytest.raises(InvalidInputError):
            live.start(p, title, arguments)


def test_a_forgotten_program_is_stopped(live, project, monkeypatch):
    monkeypatch.setattr("aep.project_management.live._FORGOTTEN_S", 0)
    p = project("python", {"main.py": "input()"})
    live.start(p, "main.py", "")
    thread = live._sessions[p].runs["main.py"].thread
    end = time.monotonic() + 40
    while p in live._sessions or thread.is_alive():
        assert time.monotonic() < end
        time.sleep(0.2)


@pytest.mark.parametrize(
    ("language", "files", "steps"),
    [
        (
            "python",
            {"app/main.py": "app = FastAPI()\n", "pyproject.toml": ""},
            "python -m uvicorn app.main:app --host 127.0.0.1 --port 1",
        ),
        ("python", {"web.py": "def create_app():\n    return Flask(__name__)\n"}, "python -m flask --app web run"),
        ("python", {"api.py": "def create_app(db=None):\n    return FastAPI()\n"}, "uvicorn --factory api:create_app"),
        ("javascript", {"package.json": '{"scripts":{"start":"node a.js"}}', "a.js": "x.listen(1)"}, "npm start"),
        ("python", {"lib.py": "def add(a, b): return a + b\n"}, None),
        # A server that cannot be created without arguments cannot be started by anybody.
        ("python", {"api.py": "def create_app(store, folder=None):\n    return FastAPI()\n"}, None),
        ("python", {"api.py": "def create_app(*, store):\n    return FastAPI()\n"}, None),
    ],
)
def test_programs_are_found(tmp_path, language, files, steps):
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(exist_ok=True)
        (tmp_path / path).write_text(text)
    found = find_launches(Stack(language), tmp_path, list(files))
    assert len(found) == (steps is not None)
    assert not found or steps in " ".join(found[0].steps[-1]).replace("{port}", "1")


def test_usual_ports_and_parts_are_known(tmp_path):
    files = {
        "api/main.py": "app = FastAPI()\n",
        "web/package.json": '{"scripts":{"start":"node server.js"}}',
        "web/server.js": "const port = Number(process.env.PORT ?? 3000);\nhttp.createServer(f).listen(port);\n",
        "web/admin.js": "x.listen(4000)",
    }
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(exist_ok=True)
        (tmp_path / path).write_text(text)
    found = find_launches(Stack("python+javascript"), tmp_path, list(files))
    assert {x.title: x.port for x in belong_together(found)} == {"api/main.py": 8000, "npm start in web": 3000}


def test_plain_pages_of_an_application_start_beside_its_server(tmp_path):
    files = {
        "backend/pyproject.toml": "",
        "backend/app/api.py": "def create_app(path=None):\n    return FastAPI()\n",
        "backend/static/index.html": "",  # the server shows this one itself
        "frontend/package.json": "{}",
        "frontend/index.html": "",
        "frontend/src/wells.js": "",
    }
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    found = belong_together(find_launches(Stack("python+javascript"), tmp_path, list(files)))
    assert [(x.title, x.folder) for x in found] == [("backend/app/api.py", ""), ("frontend/index.html", "frontend")]
    assert "app.api:create_app" in found[0].steps[-1]
