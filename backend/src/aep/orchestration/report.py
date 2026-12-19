"""The delivery report, rendered only from recorded facts."""

from typing import Any

MEANING = {
    "VERIFIED": "Every acceptance criterion was confirmed by an executed test.",
    "PARTIALLY_VERIFIED": "Some of this work was confirmed. Read the open points before using it.",
    "NOT_VERIFIED": "No acceptance criterion could be confirmed by an executed test.",
    "BLOCKED": "The work could not be finished.",
    "FAILED": "At least one acceptance criterion or the build failed.",
}


def _cell(text: object) -> str:
    return str(text if text is not None else "").replace("|", "\\|").replace("\n", " ")


def _table(header: list[str], rows: list[list[object]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return lines + ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]


def render_report(data: dict[str, Any]) -> str:
    lines = [f"# Delivery report: {data['title']}", "", f"**{data['verdict']}.** {MEANING[data['verdict']]}", ""]
    lines += ["## Request", "", *(f"> {line}" for line in data["request"].splitlines()), ""]

    open_points = [
        f"Task {t['number']} ({t['title']}) is {t['state']}." for t in data["tasks"] if t["state"] != "COMPLETED"
    ]
    open_points += [
        f"Criterion {c['number']} is {c['status']}: {c['evidence']}"
        for c in data["criteria"]
        if c["status"] != "VERIFIED"
    ]
    open_points += [
        f"Open {f['severity']} finding in {f['path']}: {f['message']}"
        for f in data["findings"]
        if f["status"] == "open" and f["severity"] in ("high", "critical")
    ]
    if open_points:
        lines += ["## Open points", "", *(f"- {p}" for p in open_points), ""]

    lines += ["## Acceptance criteria", ""]
    lines += _table(
        ["#", "Criterion", "Status", "What the verify agent says"],
        [[c["number"], c["statement"], c["status"], c["evidence"]] for c in data["criteria"]],
    )
    lines += ["", "### Evidence", "", "The calls that the verify agent named, with the output that was recorded.", ""]
    for c in data["criteria"]:
        cited = c.get("cited") or []
        lines.append(f"**AC {c['number']}** ({c['status']}): {'' if cited else 'no evidence'}")
        for call in cited:
            output = str(call["output"]).strip().replace("```", "~~~") or "(no output)"
            lines += ["", f"`{_cell(call['input'])}` ({call['tool']})", "", "```", output, "```"]
            lines += [f"- **The tool reported a problem in this call:** {p}" for p in call.get("problems") or []]
        lines.append("")
    if unnamed := data.get("tool_problems"):
        lines += [
            "### Problems that tools reported and no judgement names",
            "",
            "A tool said this to the verify agent during its check, in a call that it did not give as evidence. "
            "Sonio only shows it; the judgements above are the verify agent's.",
            "",
            *(f"- `{_cell(p['input'])}` ({p['tool']}): {p['problem']}" for p in unnamed),
            "",
        ]
    lines += ["", "## Verification", "", f"Verified commit: `{data['verified_commit']}` on `{data['branch']}`", ""]
    lines += [f"- {c['name']}: {c['status']}. {c['detail'].splitlines()[0]}" for c in data["checks"] if c["detail"]]
    if tests := data["tests"]:
        lines.append(f"- Test counts: {tests['passed']} passed, {tests['failed']} failed, {tests['skipped']} skipped")
    else:
        lines.append("- No test run was recorded.")
    lines.append(f"- Commands ran in isolation mode `{data['isolation']}`")
    lines += ["", "## Tasks", ""]
    lines += _table(
        ["#", "Task", "Role", "State", "Repairs"],
        [[t["number"], t["title"], t["role"], t["state"], t["repairs"]] for t in data["tasks"]],
    )
    for kind, title in (("assumption", "Assumptions made"), ("question", "Open questions")):
        items = [r["description"] for r in data["requirements"] if r["kind"] == kind]
        if items:
            lines += ["", f"## {title}", "", *(f"- {i}" for i in items)]
    if data.get("said"):
        lines += ["", "## What you said during the work", ""]
        told = [[i["text"], "yes" if i["done"] else "no", i["outcome"]] for i in data["said"]]
        lines += _table(["You said", "Done", "Result"], told)
    if data["decisions"]:
        lines += ["", "## Architecture decisions", ""]
        lines += [f"- **ADR {d['number']}: {d['title']}.** {d['decision']}" for d in data["decisions"]]
    if data["trial"]:
        lines += ["", "## Trial run", "", f"`{data['trial']['program']}`: {data['trial_summary']}.", ""]
        lines += _table(
            ["Tried", "Result", "Remark"],
            [[s["demand"], s["status"], s["reason"] or ""] for s in data["trial"]["scenarios"]],
        )
    if data["findings"]:
        lines += ["", "## Review findings", ""]
        lines += _table(
            ["Severity", "Source", "File", "Finding", "Status", "Reason"],
            [
                [f["severity"], f["source"], f["path"], f["message"], f["status"], f["resolution"] or ""]
                for f in data["findings"]
            ],
        )
    lines += ["", "## Changed files", ""]
    lines += [f"- `{f['path']}` ({f['change']}, +{f['added']} -{f['removed']})" for f in data["files"]]
    lines += ["", "## Limits of this verification", ""]
    lines.append("- Tests and reviews were produced by local models. Review the change before relying on it.")
    if data["main_engineer"]:
        lines.append(
            "- One agent wrote both the program and its acceptance tests, and no other agent reviewed the code. A "
            "misunderstanding can be in both. The trial run, if there was one, was planned by another agent from the "
            "request alone."
        )
    lines.append("- Non-functional requirements are recorded but were not measured.")
    return "\n".join(lines) + "\n"
