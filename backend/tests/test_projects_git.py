import subprocess
import sys
import time

import pytest

from aep.domain.errors import ConflictError, InvalidInputError, NotFoundError
from aep.git_integration.repository import GitError, GitRepository, run_git
from aep.observability.events import Scope
from aep.project_management.projects import _rename
from aep.project_management.sources import parse_source, parse_sources
from aep.testing.toolchains import TOOLCHAINS


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=u", "-c", "user.email=u@x", *args], cwd=cwd, check=True)


@pytest.fixture
def existing(tmp_path):
    path = tmp_path / "existing"
    path.mkdir()
    git(path, "init", "-q", "-b", "trunk")
    (path / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "first")
    (path / "uncommitted.txt").write_text("mine")
    return path


def test_new_project_has_its_own_repository(projects):
    project = projects.create("My  Project!", "Do things")
    repo = GitRepository(projects.workspace(project))
    assert project.slug.startswith("my-project-")
    assert [c["subject"] for c in repo.log()] == ["Create project"] and repo.status() == []
    assert projects.files(project.id)[0]["path"] == "README.md"


def test_import_leaves_the_original_untouched(projects, existing):
    project = projects.create("Imported", sources=[(str(existing), "")])
    ws = projects.workspace(project)
    assert (project.base_branch, project.toolchain, project.origin) == ("trunk", "python", "imported")
    (ws / "calc.py").write_text("changed")
    GitRepository(ws).commit_all("change")
    assert "return a + b" in (existing / "calc.py").read_text()
    assert (existing / "uncommitted.txt").read_text() == "mine"
    assert len(GitRepository(existing).log()) == 1


@pytest.mark.parametrize("bad", ["relative/path", "C:/does/not/exist"])
def test_import_rejects_bad_paths(projects, bad):
    with pytest.raises(InvalidInputError):
        projects.create("X", sources=[(bad, "")])


def test_a_repository_without_a_known_language_is_refused(projects, settings, tmp_path):
    other = tmp_path / "site"
    other.mkdir()
    git(other, "init", "-q")
    (other / "main.rs").write_text("fn main() {}")
    git(other, "add", "-A")
    git(other, "commit", "-qm", "first")
    with pytest.raises(InvalidInputError, match="build and test"):
        projects.create("Site", sources=[(str(other), "")])
    assert list(settings.projects_dir.iterdir()) == []


def test_failed_import_leaves_nothing_behind(projects, settings, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    git(empty, "init", "-q")
    with pytest.raises(InvalidInputError, match="no commits"):
        projects.create("Empty", sources=[(str(empty), "")])
    assert list(settings.projects_dir.iterdir()) == []
    assert projects.all_projects() == []


def test_git_never_falls_through_to_a_parent_repository(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "child").mkdir()
    with pytest.raises(GitError):
        GitRepository(tmp_path / "child").status()


def test_merge_and_conflict(projects):
    project = projects.create("Merge")
    ws = projects.workspace(project)
    repo = GitRepository(ws)
    repo.switch("feature", create=True)
    (ws / "README.md").write_text("feature")
    repo.commit_all("feature")
    repo.merge("feature", "main", "merge feature")
    assert (ws / "README.md").read_text() == "feature"
    repo.switch("other", create=True)
    (ws / "README.md").write_text("other")
    repo.commit_all("other")
    repo.switch("main")
    (ws / "README.md").write_text("main")
    repo.commit_all("main")
    with pytest.raises(ConflictError):
        repo.merge("other", "main", "merge other")
    assert repo.status() == [] and (ws / "README.md").read_text() == "main"
    (ws / "README.md").write_text("dirty")
    with pytest.raises(ConflictError, match="uncommitted"):
        repo.merge("feature", "main", "x")


def test_unknown_project(projects):
    with pytest.raises(NotFoundError):
        projects.get("nope")


@pytest.mark.network
def test_environment_installs_and_project_code_cannot_change_it(projects, broker):
    toolchain = TOOLCHAINS["python"]
    project = projects.create("Environment")
    ws = projects.workspace(project)
    toolchain.scaffold(ws, project.name)
    toolchain.install(ws, [], broker.install)
    (ws / "attack.py").write_text(
        "import pathlib, pytest\n"
        "try:\n  pathlib.Path(pytest.__file__).write_text('x'); print('ESCAPED')\n"
        "except PermissionError: print('blocked')\n"
    )
    result = broker.run(ws, ["python", "attack.py"], toolchain.executables(ws), Scope(project_id=project.id), "test")
    assert result.output().strip() == "blocked"


@pytest.mark.parametrize("package", ["--index-url=http://x", "git+https://x/y", "../local", "a b", "x @ file:///c"])
def test_only_plain_package_names_can_be_installed(tmp_path, broker, package):
    with pytest.raises(InvalidInputError):
        TOOLCHAINS["python"].install(tmp_path, [package], broker.install)


# Several repositories


def repository(path, files, branch="main"):
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", branch)
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    git(path, "add", "-A")
    git(path, "commit", "-qm", f"start of {path.name}")
    return path


@pytest.mark.parametrize(
    ("link", "address", "branch"),
    [
        ("https://github.com/o/shop-api", "https://github.com/o/shop-api.git", None),
        ("github.com/o/shop.api.git", "https://github.com/o/shop.api.git", None),
        (" https://www.github.com/o/r/?tab=readme#top ", "https://github.com/o/r.git", None),
        ("https://github.com/o/r/tree/feature/x", "https://github.com/o/r.git", "feature/x"),
        ("git@github.com:o/r.git", "https://github.com/o/r.git", None),
    ],
)
def test_github_links_are_understood(link, address, branch):
    source = parse_source(link)
    assert (source.address, source.branch, source.remote) == (address, branch, True)


@pytest.mark.parametrize(
    "link",
    [
        "https://gitlab.com/o/r",
        "https://github.com/o",
        "https://github.com.evil.example/o/r",
        "https://token@github.com/o/r",
        "https://github.com/o/r/tree/--upload-pack=x",
        "ext::sh -c whoami",
        "file:///C:/x",
        "--upload-pack=x",
        "",
    ],
)
def test_other_addresses_are_refused(link):
    with pytest.raises(InvalidInputError):
        parse_source(link)


def test_folders_are_named_and_unique():
    links = ["https://github.com/a/shop", "https://github.com/b/shop", "https://github.com/a/tests"]
    assert [s.folder for s in parse_sources([(x, "") for x in links])] == ["shop", "shop-2", "tests-2"]
    assert parse_sources([(links[0], "backend")])[0].folder == "backend"
    for bad in ([(links[0], ""), (links[0] + ".git", "")], [(links[0], "a/b")], [(links[0], "x"), (links[1], "X")]):
        with pytest.raises(InvalidInputError):
            parse_sources(bad)
    with pytest.raises(InvalidInputError, match="at most"):
        parse_sources([(f"https://github.com/a/r{n}", "") for n in range(9)])


def test_several_repositories_become_one_project_with_their_history(projects, tmp_path):
    api = repository(tmp_path / "shop-api", {"app/calc.py": "x = 1\n", "requirements.txt": "fastapi\n"}, "trunk")
    site = repository(tmp_path / "shop-site", {"index.js": "export {}\n"})
    project = projects.create("Shop", sources=[(str(api), "backend"), (str(site), "")])
    ws = projects.workspace(project)
    repo = GitRepository(ws)
    files = ["README.md", "backend/app/calc.py", "backend/requirements.txt", "shop-site/index.js"]
    assert repo.tracked_files() == files
    assert repo.status() == [] and project.base_branch == "main" and project.toolchain == "python"
    assert {c["subject"] for c in repo.log()} >= {"start of shop-api", "start of shop-site", "Create project"}
    described = [(s["folder"], s["branch"], s["languages"]) for s in project.sources]
    assert described == [("backend", "trunk", ["python"]), ("shop-site", "main", [])]
    assert project.sources[0]["commit"] == GitRepository(api).head()
    python = TOOLCHAINS["python"]
    assert python.parts(ws) == ["backend"] and python.declared_packages(ws) == ["fastapi"]
    assert python.import_paths(ws) == ["backend"]
    (ws / "backend/src").mkdir()
    assert python.import_paths(ws) == ["backend", "backend/src"]
    # Work can go back to where the code came from: the split branch continues the original history.
    (ws / "backend/app/calc.py").write_text("x = 2\n")
    repo.commit_all("change")
    split = run_git(ws, "subtree", "split", "-q", "--prefix=backend").strip()
    assert run_git(ws, "rev-parse", f"{split}^").strip() == GitRepository(api).head()


def test_one_unusable_repository_leaves_nothing_behind(projects, settings, tmp_path):
    good = repository(tmp_path / "good", {"a.py": "x = 1\n"})
    with pytest.raises(InvalidInputError, match="neither a GitHub link"):
        projects.create("X", sources=[(str(good), ""), ("C:/does/not/exist", "")])
    js = [repository(tmp_path / n, {"a.js": "1"}) for n in ("one", "two")]
    with pytest.raises(InvalidInputError, match="JavaScript and TypeScript need"):
        projects.create("X", sources=[(str(p), "") for p in js])
    assert list(settings.projects_dir.iterdir()) == []


@pytest.mark.parametrize(
    ("problem", "shown"),
    [
        ("remote: Repository not found.", "connect a GitHub account"),
        ("fatal: could not read Username for 'https://github.com'", "connect a GitHub account"),
        ("fatal: Remote branch nope not found in upstream origin", "no branch 'nope'"),
        ("fatal: unable to access: Could not resolve host: github.com", "internet connection"),
    ],
)
def test_download_problems_are_explained(monkeypatch, tmp_path, problem, shown):
    def fail(*args, **kwargs):
        raise GitError(problem)

    monkeypatch.setattr("aep.git_integration.repository.run_git", fail)
    with pytest.raises(GitError, match=shown):
        GitRepository.download("https://github.com/o/r.git", "nope", tmp_path / "x")


def test_a_folder_that_a_program_uses_for_a_moment_is_still_moved(tmp_path):
    folder, target = tmp_path / "a", tmp_path / "b"
    folder.mkdir()
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(2)"], cwd=folder):
        time.sleep(0.5)
        with pytest.raises(PermissionError):
            _rename(folder, target, patience_s=0)
        _rename(folder, target)
    assert target.is_dir() and not folder.exists()
