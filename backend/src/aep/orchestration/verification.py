"""Independent verification. Everything here is observed by running commands; nothing is taken from an agent."""

import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from aep.database.models import TestResult, TestRun
from aep.database.session import Database
from aep.domain.states import Verdict
from aep.execution.broker import CommandResult, ExecutionBroker
from aep.execution.policy import Program
from aep.orchestration.context import RunContext
from aep.testing.junit import TestCase
from aep.testing.profile import Job
from aep.testing.trial import TRIAL_RESULT, TRIAL_SCRIPT, trial_script
from aep.tools.toolbox import ToolResult


@dataclass(frozen=True)
class Check:
    name: str
    status: str  # passed | failed | not_run
    detail: str
    command_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TestOutcome:
    __test__ = False
    check: Check
    cases: list[TestCase] = field(default_factory=list)
    output: str = ""

    @property
    def failing(self) -> list[TestCase]:
        return [c for c in self.cases if c.outcome in ("failed", "error")]


class Verifier:
    def __init__(self, db: Database, broker: ExecutionBroker) -> None:
        self._db = db
        self._broker = broker

    def _run(
        self,
        ctx: RunContext,
        argv: Sequence[str],
        purpose: str,
        task_id: str | None,
        timeout_s: float | None = None,
        collect: Sequence[str] = (),
        folder: str = "",
        programs: Mapping[str, Program] | None = None,
    ) -> CommandResult:
        return self._broker.run(
            ctx.workspace,
            argv,
            {**ctx.toolchain.executables(ctx.workspace, folder), **(programs or {})},
            ctx.scope(task_id),
            purpose,
            timeout_s=timeout_s,
            cancelled=ctx.cancelled,
            collect=collect,
            python_path=ctx.toolchain.import_paths(ctx.workspace),
            folder=folder,
        )

    def script(self, ctx: RunContext, name: str, task_id: str | None = None) -> ToolResult:
        """Run a script an agent wrote to find something out. Its output is information, not evidence."""
        result = self._run(ctx, [self._interpreter(name), name], "script", task_id, timeout_s=30)
        return self._told(result, 5000)

    @staticmethod
    def _interpreter(name: str) -> str:
        return "python" if name.endswith(".py") else "node"

    def command(self, ctx: RunContext, argv: list[str], folder: str, task_id: str | None = None) -> ToolResult:
        """Run a command that an agent chose. Like the output of a script, it proves nothing."""
        return self._told(self._run(ctx, argv, "command", task_id, timeout_s=60, folder=folder), 8000)

    @staticmethod
    def _told(result: CommandResult, limit: int) -> ToolResult:
        output = result.output(limit).strip() or "(no output)"
        if result.ok:
            return ToolResult(True, output)
        end = "stopped because it took too long" if result.outcome == "timed_out" else f"exit code {result.exit_code}"
        return ToolResult(False, f"{output}\n({end})")

    def starts(self, ctx: RunContext, program: str, task_id: str | None = None) -> Check:
        """Start a command line program as its user would. One that does nothing has no call of its main function."""
        result = self._run(ctx, [*program.split(), "--help"], "start", task_id, timeout_s=60)
        output = result.output(3000).strip()
        if result.ok and output:
            return Check(f"start of {program}", "passed", f"{program} starts.", result.id)
        detail = f"`{program} --help` has to print a help text and end with exit code 0. "
        if output:
            detail += f"It ended with exit code {result.exit_code}:\n{output}"
        else:
            detail += "It did nothing and printed nothing, so nothing calls its main function. End the file with "
            python = program.startswith("python")
            detail += '`if __name__ == "__main__":` and a call of it.' if python else "a call of it."
        return Check(f"start of {program}", "failed", detail, result.id)

    def usage(self, ctx: RunContext, program: str) -> str:
        return self._run(ctx, [*program.split(), "--help"], "start", None, timeout_s=60).output(3000).strip()

    def trial(
        self, ctx: RunContext, program: str, scenarios: list[dict[str, Any]]
    ) -> list[list[dict[str, Any]]] | None:
        """Use a program in every scenario. Returns what each step did, or None if there is no usable result."""
        name, *arguments = program.split()
        start = ctx.toolchain.executables(ctx.workspace)[name]
        script = ctx.workspace / TRIAL_SCRIPT
        command = [str(start.path), *start.prefix, *arguments]
        script.write_text(trial_script(command, scenarios), "utf-8", newline="\n")
        # The platform's Python runs the script, and the script starts the program with whatever it needs.
        python = Program(Path(getattr(sys, "_base_executable", sys.executable)))
        try:
            result = self._run(
                ctx, ["python", TRIAL_SCRIPT], "trial", None, collect=[TRIAL_RESULT], programs={"python": python}
            )
        finally:
            script.unlink(missing_ok=True)
        try:
            found = json.loads(result.files.get(TRIAL_RESULT, b"null"))
        except ValueError:
            return None
        return found if isinstance(found, list) else None

    def build(self, ctx: RunContext, task_id: str | None = None) -> Check:
        """Everything that has to work before tests make sense: reading the code, checking types, building pages."""
        before = (ctx.workflow.architecture or {}).get("already_failing", [])
        done, skipped, last = [], [], None
        for job in ctx.toolchain.builds(ctx.workspace):
            if job.name in before:
                skipped.append(job.name)
                continue
            result = self._job(ctx, job, "build", task_id)
            last = result.id
            if not result.ok:
                output = result.output(5000).strip() or f"Exit code {result.exit_code}"
                return Check("build", "failed", f"{job.name} failed:\n{output}", result.id)
            done.append(job.name)
        detail = f"The project builds ({', '.join(done)})."
        if skipped:
            detail += f" Not checked, because it failed before this work started: {', '.join(skipped)}."
        return Check("build", "passed", detail, last)

    def failing_builds(self, ctx: RunContext) -> list[str]:
        """Build steps of an imported project that do not work before anything is changed."""
        jobs = [j for j in ctx.toolchain.builds(ctx.workspace) if j.argv[0] != "python"]
        return [j.name for j in jobs if not self._job(ctx, j, "build:baseline", None).ok]

    def _job(self, ctx: RunContext, job: Job, purpose: str, task_id: str | None) -> CommandResult:
        collect = [job.report] if job.report else []
        return self._run(ctx, job.argv, purpose, task_id, None, collect, job.folder, job.programs)

    def tests(
        self,
        ctx: RunContext,
        scope: str,
        task_id: str | None = None,
        known_failures: frozenset[str] = frozenset(),
        commit: str | None = None,
    ) -> TestOutcome:
        """Run the whole suite. Failures that already existed before the workflow started do not fail the check."""
        cases: list[TestCase] = []
        outputs, crashed, last = [], [], ""
        for job in ctx.toolchain.tests(ctx.workspace):
            result = self._job(ctx, job, f"tests:{scope}", task_id)
            output, last = result.output(6000), result.id
            if job.read:
                found = job.read(result.files.get(job.report or ""), result.folder)
            else:  # all that is known about it is whether it succeeded
                outcome = "passed" if result.ok else "failed"
                found = [TestCase(job.name, outcome, result.duration_ms / 1000, None if result.ok else output[-4000:])]
            if result.exit_code == job.no_tests and job.no_tests is not None and not found:
                continue
            outputs.append(output)
            if found is None or result.outcome != "exited":
                reason = "timed out" if result.outcome == "timed_out" else "ended without a report"
                detail = f"The test run {reason}.\n{output}"
                return TestOutcome(Check("tests", "failed", detail, result.id), [], output)
            # A nonzero exit without a failing test (a crash at shutdown, for example) is still a failure.
            if result.exit_code != 0 and not any(c.outcome in ("failed", "error") for c in found):
                crashed.append(job.name)
            cases += found
        output = "\n".join(outputs)
        if not cases and not crashed:
            return TestOutcome(Check("tests", "not_run", "There are no tests to run.", last or None), [], output)
        self._store(ctx, scope, task_id, last, commit, cases)
        bad = [c for c in cases if c.outcome in ("failed", "error")]
        new = [c for c in bad if c.name not in known_failures]
        passed = sum(c.outcome == "passed" for c in cases)
        summary = f"{passed} of {len(cases)} tests passed"
        if len(bad) > len(new):
            summary += f"; {len(bad) - len(new)} failed before this work started"
        if new:
            summary += "; failing: " + ", ".join(c.name for c in new[:10])
        if crashed:
            summary += f"; {', '.join(crashed)} ended with an error"
        ok = not new and passed > 0 and not crashed
        return TestOutcome(Check("tests", "passed" if ok else "failed", summary, last), cases, output)

    def _store(
        self, ctx: RunContext, scope: str, task_id: str | None, command: str, commit: str | None, cases: list[TestCase]
    ) -> None:
        count = {o: sum(c.outcome == o for c in cases) for o in ("passed", "failed", "error", "skipped")}
        with self._db.session() as s:
            run = TestRun(
                workflow_id=ctx.workflow.id,
                task_id=task_id,
                command_run_id=command,
                scope=scope,
                commit_sha=commit,
                total=len(cases),
                passed=count["passed"],
                failed=count["failed"] + count["error"],
                skipped=count["skipped"],
            )
            s.add(run)
            s.flush()
            s.add_all(
                TestResult(
                    test_run_id=run.id, name=c.name, outcome=c.outcome, duration_s=c.duration_s, message=c.message
                )
                for c in cases
            )


def criterion_verdict(number: int, cases: list[TestCase], covered: set[int], directory: str) -> tuple[Verdict, str]:
    """Judge one acceptance criterion from executed tests only."""
    mine = [c for c in cases if c.name.startswith(f"{directory}/") and c.criterion() == number]
    executed = [c for c in mine if c.outcome != "skipped"]
    failed = [c.function for c in executed if c.outcome != "passed"]
    if failed:
        return Verdict.FAILED, f"Failed: {', '.join(failed)}"
    if not executed:
        return Verdict.NOT_VERIFIED, "No test for this criterion was executed."
    if number not in covered:
        return Verdict.NOT_VERIFIED, "Its test ran but does not check the project meaningfully."
    return Verdict.VERIFIED, f"Passed: {', '.join(c.function for c in executed)}"


def overall_verdict(
    criteria: list[Verdict], build_ok: bool, tests_ok: bool, unfinished_tasks: int, open_blocking_findings: int
) -> Verdict:
    if not build_ok or Verdict.FAILED in criteria:
        return Verdict.FAILED
    if Verdict.VERIFIED not in criteria:
        return Verdict.NOT_VERIFIED
    complete = all(c is Verdict.VERIFIED for c in criteria)
    if complete and tests_ok and not unfinished_tasks and not open_blocking_findings:
        return Verdict.VERIFIED
    return Verdict.PARTIALLY_VERIFIED


def describe_failure(checks: list[Check], outcome: TestOutcome | None) -> str:
    """The evidence handed to the debugging agent."""
    parts = [f"Check '{c.name}' failed: {c.detail}" for c in checks if c.status == "failed"]
    for case in outcome.failing[:4] if outcome else []:
        parts.append(f"=== {case.name} ===\n{(case.message or '')[:2500]}")
    if outcome and not outcome.failing and outcome.check.status == "failed":
        parts.append(outcome.output[-3000:])
    return "\n\n".join(parts)[:12000]
