"""The real backend with a scripted model, for the browser tests: python tests/e2e_server.py

It empties the test database and works in a temporary folder. The model waits half a second per answer, so the
browser can observe work in progress."""

import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import uvicorn
from alembic import command
from alembic.config import Config
from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from scripted import ScriptedProvider
from sqlalchemy import text
from test_requirements import COVERED, DOCUMENT, GOALS
from test_store import PAGES
from test_workflow import script_success

from aep.api.app import create_app
from aep.application.container import Container
from aep.config import Settings, get_settings
from aep.database.session import Database
from aep.model_runtime.library import OllamaLibrary


class SlowProvider(ScriptedProvider):
    def chat(self, request, cancelled):
        time.sleep(0.5)
        return super().chat(request, cancelled)


def start_cloud() -> None:
    """A stand-in for a cloud provider, with one valid key."""
    app = FastAPI()

    @app.get("/v1/models")
    def models(authorization: str = Header("")):
        if authorization != "Bearer test-key-for-the-browser-test":
            return JSONResponse({"error": {"message": "Invalid API Key"}}, 401)
        return {"data": [{"id": "cloud-large", "context_length": 200000}, {"id": "cloud-small"}]}

    threading.Thread(target=uvicorn.run, args=(app,), kwargs={"port": 8402, "log_config": None}, daemon=True).start()


def main() -> None:
    url = get_settings().test_database_url
    if not url or "test" not in url.rsplit("/", 1)[-1]:
        sys.exit("AEP_TEST_DATABASE_URL must name a database whose name contains 'test'.")
    db = Database(url)
    with db.session() as s:
        s.execute(text("DROP SCHEMA public CASCADE"))
        s.execute(text("CREATE SCHEMA public"))
    db.dispose()
    config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(config, "head")

    start_cloud()
    provider = SlowProvider()
    script_success(provider)
    provider.script("Goals", GOALS)
    provider.script("RequirementDocument", DOCUMENT)
    provider.answers["RequestCoverage"].insert(0, COVERED)  # the requirement is written before the calculator
    with tempfile.TemporaryDirectory(prefix="aep-e2e-", ignore_cleanup_errors=True) as folder:
        settings = Settings(
            _env_file=None,
            database_url=url,
            projects_dir=Path(folder) / "projects",
            logs_dir=Path(folder) / "logs",
            runs_dir=Path(folder) / "runs",
            uploads_dir=Path(folder) / "uploads",
            secrets_dir=Path(folder) / "secrets",
            simple_plan_modules=0,  # the script contains a plan
            main_agent_modules=0,  # and the answers of the whole team
            frontend_origins=["http://127.0.0.1:3401"],
        )
        container = Container(settings, {"scripted": provider})
        pages = httpx.MockTransport(
            lambda r: httpx.Response(200 if r.url.path in PAGES else 404, text=PAGES.get(r.url.path))
        )
        container.store._library = OllamaLibrary(transport=pages)  # the tests do not depend on a website
        app = create_app(container=container)
        uvicorn.run(app, host="127.0.0.1", port=8401, log_config=None, timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()
