import pytest
from fastapi.testclient import TestClient
from scripted import ScriptedProvider
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from aep.api.app import create_app
from aep.application.container import Container
from aep.database.models import Project, Task, Workflow

ORIGIN = {"origin": "http://localhost:3400"}


@pytest.fixture
def client(settings, db):
    container = Container(settings, {"scripted": ScriptedProvider()})
    with TestClient(create_app(container=container), base_url="http://127.0.0.1") as c:
        yield c


def test_health_is_measured(client):
    body = client.get("/api/health").json()
    assert body["ok"] and {c["name"] for c in body["checks"]} >= {"PostgreSQL", "Execution broker", "Git", "Workspace"}


def test_project_lifecycle(client):
    created = client.post("/api/projects", json={"name": "Demo"}, headers=ORIGIN)
    assert created.status_code == 201
    url = f"/api/projects/{created.json()['id']}"
    assert client.get("/api/projects").json()[0]["latest_workflow"] is None
    assert client.get(f"{url}/files").json() == [{"path": "README.md", "size": 7}]
    assert client.get(f"{url}/files/content", params={"path": "README.md"}).json()["content"] == "# Demo\n"
    assert client.get(f"{url}/files/content", params={"path": "../../x"}).status_code == 403
    assert client.get(f"{url}/git").json()["log"][0]["subject"] == "Create project"
    assert client.delete(url).status_code == 204 and client.get("/api/projects").json() == []


def test_errors_are_structured(client):
    missing = client.get("/api/projects/nope")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "not_found"
    assert client.post("/api/projects", json={"name": ""}).status_code == 422
    assert client.post("/api/workflows/nope/delete").status_code == 422


@pytest.mark.parametrize("headers", [{"origin": "https://evil.example"}, {"origin": "null"}])
def test_other_websites_cannot_start_work(client, headers):
    response = client.post("/api/projects", json={"name": "x"}, headers=headers)
    assert response.status_code == 403 and client.get("/api/projects").json() == []


def test_dns_rebinding_is_rejected(client):
    assert client.get("/api/projects", headers={"host": "evil.example"}).status_code == 400


def test_settings_contain_no_secrets(client):
    body = client.get("/api/settings").text
    assert "postgresql" not in body and "max_repair_attempts" in body


def test_models_and_agents(client):
    body = client.get("/api/models").json()
    assert body["models"][0]["model_ref"] == "scripted-model" and body["assignments"][0]["provisional"]
    assert client.put("/api/models/roles/unknown_role", json={"model_id": None}).status_code == 404
    assert len(client.get("/api/agents").json()) >= 8


def test_events_are_recorded(client):
    client.post("/api/projects", json={"name": "Demo"})
    assert [e["type"] for e in client.get("/api/events").json()] == ["project.created"]


def test_database_refuses_completion_without_evidence(db):
    """Even code that bypasses the task service cannot mark a task complete."""
    with db.session() as s:
        project = Project(name="p", slug="p")
        s.add(project)
        s.flush()
        workflow = Workflow(project_id=project.id, request="r")
        s.add(workflow)
        s.flush()
        ids = {"workflow_id": workflow.id, "number": 1, "kind": "implementation"}
        s.add(Task(**ids, title="t", description="d", role="backend_engineer"))
    with pytest.raises(IntegrityError, match="completed_needs_evidence"), db.session() as s:
        s.execute(text("UPDATE tasks SET state = 'COMPLETED'"))
