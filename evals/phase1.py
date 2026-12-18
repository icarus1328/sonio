"""Run the three acceptance tasks of Phase 1 through a running Sonio, one after the other.

    python evals/phase1.py <folder with the sample projects> <label> [budget in dollars for each task]

Each task is a small Git repository in the folder. The result of each run is printed as one line of JSON: whether the
work ended verified, whether the check of this file passes on the result, the time and what Sonio says it cost.
This is the beginning of the evaluation suite of the build brief, not the suite itself.
"""

import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

API = "http://127.0.0.1:8400/api"
TRACE = """Traceback (most recent call last):
  File "report.py", line 4, in <module>
    print(summary([Line('brush', 3, 4.5), Line('paint', 2, 10.0, 50)]))
  File "invoice.py", line 26, in summary
    rows = [f"{line.description.ljust(longest)}  {line_total(line):>8.2f}" for line in lines]
  File "invoice.py", line 15, in line_total
    return line.quantity * line.unit_price * (1 - line.discount_percent / 100)
TypeError: unsupported operand type(s) for /: 'NoneType' and 'int'"""
TASKS = {
    "failing-test": (
        "sample-failing-test",
        "The tests of this project fail. Find out why and fix the code so that all tests pass. Do not change the tests.",
        "import textstats as t\n"
        "assert t.words('Hello, world! Hello.') == ['hello', 'world', 'hello']\n"
        "assert t.most_common('b a c a b c d', 3) == [('a', 2), ('b', 2), ('c', 2)]\n",
    ),
    "feature": (
        "sample-feature",
        "Add a command `remove NAME AMOUNT` to this inventory. It takes that amount out of the stock. If there is less "
        "than that, it changes nothing, prints `error: only N NAME in stock` to stderr (N is what is there, 0 for an "
        "unknown name) and ends with exit code 2. An item whose amount reaches 0 is removed. Also let `list` end with "
        "a line `TOTAL: N`, the sum of all amounts, also when the stock is empty. Add tests for all of it.",
        "import io, contextlib, tempfile, os\n"
        "from inventory.cli import main\n"
        "f = os.path.join(tempfile.mkdtemp(), 's.json')\n"
        "def run(*a):\n"
        "    out, err = io.StringIO(), io.StringIO()\n"
        "    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):\n"
        "        code = main(['--file', f, *a])\n"
        "    return code, out.getvalue().strip(), err.getvalue().strip()\n"
        "assert run('add', 'nails', '5')[0] == 0 and run('add', 'glue', '2')[0] == 0\n"
        "assert run('remove', 'nails', '3')[0] == 0\n"
        "assert run('list')[1].splitlines() == ['glue: 2', 'nails: 2', 'TOTAL: 4'], run('list')\n"
        "code, out, err = run('remove', 'nails', '9')\n"
        "assert code == 2 and err == 'error: only 2 nails in stock', (code, err)\n"
        "assert run('remove', 'screws', '1')[2] == 'error: only 0 screws in stock'\n"
        "assert run('remove', 'nails', '2')[0] == 0 and 'nails' not in run('list')[1]\n"
        "assert run('remove', 'glue', '2')[0] == 0 and run('list')[1].splitlines()[-1] == 'TOTAL: 0'\n",
    ),
    "stack-trace": (
        "sample-trace",
        f"Our users report this crash. Fix its cause, and add a test that would have caught it.\n\n{TRACE}",
        "from invoice import Line, invoice_total, summary\n"
        "text = summary([Line('brush', 3, 4.5), Line('paint', 2, 10.0, 50)])\n"
        "assert '13.50' in text and '10.00' in text and '23.50' in text, text\n"
        "assert invoice_total([Line('paint', 2, 10.0, 50)]) == 10.0\n",
    ),
}


def call(method: str, path: str, body: object = None) -> dict:
    headers = {"Content-Type": "application/json", "Origin": "http://127.0.0.1:3400"}
    data = json.dumps(body).encode() if body is not None else (b"" if method != "GET" else None)
    request = urllib.request.Request(f"{API}{path}", data=data, method=method, headers=headers)
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.loads(response.read() or b"{}")


def run(name: str, samples: Path, label: str, budget: float | None) -> dict:
    folder, request, check = TASKS[name]
    project = call("POST", "/projects", {"name": f"Eval {name} {label}", "sources": [{"location": str(samples / folder), "folder": ""}]})
    settings: dict[str, float] = {"budget_minutes": 60}
    if budget:
        settings["budget_usd"] = budget
    call("PATCH", f"/projects/{project['id']}/settings", settings)
    work = call("POST", f"/projects/{project['id']}/workflows", {"request": request})
    started = time.monotonic()
    while True:
        time.sleep(5)
        state = call("GET", f"/workflows/{work['id']}")
        if state["status"] in ("COMPLETED", "FAILED", "CANCELLED", "PAUSED", "AWAITING_APPROVAL"):
            break
    detail = call("GET", f"/projects/{project['id']}")
    passed = None
    if state["status"] == "COMPLETED":
        workspace = Path(detail["workspace"])
        tests = subprocess.run([sys.executable, "-m", "unittest", "discover", "tests"], cwd=workspace, capture_output=True, text=True)
        checked = subprocess.run([sys.executable, "-c", check], cwd=workspace, capture_output=True, text=True)
        passed = tests.returncode == 0 and checked.returncode == 0
        problem = (checked.stderr or tests.stderr)[-400:] if not passed else ""
    else:
        problem = state.get("error") or state["status"]
    agents = [(r["role"], r["inference_calls"]) for r in state["agent_runs"]]
    return {
        "task": name,
        "label": label,
        "status": state["status"],
        "verdict": state.get("verdict"),
        "check_passed": passed,
        "seconds": round(time.monotonic() - started),
        "cost_usd": state["spent"]["usd"],
        "tokens": state["spent"]["tokens"],
        "agents": agents,
        "problem": problem,
        "workflow": work["id"],
    }


if __name__ == "__main__":
    samples, label = Path(sys.argv[1]), sys.argv[2]
    budget = float(sys.argv[3]) if len(sys.argv) > 3 else None
    for task in sys.argv[4:] or TASKS:
        print(json.dumps(run(task, samples, label, budget)), flush=True)
