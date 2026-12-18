"""How a piece of work is done: a lead agent, the agents it hands tasks to, and a verify agent.

There is no fixed order of steps. The lead reads the request and the project, decides how to go about it, writes what
it wants to write itself and hands out the rest. Agents that get a task work at the same time, each in a working copy
of its own, and their work is merged as they finish. When the lead says that it is done, the verify agent builds and
uses the result and reports on every acceptance criterion; what it does not confirm goes back to the lead.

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
    Project,
    Requirement,
    Task,
    Workflow,
)
from aep.domain.errors import AepError, BudgetUsedUp, ConflictError, DegenerateOutputError, OperationCancelled
from aep.domain.states import TaskState, Verdict
from aep.git_integration.repository import GitRepository
from aep.model_runtime.types import ToolSpec
from aep.orchestration.context import RunContext, render_files, render_tree
from aep.orchestration.places import Places
from aep.orchestration.report import render_report
from aep.orchestration.services import Services, State, spent
from aep.testing.any_toolchain import MANIFEST
from aep.tools.extras import agent_tools, as_list
from aep.tools.shell import AgentShell
from aep.tools.toolbox import Actions, Extra, Permissions, Toolbox, ToolResult

S = TaskState
_LINE = re.compile(r"^\W*AC\s*(\d+)\W{0,6}(not\s+confirmed|confirmed)\b\W*(.*)$", re.IGNORECASE | re.MULTILINE)
_TASKS = ToolSpec(
    "hand_out_tasks",
    "Give tasks to other agents. They work at the same time, each in a copy of the project as it is now, and none of "
    "them sees what the others are doing. You get the report of each one when all are done, and their work is then "
    "in the project. Give each task everything its agent has to know: no agent knows what you know.",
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
_JUDGE = ToolSpec(
    "judge",
    "Record your judgement of one acceptance criterion, when you have checked it. Call it once for every criterion.",
    {
        "type": "object",
        "properties": {
            "criterion": {"type": "integer", "description": "The number of the criterion"},
            "confirmed": {"type": "boolean", "description": "true only if you saw it work in this session"},
            "evidence": {"type": "string", "description": "What you ran and what came out"},
        },
        "required": ["criterion", "confirmed", "evidence"],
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
        report = ""
        for attempt in range(self._s.max_repair_attempts + 1):
            ctx.repo.commit_all("Work that was not committed before the verification")
            criteria = self._s.requirements(ctx)[1]
            report, judged = self._ask_verifier(ctx, criteria, found)
            # What it recorded with its tool counts. Its words are read only for what it did not record.
            found = {**read_verification(report, [c.number for c in criteria]), **judged}
            missing = [c for c in criteria if not found[c.number][0]]
            unhappy = bool(missing) or (not criteria and "not confirmed" in report.lower())
            if not unhappy or attempt == self._s.max_repair_attempts:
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
                f"confirm this:\n{listed or report[-4000:]}\n\nFind the cause of each point and fix it, yourself or by "
                "handing out tasks. Run what the verify agent ran, and see it work, before you finish.",
            )
        criteria = self._s.requirements(ctx)[1]
        confirmed = [found.get(c.number, (False, ""))[0] for c in criteria]
        if not criteria:
            overall = Verdict.NOT_VERIFIED if "not confirmed" in report.lower() else Verdict.VERIFIED
        elif all(confirmed):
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
            "findings": [],
            "decisions": [],
            "files": ctx.repo.changed_files(ctx.workflow.base_commit or "HEAD"),
            "isolation": isolation,
            "language": ctx.toolchain.title_in(ctx.workspace),
            "main_engineer": False,
        }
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
        with self._s.agents.session(LEAD, Activity.LEAD, purpose, ctx.scope(), ctx.cancelled) as agent:
            extra: Extra = {
                _TASKS.name: (_TASKS, lambda given: self._hand_out(ctx, given)),
                _CRITERIA.name: (_CRITERIA, lambda given: self._set_criteria(ctx, given)),
            }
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

    def _set_criteria(self, ctx: RunContext, given: dict[str, Any]) -> ToolResult:
        listed = as_list(given.get("criteria"))
        if listed is None:
            return ToolResult(False, "Give the criteria as a list of texts, one for each criterion.")
        criteria = [str(c).strip() for c in listed if str(c).strip()]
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
        wanted = as_list(given.get("tasks"))  # some models send the list as text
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
            if error is not None and not isinstance(error, AepError):
                raise error
            text = f"Could not be done: {error.message}" if error else run.result()
            told.append(f"## {task['title']} ({task['agent']})\n{text}")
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
            with self._s.agents.session(task.role, activity, task.title, own.scope(task.id), own.cancelled) as agent:
                prompt = (
                    f"{self._s.specification(ctx, task.id)}\n\nThe files of the project:\n"
                    f"{render_tree(own.repo.tracked_files())}\n\n"
                    f"The lead of this work gives you this task. Others work on other tasks at the same time, and you "
                    f"do not see their changes.\n\nYour task: {task.title}\n{task.description}\n\n"
                    "When you are done, call finish and report what you did, what others have to know to use it, and "
                    "what you could not do."
                )
                report = agent.summary = self._work(own, agent, prompt, task.id)
            return self._merge(own, task, report)
        except AepError as exc:
            if not isinstance(exc, OperationCancelled):
                with self._s.db.session() as s:
                    row = s.get_one(Task, task_id)
                    row.last_error = exc.message[:2000]
                    self._s.tasks.transition(s, row, S.FAILED, "lead", exc.message[:1000])
            raise
        finally:
            if not ctx.cancelled():
                places.close(task_id)

    def _merge(self, own: RunContext, task: Task, report: str) -> str:
        """Bring the work of one agent into the project. Where two changed the same lines, the earlier one stays.

        Returns what the lead is told: the report of the agent, and what happened to its work."""
        project = GitRepository(own.home or own.workspace)
        with self._changing(own):
            own.repo.commit_all(f"{task.title}\n\nTask {task.number} by {task.role}")
            before = project.head()
            clashes = [] if own.repo.contains(before) else own.repo.take_over(before, lambda _: False)
            commit = own.repo.head()
            project.fast_forward(commit)
            with self._s.db.session() as s:
                row = s.get_one(Task, task.id)
                note = ""
                if clashes:
                    note = (
                        f"\nTwo agents changed {', '.join(clashes)}. The version of the one that finished first "
                        "stays. What this agent wrote there is lost: check these files."
                    )
                summary = f"{report}{note}".strip()[:8000] or "The agent reports that the task is done."
                evidence = Evidence(
                    workflow_id=own.workflow.id,
                    task_id=task.id,
                    passed=True,
                    summary=summary,
                    checks=[],
                    commit_sha=commit,
                )
                s.add(evidence)
                s.flush()
                if commit != before:
                    files = project.changed_files(before, commit)
                    s.add(
                        ChangeSet(
                            workflow_id=own.workflow.id,
                            task_id=task.id,
                            commit_sha=commit,
                            message=task.title,
                            files=files,
                            verified=False,
                        )
                    )
                self._s.tasks.transition(s, row, S.REVIEW_REQUIRED, task.role)
                self._s.tasks.transition(s, row, S.COMPLETED, "lead", summary[:1000], evidence=evidence.id)
        if clashes:
            message = f"Two agents changed {', '.join(clashes)}. The version of the one that finished first stays"
            self._s.events.emit("task.clash", message[:500], own.scope(task.id), level="warning")
        return summary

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
    ) -> tuple[str, dict[int, tuple[bool, str]]]:
        """Its report, and what it recorded for single criteria."""
        listed = "\n".join(f"AC {c.number}: {c.statement}" for c in criteria)
        numbers = {c.number for c in criteria}
        judged: dict[int, tuple[bool, str]] = {}

        def judge(given: dict[str, Any]) -> ToolResult:
            try:
                number = int(given.get("criterion"))  # type: ignore[arg-type]
            except (TypeError, ValueError):
                number = 0
            if number not in numbers:
                return ToolResult(
                    False, f"There is no criterion {given.get('criterion')}. They are: {sorted(numbers)}."
                )
            confirmed = given.get("confirmed")
            if isinstance(confirmed, str):
                confirmed = confirmed.strip().lower() == "true"
            evidence = str(given.get("evidence") or "").strip()
            if not evidence:
                return ToolResult(False, "Say what you ran and what came out.")
            judged[number] = (bool(confirmed), evidence[:1500])
            left = sorted(numbers - judged.keys())
            return ToolResult(True, f"Recorded. Still to judge: {left}." if left else "Recorded. All are judged.")

        earlier = ""
        if open_ := [f"AC {n}: {text}" for n, (ok, text) in sorted(before.items()) if not ok]:
            earlier = (
                "You did not confirm these the last time, and the work went on since:\n" + "\n".join(open_) + "\n\n"
            )
        if criteria:
            form = (
                f"Check every acceptance criterion against what really happens:\n{listed}\n\n"
                "Record your judgement of each one with the tool judge, as soon as you have checked it: confirmed "
                "only if you saw it work, and with what you ran and what came out. When all are judged, call finish "
                "with a short summary."
            )
        else:
            form = (
                "No acceptance criteria were recorded, so judge by the request: does the software do everything it "
                "asks for? Call finish with what you ran and saw. If something the request asks for does not work, "
                'write a line that starts with "Not confirmed:" for each such thing.'
            )
        with self._s.agents.session(
            VERIFIER, Activity.VERIFY, "Verify the result", ctx.scope(), ctx.cancelled
        ) as agent:
            files = ctx.repo.tracked_files()
            shown = [f for f in ("README.md", MANIFEST) if f in files]
            prompt = (
                f"{self._s.specification(ctx)}\n\nThe files of the project:\n{render_tree(files)}\n\n"
                f"{render_files(ctx.workspace, shown, 6000)}\n\n{earlier}"
                f"Verify this software. Build it, start it, use it and run its tests yourself. {form}"
            )
            extra: Extra = {_JUDGE.name: (_JUDGE, judge)} if criteria else {}
            agent.summary = self._work(ctx, agent, prompt, None, extra)
            return agent.summary, judged

    # Tools

    def _work(
        self, ctx: RunContext, agent: AgentSession, prompt: str, task_id: str | None, extra: Extra | None = None
    ) -> str:
        """Let an agent work with its tools until it says that it is done. Nothing here counts its steps."""
        writes = "write_file" in agent.definition.tools
        permissions = Permissions(frozenset(agent.definition.tools), ("**",) if writes else ())
        keep = permissions.may_write if writes else None
        shell = AgentShell(self._s.broker, ctx.workspace, ctx.scope(task_id), ctx.cancelled, agent.run_id, keep)

        def save_todo(items: list[dict[str, str]]) -> None:
            with self._s.db.session() as s:
                s.get_one(AgentRun, agent.run_id).todo = items
            self._s.events.emit("agent.todo", "The todo list changed", agent.scope, items=items)

        actions = Actions(
            run_tests=lambda: ToolResult(False, "Run the tests of the project with run_command."),
            run_script=lambda name: self._s.verifier.script(ctx, name, task_id),
            syntax_problem=lambda path, content: None,  # what an agent writes is its own affair
            is_new=lambda path: ctx.repo.committed_text(path) is None,
        )
        tools = {**agent_tools(shell, save_todo, "run_command" in agent.definition.tools), **(extra or {})}
        toolbox = Toolbox(ctx.workspace, permissions, actions, tools)
        try:
            return agent.work(prompt, toolbox, before_call=lambda: self._may_go_on(ctx))
        except (AgentStalledError, DegenerateOutputError) as exc:
            self._s.events.emit("agent.stalled", exc.message, agent.scope, level="warning")
            return f"Stopped early: {exc.message}"
        finally:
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
