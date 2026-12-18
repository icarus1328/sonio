"""Have a running Sonio build an application from a requirement, and record what happened.

    python evals/build.py <requirement.md> <label> [--budget DOLLARS] [--minutes N]

The requirement is given to a new project as it is. Sonio builds a requirement with several user stories in stages,
one piece of work for each story, and its budget counts for one piece of work. So this script keeps the budget of the
project at what is left of the whole amount, and the build pauses when all of it is spent.

It ends when every stage is built and merged, or when the build waits for somebody. One line of JSON is printed for
each stage and added to evals/results/<label>.jsonl, and a last one for the whole build.
"""

import argparse
import json
import time
from pathlib import Path

from run import HERE, call, local_only

ACTIVE = ("QUEUED", "RUNNING")


def stage_line(number: int, title: str, work: dict, events: list[dict]) -> dict:
    spent = work["spent"]
    mine = [e for e in events if e.get("workflow_id") == work["id"]]
    started, finished = work.get("started_at"), work.get("finished_at")
    return {
        "stage": number,
        "title": title,
        "status": work["status"],
        "verdict": work.get("verdict"),
        "merged": bool(work.get("merged_commit")),
        "cost_usd": spent["usd"],
        "input_tokens": spent.get("input_tokens"),
        "cached_tokens": spent.get("cached_tokens"),
        "cache_write_tokens": spent.get("cache_write_tokens"),
        "output_tokens": spent.get("output_tokens"),
        "minutes": spent["minutes"],
        "agents": [(r["role"], r["purpose"][:40], r["inference_calls"]) for r in work["agent_runs"]],
        "tasks": [(t["number"], t["role"], t["title"][:50], t["state"]) for t in work.get("tasks", [])],
        "merges": sum(e["type"] == "task.merged" for e in mine),
        "clashes": [e["message"] for e in mine if e["type"] == "task.clash"],
        "repair_rounds": sum(e["type"] == "verification.fixing" for e in mine),
        "criteria": [(c["number"], c["status"]) for c in work.get("criteria", [])],
        "error": work.get("error"),
        "started": started,
        "finished": finished,
        "workflow": work["id"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("requirement", type=Path)
    parser.add_argument("label")
    parser.add_argument("--budget", type=float, default=0, help="most dollars for the whole build. 0: no limit")
    parser.add_argument("--cloud", action="store_true", help="allow agents on a cloud model, which costs money")
    parser.add_argument("--minutes", type=float, default=0, help="longest time for one stage. 0: no limit")
    parser.add_argument("--project", help="the id of a project of an earlier call, to go on watching its build")
    given = parser.parse_args()
    local_only(given.cloud)
    if given.project:
        project = call("GET", f"/projects/{given.project}")
    else:
        project = call("POST", "/projects", {"name": f"Eval {given.requirement.stem} {given.label}"})
        call(
            "PATCH",
            f"/projects/{project['id']}/settings",
            {"budget_usd": given.budget, "budget_minutes": given.minutes},
        )
        call("POST", f"/projects/{project['id']}/workflows", {"request": given.requirement.read_text("utf-8")})
    started, why = time.monotonic(), ""
    seen: dict[int, dict] = {}  # the activity log gives its newest entries only, so they are collected as they come
    recent = f"/events?project_id={project['id']}&limit=500"
    while True:
        time.sleep(5)
        seen |= {e["id"]: e for e in call("GET", recent)}
        detail = call("GET", f"/projects/{project['id']}")
        works = {w["id"]: call("GET", f"/workflows/{w['id']}") for w in detail["workflows"]}
        total = sum(w["spent"]["usd"] for w in works.values())
        active = [w for w in works.values() if w["status"] in ACTIVE]
        if active and not given.budget:
            continue
        if active:
            others = total - active[0]["spent"]["usd"]
            left = round(max(given.budget - others, 0.01), 2)
            if detail["settings"].get("budget_usd") != left:
                call("PATCH", f"/projects/{project['id']}/settings", {"budget_usd": left})
            continue
        stages = detail.get("stages") or []
        if stages and all(s["merged"] for s in stages):
            why = "Every stage is built and merged."
            break
        waiting = [w for w in works.values() if w["status"] in ("PAUSED", "FAILED", "CANCELLED", "AWAITING_APPROVAL")]
        unmerged = [w for w in works.values() if w["status"] == "COMPLETED" and not w.get("merged_commit")]
        if waiting or unmerged or not stages:
            time.sleep(10)  # a stage that was just merged starts the next one a moment later
            again = call("GET", f"/projects/{project['id']}")
            if not any(w["status"] in ACTIVE for w in again["workflows"]):
                first = (waiting or unmerged or list(works.values()))[0]
                why = first.get("error") or f"The work ended as {first['status']} and {first.get('verdict')}."
                break
    seen |= {e["id"]: e for e in call("GET", recent)}
    events = [seen[number] for number in sorted(seen)]
    detail = call("GET", f"/projects/{project['id']}")
    works = {w["id"]: call("GET", f"/workflows/{w['id']}") for w in detail["workflows"]}
    titles = {s["workflow_id"]: (s["number"], s["title"]) for s in detail.get("stages") or []}
    lines = [stage_line(*titles.get(w["id"], (0, "The whole request")), w, events) for w in works.values()]
    lines.sort(key=lambda line: line["stage"])
    lines.append(
        {
            "build": given.requirement.stem,
            "label": given.label,
            "ended": why,
            "stages_merged": sum(bool(s["merged"]) for s in detail.get("stages") or []),
            "stages": len(detail.get("stages") or []),
            "cost_usd": round(sum(line["cost_usd"] for line in lines), 4),
            "seconds": round(time.monotonic() - started),
            "project": project["id"],
            "workspace": detail["workspace"],
        }
    )
    results = HERE / "results" / f"{given.label}.jsonl"
    results.parent.mkdir(exist_ok=True)
    for line in lines:
        text = json.dumps({"at": time.strftime("%Y-%m-%d %H:%M"), **line})
        print(text, flush=True)
        with results.open("a", encoding="utf-8") as file:
            file.write(text + "\n")


if __name__ == "__main__":
    main()
