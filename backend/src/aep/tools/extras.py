"""Tools that every agent has besides the files of the project: its shell, its programs, a todo list and the web."""

import ipaddress
import re
import socket
from collections.abc import Callable
from dataclasses import replace
from html import unescape
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from aep.model_runtime.types import ToolSpec
from aep.tools.browsing import BROWSER, AgentBrowser
from aep.tools.shell import AgentShell
from aep.tools.toolbox import Extra, ToolResult

_SHELL = {"type": "string", "enum": ["cmd", "powershell"], "description": "cmd unless you say otherwise"}
_SHELL_UNIX = {
    "type": "string",
    "enum": ["cmd", "powershell", "bash"],
    "description": "cmd unless you say otherwise. bash is a small Unix shell (busybox) with ls, cat, grep, sed, awk, "
    "find and here-documents, where ; $? and /dev/null work. Programs such as python, node and git start in all three",
}
_PAGE = 20_000
_STATES = ("pending", "in_progress", "done")


def _tool(tool: str, description: str, required: list[str], /, **properties: dict[str, Any]) -> ToolSpec:
    return ToolSpec(tool, description, {"type": "object", "properties": properties, "required": required})


RUN = _tool(
    "run_command",
    "Run a command in the project and return its output and exit code. It runs in a place that is closed off from the "
    "rest of the computer and has the internet, so you can install packages and tools there. Your shell remembers "
    "the folder you changed to and the variables you set. Files that a command makes stay in the project, unless "
    ".gitignore names them. A command gets no input: use options such as --yes. It is stopped after 2 minutes unless "
    "you give more. For a program that keeps running, such as a server, use start_process. This is Windows: in cmd, "
    "join commands with && or &, the exit code is %ERRORLEVEL%, and nothing is written to nul. Forms of other "
    "systems such as ; $? /dev/null and /home do not work.",
    ["command"],
    command={"type": "string", "description": "The command. Several lines run one after the other"},
    shell=_SHELL,
    seconds={"type": "integer", "description": "How long it may take, at most 900"},
)
START = _tool(
    "start_process",
    "Start a program that keeps running, such as a server that you want to try or a watcher. It runs in the same "
    "place as your commands, so they can reach it, for example at http://127.0.0.1:<port>. You get what it prints in "
    "its first seconds. Read more with read_process, and end it with stop_process.",
    ["name", "command"],
    name={"type": "string", "description": "A short name of your choice, such as server"},
    command={"type": "string", "description": "The command that starts it"},
    shell=_SHELL,
)
READ = _tool(
    "read_process",
    "What a program that you started has printed since you last looked, and whether it is still running.",
    ["name"],
    name={"type": "string"},
)
STOP = _tool("stop_process", "End a program that you started.", ["name"], name={"type": "string"})
TODO = _tool(
    "todo",
    "Keep your list of what there is to do. Send the whole list every time. The developer sees it while you work. "
    "Use it for work with several steps, and mark a step as done when it is.",
    ["items"],
    items={
        "type": "array",
        "items": {
            "type": "object",
            "properties": {"text": {"type": "string"}, "state": {"type": "string", "enum": list(_STATES)}},
            "required": ["text", "state"],
        },
    },
)
FETCH = _tool(
    "web_fetch",
    "Read a page from the internet as text, for example the documentation of a package.",
    ["url"],
    url={"type": "string", "description": "An address that starts with https:// or http://"},
)


def _public(host: str) -> bool:
    """Whether a name leads to the internet and not to this computer or its network."""
    try:
        found = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except OSError:
        return False
    return bool(found) and all(ipaddress.ip_address(str(a).split("%")[0]).is_global for a in found)


def fetch(url: str, client: httpx.Client | None = None, public: Callable[[str], bool] = _public) -> ToolResult:
    """The platform reads the page, outside every sandbox. So it must not be led to this computer or its network."""
    own = client or httpx.Client(timeout=20, follow_redirects=False, headers={"User-Agent": "sonio-agent"})
    try:
        for _ in range(6):
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                return ToolResult(False, "Give an address that starts with https:// or http://.")
            if not public(parts.hostname):
                return ToolResult(
                    False, f"{parts.hostname} is not an address on the internet. Use run_command for your own server."
                )
            with own.stream("GET", url) as response:
                if response.is_redirect and "location" in response.headers:
                    url = urljoin(url, response.headers["location"])
                    continue
                kind = response.headers.get("content-type", "")
                if not re.search(r"text|json|xml|javascript|yaml", kind):
                    return ToolResult(False, f"This is not text ({kind or 'unknown type'}).")
                data = b""
                for piece in response.iter_bytes():
                    data += piece
                    if len(data) > 2_000_000:
                        break
                text = data.decode(response.encoding or "utf-8", errors="replace")
                if "html" in kind:
                    text = re.sub(r"(?is)<(script|style|svg|noscript)\b.*?</\1>", " ", text)
                    text = re.sub(r"(?i)<(br|/p|/div|/li|/h\d|/tr)\b[^>]*>", "\n", text)
                    text = unescape(re.sub(r"<[^>]+>", " ", text))
                    text = re.sub(r"[ \t\r\f]+", " ", text)
                    text = "\n".join(line.strip() for line in text.split("\n"))
                    text = re.sub(r"\n{3,}", "\n\n", text).strip()
                more = f"\n... [{len(text) - _PAGE} more characters]" if len(text) > _PAGE else ""
                state = "" if response.status_code < 400 else f"(status {response.status_code})\n"
                return ToolResult(response.status_code < 400, f"{state}{text[:_PAGE]}{more}")
        return ToolResult(False, "Too many redirections.")
    except httpx.HTTPError as exc:
        return ToolResult(False, f"The page could not be read: {type(exc).__name__}: {exc}")
    finally:
        if client is None:
            own.close()


def _text(given: dict[str, Any], name: str) -> str:
    value = given.get(name)
    return value.strip() if isinstance(value, str) else ""


def agent_tools(
    shell: AgentShell,
    save_todo: Callable[[list[dict[str, str]]], None],
    commands: bool = True,
    browser: AgentBrowser | None = None,
) -> Extra:
    """The tools of one agent. `commands` is False for an agent that may only look."""

    def kind(given: dict[str, Any]) -> str:
        asked = _text(given, "shell").lower()
        if asked in ("bash", "sh", "ash", "busybox", "unix"):
            return "bash"
        return "powershell" if asked in ("powershell", "pwsh", "ps") else "cmd"

    def run(given: dict[str, Any]) -> ToolResult:
        if not _text(given, "command"):
            return ToolResult(False, "run_command needs a command.")
        try:
            seconds = min(max(float(given.get("seconds") or 120), 1), 900)
        except (TypeError, ValueError):
            seconds = 120
        return shell.run(given["command"], kind(given), seconds)

    def start(given: dict[str, Any]) -> ToolResult:
        if not _text(given, "command") or not _text(given, "name"):
            return ToolResult(False, "start_process needs a name and a command.")
        return shell.start(_text(given, "name"), given["command"], kind(given))

    def todo(given: dict[str, Any]) -> ToolResult:
        kept = []
        for item in given["items"]:
            if _text(item, "text"):
                state = _text(item, "state").lower()
                kept.append({"text": _text(item, "text")[:300], "state": state if state in _STATES else "pending"})
        save_todo(kept)
        left = sum(i["state"] != "done" for i in kept)
        return ToolResult(True, f"Saved: {len(kept)} items, {left} still to do.")

    tools: dict[str, tuple[ToolSpec, Callable[[dict[str, Any]], ToolResult]]] = {
        READ.name: (READ, lambda g: shell.read(_text(g, "name"))),
        STOP.name: (STOP, lambda g: shell.stop(_text(g, "name"))),
        TODO.name: (TODO, todo),
        FETCH.name: (FETCH, lambda g: fetch(_text(g, "url"))),
    }
    if browser is not None:
        tools[BROWSER.name] = (BROWSER, browser.use)
    if commands:
        run_spec, start_spec, unix = RUN, START, {"shell": _SHELL_UNIX}
        if shell.unix:  # only named to the model where it is installed
            run_spec, start_spec = (
                replace(s, parameters={**s.parameters, "properties": {**s.parameters["properties"], **unix}})
                for s in (RUN, START)
            )
        tools |= {RUN.name: (run_spec, run), START.name: (start_spec, start)}
    return tools
