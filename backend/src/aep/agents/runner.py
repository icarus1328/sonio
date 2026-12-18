"""Running an agent: one recorded session with one role, one model and one set of permissions."""

import base64
import json
import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel
from sqlalchemy import select

from aep.agents.loop import CHARS_PER_TOKEN, run_tool_loop
from aep.agents.registry import AgentRegistry
from aep.agents.skills import CAREFUL, Activity, Guide, guide_for, instructions_with
from aep.config import Settings
from aep.database.models import (
    AgentDefinition,
    AgentRun,
    Instruction,
    ModelCall,
    ModelConfiguration,
    ToolCall,
    new_id,
    utcnow,
)
from aep.database.session import Database
from aep.domain.errors import ApprovalRequired, ModelKeepsFailing, OperationCancelled, ProviderError, ResourceError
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


_RESUMED = (
    "Your work was interrupted and goes on now. Programs that you started are no longer running, and your shell is in "
    "the root of the project again, without the variables you set. Look at the state of the project if you are not "
    "sure where you were, and continue."
)


def dump_messages(messages: list[Message]) -> list[dict[str, Any]]:
    """A conversation as it is stored. What only a provider understands is left out: it goes on from the text."""
    return [
        {
            "role": m.role,
            "content": m.content,
            "tool_calls": [{"name": c.name, "arguments": c.arguments, "id": c.id} for c in m.tool_calls],
            "tool_name": m.tool_name,
            "tool_call_id": m.tool_call_id,
            "thinking": m.thinking,
            "images": [base64.b64encode(i).decode() for i in m.images],
        }
        for m in messages
    ]


def load_messages(stored: list[dict[str, Any]]) -> list[Message]:
    return [
        Message(
            m["role"],
            m["content"],
            [ToolInvocation(c["name"], c["arguments"], c.get("id", "")) for c in m.get("tool_calls", [])],
            m.get("tool_name"),
            m.get("tool_call_id"),
            [base64.b64decode(i) for i in m.get("images", [])],
            m.get("thinking", ""),
        )
        for m in stored
    ]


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
        restored: list[Message] | None = None,
    ) -> None:
        self._restored = restored  # its conversation so far, if this work was interrupted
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
            run.cache_read_tokens += result.cache_read_tokens
            run.cache_write_tokens += result.cache_write_tokens
            run.inference_ms += result.total_ms
            s.add(
                ModelCall(
                    agent_run_id=self.run_id,
                    workflow_id=self.scope.workflow_id,
                    sequence=run.inference_calls,
                    model_ref=self.model.model_ref,
                    prompt_tokens=result.prompt_tokens,
                    cache_read_tokens=result.cache_read_tokens,
                    cache_write_tokens=result.cache_write_tokens,
                    completion_tokens=result.completion_tokens,
                    duration_ms=result.total_ms,
                )
            )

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
        names = {s.name for s in toolbox.specs}
        if self._restored:
            messages = [self._system(tools=True), *self._restored[1:]]
            if (done := self._catch_up(messages, toolbox)) is not None:
                return done
            messages.append(Message("user", _RESUMED))
            self._write_transcript("resumed", messages=len(messages))
        else:
            messages = [self._system(tools=True), Message("user", prompt)]
            self._write_transcript("prompt", messages=[m.__dict__ for m in messages])
        budget = self.model.context_length - self.model.max_output_tokens
        self._save(messages)

        effort = self._effort

        def chat(conversation: list[Message]) -> ChatResult:
            nonlocal effort
            if said := self._said_meanwhile():
                conversation.append(Message("user", said))
            before_call()
            watched = self._runner.watch(self.run_id)
            try:
                result = self._runner.gateway.chat(
                    self.model,
                    conversation,
                    label=self.definition.title,
                    tools=toolbox.specs,
                    temperature=temperature,
                    cancelled=self._cancelled,
                    reasoning_effort=effort,
                    on_piece=watched.add,
                )
            except (ProviderError, ResourceError) as exc:
                # The gateway has tried again already where that can help. Now somebody has to look at it.
                raise ModelKeepsFailing(
                    f"{self.definition.title} cannot go on: {self.model.model_ref} keeps failing. {exc.message} "
                    "The work is paused. Choose Resume to try again, or give this agent another model in the settings "
                    "of the project first."
                ) from exc
            watched.writing = False
            self._observe(result)
            effort = effort_after(result, self.model) or self._effort
            return result

        self.finished = False
        while True:
            summary = run_tool_loop(
                messages,
                chat,
                lambda call: self._execute(toolbox, call),
                names,
                max_steps,
                budget,
                lambda: self._save(messages),
            )
            if (said := self._said_meanwhile()) is None:
                break
            last = next(n for n in range(len(messages) - 1, -1, -1) if messages[n].role == "assistant")
            for call in messages[last].tool_calls[len(messages) - last - 1 :]:  # every call needs an answer
                messages.append(Message("tool", "Not finished yet.", tool_name=call.name, tool_call_id=call.id))
            messages.append(Message("user", said))
        self.finished = True
        return summary

    def _save(self, messages: list[Message]) -> None:
        """Keep the conversation with the run, so that a restart or a pause continues it instead of starting again."""
        with self._runner.db.session() as s:
            s.get_one(AgentRun, self.run_id).conversation = dump_messages(messages)

    def _catch_up(self, messages: list[Message], toolbox: Tools) -> str | None:
        """Carry out tool calls that the agent had asked for when it was interrupted. Returns its summary if one of
        them was to finish."""
        last = next((n for n in range(len(messages) - 1, -1, -1) if messages[n].role == "assistant"), None)
        if last is None:
            return None
        for call in messages[last].tool_calls[len(messages) - last - 1 :]:
            outcome = self._execute(toolbox, call)
            if outcome.finished:
                self.finished = True
                return outcome.text
            messages.append(Message("tool", outcome.text, tool_name=call.name, tool_call_id=call.id))
        return None

    def _execute(self, toolbox: Tools, call: ToolInvocation) -> ToolResult:
        started = time.monotonic()
        shown = call.arguments.get("path") or call.arguments.get("command") or call.arguments.get("name")
        self._runner.watch(self.run_id, fresh=False).doing = (
            f"{call.name} {shown}"[:300] if isinstance(shown, str) else call.name[:100]
        )
        try:
            outcome = toolbox.execute(call.name, call.arguments)
        finally:
            self._runner.watch(self.run_id, fresh=False).doing = None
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


_SHOWN = 6000  # how much of what an agent is writing is kept to be looked at


@dataclass
class Watched:
    """What an agent is doing at this moment, for somebody who looks on. Nothing of it is stored."""

    text: str = ""  # the answer that it is writing now, or wrote last
    thinking: str = ""
    calling: str | None = None  # the tool that its answer calls, as soon as the model names it
    doing: str | None = None  # the tool call that runs now
    writing: bool = False

    def add(self, kind: str, piece: str) -> None:
        self.writing = True
        if kind == "tool":
            self.calling = piece
        elif kind == "thinking":
            self.thinking = (self.thinking + piece)[-_SHOWN:]
        else:
            self.text = (self.text + piece)[-_SHOWN:]


class AgentRunner:
    def __init__(
        self, settings: Settings, db: Database, events: EventLog, gateway: ModelGateway, registry: AgentRegistry
    ) -> None:
        self._settings = settings
        self.db = db
        self.events = events
        self.gateway = gateway
        self.registry = registry
        self._watched: dict[str, Watched] = {}

    def watch(self, run_id: str, fresh: bool = True) -> Watched:
        """What is shown of an agent while it works. `fresh` starts anew, for the next answer of its model."""
        if fresh or run_id not in self._watched:
            self._watched[run_id] = Watched()
        return self._watched[run_id]

    def watched(self, run_id: str) -> Watched | None:
        return self._watched.get(run_id)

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
        earlier = self._interrupted(role, purpose, scope)
        restored = load_messages(earlier.conversation or []) if earlier else None
        run_id = earlier.id if earlier else new_id()
        scope = replace(scope, agent_run_id=run_id)
        transcript = (
            Path(earlier.transcript_path)
            if earlier and earlier.transcript_path
            else self._settings.logs_dir / "agents" / time.strftime("%Y-%m-%d") / f"{run_id}.jsonl"
        )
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
            if earlier:
                row = s.get_one(AgentRun, run_id)
                row.status, row.error, row.finished_at = "RUNNING", None, None
                row.model_ref, row.model_options = model.model_ref, options
        if not earlier:  # an interrupted run keeps its record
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
        verb = "goes on" if earlier else "started"
        self.events.emit("agent.started", f"{definition.title} {verb}: {purpose}", scope, role=role)
        session = AgentSession(self, run_id, definition, guide, effort, model, scope, cancelled, transcript, restored)
        try:
            yield session
        except OperationCancelled:
            self._finish(session, "CANCELLED", None)
            raise
        except ApprovalRequired as exc:
            self._finish(session, "INTERRUPTED", f"Waiting for approval: {exc}"[:2000])
            raise
        except Exception as exc:
            waits = getattr(exc, "pauses", False)  # the developer paused it, or its budget is used up
            self._finish(session, "INTERRUPTED" if waits else "FAILED", f"{type(exc).__name__}: {exc}"[:2000])
            raise
        else:
            self._finish(session, "FINISHED", None)

    def _interrupted(self, role: str, purpose: str, scope: Scope) -> AgentRun | None:
        """The same work of the same agent, if it was stopped before it finished and its conversation was kept."""
        if scope.workflow_id is None:
            return None
        with self.db.session() as s:
            same = (AgentRun.workflow_id == scope.workflow_id) & (AgentRun.role == role) & (AgentRun.purpose == purpose)
            task = AgentRun.task_id.is_(None) if scope.task_id is None else AgentRun.task_id == scope.task_id
            last = s.scalar(select(AgentRun).where(same & task).order_by(AgentRun.created_at.desc()).limit(1))
        if last is None or last.status == "FINISHED" or not last.conversation:
            return None
        return last

    def _finish(self, session: AgentSession, status: str, error: str | None) -> None:
        self._watched.pop(session.run_id, None)
        with self.db.session() as s:
            run = s.get_one(AgentRun, session.run_id)
            run.status, run.error, run.summary, run.finished_at = status, error, session.summary, utcnow()
        message = f"{session.definition.title} {status.lower()}" + (f": {error}" if error else "")
        level = "warning" if status == "FAILED" else "info"
        self.events.emit("agent.finished", message[:500], session.scope, level=level, status=status)
