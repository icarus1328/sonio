"""The model store with simulated pages and a simulated Ollama. Nothing is downloaded."""

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from aep.api.app import create_app
from aep.application.container import Container
from aep.database.models import Project, RoleModel, Workflow
from aep.model_runtime import registry as registry_module
from aep.model_runtime import store as store_module
from aep.model_runtime.library import OllamaLibrary, parse_library, parse_variants, usual_bytes
from aep.model_runtime.ollama import OllamaProvider
from aep.model_runtime.resources import GpuStatus, ResourceSnapshot

ORIGIN = {"Origin": "http://127.0.0.1:3400"}
NEW, OLD = "a" * 12, "b" * 12


def entry(name, *labels, about="A model."):
    spans = "".join(f"<span  class='x'>{x}</span>" for x in labels)
    head = f'<a href="/library/{name}" class="group"><div title="{name}"><h2><div><span>{name}</span></div></h2>'
    pulls = '<span><svg><path d="M1"></path></svg><span >1.2M</span><span>&nbsp;Pulls</span></span>'
    updated = '<span title="Nov 30, 2026 10:34 PM UTC"><span>2 weeks ago</span></span>'
    return f'<li>{head}<p class="y">{about}</p></div><div>{spans}</div><p>{pulls}{updated}</p></a></li>'


def tag(ref, size, digest=NEW):
    shown = f"{size} • 40K context window •" if size else "•"
    return f"""<a href="/library/{ref}" class="m"><div><span>{ref}</span></div><span><span>{digest}</span> • {shown}
      <span>Text, Image input • 1 year ago</span></span></a><a href="/library/{ref}">{ref}</a>"""


PAGES = {
    "/library": entry("small", "tools", "8b", "70b", about="Good &amp; small")
    + entry("words", "embedding", "8b")
    + entry("single", "tools", "thinking")
    + entry("remote", "tools", "cloud"),
    "/library/small/tags": tag("small:latest", "5.2GB")
    + tag("small:8b", "5.2GB")
    + tag("small:70b", "43GB", "c" * 12)
    + tag("small:8b-q8_0", "8.9GB", "d" * 12)
    + tag("small:8b-mlx", "5GB", "e" * 12)
    + tag("small:8b-cloud", ""),
    "/library/single/tags": tag("single:latest", "3GB", "f" * 12),
    "/library/remote/tags": tag("remote:cloud", ""),
}


class FakeOllama:
    def __init__(self):
        self.models = {"small:8b": OLD, "other:1b": "9" * 12}
        self.lines = []
        self.deleted = []
        self.pulled = []

    def __call__(self, r):
        body = json.loads(r.content) if r.content else {}
        match r.url.path:
            case "/api/version":
                return httpx.Response(200, json={"version": "1"})
            case "/api/tags":
                rows = [{"name": n, "size": 1000, "digest": d + "0" * 52} for n, d in self.models.items()]
                return httpx.Response(200, json={"models": rows})
            case "/api/show":
                return httpx.Response(200, json={"capabilities": ["completion", "tools"]})
            case "/api/ps":
                return httpx.Response(200, json={"models": []})
            case "/api/delete":
                self.deleted.append(body["model"])
                del self.models[body["model"]]
                return httpx.Response(200)
            case "/api/pull":
                self.pulled.append(body["model"])
                return httpx.Response(200, content=self._pull(body["model"]))
        return httpx.Response(404)

    def _pull(self, name):
        for line in self.lines:
            if line.get("status") == "success":
                self.models[name] = NEW
            yield (json.dumps(line) + "\n").encode()
        while not self.lines:  # until cancelled
            time.sleep(0.01)
            yield b'{"status": "pulling", "digest": "x", "completed": 5, "total": 10}\n'


@pytest.fixture
def ollama():
    return FakeOllama()


@pytest.fixture
def container(settings, db, ollama, monkeypatch):
    machine = ResourceSnapshot(32000, 20000, [GpuStatus("GPU", 16000, 0)])
    monkeypatch.setattr(store_module, "snapshot", lambda: machine)
    monkeypatch.setattr(registry_module, "snapshot", lambda: machine)
    monkeypatch.setattr(store_module, "_free_disk", lambda: 100 * 10**9)
    c = Container(settings, {"ollama": OllamaProvider("http://x", 5, httpx.MockTransport(ollama))})

    def page(r):
        return httpx.Response(200, text=PAGES[r.url.path]) if r.url.path in PAGES else httpx.Response(404)

    c.store._library = OllamaLibrary(transport=httpx.MockTransport(page))
    return c


@pytest.fixture
def client(container):
    with TestClient(create_app(container=container), base_url="http://127.0.0.1", headers=ORIGIN) as c:
        yield c


def wait_for(client, ref, status):
    for _ in range(200):
        job = next((d for d in client.get("/api/models/downloads").json() if d["ref"] == ref), None)
        if job and job["status"] == status:
            return job
        time.sleep(0.02)
    raise AssertionError(job)


def test_pages_are_read():
    small = parse_library(PAGES["/library"])[0]
    assert (small.name, small.abilities, small.sizes, small.pulls) == ("small", ["tools"], ["8b", "70b"], "1.2M")
    assert small.description.startswith("Good &") and small.updated.startswith("2026-11-30")
    variants = parse_variants(PAGES["/library/small/tags"], "small")
    assert variants[0].bytes == 5_200_000_000 and (variants[0].context, variants[0].inputs) == ("40K", "Text, Image")
    assert "small:8b-cloud" not in {v.ref for v in variants}


@pytest.mark.parametrize(("size", "gb"), [("8b", 5.2), ("270m", 0.18), ("8x7b", 26), ("e4b", 6.4), ("1t", 650)])
def test_sizes_are_estimated(size, gb):
    assert usual_bytes(size) / 1e9 == pytest.approx(gb, rel=0.1)


def test_the_list_says_what_runs_here(client):
    found = client.get("/api/models/library").json()
    models = {m["name"]: m for m in found["models"]}
    assert set(models) == {"small", "single"}, "neither embeddings nor what runs only in a cloud"
    assert [(s["label"], s["placement"]) for s in models["small"]["sizes"]] == [("8b", "gpu"), ("70b", "too_large")]
    assert models["single"]["sizes"] == [{"label": "3.0 GB", "placement": "gpu"}]
    assert models["small"]["installed"] and not models["single"]["installed"]
    assert found["machine"]["gpu"] == "GPU" and found["runtime"]["ok"]


def test_variants_show_updates_and_leave_out_other_computers(client):
    rows = {v["ref"]: v for v in client.get("/api/models/library/small").json()}
    assert set(rows) == {"small:8b", "small:70b", "small:8b-q8_0"}
    assert rows["small:8b"]["outdated"] and rows["small:8b"]["installed"]
    assert not rows["small:70b"]["installed"] and rows["small:70b"]["fit"]["placement"] == "too_large"
    assert rows["small:8b"]["main"] and not rows["small:8b-q8_0"]["main"]


def test_a_download_shows_progress_and_ends_in_the_list(client, container, ollama):
    ollama.lines = [
        {"status": "pulling manifest"},
        {"status": "pulling", "digest": "x", "total": 3_000_000_000, "completed": 1_000_000_000},
        {"status": "verifying sha256 digest"},
        {"status": "success"},
    ]
    assert client.post("/api/models/downloads", json={"model": "single:latest"}).status_code == 202
    job = wait_for(client, "single:latest", "finished")
    assert (job["done"], job["total"]) == (1_000_000_000, 3_000_000_000)
    assert "single:latest" in {m["model_ref"] for m in client.get("/api/models").json()["models"]}
    assert client.delete("/api/models/downloads/single:latest").status_code == 204
    assert client.get("/api/models/downloads").json() == []


def test_a_download_can_be_cancelled(client):
    client.post("/api/models/downloads", json={"model": "single:latest"})
    wait_for(client, "single:latest", "downloading")
    assert client.post("/api/models/downloads", json={"model": "single:latest"}).status_code == 409
    client.post("/api/models/downloads", json={"model": "small:8b"})
    client.delete("/api/models/downloads/small:8b")  # still queued
    client.delete("/api/models/downloads/single:latest")
    wait_for(client, "single:latest", "cancelled")
    wait_for(client, "small:8b", "cancelled")


def test_a_failed_download_says_why(client, ollama):
    ollama.lines = [{"error": "max retries exceeded"}]
    client.post("/api/models/downloads", json={"model": "single:latest"})
    assert "max retries exceeded" in wait_for(client, "single:latest", "failed")["detail"]


@pytest.mark.parametrize(
    "ref", ["small:9b", "hf.co/someone/thing:q4", "../x", "http://evil.example/m", "small:8b-cloud"]
)
def test_only_what_the_library_offers_is_downloaded(client, ollama, ref):
    assert client.post("/api/models/downloads", json={"model": ref}).status_code in (404, 422)
    assert ollama.pulled == []


def test_no_download_without_disk_space(client, ollama, monkeypatch):
    monkeypatch.setattr(store_module, "_free_disk", lambda: 6 * 10**9)
    answer = client.post("/api/models/downloads", json={"model": "single:latest"})
    assert answer.status_code >= 400 and "disk space" in answer.text and ollama.pulled == []


def test_a_changed_page_is_reported(client, container):
    container.store._library = OllamaLibrary(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<p>New</p>"))
    )
    answer = client.get("/api/models/library")
    assert answer.status_code == 502 and "could not be read" in answer.text


def model_id(client, ref):
    return next(m["id"] for m in client.get("/api/models").json()["models"] if m["model_ref"] == ref)


def test_deleting_moves_roles_to_another_model(client, container, ollama):
    small, other = model_id(client, "small:8b"), model_id(client, "other:1b")
    client.put("/api/models/roles/default", json={"model_id": small})
    client.put("/api/models/roles/backend_engineer", json={"model_id": small})
    assert client.delete(f"/api/models/{small}").status_code == 204
    assert ollama.deleted == ["small:8b"]
    assert container.models.for_role("default").id == other
    with container.db.session() as s:
        assert s.get(RoleModel, "backend_engineer") is None


def test_a_model_at_work_is_not_deleted(client, container, ollama):
    small, other = model_id(client, "small:8b"), model_id(client, "other:1b")
    client.put("/api/models/roles/default", json={"model_id": small})
    with container.scheduler.slot("other:1b", "x", 1, lambda: False):
        assert client.delete(f"/api/models/{other}").status_code == 409
    with container.db.session() as s:
        s.add(project := Project(name="P", slug="p"))
        s.flush()
        s.add(Workflow(project_id=project.id, request="r", status="RUNNING", stage="plan"))
    assert client.delete(f"/api/models/{small}").status_code == 409
    assert ollama.deleted == []
    assert client.delete(f"/api/models/{other}").status_code == 204  # nobody uses this one
