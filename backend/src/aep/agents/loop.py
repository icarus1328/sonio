"""The tool-use loop: independent of where it is recorded, so agents and model evaluation share it."""

import itertools
import json
import re
from collections.abc import Callable
from dataclasses import replace

from aep.domain.errors import AepError
from aep.model_runtime.types import ChatResult, Message, ToolInvocation
from aep.tools.toolbox import ToolResult

CHARS_PER_TOKEN = 3.2  # deliberately low for code, so the estimate errs towards trimming early


class AgentStalledError(AepError):
    """The agent stopped making progress or used up its steps."""

    code = "agent_stalled"


def run_tool_loop(
    messages: list[Message],
    chat: Callable[[list[Message]], ChatResult],
    execute: Callable[[ToolInvocation], ToolResult],
    tool_names: set[str],
    max_steps: int | None,
    budget_tokens: int,
    changed: Callable[[], None] = lambda: None,
) -> str:
    """Alternate between the model and its tools until it finishes. Returns its summary.

    Without `max_steps` nothing here ends the work: the budget of the developer does, and an agent that repeats itself
    is stopped.
    """
    seen: dict[str, int] = {}
    silent = 0
    for step in range(max_steps) if max_steps else itertools.count():
        fit_context(messages, budget_tokens)
        result = chat(messages)
        calls = result.tool_calls or parse_text_calls(result.content, tool_names)
        if not calls:
            silent += 1
            if silent >= 3:
                raise AgentStalledError("The agent stopped using its tools.")
            messages.append(Message("assistant", result.content[:3000]))
            reason = " Your last answer was cut off; write less at once." if result.finish_reason == "length" else ""
            nudge = "Nothing was saved: only tool calls have an effect. Continue with a tool call, or call finish."
            messages.append(Message("user", nudge + reason))
            continue
        silent = 0
        said = result.content if result.tool_calls else ""
        messages.append(Message("assistant", said, tool_calls=calls, thinking=result.thinking, state=result.state))
        changed()  # the conversation is kept, so that it can go on after a stop
        left = max_steps - step - 1 if max_steps else -1
        for call in calls:
            outcome = execute(call)
            if outcome.finished:
                return outcome.text
            text = outcome.text
            stable = re.sub(r"\d+\.\d+s", "", outcome.text)  # durations differ even when nothing else does
            key = json.dumps([call.name, call.arguments, stable], sort_keys=True, default=str)
            seen[key] = seen.get(key, 0) + 1
            if seen[key] >= 5:
                raise AgentStalledError(f"The agent repeated the same {call.name} call without progress.")
            if seen[key] >= 2:
                text += "\n(You already did exactly this, with the same result. Do something different.)"
            if left == 2 and call is calls[-1]:
                text += "\n(Only 2 steps are left. Call finish now with what you have.)"
            messages.append(Message("tool", text, tool_name=call.name, tool_call_id=call.id))
            changed()
    raise AgentStalledError(f"The agent did not finish within {max_steps} steps.")  # only with a limit


def fit_context(messages: list[Message], budget_tokens: int) -> None:
    """Shorten the oldest tool traffic in place until the conversation fits. Instructions and the task stay.

    When it has to shorten, it makes room for many steps at once, down to half of the window. A model runtime keeps
    what it has already read of a conversation, and a provider charges a fraction for it, but only up to the first
    place that changed. Shortening a little with every step would change the beginning every time.
    """

    def size() -> float:
        texts = [t for m in messages for t in (m.content, m.thinking, *(json.dumps(c.arguments) for c in m.tool_calls))]
        return sum(map(len, texts)) / CHARS_PER_TOKEN

    if size() <= budget_tokens * 0.85:
        return
    for message in messages:
        message.state = None  # bound to the text that is shortened now
    for index in range(2, max(len(messages) - 4, 2)):
        if size() <= budget_tokens * 0.5:
            return
        message = messages[index]
        message.thinking = ""
        if message.role == "tool" and len(message.content) > 200:
            message.content = message.content[:150] + "\n[shortened to save space; call the tool again if needed]"
        message.tool_calls = _short_calls(message)
    # Long reasoning can fill the window on its own, and the runtime would then drop the task to make room.
    recent = messages[max(len(messages) - 4, 2) :]
    for message in recent:
        if size() <= budget_tokens:
            return
        message.thinking = ""
    for message in recent:
        if size() <= budget_tokens:
            return
        if message.role == "tool" and len(message.content) > 3000:
            message.content = f"{message.content[:1000]}\n[shortened to save space]\n{message.content[-1500:]}"
    for message in recent:
        if size() <= budget_tokens:
            return
        message.tool_calls = _short_calls(message)


def _short_calls(message: Message) -> list[ToolInvocation]:
    return [
        replace(c, arguments={k: v if len(str(v)) < 200 else "[shortened]" for k, v in c.arguments.items()})
        for c in message.tool_calls
    ]


_TEXT_CALL = re.compile(r'\{\s*"(?:name|function|arguments)"')


def parse_text_calls(content: str, names: set[str]) -> list[ToolInvocation]:
    """Recover tool calls that a model wrote as JSON text instead of using the tool-call channel."""
    calls = []
    decoder = json.JSONDecoder(strict=False)
    position = 0
    while (match := _TEXT_CALL.search(content, position)) is not None:
        try:
            value, position = decoder.raw_decode(content, match.start())
        except json.JSONDecodeError:
            position = match.end()
            continue
        name = value.get("name") or value.get("function")
        arguments = value.get("arguments", value.get("parameters", {}))
        if isinstance(name, str) and name in names and isinstance(arguments, dict):
            calls.append(ToolInvocation(name, arguments))
    return calls
