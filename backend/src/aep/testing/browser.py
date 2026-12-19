"""A real browser that agents use to look at what they built: Microsoft Edge or Chrome, as installed on this computer.

It runs without a window, with a profile of its own that is deleted afterwards, so it knows nothing of the developer. It
may only load from the addresses of the project that is being tried out; everything else is refused.
"""

import base64
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psutil
from websockets.exceptions import WebSocketException
from websockets.sync.client import ClientConnection, connect

from aep.domain.errors import AepError, OperationCancelled

_PLACES = ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe")
_START_S = 30
_ANSWER_S = 20
_WIDTH, _HEIGHT = 1280, 800
_HARMLESS = ("favicon.ico",)  # browsers ask for it by themselves


class BrowserError(AepError):
    code = "browser_error"


def find_browser() -> Path | None:
    for root in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        for place in _PLACES:
            if (base := os.environ.get(root)) and (found := Path(base) / place).is_file():
                return found
    return None


def origin(address: str) -> str:
    parts = urlsplit(address)
    return f"{parts.scheme}://{parts.netloc}".lower()


# What a person can use on the page, numbered, and what looks wrong. The numbers stay on the elements for `click`.
_LOOK = r"""
(() => {
  const shown = e => {
    const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none" && +s.opacity > 0.05;
  };
  const short = (t, n) => (t || "").replace(/\s+/g, " ").trim().slice(0, n);
  const label = e => short(e.getAttribute("aria-label") || (e.labels && e.labels[0] && e.labels[0].innerText)
    || e.innerText || e.placeholder || e.title || e.name || e.id || e.alt, 80);
  const usable = "a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=checkbox],"
    + "[role=tab],[role=menuitem],[onclick],[contenteditable=true]";
  document.querySelectorAll("[data-sonio]").forEach(e => e.removeAttribute("data-sonio"));
  const elements = [], wrong = [];
  for (const e of document.querySelectorAll(usable)) {
    if (!shown(e) || elements.length >= 80) continue;
    const n = elements.length + 1;
    e.setAttribute("data-sonio", n);
    const tag = e.tagName.toLowerCase();
    let what = tag === "a" ? "link" : tag === "input" ? `input ${e.type}` : tag;
    if (e.type === "checkbox" || e.type === "radio") what += e.checked ? " (on)" : " (off)";
    else if (tag === "select") {
      const chosen = e.selectedOptions[0];
      what += ` (chosen now: "${chosen ? short(chosen.text, 30) : ""}") of `
        + [...e.options].slice(0, 15).map(o => `"${short(o.text, 30)}"`).join(", ");
    }
    else if ("value" in e && tag !== "button" && e.value) what += ` with "${short(e.value, 60)}"`;
    if (e.disabled) what += " (disabled)";
    elements.push(`[${n}] ${what}: ${label(e) || "(no name)"}`);
    if (!label(e)) wrong.push(`The ${what} number ${n} has no name that a user or a screen reader can see`);
  }
  for (const i of document.images)
    if (i.complete && !i.naturalWidth && shown(i))
      wrong.push(`The picture ${short(i.getAttribute("src"), 80)} does not load`);
  const width = document.documentElement.clientWidth;
  if (document.documentElement.scrollWidth > width + 8) {
    const wide = [...document.querySelectorAll("body *")]
      .find(e => shown(e) && e.getBoundingClientRect().right > width + 8);
    wrong.push(`The page is wider than the window${wide ? `, because of <${wide.tagName.toLowerCase()}>` : ""}`);
  }
  const text = document.body ? document.body.innerText.replace(/\n{2,}/g, "\n").trim() : "";
  if (!text && !elements.length && !document.querySelector("canvas,svg,img,video")) wrong.push("The page is empty");
  return {title: document.title, address: location.href, text: text.slice(0, 5000), elements, wrong,
          html: !document.contentType || document.contentType.includes("html")};
})()
"""

# Fields of frameworks notice a change only through the setter of the browser and these events.
_FILL = r"""
((n, value) => {
  const e = document.querySelector(`[data-sonio="${n}"]`);
  if (!e) return "missing";
  if (e.tagName === "SELECT") {
    const o = [...e.options].find(o => o.text.trim() === value || o.value === value);
    if (!o) return "There is no such choice. Possible: "
      + [...e.options].map(o => o.text.trim()).slice(0, 20).join(", ");
    e.value = o.value;
  } else if (e.isContentEditable) { e.focus(); e.innerText = value; }
  else {
    const of = e.tagName === "TEXTAREA" ? HTMLTextAreaElement : HTMLInputElement;
    if (!(e instanceof of)) return "This is not a field.";
    e.focus();
    Object.getOwnPropertyDescriptor(of.prototype, "value").set.call(e, value);
  }
  for (const t of ["input", "change"]) e.dispatchEvent(new Event(t, {bubbles: true}));
  return "";
})
"""

# What a field or a list of choices holds now.
_HOLDS = r"""
(n => {
  const e = document.querySelector(`[data-sonio="${n}"]`);
  if (!e) return null;
  if (e.tagName === "SELECT") {
    const o = e.selectedOptions[0];
    return {list: true, text: o ? o.text : "", value: o ? o.value : ""};
  }
  const text = e.isContentEditable ? e.innerText : e.value;
  return {list: false, text: text || "", value: text || ""};
})
"""

_FIND = r"""
(n => {
  const e = document.querySelector(`[data-sonio="${n}"]`);
  if (!e) return null;
  const link = e.closest("[target]");  // there is only one tab
  if (link) link.removeAttribute("target");
  e.scrollIntoView({block: "center", inline: "center"});
  const r = e.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
  const top = document.elementFromPoint(x, y);
  const free = !top || e.contains(top) || top.contains(e) || (e.labels && [...e.labels].some(l => l.contains(top)));
  return {x, y, over: free ? null : `<${top.tagName.toLowerCase()}>`};
})
"""


@dataclass
class Page:
    title: str
    address: str
    text: str
    elements: list[str]
    wrong: list[str]
    html: bool = True


@dataclass
class _Heard:
    problems: list[str] = field(default_factory=list)  # since they were last asked for
    asked: dict[str, str] = field(default_factory=dict)  # request -> address
    last: float = 0.0


class Browser:
    """One page. Use it as a context manager; everything it started and stored is gone afterwards."""

    def __init__(self, program: Path, allowed: Iterable[str], cancelled: Callable[[], bool] = lambda: False) -> None:
        self._program = program
        self._allowed = {origin(a) for a in allowed}
        self._cancelled = cancelled
        self._folder = Path(tempfile.mkdtemp(prefix="sonio-browser-"))
        self._process: subprocess.Popen[bytes] | None = None
        self._connection = ExitStack()
        self._socket: ClientConnection | None = None
        self._session: str | None = None
        self._number = 0
        self._answers: dict[int, dict[str, Any]] = {}
        self._arrived = threading.Condition()
        self._closed = False
        self._heard = _Heard()

    def __enter__(self) -> "Browser":
        try:
            self._start()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _start(self) -> None:
        options = [
            "--headless=new",
            "--remote-debugging-port=0",  # any free one. Pages cannot use it: their origin is refused
            f"--user-data-dir={self._folder}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-sync",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-features=Translate,msEdgeSidebarV2,msImplicitSignin",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1, EXCLUDE ::1",
            "--mute-audio",
            f"--window-size={_WIDTH},{_HEIGHT}",
            "about:blank",
        ]
        self._process = subprocess.Popen(
            [str(self._program), *options],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        place = self._folder / "DevToolsActivePort"
        end = time.monotonic() + _START_S
        while not (place.is_file() and len(lines := place.read_text("utf-8").split()) == 2):
            self._check()
            if self._process.poll() is not None or time.monotonic() > end:
                raise BrowserError(f"{self._program.stem} could not be started for the check of the pages.")
            time.sleep(0.1)
        address = f"ws://127.0.0.1:{lines[0]}{lines[1]}"
        try:
            wanted = connect(address, max_size=50_000_000, open_timeout=_START_S, proxy=None)
            self._socket = self._connection.enter_context(wanted)
        except (OSError, WebSocketException, TimeoutError) as exc:
            raise BrowserError("The connection to the browser failed.") from exc
        threading.Thread(target=self._listen, args=(self._socket,), name="browser", daemon=True).start()
        self._ask("Browser.setDownloadBehavior", behavior="deny")
        target = self._ask("Target.createTarget", url="about:blank")["targetId"]
        self._session = self._ask("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        for domain in ("Page", "Runtime", "Network", "Log"):
            self._ask(f"{domain}.enable")
        self._ask("Network.setBypassServiceWorker", bypass=True)
        self._ask("Page.addScriptToEvaluateOnNewDocument", source="window.open = a => { location.href = a; };")
        self._ask("Fetch.enable", patterns=[{"urlPattern": "*"}])
        size = {"width": _WIDTH, "height": _HEIGHT, "deviceScaleFactor": 1, "mobile": False}
        self._ask("Emulation.setDeviceMetricsOverride", **size)

    # Talking to it

    def _check(self) -> None:
        if self._cancelled():
            raise OperationCancelled("Stopped.")

    def _send(self, method: str, params: dict[str, Any]) -> int:
        socket = self._socket
        if socket is None:
            raise BrowserError("The browser is not running.")
        with self._arrived:
            self._number += 1
            number = self._number
        message: dict[str, Any] = {"id": number, "method": method, "params": params}
        if self._session:
            message["sessionId"] = self._session
        try:
            socket.send(json.dumps(message))
        except (OSError, WebSocketException) as exc:
            raise BrowserError("The browser has ended.") from exc
        return number

    def _ask(self, method: str, **params: Any) -> dict[str, Any]:
        number = self._send(method, params)
        end = time.monotonic() + _ANSWER_S
        with self._arrived:
            while number not in self._answers:
                self._check()
                if self._closed:
                    raise BrowserError("The browser has ended.")
                if time.monotonic() > end:
                    raise BrowserError("The page does not react. Its code may run in an endless loop.")
                self._arrived.wait(0.2)
            answer = self._answers.pop(number)
        if "error" in answer:
            raise BrowserError(f"The browser refused this: {answer['error'].get('message', '')}"[:300])
        result: dict[str, Any] = answer.get("result", {})
        return result

    def _listen(self, socket: ClientConnection) -> None:
        try:
            for raw in socket:
                message = json.loads(raw)
                if "id" in message:
                    with self._arrived:
                        self._answers[message["id"]] = message
                        self._arrived.notify_all()
                else:
                    self._notice(message.get("method", ""), message.get("params", {}))
        except (OSError, WebSocketException, BrowserError):
            pass
        finally:
            with self._arrived:
                self._closed = True
                self._arrived.notify_all()

    def _notice(self, event: str, params: dict[str, Any]) -> None:
        heard = self._heard
        if event == "Fetch.requestPaused":
            address = params["request"]["url"]
            if address.startswith(("data:", "blob:", "about:")) or origin(address) in self._allowed:
                self._send("Fetch.continueRequest", {"requestId": params["requestId"]})
            else:
                heard.problems.append(f"The page wants to load {address[:200]}, which is not part of the project")
                self._send("Fetch.failRequest", {"requestId": params["requestId"], "errorReason": "AccessDenied"})
        elif event == "Network.requestWillBeSent":
            heard.asked[params["requestId"]] = params["request"]["url"]
            heard.last = time.monotonic()
        elif event == "Network.responseReceived":
            response = params["response"]
            if response["status"] >= 400 and not response["url"].endswith(_HARMLESS):
                heard.problems.append(f"{response['url'][:200]} answers with the error {response['status']}")
        elif event in ("Network.loadingFinished", "Network.loadingFailed"):
            address = heard.asked.pop(params["requestId"], "")
            heard.last = time.monotonic()
            stopped = (
                params.get("canceled") or params.get("blockedReason") or "AccessDenied" in params.get("errorText", "")
            )
            if event.endswith("Failed") and not stopped and origin(address) in self._allowed:
                heard.problems.append(f"{address[:200]} could not be loaded ({params.get('errorText')})")
        elif event == "Runtime.exceptionThrown":
            details = params["exceptionDetails"]
            text = (details.get("exception") or {}).get("description") or details.get("text", "")
            heard.problems.append(f"Error in the code of the page: {text[:600]}")
        elif event == "Runtime.consoleAPICalled" and params["type"] == "error":
            said = " ".join(str(a.get("value", a.get("description", ""))) for a in params["args"])
            heard.problems.append(f"The page reports an error: {said[:600]}")
        elif event == "Page.javascriptDialogOpening":  # it would block everything else
            self._send("Page.handleJavaScriptDialog", {"accept": True})
            heard.problems.append(f"(A message window said: {params['message'][:300]}. It was confirmed.)")

    def _run(self, code: str) -> Any:
        answer = self._ask("Runtime.evaluate", expression=code, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in answer:
            raise BrowserError("The page could not be read.")
        return answer["result"].get("value")

    def _settle(self, longest: float = 10) -> None:
        """Wait until the page has loaded and nothing more arrives."""
        time.sleep(0.3)
        end = time.monotonic() + longest
        while time.monotonic() < end:
            self._check()
            quiet = not self._heard.asked or time.monotonic() - self._heard.last > 2
            if quiet and self._run("document.readyState") == "complete":
                break
            time.sleep(0.1)
        time.sleep(0.2)

    # What agents do with it

    def open(self, address: str) -> None:
        if origin(address) not in self._allowed:
            raise BrowserError("Only pages of this project can be opened.")
        self._heard.asked.clear()
        failed = self._ask("Page.navigate", url=address).get("errorText")
        if failed:
            raise BrowserError(f"{address} could not be opened: {failed}")
        self._settle()

    def allow(self, address: str) -> None:
        """One more server of the project that pages may load from."""
        self._allowed.add(origin(address))

    def look(self) -> Page:
        return Page(**self._run(_LOOK))

    def click(self, number: int) -> None:
        place = self._run(f"{_FIND}({number})")
        if place is None:
            raise BrowserError(f"There is no element with the number {number}. Look at the page again.")
        if place["over"]:
            raise BrowserError(f"Element {number} cannot be clicked, because {place['over']} lies on top of it.")
        where = {"x": place["x"], "y": place["y"], "button": "left", "clickCount": 1}
        self._ask("Input.dispatchMouseEvent", type="mouseMoved", x=place["x"], y=place["y"])
        self._ask("Input.dispatchMouseEvent", type="mousePressed", **where)
        self._ask("Input.dispatchMouseEvent", type="mouseReleased", **where)
        self._settle()

    def fill(self, number: int, text: str) -> str:
        """Type into a field or choose from a list. Returns what the page did with it, if that is not what was given."""
        problem = self._run(f"{_FILL}({number}, {json.dumps(text)})")
        if problem == "missing":
            raise BrowserError(f"There is no element with the number {number}. Look at the page again.")
        if problem:
            raise BrowserError(problem)
        self._settle(3)
        now = self._run(f"{_HOLDS}({number})")
        if now is None or text.strip() in (now["text"].strip(), now["value"]):
            return ""
        if not now["list"]:
            return f'After "{text}" was typed, the page changed the field: it now holds "{now["text"].strip()[:200]}".'
        return (
            f'"{text}" was chosen as a person chooses it, and the page then put the list back to '
            f'"{now["text"].strip()}". The page did that itself: for its user this choice does nothing.'
        )

    def press(self, key: str) -> None:
        codes = {"Enter": (13, "\r"), "Escape": (27, ""), "Tab": (9, ""), "Space": (32, " ")}
        codes |= {"ArrowLeft": (37, ""), "ArrowUp": (38, ""), "ArrowRight": (39, ""), "ArrowDown": (40, "")}
        if key not in codes:
            raise BrowserError(f"Possible keys: {', '.join(codes)}.")
        code, text = codes[key]
        name = " " if key == "Space" else key
        values: dict[str, Any] = {"key": name, "code": key, "windowsVirtualKeyCode": code}
        down = "keyDown" if text else "rawKeyDown"
        self._ask("Input.dispatchKeyEvent", type=down, **values, **({"text": text} if text else {}))
        self._ask("Input.dispatchKeyEvent", type="keyUp", **values)
        self._settle()

    def problems(self) -> list[str]:
        """What went wrong since the last call, without repetitions."""
        found, self._heard.problems = self._heard.problems, []
        return list(dict.fromkeys(found))

    def picture(self) -> bytes:
        return base64.b64decode(self._ask("Page.captureScreenshot", format="jpeg", quality=70)["data"])

    def close(self) -> None:
        if self._socket:
            try:
                self._session = None
                self._send("Browser.close", {})
                if self._process:
                    self._process.wait(5)
            except (BrowserError, subprocess.TimeoutExpired):
                pass
            self._connection.close()
            self._socket = None
        if self._process and self._process.poll() is None:
            try:
                family = psutil.Process(self._process.pid)
                for process in [*family.children(recursive=True), family]:
                    process.kill()
            except psutil.Error:
                pass
            self._process.wait(10)
        for _ in range(20):  # its last processes may still hold a file
            shutil.rmtree(self._folder, ignore_errors=True)
            if not self._folder.exists():
                break
            time.sleep(0.2)
