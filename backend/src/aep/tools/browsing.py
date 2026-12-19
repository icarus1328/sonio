"""The browser of one agent: it opens pages of servers that the agent started, and uses them as a person would.

The browser runs outside the closed-off place, without a window and with a profile of its own. The servers of the
agent run inside, so a tunnel carries the connections there, as it does for the developer's own browser. The browser
may load only from those servers; every other address is refused.
"""

import threading
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aep.domain.errors import AepError, OperationCancelled
from aep.execution.broker import ExecutionBroker
from aep.execution.tunnel import Tunnel
from aep.model_runtime.types import ToolSpec
from aep.testing.browser import Browser, BrowserError, find_browser, origin
from aep.tools.toolbox import ToolResult

_LOCAL = {"localhost", "127.0.0.1", "::1"}
_READY_S = 20
ACTIONS = ("open", "look", "click", "fill", "press")

BROWSER = ToolSpec(
    "browser",
    "Use a web page of this project in a real browser, as a person would. Start the server first with start_process. "
    "Every action returns the page as it is afterwards: its text, the numbered things that can be used (links, "
    "buttons, fields, choices), and what went wrong (errors in the code of the page, requests that failed). "
    "open: load a page, with `url` such as http://127.0.0.1:3000/. look: the page as it is now. click: the element "
    "with `number`. fill: put `text` into the field with `number`, or choose the entry `text` of a list of choices. "
    "press: the key `key` (Enter, Escape, Tab, Space or an arrow key). The numbers change after every action, so use "
    "those of the last answer. Only pages of servers that run in this project can be opened.",
    {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": list(ACTIONS)},
            "url": {"type": "string", "description": "For open: the address of the page on this computer"},
            "number": {"type": "integer", "description": "For click and fill: the number of the element"},
            "text": {"type": "string", "description": "For fill: what to type, or the choice to select"},
            "key": {"type": "string", "description": "For press: Enter, Escape, Tab, Space, ArrowDown and so on"},
        },
        "required": ["action"],
    },
)


class AgentBrowser:
    def __init__(self, broker: ExecutionBroker, workspace: Path, cancelled: Callable[[], bool]) -> None:
        self._broker = broker
        self._workspace = workspace
        self._cancelled = cancelled
        self._stop = threading.Event()
        self._tunnel: Tunnel | None = None
        self._browser: Browser | None = None
        self._inside: dict[str, str] = {}  # the address the browser uses -> the one the agent knows
        self._lock = threading.Lock()

    def use(self, given: dict[str, Any]) -> ToolResult:
        action = str(given.get("action") or "").strip().lower()
        if action not in ACTIONS:
            return ToolResult(False, f"browser needs an action: {', '.join(ACTIONS)}.")
        with self._lock:
            note = ""
            try:
                if action == "open":
                    self._open(str(given.get("url") or "").strip())
                elif self._browser is None:
                    return ToolResult(False, "No page is open. Use the action open with a url first.")
                elif action == "click":
                    self._browser.click(self._number(given))
                elif action == "fill":
                    if not isinstance(given.get("text"), str):
                        return ToolResult(False, "fill needs `text`: what to type, or the choice to select.")
                    note = self._browser.fill(self._number(given), given["text"])
                elif action == "press":
                    self._browser.press(str(given.get("key") or ""))
                return ToolResult(True, (f"{note}\n\n" if note else "") + self._page())
            except OperationCancelled:
                raise
            except (AepError, OSError, ValueError) as exc:
                return ToolResult(False, self._shown(getattr(exc, "message", None) or str(exc)))

    @staticmethod
    def _number(given: dict[str, Any]) -> int:
        try:
            return int(given["number"])
        except (KeyError, TypeError, ValueError):
            raise BrowserError("Give the `number` of the element, from the last answer of this tool.") from None

    def _open(self, address: str) -> None:
        parts = urlsplit(address if "://" in address else f"http://{address}")
        if parts.scheme != "http" or parts.hostname not in _LOCAL or not parts.port:
            raise BrowserError(
                "Give the address of a server that you started in this project, with its port, such as "
                "http://127.0.0.1:3000/. Other addresses cannot be opened."
            )
        outside = self._reach(parts.hostname, parts.port)
        self._inside[origin(outside)] = f"http://{parts.netloc}"
        if self._browser is None:
            program = find_browser()
            if program is None:
                raise BrowserError("Neither Microsoft Edge nor Chrome is installed on this computer.")
            browser = Browser(program, [outside], self._cancelled)
            browser.__enter__()
            self._browser = browser
        else:
            self._browser.allow(outside)
        path = parts.path or "/"
        self._browser.open(outside + path + (f"?{parts.query}" if parts.query else ""))

    def _reach(self, host: str, port: int) -> str:
        """Where the browser finds what listens on this port in the closed-off place."""
        if self._tunnel is None:
            sandbox = self._broker.sandbox(self._workspace)
            sandbox.prepare()
            # The relay only needs the home of the place, which a lasting place has like a temporary one.
            self._tunnel = Tunnel(partial(self._broker.relay, sandbox, self._workspace), self._stop)  # type: ignore[arg-type]
        end = time.monotonic() + _READY_S
        while time.monotonic() < end:
            if self._cancelled():
                raise OperationCancelled("Stopped.")
            if found := self._tunnel.address("127.0.0.1" if host == "localhost" else host, port):
                return found
            time.sleep(0.2)
        raise BrowserError("The connection into the closed-off place could not be made.")

    def _shown(self, text: str) -> str:
        """The same text with the addresses that the agent knows."""
        for outside, inside in self._inside.items():
            text = text.replace(outside, inside)
        return text

    def _page(self) -> str:
        if self._browser is None:
            raise BrowserError("No page is open.")
        page, problems = self._browser.look(), self._browser.problems()
        lines = [f'Page "{page.title}" at {page.address}', "", "Text of the page:", page.text or "(none)", ""]
        lines += ["What can be used:", *(page.elements or ["(nothing)"])]
        wrong = [*page.wrong, *problems]
        if wrong:
            lines += ["", "What is wrong:", *(f"- {w}" for w in wrong)]
        return self._shown("\n".join(lines))

    def close(self) -> None:
        """End the browser and the tunnel. Called when the work of the agent ends, however it ends."""
        with self._lock:
            if self._browser is not None:
                self._browser.close()
                self._browser = None
            self._stop.set()
            if self._tunnel is not None:
                self._tunnel.join(10)
                self._tunnel = None
