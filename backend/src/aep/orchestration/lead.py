"""How a piece of work is done: a lead agent, the agents it hands tasks to, and a verify agent.

There is no fixed order of steps. The lead reads the request and the project, decides how to go about it, writes what
it wants to write itself and hands out the rest. Agents that get a task work at the same time, each in a working copy
of its own. The lead merges the work of each one when it has looked at it. When the lead says that it is done, the
verify agent builds and uses the result and reports on every acceptance criterion; what it does not confirm goes back
to the lead.

The platform chooses no technology, runs no test of its own and judges nothing. It gives the agents a place to work
that is closed off from the computer, and keeps the record of what they did.
"""

import hashlib
import json
import re
import threading
from collections import defaultdict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from typing import Any

from sqlalchemy import delete, func, select

from aep.agents.loop import AgentStalledError
from aep.agents.roles import HELPERS, LEAD, VERIFIER
from aep.agents.runner import AgentSession
from aep.agents.skills import Activity, activity_of
from aep.database.models import (
    AcceptanceCriterion,
    AgentRun,
    ChangeSet,
    CommandRun,
    Deliverable,
    Evidence,
    Instruction,
    ModelConfiguration,
    Project,
    Requirement,
    Task,
    ToolCall,
    Workflow,
)
from aep.database.session import Database
from aep.domain.errors import (
    AepError,
    BudgetUsedUp,
    ConflictError,
    DegenerateOutputError,
    NotFoundError,
    OperationCancelled,
    WaitsForDeveloper,
)
from aep.domain.states import TaskState, Verdict
from aep.git_integration.repository import GitRepository
from aep.model_runtime.registry import edit_format
from aep.model_runtime.types import ToolSpec
from aep.orchestration.context import RunContext, render_files, render_tree
from aep.orchestration.places import Places
from aep.orchestration.report import render_report
from aep.orchestration.services import Services, State, spent
from aep.testing.any_toolchain import MANIFEST
from aep.tools.browsing import AgentBrowser
from aep.tools.extras import agent_tools
from aep.tools.shell import AgentShell
from aep.tools.toolbox import Actions, Extra, Permissions, Toolbox, ToolResult

S = TaskState
_LINE = re.compile(r"^\W*AC\s*(\d+)\W{0,6}(not\s+confirmed|confirmed)\b\W*(.*)$", re.IGNORECASE | re.MULTILINE)
_TASKS = ToolSpec(
    "hand_out_tasks",
    "Give tasks to other agents. They are real: they start when you call this tool, work at the same time, each in a "
    "copy of the project as it is now, and none of them sees what the others are doing. The call returns when all "
    "are done, with the report of each one. Their work is not in the "
    "project then: you bring it in with merge_task, one task at a time, when you have looked at it. Give each task "
    "everything its agent has to know: no agent knows what you know.",
    {
        "type": "object",
        "properties": {
            "tasks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "A few words"},
                        "agent": {
                            "type": "string",
                            "description": "The role of the agent, from the list you were given",
                        },
                        "instructions": {
                            "type": "string",
                            "description": "What to build or find out, in which files, and how it fits to the rest",
                        },
                    },
                    "required": ["title", "agent", "instructions"],
                },
            }
        },
        "required": ["tasks"],
    },
)
_MERGE = ToolSpec(
    "merge_task",
    "Bring the work of an agent that finished its task into the project. Before you do, the project does not have it: "
    "it is only in the commit that the report names, which you can look at with git show and git diff. Agents that "
    "you give tasks to later start from the project as it is then, so merge first what they build on. If the task and "
    "the project changed the same lines, nothing is merged and you are told which files clash. Call it again and say "
    "with `clashes` what to do with those files: markers writes both versions into them between <<<<<<< and >>>>>>> "
    "for you to edit, project keeps what the project has, task takes what the agent wrote.",
    {
        "type": "object",
        "properties": {
            "task": {"type": "integer", "description": "The number of the task"},
            "clashes": {"type": "string", "enum": ["stop", "markers", "project", "task"]},
        },
        "required": ["task"],
    },
)
_JUDGE = ToolSpec(
    "judge",
    "Record your judgement of one acceptance criterion, when you have checked it. Call it once for every criterion. "
    "Fill in `expected` and `observed` first and compare them; the verdict follows from that comparison alone.",
    {
        "type": "object",
        "properties": {
            "criterion": {"type": "integer", "description": "The number of the criterion"},
            "expected": {
                "type": "string",
                "description": "From the criterion: what the user does, and what must be there afterwards and what "
                "must not be there any more",
            },
            "observed": {
                "type": "string",
                "description": "What you really saw when you did it in this session: quote the answer of the tool, "
                "word for word. Not what the code should do, and not what you conclude",
            },
            "verdict": {
                "type": "string",
                "enum": ["confirmed", "not_confirmed"],
                "description": "confirmed only if `observed` shows everything in `expected`. If they differ, if a "
                "tool reported a problem, or if you could not do the step: not_confirmed",
            },
            "calls": {
                "type": "array",
                "items": {},  # texts. A model that sends each call as an object is understood as well, see _named
                "description": "The tool calls of this session that show it: for each one the command, address or "
                "file, exactly as you gave it to the tool. A step in the browser is named like this: browser click 4, "
                "browser fill 3 Mia, browser open http://127.0.0.1:3000/. The report prints them with the output that "
                "was recorded. Without them the report says 'no evidence' next to your judgement.",
            },
        },
        "required": ["criterion", "expected", "observed", "verdict", "calls"],
    },
)
_CRITERIA = ToolSpec(
    "set_criteria",
    "Record the acceptance criteria of this work: what has to be true when it is done, each one checkable by using the "
    "software. The verify agent checks exactly these at the end. Calling it again replaces them.",
    {
        "type": "object",
        "properties": {"criteria": {"type": "array", "items": {"type": "string"}}},
        "required": ["criteria"],
    },
)


def read_verification(summary: str, numbers: list[int]) -> dict[int, tuple[bool, str]]:
    """What the verify agent reported for each criterion. One that it did not mention is not confirmed."""
    found = {n: (False, "The verify agent did not report on this criterion.") for n in numbers}
    for number, word, text in _LINE.findall(summary):
        if int(number) in found:
            found[int(number)] = (word.lower() == "confirmed", text.strip() or word)
    return found


_NO_EVIDENCE = frozenset({"judge", "finish", "todo"})


def _names(wanted: str, given: str) -> bool:
    """Whether an agent means this call. It may leave out a part, such as the folder it changed to first."""
    return wanted == given or (min(len(wanted), len(given)) >= 8 and (wanted in given or given in wanted))


def _named(call: object) -> str:
    """A call as an agent names it. Some models give the call again as an object instead of as one text."""
    if not isinstance(call, dict):
        return str(call).strip()
    first = [
        call[k] for k in ("tool", "type", "name", "command", "action", "url", "number", "text", "key") if k in call
    ]
    rest = [
        v
        for k, v in call.items()
        if k not in ("tool", "type", "name", "command", "action", "url", "number", "text", "key")
    ]
    parts = [" ".join(str(x) for x in v.values()) if isinstance(v, dict) else str(v) for v in [*first, *rest]]
    return " ".join(p for p in parts if p.strip()).strip()


def _said(call: ToolCall) -> list[Any]:
    """What an agent can name a call by. A step in the browser is named as a whole: "browser fill 3 Mia"."""
    if call.tool != "browser":
        return list(call.arguments.values())
    parts = [call.arguments.get(k) for k in ("action", "url", "number", "text", "key")]
    step = " ".join(str(p) for p in parts if p not in (None, ""))
    return [f"browser {step}", step]  # with and without the name of the tool


def reported_problems(result: str) -> list[str]:
    """What a tool itself said was wrong, in its own words: for now, what the browser reports about a page.

    These are facts from the record. They are shown beside the judgement of the verify agent and never change it.
    """
    found = []
    lines = result.splitlines()
    if lines and ("The page did that itself" in lines[0] or "the page changed the field" in lines[0]):
        found.append(lines[0].strip())
    if "What is wrong:" in lines:
        found += [line[2:].strip() for line in lines[lines.index("What is wrong:") + 1 :] if line.startswith("- ")]
    return list(dict.fromkeys(found))


def unnamed_problems(db: Database, workflow_id: str, criteria: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Problems that tools reported to the verify agent in its last check, in calls that no judgement names."""
    named = {(call["tool"], call["input"]) for c in criteria for call in c.get("cited") or []}
    with db.session() as s:
        runs = select(AgentRun.id).where(AgentRun.workflow_id == workflow_id, AgentRun.role == VERIFIER)
        last = s.scalar(runs.order_by(AgentRun.created_at.desc()).limit(1))
        calls = list(s.scalars(select(ToolCall).where(ToolCall.agent_run_id == last).order_by(ToolCall.created_at)))
    found: list[dict[str, str]] = []
    for call in calls:
        said = next((str(v)[:300] for v in _said(call) if isinstance(v, str) and v.strip()), call.tool)
        if (call.tool, said) in named:
            continue
        for problem in reported_problems(call.result):
            entry = {"tool": call.tool, "input": said, "problem": problem}
            if entry not in found:
                found.append(entry)
    return found


def cited_calls(db: Database, run_id: str, named: list[str]) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """The recorded tool calls of an agent that it names as evidence: what it gave the tool and what came back.

    Also what it named without having called it, and everything that it did call. The output is the recorded one,
    not what the agent says came out.
    """

    def plain(text: str) -> str:
        return " ".join(text.replace('"', "").replace("'", "").split()).lower()

    with db.session() as s:
        calls = list(s.scalars(select(ToolCall).where(ToolCall.agent_run_id == run_id).order_by(ToolCall.created_at)))
    given = [
        (call, value.split("... [")[0] if value.endswith("chars]") else value)  # long arguments are stored shortened
        for call in calls
        if call.tool not in _NO_EVIDENCE
        for value in _said(call)
        if isinstance(value, str) and value.strip()
    ]
    found: list[dict[str, Any]] = []
    unknown: list[str] = []
    for name in named:
        wanted = plain(name)
        same = [(call, value) for call, value in given if _names(wanted, plain(value))]
        if not same:
            unknown.append(name)
            continue
        call, value = same[-1]  # the last time it ran this
        entry = {"tool": call.tool, "input": value[:300], "output": call.result[:1200], "ok": call.ok}
        if problems := reported_problems(call.result):
            entry["problems"] = problems
        if entry not in found:
            found.append(entry)
    return found, unknown, [f"{call.tool}: {value[:160]}" for call, value in given]


class LeadNodes:
    def __init__(self, services: Services) -> None:
        self._s = services
        self._merging: dict[str, threading.Lock] = defaultdict(threading.Lock)

    # The steps of a piece of work

    def prepare(self, state: State) -> State:
        """Put the work on its own branch, starting from a clean tree."""
        ctx = self._s.context(state)
        repo, wf = ctx.repo, ctx.workflow
        branch = f"aep/wf-{wf.id[:8]}"
        if not repo.branch_exists(branch):
            if repo.status():
                raise ConflictError("The workspace has uncommitted changes. Commit them, then retry.")
            repo.switch(ctx.project.base_branch)
            base = repo.head()
            repo.switch(branch, create=True)
        else:
            if repo.current_branch() != branch:
                repo.switch(branch)
            base = wf.base_commit or repo.merge_base(ctx.project.base_branch, branch)
        for path, content in ((".gitignore", ".env\n"), ("README.md", f"# {ctx.project.name}\n")):
            if ctx.project.origin == "new" and not (ctx.workspace / path).exists():
                (ctx.workspace / path).write_text(content, "utf-8", newline="\n")
        repo.commit_all("Start the project")
        with self._s.db.session() as s:
            row = s.get_one(Workflow, wf.id)
            row.branch, row.base_commit, row.toolchain = branch, base, "any"  # the agents choose every technology
            project = s.get_one(Project, ctx.project.id)
            project.toolchain = project.toolchain or "any"
        self._s.broker.prepare_workspace(ctx.workspace)
        return {}

    def lead(self, state: State) -> State:
        ctx = self._s.context(state)
        self._take_stage(ctx)
        self._lead(ctx, "Lead the work", self._brief(ctx))
        return {}

    def verify(self, state: State) -> State:
        """The verify agent judges the result, and the lead fixes what it finds, until it is content or gives up."""
        ctx = self._s.context(state)
        found: dict[int, tuple[bool, str]] = {}
        cited: dict[int, list[dict[str, Any]]] = {}
        report = ""
        for attempt in range(self._s.max_repair_attempts + 1):
            ctx.repo.commit_all("Work that was not committed before the verification")
            criteria = self._criteria_to_judge(ctx)
            report, judged, cited = self._ask_verifier(ctx, criteria, found)
            # What it recorded with its tool counts. Its words are read only for what it did not record.
            found = {**read_verification(report, [c.number for c in criteria]), **judged}
            missing = [c for c in criteria if not found[c.number][0]]
            if not missing or attempt == self._s.max_repair_attempts:
                break
            message = "The verify agent did not confirm everything. The lead goes on with what it found"
            self._s.events.emit("verification.fixing", message, ctx.scope(), level="warning")
            listed = "\n".join(
                f"AC {c.number}: {c.statement}\n  The verify agent says: {found[c.number][1]}" for c in missing
            )
            self._lead(
                ctx,
                "Fix what the verify agent found",
                f"{self._brief(ctx)}\n\nThe work was handed in, and the verify agent built and used it. It did not "
                f"confirm this:\n{listed}\n\nIts report:\n{report[-3000:]}\n\nFind the cause of each point and fix it, "
                "yourself or by "
                "handing out tasks. Run what the verify agent ran, and see it work, before you finish.",
            )
        criteria = self._s.requirements(ctx)[1]
        confirmed = [found.get(c.number, (False, ""))[0] for c in criteria]
        if all(confirmed):
            overall = Verdict.VERIFIED
        else:
            overall = Verdict.PARTIALLY_VERIFIED if any(confirmed) else Verdict.NOT_VERIFIED
        with self._s.db.session() as s:
            for criterion in s.scalars(
                select(AcceptanceCriterion).where(AcceptanceCriterion.workflow_id == ctx.workflow.id)
            ):
                ok, evidence = found.get(criterion.number, (False, "Not checked."))
                criterion.status = Verdict.VERIFIED if ok else Verdict.NOT_VERIFIED
                criterion.evidence = f"Verify agent: {evidence}"[:2000]
                # The calls it named, as they were recorded. None changes nothing about its judgement: the report
                # then says that there is no evidence for it.
                criterion.cited = cited.get(criterion.number, [])
            check = {
                "name": "verify agent",
                "status": "passed" if overall is Verdict.VERIFIED else "failed",
                "detail": report[:4000],
                "command_id": None,
            }
            s.add(
                Evidence(
                    workflow_id=ctx.workflow.id,
                    passed=overall is Verdict.VERIFIED,
                    summary=f"Verification by the verify agent: {overall}",
                    checks=[check],
                    commit_sha=ctx.repo.head(),
                )
            )
            s.get_one(Workflow, ctx.workflow.id).verdict = overall
        level = "info" if overall is Verdict.VERIFIED else "warning"
        self._s.events.emit("workflow.verdict", f"The verify agent says: {overall}", ctx.scope(), level=level)
        return {}

    def report(self, state: State) -> State:
        """Write down what was done, from the record and not from what an agent says about itself."""
        ctx = self._s.context(state)
        wf = ctx.workflow.id
        requirements, criteria = self._s.requirements(ctx)
        numbers = {r.id: r.number for r in requirements}
        with self._s.db.session() as s:
            final = s.scalar(
                select(Evidence)
                .where(Evidence.workflow_id == wf, Evidence.task_id.is_(None))
                .order_by(Evidence.created_at.desc())
            )
            tasks = list(s.scalars(select(Task).where(Task.workflow_id == wf).order_by(Task.number)))
            said = list(
                s.scalars(select(Instruction).where(Instruction.workflow_id == wf).order_by(Instruction.created_at))
            )
            isolation = s.scalar(select(CommandRun.isolation).where(CommandRun.workflow_id == wf).limit(1))
        data: dict[str, Any] = {
            "title": ctx.project.name,
            "request": ctx.workflow.request,
            "verdict": ctx.workflow.verdict,
            "branch": ctx.workflow.branch,
            "verified_commit": final.commit_sha if final else None,
            "checks": final.checks if final else [],
            "tests": None,  # the agents run their tests themselves
            "criteria": [
                {
                    "number": c.number,
                    "requirement": numbers.get(c.requirement_id),
                    "statement": c.statement,
                    "status": c.status,
                    "evidence": c.evidence,
                    "cited": c.cited or [],
                }
                for c in criteria
            ],
            "requirements": [
                {"number": r.number, "kind": r.kind, "title": r.title, "description": r.description}
                for r in requirements
            ],
            "tasks": [
                {"number": t.number, "title": t.title, "role": t.role, "state": t.state, "repairs": t.attempts}
                for t in tasks
            ],
            "said": [{"text": i.text, "done": bool(i.done), "outcome": i.outcome} for i in said],
            "trial": None,
            "trial_summary": None,
            "tool_problems": [],
            "findings": [],
            "decisions": [],
            "files": ctx.repo.changed_files(ctx.workflow.base_commit or "HEAD"),
            "isolation": isolation,
            "language": ctx.toolchain.title_in(ctx.workspace),
            "main_engineer": False,
        }
        data["tool_problems"] = unnamed_problems(self._s.db, wf, data["criteria"])
        path = f"docs/delivery/{wf[:8]}.md"
        target = ctx.workspace / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render_report(data), "utf-8", newline="\n")
        ctx.repo.commit_all("Add delivery report")
        with self._s.db.session() as s:
            if not s.scalar(select(Deliverable.id).where(Deliverable.workflow_id == wf)):
                s.add(Deliverable(workflow_id=wf, verdict=data["verdict"], report=data, path=path))
            for instruction in s.scalars(select(Instruction).where(Instruction.workflow_id == wf)):
                instruction.done = True if instruction.done is None else instruction.done  # the agents read them
        return {}

    # The lead

    def _lead(self, ctx: RunContext, purpose: str, prompt: str) -> None:
        model = self._model(ctx, LEAD)
        effort = self._effort(ctx, LEAD, model)
        with self._s.agents.session(LEAD, Activity.LEAD, purpose, ctx.scope(), ctx.cancelled, model, effort) as agent:
            extra: dict[str, Any] = {
                _TASKS.name: (_TASKS, lambda given: self._hand_out(ctx, given)),
                _MERGE.name: (_MERGE, lambda given: self._merge_task(ctx, given)),
            }
            if not self._s.stage(ctx):  # in a stage, the scenarios of the requirement are the criteria, and stay
                extra[_CRITERIA.name] = (_CRITERIA, lambda given: self._set_criteria(ctx, given))
            agent.summary = self._work(ctx, agent, prompt, None, extra)
        ctx.repo.commit_all(purpose)

    def _brief(self, ctx: RunContext) -> str:
        stage = self._s.stage(ctx)
        whole = ""
        if stage:
            whole = (
                f"This application is built in stages, one user story after the other, and this is stage "
                f"{stage.number}. Build only this stage now. The whole requirement follows, so that names, data and "
                f'interfaces also fit the stages that come later:\n"""\n{stage.document}\n"""\n\n'
            )
        files = ctx.repo.tracked_files()
        shown = [f for f in ("README.md", MANIFEST) if f in files]
        existing = (
            "This is a new, empty project." if len(files) <= 2 else f"The files of the project:\n{render_tree(files)}"
        )
        agents = "\n".join(
            f"- {d.role}: {d.title}. {d.description}"
            for d in self._s.agents.registry.definitions()
            if (d.base_role or d.role) in HELPERS
        )
        return (
            f"{self._s.specification(ctx)}\n\n{whole}{existing}\n\n"
            f"{render_files(ctx.workspace, shown, 6000)}\n\n"
            f"Agents that you can give tasks to with hand_out_tasks, up to {self._s.parallel(ctx)} at the same time:\n"
            f"{agents}"
        )

    def _effort(self, ctx: RunContext, role: str, model: ModelConfiguration) -> str | None:
        """How hard an agent thinks in this project, if the developer set it and its model has that level."""
        chosen = (self._s.projects.get(ctx.project.id).settings.get("agent_efforts") or {}).get(role)
        return chosen if chosen and chosen in (model.thinking_levels or []) else None

    def _model(self, ctx: RunContext, role: str) -> ModelConfiguration:
        """The model of an agent in this project: what the developer chose for it here, else what it has everywhere.
        Read anew for every piece of work of an agent, so a change counts from the next one."""
        registry = self._s.agents.gateway.registry
        settings = self._s.projects.get(ctx.project.id).settings
        chosen = settings.get("agent_models") or {}
        definition = self._s.agents.registry.get(role)
        model = None
        for name in (role, definition.base_role, "default"):
            try:
                found = registry.get(chosen[name]) if name and chosen.get(name) else None
            except NotFoundError:
                continue
            if found and found.installed:
                model = found
                break
        try:
            model = model or registry.for_role(role)
        except ConflictError as exc:
            raise WaitsForDeveloper(f"{definition.title} has no model to work with. {exc.message}") from exc
        if settings.get("local_only") and model.provider in registry.cloud:
            raise WaitsForDeveloper(
                f"This project uses only models on this computer, but {definition.title} is set to {model.model_ref} "
                f"at {registry.cloud[model.provider]}. Choose a local model for it in the settings of the project, "
                "then choose Resume."
            )
        return model

    def _set_criteria(self, ctx: RunContext, given: dict[str, Any]) -> ToolResult:
        criteria = [str(c).strip() for c in given["criteria"] if str(c).strip()]
        if not criteria:
            return ToolResult(False, "Give at least one criterion.")
        if self._s.stage(ctx):
            return ToolResult(False, "The criteria of this stage are the scenarios of the requirement. They stay.")
        with self._s.db.session() as s:
            s.execute(delete(AcceptanceCriterion).where(AcceptanceCriterion.workflow_id == ctx.workflow.id))
            s.execute(delete(Requirement).where(Requirement.workflow_id == ctx.workflow.id))
            row = Requirement(
                workflow_id=ctx.workflow.id,
                number=1,
                kind="functional",
                title="Acceptance criteria",
                description=ctx.workflow.request[:2000],
            )
            s.add(row)
            s.flush()
            for number, statement in enumerate(criteria, 1):
                s.add(
                    AcceptanceCriterion(
                        workflow_id=ctx.workflow.id, requirement_id=row.id, number=number, statement=statement
                    )
                )
        return ToolResult(True, f"{len(criteria)} criteria are recorded. The verify agent checks them at the end.")

    def _criteria_to_judge(self, ctx: RunContext) -> list[AcceptanceCriterion]:
        """What the verify agent judges. If the lead recorded no criteria, the request itself is the one criterion.

        So the verdict is always a judgement that the verify agent made and recorded. Nothing is read into the
        words of its report, and a report that says nothing confirms nothing.
        """
        criteria = self._s.requirements(ctx)[1]
        if criteria:
            return criteria
        with self._s.db.session() as s:
            row = Requirement(
                workflow_id=ctx.workflow.id,
                number=1,
                kind="functional",
                title="The request",
                description=ctx.workflow.request[:2000],
            )
            s.add(row)
            s.flush()
            s.add(
                AcceptanceCriterion(
                    workflow_id=ctx.workflow.id,
                    requirement_id=row.id,
                    number=1,
                    statement="The software does everything that the request asks for, and its tests pass.",
                )
            )
        return self._s.requirements(ctx)[1]

    def _take_stage(self, ctx: RunContext) -> None:
        """The scenarios of a user story are its criteria, word for word. The developer agreed to them."""
        stage = self._s.stage(ctx)
        if not stage or self._s.requirements(ctx)[0]:
            return
        with self._s.db.session() as s:
            story = Requirement(
                workflow_id=ctx.workflow.id,
                number=1,
                kind="functional",
                title=stage.title,
                description=stage.description,
            )
            s.add(story)
            s.flush()
            for number, statement in enumerate(stage.criteria, 1):
                s.add(
                    AcceptanceCriterion(
                        workflow_id=ctx.workflow.id, requirement_id=story.id, number=number, statement=statement
                    )
                )
            for number, note in enumerate(stage.notes, 2):
                s.add(
                    Requirement(
                        workflow_id=ctx.workflow.id,
                        number=number,
                        kind="non_functional",
                        title="Requirement of the whole application",
                        description=note,
                    )
                )

    # Agents that get a task

    def _hand_out(self, ctx: RunContext, given: dict[str, Any]) -> ToolResult:
        wanted = given["tasks"]
        if not wanted:
            return ToolResult(False, "Give a list of tasks, each with title, agent and instructions.")
        known = {d.role for d in self._s.agents.registry.definitions() if (d.base_role or d.role) in HELPERS}
        for task in wanted:
            if not isinstance(task, dict) or not all(
                isinstance(task.get(k), str) and task[k].strip() for k in ("title", "agent", "instructions")
            ):
                return ToolResult(False, "Every task needs a title, an agent and instructions, each as text.")
            if task["agent"] not in known:
                return ToolResult(
                    False, f"There is no agent '{task['agent']}'. Choose from: {', '.join(sorted(known))}."
                )
        # The same call again means that it was interrupted: the tasks are there, and some may be done.
        batch = hashlib.sha256(json.dumps(wanted, sort_keys=True, default=str).encode()).hexdigest()[:16]
        with self._s.db.session() as s:
            query = select(Task).where(Task.workflow_id == ctx.workflow.id, Task.batch == batch).order_by(Task.number)
            rows = list(s.scalars(query))
            if not rows or all(row.state in (S.COMPLETED, S.FAILED, S.CANCELLED) for row in rows):
                ctx.repo.commit_all("Work of the lead before handing out tasks")
                last = s.scalar(select(func.max(Task.number)).where(Task.workflow_id == ctx.workflow.id)) or 0
                rows = [
                    Task(
                        workflow_id=ctx.workflow.id,
                        number=last + n,
                        kind="implementation",
                        title=task["title"].strip()[:200],
                        description=task["instructions"].strip(),
                        role=task["agent"],
                        batch=batch,
                    )
                    for n, task in enumerate(wanted, 1)
                ]
                s.add_all(rows)
                s.flush()
                for row in rows:
                    self._s.tasks.transition(s, row, S.PLANNED, "lead")
                    self._s.tasks.transition(s, row, S.READY, "lead")
            ids = [row.id for row in rows]
            done = {row.id: row.evidence_id for row in rows if row.state == S.COMPLETED}
            reports = {task_id: s.get_one(Evidence, evidence).summary for task_id, evidence in done.items() if evidence}
        agents = max(self._s.parallel(ctx), 1)
        places = Places(self._s.broker, ctx.workspace, len(ids))
        places.resume([task_id for task_id in ids if task_id not in reports])
        with ThreadPoolExecutor(agents, thread_name_prefix="agent") as pool:
            runs = [
                pool.submit((lambda text: lambda: text)(reports[task_id]))
                if task_id in reports
                else pool.submit(self._task, ctx, task_id, places)
                for task_id in ids
            ]
        if ctx.cancelled():
            raise OperationCancelled("Stopped.")
        told = []
        for task, run in zip(wanted, runs, strict=True):
            error = run.exception()
            if error is not None and (not isinstance(error, AepError) or isinstance(error, WaitsForDeveloper)):
                raise error  # the work is paused: the tasks go on from where they are when it is resumed
            failed = f"## {task['title']} ({task['agent']})\nCould not be done: {error.message}" if error else ""
            told.append(failed or run.result())
        return ToolResult(True, "\n\n".join(told)[:30_000])

    def _task(self, ctx: RunContext, task_id: str, places: Places) -> str:
        with self._changing(ctx):
            place = places.open(task_id)
        own = replace(ctx, workspace=place, home=ctx.workspace)
        with self._s.db.session() as s:
            task = s.get_one(Task, task_id)
            self._s.tasks.begin_work(s, task, "lead")
        try:
            activity = activity_of(self._s.agents.registry.get(task.role).base_role or task.role)
            model = self._model(ctx, task.role)
            with self._s.agents.session(
                task.role,
                activity,
                task.title,
                own.scope(task.id),
                own.cancelled,
                model,
                self._effort(ctx, task.role, model),
            ) as agent:
                prompt = (
                    f"{self._s.specification(ctx, task.id)}\n\nThe files of the project:\n"
                    f"{render_tree(own.repo.tracked_files())}\n\n"
                    f"The lead of this work gives you this task. Others work on other tasks at the same time, and you "
                    f"do not see their changes.\n\nYour task: {task.title}\n{task.description}\n\n"
                    "When you are done, call finish and report what you did, what others have to know to use it, and "
                    "what you could not do."
                )
                report = agent.summary = self._work(own, agent, prompt, task.id)
            return self._hand_in(own, task, report)
        except AepError as exc:
            if not isinstance(exc, (OperationCancelled, WaitsForDeveloper)):
                with self._s.db.session() as s:
                    row = s.get_one(Task, task_id)
                    row.last_error = exc.message[:2000]
                    self._s.tasks.transition(s, row, S.FAILED, "lead", exc.message[:1000])
            raise
        finally:
            if not ctx.cancelled():
                places.close(task_id)

    def _hand_in(self, own: RunContext, task: Task, report: str) -> str:
        """Keep the work of one agent as a commit. Whether and how it comes into the project is for the lead to say.

        Returns what the lead is told: the report of the agent, and where its work is."""
        with self._changing(own):
            own.repo.commit_all(f"{task.title}\n\nTask {task.number} by {task.role}")
            commit = own.repo.head()
            own.repo.keep(f"task-{task.id}", commit)
            project = GitRepository(own.home or own.workspace)
            files = [str(f["path"]) for f in project.changed_files(project.merge_base("HEAD", commit), commit)]
        if files:
            shown = ", ".join(files[:40]) + (f" and {len(files) - 40} more" if len(files) > 40 else "")
            where = (
                f"Its work is commit {commit[:12]} and not in the project yet. It changed {len(files)} files: {shown}. "
                f"Bring it in with merge_task {task.number}."
            )
        else:
            where = "It changed no files, so there is nothing to merge."
        said = report.strip()[:8000] or "The agent reports that the task is done."
        summary = f"## Task {task.number}: {task.title} ({task.role})\n{said}\n\n{where}"
        with self._s.db.session() as s:
            row = s.get_one(Task, task.id)
            evidence = Evidence(
                workflow_id=own.workflow.id, task_id=task.id, passed=True, summary=summary, checks=[], commit_sha=commit
            )
            s.add(evidence)
            s.flush()
            self._s.tasks.transition(s, row, S.REVIEW_REQUIRED, task.role)
            self._s.tasks.transition(s, row, S.COMPLETED, "lead", said[:1000], evidence=evidence.id)
        return summary

    def _merge_task(self, ctx: RunContext, given: dict[str, Any]) -> ToolResult:
        """The lead brings the work of one task into the project."""
        clashes = str(given.get("clashes") or "stop").strip().lower()
        if clashes not in ("stop", "markers", "project", "task"):
            return ToolResult(False, "clashes is one of: stop, markers, project, task.")
        with self._s.db.session() as s:
            rows = list(s.scalars(select(Task).where(Task.workflow_id == ctx.workflow.id).order_by(Task.number)))
            merged = set(s.scalars(select(ChangeSet.task_id).where(ChangeSet.workflow_id == ctx.workflow.id)))
            commits = {
                row.id: s.get_one(Evidence, row.evidence_id).commit_sha
                for row in rows
                if row.state == S.COMPLETED and row.evidence_id
            }
        task = next((row for row in rows if str(row.number) == str(given["task"]).strip()), None)
        if task is None or task.id not in commits:
            open_ = [str(row.number) for row in rows if row.id in commits and row.id not in merged]
            return ToolResult(
                False, f"There is no finished task {given['task']}. Not merged yet: {', '.join(open_) or 'none'}."
            )
        if task.id in merged:
            return ToolResult(False, f"Task {task.number} is in the project already.")
        commit = commits[task.id] or ""
        with self._changing(ctx):
            ctx.repo.commit_all("Work of the lead before merging a task")
            before = ctx.repo.head()
            if ctx.repo.contains(commit):
                return ToolResult(True, f"Task {task.number} changed no files. There is nothing to merge.")
            try:
                unclear = ctx.repo.merge_work(commit, f"Merge task {task.number}: {task.title}", clashes)
            except AepError as exc:
                return ToolResult(False, f"Task {task.number} could not be merged: {exc.message}")
            if unclear and clashes == "stop":
                return ToolResult(
                    False,
                    f"Nothing was merged: task {task.number} and the project changed the same lines in "
                    f"{', '.join(unclear)}. Compare them with git diff HEAD {commit[:12]} -- <file>, then call "
                    "merge_task again with clashes set to markers, project or task.",
                )
            after = ctx.repo.head()
            files = ctx.repo.changed_files(before, after)
            with self._s.db.session() as s:
                s.add(
                    ChangeSet(
                        workflow_id=ctx.workflow.id,
                        task_id=task.id,
                        commit_sha=after,
                        message=task.title,
                        files=files,
                        verified=False,
                    )
                )
        message = f"Task {task.number} is merged into the project: {len(files)} files"
        self._s.events.emit("task.merged", message, ctx.scope(task.id), clashes=unclear)
        if not unclear:
            return ToolResult(True, f"{message}.")
        kept = {
            "markers": "hold both versions between <<<<<<< and >>>>>>>. Edit each of them now",
            "project": "are as the project had them. What the agent wrote there is not in the project",
            "task": "are as the agent wrote them. What the project had there is gone",
        }[clashes]
        self._s.events.emit(
            "task.clash", f"Both changed {', '.join(unclear)}"[:500], ctx.scope(task.id), level="warning"
        )
        return ToolResult(True, f"{message}. These files clashed and {kept}: {', '.join(unclear)}.")

    @contextmanager
    def _changing(self, ctx: RunContext) -> Iterator[None]:
        """Only one agent at a time changes the project itself."""
        lock = self._merging[ctx.project.id]
        while not lock.acquire(timeout=0.2):
            if ctx.cancelled():
                raise OperationCancelled("Stopped.")
        try:
            yield
        finally:
            lock.release()

    # The verify agent

    def _ask_verifier(
        self, ctx: RunContext, criteria: list[AcceptanceCriterion], before: dict[int, tuple[bool, str]]
    ) -> tuple[str, dict[int, tuple[bool, str]], dict[int, list[dict[str, Any]]]]:
        """Its report, what it recorded for single criteria, and the calls it named as evidence for each."""
        listed = "\n".join(f"AC {c.number}: {c.statement}" for c in criteria)
        numbers = {c.number for c in criteria}
        judged: dict[int, tuple[bool, str]] = {}
        cited: dict[int, list[dict[str, Any]]] = {}
        run: list[str] = []  # the agent run, once it exists

        def judge(given: dict[str, Any]) -> ToolResult:
            try:
                number = int(given.get("criterion"))  # type: ignore[arg-type]
            except (TypeError, ValueError):
                number = 0
            if number not in numbers:
                return ToolResult(
                    False, f"There is no criterion {given.get('criterion')}. They are: {sorted(numbers)}."
                )
            expected, observed = (str(given.get(k) or "").strip() for k in ("expected", "observed"))
            verdict = str(given.get("verdict") or "").strip().lower().replace(" ", "_")
            if not expected or not observed or verdict not in ("confirmed", "not_confirmed"):
                return ToolResult(
                    False,
                    "judge needs `expected` (from the criterion), `observed` (what you saw, quoted from the answer "
                    "of the tool) and `verdict`: confirmed or not_confirmed.",
                )
            judged[number] = (verdict == "confirmed", f"Expected: {expected[:700]}\nObserved: {observed[:800]}")
            named = [text for c in given.get("calls") or [] if (text := _named(c))]
            cited[number], unknown, made = cited_calls(self._s.db, run[0], named)
            left = sorted(numbers - judged.keys())
            text = f"Recorded. Still to judge: {left}." if left else "Recorded. All are judged."
            # Its judgement stands either way. It only learns what the report will show, and can call again.
            if unknown:
                text += (
                    "\nThese are not among the calls you made in this session, so they are not shown as evidence: "
                    + "; ".join(u[:120] for u in unknown)
                    + ".\nYour calls were:\n"
                    + "\n".join(f"- {m}" for m in made[-20:])
                )
            if not cited[number]:
                text += (
                    f"\nThe report will say 'no evidence' for criterion {number}. To change that, call judge for it "
                    "again and give in `calls` the commands exactly as you ran them."
                )
            return ToolResult(True, text)

        earlier = ""
        if open_ := [f"AC {n}: {text}" for n, (ok, text) in sorted(before.items()) if not ok]:
            earlier = (
                "You did not confirm these the last time, and the work went on since:\n" + "\n".join(open_) + "\n\n"
            )
        form = (
            f"Check every acceptance criterion against what really happens:\n{listed}\n\n"
            "Record your judgement of each one with the tool judge, as soon as you have checked it: what the "
            "criterion expects, what you observed, quoted from the answer of the tool, and the verdict that follows "
            "from comparing the two. When all are judged, call finish with a short summary."
        )
        model = self._model(ctx, VERIFIER)
        effort = self._effort(ctx, VERIFIER, model)
        with self._s.agents.session(
            VERIFIER, Activity.VERIFY, "Verify the result", ctx.scope(), ctx.cancelled, model, effort
        ) as agent:
            files = ctx.repo.tracked_files()
            shown = [f for f in ("README.md", MANIFEST) if f in files]
            prompt = (
                f"{self._s.specification(ctx)}\n\nThe files of the project:\n{render_tree(files)}\n\n"
                f"{render_files(ctx.workspace, shown, 6000)}\n\n{earlier}"
                f"Verify this software. Build it, start it, use it and run its tests yourself. {form}"
            )
            run.append(agent.run_id)
            agent.summary = self._work(ctx, agent, prompt, None, {_JUDGE.name: (_JUDGE, judge)})
            return agent.summary, judged, cited

    # Tools

    def _work(
        self, ctx: RunContext, agent: AgentSession, prompt: str, task_id: str | None, extra: Extra | None = None
    ) -> str:
        """Let an agent work with its tools until it says that it is done. Nothing here counts its steps."""
        writes = "write_file" in agent.definition.tools
        offered = frozenset(agent.definition.tools)
        if writes and edit_format(agent.model) == "patch":
            offered |= {"apply_patch"}  # the way of changing files that this model was trained on
        permissions = Permissions(offered, ("**",) if writes else ())
        keep = permissions.may_write if writes else None
        shell = AgentShell(self._s.broker, ctx.workspace, ctx.scope(task_id), ctx.cancelled, agent.run_id, keep)

        def save_todo(items: list[dict[str, str]]) -> None:
            with self._s.db.session() as s:
                s.get_one(AgentRun, agent.run_id).todo = items
            self._s.events.emit("agent.todo", "The todo list changed", agent.scope, items=items)

        actions = Actions(
            run_tests=lambda: ToolResult(False, "Run the tests of the project with run_command."),
            # In the agent's own shell: a program that it started holds the project's turn, and its commands run in
            # that turn. Anything else would wait for the agent's own server to end.
            run_script=lambda name: shell.run(f"python {name}", "cmd", 120),
            syntax_problem=lambda path, content: None,  # what an agent writes is its own affair
            is_new=lambda path: ctx.repo.committed_text(path) is None,
        )
        browser = AgentBrowser(self._s.broker, ctx.workspace, ctx.cancelled)
        commands = "run_command" in agent.definition.tools
        tools = {**agent_tools(shell, save_todo, commands, browser if commands else None), **(extra or {})}
        toolbox = Toolbox(ctx.workspace, permissions, actions, tools)
        try:
            return agent.work(prompt, toolbox, before_call=lambda: self._may_go_on(ctx))
        except (AgentStalledError, DegenerateOutputError) as exc:
            self._s.events.emit("agent.stalled", exc.message, agent.scope, level="warning")
            return f"Stopped early: {exc.message}"
        finally:
            browser.close()
            shell.close()  # a server that it started must not outlive it

    def _may_go_on(self, ctx: RunContext) -> None:
        """Stop before the next model call if the developer paused the work or its budget is used up. Every agent
        keeps its conversation, so it goes on from here."""
        self._s.may_continue(ctx.workflow.id)
        settings = self._s.projects.get(ctx.project.id).settings  # read anew: the developer may have raised it
        money, minutes = settings.get("budget_usd"), settings.get("budget_minutes")
        if not money and not minutes:
            return
        used = spent(self._s.db, self._s.agents.gateway.registry, ctx.workflow.id)
        if money and used["usd"] >= float(money):
            raise BudgetUsedUp(
                f"The budget of ${float(money):.2f} for this work is used up (${used['usd']:.2f}). Raise it in the "
                "settings of the project and choose Resume, or cancel the work."
            )
        if minutes and used["minutes"] >= float(minutes):
            raise BudgetUsedUp(
                f"The {float(minutes):.0f} minutes for this work are used up. Raise the limit in the settings of the "
                "project and choose Resume, or cancel the work."
            )
