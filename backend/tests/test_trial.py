import pytest

from aep.testing.acceptance import acceptance_batches, batch_of, inspect_acceptance_tests
from aep.testing.programs import find_programs
from aep.testing.trial import compare

READS = "import argparse\n\n\ndef main():\n    argparse.ArgumentParser().parse_args()\n"
GUARD = '\n\nif __name__ == "__main__":\n    main()\n'


@pytest.mark.parametrize(
    ("files", "programs"),
    [
        ({"app/calc.py": "def add(): ...\n"}, []),
        ({"app/cli.py": READS}, ["app.cli"]),  # cannot be started, which starting it will show
        ({"app/cli.py": READS + GUARD, "app/store.py": "x = 1\n"}, ["app.cli"]),
        ({"app/cli.py": READS, "app/__main__.py": "from app.cli import main\n\nmain()\n"}, ["app"]),
        ({"app/cli.py": READS, "run.py": "from app import cli\n" + GUARD.replace("main()", "cli.main()")}, ["run"]),
        ({"app/cli.py": READS + GUARD, "tools/dev.py": "print(1)" + GUARD}, ["app.cli"]),
        ({"main.py": "import click\n"}, ["main"]),
        ({"broken.py": "def (:"}, []),
    ],
)
def test_programs_are_found(tmp_path, files, programs):
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text)
    assert find_programs(tmp_path, list(files)) == programs


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("import subprocess\ndef test_ac_1_a():\n    assert subprocess.run(['x']).returncode == 0\n", True),
        ("from subprocess import run\ndef go(): return run(['x'])\ndef test_ac_1_a():\n    assert go()\n", True),
        ("import subprocess\ndef a(): subprocess.run([])\ndef b(): a()\ndef test_ac_1_a():\n    assert b()\n", True),
        ("from app.cli import main\ndef test_ac_1_a():\n    assert main([]) == 0\n", False),
        ("import subprocess\nfrom app.cli import main\ndef test_ac_1_a():\n    assert main([]) == 0\n", False),
    ],
)
def test_tests_of_a_program_have_to_start_it(tmp_path, text, ok):
    (tmp_path / "app").mkdir()
    (tmp_path / "app/cli.py").write_text(READS)
    (tmp_path / "t").mkdir()
    (tmp_path / "t/test_a.py").write_text(text)
    report = inspect_acceptance_tests(tmp_path, "t", {1}, ["app.cli"])
    assert (report.covered == {1}) is ok and ("does not start the program" in " ".join(report.problems)) is not ok


def test_many_criteria_are_shared_out(tmp_path):
    assert acceptance_batches(10) == [("Write and run acceptance tests", "acceptance")]
    batches = acceptance_batches(19)
    assert [file for _, file in batches] == [
        "criteria_1_to_8",
        "criteria_9_to_16",
        "criteria_17_to_19",
    ]
    everything = set(range(1, 20))
    assert batch_of("t/test_criteria_17_to_19.py", everything) == {17, 18, 19}
    assert batch_of("t/criteria_17_to_19.test.ts", everything) == {17, 18, 19}
    assert batch_of("t/test_acceptance.py", everything) == everything

    (tmp_path / "app").mkdir()
    (tmp_path / "app/calc.py").write_text("")
    (tmp_path / "t").mkdir()
    for name, number in (("test_criteria_1_to_8.py", 1), ("test_criteria_9_to_16.py", 9)):
        (tmp_path / "t" / name).write_text(f"import app.calc\ndef test_ac_{number}_x(): assert app.calc.f()\n")
    one = inspect_acceptance_tests(tmp_path, "t", {9}, file="t/test_criteria_9_to_16.py")
    assert one.covered == {9} and one.problems == []  # the other file is not its business
    assert inspect_acceptance_tests(tmp_path, "t", {1, 9}).covered == {1, 9}


def test_results_are_compared_with_expectations():
    scenario = {"steps": [{"args": ["sum"], "exit_code": 0, "shows": ["food 25.80", "OVER BUDGET"], "hides": ["rent"]}]}
    good = {"exit_code": 0, "output": "food     25.80  OVER\n BUDGET"}
    assert compare(scenario, [good]) is None
    bad = compare(scenario, [{"exit_code": 1, "output": "food 25.80 rent"}]) or ""
    assert "exit code 1 instead of 0" in bad and "lacks 'OVER BUDGET'" in bad and "contains 'rent'" in bad
    assert "(no output)" in (compare(scenario, [{"exit_code": 0, "output": ""}]) or "")
