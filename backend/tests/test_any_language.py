"""Projects whose commands an agent wrote down."""

import json

import pytest

from aep.agents.schemas import RequirementsSpec
from aep.observability.events import Scope
from aep.testing.any_toolchain import EXAMPLE, Manifest, in_order, is_code, read_manifest, read_tests
from aep.testing.launch import find_launches
from aep.testing.toolchains import Stack

TAG = "0a1b2c3d"


def outcomes(output, ok):
    return {c.name.rsplit("(", 1)[-1].rstrip(")"): c.outcome for c in read_tests(output, ok, "go test", 1)[1:]}


def test_the_example_is_valid_and_mistakes_are_explained(tmp_path):
    assert "does not exist" in read_manifest(tmp_path)
    file = tmp_path / "sonio.json"
    file.write_text(EXAMPLE)
    assert isinstance(read_manifest(tmp_path), Manifest)
    for text, shown in (
        ("{", "cannot be read"),
        ('{"language": "Go"}', "test: Field required"),
        ('{"language": "Go", "test": ["docker run x"]}', "acts on the computer"),
    ):
        file.write_text(text)
        assert shown in read_manifest(tmp_path)


@pytest.mark.parametrize(
    ("output", "ok", "found"),
    [
        (f"=== RUN TestAC1_{TAG}_x\n--- PASS: TestAC1_{TAG}_x (0.00s)", True, {f"TestAC1_{TAG}_x": "passed"}),
        (f"--- PASS: TestAC1_{TAG}\n--- FAIL: TestAC2_{TAG}", False,
         {f"TestAC1_{TAG}": "passed", f"TestAC2_{TAG}": "failed"}),
        (f"test ac1_{TAG}_x ... ignored", True, {f"ac1_{TAG}_x": "skipped"}),
        (f"test ac1_{TAG}_fails_on_text ... ok\nerror: 1 failed", False, {f"ac1_{TAG}_fails_on_text": "passed"}),
        (f"running ac1_{TAG}", False, {}),  # it fails, and nothing says what happened to this test
        (f"  ✓ AC1_{TAG} adds\n  ✗ AC2_{TAG} removes", False, {f"AC1_{TAG}": "passed", f"AC2_{TAG}": "failed"}),
    ],
)  # fmt: skip
def test_results_are_read_from_the_output_of_any_tool(output, ok, found):
    assert outcomes(output, ok) == found


def test_criteria_belong_to_the_request_whose_tests_they_are():
    overall, case = read_tests(f"ok ac12_{TAG}", True, "cargo test", 1)
    assert overall.outcome == "passed" and case.criterion() == 12
    assert case.name.startswith(f"tests/acceptance/wf_{TAG}/")


def test_what_counts_as_code():
    assert all(map(is_code, ["main.go", "src/Main.java", "a/b.cs", "x.bat"]))
    assert not any(map(is_code, ["README.md", "go.mod", "LICENSE", ".gitignore", "logo.png", "Cargo.lock"]))


def test_start_commands_come_from_the_project(tmp_path):
    start = [{"command": "go run .", "kind": "web"}]
    (tmp_path / "sonio.json").write_text(
        json.dumps({"language": "Go", "setup": ["go mod download"], "test": ["go test -v"], "start": start})
    )
    launch = find_launches(Stack("any"), tmp_path, [])[0]
    assert launch.web and list(launch.lines) == ["(echo $ go mod download) && (go mod download)", "go run ."]


def test_joined_commands_show_what_runs_and_stop_at_a_failure(broker, projects):
    project = projects.create("Tool")
    line = in_order(['if exist missing.txt (echo "a & b")', "echo two>x.txt", "exit 3", "echo never"])
    done = broker.shell(projects.workspace(project), line, Scope(project_id=project.id), "command")
    shown = ['$ if exist missing.txt (echo "a & b")', "$ echo two>x.txt", "$ exit 3"]
    assert done.exit_code == 3 and [x.rstrip() for x in done.output().splitlines()] == shown


def test_a_command_that_names_a_test_is_no_result():
    assert outcomes(f"$ go test -run AC1_{TAG}\nok", True) == {}


def test_repeated_criteria_are_dropped_instead_of_refused():
    one, two = "Adding 1 and 2 prints the number 3.", "A missing number ends with exit code 1."
    parts = [{"title": "Part", "description": "Some part", "acceptance_criteria": c} for c in ([one, two, one], [two])]
    texts = {"non_functional": [], "assumptions": [], "open_questions": []}
    spec = RequirementsSpec.model_validate({"title": "Calculator", "functional": parts, **texts})
    spec.check()
    assert [f.acceptance_criteria for f in spec.functional] == [[one, two]]
