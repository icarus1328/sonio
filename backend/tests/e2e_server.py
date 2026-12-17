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
from aep.database.models import Workflow
from aep.database.session import Database
from aep.git_integration.repository import GitRepository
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
        return {"data": [{"id": "cloud-large", "concontentlength": 200000}, {"id": "cloud-small"}]}

    threading.Thread(target=uvicorn.run, args=(app,), kwargs={"port": 8402, "log_config": None}, daemon=True).start()


SHOP = {
    "api/package.json": '{"name": "api", "type": "module", "scripts": {"start": "node server.js"}}',
    "api/server.js": """
import http from "node:http";
const headers = { "access-control-allow-origin": "*" };
http.createServer((_, res) => res.writeHead(200, headers).end("3 apples")).listen(4000, () => console.log("api ready"));
""",
    "web/package.json": '{"name": "web", "type": "module", "scripts": {"start": "node server.js"}}',
    "web/server.js": """
import http from "node:http";
const page = `<p id="stock">empty</p><script>
fetch("http://localhost:4000").then(r => r.text()).then(t => { document.getElementById("stock").textContent = t; });
</script>`;
const headers = { "content-type": "text/html" };
http.createServer((_, res) => res.writeHead(200, headers).end(page)).listen(3000, () => console.log("web ready"));
""",
}


def add_shop(container: Container) -> dict[str, str]:
    """A project with a server and pages that need it, as if it had been built."""
    project = container.projects.create("Shop", "", language="javascript")
    workspace = container.projects.workspace(project)
    for path, content in SHOP.items():
        (workspace / path).parent.mkdir(exist_ok=True)
        (workspace / path).write_text(content, "utf-8")
    GitRepository(workspace).commit_all("Add the shop")
    with container.db.session() as s:
        s.add(Workflow(project_id=project.id, request="A shop", toolchain="javascript", status="COMPLETED"))
    return {"id": project.id}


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
            sandboxes_dir=Path(folder) / "sandboxes",
            worktrees_dir=Path(folder) / "worktrees",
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
        app.add_api_route("/test/shop", lambda: add_shop(container), methods=["POST"])
        uvicorn.run(app, host="127.0.0.1", port=8401, log_config=None, timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()
