"""Trying a finished program as its user would: real commands, real output.

A model proposes the commands from the developer's request. The platform runs them and compares the results, so what
counts is what the program did, not what anybody says about it.
"""

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

TRIAL_SCRIPT = "_aep_trial.py"
TRIAL_RESULT = ".aep/trial.json"


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TrialFile(_Part):
    name: str = Field(description="File name without a folder, for example expenses.csv")
    content: str


class TrialStep(_Part):
    args: list[str] = Field(description="Arguments after the program name, one per item, with {dir}/ before file names")
    exit_code: int
    shows: list[str] = Field(description="Short texts that the output must contain, for example a number or a marker")
    hides: list[str] = Field(description="Short texts that the output must not contain; often empty")


class TrialScenario(_Part):
    demand: str = Field(description="The demand that this tries out, quoted from the request")
    files: list[TrialFile] = Field(description="Input files that must exist before; often empty")
    steps: list[TrialStep] = Field(min_length=1, max_length=8)


class TrialPlan(_Part):
    scenarios: list[TrialScenario] = Field(max_length=12)


class TrialJudgement(_Part):
    number: int
    program_is_wrong: bool = Field(description="False only if the request allows what the program did")
    reason: str


class TrialJudgements(_Part):
    judgements: list[TrialJudgement]


def trial_script(module: str, scenarios: list[dict[str, Any]]) -> str:
    """A program that runs every scenario in an empty folder of its own and records what happened."""
    return f"""\
import json, pathlib, subprocess, sys, tempfile

results = []
for scenario in json.loads({json.dumps(scenarios)!r}):
    folder = pathlib.Path(tempfile.mkdtemp())
    for file in scenario["files"]:
        (folder / pathlib.PurePath(file["name"]).name).write_text(file["content"], "utf-8")
    steps = []
    for step in scenario["steps"]:
        args = [a.replace("{{dir}}", folder.as_posix()) for a in step["args"]]
        try:
            done = subprocess.run([sys.executable, "-m", {module!r}, *args], stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
            steps.append({{"exit_code": done.returncode, "output": (done.stdout + done.stderr)[-3000:]}})
        except subprocess.TimeoutExpired:
            steps.append({{"exit_code": None, "output": "(no end after 20 seconds)"}})
    results.append(steps)
pathlib.Path(".aep").mkdir(exist_ok=True)
pathlib.Path({TRIAL_RESULT!r}).write_text(json.dumps(results), "utf-8")
"""


def compare(scenario: dict[str, Any], results: list[dict[str, Any]]) -> str | None:
    """What differs from the expectation, as a readable protocol, or None if everything is as expected."""
    lines, differs = [], False
    for step, result in zip(scenario["steps"], results, strict=True):
        output = " ".join(result["output"].split())
        wrong = []
        if result["exit_code"] != step["exit_code"]:
            wrong.append(f"exit code {result['exit_code']} instead of {step['exit_code']}")
        wrong += [f"the output lacks {t!r}" for t in step["shows"] if " ".join(t.split()) not in output]
        wrong += [f"the output contains {t!r}" for t in step["hides"] if t.strip() and " ".join(t.split()) in output]
        differs = differs or bool(wrong)
        lines.append(f"$ program {' '.join(step['args'])}\n{result['output'].strip() or '(no output)'}")
        if wrong:
            lines.append(f"WRONG: {'; '.join(wrong)}")
    return "\n".join(lines) if differs else None
