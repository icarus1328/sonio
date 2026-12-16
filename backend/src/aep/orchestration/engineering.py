"""Engineering nodes: implementing tasks, verifying them, and repairing failures."""

import re

from sqlalchemy import select

from aep.agents.loop import AgentStalledError
from aep.agents.runner import AgentSession
from aep.agents.schemas import Diagnosis, normalise_path
from aep.agents.skills import Activity
from aep.database.models import AgentRun, ChangeSet, Evidence, Task
from aep.domain.errors import DegenerateOutputError
from aep.domain.states import TaskState
from aep.model_runtime.gateway import warmer
from aep.orchestration.context import RunContext, files_in_output, render_files
from aep.orchestration.planning import known_failures
from aep.orchestration.quality import careless_edits, unused_offers
from aep.orchestration.services import Services, State
from aep.orchestration.verification import Check, TestOutcome, describe_failure
from aep.testing.acceptance import batch_of, inspect_acceptance_tests
from aep.testing.programs import find_programs
from aep.testing.toolchains import normalise
from aep.tools.toolbox import Actions, Permissions, Toolbox, ToolResult

_IMPORT_TO_PACKAGE = {"yaml": "pyyaml", "dateutil": "python-dateutil", "multipart": "python-multipart"}


class EngineeringNodes:
    def __init__(self, services: Services) -> None:
        self._s = services

    # Dispatch

    def dispatch(self, state: State) -> State:
        with self._s.db.session() as s:
            task = self._s.tasks.next_ready(s, state["workflow_id"])
            return {"task_id": task.id if task else None, "failure": None}

    # Implementation

    def implement(self, state: State) -> State:
        ctx = self._s.context(state)
        task = self._begin(state)
        activity = Activity.ACCEPTANCE if task.kind == "acceptance_tests" else Activity.IMPLEMENT
        with self._s.agents.session(task.role, activity, task.title, ctx.scope(task.id), ctx.cancelled) as agent:
            prompt = self._task_prompt(ctx, task, agent.context_chars)
            agent.summary = self._work(ctx, task, agent, prompt, self._writable(ctx, task))
        self._submit(task.id, agent.summary)
        return {"failure": None}

    def _begin(self, state: State) -> Task:
        with self._s.db.session() as s:
            task = s.get_one(Task, state["task_id"])
            self._s.tasks.begin_work(s, task, "orchestrator")
            return task

    def _submit(self, task_id: str, summary: str | None) -> None:
        """The agent's claim only ever leads to review, whatever it says."""
        with self._s.db.session() as s:
            task = s.get_one(Task, task_id)
            self._s.tasks.transition(s, task, TaskState.REVIEW_REQUIRED, task.role, (summary or "")[:1000])

    def _work(
        self, ctx: RunContext, task: Task, agent: AgentSession, prompt: str, writable: list[str], heat: float = 0.0
    ) -> str:
        # Several files need more steps than one. The share for each further file is smaller, as reading is done once.
        steps = self._s.agent_max_steps + 8 * (len(task.owned_paths) - 1)
        return self.attempt(agent, prompt, self.toolbox(ctx, agent, writable, task), heat, steps)

    def attempt(
        self, agent: AgentSession, prompt: str, toolbox: Toolbox, heat: float = 0.0, max_steps: int | None = None
    ) -> str:
        temperature = warmer(agent.model.temperature, heat)
        try:
            return agent.work(prompt, toolbox, max_steps=max_steps or self._s.agent_max_steps, temperature=temperature)
        except (AgentStalledError, DegenerateOutputError) as exc:
            # Not fatal: the files may be fine. Verification decides.
            self._s.events.emit("agent.stalled", exc.message, agent.scope, level="warning")
            return f"Stopped early: {exc.message}"

    def toolbox(self, ctx: RunContext, agent: AgentSession, writable: list[str], task: Task | None) -> Toolbox:
        task_id = task.id if task else None
        writable = ctx.writable(writable)

        def run_tests() -> ToolResult:
            build = self._s.verifier.build(ctx, task_id)
            if build.status != "passed":
                return ToolResult(False, f"The project does not compile:\n{build.detail}")
            outcome = self._s.verifier.tests(ctx, "agent", task_id, known_failures(self._s, ctx.workflow.id))
            return ToolResult(outcome.check.status != "failed", f"{outcome.check.detail}\n\n{outcome.output[-5000:]}")

        def check_finish() -> str | None:
            return "; ".join(self._task_problems(ctx, task)) or None if task else None

        def check_quality() -> str | None:
            problems = []
            for path in (p for p in writable if p.endswith(".py") and not p.startswith("tests/")):
                file = ctx.workspace / path
                if file.is_file():
                    after = file.read_text("utf-8", errors="replace")
                    problems += [f"{path}: {p}" for p in careless_edits(path, ctx.repo.committed_text(path), after)]
            problems += self._unused(ctx, task)
            return "; ".join(problems) or None

        def run_script(name: str) -> ToolResult:
            return self._s.verifier.script(ctx, name, task_id)

        permissions = Permissions(frozenset(agent.definition.tools), tuple(writable))
        return Toolbox(ctx.workspace, permissions, Actions(run_tests, run_script, check_finish, check_quality))

    def _unused(self, ctx: RunContext, task: Task | None) -> list[str]:
        """Handovers that went wrong. Judged by whoever writes the last part, when everything exists."""
        if task is None or task.kind != "implementation":
            return []
        with self._s.db.session() as s:
            others = select(Task).where(Task.workflow_id == ctx.workflow.id, Task.kind == "implementation")
            if any(t.id != task.id and t.state != TaskState.COMPLETED for t in s.scalars(others)):
                return []
        files = [f for f in ctx.product_files() if f.endswith(".py")]
        if not find_programs(ctx.workspace, files):
            return []  # a library is there to be used by others
        texts = {f: (ctx.workspace / f).read_text("utf-8", errors="replace") for f in files}
        if not (unused := unused_offers(texts)):
            return []
        question = "but nothing in the program uses it. Is a call missing? If it is not needed, say so and finish again"
        return [f"{', '.join(unused[:8])}, {question}"]

    def _notes(self, ctx: RunContext, task: Task) -> str:
        """What the engineers before this one reported, since nobody remembers the work of another."""
        with self._s.db.session() as s:
            done = select(Task).where(Task.workflow_id == ctx.workflow.id, Task.state == TaskState.COMPLETED)
            runs = {
                t.title: s.scalar(
                    select(AgentRun.summary)
                    .where(AgentRun.task_id == t.id, AgentRun.role != "debugging_engineer")
                    .where(AgentRun.summary.is_not(None))
                    .order_by(AgentRun.created_at.desc())
                    .limit(1)
                )
                for t in s.scalars(done.order_by(Task.number))
                if t.id != task.id
            }
        listed = "\n".join(f"- {title}: {summary[:600]}" for title, summary in runs.items() if summary)
        return f"Already finished by other engineers:\n{listed}\n\n" if listed else ""

    @staticmethod
    def _unit_test_path(task: Task) -> str:
        stem = re.sub(r"\W+", "_", task.owned_paths[0].rsplit("/", 1)[-1].removesuffix(".py")).strip("_")
        return f"tests/unit/test_{task.workflow_id[:8]}_{task.number}_{stem}.py"

    def _writable(self, ctx: RunContext, task: Task) -> list[str]:
        if task.kind == "acceptance_tests":
            return [*task.owned_paths, f"{ctx.acceptance_dir}/**"]
        packages = {f"{p.rsplit('/', 1)[0]}/__init__.py" for p in task.owned_paths if "/" in p}
        return [*task.owned_paths, self._unit_test_path(task), *sorted(packages)]

    def _task_prompt(self, ctx: RunContext, task: Task, budget: int) -> str:
        _, criteria = self._s.requirements(ctx)
        specification = self._s.specification(ctx)
        architecture = self._s.render_architecture(ctx)
        installed = ", ".join(ctx.toolchain.declared_packages(ctx.workspace)) or "none"
        head = f"Specification:\n{specification}\n\nArchitecture:\n{architecture}\n\nInstalled packages: {installed}\n"
        remaining = max(budget - len(head), 3000)
        if task.kind == "acceptance_tests":
            files = ctx.product_files()
            mine = batch_of(task.owned_paths[0], {c.number for c in criteria})
            listed = "\n".join(f"{c.number}. {c.statement}" for c in criteria if c.number in mine)
            return (
                f"{head}\nSource files:\n{render_files(ctx.workspace, files, remaining)}\n\n"
                f"Your task: write the acceptance tests in {task.owned_paths[0]}. Cover exactly these criteria, naming "
                f"tests test_ac_<number>_<what_it_checks>. Other files test the others.\n{listed}"
            )
        existing = [*task.owned_paths, *ctx.product_files()]
        return (
            f"{head}\nExisting files:\n{render_files(ctx.workspace, existing, remaining)}\n\n"
            f"{self._notes(ctx, task)}Your task: {task.title}\n{task.description}\n\n"
            f"Files your task owns: {', '.join(task.owned_paths)}\n"
            f"Unit test file: {self._unit_test_path(task)}\n"
        )

    # Verification

    def _task_problems(self, ctx: RunContext, task: Task) -> list[str]:
        """What is missing from a task's output, judged from files alone."""
        missing = [p for p in task.owned_paths if not (ctx.workspace / p).is_file()]
        problems = [f"{p} does not exist" for p in missing]
        if task.kind == "acceptance_tests":
            if not missing:
                file = task.owned_paths[0]
                numbers = batch_of(file, {c.number for c in self._s.requirements(ctx)[1]})
                programs = find_programs(ctx.workspace, ctx.product_files())
                report = inspect_acceptance_tests(ctx.workspace, ctx.acceptance_dir, numbers, programs, file)
                problems += report.problems
        elif any(p.endswith(".py") and not p.endswith("__init__.py") for p in task.owned_paths):
            test = self._unit_test_path(task)
            if not (ctx.workspace / test).is_file():
                problems.append(f"the unit test file {test} does not exist")
        return problems

    def verify(self, state: State) -> State:
        ctx = self._s.context(state)
        with self._s.db.session() as s:
            task = s.get_one(Task, state["task_id"])
        if task.state == TaskState.COMPLETED:  # a crash after the commit below, before the checkpoint
            return {"failure": None}
        problems = self._task_problems(ctx, task)
        checks = [Check("deliverables", "failed" if problems else "passed", "; ".join(problems) or "All files exist.")]
        checks.append(self._s.verifier.build(ctx, task.id))
        outcome: TestOutcome | None = None
        if checks[-1].status == "passed":
            outcome = self._s.verifier.tests(ctx, "task", task.id, known_failures(self._s, ctx.workflow.id))
            checks.append(outcome.check)
            checks += self._start_checks(ctx, task)
        passed = all(c.status == "passed" for c in checks)
        failure = None if passed else describe_failure(checks, outcome)
        if failure is None or task.attempts >= self._s.max_repair_attempts:
            self._record(ctx, task, checks, failure)
        else:
            self._fail(task.id, failure)
        return {"failure": failure}

    def _start_checks(self, ctx: RunContext, task: Task) -> list[Check]:
        """Start the programs that this task can be responsible for."""
        files = {p.removesuffix(".py").removesuffix("/__main__").replace("/", ".") for p in task.owned_paths}
        programs = find_programs(ctx.workspace, ctx.product_files())
        mine = [p for p in programs if p in files or task.kind == "acceptance_tests"]
        return [self._s.verifier.starts(ctx, p, task.id) for p in mine]

    def _fail(self, task_id: str, failure: str) -> None:
        with self._s.db.session() as s:
            task = s.get_one(Task, task_id)
            task.last_error = failure
            if task.state != TaskState.FAILED:
                self._s.tasks.transition(s, task, TaskState.FAILED, "verifier", failure[:1000])

    def _record(self, ctx: RunContext, task: Task, checks: list[Check], failure: str | None) -> None:
        """Commit the result and store the evidence, whether it passed or the attempts are used up."""
        label = "" if failure is None else "[unverified] "
        before = ctx.repo.head()
        commit = ctx.repo.commit_all(f"{label}{task.title}\n\nTask {task.number} by {task.role}") or before
        with self._s.db.session() as s:
            row = s.get_one(Task, task.id)
            summary = "; ".join(f"{c.name}: {c.status}" for c in checks)
            evidence = Evidence(
                workflow_id=ctx.workflow.id,
                task_id=task.id,
                passed=failure is None,
                summary=summary,
                checks=[c.as_dict() for c in checks],
                commit_sha=commit,
            )
            s.add(evidence)
            s.flush()
            if commit != before:
                s.add(
                    ChangeSet(
                        workflow_id=ctx.workflow.id,
                        task_id=task.id,
                        commit_sha=commit,
                        message=f"{label}{task.title}",
                        files=ctx.repo.changed_files(before, commit),
                        verified=failure is None,
                    )
                )
            if failure is None:
                row.last_error = None
                self._s.tasks.transition(s, row, TaskState.COMPLETED, "verifier", summary, evidence=evidence.id)
        if failure is not None:
            self._fail(task.id, failure)

    def after_verify(self, state: State) -> str:
        if not state.get("failure"):
            return "dispatch"
        with self._s.db.session() as s:
            attempts = s.get_one(Task, state["task_id"]).attempts
        return "repair" if attempts < self._s.max_repair_attempts else "dispatch"

    # Repair

    def repair(self, state: State) -> State:
        ctx = self._s.context(state)
        failure = state.get("failure") or "Unknown failure"
        task = self._begin(state)
        with self._s.db.session() as s:
            row = s.get_one(Task, task.id)
            row.attempts += 1
            attempt = row.attempts
            in_task = (AgentRun.task_id == task.id) & (AgentRun.role == "debugging_engineer")
            earlier = [r.summary for r in s.scalars(select(AgentRun).where(in_task).order_by(AgentRun.created_at))]
        limit = self._s.max_repair_attempts
        self._s.events.emit(
            "repair.started", f"Repair attempt {attempt} of {limit}", ctx.scope(task.id), attempt=attempt
        )
        if self._install_missing_package(ctx, failure):
            self._submit(task.id, "Installed a missing approved package.")
            return {}
        diagnosis = self._diagnose(ctx, task, failure, [e for e in earlier if e])
        role, writable = self._repair_owner(ctx, task, diagnosis)
        # Repeating the same approach at the same temperature tends to repeat the same mistake.
        heat = 0.15 * (attempt - 1)
        purpose = f"Repair: {task.title}"
        with self._s.agents.session(role, Activity.REPAIR, purpose, ctx.scope(task.id), ctx.cancelled) as agent:
            specification = self._s.specification(ctx)
            paths = [*diagnosis.files, *files_in_output(failure, ctx.repo.tracked_files()), *task.owned_paths]
            prompt = (
                f"Specification:\n{specification}\n\nArchitecture:\n{self._s.render_architecture(ctx)}\n\n"
                f"Relevant files:\n{render_files(ctx.workspace, paths, agent.context_chars // 2)}\n\n"
                f"A check failed:\n{failure[:5000]}\n\n"
                f"Diagnosis by the debugging engineer: {diagnosis.root_cause}\n"
                f"Suggested fix: {diagnosis.fix_instructions}\n\n"
                f"Fix the cause in these files only: {', '.join(writable)}. Make the smallest change that is correct. "
                "Never weaken or remove a correct test to make it pass. Run the tests, then finish."
            )
            agent.summary = self._work(ctx, task, agent, prompt, writable, heat)
        self._submit(task.id, agent.summary)
        return {}

    def _diagnose(self, ctx: RunContext, task: Task, failure: str, earlier: list[str]) -> Diagnosis:
        purpose = f"Diagnose: {task.title}"
        with self._s.agents.session(
            "debugging_engineer", Activity.DIAGNOSE, purpose, ctx.scope(task.id), ctx.cancelled
        ) as agent:
            known = ctx.repo.tracked_files()
            unit_test = self._unit_test_path(task)
            paths = [*files_in_output(failure, known), *task.owned_paths, unit_test, *ctx.product_files()]
            prompt = (
                f"Specification:\n{self._s.specification(ctx)}\n\n"
                f"Relevant files:\n{render_files(ctx.workspace, paths, agent.context_chars // 2)}\n\n"
                f"Failure while verifying task '{task.title}':\n{failure[:7000]}\n\n"
            )
            if earlier:
                listed = "\n".join(f"{n}. {text}" for n, text in enumerate(earlier[-4:], 1))
                prompt += (
                    f"Earlier diagnoses of this task:\n{listed}\nThe task still fails. If this is the same failure, a "
                    "diagnosis was wrong or its repair incomplete. Compare them with the files as they are now, and "
                    "check whether the expected value in the test is itself correct.\n\n"
                )
            notes = self.attempt(
                agent,
                prompt + "Investigate with your tools. Then call finish with the root cause and the facts proving it.",
                self.toolbox(ctx, agent, [], None),
                max_steps=10,
            )
            prompt += f"Notes from your investigation:\n{notes}\n\nState your diagnosis."

            def validate(diagnosis: Diagnosis) -> None:
                diagnosis.files = [normalise_path(f) for f in diagnosis.files]
                if diagnosis.fault == "acceptance_test" and task.kind != "acceptance_tests":
                    raise ValueError("No acceptance test belongs to this task. The fault is elsewhere.")

            diagnosis = agent.structured(prompt, Diagnosis, validate)
            agent.summary = f"[{diagnosis.fault}] {diagnosis.root_cause} Fix: {diagnosis.fix_instructions}"[:1500]
        message, scope = diagnosis.root_cause[:500], ctx.scope(task.id)
        self._s.events.emit("repair.diagnosed", message, scope, fault=diagnosis.fault, files=diagnosis.files)
        return diagnosis

    def _repair_owner(self, ctx: RunContext, task: Task, diagnosis: Diagnosis) -> tuple[str, list[str]]:
        """Who repairs, and what they may touch. Engineers never get write access to acceptance tests."""
        if diagnosis.fault == "acceptance_test":
            # A wrong expectation is often repeated in a unit test, which then has to change with it.
            return "qa_engineer", [f"{ctx.acceptance_dir}/**", "tests/unit/**"]
        if task.kind == "acceptance_tests" and self._task_problems(ctx, task):
            return "qa_engineer", [f"{ctx.acceptance_dir}/**"]  # tests are missing: nothing else to repair yet
        role = task.role if task.kind == "implementation" else "backend_engineer"
        product = set(ctx.product_files())
        named = [f for f in diagnosis.files if f in product and f.endswith(".py")]
        owned = task.owned_paths if task.kind == "implementation" else []
        return role, list(dict.fromkeys([*owned, *named, "tests/unit/**"]))

    def _install_missing_package(self, ctx: RunContext, failure: str) -> bool:
        match = re.search(r"No module named '([\w]+)", failure)
        if not match or (ctx.workspace / match[1]).exists() or (ctx.workspace / f"{match[1]}.py").exists():
            return False
        package = _IMPORT_TO_PACKAGE.get(match[1], match[1].replace("_", "-"))
        installed = {normalise(p) for p in ctx.toolchain.declared_packages(ctx.workspace)}
        if ctx.toolchain.unapproved([package]) or normalise(package) in installed:
            return False
        ctx.toolchain.install(ctx.workspace, [package])
        ctx.toolchain.declare(ctx.workspace, [package])
        self._s.broker.prepare_workspace(ctx.workspace)
        self._s.events.emit("environment.package", f"Installed approved package {package}", ctx.scope())
        return True
