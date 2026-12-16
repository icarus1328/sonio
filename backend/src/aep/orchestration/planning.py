"""Planning nodes: workspace, requirements, architecture, environment and task plan.

Nodes may run again after a crash, so each one first checks whether its result is already stored.
"""

import sys
from functools import partial

from sqlalchemy import func, select

from aep.agents.runner import AgentSession
from aep.agents.schemas import (
    ArchitecturePlan,
    EngineeringPlan,
    RequestCoverage,
    RequirementsSpec,
    execution_order,
    plan_for,
    split_request,
)
from aep.agents.skills import Activity
from aep.database.models import (
    AcceptanceCriterion,
    ArchitectureDecision,
    Milestone,
    Project,
    Requirement,
    Task,
    TaskDependency,
    TestResult,
    TestRun,
    Workflow,
)
from aep.domain.errors import ConflictError, DegenerateOutputError, ModelOutputError
from aep.domain.states import TaskState
from aep.orchestration.context import RunContext, is_test, render_files, render_tree
from aep.orchestration.services import Services, State
from aep.testing.acceptance import acceptance_batches
from aep.testing.toolchains import TOOLCHAINS, detect_toolchain, normalise

_ONE_AGENT_MODULES = 8  # more does not fit into the context of one agent


class PlanningNodes:
    def __init__(self, services: Services) -> None:
        self._s = services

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
        toolchain = detect_toolchain(ctx.workspace)
        if toolchain is None:
            toolchain = TOOLCHAINS["python"]
        if ctx.project.origin == "new":
            toolchain.scaffold(ctx.workspace, ctx.project.name)
            repo.commit_all("Add project skeleton")
        with self._s.db.session() as s:
            row = s.get_one(Workflow, wf.id)
            row.branch, row.base_commit, row.toolchain = branch, base, toolchain.name
            s.get_one(Project, ctx.project.id).toolchain = toolchain.name
        return {}

    def requirements(self, state: State) -> State:
        ctx = self._s.context(state)
        if self._s.requirements(ctx)[0]:
            return {}
        with self._s.agents.session(
            "product_analyst", Activity.ANALYSE, "Analyse the request", ctx.scope(), ctx.cancelled
        ) as agent:
            prompt = f'The request:\n"""\n{ctx.workflow.request}\n"""\n\n'
            if ctx.project.objective and ctx.project.objective != ctx.workflow.request:
                prompt += f"The project's overall objective: {ctx.project.objective}\n\n"
            prompt += self._existing(ctx, agent.context_chars)
            prompt += (
                "Write the specification for this request. Cover every part of it, with about two or three acceptance "
                "criteria for each requirement and at most 20 in total, also when you revise it. One "
                "criterion may combine checks that belong "
                "together, such as several kinds of invalid input."
            )
            spec, missing = self._specify(ctx, agent, prompt)
            agent.summary = f"{spec.title}: {len(spec.functional)} functional requirements"
        with self._s.db.session() as s:
            criterion = 0
            items = [("functional", f.title, f.description, f.acceptance_criteria) for f in spec.functional]
            # What the analyst keeps leaving out becomes a criterion in the developer's own words. It is built and
            # tested like the others, and if it is not, the result cannot be verified.
            items += [("functional", "From the request", q, [f"As the request says: {q}"]) for q in missing]
            items += [("non_functional", "Quality requirement", text, []) for text in spec.non_functional]
            items += [("assumption", "Assumption", text, []) for text in spec.assumptions]
            items += [("question", "Open question", text, []) for text in spec.open_questions]
            for number, (kind, title, description, criteria) in enumerate(items, 1):
                row = Requirement(
                    workflow_id=ctx.workflow.id, number=number, kind=kind, title=title, description=description
                )
                s.add(row)
                s.flush()
                for statement in criteria:
                    criterion += 1
                    s.add(
                        AcceptanceCriterion(
                            workflow_id=ctx.workflow.id, requirement_id=row.id, number=criterion, statement=statement
                        )
                    )
        return {}

    def _specify(self, ctx: RunContext, agent: AgentSession, prompt: str) -> tuple[RequirementsSpec, list[str]]:
        """Write the specification, and compare it with the request until nothing is left out, or twice in vain."""
        task, request = prompt, split_request(ctx.workflow.request)
        numbered = "\n".join(f"{n}. {part}" for n, part in enumerate(request, 1))
        for _ in range(3):
            spec = agent.structured(task, RequirementsSpec, RequirementsSpec.check)
            criteria = [c for f in spec.functional for c in f.acceptance_criteria]
            listed = "\n".join(f"{n}. {c}" for n, c in enumerate(criteria, 1))
            try:
                coverage = agent.structured(
                    f"A request, split into numbered parts:\n{numbered}\n\nAcceptance criteria written for it:\n"
                    f"{listed}\n\nCheck whether something was left out. Answer for every part, in order. Look at each "
                    "command, option, rule, format, limit, output and error case in it, and list as missing what no "
                    "criterion tests. Finding gaps is the purpose of this check.",
                    RequestCoverage,
                    partial(RequestCoverage.check, request=request, criteria=len(criteria)),
                )
            except (ModelOutputError, DegenerateOutputError) as exc:
                message = f"It could not be checked whether the criteria cover the whole request: {exc.message}"
                self._s.events.emit("requirements.unchecked", message[:500], agent.scope, level="warning")
                note = "It could not be checked whether these criteria cover the whole request. Compare them yourself."
                spec.open_questions.append(note)
                return spec, []
            missing = coverage.gaps(request)
            if not missing:
                break
            gaps = "\n".join(f'- "{q}"' for q in missing)
            message = f"The specification leaves out {len(missing)} parts of the request"
            self._s.events.emit("requirements.incomplete", message, agent.scope, level="warning", missing=missing)
            task = (
                f"{prompt}\n\nYour previous specification:\n{spec.model_dump_json()}\n\n"
                f"No criterion covers these parts of the request:\n{gaps}\n\n"
                "Return the complete specification again: everything that was good in it, and these parts."
            )
        return spec, missing

    def _existing(self, ctx: RunContext, budget: int) -> str:
        files = ctx.repo.tracked_files()
        source = [f for f in files if f.endswith(".py")]
        if not source:
            return f"This is a new, empty project. Technology: {ctx.toolchain.description}.\n\n"
        ordered = sorted(source, key=is_test)
        return (
            f"This is an existing project. Its files:\n{render_tree(files)}\n\n"
            f"Current source:\n{render_files(ctx.workspace, ['README.md', *ordered], budget // 2)}\n\n"
        )

    def architecture(self, state: State) -> State:
        ctx = self._s.context(state)
        if ctx.workflow.architecture:
            return {}
        specification = self._s.specification(ctx)
        title = "Design the architecture"
        with self._s.agents.session("software_architect", Activity.DESIGN, title, ctx.scope(), ctx.cancelled) as agent:
            prompt = f"Specification:\n{specification}\n\n{self._existing(ctx, agent.context_chars)}"
            prompt += (
                "Design the architecture. List only the modules that must be created or changed. "
                "For new projects put source files in the package directory app/. "
                "Every acceptance criterion must be testable by calling the public interface."
            )

            def validate(plan: ArchitecturePlan) -> None:
                plan.check()
                ctx.check_writable(m.path for m in plan.modules)

            plan = agent.structured(prompt, ArchitecturePlan, validate)
            agent.summary = plan.overview[:1000]
        with self._s.db.session() as s:
            s.get_one(Workflow, ctx.workflow.id).architecture = plan.model_dump(exclude={"decisions"})
            in_project = ArchitectureDecision.project_id == ctx.project.id
            last = s.scalar(select(func.max(ArchitectureDecision.number)).where(in_project)) or 0
            for offset, decision in enumerate(plan.decisions, 1):
                values = decision.model_dump()
                s.add(
                    ArchitectureDecision(
                        project_id=ctx.project.id, workflow_id=ctx.workflow.id, number=last + offset, **values
                    )
                )
        return {}

    def environment(self, state: State) -> State:
        """Install packages. Anything not pre-approved needs the developer's consent."""
        ctx = self._s.context(state)
        toolchain = ctx.toolchain
        proposed = (ctx.workflow.architecture or {}).get("packages", [])
        # Models often list standard library modules as packages.
        proposed = [p for p in proposed if normalise(p).replace("-", "_") not in sys.stdlib_module_names]
        declared = toolchain.declared_packages(ctx.workspace)
        wanted = list(dict.fromkeys([*declared, *proposed]))
        if any(normalise(p) == "fastapi" for p in wanted):
            wanted.append("httpx")  # needed by FastAPI's test client
        if unapproved := toolchain.unapproved(wanted):
            self._s.require_approval(
                ctx, "packages", f"Install packages: {', '.join(unapproved)}", {"packages": unapproved}
            )
        self._s.events.emit("environment.installing", "Creating the project environment", ctx.scope())
        toolchain.install(ctx.workspace, wanted)
        if ctx.project.origin == "new":
            toolchain.declare(ctx.workspace, proposed)
            ctx.repo.commit_all("Declare dependencies")
        self._s.broker.prepare_workspace(ctx.workspace)
        with self._s.db.session() as s:
            query = select(TestRun.id).where(TestRun.workflow_id == ctx.workflow.id, TestRun.scope == "baseline")
            measured = s.scalar(query)
        if not measured:
            # Failures that exist before any change must not be blamed on, or hidden by, this workflow.
            self._s.verifier.tests(ctx, "baseline", commit=ctx.repo.head())
        return {"packages": wanted}

    def plan(self, state: State) -> State:
        ctx = self._s.context(state)
        with self._s.db.session() as s:
            if s.scalar(select(Task.id).where(Task.workflow_id == ctx.workflow.id).limit(1)):
                return {}
        architecture = ctx.workflow.architecture or {}
        modules = {m["path"] for m in architecture["modules"]}
        uses = {m["path"]: m.get("uses", []) for m in architecture["modules"]}
        sources = [path for path in modules if not path.endswith("__init__.py")]
        one_agent = bool(ctx.project.settings.get("one_agent"))
        if one_agent and len(sources) > _ONE_AGENT_MODULES:
            one_agent = False
            message = f"The design has {len(sources)} modules, too many for one agent, so the work is split up"
            self._s.events.emit("plan.split", message, ctx.scope(), level="warning")
        if one_agent or len(sources) <= self._s.simple_plan_modules:
            plan = plan_for(architecture["modules"], one_agent=one_agent)
            message = "One engineer writes the whole program" if one_agent else "One task for each module"
            self._s.events.emit("plan.simple", message, ctx.scope())
            self._store_plan(ctx, plan)
            return {}
        with self._s.agents.session(
            "project_manager", Activity.PLAN, "Plan the work", ctx.scope(), ctx.cancelled
        ) as agent:
            prompt = (
                f"Specification:\n{self._s.specification(ctx)}\n\n"
                f"Architecture:\n{self._s.render_architecture(ctx)}\n\n"
                "Break this into milestones and tasks. Together the tasks must create or change exactly these files: "
                f"{', '.join(sorted(modules))}."
            )

            def validate(plan: EngineeringPlan) -> None:
                plan.check(modules, uses)
                ctx.check_writable(f for t in plan.tasks for f in t.files)

            plan = agent.structured(prompt, EngineeringPlan, validate)
            agent.summary = f"{len(plan.tasks)} tasks in {len(plan.milestones)} milestones"
        self._store_plan(ctx, plan)
        return {}

    def _store_plan(self, ctx: RunContext, plan: EngineeringPlan) -> None:
        order = execution_order({t.key: t.depends_on for t in plan.tasks})
        with self._s.db.session() as s:
            rows: dict[str, Task] = {}
            milestone_of: dict[str, str] = {}
            milestones = [*(m.title for m in plan.milestones), "Acceptance"]
            stored = [Milestone(workflow_id=ctx.workflow.id, number=n, title=t) for n, t in enumerate(milestones, 1)]
            s.add_all(stored)
            s.flush()
            for milestone, record in zip(plan.milestones, stored, strict=False):
                milestone_of.update({t.key: record.id for t in milestone.tasks})
            proposals = {t.key: t for t in plan.tasks}
            for number, key in enumerate(order, 1):
                proposal = proposals[key]
                rows[key] = Task(
                    workflow_id=ctx.workflow.id,
                    milestone_id=milestone_of[key],
                    number=number,
                    kind="implementation",
                    title=proposal.title,
                    description=proposal.description,
                    role=proposal.role,
                    owned_paths=proposal.files,
                )
            # The orchestrator, not the model, guarantees that independent acceptance testing happens.
            count = s.scalar(
                select(func.count())
                .select_from(AcceptanceCriterion)
                .where(AcceptanceCriterion.workflow_id == ctx.workflow.id)
            )
            acceptance = [
                Task(
                    workflow_id=ctx.workflow.id,
                    milestone_id=stored[-1].id,
                    number=len(order) + n,
                    kind="acceptance_tests",
                    title=title,
                    description="Verify acceptance criteria with independent automated tests.",
                    role="qa_engineer",
                    owned_paths=[f"{ctx.acceptance_dir}/{file}"],
                )
                for n, (title, file) in enumerate(acceptance_batches(count or 0), 1)
            ]
            s.add_all([*rows.values(), *acceptance])
            s.flush()
            for key, row in rows.items():
                s.add_all(
                    TaskDependency(task_id=row.id, depends_on_id=rows[d].id) for d in set(proposals[key].depends_on)
                )
                s.add_all(TaskDependency(task_id=a.id, depends_on_id=row.id) for a in acceptance)
            for row in [*rows.values(), *acceptance]:
                self._s.tasks.transition(s, row, TaskState.PLANNED, "orchestrator")

    def approve_plan(self, state: State) -> State:
        ctx = self._s.context(state)
        if ctx.project.settings.get("require_plan_approval"):
            self._s.require_approval(ctx, "plan", "Approve the engineering plan", {})
        return {}


def known_failures(services: Services, workflow_id: str) -> frozenset[str]:
    """Tests that already failed before the workflow changed anything."""
    with services.db.session() as s:
        query = (
            select(TestResult.name)
            .join(TestRun)
            .where(TestRun.workflow_id == workflow_id, TestRun.scope == "baseline")
            .where(TestResult.outcome.in_(["failed", "error"]))
        )
        return frozenset(s.scalars(query))
