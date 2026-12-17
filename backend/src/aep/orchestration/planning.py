"""Planning nodes: workspace, requirements, architecture, environment and task plan.

Nodes may run again after a crash, so each one first checks whether its result is already stored.
"""

import re
from functools import partial

from sqlalchemy import func, select

from aep.agents.roles import MAIN_ENGINEER
from aep.agents.runner import AgentSession
from aep.agents.schemas import (
    ArchitecturePlan,
    EngineeringPlan,
    LanguageChoice,
    RequestCoverage,
    RequirementsSpec,
    execution_order,
    main_plan,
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
    TestRun,
    Workflow,
)
from aep.domain.errors import ConflictError, DegenerateOutputError, ModelOutputError
from aep.domain.states import TaskState
from aep.orchestration.context import RunContext, is_test, languages_of, render_files, render_tree
from aep.orchestration.engineering import EngineeringNodes
from aep.orchestration.services import Services, State
from aep.testing.acceptance import acceptance_batches
from aep.testing.toolchains import Stack, detect_stack, languages_for


class PlanningNodes:
    def __init__(self, services: Services, engineering: EngineeringNodes) -> None:
        self._s = services
        self._engineering = engineering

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
        toolchain = self._stack(ctx)
        if ctx.project.origin == "new":
            toolchain.scaffold(ctx.workspace, ctx.project.name)
            repo.commit_all("Add project skeleton")
        with self._s.db.session() as s:
            row = s.get_one(Workflow, wf.id)
            row.branch, row.base_commit, row.toolchain = branch, base, toolchain.name
            s.get_one(Project, ctx.project.id).toolchain = toolchain.name
        return {}

    def _stack(self, ctx: RunContext) -> Stack:
        chosen = ctx.project.toolchain
        if chosen and "any" in chosen.split("+"):  # agents can use a package.json, for example, on their own terms
            return Stack(chosen)
        found = detect_stack(ctx.workspace)
        if any("any" in languages_of(s) for s in ctx.project.sources):
            return Stack(f"{found.name}+any" if found and not found.any else "any")
        return found or self._choose_language(ctx)

    def _choose_language(self, ctx: RunContext) -> Stack:
        """The developer's choice, or what the request asks for."""
        if ctx.project.toolchain:
            return Stack(ctx.project.toolchain)
        text = f"{ctx.workflow.request}\n{ctx.project.objective}"
        name, certain = languages_for(text)
        if certain:
            return Stack(name)
        title = "Choose the language"
        with self._s.agents.session("software_architect", Activity.PLAN, title, ctx.scope(), ctx.cancelled) as agent:
            try:
                choice = agent.structured(
                    f'A developer wants this:\n"""\n{text}\n"""\n\nWhich programming languages is it written in? If '
                    "the request names the language to write it in, answer that one. One that is only mentioned, "
                    "for example as the format of a file to read, does not count. If none is named, answer "
                    f"{name if name != 'any' else 'python'}, unless the request clearly needs another one.",
                    LanguageChoice,
                )
            except (ModelOutputError, DegenerateOutputError):
                return Stack(name)
            agent.summary = choice.language
        wanted = [w.strip().lower() for w in re.split(r"[+,/]| and ", choice.language) if w.strip()]
        known = [n for n in ("python", "typescript", "javascript") if n in wanted]
        if "typescript" in known and "javascript" in known:
            known.remove("javascript")
        # With any other language, one agent sets up everything, so that the parts fit together.
        return Stack("+".join(known) if set(wanted) <= {"python", "typescript", "javascript"} and known else "any")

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
        source = [f for f in files if ctx.toolchain.is_source(f) and f not in ctx.toolchain.managed()]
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
                f"For new projects put source files in {self._folders(ctx)}. "
                "Every acceptance criterion must be testable by calling the public interface.\n\n"
                f"{self._division(ctx)}"
                f"About the technology:\n{ctx.toolchain.guide(ctx.workspace, 'design')}"
            )

            def validate(plan: ArchitecturePlan) -> None:
                plan.check(ctx.toolchain.managed())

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

    def _division(self, ctx: RunContext) -> str:
        if self._s.parallel(ctx) < 2:
            return ""
        return (
            "Several engineers write the modules at the same time, each one a module. Divide the work so that "
            "most modules import no other one, and one module brings them together. A module waits for every module in "
            "its `uses`, so name exactly those that it imports. Signatures in `public_interface` have to be complete, "
            "because the others rely on them before the code exists.\n\n"
        )

    @staticmethod
    def _folders(ctx: RunContext) -> str:
        languages = ctx.toolchain.languages
        if ctx.free:
            return "the folders that are usual for the language"
        if len(languages) == 1:
            return f"the directory {languages[0].profile.source_folder}"
        return " and ".join(f"{t.profile.source_folder} for {t.profile.title}" for t in languages)

    def environment(self, state: State) -> State:
        """Install packages, or let an agent do it where Sonio does not know the language."""
        ctx = self._s.context(state)
        toolchain = ctx.toolchain
        proposed = (ctx.workflow.architecture or {}).get("packages", [])
        new = ctx.project.origin == "new"
        wanted = toolchain.wanted(ctx.workspace, proposed, new=new)
        if self._s.ask_for_packages and (unapproved := toolchain.unapproved(wanted)):
            self._s.require_approval(
                ctx, "packages", f"Install packages: {', '.join(unapproved)}", {"packages": unapproved}
            )
        self._s.events.emit("environment.installing", "Creating the project environment", ctx.scope())
        toolchain.install(ctx.workspace, wanted, partial(self._s.broker.install, cancelled=ctx.cancelled))
        for language in toolchain.languages if new else []:
            language.declare(ctx.workspace, [p for p in proposed if p in wanted[language.profile.name]])
        if ctx.free:
            ctx.repo.commit_all("Declare dependencies")  # an attempt that fails is set aside, but not this
            self._engineering.set_up(ctx, proposed)
        ctx.repo.commit_all("Set up the project" if ctx.free else "Declare dependencies")
        self._s.broker.prepare_workspace(ctx.workspace)
        with self._s.db.session() as s:
            query = select(TestRun.id).where(TestRun.workflow_id == ctx.workflow.id, TestRun.scope == "baseline")
            measured = s.scalar(query)
        if not measured and not (new and ctx.free):  # there, only the first attempts of the setup could fail
            if not new and (failing := self._s.verifier.failing_builds(ctx)):
                with self._s.db.session() as s:
                    row = s.get_one(Workflow, ctx.workflow.id)
                    row.architecture = {**(row.architecture or {}), "already_failing": failing}
                message = f"This already fails before any change, so it is not checked: {', '.join(failing)}"
                self._s.events.emit("environment.already_failing", message[:500], ctx.scope(), level="warning")
            # Failures that exist before any change must not be blamed on, or hidden by, this workflow.
            self._s.verifier.tests(ctx, "baseline", commit=ctx.repo.head())
        return {"packages": [p for listed in wanted.values() for p in listed]}

    def plan(self, state: State) -> State:
        ctx = self._s.context(state)
        with self._s.db.session() as s:
            if s.scalar(select(Task.id).where(Task.workflow_id == ctx.workflow.id).limit(1)):
                return {}
        architecture = ctx.workflow.architecture or {}
        modules = {m["path"] for m in architecture["modules"]}
        uses = {m["path"]: m.get("uses", []) for m in architecture["modules"]}
        sources = [path for path in modules if not path.endswith("__init__.py")]
        if (agents := self._s.parallel(ctx)) > 1:
            plan = plan_for(architecture["modules"], parallel=True)
            message = f"One task for each module. Up to {agents} agents work at the same time"
            self._s.events.emit("plan.parallel", message, ctx.scope())
            self._store_plan(ctx, plan)
            return {}
        if ctx.free or not ctx.project.settings.get("team"):
            if len(sources) <= self._s.main_agent_modules or ctx.free:
                message = "One main engineer writes, runs and fixes everything"
                self._s.events.emit("plan.main", message, ctx.scope())
                self._store_plan(ctx, main_plan(architecture["modules"]), alone=True)
                return {}
            self._s.events.emit("plan.team", f"The whole team works on the {len(sources)} modules", ctx.scope())
        if len(sources) <= self._s.simple_plan_modules:
            self._s.events.emit("plan.simple", "One task for each module", ctx.scope())
            self._store_plan(ctx, plan_for(architecture["modules"]))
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

            plan = agent.structured(prompt, EngineeringPlan, validate)
            agent.summary = f"{len(plan.tasks)} tasks in {len(plan.milestones)} milestones"
        self._store_plan(ctx, plan)
        return {}

    def _store_plan(self, ctx: RunContext, plan: EngineeringPlan, *, alone: bool = False) -> None:
        """Store milestones and tasks. `alone` gives the acceptance tests to the main engineer as well."""
        order = execution_order({t.key: t.depends_on for t in plan.tasks})
        with self._s.db.session() as s:
            rows: dict[str, Task] = {}
            milestone_of: dict[str, str] = {}
            milestones = [*(m.title for m in plan.milestones), *([] if alone else ["Acceptance"])]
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
            language, root = ctx.main_language, ctx.test_root.rstrip("/")
            if alone:
                for row in rows.values():
                    row.role = MAIN_ENGINEER
                    if language.profile.engine == "any":  # every language has its own place for tests
                        continue
                    file = language.acceptance_test(ctx.workspace, root, "acceptance")
                    row.owned_paths = [*row.owned_paths, f"{ctx.acceptance_dir}/{file}"]
            batches = [
                (title, language.acceptance_test(ctx.workspace, root, name))
                for title, name in ([] if alone else acceptance_batches(count or 0))
            ]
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
                for n, (title, file) in enumerate(batches, 1)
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
