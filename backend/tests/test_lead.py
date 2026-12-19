"""A lead agent, the agents it hands tasks to, and the verify agent, with a scripted model.

The platform chooses no technology and runs no test of its own here. What is tested is that the agents get their
tools, work at the same time, have their work merged, and that the report of the verify agent decides.
"""

import threading
import time

import pytest
from scripted import ScriptedProvider, call
from sqlalchemy import select

from aep.application.container import Container
from aep.database.models import (
    AcceptanceCriterion,
    AgentRun,
    ChangeSet,
    Deliverable,
    Event,
    Evidence,
    ModelCall,
    ModelConfiguration,
    Stage,
    Task,
    Workflow,
)
from aep.domain.errors import ConflictError, ProviderUnavailableError
from aep.git_integration.repository import GitRepository
from aep.model_runtime.types import ToolInvocation
from aep.orchestration.lead import read_verification
from aep.orchestration.proof import render_proof
from aep.orchestration.report import render_report
from aep.orchestration.stages import split_into_stages

network = pytest.mark.network
LEAD, VERIFIER = "You lead a piece", "You verify finished software"
BACKEND, FRONTEND = "senior backend engineer", "senior frontend engineer"
ADD = "@echo off\nset /a r=%1 + %2\necho %r%\n"


def says(*lines):
    return call("finish", summary="\n".join(lines))


def write(path, content):
    return call("write_file", path=path, content=content)


def confirms(words):
    """A verify agent that records its judgement of the one criterion there is, and then reports."""
    return call(
        "judge", criterion=1, expected="what the criterion says", observed=words, verdict="confirmed", calls=[]
    ), says(words)


@pytest.fixture
def provider():
    return ScriptedProvider()


@pytest.fixture
def make(settings, db, provider):
    containers = []

    def build(**overrides):
        values = {"inference_retry_delay_s": 0.1, "max_repair_attempts": 2, **overrides}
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


def rows(c, model, workflow_id):
    with c.db.session() as s:
        return list(s.scalars(select(model).where(model.workflow_id == workflow_id)))


def prompts(provider, who):
    """What each agent of this kind was asked, one entry for each time it was started."""
    return list(dict.fromkeys(r.messages[1].content for r in provider.requests if who in r.messages[0].content))


def test_the_report_of_the_verify_agent_is_read_line_by_line():
    report = (
        "I ran it.\nAC 1: confirmed - add 2 3 printed 5\n- **AC 2**: Not confirmed - no error for a text\n"
        "AC 9: confirmed"
    )
    found = read_verification(report, [1, 2, 3])
    assert found[1] == (True, "add 2 3 printed 5") and found[2] == (False, "no error for a text")
    assert found[3][0] is False and "did not report" in found[3][1]  # silence is not a confirmation
    assert 9 not in found


@network
def test_a_lead_does_small_work_alone_and_the_verify_agent_decides(make, provider):
    c = make()
    provider.script(
        LEAD,
        call("set_criteria", criteria="add 2 3 prints 5"),  # refused: one text is not a list of criteria
        call("set_criteria", criteria='["add 2 3 prints 5"]'),  # refused as well: a list as text is not a list
        call("set_criteria", criteria=["add 2 3 prints 5"]),
        write("add.bat", ADD),
        call("run_command", command="add.bat 2 3"),
        ToolInvocation("start_process", {"name": "waiting", "command": "ping -n 60 127.0.0.1"}),
        call("run_script", code="print(6 * 7)"),  # while a program of the agent runs: it must not wait for that
        says("Done: add.bat adds two numbers."),
    )
    provider.script(
        VERIFIER,
        call("run_command", command="add.bat 2 3"),
        call(
            "judge", criterion=7, expected="what the criterion says", observed="x", verdict="confirmed", calls=[]
        ),  # refused: there is no such criterion
        # Recorded, and it is told that the report will show no evidence: it never ran this.
        call(
            "judge",
            criterion=1,
            expected="what the criterion says",
            observed="add.bat 2 3 printed 5",
            verdict="confirmed",
            calls=["python test_add.py"],
        ),
        call(
            "judge",
            criterion=1,
            expected="what the criterion says",
            observed="add.bat 2 3 printed 5",
            verdict="confirmed",
            calls=["add.bat 2 3"],
        ),
        says("Everything works."),  # its judgement is what it recorded, however it words its report
    )
    project = c.projects.create("Sums")  # no language: every technology is chosen by the agents
    wf = c.workflows.create(project.id, "Build something that adds two numbers")
    done = wait(c, wf.id)
    assert (done.status, done.verdict, done.error, done.toolchain) == ("COMPLETED", "VERIFIED", None, "any")
    assert [r.role for r in rows(c, AgentRun, wf.id)] == ["lead", "verifier"]
    assert all(r.skills for r in rows(c, AgentRun, wf.id))  # the working methods are on unless they are turned off
    criteria = rows(c, AcceptanceCriterion, wf.id)
    assert [(x.statement, x.status) for x in criteria] == [("add 2 3 prints 5", "VERIFIED")]
    assert criteria[0].evidence == "Verify agent: Expected: what the criterion says\nObserved: add.bat 2 3 printed 5"
    # The command that it named, with the output that was recorded when it ran, not with what it says came out.
    (cited,) = criteria[0].cited
    assert (cited["tool"], cited["input"], cited["ok"]) == ("run_command", "add.bat 2 3", True)
    assert cited["output"].strip().startswith("5")
    assert rows(c, Task, wf.id) == []  # the platform planned nothing
    seen = [m.content for r in provider.requests for m in r.messages if m.role == "tool"]
    assert any(text.strip().startswith("5") or "\n5" in text for text in seen)  # the command really ran
    repo = GitRepository(c.projects.workspace(project))
    assert "add.bat" in repo.tracked_files() and any(f.startswith("docs/delivery/") for f in repo.tracked_files())
    assert any(text.strip().startswith("42") for text in seen)
    refused = [text for text in seen if "must be a list" in text]
    assert len(set(refused)) == 1 and len(refused) > 1 and "not a text. Call set_criteria again." in refused[0]
    assert len(rows(c, ModelCall, wf.id)) == sum(r.inference_calls for r in rows(c, AgentRun, wf.id)) == 13
    told = next(text for text in seen if "not among the calls you made" in text)
    assert "python test_add.py" in told and "- run_command: add.bat 2 3" in told
    assert "The report will say 'no evidence' for criterion 1" in told
    report = next(f for f in repo.tracked_files() if f.startswith("docs/delivery/"))
    written = (c.projects.workspace(project) / report).read_text("utf-8")
    assert "**AC 1** (VERIFIED): \n\n`add.bat 2 3` (run_command)\n\n```\n5" in written
    with c.db.session() as s:
        page = render_proof(s.scalar(select(Deliverable).where(Deliverable.workflow_id == wf.id)).report)
    assert "<code>add.bat 2 3</code></p><pre>5" in page and "No evidence" not in page
    lead = prompts(provider, LEAD)[0]
    assert "Build something that adds two numbers" in lead and "backend_engineer: Leibniz" in lead
    assert "This is a new, empty project." in lead
    c.workflows.accept(wf.id)
    assert repo.current_branch() == "main" and "add.bat" in repo.tracked_files()


@network
def test_the_lead_hands_out_tasks_that_are_done_at_the_same_time(make, provider):
    c = make()
    together = threading.Barrier(2)
    tasks = [
        {"title": "The server", "agent": "backend_engineer", "instructions": "Write server.txt with the word server."},
        {"title": "The page", "agent": "frontend_engineer", "instructions": "Write page.txt with the word page."},
    ]

    def worker(file):
        def answer(request):
            if any(m.role == "assistant" for m in request.messages):
                return says(f"I wrote {file}.")
            together.wait(120)  # fails unless both are at work at once
            return write(file, file.split(".")[0])

        return answer

    provider.script(
        LEAD,
        write("plan.txt", "two parts"),
        call("hand_out_tasks", tasks=[{"title": "x", "agent": "nobody", "instructions": "y"}]),  # refused
        call("hand_out_tasks", tasks=tasks),
        call("merge_task", task=7),  # refused: there is no such task
        call("merge_task", task=1),
        call("merge_task", task=2),
        call("merge_task", task=2),  # refused: it is in the project already
        says("Both parts are there."),
    )
    provider.script(BACKEND, *[worker("server.txt")] * 2)
    provider.script(FRONTEND, *[worker("page.txt")] * 2)
    provider.script(VERIFIER, *confirms("Everything the request asks for is there."))
    project = c.projects.create("Shop")
    wf = c.workflows.create(project.id, "Build a shop with a server and a page")
    done = wait(c, wf.id)
    assert (done.status, done.verdict, done.error) == ("COMPLETED", "VERIFIED", None)
    assert not together.broken
    found = rows(c, Task, wf.id)
    assert [(t.title, t.role, t.state) for t in found] == [
        ("The server", "backend_engineer", "COMPLETED"),
        ("The page", "frontend_engineer", "COMPLETED"),
    ]
    files = GitRepository(c.projects.workspace(project)).tracked_files()
    assert {"plan.txt", "server.txt", "page.txt"} <= set(files)
    back = [
        m.content for r in provider.requests if LEAD in r.messages[0].content for m in r.messages if m.role == "tool"
    ]
    assert any("There is no agent 'nobody'" in text for text in back)
    report = next(text for text in back if "## Task 1: The server (backend_engineer)" in text)
    assert "I wrote server.txt." in report and "I wrote page.txt." in report
    # The lead brings the work in. Nothing is merged for it.
    assert "not in the project yet. It changed 1 files: server.txt. Bring it in with merge_task 1." in report
    assert any("There is no finished task 7. Not merged yet: 1, 2." in text for text in back)
    assert any("Task 2 is merged into the project: 1 files." in text for text in back)
    assert any("Task 2 is in the project already." in text for text in back)
    backend = prompts(provider, BACKEND)[0]
    assert (
        "Your task: The server\nWrite server.txt" in backend and "plan.txt" in backend
    )  # it starts from the lead's work
    assert list(c.broker.worktrees(c.projects.workspace(project)).iterdir()) == []
    runs = [r for r in rows(c, AgentRun, wf.id) if r.role.endswith("_engineer")]
    assert len(runs) == 2 and runs[0].created_at < runs[1].finished_at and runs[1].created_at < runs[0].finished_at


@network
def test_the_lead_decides_what_stays_where_two_agents_changed_the_same_lines(make, provider):
    c = make()
    tasks = [
        {"title": "Red", "agent": "backend_engineer", "instructions": "Make the colour red."},
        {"title": "Blue", "agent": "frontend_engineer", "instructions": "Make the colour blue."},
    ]
    provider.script(
        LEAD,
        write("colour.txt", "none\n"),
        call("hand_out_tasks", tasks=tasks),
        call("merge_task", task=1),
        call("merge_task", task=2),  # refused: both changed the same line
        call("merge_task", task=2, clashes="markers"),
        call("read_file", path="colour.txt"),
        write("colour.txt", "purple\n"),
        says("Both colours are in."),
    )
    provider.script(BACKEND, write("colour.txt", "red\n"), says("It is red."))
    provider.script(FRONTEND, write("colour.txt", "blue\n"), write("other.txt", "x\n"), says("It is blue."))
    provider.script(VERIFIER, *confirms("It has a colour."))
    project = c.projects.create("Colours")
    wf = c.workflows.create(project.id, "Give the project a colour in colour.txt")
    done = wait(c, wf.id)
    assert (done.status, done.verdict, done.error) == ("COMPLETED", "VERIFIED", None)
    back = [
        m.content for r in provider.requests if LEAD in r.messages[0].content for m in r.messages if m.role == "tool"
    ]
    assert any("Nothing was merged: task 2 and the project changed the same lines in colour.txt" in t for t in back)
    assert any("These files clashed and hold both versions" in text for text in back)
    both = next(text for text in back if "<<<<<<<" in text and "=======" in text)  # what the lead read in the file
    assert "red" in both and "blue" in both and ">>>>>>>" in both
    workspace = c.projects.workspace(project)
    assert (workspace / "colour.txt").read_text("utf-8") == "purple\n" and (workspace / "other.txt").is_file()
    with c.db.session() as s:
        events = set(s.scalars(select(Event.type).where(Event.workflow_id == wf.id)))
    assert {"task.merged", "task.clash"} <= events
    assert [len(x.files) for x in rows(c, ChangeSet, wf.id)] == [1, 2]


@network
def test_what_the_verify_agent_does_not_confirm_goes_back_to_the_lead(make, provider):
    c = make()
    provider.script(LEAD, call("set_criteria", criteria=["add 2 3 prints 5", "it has a help text"]), says("Done."))
    provider.script(VERIFIER, says("AC 1: not confirmed - there is no add.bat", "AC 2: confirmed - x"))
    provider.script(LEAD, write("add.bat", ADD), says("Now it is there."))
    provider.script(VERIFIER, says("AC 1: confirmed - printed 5", "AC 2: confirmed - x"))
    project = c.projects.create("Sums")
    wf = c.workflows.create(project.id, "Build something that adds two numbers")
    done = wait(c, wf.id)
    assert (done.status, done.verdict) == ("COMPLETED", "VERIFIED")
    again = prompts(provider, LEAD)[1]
    assert "It did not confirm this:\nAC 1: add 2 3 prints 5\n  The verify agent says: there is no add.bat" in again
    assert "You did not confirm these the last time" in prompts(provider, VERIFIER)[1]
    with c.db.session() as s:
        events = set(s.scalars(select(Event.type).where(Event.workflow_id == wf.id)))
    assert "verification.fixing" in events
    assert rows(c, Evidence, wf.id)[-1].summary == "Verification by the verify agent: VERIFIED"


@network
def test_only_a_recorded_judgement_of_the_verify_agent_makes_work_verified(make, provider):
    """Without criteria of the lead, the request is the criterion. Words in a report are no judgement: Sonio reads
    nothing into them, so a report that names a failure cannot come out as verified."""
    c = make(max_repair_attempts=0)
    provider.script(LEAD, write("add.bat", ADD), says("Done."))
    provider.script(VERIFIER, says("The tests cannot run. The rest imports fine."))
    project = c.projects.create("Sums")
    wf = c.workflows.create(project.id, "Build something that adds two numbers")
    done = wait(c, wf.id)
    assert (done.status, done.verdict) == ("COMPLETED", "NOT_VERIFIED")
    (criterion,) = rows(c, AcceptanceCriterion, wf.id)
    assert criterion.statement == "The software does everything that the request asks for, and its tests pass."
    assert criterion.status == "NOT_VERIFIED" and "did not report" in criterion.evidence
    asked = prompts(provider, VERIFIER)[0]
    assert "AC 1: The software does everything that the request asks for" in asked and "judge" in asked


@network
def test_what_stays_unconfirmed_is_not_verified(make, provider):
    c = make(max_repair_attempts=1)
    provider.script(LEAD, call("set_criteria", criteria=["add 2 3 prints 5", "it has a help text"]), says("Done."))
    provider.script(VERIFIER, says("AC 2: confirmed - x"), says("AC 2: confirmed - x"))
    provider.script(LEAD, says("I cannot do it."))
    project = c.projects.create("Sums")
    wf = c.workflows.create(project.id, "Build something that adds two numbers")
    done = wait(c, wf.id)
    assert (done.status, done.verdict) == ("COMPLETED", "PARTIALLY_VERIFIED")
    assert {x.number: x.status for x in rows(c, AcceptanceCriterion, wf.id)} == {1: "NOT_VERIFIED", 2: "VERIFIED"}


DOCUMENT = """# Calculator

People want to add and subtract numbers.

## User stories

### 1. Subtract numbers (P2)

Somebody subtracts one number from another.

- Given two numbers, when sub 5 3 is run, then it prints 2.

### 2. Add numbers (P1)

Somebody adds two numbers.

- Given two numbers, when add 2 3 is run, then it prints 5.
- Given no numbers, when add is run, then it prints 0.

## Functional requirements

- FR-001: System MUST add two numbers.
"""


def test_a_requirement_becomes_a_stage_for_each_story():
    stages = split_into_stages(DOCUMENT)
    assert [s.title for s in stages] == ["Add numbers", "Subtract numbers"]  # the most important first
    assert stages[0].criteria[0] == "Given two numbers, when add 2 3 is run, then it prints 5."
    assert "Stage 2 of 2" in stages[1].request(2, 2, "Calculator")
    edges = split_into_stages(DOCUMENT + "\n## Edge cases\n\n- An empty input: it is refused.\n")
    assert [s.title for s in edges][-1] == "Edge cases and requirements"
    assert edges[-1].criteria == ["An empty input: it is refused."] and "FR-001" in edges[-1].request(3, 3, "x")
    assert split_into_stages("Build a calculator that adds two numbers") == []
    assert split_into_stages(DOCUMENT.split("### 2.")[0]) == []  # a single story is one piece of work
    story = "\n### {n}. Story {n} (P1)\n\nText.\n\n- Given a, when b, then c{n}.\n"
    many = "# Big\n\n## User stories\n" + "".join(story.format(n=n) for n in range(1, 41))
    assert len(split_into_stages(many)) == 40  # no limit on the size of an application


@network
def test_an_application_is_built_story_by_story(make, provider):
    c = make()
    provider.script(LEAD, write("add.bat", ADD), says("Adding works."))
    provider.script(VERIFIER, says("AC 1: confirmed - 5", "AC 2: confirmed - 0"))
    provider.script(LEAD, write("sub.bat", ADD.replace("+", "-")), says("Subtracting works."))
    provider.script(VERIFIER, says("AC 1: confirmed - 2"))
    project = c.projects.create("Calculator")
    first = c.workflows.create(project.id, DOCUMENT)
    assert first.request.startswith('Stage 1 of 2 of "Calculator": Add numbers')
    assert wait(c, first.id).verdict == "VERIFIED"

    def state():
        with c.db.session() as s:
            stages = list(s.scalars(select(Stage).where(Stage.project_id == project.id).order_by(Stage.number)))
            return stages, set(s.scalars(select(Event.type).where(Event.project_id == project.id)))

    end = time.monotonic() + 180
    while "build.finished" not in state()[1] and time.monotonic() < end:
        time.sleep(0.1)  # the next stage starts by itself, and the last one is merged a moment after it ends
    stages, events = state()
    second = stages[1].workflow_id
    assert second and second != first.id and {"build.staged", "build.finished"} <= events
    with c.db.session() as s:
        done = [s.get_one(Workflow, w) for w in (first.id, second)]
    assert all(w.merged_commit and w.verdict == "VERIFIED" for w in done)
    assert c.workflows.continue_build(project.id) is None
    repo = GitRepository(c.projects.workspace(project))
    assert repo.current_branch() == "main" and {"add.bat", "sub.bat"} <= set(repo.tracked_files())
    # The scenarios are the criteria, word for word, and the lead cannot replace them.
    assert [x.statement for x in rows(c, AcceptanceCriterion, second)] == split_into_stages(DOCUMENT)[1].criteria
    later = prompts(provider, LEAD)[1]
    assert "this is stage 2" in later and "### 1. Subtract numbers (P2)" in later and "add.bat" in later


@network
def test_a_stage_that_is_not_confirmed_completely_waits_for_the_developer(make, provider):
    c = make(max_repair_attempts=0)
    provider.script(LEAD, write("add.bat", ADD), says("Adding works."))
    provider.script(VERIFIER, says("AC 1: confirmed - 5", "AC 2: not confirmed - it printed nothing"))
    provider.script(LEAD, write("sub.bat", ADD.replace("+", "-")), says("Subtracting works."))
    provider.script(VERIFIER, says("AC 1: confirmed - 2"))
    project = c.projects.create("Calculator")  # a new project: even there nothing is merged that was not confirmed
    first = c.workflows.create(project.id, DOCUMENT)
    assert wait(c, first.id).verdict == "PARTIALLY_VERIFIED"

    def waiting():
        with c.db.session() as s:
            return s.scalar(select(Event).where(Event.project_id == project.id, Event.type == "build.waiting"))

    end = time.monotonic() + 60
    while waiting() is None and time.monotonic() < end:
        time.sleep(0.1)
    event = waiting()
    assert "was not merged" in event.message and "AC 2: Given no numbers, when add is run" in event.message
    assert [x["number"] for x in event.data["unconfirmed"]] == [2]
    with c.db.session() as s:
        assert s.get_one(Workflow, first.id).merged_commit is None
        stages = list(s.scalars(select(Stage).where(Stage.project_id == project.id).order_by(Stage.number)))
    assert stages[1].workflow_id is None  # the next stage did not start
    with pytest.raises(ConflictError, match="finished but not merged"):
        c.workflows.continue_build(project.id)
    # The verify agent named no command for what it confirmed. Its judgement stands, and the reports say so.
    criteria = {x.number: x for x in rows(c, AcceptanceCriterion, first.id)}
    assert (criteria[1].status, criteria[1].cited) == ("VERIFIED", [])
    with c.db.session() as s:
        data = s.scalar(select(Deliverable).where(Deliverable.workflow_id == first.id)).report
    assert "**AC 1** (VERIFIED): no evidence" in render_report(data)
    assert '<strong class="open">No evidence</strong>' in render_proof(data)
    # What a tool itself reported is printed beside the judgement, and what no judgement names is listed. Both
    # reports only show it: the status of the criterion is the verify agent's.
    undone = "Mia was chosen, and the page then put the list back to All."
    call = {"tool": "browser", "input": "browser fill 4 Mia", "output": "x", "ok": True, "problems": [undone]}
    shown = {**data, "criteria": [{**data["criteria"][0], "cited": [call]}, *data["criteria"][1:]]}
    shown["tool_problems"] = [
        {"tool": "browser", "input": "browser open http://127.0.0.1:1/", "problem": "/a answers 404"}
    ]
    for page in (render_report(shown), render_proof(shown)):
        assert f"The tool reported a problem in this call:</strong> {undone}" in page.replace("**", "</strong>")
        assert "Problems that tools reported and no judgement names" in page and "/a answers 404" in page
    assert "VERIFIED" in render_report(shown).split("**AC 1**")[1][:20]
    c.workflows.accept(first.id)  # the developer decides that it is good enough: the build goes on
    with c.db.session() as s:
        second = s.scalar(select(Stage.workflow_id).where(Stage.project_id == project.id, Stage.number == 2))
    assert second and wait(c, second).verdict == "VERIFIED"


@network
def test_what_an_agent_is_doing_can_be_watched(make, provider):
    from aep.api.workflows import live

    c, work, seen = make(), {}, []

    def writes(request):
        request.on_piece("thinking", "It needs a file. ")
        request.on_piece("text", "I will write ")
        request.on_piece("text", "add.bat now.")
        request.on_piece("tool", "write_file")
        seen.append(live(work["id"], c))  # looked at while the model is still writing
        return write("add.bat", ADD)

    provider.script(
        LEAD, call("todo", items=[{"text": "Write add.bat", "state": "in_progress"}]), writes, says("Done.")
    )
    provider.script(VERIFIER, *confirms("Fine."))
    project = c.projects.create("Sums")
    work["id"] = c.workflows.create(project.id, "Build something that adds two numbers").id
    assert wait(c, work["id"]).status == "COMPLETED"
    (now,) = seen[0]
    assert (now["role"], now["writing"], now["calling"]) == ("lead", True, "write_file")
    assert now["text"] == "I will write add.bat now." and now["thinking"] == "It needs a file. "
    assert now["todo"] == [{"text": "Write add.bat", "state": "in_progress"}]
    assert [(x["tool"], x["ok"]) for x in now["calls"]] == [("todo", True)]
    assert live(work["id"], c) == []  # nobody is at work any more


@network
def test_a_paused_agent_goes_on_from_where_it_was(make, provider):
    c, work = make(), {}

    def pause_then_write(request):
        c.workflows.pause(work["id"])  # takes effect before the next call of the model
        return write("b.txt", "b")

    provider.script(LEAD, write("a.txt", "a"), pause_then_write)
    project = c.projects.create("Letters")
    work["id"] = c.workflows.create(project.id, "Write the files a.txt, b.txt and c.txt").id
    paused = wait(c, work["id"], "PAUSED", "FAILED", "COMPLETED")
    assert paused.status == "PAUSED"
    run = rows(c, AgentRun, work["id"])[0]
    assert run.status == "INTERRUPTED" and [m["role"] for m in run.conversation][:3] == ["system", "user", "assistant"]
    asked = len(provider.requests)

    provider.script(LEAD, write("c.txt", "c"), says("All three are there."))
    provider.script(VERIFIER, *confirms("Everything is there."))
    c.workflows.resume(work["id"])
    done = wait(c, work["id"])
    assert (done.status, done.verdict, done.error) == ("COMPLETED", "VERIFIED", None)
    leads = [r for r in rows(c, AgentRun, work["id"]) if r.role == "lead"]
    assert len(leads) == 1 and leads[0].id == run.id and leads[0].status == "FINISHED"  # the same run went on
    later = provider.requests[asked].messages  # the list grows while the agent works on
    note = next(n for n, m in enumerate(later) if "Your work was interrupted and goes on now" in m.content)
    assert [m.tool_name for m in later[:note] if m.role == "tool"] == [
        "write_file",
        "write_file",
    ]  # it knows what it did
    files = GitRepository(c.projects.workspace(project)).tracked_files()
    assert {"a.txt", "b.txt", "c.txt"} <= set(files)


@network
def test_work_waits_when_its_budget_is_used_up(make, provider):
    c = make()
    provider.script(LEAD, write("a.txt", "a"), says("Done."))
    provider.script(VERIFIER, *confirms("It is there."))
    project = c.projects.create("Letters")
    c.projects.update_settings(project.id, {"budget_minutes": 0.001})
    wf = c.workflows.create(project.id, "Write the file a.txt")
    paused = wait(c, wf.id, "PAUSED", "FAILED", "COMPLETED")
    assert paused.status == "PAUSED"
    with c.db.session() as s:
        said = list(s.scalars(select(Event.message).where(Event.workflow_id == wf.id)))
    assert any("minutes for this work are used up" in text for text in said)
    c.projects.update_settings(project.id, {"budget_minutes": 0})  # the developer lifts the limit
    c.workflows.resume(wf.id)
    assert wait(c, wf.id).verdict == "VERIFIED"
    assert len([r for r in rows(c, AgentRun, wf.id) if r.role == "lead"]) == 1


@network
def test_work_waits_when_a_model_keeps_failing(make, provider):
    c = make()
    down = ProviderUnavailableError("The model runtime does not answer.")
    provider.script(LEAD, write("a.txt", "a"), down, down, down)
    project = c.projects.create("Letters")
    wf = c.workflows.create(project.id, "Write the file a.txt")
    paused = wait(c, wf.id, "PAUSED", "FAILED", "COMPLETED")
    assert paused.status == "PAUSED"
    with c.db.session() as s:
        said = list(s.scalars(select(Event.message).where(Event.workflow_id == wf.id)))
    assert any("scripted-model keeps failing. The model runtime does not answer." in text for text in said)
    assert "Choose Resume to try again" in paused.error  # the developer is told on the page of the project
    provider.script(LEAD, says("Done."))
    provider.script(VERIFIER, *confirms("It is there."))
    c.workflows.resume(wf.id)
    assert wait(c, wf.id).verdict == "VERIFIED"
    leads = [r for r in rows(c, AgentRun, wf.id) if r.role == "lead"]
    assert (
        len(leads) == 1 and (c.projects.workspace(project) / "a.txt").is_file()
    )  # it went on, and did not start again


@network
def test_a_project_gives_its_agents_models_of_its_own_and_can_stay_on_this_computer(make, provider):
    c = make()
    with c.db.session() as s:
        other = ModelConfiguration(provider="scripted", model_ref="other-model", supports_tools=True, max_context=32768)
        s.add(other)
        s.flush()
        other_id = other.id
    provider.script(LEAD, write("a.txt", "a"), says("Done."))
    provider.script(VERIFIER, *confirms("It is there."))
    project = c.projects.create("Letters")
    c.projects.update_settings(project.id, {"agent_models": {"verifier": other_id}, "local_only": True})
    c.models.cloud = {"scripted": "A provider far away"}  # as if every model here ran somewhere else
    wf = c.workflows.create(project.id, "Write the file a.txt")
    paused = wait(c, wf.id, "PAUSED", "FAILED", "COMPLETED")
    assert paused.status == "PAUSED" and rows(c, AgentRun, wf.id) == []  # nothing was sent anywhere
    with c.db.session() as s:
        said = list(s.scalars(select(Event.message).where(Event.workflow_id == wf.id)))
    assert any(
        "uses only models on this computer, but Marcus Aurelius (Lead) is set to scripted-model" in t for t in said
    )
    c.models.cloud = {}
    c.workflows.resume(wf.id)
    assert wait(c, wf.id).verdict == "VERIFIED"
    assert {r.role: r.model_ref for r in rows(c, AgentRun, wf.id)} == {
        "lead": "scripted-model",
        "verifier": "other-model",
    }
