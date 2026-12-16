"""The trial run: the finished program is used as the developer described it, and defects go back for repair."""

from typing import Any

from aep.agents.runner import AgentSession
from aep.agents.skills import Activity
from aep.database.models import ChangeSet, Workflow
from aep.domain.errors import DegenerateOutputError, ModelOutputError
from aep.orchestration.context import RunContext, render_files
from aep.orchestration.engineering import EngineeringNodes
from aep.orchestration.planning import known_failures
from aep.orchestration.services import Services, State
from aep.testing.programs import find_programs
from aep.testing.trial import (
    TRIAL_SCRIPT,
    TrialJudgements,
    TrialPlan,
    compare,
    trial_script,
)

_MAX_FIXES = 3
_COMMIT = "Fix defects found by using the program"


class TrialNodes:
    def __init__(self, services: Services, engineering: EngineeringNodes) -> None:
        self._s = services
        self._engineering = engineering

    def trial(self, state: State) -> State:
        ctx = self._s.context(state)
        programs = find_programs(ctx.workspace, ctx.product_files())
        if not programs:
            return {}
        trial = ctx.workflow.trial
        with self._s.agents.session(
            "user_tester", Activity.TRIAL, "Use the program", ctx.scope(), ctx.cancelled
        ) as agent:
            if trial is None:
                try:
                    trial = self._plan(ctx, agent, programs[0])
                except (ModelOutputError, DegenerateOutputError) as exc:
                    trial = {"program": programs[0], "fixes": _MAX_FIXES, "scenarios": [], "error": exc.message}
            self._run(ctx, agent, trial)
            agent.summary = summary(trial)
        self._save(ctx, trial)
        level = "info" if not open_defects(trial) else "warning"
        self._s.events.emit("trial.finished", f"Trial run: {summary(trial)}", ctx.scope(), level=level)
        return {}

    def _plan(self, ctx: RunContext, agent: AgentSession, program: str) -> dict[str, Any]:
        usage = self._s.verifier.usage(ctx, program)
        prompt = (
            f'A developer asked for this:\n"""\n{ctx.workflow.request}\n"""\n\n'
            f"The program is started with: python -m {program}\nIts help text:\n{usage}\n\n"
            "Plan how to try it out. Go through the request from start to end and try every command, option, rule and "
            "output that it describes, in normal use and with invalid input. Each scenario starts in a new, empty "
            "folder, and its steps run one after the other. Put every data and input file into that folder by writing "
            "{dir}/ before its name. Use the syntax that the request describes. Expect only what the request says, as "
            "short texts such as one number or one marker, not whole lines. Calculate numbers carefully. If the "
            "request describes nothing that can be seen by using the program, return no scenarios."
        )
        plan = agent.structured(prompt, TrialPlan)
        scenarios = [{**s.model_dump(), "status": "new", "protocol": None, "reason": None} for s in plan.scenarios]
        return {"program": program, "fixes": 0, "scenarios": scenarios, "error": None}

    def _run(self, ctx: RunContext, agent: AgentSession, trial: dict[str, Any]) -> None:
        active = [s for s in trial["scenarios"] if s["status"] != "dismissed"]
        if not active:
            return
        script = ctx.workspace / TRIAL_SCRIPT
        plain = [{"files": s["files"], "steps": s["steps"]} for s in active]
        script.write_text(trial_script(trial["program"], plain), "utf-8", newline="\n")
        try:
            results = self._s.verifier.trial(ctx, TRIAL_SCRIPT)
        finally:
            script.unlink(missing_ok=True)
        if results is None or len(results) != len(active):
            trial["error"] = "The trial run ended without a result. The program may never end or use too much memory."
            return
        trial["error"] = None
        doubtful = []
        for scenario, result in zip(active, results, strict=True):
            scenario["protocol"] = compare(scenario, result)
            if scenario["protocol"] is None:
                scenario["status"] = "passed"
            elif scenario["status"] != "failed":
                doubtful.append(scenario)
        if doubtful:
            self._judge(ctx, agent, doubtful)

    def _judge(self, ctx: RunContext, agent: AgentSession, doubtful: list[dict[str, Any]]) -> None:
        """The expectation can be wrong as well. Whatever is not explained counts against the program."""
        listed = "\n\n".join(f"{n}. Demand: {s['demand']}\n{s['protocol'][:2500]}" for n, s in enumerate(doubtful, 1))
        prompt = (
            f'A developer asked for this:\n"""\n{ctx.workflow.request}\n"""\n\n'
            f"The finished program was really run. These results differ from what was expected:\n\n{listed}\n\n"
            "Decide for each one. The program is wrong if the request asks for something else than what it did. It is "
            "not wrong if only the expectation was mistaken, for example because of a wrong calculation, or because it "
            "demanded a detail such as spacing, wording or capital letters that the request leaves open. Output that "
            "is missing, a command that does nothing, and a crash are always defects."
        )
        try:
            answers = {j.number: j for j in agent.structured(prompt, TrialJudgements).judgements}
        except (ModelOutputError, DegenerateOutputError):
            answers = {}
        for number, scenario in enumerate(doubtful, 1):
            answer = answers.get(number)
            # These are never a matter of opinion.
            printed = [p for p in scenario["protocol"].split("\n") if not p.startswith(("$ program", "WRONG:"))]
            broken = "Traceback (most recent" in scenario["protocol"] or set(printed) == {"(no output)"}
            mistaken = answer is not None and not answer.program_is_wrong and not broken
            scenario["status"] = "dismissed" if mistaken else "failed"
            scenario["reason"] = answer.reason if answer else None

    def after_trial(self, state: State) -> str:
        with self._s.db.session() as s:
            trial = s.get_one(Workflow, state["workflow_id"]).trial
        fixable = trial and open_defects(trial) and trial["fixes"] < _MAX_FIXES
        return "fix_trial" if fixable else "final_verify"

    def fix_trial(self, state: State) -> State:
        ctx = self._s.context(state)
        trial = ctx.workflow.trial or {}
        failed = [s for s in trial["scenarios"] if s["status"] == "failed"]
        protocol = "\n\n".join(
            f"{n}. {s['demand']}\n{s['protocol'][:2500]}" + (f"\nComment: {s['reason']}" if s["reason"] else "")
            for n, s in enumerate(failed, 1)
        )
        product = [f for f in ctx.product_files() if f.endswith(".py")]
        trial["fixes"] += 1
        with self._s.agents.session("backend_engineer", Activity.REPAIR, _COMMIT, ctx.scope(), ctx.cancelled) as agent:
            toolbox = self._engineering.toolbox(ctx, agent, [*product, "tests/unit/**"], None)
            files = render_files(ctx.workspace, product, agent.context_chars // 2)
            agent.summary = self._engineering.attempt(
                agent,
                f"Specification:\n{self._s.specification(ctx)}\n\nFiles:\n{files}\n\n"
                f"The finished program was started with `python -m {trial['program']}` and used as the developer "
                f"described it. {trial['error'] or ''} This went wrong ({{dir}} is a new, empty folder):\n\n{protocol}"
                "\n\nFind the cause of each problem in the code and fix it. If a unit test demands the wrong "
                "behaviour, correct that test. Check the result by starting the program in the same way with "
                "run_python and subprocess. Run the tests, then finish.",
                toolbox,
                heat=0.15 * (trial["fixes"] - 1),
            )
        if not ctx.repo.status():
            self._save(ctx, trial)
            return {}
        build = self._s.verifier.build(ctx)
        tests = self._s.verifier.tests(ctx, "trial_fix", None, known_failures(self._s, ctx.workflow.id))
        if build.status != "passed" or tests.check.status != "passed":
            ctx.repo.stash("AEP: fixes after the trial run that broke checks")
            message = "The fixes broke a check, so they were set aside in a Git stash."
            self._s.events.emit("trial.fix_rejected", message, ctx.scope(), level="warning")
        else:
            before = ctx.repo.head()
            commit = ctx.repo.commit_all(_COMMIT) or before
            with self._s.db.session() as s:
                files_changed = ctx.repo.changed_files(before, commit)
                change = ChangeSet(workflow_id=ctx.workflow.id, commit_sha=commit, message=_COMMIT, verified=True)
                change.files = files_changed
                s.add(change)
        self._save(ctx, trial)
        return {}

    def _save(self, ctx: RunContext, trial: dict[str, Any]) -> None:
        with self._s.db.session() as s:
            s.get_one(Workflow, ctx.workflow.id).trial = {**trial}


def open_defects(trial: dict[str, Any] | None) -> int:
    if not trial:
        return 0
    return sum(s["status"] != "passed" and s["status"] != "dismissed" for s in trial["scenarios"]) + bool(
        trial["error"]
    )


def summary(trial: dict[str, Any]) -> str:
    if trial["error"]:
        return f"not completed: {trial['error']}"[:500]
    counted = [s for s in trial["scenarios"] if s["status"] != "dismissed"]
    if not counted:
        return "nothing in the request can be seen by using the program"
    return f"{sum(s['status'] == 'passed' for s in counted)} of {len(counted)} uses of the program worked"
