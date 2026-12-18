"""Running an agent: one recorded session with one role, one model and one set of permissions."""

import json
import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel
from sqlalchemy import select

from aep.agents.loop import CHARS_PER_TOKEN, run_tool_loop
from aep.agents.registry import AgentRegistry
from aep.agents.skills import CAREFUL, Activity, Guide, guide_for, instructions_with
from aep.config import Settings
from aep.database.models import AgentDefinition, AgentRun, Instruction, ModelConfiguration, ToolCall, new_id, utcnow
from aep.database.session import Database
from aep.domain.errors import ApprovalRequired, OperationCancelled
from aep.model_runtime.gateway import ModelGateway, effort_after
from aep.model_runtime.types import Cancelled, ChatResult, Message, ToolInvocation, ToolSpec
from aep.observability.events import EventLog, Scope
from aep.tools.toolbox import ToolResult

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class Tools(Protocol):
    """What an agent can do: usually a Toolbox."""

    @property
    def specs(self) -> list[ToolSpec]: ...

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolResult: ...


class AgentSession:
    def __init__(
        self,
        runner: "AgentRunner",
        run_id: str,
        definition: AgentDefinition,
        guide: Guide | None,
        effort: str | None,
        model: ModelConfiguration,
        scope: Scope,
        cancelled: Cancelled,
        transcript: Path,
    ) -> None:
        self._runner = runner
        self.run_id = run_id
        self.definition = definition
        self._guide = guide
        self._effort = effort
        self.model = model
        self.scope = scope
        self._cancelled = cancelled
        self._transcript = transcript
        self._sequence = 0
        self._heard = utcnow()
        self.summary: str | None = None
        self.finished = False  # whether work() ended because the agent said so

    @property
    def context_chars(self) -> int:
        """Room for context material in a prompt, leaving space for instructions, dialogue and the answer."""
        tokens = self.model.context_length - self.model.max_output_tokens
        return max(int(tokens * CHARS_PER_TOKEN * 0.6) - (len(self._guide.text) if self._guide else 0), 4000)

    def _write_transcript(self, kind: str, **data: Any) -> None:
        with self._transcript.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": utcnow().isoformat(), "kind": kind, **data}, default=str) + "\n")

    def _observe(self, result: ChatResult) -> None:
        calls = [c.__dict__ for c in result.tool_calls]
        self._write_transcript("response", content=result.content, thinking=result.thinking, tool_calls=calls)
        with self._runner.db.session() as s:
            run = s.get_one(AgentRun, self.run_id)
            run.inference_calls += 1
            run.prompt_tokens += result.prompt_tokens
            run.completion_tokens += result.completion_tokens
            run.inference_ms += result.total_ms

    def _system(self, *, tools: bool) -> Message:
        return Message("system", instructions_with(self.definition.instructions, self._guide))

    def _said_meanwhile(self) -> str | None:
        """What the developer said to this agent, or to all of them, since it last looked."""
        with self._runner.db.session() as s:
            mine = Instruction.task_id.is_(None) | (Instruction.task_id == self.scope.task_id)
            new = (Instruction.workflow_id == self.scope.workflow_id) & (Instruction.created_at > self._heard)
            found = list(s.scalars(select(Instruction).where(mine, new).order_by(Instruction.created_at)))
        if not found:
            return None
        self._heard = found[-1].created_at
        said = "\n".join(f"- {i.text}" for i in found)
        self._write_transcript("developer", text=said)
        self._runner.events.emit("agent.heard", f"{self.definition.title} read your message", self.scope)
        return (
            f"The developer says now:\n{said}\nThis comes before the specification where they differ. Take it into "
            "account in your task, also in what you have already written, and continue with a tool call."
        )

    def structured(self, prompt: str, schema: type[T], validate: Callable[[T], None] | None = None) -> T:
        messages = [self._system(tools=False), Message("user", prompt)]
        self._write_transcript("prompt", messages=[m.__dict__ for m in messages])
        return self._runner.gateway.structured(
            self.model,
            messages,
            schema,
            label=f"{self.definition.title}: {schema.__name__}",
            validate=validate,
            cancelled=self._cancelled,
            observe=self._observe,
            reasoning_effort=self._effort,
        )

    def work(
        self,
        prompt: str,
        toolbox: Tools,
        *,
        max_steps: int | None = None,
        temperature: float | None = None,
        before_call: Callable[[], None] = lambda: None,
    ) -> str:
        """Let the agent use tools until it finishes. `before_call` can stop it, when a budget is used up."""
        messages = [self._system(tools=True), Message("user", prompt)]
        self._write_transcript("prompt", messages=[m.__dict__ for m in messages])
        budget = self.model.context_length - self.model.max_output_tokens

        effort = self._effort

        def chat(conversation: list[Message]) -> ChatResult:
            nonlocal effort
            if said := self._said_meanwhile():
                conversation.append(Message("user", said))
            before_call()
            result = self._runner.gateway.chat(
                self.model,
                conversation,
                label=self.definition.title,
                tools=toolbox.specs,
                temperature=temperature,
                cancelled=self._cancelled,
                reasoning_effort=effort,
            )
            self._observe(result)
            effort = effort_after(result, self.model) or self._effort
            return result

        names = {s.name for s in toolbox.specs}
        self.finished = False
        while True:
            summary = run_tool_loop(messages, chat, lambda call: self._execute(toolbox, call), names, max_steps, budget)
            if (said := self._said_meanwhile()) is None:
                break
            last = next(n for n in range(len(messages) - 1, -1, -1) if messages[n].role == "assistant")
            for call in messages[last].tool_calls[len(messages) - last - 1 :]:  # every call needs an answer
                messages.append(Message("tool", "Not finished yet.", tool_name=call.name, tool_call_id=call.id))
            messages.append(Message("user", said))
        self.finished = True
        return summary

    def _execute(self, toolbox: Tools, call: ToolInvocation) -> ToolResult:
        started = time.monotonic()
        outcome = toolbox.execute(call.name, call.arguments)
        self._sequence += 1
        self._write_transcript("tool", name=call.name, arguments=call.arguments, ok=outcome.ok, result=outcome.text)
        # File contents are in Git and in the transcript; the row keeps only a short form.
        short = {
            k: v if len(str(v)) <= 300 else f"{str(v)[:300]}... [{len(str(v))} chars]"
            for k, v in call.arguments.items()
        }
        with self._runner.db.session() as s:
            s.add(
                ToolCall(
                    agent_run_id=self.run_id,
                    sequence=self._sequence,
                    tool=call.name[:100],
                    arguments=short,
                    ok=outcome.ok,
                    result=outcome.text[:2000].replace("\0", ""),
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
            )
        shown = call.arguments.get("path") or call.arguments.get("command")
        target = f" {shown}" if isinstance(shown, str) else ""
        self._runner.events.emit(
            "agent.tool",
            f"{self.definition.title}: {call.name}{target}"[:300] + ("" if outcome.ok else " (rejected)"),
            self.scope,
            tool=call.name[:100],
            ok=outcome.ok,
        )
        return outcome


class AgentRunner:
    def __init__(
        self, settings: Settings, db: Database, events: EventLog, gateway: ModelGateway, registry: AgentRegistry
    ) -> None:
        self._settings = settings
        self.db = db
        self.events = events
        self.gateway = gateway
        self.registry = registry

    @contextmanager
    def session(
        self,
        role: str,
        activity: Activity,
        purpose: str,
        scope: Scope,
        cancelled: Cancelled,
        model: ModelConfiguration | None = None,
    ) -> Iterator[AgentSession]:
        definition = self.registry.get(role)
        model = model or self.gateway.registry.for_role(role)
        guide = guide_for(activity) if model.use_skills else None
        effort = (model.careful_effort if activity in CAREFUL else None) or model.reasoning_effort
        run_id = new_id()
        scope = replace(scope, agent_run_id=run_id)
        transcript = self._settings.logs_dir / "agents" / time.strftime("%Y-%m-%d") / f"{run_id}.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        options = {
            "context_length": model.context_length,
            "max_output_tokens": model.max_output_tokens,
            "temperature": model.temperature,
            "top_p": model.top_p,
            "reasoning_effort": effort,
            "quantization": model.quantization,
        }
        if guide:
            options["skill_sha256"] = guide.sha256  # the exact text is in the transcript
        with self.db.session() as s:
            s.add(
                AgentRun(
                    id=run_id,
                    project_id=scope.project_id,
                    workflow_id=scope.workflow_id,
                    task_id=scope.task_id,
                    role=role,
                    definition_version=definition.version,
                    purpose=purpose,
                    model_ref=model.model_ref,
                    model_options=options,
                    skills=[guide.skill] if guide else [],
                    transcript_path=str(transcript),
                )
            )
        self.events.emit("agent.started", f"{definition.title} started: {purpose}", scope, role=role)
        session = AgentSession(self, run_id, definition, guide, effort, model, scope, cancelled, transcript)
        try:
            yield session
        except OperationCancelled:
            self._finish(session, "CANCELLED", None)
            raise
        except ApprovalRequired as exc:
            self._finish(session, "INTERRUPTED", f"Waiting for approval: {exc}"[:2000])
            raise
        except Exception as exc:
            self._finish(session, "FAILED", f"{type(exc).__name__}: {exc}"[:2000])
            raise
        else:
            self._finish(session, "FINISHED", None)

    def _finish(self, session: AgentSession, status: str, error: str | None) -> None:
        with self.db.session() as s:
            run = s.get_one(AgentRun, session.run_id)
            run.status, run.error, run.summary, run.finished_at = status, error, session.summary, utcnow()
        message = f"{session.definition.title} {status.lower()}" + (f": {error}" if error else "")
        level = "warning" if status == "FAILED" else "info"
        self.events.emit("agent.finished", message[:500], session.scope, level=level, status=status)
