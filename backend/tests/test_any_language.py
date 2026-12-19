"""Projects whose commands an agent wrote down."""

import json

from aep.observability.events import Scope
from aep.testing.any_toolchain import EXAMPLE, Manifest, in_order, is_code, read_manifest
from aep.testing.launch import find_launches
from aep.testing.toolchains import Stack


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
