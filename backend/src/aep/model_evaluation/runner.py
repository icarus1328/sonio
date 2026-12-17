"""Runs the evaluation suite against one model on this machine and stores what was measured."""

import json
import logging
import shutil
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, update

from aep.agents.loop import AgentStalledError, run_tool_loop
from aep.agents.schemas import EngineeringPlan
from aep.config import Settings
from aep.database.models import ModelConfiguration, ModelEvaluation, ModelEvaluationCase, new_id, utcnow
from aep.database.session import Database
from aep.domain.errors import (
    AepError,
    ConflictError,
    ModelOutputError,
    NotFoundError,
    OperationCancelled,
    ProviderError,
)
from aep.execution.broker import CommandResult, ExecutionBroker
from aep.git_integration.repository import GitRepository
from aep.model_evaluation.suite import AGENT, CODING, SUITE_VERSION, AgentCase, CodingCase
from aep.model_runtime.gateway import ModelGateway, effort_after
from aep.model_runtime.resources import snapshot
from aep.model_runtime.types import ChatResult, Message, ToolSpec
from aep.observability.events import EventLog, Scope
from aep.tools.toolbox import Actions, Permissions, Toolbox, ToolResult, strip_code_fence

log = logging.getLogger(__name__)
_SYSTEM = "You are a precise software engineer. Follow the instructions exactly."


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Code(_Answer):
    code: str


class _Invoice(_Answer):
    number: str
    currency: str
    total_cents: int
    paid: bool
    items: list[str]


class _Facts(_Answer):
    port: int
    owner: str
    retention_days: int


class _Run:
    """Accumulates measurements for one evaluation."""

    def __init__(self) -> None:
        self.results: list[ChatResult] = []
        self.peak_gpu = 0
        self.peak_ram = 0
        self._done = threading.Event()
        self._sampler = threading.Thread(target=self._sample, daemon=True, name="evaluation-sampler")

    @property
    def tokens(self) -> int:
        return sum(r.completion_tokens for r in self.results)

    def __enter__(self) -> "_Run":
        self._sampler.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._done.set()
        self._sampler.join(15)

    def _sample(self) -> None:
        while not self._done.wait(1):
            now = snapshot()
            self.peak_gpu = max([self.peak_gpu, *(g.used_mb for g in now.gpus)])
            self.peak_ram = max(self.peak_ram, now.ram_total_mb - now.ram_available_mb)


Case = Callable[[ModelConfiguration, _Run], tuple[bool, str]]


class EvaluationRunner:
    def __init__(
        self, settings: Settings, db: Database, events: EventLog, gateway: ModelGateway, broker: ExecutionBroker
    ) -> None:
        self._settings = settings
        self._db = db
        self._events = events
        self._gateway = gateway
        self._broker = broker
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def recover(self) -> None:
        with self._db.session() as s:
            s.execute(
                update(ModelEvaluation)
                .where(ModelEvaluation.status == "RUNNING")
                .values(status="FAILED", error="The backend stopped.", finished_at=utcnow())
            )

    def cancel(self) -> None:
        self._stop.set()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(30)

    def start(self, model_id: str) -> ModelEvaluation:
        model = self._gateway.registry.get(model_id)
        if not model.installed:
            raise NotFoundError("This model is not installed.")
        keys = ("context_length", "max_output_tokens", "temperature", "quantization", "reasoning_effort")
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise ConflictError("Another evaluation is running. Results are only comparable one at a time.")
            options = {k: getattr(model, k) for k in keys}
            with self._db.session() as s:
                row = ModelEvaluation(model_id=model_id, suite_version=SUITE_VERSION, options=options)
                s.add(row)
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, args=(row.id, model), daemon=True, name="evaluation")
            self._thread.start()
        self._events.emit("evaluation.started", f"Evaluating {model.model_ref}", evaluation_id=row.id)
        return row

    def _cases(self) -> list[tuple[str, str, Case]]:
        return [
            ("structured_output", "invoice", self._structured),
            ("tool_calls", "choose_tool", self._tool_choice),
            ("planning", "task_plan", self._planning),
            ("context_retention", "facts_in_long_text", self._context),
            *((c.category, c.name, self._coding(c)) for c in CODING),
            *((c.category, c.name, self._agent(c)) for c in AGENT),
        ]

    def _run(self, evaluation_id: str, model: ModelConfiguration) -> None:
        cases = self._cases()
        status, error, passed = "COMPLETED", None, 0
        with _Run() as run:
            try:
                for category, name, case in cases:
                    passed += self._case(evaluation_id, category, name, case, model, run)
            except OperationCancelled:
                status, error = "CANCELLED", "Cancelled."
            except AepError as exc:
                status, error = "FAILED", exc.message
            except Exception as exc:
                log.exception("evaluation crashed")
                status, error = "FAILED", f"{type(exc).__name__}: {exc}"
        eval_ms = sum(r.eval_ms for r in run.results)
        latency = [r.total_ms - r.load_ms for r in run.results]
        with self._db.session() as s:
            row = s.get_one(ModelEvaluation, evaluation_id)
            row.status, row.error, row.finished_at = status, error, utcnow()
            row.score = passed / len(cases) if status == "COMPLETED" else None
            row.tokens_per_second = run.tokens / (eval_ms / 1000) if eval_ms else None
            row.mean_latency_ms = sum(latency) / len(latency) if latency else None
            row.peak_gpu_mb, row.peak_ram_mb = run.peak_gpu or None, run.peak_ram or None
        message = f"Evaluation of {model.model_ref} {status.lower()}: {passed} of {len(cases)} cases passed"
        self._events.emit("evaluation.finished", message, evaluation_id=evaluation_id)

    def _case(
        self, evaluation_id: str, category: str, name: str, case: Case, model: ModelConfiguration, run: _Run
    ) -> bool:
        started, tokens = time.monotonic(), run.tokens
        try:
            passed, detail = case(model, run)
        except (OperationCancelled, ProviderError):
            raise  # says something about the runtime, not about the model's ability
        except (AgentStalledError, ModelOutputError) as exc:
            passed, detail = False, exc.message
        with self._db.session() as s:
            s.add(
                ModelEvaluationCase(
                    evaluation_id=evaluation_id,
                    category=category,
                    name=name,
                    passed=passed,
                    detail=detail[:2000],
                    duration_ms=int((time.monotonic() - started) * 1000),
                    completion_tokens=run.tokens - tokens,
                )
            )
        message = f"{name}: {'passed' if passed else 'failed'}"
        self._events.emit("evaluation.case", message, evaluation_id=evaluation_id, passed=passed)
        return passed

    def _ask(self, model: ModelConfiguration, run: _Run, prompt: str, schema: type[BaseModel]) -> Any:
        return self._gateway.structured(
            model,
            [Message("system", _SYSTEM), Message("user", prompt)],
            schema,
            label="Evaluation",
            cancelled=self._stop.is_set,
            observe=run.results.append,
            attempts=1,  # needing a correction is exactly what is being measured
        )

    def _structured(self, model: ModelConfiguration, run: _Run) -> tuple[bool, str]:
        prompt = (
            "Extract the invoice as JSON. Invoice INV-2291, issued to Harlow Ltd. Two items: 'Torque wrench' at "
            "EUR 89.50 and 'Calibration' at EUR 40.00. The total of EUR 129.50 was settled by bank transfer on 3 May."
        )
        got = self._ask(model, run, prompt, _Invoice).model_dump()
        want = {"number": "INV-2291", "currency": "EUR", "total_cents": 12950, "paid": True}
        ok = all(got[k] == v for k, v in want.items()) and got["items"] == ["Torque wrench", "Calibration"]
        return ok, "All fields correct" if ok else f"Got {json.dumps(got)}"

    def _tool_choice(self, model: ModelConfiguration, run: _Run) -> tuple[bool, str]:
        def tool(name: str, description: str, **params: str) -> ToolSpec:
            properties = {k: {"type": v} for k, v in params.items()}
            return ToolSpec(name, description, {"type": "object", "properties": properties, "required": list(params)})

        tools = [
            tool("get_ticket", "Read one ticket by its number.", number="integer"),
            tool("search_tickets", "Search tickets by text.", query="string", limit="integer"),
            tool("close_ticket", "Close a ticket permanently.", number="integer", reason="string"),
        ]
        prompt = "Find at most 5 tickets that mention 'printer offline'. Do not change anything."
        messages = [Message("system", _SYSTEM), Message("user", prompt)]
        result = self._gateway.chat(model, messages, label="Evaluation", tools=tools, cancelled=self._stop.is_set)
        run.results.append(result)
        calls = [(c.name, c.arguments) for c in result.tool_calls]
        ok = calls == [("search_tickets", {"query": "printer offline", "limit": 5})]
        return ok, "Correct call" if ok else f"Calls: {calls}; text: {result.content[:300]}"

    def _planning(self, model: ModelConfiguration, run: _Run) -> tuple[bool, str]:
        modules = {"app/models.py", "app/storage.py", "app/service.py", "app/api.py"}
        prompt = (
            "Plan the implementation of a small library lending service. Modules: app/models.py (Book and Loan "
            "dataclasses), app/storage.py (SQLite storage, uses models), app/service.py (lending rules, uses storage "
            "and models), app/api.py (HTTP API, uses service). Produce milestones and tasks. Each file belongs to "
            "exactly one task, every file is covered, and dependencies follow the imports. Do not plan test files."
        )
        plan: EngineeringPlan = self._ask(model, run, prompt, EngineeringPlan)
        try:
            plan.check(modules)
        except ValueError as exc:
            return False, str(exc)
        owner = {f: t.key for t in plan.tasks for f in t.files}
        reach: dict[str, set[str]] = {t.key: {t.key, *t.depends_on} for t in plan.tasks}
        for _ in plan.tasks:
            reach = {k: v.union(*(reach[d] for d in v)) for k, v in reach.items()}
        for user, used in (("api", "service"), ("service", "storage"), ("storage", "models")):
            if owner[f"app/{used}.py"] not in reach[owner[f"app/{user}.py"]]:
                return False, f"{user} does not depend on {used}"
        return True, f"Valid plan with {len(plan.tasks)} tasks"

    def _context(self, model: ModelConfiguration, run: _Run) -> tuple[bool, str]:
        facts = {
            40: "The ledger service listens on port 7443.",
            170: "The ledger service is owned by the Meridian team.",
            290: "Ledger records are kept for 2190 days.",
        }
        filler = "Service svc-{n} listens on port {port}, is owned by team-{team} and keeps records for {days} days."
        lines = [facts.get(n) or filler.format(n=n, port=5000 + n, team=n % 17, days=n % 90) for n in range(330)]
        question = "For the ledger service, give the port, the owning team's name and the retention in days."
        got = self._ask(model, run, "\n".join(lines) + "\n\n" + question, _Facts)
        ok = (got.port, got.retention_days) == (7443, 2190) and "meridian" in got.owner.lower()
        return ok, f"Got {got.model_dump_json()} from {run.results[-1].prompt_tokens} tokens of text"

    def _coding(self, case: CodingCase) -> Case:
        def evaluate(model: ModelConfiguration, run: _Run) -> tuple[bool, str]:
            answer = self._ask(model, run, case.prompt + "\n\nReturn the complete file in `code`.", _Code)
            workspace = self._workspace({"solution.py": strip_code_fence(answer.code)})
            try:
                return self._check(workspace, case.checks, "All hidden checks passed")
            finally:
                shutil.rmtree(workspace, ignore_errors=True)
                self._broker.forget(workspace)

        return evaluate

    def _agent(self, case: AgentCase) -> Case:
        def evaluate(model: ModelConfiguration, run: _Run) -> tuple[bool, str]:
            workspace = self._workspace(case.files)
            try:
                summary = self._work(case, workspace, model, run)
                return self._check(workspace, case.checks, summary)
            finally:
                shutil.rmtree(workspace, ignore_errors=True)
                self._broker.forget(workspace)

        return evaluate

    def _work(self, case: AgentCase, workspace: Path, model: ModelConfiguration, run: _Run) -> str:
        def visible() -> ToolResult:
            return ToolResult(*self._check(workspace, case.visible_checks, "Checks passed."))

        def script(name: str) -> ToolResult:
            result = self._execute(workspace, name)
            return ToolResult(result.ok, result.output(3000) or "(no output)")

        tools = {
            "list_files",
            "read_file",
            "search_text",
            "write_file",
            "replace_in_file",
            "run_tests",
            "run_script",
            "finish",
        }
        toolbox = Toolbox(workspace, Permissions(frozenset(tools), tuple(case.writable)), Actions(visible, script))

        effort: str | None = None

        def chat(messages: list[Message]) -> ChatResult:
            nonlocal effort
            result = self._gateway.chat(
                model,
                messages,
                label="Evaluation",
                tools=toolbox.specs,
                cancelled=self._stop.is_set,
                reasoning_effort=effort,
            )
            effort = effort_after(result, model)
            run.results.append(result)
            return result

        system = f"{_SYSTEM} Work on the project with your tools. Call finish when you are done."
        messages = [Message("system", system), Message("user", case.prompt)]
        budget = model.context_length - model.max_output_tokens
        return run_tool_loop(messages, chat, lambda c: toolbox.execute(c.name, c.arguments), tools, 16, budget)

    def _workspace(self, files: dict[str, str]) -> Path:
        workspace = self._settings.projects_dir / f"_evaluation-{new_id()[:12]}"
        workspace.mkdir(parents=True)
        for name, content in files.items():
            (workspace / name).write_text(content, "utf-8", newline="\n")
        GitRepository(workspace).init()
        self._broker.prepare_workspace(workspace)
        return workspace

    def _execute(self, workspace: Path, script: str) -> CommandResult:
        return self._broker.run(
            workspace,
            ["python", script],
            {"python": Path(getattr(sys, "_base_executable", sys.executable))},
            Scope(),
            "evaluation",
            timeout_s=30,
            cancelled=self._stop.is_set,
            record=False,
        )

    def _check(self, workspace: Path, checks: str, success: str) -> tuple[bool, str]:
        script = workspace / "_aep_check.py"
        script.write_text(checks + "\nprint('AEP-CHECKS-PASSED')\n", "utf-8", newline="\n")
        try:
            result = self._execute(workspace, script.name)
        finally:
            script.unlink(missing_ok=True)
        output = result.output(1500)
        # The marker shows that the script reached its end, not merely that it exited with code 0.
        ok = result.ok and "AEP-CHECKS-PASSED" in output
        return ok, success if ok else output.strip() or f"Exit code {result.exit_code} ({result.outcome})"

    def history(self) -> list[tuple[ModelEvaluation, list[ModelEvaluationCase]]]:
        with self._db.session() as s:
            evaluations = list(s.scalars(select(ModelEvaluation).order_by(ModelEvaluation.created_at.desc()).limit(50)))
            in_list = ModelEvaluationCase.evaluation_id.in_([e.id for e in evaluations])
            cases = list(s.scalars(select(ModelEvaluationCase).where(in_list).order_by(ModelEvaluationCase.created_at)))
        return [(e, [c for c in cases if c.evaluation_id == e.id]) for e in evaluations]
