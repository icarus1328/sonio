"""Several agents at the same time, with a scripted model. Barriers let an agent continue only when others are there."""

import threading
import time

import pytest
from scripted import ScriptedProvider
from sqlalchemy import select
from test_workflow import COVERED, FINISH, SPEC, call, make, own_file, provider, rows, wait  # noqa: F401

from aep.agents.schemas import plan_for
from aep.database.models import AgentRun, ChangeSet, Evidence, Task, TestRun
from aep.domain.errors import OperationCancelled
from aep.domain.states import TaskState
from aep.git_integration.repository import GitRepository
from aep.model_runtime.scheduler import InferenceScheduler

network = pytest.mark.network


def module(path, *uses):
    return {"path": path, "purpose": "Maths", "public_interface": ["f() -> int"], "uses": list(uses)}


MODULES = [module("app/one.py"), module("app/two.py"), module("app/both.py", "app/one.py", "app/two.py")]
CODE = {
    "app/one.py": "def one():\n    return 1\n",
    "app/two.py": "def two():\n    return 2\n",
    "app/both.py": "from app.one import one\nfrom app.two import two\n\n\ndef add():\n    return one() + two()\n",
}
UNIT = {
    "app/one.py": "from app.one import one\n\n\ndef test_one():\n    assert one() == 1\n",
    "app/two.py": "from app.two import two\n\n\ndef test_two():\n    assert two() == 2\n",
    "app/both.py": "from app.both import add\n\n\ndef test_add():\n    assert add() == 3\n",
}
ACCEPTANCE = (
    "import pytest\nfrom app.both import add\n\n\ndef test_ac_1_adds():\n    assert add() == 3\n\n\n"
    "def test_ac_2_rejects():\n    with pytest.raises(TypeError):\n        add(1)\n"
)


def engineer(meet=None, code=CODE, seen=None):
    """Writes the module of its task, the package file and the unit test. Waits at `meet` before it starts."""

    def answer(request):
        if "Diagnosis by the debugging engineer" in request.messages[1].content:
            done = any(m.role == "assistant" for m in request.messages)
            return FINISH if done else call("write_file", path="app/one.py", content=CODE["app/one.py"])
        file = own_file(request, "Files your task owns: ")
        step = sum(m.role == "assistant" for m in request.messages)
        if step == 0:
            if seen is not None:
                seen[file] = request.messages[1].content
            if meet and file != "app/both.py":
                meet.wait(60)
            return call("write_file", path=file, content=code[file])
        if file == "app/both.py" and step:
            step += 1
        if step == 1:  # the same file from several engineers
            return call("write_file", path="app/__init__.py", content=f'"""{file}"""\n')
        if step == 2:
            return call("write_file", path=own_file(request, "Unit test file: "), content=UNIT[file])
        return FINISH

    return answer


def script(p: ScriptedProvider, answer):
    p.script("RequirementsSpec", SPEC)
    p.script("RequestCoverage", COVERED)
    p.script("ArchitecturePlan", {"overview": "Three", "modules": MODULES, "packages": [], "decisions": []})
    p.script("backend engineer", *[answer] * 60)
    p.script("QA engineer", lambda r: call("write_file", path=own_file(r, "tests in "), content=ACCEPTANCE), FINISH)
    p.script("ReviewReport", {"findings": []})


def begin(c, agents):
    project = c.projects.create("Sums", language="python")
    c.projects.update_settings(project.id, {"parallel": agents})
    return project, c.workflows.create(project.id, "Build a module that adds one and two")


def engineers(c, workflow_id):
    return [r for r in rows(c, AgentRun, workflow_id) if r.role == "backend_engineer"]


def overlaps(a, b):
    return a.created_at < b.finished_at and b.created_at < a.finished_at


@network
def test_independent_tasks_run_at_the_same_time(make, provider):  # noqa: F811
    c, seen = make(), {}
    script(provider, engineer(threading.Barrier(2), seen=seen))  # breaks unless two agents are at work together
    project, wf = begin(c, 2)
    done = wait(c, wf.id)
    assert (done.status, done.verdict, done.error) == ("COMPLETED", "VERIFIED", None)
    runs = {r.purpose: r for r in engineers(c, wf.id)}
    one, two, both = (runs[f"Implement app/{n}.py"] for n in ("one", "two", "both"))
    assert overlaps(one, two)
    assert both.created_at > max(one.finished_at, two.finished_at)  # it imports them
    assert "Other engineers write these files at the same time or later: app/" in seen["app/one.py"]
    assert "def two" in seen["app/both.py"]

    repo = GitRepository(c.projects.workspace(project))
    assert repo.status() == [] and repo.current_branch() == done.branch
    assert all(repo.contains(e.commit_sha) for e in rows(c, Evidence, wf.id))
    package = repo.committed_text("app/__init__.py")
    assert "app/one.py" in package and "app/two.py" in package  # what both wrote was joined
    changed = {t: {f["path"] for f in x.files} for x in rows(c, ChangeSet, wf.id) if (t := x.task_id)}
    task = {t.owned_paths[0]: t.id for t in rows(c, Task, wf.id)}
    assert "app/two.py" not in changed[task["app/one.py"]] and "app/one.py" not in changed[task["app/two.py"]]
    # One was the first. The other was tested again together with it.
    tested = [r.total for r in rows(c, TestRun, wf.id) if r.scope == "task" and r.task_id != task["app/both.py"]]
    assert 2 in tested
    root = c.broker.worktrees(repo.path)
    assert list(root.iterdir()) == [] and "worktree" not in repo._git("worktree", "list", "--porcelain")[10:]
    assert (repo.path / ".venv/Scripts/python.exe").is_file()  # only the links to it were removed


@network
def test_one_after_another_without_the_option(make, provider):  # noqa: F811
    c = make()
    provider.script("EngineeringPlan", plan_for(MODULES).model_dump())
    script(provider, engineer())
    _, wf = begin(c, 1)
    assert wait(c, wf.id).verdict == "VERIFIED"
    runs = engineers(c, wf.id)
    assert not any(overlaps(a, b) for a in runs for b in runs if a is not b)


@network
def test_a_failing_task_is_repaired_while_the_other_one_works(make, provider):  # noqa: F811
    c = make()
    script(provider, engineer(threading.Barrier(2), {**CODE, "app/one.py": "def one():\n    return 5\n"}))
    provider.script("You find the root cause", *[FINISH] * 5)
    cause = {"root_cause": "The value is wrong", "fault": "implementation", "files": ["app/one.py"]}
    cause["fix_instructions"] = "Return 1 instead of 5"
    provider.script("Diagnosis", *[cause] * 5)
    _, wf = begin(c, 2)
    assert wait(c, wf.id).verdict == "VERIFIED"
    tasks = {t.owned_paths[0]: t for t in rows(c, Task, wf.id)}
    assert tasks["app/one.py"].attempts >= 1 and tasks["app/both.py"].state == TaskState.COMPLETED


@network
def test_pause_and_resume(make, provider):  # noqa: F811
    c, meet, go = make(), threading.Barrier(3), threading.Event()
    answer = engineer()

    def waiting(request):
        if not go.is_set() and sum(m.role == "assistant" for m in request.messages) == 0:
            meet.wait(60)
            go.wait(60)
        return answer(request)

    script(provider, waiting)
    _, wf = begin(c, 2)
    meet.wait(120)  # both are at work
    c.workflows.pause(wf.id)
    go.set()
    wait(c, wf.id, "PAUSED")
    states = {t.owned_paths[0]: t.state for t in rows(c, Task, wf.id)}
    assert states["app/one.py"] == states["app/two.py"] == TaskState.REVIEW_REQUIRED
    c.workflows.resume(wf.id)
    assert wait(c, wf.id).verdict == "VERIFIED"
    assert len(engineers(c, wf.id)) == 3  # nothing was written twice


@network
def test_cancel_stops_everybody_and_leaves_nothing(make, provider):  # noqa: F811
    c = make()
    meet = threading.Barrier(3)

    def endless(request):
        if all(m.role != "assistant" for m in request.messages):
            meet.wait(60)
        time.sleep(0.5)
        return engineer()(request)

    script(provider, endless)
    project, wf = begin(c, 2)
    meet.wait(120)
    c.workflows.cancel(wf.id)
    assert wait(c, wf.id).status == "CANCELLED"
    assert list(c.broker.worktrees(c.projects.workspace(project)).iterdir()) == []
    c.projects.delete(project.id)
    assert not c.broker.worktrees(c.projects.workspace(project)).exists()


def test_a_task_waits_only_for_what_it_imports():
    plan = plan_for([*MODULES, module("app/three.py"), module("app/__init__.py")], parallel=True)
    waits = {t.files[0]: [plan.tasks[int(k[1:]) - 1].files[0] for k in t.depends_on] for t in plan.tasks}
    assert sorted(waits.pop("app/both.py")) == ["app/one.py", "app/two.py"]
    assert set(waits.values().__iter__().__next__()) == set() and not any(waits.values())
    circle = [module("app/a.py", "app/b.py"), module("app/b.py", "app/a.py")]
    assert sum(len(t.depends_on) for t in plan_for(circle, parallel=True).tasks) == 1


def test_conflicts_keep_the_version_of_the_owner(tmp_path):
    main = GitRepository(tmp_path / "main")
    main.path.mkdir()
    main.init()
    for name in ("mine.txt", "theirs.txt"):
        (main.path / name).write_text("old\n")
    main.commit_all("start")
    other = main.add_worktree(tmp_path / "other")
    for repo, text in ((main, "main\n"), (other, "other\n")):
        for name in ("mine.txt", "theirs.txt"):
            (repo.path / name).write_text(text)
        repo.commit_all(text)
    assert other.take_over(main.head(), lambda p: p == "mine.txt") == ["mine.txt", "theirs.txt"]
    assert (other.path / "mine.txt").read_text() == "other\n" and (other.path / "theirs.txt").read_text() == "main\n"
    main.fast_forward(other.head())
    assert main.head() == other.head() and main.status() == []


def test_only_calls_to_the_same_model_run_together():
    scheduler, inside = InferenceScheduler(3), []
    leave = threading.Event()

    def use(model, local=True):
        with scheduler.slot(model, model, 10, lambda: False, local):
            inside.append(model)
            leave.wait(10)

    for args in (("a",), ("a",), ("cloud", False), ("b",)):
        threading.Thread(target=use, args=args).start()
        time.sleep(0.1)
    time.sleep(0.4)
    assert inside == ["a", "a", "cloud"]
    with pytest.raises(OperationCancelled), scheduler.slot("a", "a", 10, lambda: True):
        pass
    leave.set()
    end = time.monotonic() + 5
    while "b" not in inside and time.monotonic() < end:
        time.sleep(0.05)
    assert inside[-1] == "b"


@network
def test_a_package_is_installed_for_everybody(make, provider):  # noqa: F811
    """One agent installs it in the project. The code of another one, in a container of its own, can use it."""
    c = make()
    meet, tried = threading.Barrier(2), threading.Event()
    base = engineer(meet, {**CODE, "app/two.py": "import iniconfig, colorama\n\n\ndef two():\n    return 2\n"})

    def answer(request):
        file = own_file(request, "Files your task owns: ")
        called = [k.name for m in request.messages for k in (m.tool_calls or [])]
        if file == "app/two.py" and called and "run_command" not in called:
            tried.set()
            return call("run_command", command="pip install colorama six")
        return base(request) if "run_command" not in called else after(request, called)

    def after(request, called):
        if called[-1] == "run_command":
            return call("write_file", path=own_file(request, "Unit test file: "), content=UNIT["app/two.py"])
        return FINISH

    script(provider, answer)
    project, wf = begin(c, 2)
    assert wait(c, wf.id).verdict == "VERIFIED"
    assert tried.is_set()
    declared = (c.projects.workspace(project) / "pyproject.toml").read_text()
    assert "six" in declared
    with c.db.session() as s:
        assert s.scalar(select(Task.state).where(Task.workflow_id == wf.id, Task.title == "Implement app/two.py"))
