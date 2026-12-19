"""The proof report: one page to pass on, with every requirement, the test for it and the result.

It only shows what was recorded when the work was verified. It is one file without scripts, and loads nothing.
"""

import base64
from html import escape
from typing import Any

from aep.orchestration.report import MEANING

_LABEL = {
    "VERIFIED": "Passed",
    "PARTIALLY_VERIFIED": "Partly confirmed",
    "NOT_VERIFIED": "Not confirmed",
    "BLOCKED": "Blocked",
    "FAILED": "Failed",
    "passed": "Passed",
    "failed": "Failed",
    "dismissed": "Not counted",
    "not_run": "Not run",
    "new": "Not tried",
}
_STYLE = """
:root { color-scheme: light dark; --ink: #16202c; --quiet: #5a6776; --line: #d9e0e7; --page: #fff; --soft: #f4f6f8;
  --good: #14713d; --bad: #b3261e; --open: #8a5a00; }
@media (prefers-color-scheme: dark) { :root { --ink: #e7ecf1; --quiet: #9eabb8; --line: #2d3843; --page: #11171d;
  --soft: #1a222a; --good: #62c98d; --bad: #ff8f86; --open: #e5b457; } }
* { box-sizing: border-box; }
body { margin: 0 auto; max-width: 60rem; padding: 2.5rem 1.25rem; background: var(--page); color: var(--ink);
  font: 1rem/1.55 "Segoe UI", system-ui, sans-serif; overflow-wrap: anywhere; }
h1 { font-size: 1.75rem; line-height: 1.2; margin: 0 0 .5rem; } h2 { font-size: 1.2rem; margin: 2.25rem 0 .5rem; }
h3 { font-size: 1rem; margin: 1.5rem 0 .25rem; } p { margin: .25rem 0; } .quiet { color: var(--quiet); }
blockquote { margin: .5rem 0; padding: .75rem 1rem; background: var(--soft); border-radius: 6px;
  white-space: pre-wrap; }
table { width: 100%; border-collapse: collapse; margin: .5rem 0; }
th, td { text-align: left; vertical-align: top; padding: .5rem .75rem .5rem 0; border-bottom: 1px solid var(--line); }
th { font-weight: 600; color: var(--quiet); font-size: .875rem; } td.result { white-space: nowrap; width: 9rem; }
pre { margin: .25rem 0 .75rem; padding: .5rem .75rem; background: var(--soft); border-radius: 6px; overflow-x: auto;
  font: .8rem/1.4 Consolas, monospace; white-space: pre-wrap; max-height: 16rem; }
code { font-family: Consolas, monospace; font-size: .9em; } img { max-width: 100%; border: 1px solid var(--line); }
.good { color: var(--good); } .bad { color: var(--bad); } .open { color: var(--open); } strong { font-weight: 600; }
.wide { overflow-x: auto; } @media print { body { padding: 0; } tr { break-inside: avoid; } }
"""


def _result(status: str) -> str:
    kind = {"VERIFIED": "good", "passed": "good", "FAILED": "bad", "failed": "bad"}.get(status, "open")
    sign = {"good": "&#10003;", "bad": "&#10007;", "open": "&#9675;"}[kind]
    return f'<strong class="{kind}">{sign} {escape(_LABEL.get(status, status))}</strong>'


def _table(header: list[str], rows: list[list[str]]) -> str:
    """Cells are HTML already."""
    head = "".join(f'<th scope="col">{escape(h)}</th>' for h in header)
    last = len(header) - 1
    body = "".join(
        "<tr>" + "".join(f"<td{' class=result' if n == last else ''}>{c}</td>" for n, c in enumerate(row)) + "</tr>"
        for row in rows
    )
    return f'<div class="wide"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _evidence(c: dict[str, Any]) -> str:
    """The calls that the verify agent named for its judgement, with the recorded output. Its judgement is shown as
    it made it, also when it named none: the page then says so."""
    said = f'<p class="quiet">{escape(c["evidence"] or "Nothing was said about it.")}</p>'
    cited = c.get("cited") or []
    if not cited:
        return said + '<p><strong class="open">No evidence</strong></p>'
    shown = "".join(
        f"<p><code>{escape(str(call['input']))}</code></p>"
        f"<pre>{escape(str(call['output']).strip() or '(no output)')}</pre>"
        + "".join(
            f'<p><strong class="open">The tool reported a problem in this call:</strong> {escape(p)}</p>'
            for p in call.get("problems") or []
        )
        for call in cited
    )
    return said + shown


def _unnamed(data: dict[str, Any]) -> str:
    """What tools reported to the verify agent in calls that it did not give as evidence. Shown, never judged."""
    found = data.get("tool_problems") or []
    if not found:
        return ""
    items = "".join(f"<li><code>{escape(p['input'])}</code>: {escape(p['problem'])}</li>" for p in found)
    return (
        "<h2>Problems that tools reported and no judgement names</h2>"
        '<p class="quiet">A tool said this to the verify agent during its check, in a call that it did not give as '
        "evidence. The judgements above are the verify agent's.</p>"
        f"<ul>{items}</ul>"
    )


def _criteria(criteria: list[dict[str, Any]]) -> str:
    rows = [[escape(f"{c['number']}. {c['statement']}"), _evidence(c), _result(c["status"])] for c in criteria]
    return _table(["What has to be true", "Evidence", "Result"], rows)


def render_proof(data: dict[str, Any], picture: bytes | None = None) -> str:
    criteria = data["criteria"]
    confirmed = sum(c["status"] == "VERIFIED" for c in criteria)
    tests = data["tests"]
    parts = [
        f"<h1>{escape(data['title'])}</h1>",
        f"<p>{_result(data['verdict'])}. {escape(MEANING[data['verdict']])}</p>",
        f'<p class="quiet">{confirmed} of {len(criteria)} criteria confirmed'
        + (f", {tests['passed']} of {tests['total']} tests passed" if tests else ", no test run recorded")
        + f". Checked commit <code>{escape(str(data['verified_commit'] or 'unknown')[:12])}</code>"
        + (
            f", {escape(str(data['language']))}" if data.get("language") else ""
        )  # reports from before other languages lack it
        + ".</p>",
        f"<h2>What was asked for</h2><blockquote>{escape(data['request'])}</blockquote>",
        "<h2>Requirements and their tests</h2>",
    ]
    shown: set[int] = set()
    for r in data["requirements"]:
        mine = [c for c in criteria if r.get("number") is not None and c.get("requirement") == r["number"]]
        if r["kind"] == "functional" and mine:
            shown |= {c["number"] for c in mine}
            parts.append(f"<h3>{escape(r['title'])}</h3><p class=quiet>{escape(r['description'])}</p>{_criteria(mine)}")
    if rest := [c for c in criteria if c["number"] not in shown]:
        parts.append(_criteria(rest))
    parts.append(_unnamed(data))
    if said := data.get("said"):
        rows = [
            [escape(i["text"]), escape(i["outcome"] or ""), _result("passed" if i["done"] else "failed")] for i in said
        ]
        parts.append("<h2>Said during the work</h2>" + _table(["Wish", "What was done", "Result"], rows))
    if trial := data.get("trial"):
        where = "in a browser" if trial.get("kind") == "web" else f"<code>{escape(trial['program'])}</code>"
        rows = [[escape(s["demand"]), escape(s["reason"] or ""), _result(s["status"])] for s in trial["scenarios"]]
        parts.append(f"<h2>Used like a person would use it</h2><p>Tried {where}: {escape(data['trial_summary'])}.</p>")
        if rows:
            parts.append(_table(["Tried", "Remark", "Result"], rows))
    if picture:
        source = f"data:image/jpeg;base64,{base64.b64encode(picture).decode()}"
        parts.append(f'<h3>The page after the check</h3><img alt="Screenshot of the finished page" src="{source}">')
    checks = [
        [escape(c["name"]), escape((c["detail"] or "").splitlines()[0] if c["detail"] else ""), _result(c["status"])]
        for c in data["checks"]
    ]
    parts.append("<h2>Other checks</h2>" + _table(["Check", "Detail", "Result"], checks))
    unfinished = [t for t in data["tasks"] if t["state"] != "COMPLETED"]
    findings = [f for f in data["findings"] if f["status"] == "open" and f["severity"] in ("high", "critical")]
    if unfinished or findings:
        items = [f"Task {t['number']} was not finished: {t['title']}" for t in unfinished]
        items += [f"{f['path']}: {f['message']}" for f in findings]
        parts.append("<h2>Open points</h2><ul>" + "".join(f"<li>{escape(i)}</li>" for i in items) + "</ul>")
    parts.append(
        "<h2>How to read this</h2><p>Every result is the judgement of the verify agent, a language model that built "
        "and used the software at the commit above. Under each one are the commands that it named, with the output "
        "that Sonio recorded when they ran. Sonio itself judges nothing: where it says no evidence, the verify agent "
        "named no command for its judgement. Requirements about quality, such as speed, were not measured.</p>"
        "<p class=quiet>Made by Sonio.</p>"
    )
    title = escape(f"Proof report: {data['title']}")
    policy = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
    return (
        f'<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><title>{title}</title>'
        f'<meta http-equiv="Content-Security-Policy" content="{policy}">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1"><style>{_STYLE}</style></head>'
        f"<body>{''.join(parts)}</body></html>\n"
    )
