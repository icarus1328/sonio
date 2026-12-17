"""Engineering nodes: implementing tasks, verifying them, and repairing failures."""

import posixpath
import threading
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path

from sqlalchemy import select

from aep.agents.loop import AgentStalledError
from aep.agents.roles import MAIN_ENGINEER, SETUP_ENGINEER
from aep.agents.runner import AgentSession
from aep.agents.schemas import Diagnosis, normalise_path
from aep.agents.skills import Activity
from aep.database.models import AgentRun, ChangeSet, Evidence, Task, TestResult, TestRun, Workflow
from aep.domain.errors import AepError, DegenerateOutputError, OperationCancelled, PolicyViolationError
from aep.domain.states import TaskState
from aep.model_runtime.gateway import warmer
from aep.orchestration.context import RunContext, files_in_output, is_test, render_files, render_tree
from aep.orchestration.services import Services, State, known_failures
from aep.orchestration.verification import Check, TestOutcome, describe_failure
from aep.testing.acceptance import batch_of
from aep.testing.any_toolchain import EXAMPLE, MANIFEST, tag
from aep.testing.profile import Toolchain
from aep.tools.commands import for_windows, requested_packages
from aep.tools.toolbox import Actions, Permissions, Toolbox, ToolResult


class SetupFailedError(AepError):
    code = "setup_failed"


class EngineeringNodes:
    def __init__(self, services: Services) -> None:
        self._s = services
        self._merging: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)

    # Dispatch

    def dispatch(self, state: State) -> State:
        if self._s.parallel(self._s.context(state)) > 1:
            return {"task_id": None, "failure": None, "parallel": True}
        with self._s.db.session() as s:
            task = self._s.tasks.next_ready(s, state["workflow_id"])
            return {"task_id": task.id if task else None, "failure": None, "parallel": False}

    @staticmethod
    def after_dispatch(state: State) -> str:
        if state.get("parallel"):
            return "team"
        return "implement" if state.get("task_id") else "review"

    # Tools and packages

    def set_up(self, ctx: RunContext, packages: list[str]) -> None:
        """Let an agent install what the project needs and write down its commands. Once for each project."""
        if not isinstance(ctx.toolchain.manifest(ctx.workspace), str):
            return

        def problem() -> str | None:
            build = self._s.verifier.build(ctx)
            return build.detail if build.status != "passed" else None

        failure: str | None = None
        for attempt in (1, 2):
            if attempt > 1:  # a new start helps more than repairing a muddle
                ctx.repo.stash("First attempt to set up the project")
                self._s.broker.sandbox_of(ctx.workspace).clear()
            summary = self._set_up_once(ctx, packages, problem, failure)
            if (failure := problem() or self._setup_failure(ctx)) is None:
                break
            self._s.events.emit("environment.setup", "The setup does not work yet", ctx.scope(), level="warning")
        if isinstance(wrong := ctx.toolchain.manifest(ctx.workspace), str):
            raise SetupFailedError(f"The project could not be set up. {wrong}\n{summary}"[:2000])
        with self._s.db.session() as s:
            row = s.get_one(Workflow, ctx.workflow.id)
            row.architecture = {**(row.architecture or {}), "setup": summary}

    def _setup_failure(self, ctx: RunContext) -> str | None:
        outcome = self._s.verifier.tests(ctx, "setup")
        if outcome.check.status != "passed":
            return f"{outcome.check.detail}\n{outcome.output[-1500:]}"
        return self._unseen(ctx, [0], outcome)

    def _set_up_once(
        self, ctx: RunContext, packages: list[str], problem: Callable[[], str | None], failure: str | None
    ) -> str:
        earlier = ""
        if failure:
            earlier = f"An earlier attempt was set aside. Its end:\n{failure[-2000:]}\n\nStart again, differently. "
        title = "Set up the tools and the project"
        with self._s.agents.session(SETUP_ENGINEER, Activity.SETUP, title, ctx.scope(), ctx.cancelled) as agent:
            files = [f for f in ctx.repo.tracked_files() if f.count("/") < 3 and not is_test(f)]
            prompt = (
                f'What the developer asked for:\n"""\n{ctx.workflow.request}\n"""\n\n'
                f"Architecture:\n{self._s.render_architecture(ctx)}\n"
                f"Packages that the architecture wants: {', '.join(packages) or 'none'}\n"
                f"{self._s.parts(ctx)}\n\n"
                f"Files of the project:\n{render_tree(ctx.repo.tracked_files())}\n\n"
                f"{render_files(ctx.workspace, files, agent.context_chars // 4)}\n\n"
                f"About the technology:\n{ctx.toolchain.guide(ctx.workspace, 'engineer')}\n\n"
                f"Write {MANIFEST} like this example, for the real language. `kind` is program for a command line, web "
                "for a server or page, which has to listen on the port in the variable PORT, and window for a program "
                f"with its own window:\n{EXAMPLE}\n\n"
                f"Write one small test that really runs and whose name contains {tag(0, ctx.acceptance_dir)}. You are "
                "finished when the output of the test command shows that name.\n\n"
                f"{earlier}Prepare this project."
            )
            toolbox = self.toolbox(ctx, agent, ["**"], None, problem, [0])
            agent.summary = self.attempt(agent, prompt, toolbox, max_steps=2 * self._s.agent_max_steps)
        return agent.summary

    # Implementation

    def implement(self, state: State) -> State:
        return self.implement_in(self._s.context(state), state)

    def implement_in(self, ctx: RunContext, state: State) -> State:
        task = self._begin(state)
        activity = Activity.ACCEPTANCE if task.kind == "acceptance_tests" else Activity.IMPLEMENT
        if task.role == MAIN_ENGINEER:
            activity = Activity.BUILD
        with self._s.agents.session(task.role, activity, task.title, ctx.scope(task.id), ctx.cancelled) as agent:
            prompt = self._task_prompt(ctx, task, agent.context_chars)
            agent.summary = self._work(ctx, task, agent, prompt, self._writable(ctx, task))
        self.submit(task.id, agent.summary)
        return {"failure": None}

    def _begin(self, state: State) -> Task:
        with self._s.db.session() as s:
            task = s.get_one(Task, state["task_id"])
            self._s.tasks.begin_work(s, task, "orchestrator")
            return task

    def submit(self, task_id: str, summary: str | None) -> None:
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

    def toolbox(
        self,
        ctx: RunContext,
        agent: AgentSession,
        writable: list[str],
        task: Task | None,
        problem: Callable[[], str | None] = lambda: None,
        named: list[int] | None = None,
    ) -> Toolbox:
        """`named` are the numbers that have to occur in the names of tests."""
        task_id = task.id if task else None
        if self._names_tests(ctx, task):
            named = [c.number for c in self._s.requirements(ctx)[1]]
        if ctx.free and writable:  # the tools of a language make files that nobody can know in advance
            writable = ["**"]

        def run_tests() -> ToolResult:
            build = self._s.verifier.build(ctx, task_id)
            if build.status != "passed":
                return ToolResult(False, f"The project does not build. {build.detail}")
            outcome = self._s.verifier.tests(ctx, "agent", task_id, self._known(ctx, task))
            unseen = self._unseen(ctx, named or [], outcome)
            text = f"{outcome.check.detail}\n{unseen or ''}\n\n{outcome.output[-5000:]}"
            return ToolResult(outcome.check.status != "failed" and not unseen, text)

        def check_finish() -> str | None:
            return "; ".join(self._task_problems(ctx, task)) or None if task else problem()

        def check_quality() -> str | None:
            problems = []
            for path in (p for p in writable if ctx.toolchain.is_source(p) and not is_test(p)):
                file = ctx.workspace / path
                if file.is_file():
                    after = file.read_text("utf-8", errors="replace")
                    problems += [
                        f"{path}: {p}" for p in ctx.toolchain.careless_edits(path, ctx.repo.committed_text(path), after)
                    ]
            problems += self._unused(ctx, task)
            return "; ".join(problems) or None

        def run_script(name: str) -> ToolResult:
            return self._s.verifier.script(ctx, name, task_id)

        permissions = Permissions(frozenset(agent.definition.tools), tuple(writable))

        def run_command(command: str, folder: str, seconds: float) -> ToolResult:
            command = for_windows(command)
            request = requested_packages(command)
            engine = "node" if request and request[0] in ("npm", "pnpm", "yarn") else "python"
            if request is None or (ctx.free and all(t.profile.engine != engine for t in ctx.toolchain.languages)):
                keep = permissions.may_write if ctx.free and writable else None
                return self._s.verifier.command(ctx, command, folder, task_id, seconds, keep)
            if not writable:
                raise PolicyViolationError("You investigate and cannot install anything. Report that it is missing.")
            return self._install(ctx, request[1], engine)

        actions = Actions(
            run_tests,
            run_script,
            check_finish,
            check_quality,
            run_command=run_command,
            syntax_problem=ctx.toolchain.syntax_problem,
            is_new=lambda path: ctx.repo.committed_text(path) is None,
            scratch=f"{ctx.test_root}{ctx.main_language.profile.scratch}",
        )
        return Toolbox(ctx.workspace, permissions, actions)

    @staticmethod
    def _unseen(ctx: RunContext, named: list[int], outcome: TestOutcome) -> str | None:
        """Numbers of tests that the test command does not name in its output."""
        if outcome.check.status != "passed":
            return None
        seen = {c.criterion() for c in outcome.cases if c.name.startswith(f"{ctx.acceptance_dir}/")}
        missing = [n for n in named if n not in seen]
        if not missing:
            return None
        names = ", ".join(tag(n, ctx.acceptance_dir) for n in missing)
        return (
            f"The output of the test command shows no test that ran and contains {names} in its name. Write these "
            f"tests, or let the test command in {MANIFEST} print the name of every test."
        )

    @staticmethod
    def _names_tests(ctx: RunContext, task: Task | None) -> bool:
        return bool(task and task.role == MAIN_ENGINEER and ctx.main_language.profile.engine == "any")

    def _install(self, ctx: RunContext, packages: list[str], engine: str) -> ToolResult:
        """Install packages that an agent asks for. What is not approved yet, the developer decides."""
        language = next((t for t in ctx.toolchain.languages if t.profile.engine == engine), None)
        if language is None:
            return ToolResult(False, f"This project is written in {ctx.toolchain.title}.")
        declared = {language.package_name(p) for p in language.declared_packages(ctx.workspace)}
        new = [p for p in language.needed(packages) if language.package_name(p) not in declared]
        if not new:
            return ToolResult(True, "Nothing to do: everything is already installed or part of the language.")
        for package in ctx.toolchain.unapproved({language.profile.name: new}) if self._s.ask_for_packages else []:
            if refusal := self._s.extra_package(ctx, package):
                return ToolResult(False, refusal)
        try:
            self._install_now(ctx, language, new)
        except AepError as exc:
            if exc.code not in ("toolchain_error", "install_failed", "invalid_input"):
                raise
            return ToolResult(False, exc.message)
        return ToolResult(True, f"Installed {', '.join(new)}.")

    def _install_now(self, ctx: RunContext, language: Toolchain, packages: list[str]) -> None:
        if ctx.home:
            self._install_for_all(ctx, ctx.home, language, packages)
        else:
            self._install_in(ctx, language, packages)

    def _install_for_all(self, ctx: RunContext, home: Path, language: Toolchain, packages: list[str]) -> None:
        """Install for a project on which several agents work. Meanwhile nothing of it runs."""
        shared = replace(ctx, workspace=home, home=None)
        with self.merging(ctx), self._s.broker.quiet(home, ctx.cancelled):
            before = shared.repo.head()
            try:
                self._install_in(shared, language, packages)
            finally:
                commit = shared.repo.commit_all(f"Add {', '.join(packages)}"[:200])
            for file in shared.repo.changed_files(before, commit) if commit else []:
                path = str(file["path"])
                (ctx.workspace / path).write_bytes((home / path).read_bytes())

    @contextmanager
    def merging(self, ctx: RunContext) -> Iterator[None]:
        """Only one agent at a time changes the project itself."""
        lock = self._merging[ctx.project.id]
        while not lock.acquire(timeout=0.2):
            if ctx.cancelled():
                raise OperationCancelled("Stopped.")
        try:
            yield
        finally:
            lock.release()

    def _install_in(self, ctx: RunContext, language: Toolchain, packages: list[str]) -> None:
        # Everything together, so that versions fit to each other.
        wanted = [*language.declared_packages(ctx.workspace), *packages]
        language.install(ctx.workspace, wanted, partial(self._s.broker.install, cancelled=ctx.cancelled))
        language.declare(ctx.workspace, packages)
        self._s.broker.prepare_workspace(ctx.workspace)
        self._s.events.emit("environment.package", f"Installed {', '.join(packages)}"[:500], ctx.scope())

    def _unused(self, ctx: RunContext, task: Task | None) -> list[str]:
        """Handovers that went wrong. Judged by whoever writes the last part, when everything exists."""
        if task is None or task.kind != "implementation":
            return []
        with self._s.db.session() as s:
            others = select(Task).where(Task.workflow_id == ctx.workflow.id, Task.kind == "implementation")
            if any(t.id != task.id and t.state != TaskState.COMPLETED for t in s.scalars(others)):
                return []
        files = [f for f in ctx.product_files() if ctx.toolchain.is_source(f)]
        if ctx.project.origin != "new":
            return []  # much in existing code is there for others
        texts = {f: (ctx.workspace / f).read_text("utf-8", errors="replace") for f in files}
        if not (unused := ctx.toolchain.unused_offers(ctx.workspace, texts)):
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

    def _meanwhile(self, ctx: RunContext, task: Task) -> str:
        """What others are writing at the same time, and this engineer cannot see yet."""
        if not ctx.home:
            return ""
        with self._s.db.session() as s:
            others = select(Task).where(Task.workflow_id == ctx.workflow.id, Task.state != TaskState.COMPLETED)
            files = [p for t in s.scalars(others.order_by(Task.number)) if t.id != task.id for p in t.owned_paths]
        missing = [p for p in files if not (ctx.workspace / p).is_file() and not is_test(p)]
        if not missing:
            return ""
        return (
            f"Other engineers write these files at the same time or later: {', '.join(missing)}. Do not write them and "
            "do not wait for them. Rely on their signatures in the architecture.\n\n"
        )

    def _known(self, ctx: RunContext, task: Task | None) -> frozenset[str]:
        """Tests whose failure says nothing about this task."""
        known = known_failures(self._s, ctx.workflow.id)
        if not ctx.home or task is None:
            return known
        with self._s.db.session() as s:  # work that was given up, in which others have no part
            given_up = select(Task.id).where(
                Task.workflow_id == ctx.workflow.id,
                Task.state == TaskState.FAILED,
                Task.attempts >= self._s.max_repair_attempts,
                Task.id != task.id,
            )
            for other in s.scalars(given_up).all():
                last = select(TestRun.id).where(TestRun.task_id == other).order_by(TestRun.created_at.desc()).limit(1)
                failed = TestResult.outcome.in_(["failed", "error"])
                names = select(TestResult.name).where(TestResult.test_run_id == last.scalar_subquery(), failed)
                known |= frozenset(s.scalars(names))
        return known

    @staticmethod
    def _test_hints(ctx: RunContext, test: str, sources: Sequence[str] = ()) -> str:
        """What a test needs to reach the code. Models often get relative paths wrong, and then try to change others."""
        hints = ""
        source = next((p for p in sources or ctx.designed if ctx.toolchain.is_source(p) and not is_test(p)), None)
        if source and not test.endswith(".py") and not source.endswith(".py"):
            path = posixpath.relpath(source, posixpath.dirname(test))
            hints += (
                f'\nIn this test file, {source} is imported like this: from "{path}"\n'
                f"To start it as a process, name it as {source}: tests run in the project root.\n"
            )
        if not sources and (programs := list(ctx.programs())):
            hints += (
                f"The program exists already and is started with `{programs[0]}`. Every test has to start it as a "
                "process and look at its output and exit code. Do not import its functions.\n"
            )
        return hints

    @staticmethod
    def _tested_files(ctx: RunContext, task: Task) -> list[str]:
        """The files of a task that need unit tests. The main engineer writes acceptance tests instead."""
        if task.kind == "acceptance_tests" or task.role == MAIN_ENGINEER:
            return []
        return [p for p in task.owned_paths if (t := ctx.toolchain.of(p)) and t.needs_unit_test(p)]

    @staticmethod
    def _unit_test_path(ctx: RunContext, task: Task) -> str:
        source = next((p for p in task.owned_paths if ctx.toolchain.is_source(p)), task.owned_paths[0])
        language = ctx.toolchain.of(source) or ctx.main_language
        return language.unit_test(ctx.workspace, source, f"{task.workflow_id[:8]}_{task.number}")

    def _writable(self, ctx: RunContext, task: Task) -> list[str]:
        if task.kind == "acceptance_tests":
            return [*task.owned_paths, f"{ctx.acceptance_dir}/**"]
        folders = {p.rsplit("/", 1)[0] for p in task.owned_paths if p.endswith(".py") and "/" in p and not is_test(p)}
        packages = sorted(f"{f}/__init__.py" for f in folders)
        if task.role == MAIN_ENGINEER:
            return [*task.owned_paths, f"{ctx.acceptance_dir}/**", *ctx.unit_tests, *packages]
        return [*task.owned_paths, self._unit_test_path(ctx, task), *packages]

    def _task_prompt(self, ctx: RunContext, task: Task, budget: int) -> str:
        _, criteria = self._s.requirements(ctx)
        specification = self._s.specification(ctx)
        architecture = self._s.render_architecture(ctx)
        installed = ", ".join(ctx.toolchain.declared_packages(ctx.workspace)) or "none"
        if setup := (ctx.workflow.architecture or {}).get("setup"):
            installed += f"\nThe setup engineer reports: {setup}"
        part = "tests" if task.kind == "acceptance_tests" else "engineer"
        guide = ctx.toolchain.guide(ctx.workspace, part)
        if task.role == MAIN_ENGINEER:
            guide += f"\n\nFor the acceptance tests:\n{ctx.main_language.guide(ctx.workspace, 'tests')}"
        head = (
            f"Specification:\n{specification}\n\nArchitecture:\n{architecture}\n\n"
            f"Installed packages: {installed}\n\nAbout the technology:\n{guide}\n"
        )
        remaining = max(budget - len(head), 3000)
        if task.kind == "acceptance_tests":
            files = ctx.product_files()
            mine = batch_of(task.owned_paths[0], {c.number for c in criteria})
            listed = "\n".join(f"{c.number}. {c.statement}" for c in criteria if c.number in mine)
            return (
                f"{head}\nSource files:\n{render_files(ctx.workspace, files, remaining)}\n\n"
                f"Your task: write the acceptance tests in {task.owned_paths[0]}. Cover exactly these criteria, naming "
                f"tests {ctx.main_language.profile.criterion_test}. Other files test the others.\n{listed}"
                f"{self._test_hints(ctx, task.owned_paths[0])}"
            )
        existing = [*task.owned_paths, *ctx.product_files()]
        text = (
            f"{head}\nExisting files:\n{render_files(ctx.workspace, existing, remaining)}\n\n"
            f"{self._notes(ctx, task)}{self._meanwhile(ctx, task)}Your task: {task.title}\n{task.description}\n\n"
            f"Files your task owns: {', '.join(task.owned_paths)}\n"
        )
        if task.role == MAIN_ENGINEER:
            if self._names_tests(ctx, task):
                names = "\n".join(f"- {tag(c.number, ctx.acceptance_dir)}: criterion {c.number}" for c in criteria)
                manifest = (ctx.workspace / MANIFEST).read_text("utf-8", errors="replace")
                return (
                    f"{text}You may also create and change any other file that is needed.\n\n{MANIFEST}:\n{manifest}\n"
                    "Write at least one test for each criterion, where the test tool of the language expects it. The "
                    "name of the test has to contain this text exactly, because that is how its result is found:\n"
                    f"{names}\nDelete the test {tag(0, ctx.acceptance_dir)} of the setup engineer when yours work.\n"
                )
            tests = ", ".join(p for p in task.owned_paths if is_test(p))
            name = ctx.main_language.profile.criterion_test
            text += f"Acceptance test file: {tests}\nIt needs at least one test for each criterion, named {name}.\n"
            text += self._test_hints(ctx, next(p for p in task.owned_paths if is_test(p)))
            if programs := [p for p in task.owned_paths if ctx.toolchain.is_source(p) and not is_test(p)]:
                text += f"Own unit tests are optional, in {ctx.unit_tests[0]}. Start with {programs[0]}.\n"
        elif self._tested_files(ctx, task):
            text += f"Unit test file: {self._unit_test_path(ctx, task)}\n"
            text += self._test_hints(ctx, self._unit_test_path(ctx, task), task.owned_paths)
        return text

    # Verification

    def _task_problems(self, ctx: RunContext, task: Task) -> list[str]:
        """What is missing from a task's output, judged from files alone."""
        missing = [p for p in task.owned_paths if not (ctx.workspace / p).is_file()]
        problems = [f"{p} does not exist" for p in missing]
        criteria = {c.number for c in self._s.requirements(ctx)[1]}
        for file in [p for p in task.owned_paths if p.startswith(f"{ctx.acceptance_dir}/") and p not in missing]:
            # The main engineer may spread its tests over several files in that folder.
            only = None if task.role == MAIN_ENGINEER else file
            programs, numbers = list(ctx.programs()), batch_of(file, criteria)
            report = ctx.main_language.inspect_tests(ctx.workspace, ctx.acceptance_dir, numbers, programs, only)
            problems += report.problems
        if self._names_tests(ctx, task):
            problems += ctx.main_language.inspect_tests(ctx.workspace, ctx.acceptance_dir, criteria, [], None).problems
        if self._tested_files(ctx, task):
            test = self._unit_test_path(ctx, task)
            if not (ctx.workspace / test).is_file():
                problems.append(f"the unit test file {test} does not exist")
        return problems

    def verify(self, state: State) -> State:
        ctx = self._s.context(state)
        with self._s.db.session() as s:
            task = s.get_one(Task, state["task_id"])
        if task.state == TaskState.COMPLETED:  # a crash after the commit below, before the checkpoint
            return {"failure": None}
        checks, failure = self.check(ctx, task)
        if failure is None or task.attempts >= self._s.max_repair_attempts:
            self._record(ctx, task, checks, failure)
        else:
            self.fail(task.id, failure)
        return {"failure": failure}

    def check(self, ctx: RunContext, task: Task) -> tuple[list[Check], str | None]:
        """Everything that shows whether a task is done. Returns the failure as well, if there is one."""
        problems = self._task_problems(ctx, task)
        checks = [Check("deliverables", "failed" if problems else "passed", "; ".join(problems) or "All files exist.")]
        checks.append(self._s.verifier.build(ctx, task.id))
        outcome: TestOutcome | None = None
        if checks[-1].status == "passed":
            outcome = self._s.verifier.tests(ctx, "task", task.id, self._known(ctx, task))
            checks.append(outcome.check)
            named = [c.number for c in self._s.requirements(ctx)[1]] if self._names_tests(ctx, task) else []
            if unseen := self._unseen(ctx, named, outcome):
                checks.append(Check("test names", "failed", unseen))
            checks += self._start_checks(ctx, task)
        # A file with only types, for example, can be finished before there is anything to test.
        optional = task.kind != "acceptance_tests" and task.role != MAIN_ENGINEER and not self._tested_files(ctx, task)
        passed = all(c.status == "passed" or (optional and c.status == "not_run") for c in checks)
        return checks, None if passed else describe_failure(checks, outcome)

    def _start_checks(self, ctx: RunContext, task: Task) -> list[Check]:
        """Start the programs that this task can be responsible for."""
        found = ctx.programs().items()
        mine = [p for p, f in found if f in (*task.owned_paths, MANIFEST) or task.kind == "acceptance_tests"]
        return [self._s.verifier.starts(ctx, p, task.id) for p in mine]

    def fail(self, task_id: str, failure: str) -> None:
        with self._s.db.session() as s:
            task = s.get_one(Task, task_id)
            task.last_error = failure
            if task.state != TaskState.FAILED:
                self._s.tasks.transition(s, task, TaskState.FAILED, "verifier", failure[:1000])

    def _record(self, ctx: RunContext, task: Task, checks: list[Check], failure: str | None) -> None:
        """Commit the result and store the evidence, whether it passed or the attempts are used up."""
        before = ctx.repo.head()
        self.store(ctx, task, checks, failure, before, self.commit(ctx, task, failure) or before)

    @staticmethod
    def commit(ctx: RunContext, task: Task, failure: str | None) -> str | None:
        label = "" if failure is None else "[unverified] "
        return ctx.repo.commit_all(f"{label}{task.title}\n\nTask {task.number} by {task.role}")

    def store(
        self, ctx: RunContext, task: Task, checks: list[Check], failure: str | None, before: str, commit: str
    ) -> None:
        """Store the evidence for a task and what it changed between two commits."""
        label = "" if failure is None else "[unverified] "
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
            self.fail(task.id, failure)

    def after_verify(self, state: State) -> str:
        if not state.get("failure"):
            return "dispatch"
        with self._s.db.session() as s:
            attempts = s.get_one(Task, state["task_id"]).attempts
        return "repair" if attempts < self._s.max_repair_attempts else "dispatch"

    # Repair

    def repair(self, state: State) -> State:
        return self.repair_in(self._s.context(state), state)

    def repair_in(self, ctx: RunContext, state: State) -> State:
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
            self.submit(task.id, "Installed a missing approved package.")
            return {}
        if task.role == MAIN_ENGINEER:
            self._continue(ctx, task, failure, attempt)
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
        self.submit(task.id, agent.summary)
        return {}

    def _continue(self, ctx: RunContext, task: Task, failure: str, attempt: int) -> None:
        """The main engineer knows the whole program and gets the failure directly, without a diagnosis by others."""
        title = f"Repair: {task.title}"
        with self._s.agents.session(task.role, Activity.REPAIR, title, ctx.scope(task.id), ctx.cancelled) as agent:
            prompt = self._task_prompt(ctx, task, agent.context_chars - 6000)
            tests = [p for p in task.owned_paths if is_test(p)]
            if self._names_tests(ctx, task):
                tests = [p for p in ctx.repo.tracked_files() if is_test(p)]
            prompt += (
                f"\nYour tests so far:\n{render_files(ctx.workspace, tests, agent.context_chars // 4)}\n\n"
                f"All of this was written already. A check failed:\n{failure[:6000]}\n\n"
                "Find the cause first: run the failing part and look at real values. Then fix it. The acceptance "
                "criteria decide what is correct. Change a test only if it contradicts its criterion, and never weaken "
                "or remove one to make it pass. Run the tests, then finish."
            )
            # Repeating the same approach at the same temperature tends to repeat the same mistake.
            agent.summary = self._work(ctx, task, agent, prompt, self._writable(ctx, task), 0.15 * (attempt - 1))
        self.submit(task.id, agent.summary)

    def _diagnose(self, ctx: RunContext, task: Task, failure: str, earlier: list[str]) -> Diagnosis:
        purpose = f"Diagnose: {task.title}"
        with self._s.agents.session(
            "debugging_engineer", Activity.DIAGNOSE, purpose, ctx.scope(task.id), ctx.cancelled
        ) as agent:
            known = ctx.repo.tracked_files()
            tests = [self._unit_test_path(ctx, task)] if self._tested_files(ctx, task) else []
            paths = [*files_in_output(failure, known), *task.owned_paths, *tests, *ctx.product_files()]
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
            return "qa_engineer", [f"{ctx.acceptance_dir}/**", *ctx.unit_tests]
        if task.kind == "acceptance_tests" and self._task_problems(ctx, task):
            return "qa_engineer", [f"{ctx.acceptance_dir}/**"]  # tests are missing: nothing else to repair yet
        role = task.role if task.kind == "implementation" else "backend_engineer"
        product = set(ctx.product_files())
        named = [f for f in diagnosis.files if f in product and ctx.toolchain.is_source(f)]
        owned = task.owned_paths if task.kind == "implementation" else []
        return role, list(dict.fromkeys([*owned, *named, *ctx.unit_tests]))

    def _install_missing_package(self, ctx: RunContext, failure: str) -> bool:
        found = ctx.toolchain.missing_package(ctx.workspace, failure)
        if not found:
            return False
        language, package = found
        installed = {language.package_name(p) for p in language.declared_packages(ctx.workspace)}
        unapproved = self._s.ask_for_packages and ctx.toolchain.unapproved({language.profile.name: [package]})
        if unapproved or language.package_name(package) in installed:
            return False
        self._install_now(ctx, language, [package])
        return True
