import re

import pytest

from aep.agents.loop import CHARS_PER_TOKEN, AgentStalledError, fit_context, parse_text_calls, run_tool_loop
from aep.agents.registry import AgentRegistry
from aep.agents.roles import ROLES
from aep.agents.schemas import (
    EngineeringPlan,
    RequestCoverage,
    check_product_path,
    execution_order,
    main_plan,
    plan_for,
    split_request,
)
from aep.config import REPO_ROOT
from aep.database.models import AgentDefinition
from aep.domain.states import Verdict
from aep.git_integration.repository import GitRepository
from aep.model_runtime.types import ChatResult, Message, ToolInvocation
from aep.orchestration.verification import criterion_verdict, overall_verdict
from aep.security.static_scan import scan_python
from aep.testing.acceptance import inspect_acceptance_tests
from aep.testing.junit import TestCase, parse_junit
from aep.tools.toolbox import SPECS, Actions, Permissions, Toolbox, ToolResult


def result(content="", *calls):
    return ChatResult(content, list(calls), "", 1, 1, 0, 1, 1, "stop")


def loop(answers, execute, steps=10):
    queue = list(answers)
    return run_tool_loop([], lambda _: queue.pop(0), execute, {"finish", "read_file"}, steps, 10_000)


# Tool loop


def test_loop_ends_on_finish_and_recovers_calls_written_as_text():
    written = 'Sure: {"name": "read_file", "arguments": {"path": "a"}} and {"name": "finish", "arguments": {}}'
    seen = []

    def execute(call):
        seen.append(call.name)
        return ToolResult(True, "ok", finished=call.name == "finish")

    assert loop([result(written)], execute) == "ok" and seen == ["read_file", "finish"]


def test_loop_detects_silence_repetition_and_step_limit():
    def execute(call):
        return ToolResult(True, "same in 0.1s")

    with pytest.raises(AgentStalledError, match="stopped using"):
        loop([result("talk")] * 3, execute)
    with pytest.raises(AgentStalledError, match="repeated"):
        loop([result("", ToolInvocation("read_file", {}))] * 9, execute)
    distinct = [result("", ToolInvocation("read_file", {"path": str(n)})) for n in range(9)]
    with pytest.raises(AgentStalledError, match="within 4 steps"):
        loop(distinct, execute, steps=4)


def test_the_agent_is_told_when_its_steps_run_out():
    prompts = []

    def chat(messages):
        prompts.append(messages[-1].content if messages else "")
        return result("", ToolInvocation("read_file", {"path": str(len(prompts))}), ToolInvocation("read_file", {}))

    with pytest.raises(AgentStalledError):
        run_tool_loop([], chat, lambda _: ToolResult(True, "ok"), {"read_file"}, 4, 10_000)
    assert ["steps are left" in p for p in prompts] == [False, False, True, False]


def test_text_calls_ignore_unknown_tools_and_broken_json():
    assert parse_text_calls('{"name": "rm", "arguments": {}} {"name": "x", {"name": ', {"finish"}) == []


def test_context_trimming_keeps_instructions_and_recent_messages():
    messages = [Message("system", "S" * 100), Message("user", "U" * 100)]
    messages += [Message("tool", "x" * 5000) for _ in range(10)]
    fit_context(messages, 5000)
    assert messages[0].content == "S" * 100 and messages[1].content == "U" * 100
    assert len(messages[2].content) < 300 and len(messages[-1].content) == 5000


def test_reasoning_never_pushes_the_task_out_of_the_window():
    messages = [Message("system", "S"), Message("user", "U" * 30000)]
    for _ in range(3):
        messages.append(Message("assistant", "", tool_calls=[ToolInvocation("read_file", {})], thinking="t" * 25000))
        messages.append(Message("tool", "x" * 9000))
        fit_context(messages, 20000)
    total = sum(len(m.content) + len(m.thinking) for m in messages)
    assert total <= 20000 * CHARS_PER_TOKEN and messages[1].content == "U" * 30000
    assert messages[-2].tool_calls  # each result still has its call


def test_large_recent_writes_are_shortened_too():
    write = ToolInvocation("write_file", {"path": "a.py", "content": "x" * 25000})
    messages = [Message("system", "S"), Message("user", "U")]
    for _ in range(2):
        messages += [Message("assistant", "", tool_calls=[write]), Message("tool", "Saved")]
    fit_context(messages, 10000)
    assert messages[-2].tool_calls[0].arguments == {"path": "a.py", "content": "x" * 25000}  # the latest still fits
    assert messages[2].tool_calls[0].arguments == {"path": "a.py", "content": "[shortened]"}


# Toolbox
_NO_ACTIONS = {
    "run_tests": lambda: ToolResult(True, ""),
    "check_finish": lambda: None,
    "check_quality": lambda: None,
}


@pytest.fixture
def box(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app/a.py").write_text("x = 1\ny = 1\n")
    (tmp_path / ".env").write_text("SECRET=1")
    GitRepository(tmp_path).init()
    runs = []

    def tests():
        runs.append(1)
        return ToolResult(True, f"run {len(runs)}")

    def script(name):
        return ToolResult(True, (tmp_path / name).read_text())

    def build(tools=tuple(SPECS), write=("app/a.py", "tests/unit/**"), run_tests=tests, problem=None, careless=None):
        actions = Actions(run_tests, script, lambda: problem, lambda: careless, is_new=lambda p: p != "app/a.py")
        return Toolbox(tmp_path, Permissions(frozenset(tools), write), actions)

    return build


def test_only_new_files_of_the_task_can_be_deleted(box, tmp_path):
    (tmp_path / "tests/unit").mkdir(parents=True)
    (tmp_path / "tests/unit/test_x.py").write_text("")
    b = box()
    assert b.execute("delete_file", {"path": "tests/unit/test_x.py"}).ok
    assert "older than this task" in b.execute("delete_file", {"path": "app/a.py"}).text
    assert not b.execute("delete_file", {"path": ".env"}).ok
    assert (tmp_path / "app/a.py").exists() and (tmp_path / ".env").exists()


def test_a_wrong_argument_name_is_understood_if_it_is_clear(box):
    b = box()
    assert b.execute("read_file", {"file": "app/a.py"}).ok
    assert "needs these text arguments" in b.execute("read_file", {"file": "app/a.py", "other": "x"}).text
    assert "needs these text arguments" in b.execute("write_file", {"text": "x"}).text


def test_a_module_script_may_use_require(tmp_path):
    GitRepository(tmp_path).init()
    actions = Actions(
        run_script=lambda name: ToolResult(True, (tmp_path / name).read_text()), scratch="s.mjs", **_NO_ACTIONS
    )
    b = Toolbox(tmp_path, Permissions(frozenset(SPECS), ()), actions)
    assert b.execute("run_script", {"code": "const fs = require('fs')"}).text.startswith("import { createRequire")
    assert b.execute("run_script", {"code": "1"}).text.strip() == "1"


def test_write_permissions(box, tmp_path):
    b = box()
    assert b.execute("write_file", {"path": "tests/unit/deep/test_x.py", "content": "a = 1"}).ok
    for path in ["app/b.py", "tests/acceptance/test_a.py", "../x.py", ".git/config", ".env", "APP/a.py/../b.py"]:
        outcome = b.execute("write_file", {"path": path, "content": "x"})
        assert not outcome.ok and not (tmp_path / "app/b.py").exists(), path
    assert (tmp_path / ".env").read_text() == "SECRET=1"


def test_role_without_write_tools_cannot_write(box):
    outcome = box(tools=["read_file"]).execute("write_file", {"path": "app/a.py", "content": "x"})
    assert not outcome.ok and "no tool 'write_file'" in outcome.text


def test_secrets_are_neither_listed_nor_readable(box):
    b = box()
    assert ".env" not in b.execute("list_files", {}).text
    assert "No matches" in b.execute("search_text", {"text": "SECRET"}).text
    assert not b.execute("read_file", {"path": ".env"}).ok


def test_editing(box, tmp_path):
    b = box()
    assert (
        "occurs 2 times" in b.execute("replace_in_file", {"path": "app/a.py", "old_text": "= 1", "new_text": "="}).text
    )
    assert b.execute("replace_in_file", {"path": "app/a.py", "old_text": "x = 1", "new_text": "x = 2"}).ok
    assert (tmp_path / "app/a.py").read_text() == "x = 2\ny = 1\n"
    broken = b.execute("write_file", {"path": "app/a.py", "content": "def f(:"})
    assert not broken.ok and "syntax error on line 1" in broken.text
    b.execute("write_file", {"path": "app/a.py", "content": "```python\nz = 3\n```"})
    assert (tmp_path / "app/a.py").read_text() == "z = 3\n"


def test_arguments_are_validated(box):
    assert "needs these text arguments: content" in box().execute("write_file", {"path": "app/a.py"}).text
    assert not box().execute("read_file", {"path": 5}).ok


def test_tests_are_not_rerun_until_something_changes(box):
    b = box()
    assert b.execute("run_tests", {}).text == "run 1"
    assert "No file has changed" in b.execute("run_tests", {}).text
    b.execute("write_file", {"path": "app/a.py", "content": "q = 1"})
    assert b.execute("run_tests", {}).text == "run 2"


CODE = 'def f():\n    """Do it."""\n    return {"a": 1}\n'


@pytest.mark.parametrize(
    "written",
    [
        CODE + '"""\n',
        CODE + "}\n\n",
        CODE + "*** End of File\n*** End Patch\n",
        CODE + "\n*** End of file",
        "*** Begin Patch\n*** Add File: app/a.py\n" + "".join(f"+{line}\n" for line in CODE.splitlines()),
        CODE.splitlines()[0] + "\n" + "".join(f"+{line}\n" for line in CODE.splitlines()[1:]) + "*** End Patch",
    ],
)
def test_remains_of_a_patch_are_removed(box, tmp_path, written):
    done = box().execute("write_file", {"path": "app/a.py", "content": written})
    assert done.ok and "patch markers" in done.text and (tmp_path / "app/a.py").read_text() == CODE


@pytest.mark.parametrize("broken", ["def f(:\n    pass\n", CODE + "return 1 +\n", "x = '+'\ny = (\n"])
def test_real_syntax_errors_are_reported_and_nothing_is_dropped(box, tmp_path, broken):
    done = box().execute("write_file", {"path": "app/a.py", "content": broken})
    assert not done.ok and "syntax error" in done.text and "That line is: " in done.text
    assert (tmp_path / "app/a.py").read_text() == broken


def test_valid_code_is_never_changed(box, tmp_path):
    unusual = 'TEXT = """\n+ plus\n*** End of File\n"""\n'
    assert box().execute("write_file", {"path": "app/a.py", "content": unusual}).text.endswith("lines).")
    assert (tmp_path / "app/a.py").read_text() == unusual


def test_finish_is_questioned_while_checks_fail(box):
    failing = box(run_tests=lambda: ToolResult(False, "1 failed"))
    assert [failing.execute("finish", {"summary": "s"}).finished for _ in range(3)] == [False, False, True]
    assert not box(problem="a.py does not exist").execute("finish", {"summary": "s"}).finished
    careless = box(careless="line 3 prints")
    assert [careless.execute("finish", {"summary": "s"}).finished for _ in range(3)] == [False, False, True]


def test_scratch_script_is_removed(box, tmp_path):
    assert box().execute("run_script", {"code": "print(1)"}).text == "print(1)"
    assert not list(tmp_path.glob("_aep_*"))


# Plans


def plan(*tasks):
    base = {"title": "Some task", "description": "Describes the task", "role": "backend_engineer"}
    return EngineeringPlan.model_validate({"milestones": [{"title": "m", "tasks": [{**base, **t} for t in tasks]}]})


def test_plan_merges_tasks_that_share_a_file():
    p = plan(
        {"key": "T1", "files": ["app/a.py"], "depends_on": []},
        {"key": "T2", "files": ["./app/a.py"], "depends_on": ["T1"]},
        {"key": "T3", "files": ["app/b.py"], "depends_on": ["T2"]},
    )
    p.check({"app/a.py", "app/b.py"})
    assert [(t.key, t.depends_on) for t in p.tasks] == [("T1", []), ("T3", ["T1"])]


def test_plan_merges_a_task_that_overlaps_two_others():
    p = plan(
        {"key": "T1", "files": ["app/db.py"], "depends_on": []},
        {"key": "T2", "files": ["app/api.py", "app/utils.py"], "depends_on": []},
        {"key": "T3", "files": ["app/db.py", "app/utils.py"], "depends_on": []},
        {"key": "T4", "files": ["app/main.py"], "depends_on": ["T3"]},
    )
    p.check({"app/db.py", "app/api.py", "app/utils.py", "app/main.py"})
    assert [(t.key, t.depends_on) for t in p.tasks] == [("T1", []), ("T4", ["T1"])]
    assert set(p.tasks[0].files) == {"app/db.py", "app/api.py", "app/utils.py"}


def test_a_package_file_is_written_after_its_modules():
    p = plan(
        {"key": "T1", "files": ["app/__init__.py"], "depends_on": []},
        {"key": "T2", "files": ["app/a.py"], "depends_on": ["T1"]},
        {"key": "T3", "files": ["other/b.py"], "depends_on": ["T2"]},
    )
    p.check({"app/__init__.py", "app/a.py", "other/b.py"})
    assert {t.key: t.depends_on for t in p.tasks} == {"T1": ["T2"], "T2": [], "T3": ["T2"]}


REQUEST = (
    'Build a tool in Python. "add AMOUNT" records it; "import FILE" reads a CSV.\n'
    "Invalid input exits with code 2. Really."
)


def covered(*parts):
    keys = ("part", "testable", "criteria", "missing")
    return RequestCoverage.model_validate({"parts": [dict(zip(keys, p, strict=True)) for p in parts]})


def test_a_request_is_split_into_its_parts():
    parts = split_request(REQUEST)
    assert parts == [
        "Build a tool in Python.",
        '"add AMOUNT" records it;',
        '"import FILE" reads a CSV.',
        "Invalid input exits with code 2. Really.",
    ]
    assert split_request("Fix it") == ["Fix it"]


def test_gaps_are_what_no_criterion_tests():
    parts = split_request(REQUEST)
    answer = covered(
        (1, False, [], []), (2, True, [1], ["It shows the amount"]), (3, True, [99], []), (4, True, [2], [])
    )
    answer.check(parts, 2)
    assert answer.gaps(parts) == ["It shows the amount", '"import FILE" reads a CSV.']  # there is no criterion 99


def test_coverage_has_to_answer_for_every_part():
    with pytest.raises(ValueError, match="not in your answer: 2, 4"):
        covered((1, True, [1], []), (3, True, [1], [])).check(split_request(REQUEST), 1)


def test_plans_without_a_model():
    modules = [
        {"path": "app/__init__.py", "purpose": "Exposes it", "uses": []},
        {"path": "app/cli.py", "purpose": "Commands", "uses": ["app/store.py", "app/money.py"]},
        {"path": "app/store.py", "purpose": "Storage", "uses": ["app/money.py", "elsewhere.py"]},
        {"path": "app/money.py", "purpose": "Amounts", "uses": []},
    ]
    everything = ["app/money.py", "app/store.py", "app/cli.py", "app/__init__.py"]
    split, single = plan_for(modules), main_plan(modules)
    assert [t.files for t in split.tasks] == [everything[:1], everything[1:2], everything[2:]]
    assert [t.files for t in single.tasks] == [everything]
    for p in (split, single):
        p.check({m["path"] for m in modules}, {m["path"]: m["uses"] for m in modules})
    assert [t.title for t in plan_for(modules[1:2]).tasks] == ["Implement app/cli.py"]
    assert plan_for(modules[:1]).tasks[0].files == ["app/__init__.py"]
    circle = [{"path": "a.py", "purpose": "A", "uses": ["b.py"]}, {"path": "b.py", "purpose": "B", "uses": ["a.py"]}]
    assert main_plan(circle).tasks[0].files == ["a.py", "b.py"]


def test_imports_decide_the_order():
    tasks = (
        {"key": "T1", "files": ["app/manager.py"], "depends_on": []},
        {"key": "T2", "files": ["app/store.py"], "depends_on": ["T1"]},
    )
    uses = {"app/manager.py": ["app/store.py"], "app/store.py": []}
    p = plan(*tasks)
    p.check(set(uses), uses)
    assert {t.key: t.depends_on for t in p.tasks} == {"T1": ["T2"], "T2": []}
    p = plan(*tasks)  # an architecture that contradicts itself does not block planning
    p.check(set(uses), {"app/manager.py": ["app/store.py"], "app/store.py": ["app/manager.py"]})


def test_merging_does_not_create_a_cycle():
    p = plan(
        {"key": "T1", "files": ["app/a.py"], "depends_on": []},
        {"key": "T2", "files": ["app/b.py"], "depends_on": ["T1"]},
        {"key": "T3", "files": ["app/a.py"], "depends_on": ["T2"]},
    )
    p.check({"app/a.py", "app/b.py"})
    assert [(t.key, t.depends_on, t.files) for t in p.tasks] == [("T1", [], ["app/a.py", "app/b.py"])]


@pytest.mark.parametrize(
    ("tasks", "message"),
    [
        ([{"key": "T1", "files": ["app/a.py"], "depends_on": ["T9"]}], "invalid dependencies"),
        ([{"key": "T1", "files": ["app/b.py"], "depends_on": []}], "No task creates"),
        ([{"key": "T1", "files": ["tests/test_a.py"], "depends_on": []}], "do not plan test files"),
        ([{"key": "T1", "files": ["app/tests/a.py"], "depends_on": []}], "do not plan test files"),
        (
            [
                {"key": "T1", "files": ["app/a.py"], "depends_on": ["T2"]},
                {"key": "T2", "files": ["app/b.py"], "depends_on": ["T1"]},
            ],
            "cycle",
        ),
    ],
)
def test_invalid_plans_are_rejected(tasks, message):
    with pytest.raises(ValueError, match=message):
        plan(*tasks).check({"app/a.py"})


def test_execution_order_and_paths():
    assert execution_order({"a": ["b"], "b": [], "c": ["a"]}) == ["b", "a", "c"]
    for bad in ["app/", "app", "../a.py", "C:/a.py", ".git/x.py", "pyproject.toml", "src/a.test.ts"]:
        with pytest.raises(ValueError):
            check_product_path(bad, ["pyproject.toml"])


# Evidence


def acceptance(tmp_path, body, header="from app.calc import add\n"):
    (tmp_path / "app").mkdir(exist_ok=True)
    (tmp_path / "app/calc.py").write_text("")
    (tmp_path / "t").mkdir(exist_ok=True)
    (tmp_path / "t/test_a.py").write_text(header + body)
    return inspect_acceptance_tests(tmp_path, "t", {1, 2})


def test_acceptance_inspection_accepts_real_tests(tmp_path):
    body = "def check(x): assert x\ndef test_ac_1_a(): check(add(1, 1))\ndef test_ac_2(): assert add(1, 1) == 2\n"
    report = acceptance(tmp_path, body)
    assert report.covered == {1, 2} and not report.problems


@pytest.mark.parametrize(
    ("body", "header", "problem"),
    [
        ("def test_ac_1_a(): add(1, 1)\n", None, "asserts nothing"),
        ("def test_ac_1_a(): assert True\n", None, "asserts nothing"),
        ("def test_ac_9_a(): assert add(1)\n", None, "not named after"),
        ("import pytest\n@pytest.mark.skip\ndef test_ac_1_a(): assert add(1)\n", None, "is skipped"),
        ("def add(a): return a\ndef test_ac_1_a(): assert add(1)\n", "import json\n", "does not import any project"),
    ],
)
def test_acceptance_inspection_rejects_empty_proof(tmp_path, body, header, problem):
    report = acceptance(tmp_path, body, **({"header": header} if header else {}))
    assert 1 not in report.covered and problem in " ".join(report.problems)


def case(name, outcome="passed"):
    return TestCase(f"t/test_a.py::{name}", outcome, 0, None)


def test_criterion_verdicts():
    cases = [case("test_ac_1_a"), case("test_ac_10_b", "failed"), case("test_ac_2_c", "skipped")]
    judge = {n: criterion_verdict(n, cases, {1, 2, 10}, "t")[0] for n in (1, 2, 3, 10)}
    assert judge == {1: "VERIFIED", 2: "NOT_VERIFIED", 3: "NOT_VERIFIED", 10: "FAILED"}
    assert criterion_verdict(1, cases, set(), "t")[0] is Verdict.NOT_VERIFIED
    assert criterion_verdict(1, cases, {1}, "other")[0] is Verdict.NOT_VERIFIED


V, N, F = Verdict.VERIFIED, Verdict.NOT_VERIFIED, Verdict.FAILED


@pytest.mark.parametrize(
    ("criteria", "build", "tests", "unfinished", "findings", "expected"),
    [
        ([V, V], True, True, 0, 0, Verdict.VERIFIED),
        ([V, V], True, False, 0, 0, Verdict.PARTIALLY_VERIFIED),
        ([V, V], True, True, 1, 0, Verdict.PARTIALLY_VERIFIED),
        ([V, V], True, True, 0, 1, Verdict.PARTIALLY_VERIFIED),
        ([V, N], True, True, 0, 0, Verdict.PARTIALLY_VERIFIED),
        ([N, N], True, True, 0, 0, Verdict.NOT_VERIFIED),
        ([], True, True, 0, 0, Verdict.NOT_VERIFIED),
        ([V, F], True, True, 0, 0, Verdict.FAILED),
        ([V, V], False, True, 0, 0, Verdict.FAILED),
    ],
)
def test_overall_verdict(criteria, build, tests, unfinished, findings, expected):
    assert overall_verdict(criteria, build, tests, unfinished, findings) is expected


def test_junit_parsing_never_turns_a_missing_report_into_success():
    for unusable in (None, b"", b"<testsuite><testcase", b'<!DOCTYPE x [<!ENTITY a "b">]><testsuite/>'):
        assert parse_junit(unusable) is None
    report = (
        b'<testsuite><testcase classname="t.test_a" name="test_x[1]" time="0.5"/>'
        b'<testcase classname="t.test_a" name="test_y"><failure message="m">trace</failure></testcase></testsuite>'
    )
    first, second = parse_junit(report) or []
    assert (first.name, first.function, first.outcome) == ("t/test_a.py::test_x[1]", "test_x", "passed")
    assert (second.outcome, second.message) == ("failed", "m\ntrace")


def test_static_scan(tmp_path):
    bad = [
        "eval(x)",
        "pickle.loads(x)",
        "subprocess.run(x, shell=True)",
        "db.execute(f'select {x}')",
        "api_key = 'abcdefgh12345'",
        "yaml.load(x)",
    ]
    good = ["db.execute('select ?', (x,))", "subprocess.run([x])", "yaml.safe_load(x)", "password = ''"]
    (tmp_path / "a.py").write_text("\n".join(bad + good))
    assert [f.line for f in scan_python(tmp_path, ["a.py", "missing.py"])] == list(range(1, len(bad) + 1))


def test_changed_role_becomes_a_new_version(db, monkeypatch):
    registry = AgentRegistry(db)
    registry.sync_builtin()
    registry.sync_builtin()
    assert len(registry.definitions()) == len(ROLES) and registry.get("qa_engineer").version == 1
    changed = [r if r.role != "qa_engineer" else type(r)(**{**r.__dict__, "instructions": "new"}) for r in ROLES]
    monkeypatch.setattr("aep.agents.registry.ROLES", changed)
    registry.sync_builtin()
    assert (registry.get("qa_engineer").version, registry.get("qa_engineer").instructions) == (2, "new")
    with db.session() as s:
        assert s.query(AgentDefinition).filter_by(role="qa_engineer").count() == 2


def test_the_interface_uses_the_names_of_the_agents():
    names = (REPO_ROOT / "frontend" / "lib" / "agents.ts").read_text("utf-8")
    assert dict(re.findall(r'^  (\w+): "(.+)",$', names, re.M)) == {r.role: r.title for r in ROLES}
