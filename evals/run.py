"""Run evaluation tasks through a running Sonio, one after the other.

    python evals/run.py <label> [--budget DOLLARS] [--minutes N] [task ...]

A task is a folder under evals/tasks with the files of a small project (project/), what is asked for (task.json) and a
check that no agent ever sees (check.py). For each task a new project is made in Sonio from a copy of those files, the
request is given to it, and when the work has ended the tests of the project and the hidden check are run on the
result. A task passes only if the work ended verified and both of them pass.

One line of JSON is printed for each task and added to evals/results/<label>.jsonl.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

API = os.environ.get("SONIO_API", "http://127.0.0.1:8400/api")
HERE = Path(__file__).resolve().parent
ENDED = ("COMPLETED", "FAILED", "CANCELLED", "PAUSED", "AWAITING_APPROVAL")


def call(method: str, path: str, body: object = None) -> Any:
    headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:3400"}
    data = json.dumps(body).encode() if body is not None else (b"" if method != "GET" else None)
    request = urllib.request.Request(f"{API}{path}", data=data, method=method, headers=headers)
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.loads(response.read() or b"{}")


def local_only(allowed: bool) -> None:
    """Stop unless every agent would work on a model of this computer. A cloud model costs money with every task."""
    listed = call("GET", "/models")
    far = {m["id"]: f"{m['model_ref']} ({m['cloud']})" for m in listed["models"] if m["cloud"]}
    used = sorted({far[a["model_id"]] for a in listed["assignments"] if a["model_id"] in far})
    if used and not allowed:
        sys.exit(f"Not started: agents are set to {', '.join(used)}. Say --cloud if that is really meant.")


def copy_of(task: Path) -> Path:
    """The files of a task as a Git repository of their own, which is what Sonio takes a project from."""
    folder = Path(tempfile.mkdtemp(prefix="sonio-eval-")) / task.name
    shutil.copytree(task / "project", folder)
    for command in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "The project as it was"]):
        identity = ["-c", "user.name=Sonio evals", "-c", "user.email=evals@localhost"]
        subprocess.run(["git", *identity, *command], cwd=folder, check=True, capture_output=True)
    return folder


def run(task: Path, label: str, budget: float, minutes: float) -> dict:
    asked = json.loads((task / "task.json").read_text("utf-8"))
    source = copy_of(task)
    body = {"name": f"Eval {task.name} {label}", "sources": [{"location": str(source), "folder": ""}]}
    project = call("POST", "/projects", body)
    settings = {"budget_minutes": minutes, **({"budget_usd": budget} if budget else {})}
    call("PATCH", f"/projects/{project['id']}/settings", settings)
    work = call("POST", f"/projects/{project['id']}/workflows", {"request": asked["request"]})
    started = time.monotonic()
    while True:
        time.sleep(5)
        state = call("GET", f"/workflows/{work['id']}")
        if state["status"] in ENDED:
            break
    passed, problem = None, state.get("error") or state["status"]
    if state["status"] == "COMPLETED":
        workspace = Path(call("GET", f"/projects/{project['id']}")["workspace"])
        env = {**os.environ, "PYTHONPATH": str(workspace)}
        tests = [sys.executable if part == "python" else part for part in asked["tests"]]
        ran = subprocess.run(tests, cwd=workspace, capture_output=True, text=True, timeout=600, check=False)
        check = [sys.executable, str(task / "check.py")]
        checked = subprocess.run(
            check, cwd=workspace, capture_output=True, text=True, env=env, timeout=600, check=False
        )
        passed = ran.returncode == 0 and checked.returncode == 0 and state.get("verdict") == "VERIFIED"
        problem = "" if passed else (checked.stderr or ran.stderr or str(state.get("verdict")))[-400:]
    spent = state["spent"]
    shutil.rmtree(source.parent, ignore_errors=True)
    return {
        "task": task.name,
        "label": label,
        "status": state["status"],
        "verdict": state.get("verdict"),
        "passed": passed,
        "seconds": round(time.monotonic() - started),
        "cost_usd": spent["usd"],
        "input_tokens": spent.get("input_tokens"),
        "cached_tokens": spent.get("cached_tokens"),
        "cache_write_tokens": spent.get("cache_write_tokens"),
        "output_tokens": spent.get("output_tokens"),
        "agents": [(r["role"], r["model_ref"], r["inference_calls"]) for r in state["agent_runs"]],
        "tasks_handed_out": len(state.get("tasks", [])),
        "problem": problem,
        "workflow": work["id"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("label", help="what the results are filed under, such as the model that is the default now")
    parser.add_argument("tasks", nargs="*", help="names of folders under evals/tasks. Leave out for all")
    parser.add_argument("--budget", type=float, default=0, help="most dollars for each task. 0: no limit")
    parser.add_argument("--minutes", type=float, default=60, help="longest time for each task")
    parser.add_argument("--cloud", action="store_true", help="allow agents on a cloud model, which costs money")
    given = parser.parse_args()
    local_only(given.cloud)
    folders = sorted(p for p in (HERE / "tasks").iterdir() if (p / "task.json").is_file())
    chosen = [p for p in folders if not given.tasks or p.name in given.tasks]
    if unknown := set(given.tasks) - {p.name for p in folders}:
        parser.error(f"There is no task {', '.join(sorted(unknown))}. There are: {', '.join(p.name for p in folders)}")
    results = HERE / "results" / f"{given.label}.jsonl"
    results.parent.mkdir(exist_ok=True)
    for task in chosen:
        line = json.dumps(
            {"at": time.strftime("%Y-%m-%d %H:%M"), **run(task, given.label, given.budget, given.minutes)}
        )
        print(line, flush=True)
        with results.open("a", encoding="utf-8") as file:
            file.write(line + "\n")


if __name__ == "__main__":
    main()
