"""Independent verification. Everything here is observed by running commands; nothing is taken from an agent."""

import json
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from aep.database.models import TestResult, TestRun
from aep.database.session import Database
from aep.domain.states import Verdict
from aep.execution.broker import CommandResult, ExecutionBroker
from aep.orchestration.context import RunContext
from aep.testing.junit import TestCase, parse_junit
from aep.testing.trial import TRIAL_RESULT
from aep.tools.toolbox import ToolResult

_NO_TESTS_COLLECTED = 5
_REPORT = ".aep/junit.xml"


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
        argv: list[str],
        purpose: str,
        task_id: str | None,
        timeout_s: float | None = None,
        collect: Sequence[str] = (),
    ) -> CommandResult:
        return self._broker.run(
            ctx.workspace,
            argv,
            ctx.toolchain.executables(ctx.workspace),
            ctx.scope(task_id),
            purpose,
            timeout_s=timeout_s,
            cancelled=ctx.cancelled,
            collect=collect,
            python_path=ctx.toolchain.import_paths(ctx.workspace),
        )

    def script(self, ctx: RunContext, name: str, task_id: str | None = None) -> ToolResult:
        """Run a script an agent wrote to find something out. Its output is information, not evidence."""
        result = self._run(ctx, ["python", name], "script", task_id, timeout_s=30)
        output = result.output(5000).strip() or "(no output)"
        return ToolResult(result.ok, output if result.ok else f"{output}\n(exit code {result.exit_code})")

    def starts(self, ctx: RunContext, module: str, task_id: str | None = None) -> Check:
        """Start a command line program as its user would. One that does nothing has no call of its main function."""
        result = self._run(ctx, ["python", "-m", module, "--help"], "start", task_id, timeout_s=60)
        output = result.output(3000).strip()
        if result.ok and output:
            return Check(f"start of {module}", "passed", f"python -m {module} starts.", result.id)
        detail = f"`python -m {module} --help` has to print a help text. "
        if output:
            detail += f"It ended with exit code {result.exit_code}:\n{output}"
        else:
            detail += (
                "It did nothing and printed nothing, so nothing calls its main function. End the file with "
                '`if __name__ == "__main__":` and a call of it.'
            )
        return Check(f"start of {module}", "failed", detail, result.id)

    def usage(self, ctx: RunContext, module: str) -> str:
        return self._run(ctx, ["python", "-m", module, "--help"], "start", None, timeout_s=60).output(3000).strip()

    def trial(self, ctx: RunContext, script: str) -> list[list[dict[str, Any]]] | None:
        """Run a trial script. Returns what each step did, or None if there is no usable result."""
        result = self._run(ctx, ["python", script], "trial", None, collect=[TRIAL_RESULT])
        try:
            found = json.loads(result.files.get(TRIAL_RESULT, b"null"))
        except ValueError:
            return None
        return found if isinstance(found, list) else None

    def build(self, ctx: RunContext, task_id: str | None = None) -> Check:
        result = self._run(ctx, ctx.toolchain.build_command(ctx.workspace), "build", task_id)
        detail = "The project compiles." if result.ok else result.output(4000) or f"Exit code {result.exit_code}"
        return Check("build", "passed" if result.ok else "failed", detail, result.id)

    def tests(
        self,
        ctx: RunContext,
        scope: str,
        task_id: str | None = None,
        known_failures: frozenset[str] = frozenset(),
        commit: str | None = None,
    ) -> TestOutcome:
        """Run the whole suite. Failures that already existed before the workflow started do not fail the check."""
        command = ctx.toolchain.test_command(_REPORT)
        if ctx.toolchain.parts(ctx.workspace):  # test files in different parts can have the same name
            command.append("--import-mode=importlib")
        result = self._run(ctx, command, f"tests:{scope}", task_id, collect=[_REPORT])
        cases = parse_junit(result.files.get(_REPORT))
        output = result.output(6000)
        if result.exit_code == _NO_TESTS_COLLECTED and not cases:
            return TestOutcome(Check("tests", "not_run", "There are no tests to run.", result.id), [], output)
        if cases is None or result.outcome != "exited":
            reason = "timed out" if result.outcome == "timed_out" else "ended without a report"
            return TestOutcome(Check("tests", "failed", f"The test run {reason}.\n{output}", result.id), [], output)
        self._store(ctx, scope, task_id, result.id, commit, cases)
        bad = [c for c in cases if c.outcome in ("failed", "error")]
        new = [c for c in bad if c.name not in known_failures]
        passed = sum(c.outcome == "passed" for c in cases)
        summary = f"{passed} of {len(cases)} tests passed"
        if len(bad) > len(new):
            summary += f"; {len(bad) - len(new)} failed before this work started"
        # A nonzero exit without a failing test (a crash at shutdown, for example) is still a failure.
        ok = not new and passed > 0 and (result.exit_code == 0 or bool(bad))
        if new:
            summary += "; failing: " + ", ".join(c.name for c in new[:10])
        return TestOutcome(Check("tests", "passed" if ok else "failed", summary, result.id), cases, output)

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
    prefix = re.compile(rf"^test_ac_{number}(_|$)")
    mine = [c for c in cases if c.name.startswith(f"{directory}/") and prefix.match(c.function)]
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
