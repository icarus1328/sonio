"""Fixtures. Tests use a real PostgreSQL test database and real Windows isolation; only inference is scripted."""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from aep.config import Settings, get_settings
from aep.database.session import Database
from aep.execution import appcontainer
from aep.execution.broker import ExecutionBroker
from aep.git_integration.github import GitHubConnection
from aep.observability.events import EventLog
from aep.project_management.projects import ProjectService

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def test_database_url() -> str:
    url = os.environ.get("AEP_TEST_DATABASE_URL") or get_settings().test_database_url
    if not url or "test" not in url.rsplit("/", 1)[-1]:
        pytest.exit("AEP_TEST_DATABASE_URL must name a database whose name contains 'test'.", returncode=2)
    return url


@pytest.fixture(scope="session")
def _migrated(test_database_url: str) -> str:
    db = Database(test_database_url)
    with db.session() as s:
        s.execute(text("DROP SCHEMA public CASCADE"))
        s.execute(text("CREATE SCHEMA public"))
    db.dispose()
    config = Config(BACKEND / "alembic.ini")
    config.set_main_option("sqlalchemy.url", test_database_url.replace("%", "%%"))
    command.upgrade(config, "head")
    return test_database_url


@pytest.fixture
def db(_migrated: str) -> Iterator[Database]:
    database = Database(_migrated)
    yield database
    with database.session() as s:
        s.execute(text("TRUNCATE projects, agent_definitions, model_configurations, events, requirement_chats CASCADE"))
    database.dispose()


@pytest.fixture
def settings(tmp_path: Path, test_database_url: str) -> Settings:
    return Settings(
        _env_file=None,
        database_url=test_database_url,
        projects_dir=tmp_path / "projects",
        logs_dir=tmp_path / "logs",
        runs_dir=tmp_path / "runs",
        sandboxes_dir=tmp_path / "sandboxes",
        worktrees_dir=tmp_path / "worktrees",
        secrets_dir=tmp_path / "secrets",
        command_timeout_s=60,
    )


@pytest.fixture
def events(db: Database) -> EventLog:
    return EventLog(db)


@pytest.fixture
def broker(settings: Settings, db: Database, events: EventLog) -> Iterator[ExecutionBroker]:
    made = ExecutionBroker(settings, db, events)
    yield made
    for owner in list(made._isolation._sids):  # Windows remembers every container
        made._isolation.forget(owner)
    made.close()


@pytest.fixture
def projects(settings: Settings, db: Database, events: EventLog, broker: ExecutionBroker) -> ProjectService:
    return ProjectService(settings, db, events, broker, GitHubConnection(settings.secrets_dir))


@pytest.fixture(scope="session", autouse=True)
def _containers() -> Iterator[None]:
    """Windows remembers every container, also those of a platform that a test makes by itself."""
    made: set[str] = set()
    register = appcontainer.register

    def remember(name: str) -> str:
        made.add(name)
        return register(name)

    appcontainer.register = remember
    yield
    appcontainer.register = register
    for name in made & set(appcontainer.registered("sonio.")):
        appcontainer.unregister(name)
