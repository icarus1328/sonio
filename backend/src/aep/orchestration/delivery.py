"""Delivery nodes: independent review, final verification and the delivery report."""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import select

from aep.agents.roles import MAIN_ENGINEER
from aep.agents.runner import AgentSession
from aep.agents.schemas import ReviewFinding, ReviewFollowUp, ReviewReport, normalise_path
from aep.agents.skills import Activity
from aep.database.models import (
    AcceptanceCriterion,
    ArchitectureDecision,
    ChangeSet,
    CommandRun,
    Deliverable,
    Evidence,
    Finding,
    Task,
    TestRun,
    Workflow,
)
from aep.domain.errors import DegenerateOutputError, ModelOutputError
from aep.domain.states import TaskState, Verdict
from aep.orchestration.context import RunContext, is_shown, render_files
from aep.orchestration.engineering import EngineeringNodes
from aep.orchestration.planning import known_failures
from aep.orchestration.report import render_report
from aep.orchestration.services import Services, State
from aep.orchestration.trial import open_defects, summary
from aep.orchestration.verification import Check, criterion_verdict, overall_verdict

BLOCKING = ("high", "critical")
_FINDING_FIELDS = ("source", "severity", "path", "line", "message", "status", "resolution")
_REVIEW_COMMIT = "Address review findings"


class DeliveryNodes:
    def __init__(self, services: Services, engineering: EngineeringNodes) -> None:
        self._s = services
        self._engineering = engineering

    def _changed_product(self, ctx: RunContext) -> list[str]:
        product = set(ctx.product_files())
        changed = [str(f["path"]) for f in ctx.repo.changed_files(ctx.workflow.base_commit or "HEAD")]
        return [f for f in changed if f in product and ctx.toolchain.is_source(f)]

    def review(self, state: State) -> State:
        ctx = self._s.context(state)
        changed = self._changed_product(ctx)
        with self._s.db.session() as s:
            if not changed or s.scalar(select(Finding.id).where(Finding.workflow_id == ctx.workflow.id).limit(1)):
                return {}
        findings = [Finding(source="static_scan", **f.__dict__) for f in ctx.toolchain.scan(ctx.workspace, changed)]
        if self._s.engineer(ctx) == MAIN_ENGINEER:  # small enough to be judged by using it
            self._record_findings(ctx, findings)
            return {}
        with self._s.agents.session(
            "code_reviewer", Activity.REVIEW, "Review the change", ctx.scope(), ctx.cancelled
        ) as agent:
            files = render_files(ctx.workspace, changed, agent.context_chars)
            unseen = [f for f in changed if not is_shown(f, files)]
            prompt = (
                f"Specification:\n{self._s.specification(ctx)}\n\n"
                f"Changed files, in full:\n{files}\n\n"
                "Review this change."
            )
            report = agent.structured(prompt, ReviewReport)
            kept = [f for f in report.findings if self._is_grounded(ctx, f, [c for c in changed if c not in unseen])]
            agent.summary = f"{len(kept)} findings" + (
                f"; {len(report.findings) - len(kept)} discarded because they name no changed file"
                if len(kept) < len(report.findings)
                else ""
            )
        findings += [Finding(source="code_reviewer", **f.model_dump()) for f in kept]
        message = "This file is too large for the model's context, so nobody has reviewed it. Review it yourself."
        for path in unseen:
            findings.append(
                Finding(source="code_reviewer", severity="medium", category="other", path=path, message=message)
            )
        self._record_findings(ctx, findings)
        return {}

    @staticmethod
    def _is_grounded(ctx: RunContext, finding: ReviewFinding, changed: Sequence[str]) -> bool:
        """Drop findings about files that are not in the change; clear line numbers that do not exist."""
        finding.path = normalise_path(finding.path)
        if finding.path not in changed:
            return False
        lines = (ctx.workspace / finding.path).read_text("utf-8", errors="replace").count("\n") + 1
        if finding.line is not None and not 1 <= finding.line <= lines:
            finding.line = None
        return True

    def _blocking(self, workflow_id: str) -> list[Finding]:
        with self._s.db.session() as s:
            query = select(Finding).where(Finding.workflow_id == workflow_id, Finding.status == "open")
            return list(s.scalars(query.where(Finding.severity.in_(BLOCKING)).order_by(Finding.created_at)))

    def after_review(self, state: State) -> str:
        return "address_review" if self._blocking(state["workflow_id"]) else "trial"

    def address_review(self, state: State) -> State:
        """One bounded attempt to fix serious findings. A fix that breaks tests is set aside, not delivered."""
        ctx = self._s.context(state)
        findings = self._blocking(ctx.workflow.id)
        listed = "\n".join(f"{n}. {f.path}:{f.line or '?'} {f.message}" for n, f in enumerate(findings, 1))
        paths = list(dict.fromkeys(f.path for f in findings if f.path))
        activity, purpose = Activity.ADDRESS_REVIEW, _REVIEW_COMMIT
        role = self._s.engineer(ctx)
        with self._s.agents.session(role, activity, purpose, ctx.scope(), ctx.cancelled) as agent:
            toolbox = self._engineering.toolbox(ctx, agent, [*paths, *ctx.unit_tests], None)
            specification = self._s.specification(ctx)
            files = render_files(ctx.workspace, [*paths, *ctx.product_files()], agent.context_chars // 2)
            agent.summary = self._engineering.attempt(
                agent,
                f"Specification:\n{specification}\n\nFiles:\n{files}\n\n"
                f"These problems were reported:\n{listed}\n\n"
                "Fix the ones that are real, without changing the public interface. If one is mistaken, leave the code "
                "as it is. Run the tests, then finish.",
                toolbox,
            )
        if not ctx.repo.status():
            self._close_findings(ctx, findings, agent)
            return {}
        build = self._s.verifier.build(ctx)
        tests = self._s.verifier.tests(ctx, "review_fix", None, known_failures(self._s, ctx.workflow.id))
        if build.status != "passed" or tests.check.status != "passed":
            ctx.repo.stash("AEP: review fixes that broke checks")
            message = "The review fixes broke a check, so they were set aside in a Git stash."
            self._s.events.emit("review.fix_rejected", message, ctx.scope(), level="warning")
            return {}
        before = ctx.repo.head()
        commit = ctx.repo.commit_all(_REVIEW_COMMIT) or before
        with self._s.db.session() as s:
            files_changed = ctx.repo.changed_files(before, commit)
            s.add(
                ChangeSet(
                    workflow_id=ctx.workflow.id,
                    commit_sha=commit,
                    message=_REVIEW_COMMIT,
                    files=files_changed,
                    verified=True,
                )
            )
        self._close_findings(ctx, findings, agent)
        return {}

    def _close_findings(self, ctx: RunContext, findings: list[Finding], engineer: AgentSession) -> None:
        """Close what is settled. Each source judges its own findings; the engineer never does."""
        self._rescan(ctx, [f for f in findings if f.source == "static_scan"])
        reviewed = [f for f in findings if f.source != "static_scan"]
        # An engineer who gave up without a change has said nothing new about the findings.
        if reviewed and (engineer.finished or self._was_changed(ctx)):
            self._follow_up(ctx, reviewed, engineer.summary or "")

    def _rescan(self, ctx: RunContext, scanned: list[Finding]) -> None:
        """Compare the scan of the current code with what is recorded: close what is gone, add what is new."""
        with self._s.db.session() as s:
            mine = (Finding.workflow_id == ctx.workflow.id) & (Finding.source == "static_scan")
            known = {(f.path, f.message) for f in s.scalars(select(Finding).where(mine, Finding.status == "open"))}
        results = ctx.toolchain.scan(ctx.workspace, self._changed_product(ctx))
        now = {(f.path, f.message) for f in results}
        for finding in scanned:
            if (finding.path, finding.message) not in now:
                self._close(ctx, finding, "resolved", "The scan no longer reports it.")
        new = {(f.path, f.message): f for f in results if (f.path, f.message) not in known}
        self._record_findings(ctx, [Finding(source="static_scan", **f.__dict__) for f in new.values()])

    def _record_findings(self, ctx: RunContext, findings: list[Finding]) -> None:
        with self._s.db.session() as s:
            for finding in findings:
                finding.workflow_id = ctx.workflow.id
                s.add(finding)
                level = "warning" if finding.severity in BLOCKING else "info"
                message = f"{finding.severity}: {finding.path}: {finding.message}"[:500]
                self._s.events.emit("review.finding", message, ctx.scope(), level=level, session=s)

    def _was_changed(self, ctx: RunContext) -> bool:
        with self._s.db.session() as s:
            fixes = (ChangeSet.workflow_id == ctx.workflow.id) & (ChangeSet.message == _REVIEW_COMMIT)
            return s.scalar(select(ChangeSet.id).where(fixes).limit(1)) is not None

    def _close(self, ctx: RunContext, finding: Finding, status: str, reason: str) -> None:
        with self._s.db.session() as s:
            row = s.get_one(Finding, finding.id)
            row.status, row.resolution = status, reason[:1000]
            message = f"Finding {status}: {finding.path}: {reason}"[:500]
            self._s.events.emit("review.finding_closed", message, ctx.scope(), session=s)

    def _follow_up(self, ctx: RunContext, findings: list[Finding], reply: str) -> None:
        """The reviewer, not the engineer, decides whether a finding of the reviewer is settled."""
        listed = "\n".join(f"{n}. {f.path}:{f.line or '?'} {f.message}" for n, f in enumerate(findings, 1))
        paths = list(dict.fromkeys(f.path for f in findings if f.path))
        activity, purpose = Activity.FOLLOW_UP, "Check review fixes"
        with self._s.agents.session("code_reviewer", activity, purpose, ctx.scope(), ctx.cancelled) as agent:
            files = render_files(ctx.workspace, paths, agent.context_chars)
            prompt = (
                f"Specification:\n{self._s.specification(ctx)}\n\n"
                f"You reported these problems:\n{listed}\n\nThe engineer's reply:\n{reply}\n\n"
                f"The files as they are now:\n{files}\n\n"
                "Judge each numbered problem from the code, not from the reply: fixed if the code had the problem and "
                "no longer has it, mistaken if your report was wrong, still_present in every other case. If you cannot "
                "see the code concerned, it is still_present."
            )
            try:
                answers = {f.number: f for f in agent.structured(prompt, ReviewFollowUp).findings}
            except (ModelOutputError, DegenerateOutputError) as exc:
                # The fix is already tested and committed. Without a judgement the findings simply stay open.
                self._s.events.emit("review.follow_up_failed", exc.message, ctx.scope(), level="warning")
                answers = {}
            settled = [
                (finding, answers[n])
                for n, finding in enumerate(findings, 1)
                if n in answers and answers[n].outcome != "still_present" and is_shown(finding.path, files)
            ]
            agent.summary = f"{len(settled)} of {len(findings)} findings settled"
        for finding, answer in settled:
            self._close(ctx, finding, "resolved" if answer.outcome == "fixed" else "dismissed", answer.reason)

    def final_verify(self, state: State) -> State:
        """Judge the committed result, from a clean tree, against every acceptance criterion."""
        ctx = self._s.context(state)
        if ctx.repo.status():  # anything uncommitted is not part of what is being delivered
            ctx.repo.stash("AEP: uncommitted files at final verification")
        commit = ctx.repo.head()
        build = self._s.verifier.build(ctx)
        outcome = self._s.verifier.tests(ctx, "final", None, known_failures(self._s, ctx.workflow.id), commit)
        numbers = {c.number for c in self._s.requirements(ctx)[1]}
        programs = list(ctx.programs())
        inspection = ctx.main_language.inspect_tests(ctx.workspace, ctx.acceptance_dir, numbers, programs, None)
        starts = [self._s.verifier.starts(ctx, p) for p in programs]
        trial = ctx.workflow.trial
        defects = open_defects(trial)
        tried = [Check("trial run", "failed" if defects else "passed", summary(trial))] if trial else []
        blocking = len(self._blocking(ctx.workflow.id)) + defects
        with self._s.db.session() as s:
            verdicts = []
            for criterion in s.scalars(
                select(AcceptanceCriterion).where(AcceptanceCriterion.workflow_id == ctx.workflow.id)
            ):
                verdict, reason = criterion_verdict(
                    criterion.number, outcome.cases, inspection.covered, ctx.acceptance_dir
                )
                criterion.status, criterion.evidence = verdict, reason
                verdicts.append(verdict)
            states = list(s.scalars(select(Task.state).where(Task.workflow_id == ctx.workflow.id)))
            unfinished = sum(state != TaskState.COMPLETED for state in states)
            tests_ok = outcome.check.status == "passed"
            runs = all(c.status == "passed" for c in [build, *starts])  # what cannot be started is worth nothing
            overall = overall_verdict(verdicts, runs, tests_ok, unfinished, blocking)
            s.add(
                Evidence(
                    workflow_id=ctx.workflow.id,
                    passed=overall is Verdict.VERIFIED,
                    summary=f"Final verification: {overall}",
                    checks=[c.as_dict() for c in [build, *starts, outcome.check, *tried]],
                    commit_sha=commit,
                )
            )
            s.get_one(Workflow, ctx.workflow.id).verdict = overall
        level = "info" if overall is Verdict.VERIFIED else "warning"
        self._s.events.emit("workflow.verdict", f"Final verification: {overall}", ctx.scope(), level=level)
        return {}

    def report(self, state: State) -> State:
        ctx = self._s.context(state)
        data = self._collect(ctx)
        path = f"docs/delivery/{ctx.workflow.id[:8]}.md"
        target = ctx.workspace / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render_report(data), "utf-8", newline="\n")
        ctx.repo.commit_all("Add delivery report")
        with self._s.db.session() as s:
            if not s.scalar(select(Deliverable.id).where(Deliverable.workflow_id == ctx.workflow.id)):
                s.add(Deliverable(workflow_id=ctx.workflow.id, verdict=data["verdict"], report=data, path=path))
        return {}

    def _collect(self, ctx: RunContext) -> dict[str, Any]:
        wf = ctx.workflow.id
        with self._s.db.session() as s:

            def rows(model: Any, order: Any) -> list[Any]:
                return list(s.scalars(select(model).where(model.workflow_id == wf).order_by(order)))

            final = s.scalar(select(Evidence).where(Evidence.workflow_id == wf, Evidence.task_id.is_(None)))
            runs = rows(TestRun, TestRun.created_at)
            final_run = next((r for r in reversed(runs) if r.scope == "final"), None)
            isolation = s.scalar(select(CommandRun.isolation).where(CommandRun.workflow_id == wf).limit(1))
            counts = ("total", "passed", "failed", "skipped")
            return {
                "title": ctx.project.name,
                "request": ctx.workflow.request,
                "verdict": ctx.workflow.verdict,
                "branch": ctx.workflow.branch,
                "verified_commit": final.commit_sha if final else None,
                "checks": final.checks if final else [],
                "tests": {k: getattr(final_run, k) for k in counts} if final_run else None,
                "criteria": [
                    {"number": c.number, "statement": c.statement, "status": c.status, "evidence": c.evidence}
                    for c in rows(AcceptanceCriterion, AcceptanceCriterion.number)
                ],
                "requirements": [
                    {"kind": r.kind, "title": r.title, "description": r.description}
                    for r in self._s.requirements(ctx)[0]
                ],
                "tasks": [
                    {"number": t.number, "title": t.title, "role": t.role, "state": t.state, "repairs": t.attempts}
                    for t in rows(Task, Task.number)
                ],
                "trial": ctx.workflow.trial,
                "trial_summary": summary(ctx.workflow.trial) if ctx.workflow.trial else None,
                "findings": [{k: getattr(f, k) for k in _FINDING_FIELDS} for f in rows(Finding, Finding.created_at)],
                "decisions": [
                    {"number": d.number, "title": d.title, "decision": d.decision}
                    for d in rows(ArchitectureDecision, ArchitectureDecision.number)
                ],
                "files": ctx.repo.changed_files(ctx.workflow.base_commit or "HEAD"),
                "isolation": isolation,
                "language": ctx.toolchain.title,
                "main_engineer": any(t.role == MAIN_ENGINEER for t in rows(Task, Task.number)),
            }
