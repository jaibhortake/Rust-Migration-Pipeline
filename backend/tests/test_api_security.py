"""What a hostile web page, a wrong host name or a huge request can do, and the job life cycle over HTTP."""

import asyncio
import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from test_knowledge import SRC, answer

from app import db, main
from app.config import Settings, config_problems
from app.llm.client import LLMError


@pytest.fixture
def client():
    main.login_limiter.hits.clear()
    with TestClient(main.app) as c:
        c.post("/api/login", json={"username": "admin", "password": "test-password"})
        yield c


@pytest.fixture
def pid(client):
    r = client.post("/api/projects", json={"name": "demo", "language": "python", "files": SRC})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_other_host_names_are_refused(client):
    assert client.get("/api/health", headers={"host": "evil.example"}).status_code == 400
    assert client.get("/api/health", headers={"host": "localhost:8280"}).status_code == 200


def test_cross_site_requests_are_refused(client, pid):
    for origin in ("https://evil.example", "null", "https://localhost.evil.example", "file://"):
        assert client.delete(f"/api/projects/{pid}", headers={"origin": origin}).status_code == 403, origin
    assert client.delete(f"/api/projects/{pid}", headers={"origin": "http://localhost:5280"}).status_code == 200


def test_cross_site_websocket_is_refused(client):
    with pytest.raises(WebSocketDisconnect) as e, client.websocket_connect("/api/jobs/x/ws", headers={"origin": "https://evil.example"}):
        pass
    assert e.value.code == 4403


def test_oversized_requests_are_refused_with_and_without_a_length(client):
    big = b"x" * (main.settings.max_upload_bytes * 2 + 200_000)
    assert client.post("/api/projects", content=big).status_code == 413

    def chunks():
        for i in range(0, len(big), 500_000):
            yield big[i : i + 500_000]

    assert client.post("/api/projects", content=chunks(), headers={"content-type": "application/json"}).status_code == 413


def test_security_headers_and_unknown_api_paths(client):
    r = client.get("/api/health")
    assert r.headers["x-frame-options"] == "DENY" and "default-src 'self'" in r.headers["content-security-policy"]
    assert client.get("/api/nope").status_code == 404
    assert client.get("/openapi.json").headers["content-type"].startswith(("text/html", "application/json"))


def test_settings_never_contain_a_key(client, monkeypatch):
    monkeypatch.setattr(main.settings, "azure_openai_api_key", "very-secret")
    monkeypatch.setattr(main.settings, "azure_openai_endpoint", "https://x.openai.azure.com")
    r = client.get("/api/settings")
    assert "very-secret" not in r.text and next(p for p in r.json()["providers"] if p["id"] == "azure")["configured"]


def test_unsafe_configuration_is_reported():
    assert config_problems(Settings(_env_file=None, admin_password="x", session_secret="short"))
    assert config_problems(Settings(_env_file=None, admin_password="", azure_openai_api_key="k", azure_openai_endpoint="http://x"))


def test_mappings_are_validated(client, pid):
    m = client.get(f"/api/projects/{pid}").json()["mappings"]
    assert client.put(f"/api/projects/{pid}/mappings", json=m).status_code == 200
    bad = {**m, "libraries": [{"source": "x", "target": "y", "kind": "crate", "crates": ["evil-crate"]}]}
    assert client.put(f"/api/projects/{pid}/mappings", json=bad).status_code == 422
    assert client.put(f"/api/projects/{pid}/mappings", json={**m, "types": [{"nonsense": 1}]}).status_code == 422


def test_folder_upload_and_damaged_zip(client):
    files = [("files", ("proj/main.py", b"print(input())\n")), ("files", ("proj/node_modules/a.py", b"x")), ("files", ("proj/lib/u.py", b"X = 1\n"))]
    r = client.post("/api/projects/upload", files=files)
    assert set(client.get(f"/api/projects/{r.json()['id']}").json()["files"]) == {"main.py", "lib/u.py"}
    assert client.post("/api/projects/upload", files={"files": ("a.zip", b"PK\x03\x04 broken")}).status_code == 422
    assert client.post("/api/projects/upload", files={"files": ("../x.py", b"x")}).status_code in (200, 422)


def wait(cond, client):
    async def loop():
        for _ in range(200):
            if cond():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("timed out")

    client.portal.call(loop)


def test_graph_impact_and_enrichment(client, pid, monkeypatch):
    g = client.get(f"/api/projects/{pid}/graph").json()
    assert any(n["id"] == "fn:store.Store.put" for n in g["nodes"])
    assert "MERGE" in client.get(f"/api/projects/{pid}/graph?format=cypher").text
    assert "fn:m_main.load" in client.get(f"/api/projects/{pid}/impact?node=fn:store.Store.put").json()["affects"]
    assert client.get(f"/api/projects/{pid}/impact?node=nope").status_code == 404

    async def fake(messages, usage=None, **_k):
        return answer(messages[-1]["content"], decision={"question": "map?", "options": ["HashMap", "BTreeMap"], "default": "HashMap"})

    monkeypatch.setattr(main, "chat", fake)
    assert client.post(f"/api/projects/{pid}/enrich").status_code == 200
    wait(lambda: pid not in main.ENRICHING and db.get_project(pid)["enrichment"], client)
    node = f"/api/projects/{pid}/enrichment/fn:store.Store.put"
    assert client.patch(node, json={"choice": "other"}).status_code == 422
    assert client.patch(node, json={"choice": "BTreeMap", "target": "ordered"}).json()["origin"] == "human"
    plan = client.get(f"/api/projects/{pid}/plan").json()
    assert any(d.get("choice") == "BTreeMap" for d in plan["decisions"])
    assert client.get(f"/api/projects/{pid}/plan?format=csv").text.startswith("type,id,parent")

    async def down(*_a, **_k):
        raise LLMError("no key")

    monkeypatch.setattr(main, "chat", down)
    client.post(f"/api/projects/{pid}/enrich?force=true")
    wait(lambda: pid not in main.ENRICHING and "problem" in db.get_project(pid)["enrichment"]["stats"], client)
    assert db.get_project(pid)["enrichment"]["nodes"]["fn:store.Store.put"]["target"] == "ordered"


RESULT = {
    "status": "partial",
    "files": {"Cargo.toml": "", "src/main.rs": "fn main() {}\n"},
    "original_files": SRC,
    "tests": [{"stdin": "a 1\n", "expected": "0\n", "origin": "llm"}],
    "evidence": {"tests_passed": 0, "tests_total": 1, "rejected": 3},
}


def test_job_life_cycle_download_and_sign_off(client, pid, monkeypatch):
    async def fake(project, mappings, emit, resume=None, on_checkpoint=None, enrichment=None):
        await emit("translate", "ok", {})
        await emit("done", "partial", {"message": "x"})
        assert db.get_job(next(iter(main.LIVE)))["result"] is None  # not announced before it is stored
        return RESULT

    monkeypatch.setattr(main, "run_migration", fake)
    jid = client.post(f"/api/projects/{pid}/migrate").json()["id"]
    with client.websocket_connect(f"/api/jobs/{jid}/ws") as ws:
        events = [ws.receive_json()]
        while events[-1]["stage"] != "done":
            events.append(ws.receive_json())
        job = client.get(f"/api/jobs/{jid}").json()  # a client that reloads on "done" finds the result
    assert job["status"] == "partial" and job["result"] and jid not in main.LIVE
    assert [e["stage"] for e in job["events"]] == ["translate", "done"]

    url = f"/api/jobs/{jid}/signoff"
    assert client.post(url, json={"decision": "approved", "reviewer": "Sam"}).status_code == 422
    assert client.post(url, json={"decision": "approved", "reviewer": "Sam", "note": "known difference"}).status_code == 200
    z = zipfile.ZipFile(io.BytesIO(client.get(f"/api/jobs/{jid}/download").content))
    assert {"migrated/docs/signoff.json", "migrated/tests/golden.rs", "migrated/tests/cases/000/stdin"} <= set(z.namelist())
    report = client.get(f"/api/jobs/{jid}/report").text
    assert "Approved by Sam" in report and "Error exits compared" in report


def test_a_running_job_can_be_cancelled_and_only_one_runs_per_project(client, pid, monkeypatch):
    async def hang(*_a, **_k):
        await asyncio.sleep(60)

    monkeypatch.setattr(main, "run_migration", hang)
    jid = client.post(f"/api/projects/{pid}/migrate").json()["id"]
    assert client.post(f"/api/projects/{pid}/migrate").status_code == 409
    assert client.post(f"/api/projects/{pid}/enrich").status_code == 409
    assert client.delete(f"/api/projects/{pid}").status_code == 409
    assert client.post(f"/api/jobs/{jid}/cancel").status_code == 200
    wait(lambda: jid not in main.LIVE, client)
    job = client.get(f"/api/jobs/{jid}").json()
    assert job["status"] == "cancelled" and json.dumps(job["events"][-1]).count("stopped by the user") == 1
    assert client.post(f"/api/jobs/{jid}/cancel").status_code == 409


def test_a_crash_is_recorded_without_internal_details(client, pid, monkeypatch):
    async def crash(*_a, **_k):
        raise RuntimeError("/secret/path")

    monkeypatch.setattr(main, "run_migration", crash)
    jid = client.post(f"/api/projects/{pid}/migrate").json()["id"]
    wait(lambda: jid not in main.LIVE, client)
    job = client.get(f"/api/jobs/{jid}").json()
    assert job["status"] == "failed" and "/secret" not in json.dumps(job)


def test_the_example_configuration_is_valid_and_holds_no_values_for_secrets():
    s = Settings(_env_file=main.ROOT / ".env.example")
    assert not s.azure_openai_api_key and not s.azure_openai_endpoint and not s.anthropic_api_key
    assert s.azure_openai_effort == "medium" and s.llm_providers == Settings.model_fields["llm_providers"].default
