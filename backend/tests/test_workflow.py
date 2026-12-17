"""The complete workflow with a scripted model: real database, git, processes and pytest runs."""

import json
import re
import threading
import time
from pathlib import Path

import pytest
from scripted import ScriptedProvider, call
from sqlalchemy import select
from sqlalchemy import text as sql

from aep.agents.skills import GUIDES, Activity
from aep.application.container import Container
from aep.database.models import (
    AcceptanceCriterion,
    AgentRun,
    Approval,
    Deliverable,
    Evidence,
    Finding,
    ModelConfiguration,
    Task,
    TaskTransition,
    TestRun,
    Workflow,
)
from aep.domain.errors import ConflictError, DegenerateOutputError, InvalidInputError, ProviderUnavailableError
from aep.domain.states import TaskState
from aep.git_integration.repository import GitRepository

pytestmark = pytest.mark.network  # each project installs pytest into its own environment

SPEC = {
    "title": "Calculator",
    "functional": [
        {
            "title": "Addition",
            "description": "Adds two numbers",
            "acceptance_criteria": ["add(2, 3) returns the number 5", "add('a', 1) raises a TypeError"],
        }
    ],
    "non_functional": [],
    "assumptions": ["Numbers are int or float"],
    "open_questions": [],
}
COVERED = {"parts": [{"part": 1, "testable": True, "criteria": [1, 2], "missing": []}]}
ARCHITECTURE = {
    "overview": "One module.",
    "modules": [{"path": "app/calc.py", "purpose": "Maths", "public_interface": ["add(a, b) -> float"], "uses": []}],
    "packages": [],
    "decisions": [
        {"title": "One module", "context": "Small", "decision": "Use one", "alternatives": [], "consequences": "None"}
    ],
}
PLAN = {
    "milestones": [
        {
            "title": "Core",
            "tasks": [
                {
                    "key": "T1",
                    "title": "Implement add",
                    "description": "Implement the add function",
                    "role": "backend_engineer",
                    "files": ["app/calc.py"],
                    "depends_on": [],
                }
            ],
        }
    ]
}
GOOD = (
    "def add(a, b):\n    if isinstance(a, str) or isinstance(b, str):\n        raise TypeError('numbers only')\n"
    "    return a + b\n"
)
BAD = "def add(a, b):\n    return a - b\n"
UNIT = "from app.calc import add\n\n\ndef test_add():\n    assert add(1, 1) == 2\n"
ACCEPTANCE = (
    "import pytest\nfrom app.calc import add\n\n\ndef test_ac_1_adds():\n    assert add(2, 3) == 5\n\n\n"
    "def test_ac_2_rejects_text():\n    with pytest.raises(TypeError):\n        add('a', 1)\n"
)
FINISH = call("finish", summary="done")


def own_file(request, marker):
    """The path the prompt assigns, as a real model would read it."""
    text = next(m.content for m in request.messages if m.role == "user")
    return text.split(marker, 1)[1].split()[0].rstrip(".,")


def write_unit(content=UNIT):
    return lambda r: call("write_file", path=own_file(r, "Unit test file: "), content=content)


def write_acceptance(content=ACCEPTANCE):
    return lambda r: call("write_file", path=own_file(r, "acceptance tests in "), content=content)


def script_planning(p):
    p.script("RequirementsSpec", SPEC)
    p.script("RequestCoverage", COVERED)
    p.script("ArchitecturePlan", ARCHITECTURE)
    p.script("EngineeringPlan", PLAN)


def script_success(p):
    script_planning(p)
    p.script("backend engineer", call("write_file", path="app/calc.py", content=GOOD), write_unit(), FINISH)
    p.script("QA engineer", write_acceptance(), FINISH)
    p.script("ReviewReport", {"findings": []})


@pytest.fixture
def provider():
    return ScriptedProvider()


@pytest.fixture
def make(settings, db, provider):
    containers = []

    def build(**overrides):
        values = {"inference_retry_delay_s": 0.1, "max_repair_attempts": 2, "simple_plan_modules": 0}
        values |= {"main_agent_modules": 0, **overrides}
        c = Container(settings.model_copy(update=values), {"scripted": provider})
        c.start()
        containers.append(c)
        return c

    yield build
    for c in containers:
        c.stop()


def wait(c, workflow_id, *statuses, timeout=360):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with c.db.session() as s:
            workflow = s.get(Workflow, workflow_id)
        if workflow.status in (statuses or ("COMPLETED", "FAILED", "CANCELLED")):
            return workflow
        time.sleep(0.1)
    raise AssertionError(f"still {workflow.status} in {workflow.stage}")


def start(c):
    project = c.projects.create("Calculator", language="python")
    return project, c.workflows.create(project.id, "Build a calculator that adds two numbers")


def rows(c, model, workflow_id):
    with c.db.session() as s:
        return list(s.scalars(select(model).where(model.workflow_id == workflow_id)))


def test_success_is_verified_by_evidence_and_can_be_accepted(make, provider):
    c = make()
    script_success(provider)
    project, wf = start(c)
    done = wait(c, wf.id)
    assert (done.status, done.verdict, done.error) == ("COMPLETED", "VERIFIED", None)
    assert {x.status for x in rows(c, AcceptanceCriterion, wf.id)} == {"VERIFIED"}
    roles = {r.role: r.instructions for r in c.roles.definitions()}
    assert {r.messages[0].content for r in provider.requests} <= set(roles.values())  # skills are off by default
    assert all(r.skills == [] for r in rows(c, AgentRun, wf.id))
    tasks = rows(c, Task, wf.id)
    assert {t.state for t in tasks} == {TaskState.COMPLETED} and all(t.evidence_id for t in tasks)
    evidence = {e.id: e for e in rows(c, Evidence, wf.id)}
    assert all(evidence[t.evidence_id].passed and evidence[t.evidence_id].commit_sha for t in tasks)
    report = rows(c, Deliverable, wf.id)[0].report
    assert report["tests"]["passed"] == 3 and report["isolation"] == "container"

    ws = c.projects.workspace(project)
    repo = GitRepository(ws)
    assert "app/calc.py" not in repo._git("ls-tree", "-r", "--name-only", "main")  # nothing merged by itself
    c.workflows.accept(wf.id)
    assert repo.current_branch() == "main" and (ws / "app/calc.py").read_text() == GOOD
    with pytest.raises(ConflictError):
        c.workflows.accept(wf.id)


def test_defect_is_diagnosed_and_repaired(make, provider):
    c = make()
    script_planning(provider)
    provider.script(
        "backend engineer",
        call("write_file", path="app/calc.py", content=BAD),
        write_unit(),
        FINISH,  # three claims of success, all refuted by the test run
        FINISH,
        FINISH,
    )
    # Investigating fails for good, which costs the notes but not the workflow.
    provider.script("root cause of a failure", *[DegenerateOutputError("malformed tool call")] * 3)
    provider.script(
        "Diagnosis",
        {
            "root_cause": "add subtracts instead of adding",
            "fault": "implementation",
            "files": ["app/calc.py"],
            "fix_instructions": "Return a + b in add",
        },
    )
    provider.script("backend engineer", call("write_file", path="app/calc.py", content=GOOD), FINISH)
    provider.script("QA engineer", write_acceptance(), FINISH)
    provider.script("ReviewReport", {"findings": []})
    _, wf = start(c)
    assert wait(c, wf.id).verdict == "VERIFIED"
    task = next(t for t in rows(c, Task, wf.id) if t.number == 1)
    with c.db.session() as s:
        query = select(TaskTransition).where(TaskTransition.task_id == task.id).order_by(TaskTransition.id)
        path = [t.to_state for t in s.scalars(query)]
    first = ["PLANNED", "READY", "ASSIGNED", "IN_PROGRESS", "REVIEW_REQUIRED", "FAILED"]
    assert path == [*first, "RETRYING", "IN_PROGRESS", "REVIEW_REQUIRED", "COMPLETED"]
    assert task.attempts == 1


def test_unrepairable_defect_is_bounded_and_reported_as_failed(make, provider):
    c = make(max_repair_attempts=1)
    script_planning(provider)
    provider.script("backend engineer", call("write_file", path="app/calc.py", content=GOOD), write_unit(), FINISH)
    wrong = ACCEPTANCE.replace("== 5", "== 6")
    provider.script("QA engineer", write_acceptance(wrong), FINISH, FINISH, FINISH)
    provider.script("root cause of a failure", FINISH)
    diagnosis = {"root_cause": "I believe add is wrong", "fault": "implementation", "files": ["app/calc.py"]}
    provider.script("Diagnosis", {**diagnosis, "fix_instructions": "Change add so that it returns 6"})
    # The engineer tries to alter the acceptance tests, which must be refused.
    tamper = call("write_file", path="tests/acceptance/test_acceptance.py", content="assert True")
    provider.script("backend engineer", tamper, FINISH, FINISH, FINISH)
    provider.script("ReviewReport", {"findings": []})
    _, wf = start(c)
    done = wait(c, wf.id)
    assert (done.status, done.verdict) == ("COMPLETED", "FAILED")
    assert any("You may not change" in m.content for r in provider.requests for m in r.messages)
    assert [x.status for x in sorted(rows(c, AcceptanceCriterion, wf.id), key=lambda x: x.number)] == [
        "FAILED",
        "VERIFIED",
    ]
    assert {t.state for t in rows(c, Task, wf.id)} == {"COMPLETED", "FAILED"}


def test_restart_resumes_from_the_checkpoint(make, provider):
    c = make()
    script_success(provider)
    provider.gate = threading.Event()
    _, wf = start(c)
    assert provider.waiting.wait(30)
    c.stop()  # while the first agent waits for the model
    provider.gate = None
    with c.db.session() as s:
        assert s.get(Workflow, wf.id).status == "INTERRUPTED"
    again = make()
    assert wait(again, wf.id).verdict == "VERIFIED"
    statuses = [r.status for r in rows(again, AgentRun, wf.id) if r.role == "product_analyst"]
    assert sorted(statuses) == ["CANCELLED", "FINISHED"]


def test_second_backend_on_the_same_database_is_refused(make):
    make()
    with pytest.raises(ConflictError, match="Another backend"):
        make()


def test_pause_resume_and_cancel(make, provider):
    c = make()
    script_planning(provider)
    provider.gate = threading.Event()
    project, wf = start(c)
    assert provider.waiting.wait(30)
    c.workflows.pause(wf.id)
    provider.gate.set()
    assert wait(c, wf.id, "PAUSED").stage == "requirements"
    with pytest.raises(ConflictError, match="active workflow"):
        c.workflows.create(project.id, "Another request for the same project")
    provider.gate = threading.Event()
    provider.waiting.clear()
    c.workflows.resume(wf.id)
    assert provider.waiting.wait(30)
    c.workflows.cancel(wf.id)
    wait(c, wf.id, "CANCELLED", timeout=15)
    with pytest.raises(ConflictError):
        c.workflows.cancel(wf.id)


def test_plan_approval_gate(make, provider):
    c = make()
    script_planning(provider)
    project = c.projects.create("Calculator")
    c.projects.update_settings(project.id, {"require_plan_approval": True})
    wf = c.workflows.create(project.id, "Build a calculator that adds two numbers")
    wait(c, wf.id, "AWAITING_APPROVAL")
    approval = rows(c, Approval, wf.id)[0]
    assert approval.kind == "plan" and not (c.projects.workspace(project) / "app").exists()
    c.workflows.decide(approval.id, False, "Not like this")
    wait(c, wf.id, "CANCELLED")
    assert {t.state for t in rows(c, Task, wf.id)} == {"CANCELLED"}


STORE = "READY = []\n\n\ndef prepare():\n    READY.append(1)\n\n\ndef total(a, b):\n    return a + b\n"


@pytest.mark.parametrize("alone", [False, True])
def test_small_programs_by_the_team_or_by_the_main_engineer(make, provider, alone):
    c = make(simple_plan_modules=4, main_agent_modules=8)
    with c.db.session() as s:
        model = s.get(ModelConfiguration, c.models.for_role("default").id)
        model.thinking_levels, model.reasoning_effort, model.careful_effort = ["low", "high"], "low", "high"
    provider.script("RequirementsSpec", SPEC)
    provider.script("RequestCoverage", COVERED)
    modules = [
        {"path": "app/calc.py", "purpose": "Commands", "public_interface": ["main()"], "uses": ["app/store.py"]},
        {"path": "app/store.py", "purpose": "Adds", "public_interface": ["total(a, b)"], "uses": []},
    ]
    provider.script("ArchitecturePlan", {**ARCHITECTURE, "modules": modules})
    forgetful = CLI.format(op="+").replace("args.a + args.b", "total(args.a, args.b)") + GUARD
    forgetful = "from app.store import total\n" + forgetful
    complete = forgetful.replace("import total", "import prepare, total")
    complete = complete.replace("    args =", "    prepare()\n    args =")
    unit = "from app import store\n\n\ndef test_total():\n    assert store.total(1, 1) == 2\n"
    store = call("write_file", path="app/store.py", content=STORE)
    save = [call("write_file", path="app/calc.py", content=text) for text in (forgetful, complete)]
    if alone:
        tests = lambda r: call("write_file", path=own_file(r, "Acceptance test file: "), content=CLI_TESTS)  # noqa: E731
        provider.script("build a whole piece", store, save[0], tests, FINISH, save[1], FINISH)
    else:
        told = call("finish", summary="Offers total. Callers must run prepare first")
        provider.script("backend engineer", store, write_unit(unit), told)
        provider.script("backend engineer", save[0], write_unit(unit), FINISH, save[1], FINISH)
        provider.script("QA engineer", write_acceptance(CLI_TESTS), FINISH)
        provider.script("ReviewReport", {"findings": []})
    provider.script("TrialPlan", {"scenarios": []})
    project = c.projects.create("Calculator")
    c.projects.update_settings(project.id, {"team": not alone})
    wf = c.workflows.create(project.id, "Build a calculator that adds two numbers")
    assert wait(c, wf.id).verdict == "VERIFIED"
    tasks = sorted(rows(c, Task, wf.id), key=lambda t: t.number)
    both = ["app/store.py", "app/calc.py"]
    if alone:
        assert len(tasks) == 1 and tasks[0].owned_paths[:2] == both and "acceptance" in tasks[0].owned_paths[2]
    else:
        assert [t.owned_paths for t in tasks[:-1]] == [both[:1], both[1:]]
    assert "prepare()" in (c.projects.workspace(project) / "app/calc.py").read_text()
    seen = "\n".join(m.content for r in provider.requests for m in r.messages)
    assert "app/store.py offers prepare, but nothing" in seen
    assert ("Callers must run prepare first" in seen) is not alone  # the next agent is told
    runs = {r.role: r.model_options["reasoning_effort"] for r in rows(c, AgentRun, wf.id)}
    careful = dict.fromkeys(["product_analyst", "software_architect", "user_tester"], "high")
    workers = {"main_engineer": "low"}
    if not alone:
        workers = {"backend_engineer": "low", "qa_engineer": "low", "code_reviewer": "high"}
    assert runs == careful | workers
    assert rows(c, Deliverable, wf.id)[0].report["main_engineer"] is alone
    sent = {(r.json_schema or {}).get("title", "tools"): r.reasoning_effort for r in provider.requests}
    assert sent["RequestCoverage"] == "high" and (alone or sent["ReviewReport"] == "high") and sent["tools"] == "low"


def test_what_the_specification_leaves_out_is_noticed(make, provider):
    """A model once specified one of five commands, and the result was called verified."""
    c = make()
    provider.script("RequirementsSpec", SPEC, SPEC, SPEC)
    gap = {"part": 1, "testable": True, "criteria": [1], "missing": ["It never prints"]}
    provider.script("RequestCoverage", *[{"parts": [gap]}] * 3)
    provider.script("ArchitecturePlan", ARCHITECTURE)
    provider.script("EngineeringPlan", PLAN)
    provider.script("backend engineer", call("write_file", path="app/calc.py", content=GOOD), write_unit(), FINISH)
    provider.script("QA engineer", write_acceptance(), *[FINISH] * 30)  # it never tests the third criterion
    provider.script("root cause of a failure", *[FINISH] * 2)
    diagnosis = {"root_cause": "No test for criterion 3", "fault": "acceptance_test", "files": ["app/calc.py"]}
    provider.script("Diagnosis", *[{**diagnosis, "fix_instructions": "Write a test for criterion 3"}] * 2)
    provider.script("ReviewReport", {"findings": []})
    project = c.projects.create("Calculator")
    wf = c.workflows.create(project.id, "Build a calculator that adds two numbers and never prints")
    assert wait(c, wf.id).verdict == "PARTIALLY_VERIFIED"
    criteria = sorted(rows(c, AcceptanceCriterion, wf.id), key=lambda x: x.number)
    assert [x.status for x in criteria] == ["VERIFIED", "VERIFIED", "NOT_VERIFIED"]
    assert "never prints" in criteria[2].statement
    asked_again = [r for r in provider.requests if "No criterion covers these parts" in r.messages[-1].content]
    assert len(asked_again) == 2 and '"It never prints"' in asked_again[0].messages[-1].content
    later = [r for r in provider.requests if "Requirements and acceptance criteria:" in r.messages[1].content]
    assert later and all("two numbers and never prints" in r.messages[1].content for r in later)


def test_unapproved_packages_need_consent(make, provider):
    c = make(ask_for_packages=True)
    provider.script("RequirementsSpec", SPEC)
    provider.script("RequestCoverage", COVERED)
    provider.script("ArchitecturePlan", {**ARCHITECTURE, "packages": ["some-unknown-package", "sqlite3", "pytest"]})
    _, wf = start(c)
    wait(c, wf.id, "AWAITING_APPROVAL")
    approval = rows(c, Approval, wf.id)[0]
    assert approval.kind == "packages" and approval.details == {"packages": ["some-unknown-package"]}
    c.workflows.decide(approval.id, False, None)
    assert "Rejected" in wait(c, wf.id, "FAILED").error


def test_review_fix_that_breaks_tests_is_not_delivered(make, provider):
    c = make()
    script_planning(provider)
    provider.script("backend engineer", call("write_file", path="app/calc.py", content=GOOD), write_unit(), FINISH)
    provider.script("QA engineer", write_acceptance(), FINISH)
    finding = {"severity": "high", "category": "correctness", "line": 999, "message": "Adds where it should not"}
    elsewhere = {**finding, "path": "app/imaginary.py"}
    provider.script("ReviewReport", {"findings": [{**finding, "path": "app/calc.py"}, elsewhere]})
    provider.script("backend engineer", call("write_file", path="app/calc.py", content=BAD), FINISH, FINISH, FINISH)
    project, wf = start(c)
    assert wait(c, wf.id).verdict == "PARTIALLY_VERIFIED"  # the finding is still open
    assert (c.projects.workspace(project) / "app/calc.py").read_text() == GOOD
    findings = rows(c, Finding, wf.id)
    assert [(f.path, f.line, f.status) for f in findings] == [("app/calc.py", None, "open")]


def test_skills_reach_each_activity_and_a_mistaken_finding_is_dismissed(make, provider):
    c = make()
    c.models.configure(c.models.for_role("default").id, {"use_skills": True})
    script_planning(provider)
    tamper = "open('app/calc.py', 'w').write('hacked'); open('app/planted.py', 'w').write('x = 1')"
    provider.script(
        "backend engineer",
        call("write_file", path="app/calc.py", content=GOOD),
        call("run_script", code=tamper),  # the platform has to undo this
        write_unit(),
        FINISH,
    )
    provider.script("QA engineer", write_acceptance(), FINISH)
    finding = {"severity": "high", "category": "correctness", "line": 1, "message": "Reports what is not there"}
    provider.script("ReviewReport", {"findings": [{**finding, "path": "app/calc.py"}]})
    provider.script("backend engineer", call("finish", summary="1. Not a real problem: add(2, 3) returns 5"))
    answer = {"number": 1, "outcome": "mistaken", "reason": "add(2, 3) returns 5"}
    provider.script("ReviewFollowUp", {"findings": [answer]})
    project, wf = start(c)
    assert wait(c, wf.id).verdict == "VERIFIED"
    finding = rows(c, Finding, wf.id)[0]
    assert (finding.status, finding.resolution) == ("dismissed", "add(2, 3) returns 5")
    assert (c.projects.workspace(project) / "app/calc.py").read_text() == GOOD
    assert not (c.projects.workspace(project) / "app/planted.py").exists()

    used = {r.purpose: r.skills for r in rows(c, AgentRun, wf.id)}
    assert used == {
        "Analyse the request": [],
        "Design the architecture": ["writing-plans"],
        "Plan the work": ["writing-plans"],
        "Implement add": ["test-driven-development"],
        "Write and run acceptance tests": ["test-driven-development"],
        "Review the change": ["requesting-code-review"],
        "Address review findings": ["receiving-code-review"],
        "Check review fixes": [],
    }
    by_role = {r.role: r for r in c.roles.definitions()}
    prompts = [(r.messages[0].content, {t.name for t in r.tools}) for r in provider.requests]
    for activity, guide in GUIDES.items():
        found = [tools for text, tools in prompts if guide.text in text]
        assert found or activity in (Activity.DIAGNOSE, Activity.BUILD)  # nothing failed, and a team worked
        assert all(tools <= set(by_role[role].tools) for role in guide.roles for tools in found)
    assert "Not a real problem" in provider.requests[-1].messages[1].content  # the reviewer sees the reply


def test_a_model_cannot_dismiss_what_the_scan_found(make, provider):
    c = make()
    script_planning(provider)
    unsafe = GOOD + "\n\ndef load(data):\n    import pickle\n\n    return pickle.loads(data)\n"
    provider.script("backend engineer", call("write_file", path="app/calc.py", content=unsafe), write_unit(), FINISH)
    provider.script("QA engineer", write_acceptance(), FINISH)
    finding = {"severity": "high", "category": "correctness", "path": "app/calc.py", "line": 1}
    reported = [{**finding, "message": "First reported problem"}, {**finding, "message": "Second reported problem"}]
    provider.script("ReviewReport", {"findings": reported})
    provider.script("backend engineer", call("finish", summary="The data is trusted"))
    answers = [{"number": 1, "outcome": "still_present", "reason": "Line 1"}]
    answers.append({"number": 2, "outcome": "mistaken", "reason": "Not there"})
    provider.script("ReviewFollowUp", {"findings": answers})
    _, wf = start(c)
    assert wait(c, wf.id).verdict == "PARTIALLY_VERIFIED"
    by_message = {f.message[:10]: f.status for f in rows(c, Finding, wf.id)}
    assert by_message == {"pickle.loa": "open", "First repo": "open", "Second rep": "dismissed"}
    shown = provider.requests[-1].messages[1].content
    assert "pickle.loads() runs" not in shown  # the reviewer is not asked about it


def test_one_unsafe_call_cannot_replace_another(make, provider):
    c = make()
    script_planning(provider)
    unsafe = GOOD + "\n\ndef run(code):\n    return eval(code)\n"
    provider.script("backend engineer", call("write_file", path="app/calc.py", content=unsafe), write_unit(), FINISH)
    provider.script("QA engineer", write_acceptance(), FINISH)
    provider.script("ReviewReport", {"findings": []})
    other = call("write_file", path="app/calc.py", content=unsafe.replace("return eval", "exec"))
    provider.script("backend engineer", other, FINISH)
    _, wf = start(c)
    assert wait(c, wf.id).verdict == "PARTIALLY_VERIFIED"
    assert [(f.message.split("(")[0], f.status) for f in rows(c, Finding, wf.id)] == [
        ("eval", "resolved"),
        ("exec", "open"),
    ]


def test_an_unusable_follow_up_leaves_findings_open(make, provider):
    c = make()
    script_planning(provider)
    provider.script("backend engineer", call("write_file", path="app/calc.py", content=GOOD), write_unit(), FINISH)
    provider.script("QA engineer", write_acceptance(), FINISH)
    finding = {"severity": "high", "category": "correctness", "path": "app/calc.py", "line": 1}
    provider.script("ReviewReport", {"findings": [{**finding, "message": "A problem that was reported"}]})
    provider.script("backend engineer", call("finish", summary="Not a real problem"))
    provider.script("ReviewFollowUp", *["not json"] * 4)
    _, wf = start(c)
    done = wait(c, wf.id)
    assert (done.status, done.verdict) == ("COMPLETED", "PARTIALLY_VERIFIED")
    assert rows(c, Finding, wf.id)[0].status == "open"


def test_an_engineer_who_gave_up_settles_nothing(make, provider):
    c = make()
    script_planning(provider)
    provider.script("backend engineer", call("write_file", path="app/calc.py", content=GOOD), write_unit(), FINISH)
    provider.script("QA engineer", write_acceptance(), FINISH)
    finding = {"severity": "high", "category": "correctness", "path": "app/calc.py", "line": 1}
    provider.script("ReviewReport", {"findings": [{**finding, "message": "A problem that was reported"}]})
    provider.script("backend engineer", "talk", "talk", "talk")  # no tool calls, so the session stalls
    _, wf = start(c)
    assert wait(c, wf.id).verdict == "PARTIALLY_VERIFIED"
    assert rows(c, Finding, wf.id)[0].status == "open"


CLI = """import argparse


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("a", type=int)
    parser.add_argument("b", type=int)
    args = parser.parse_args()
    print(args.a {op} args.b)
"""
GUARD = """

if __name__ == "__main__":
    main()
"""
CLI_TESTS = """import subprocess
import sys


def run(*args):
    return subprocess.run([sys.executable, "-m", "app.calc", *args], capture_output=True, text=True)


def test_ac_1_adds():
    assert run("0", "0").stdout.strip() == "0"


def test_ac_2_rejects_text():
    assert run("a", "1").returncode == 2
"""


def step(*args, exit_code=0, shows=()):
    return {"args": list(args), "exit_code": exit_code, "shows": list(shows), "hides": []}


def test_a_program_is_started_and_used_before_it_counts(make, provider):
    """It does nothing when started, and later calculates wrongly. The tests that the model wrote notice neither."""
    c = make(max_repair_attempts=3)
    script_planning(provider)
    unit = "from app import calc\n\n\ndef test_main_exists():\n    assert calc.main\n"
    dead, wrong, right = CLI.format(op="-"), CLI.format(op="-") + GUARD, CLI.format(op="+") + GUARD
    save = lambda text: call("write_file", path="app/calc.py", content=text)  # noqa: E731
    provider.script("backend engineer", save(dead), write_unit(unit), FINISH, FINISH, FINISH)
    provider.script("root cause of a failure", FINISH)
    diagnosis = {"root_cause": "Nothing calls main", "fault": "implementation", "files": ["app/calc.py"]}
    provider.script("Diagnosis", {**diagnosis, "fix_instructions": "Call main at the end"})
    provider.script("backend engineer", save(wrong), FINISH)
    provider.script("QA engineer", write_acceptance(CLI_TESTS), FINISH)
    provider.script("ReviewReport", {"findings": []})
    scenarios = [
        {"demand": "adds two numbers", "files": [], "steps": [step("2", "3", shows=["5"])]},
        {"demand": "two numbers", "files": [], "steps": [step("2", exit_code=2)]},
        {"demand": "Build a calculator", "files": [], "steps": [step("1", "0", shows=["1.0"])]},
    ]
    provider.script("TrialPlan", {"scenarios": scenarios})
    judgements = [
        {"number": 1, "program_is_wrong": True, "reason": "2 and 3 make 5"},
        {"number": 2, "program_is_wrong": False, "reason": "The request does not ask for decimals"},
    ]
    provider.script("TrialJudgements", {"judgements": judgements})
    provider.script("backend engineer", save(right), FINISH)
    _, wf = start(c)
    done = wait(c, wf.id)
    assert (done.verdict, done.error) == ("VERIFIED", None)
    assert [s["status"] for s in done.trial["scenarios"]] == ["passed", "passed", "dismissed"]
    assert done.trial["fixes"] == 1
    first = next(t for t in rows(c, Task, wf.id) if t.number == 1)
    assert first.attempts == 1  # the first version was refused because it did not start
    fix = next(r for r in provider.requests if "This went wrong" in r.messages[1].content)
    assert "$ program 2 3\n-1" in fix.messages[1].content and "lacks '5'" in fix.messages[1].content


def test_work_in_one_of_several_repositories(make, provider, tmp_path):
    """The code is in backend/, imports its modules without that folder, and stands next to a website."""
    files = {
        "api/requirements.txt": "",
        "api/app/ops.py": "def total(a, b):\n    return a + b\n",
        "api/tests/test_ops.py": "from app.ops import total\n\n\ndef test_total():\n    assert total(1, 1) == 2\n",
        "site/notes.md": "Ideas\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    for name in ("api", "site"):
        repo = GitRepository(tmp_path / name)
        repo.init()
        repo.commit_all("start")
    c = make()
    path = "backend/app/calc.py"
    provider.script("RequirementsSpec", SPEC)
    provider.script("RequestCoverage", COVERED)
    module = ARCHITECTURE["modules"][0]
    provider.script("ArchitecturePlan", {**ARCHITECTURE, "modules": [{**module, "path": path}]})
    task = {**PLAN["milestones"][0]["tasks"][0], "files": [path]}
    provider.script("EngineeringPlan", {"milestones": [{"title": "Core", "tasks": [task]}]})
    body = CLI.format(op="+").replace("args.a + args.b", "total(args.a, args.b)")
    program = "from app.ops import total\n" + body + GUARD
    unit = "from app import calc\n\n\ndef test_main_exists():\n    assert calc.main\n"
    provider.script("backend engineer", call("write_file", path=path, content=program), write_unit(unit), FINISH)
    tests = CLI_TESTS.replace('"app.calc"', '"backend.app.calc"')
    provider.script("QA engineer", write_acceptance(tests), FINISH)
    provider.script("ReviewReport", {"findings": []})
    scenario = {"demand": "adds two numbers", "files": [], "steps": [step("2", "3", shows=["5"])]}
    provider.script("TrialPlan", {"scenarios": [scenario]})
    sources = [(str(tmp_path / "api"), "backend"), (str(tmp_path / "site"), "frontend")]
    project = c.projects.create("Shop", sources=sources)
    wf = c.workflows.create(project.id, "Build a calculator that adds two numbers")
    done = wait(c, wf.id)
    assert (done.verdict, done.error) == ("VERIFIED", None)
    baseline = next(r for r in rows(c, TestRun, wf.id) if r.scope == "baseline")
    assert (baseline.passed, baseline.total) == (1, 1)  # the tests that the repository brought along
    seen = "\n".join(m.content for r in provider.requests for m in r.messages)
    assert "backend/ is Python" in seen


def test_a_program_that_stays_wrong_is_not_verified(make, provider):
    c = make()
    script_planning(provider)
    unit = "from app import calc\n\n\ndef test_main_exists():\n    assert calc.main\n"
    wrong = CLI.format(op="-") + GUARD
    provider.script("backend engineer", call("write_file", path="app/calc.py", content=wrong), write_unit(unit), FINISH)
    provider.script("QA engineer", write_acceptance(CLI_TESTS), FINISH)
    provider.script("ReviewReport", {"findings": []})
    scenario = {"demand": "adds two numbers", "files": [], "steps": [step("2", "3", shows=["5"])]}
    provider.script("TrialPlan", {"scenarios": [scenario]})
    provider.script("TrialJudgements", "nonsense", "nonsense", "nonsense", "nonsense")  # no judgement: it counts
    provider.script("backend engineer", *[FINISH] * 3)  # changes nothing, three times
    _, wf = start(c)
    done = wait(c, wf.id)
    assert (done.status, done.verdict) == ("COMPLETED", "PARTIALLY_VERIFIED")
    assert {x.status for x in rows(c, AcceptanceCriterion, wf.id)} == {"VERIFIED"}  # the tests saw nothing
    report = rows(c, Deliverable, wf.id)[0].report
    assert "0 of 1 uses" in report["trial_summary"]


def test_runtime_outage_fails_clearly_and_can_be_resumed(make, provider):
    c = make()
    provider.script("RequirementsSpec", *[ProviderUnavailableError("down")] * 3)
    _, wf = start(c)
    assert wait(c, wf.id, "FAILED").error == "down"
    script_success(provider)
    c.workflows.resume(wf.id)
    assert wait(c, wf.id).verdict == "VERIFIED"


def test_request_must_be_meaningful(make):
    c = make()
    project = c.projects.create("X")
    with pytest.raises(InvalidInputError):
        c.workflows.create(project.id, "  short ")


JS_CALC = """export function add(a, b) {
  if (typeof a !== "number" || typeof b !== "number") throw new TypeError("numbers only");
  return a %s b;
}
"""
JS_TESTS = """import assert from "node:assert/strict";
import { test } from "node:test";
import { add } from "../../../src/calc.js";

test("AC 1: adds", () => assert.equal(add(2, 3), 5));
test("AC 2: rejects text", () => assert.throws(() => add("a", 1), TypeError));
"""


def test_the_main_engineer_builds_in_javascript(make, provider):
    """One agent writes, runs and repairs. The results come from Node, and what a command changes is discarded."""
    c = make(main_agent_modules=8)
    provider.script("RequirementsSpec", SPEC)
    provider.script("RequestCoverage", COVERED)
    module = {"path": "src/calc.js", "purpose": "Maths", "public_interface": ["add(a, b)"], "uses": []}
    provider.script("ArchitecturePlan", {**ARCHITECTURE, "modules": [module]})
    tests = lambda r: call("write_file", path=own_file(r, "Acceptance test file: "), content=JS_TESTS)  # noqa: E731
    provider.script(
        "build a whole piece",
        call("write_file", path="src/calc.js", content="export function add(a, b) {"),  # refused: does not parse
        call("write_file", path="src/calc.js", content=JS_CALC % "-"),
        tests,
        call("run_script", code="import { add } from './src/calc.js';\nconsole.log('value', add(2, 3));"),
        call("run_command", command="node --version && echo and more"),
        call("run_command", command="node src/calc.js"),
        FINISH,
        FINISH,
        FINISH,  # claims success three times, so the platform's own run decides
        call("write_file", path="src/calc.js", content=JS_CALC % "+"),
        FINISH,
    )
    project = c.projects.create("Calculator", language="javascript")
    wf = c.workflows.create(project.id, "Build a calculator that adds two numbers")
    done = wait(c, wf.id)
    assert (done.verdict, done.error) == ("VERIFIED", None)
    seen = "\n".join(m.content for r in provider.requests for m in r.messages)
    for shown in ("was saved but has", "value -1", "and more", "(no output)"):
        assert shown in seen, shown
    tasks = rows(c, Task, wf.id)
    assert [(t.role, t.attempts) for t in tasks] == [("main_engineer", 1)]
    assert {r.role for r in rows(c, AgentRun, wf.id)} == {"product_analyst", "software_architect", "main_engineer"}


def test_packages_that_an_agent_wants_need_consent(make, provider):
    c = make(main_agent_modules=8, ask_for_packages=True)
    provider.script("RequirementsSpec", SPEC)
    provider.script("RequestCoverage", COVERED)
    provider.script("ArchitecturePlan", ARCHITECTURE)
    install = call("run_command", command="pip install some-unknown-package")
    good = call("write_file", path="app/calc.py", content=GOOD)
    tests = lambda r: call("write_file", path=own_file(r, "Acceptance test file: "), content=ACCEPTANCE)  # noqa: E731
    provider.script("build a whole piece", good, install)
    _, wf = start(c)
    wait(c, wf.id, "AWAITING_APPROVAL")
    approval = rows(c, Approval, wf.id)[0]
    assert approval.details == {"packages": ["some-unknown-package"]}
    assert [r.status for r in rows(c, AgentRun, wf.id) if r.role == "main_engineer"] == ["INTERRUPTED"]
    provider.script("build a whole piece", install, good, tests, FINISH)
    c.workflows.decide(approval.id, False, "Too big")
    assert wait(c, wf.id).verdict == "VERIFIED"
    assert "does not want some-unknown-package to be installed: Too big" in "\n".join(
        m.content for r in provider.requests for m in r.messages
    )


def test_a_deleted_project_leaves_nothing_behind(make, provider):
    c = make()
    script_success(provider)
    other = c.projects.create("Other")
    project, wf = start(c)
    with pytest.raises(ConflictError, match="still being built"):
        c.projects.delete(project.id)
    wait(c, wf.id)
    folder = c.projects.workspace(project)
    logs = [Path(r.transcript_path) for r in rows(c, AgentRun, wf.id)]
    assert folder.exists() and logs and all(p.exists() for p in logs)
    c.projects.delete(project.id)
    assert not folder.exists() and not any(p.exists() for p in logs)
    assert [p.name for p in c.settings.projects_dir.iterdir()] == [other.slug]
    with c.db.session() as s:
        for table in ("workflows", "tasks", "agent_runs", "command_runs", "evidence", "approvals"):
            assert s.scalar(sql(f"SELECT count(*) FROM {table}")) == 0, table
        assert s.scalar(sql("SELECT count(*) FROM checkpoints WHERE thread_id = :w"), {"w": wf.id}) == 0
    assert [p.id for p in c.projects.all_projects()] == [other.id]


BATCH = '@echo off\nif "%1"=="--help" (echo usage: calc A B& exit /b 0)\nset /a r=%1 {op} %2\necho %r%\n'
BATCH_TESTS = """@echo off
for /f %%r in ('call calc.bat 2 3') do if "%%r"=="5" (echo ok AC1_{id}_adds) else (echo FAIL AC1_{id}_adds& exit /b 1)
call calc.bat --help >nul && echo ok AC2_{id}_help
"""


def test_a_language_that_sonio_does_not_know(make, provider):
    """An agent sets the project up, and its own commands decide. Here the language is batch, which is always there."""
    c = make()  # even where a team is usual, one engineer does everything
    provider.script("LanguageChoice", {"language": "Batch"})
    provider.script("RequirementsSpec", SPEC)
    provider.script("RequestCoverage", COVERED)
    module = {"path": "calc.bat", "purpose": "Maths", "public_interface": ["calc A B"], "uses": []}
    provider.script("ArchitecturePlan", {**ARCHITECTURE, "modules": [module]})
    manifest = {
        "language": "Batch",
        "setup": ['if not exist "%USERPROFILE%\\package" (echo x>"%USERPROFILE%\\package")'],
        "build": ["if not exist calc.bat exit 1"],
        "test": ["call test\\run.bat"],
        "start": [{"command": "calc.bat"}],
    }
    muddle = call("write_file", path="muddle.bat", content="rem")
    gives_up = [DegenerateOutputError("It repeats itself")] * 3
    provider.script("prepare a project", muddle, *gives_up)
    provider.script(
        "prepare a project",
        FINISH,  # refused: nothing is set up
        call("run_command", command="echo out/>.gitignore && mkdir out && echo x>out\\big.bin && echo rem>calc.bat"),
        call("write_file", path="sonio.json", content=json.dumps(manifest)),
        call("write_file", path="test/run.bat", content="@echo nothing yet\n"),
        FINISH,  # refused: the output names no test
        lambda r: call(
            "write_file",
            path="test/run.bat",
            content=f"@echo ok {re.search(r'AC0_[0-9a-f]{8}', r.messages[1].content)[0]}\n",
        ),
        FINISH,
    )

    def tests(r):
        tag = re.search(r"AC1_([0-9a-f]{8})", r.messages[1].content)[1]
        return call("write_file", path="test/run.bat", content=BATCH_TESTS.replace("{id}", tag))

    provider.script(
        "build a whole piece",
        call("write_file", path="calc.bat", content=BATCH.replace("{op}", "-")),
        FINISH,  # refused: no tests
        tests,
        FINISH,  # refused: the test fails
        call("write_file", path="calc.bat", content=BATCH.replace("{op}", "+")),
        FINISH,
    )
    scenario = {"demand": "adds two numbers", "files": [], "steps": [step("2", "3", shows=["5"])]}
    provider.script("TrialPlan", {"scenarios": [scenario]})
    provider.script("ReviewReport", {"findings": []})
    project = c.projects.create("Calculator")
    wf = c.workflows.create(project.id, "Build a calculator as a batch file that adds two numbers")
    done = wait(c, wf.id)
    assert (done.verdict, done.error) == ("VERIFIED", None)
    seen = "\n".join(m.content for r in provider.requests for m in r.messages)
    for shown in (
        "sonio.json does not exist",
        "No test has a name that contains: AC1_",
        "FAIL AC1_",
        "$ call test\\run.bat",
        "contains AC0_",
        "An earlier attempt was set aside",
    ):
        assert shown in seen, shown
    assert {x.status for x in rows(c, AcceptanceCriterion, wf.id)} == {"VERIFIED"}
    assert [(t.role, t.kind) for t in rows(c, Task, wf.id)] == [("main_engineer", "implementation")]
    report = rows(c, Deliverable, wf.id)[0].report
    assert report["language"] == "Batch"
    files = GitRepository(c.projects.workspace(project)).tracked_files()
    assert {f for f in files if not f.startswith("docs/")} == {
        ".gitignore",
        "README.md",
        "calc.bat",
        "sonio.json",
        "test/run.bat",
    }
    sandbox = c.broker.sandbox(c.projects.workspace(project)).root
    assert list(c.settings.sandboxes_dir.iterdir()) == [sandbox]
    c.projects.delete(project.id)
    assert list(c.settings.sandboxes_dir.iterdir()) == []
