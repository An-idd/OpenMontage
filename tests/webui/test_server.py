import importlib
import json
from pathlib import Path

from fastapi.testclient import TestClient


def _cp(root: Path, project_id: str, stage: str, status: str, **extra):
    pdir = root / "pipelines" / project_id
    pdir.mkdir(parents=True, exist_ok=True)
    cp = {"project_id": project_id, "pipeline_type": "__test__",
          "stage": stage, "status": status, "artifacts": {}}
    cp.update(extra)
    (pdir / f"checkpoint_{stage}.json").write_text(json.dumps(cp))


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENMONTAGE_ROOT", str(tmp_path))
    import webui.server as server
    importlib.reload(server)
    return TestClient(server.app)


def test_list_and_get_project(tmp_path, monkeypatch):
    _cp(tmp_path, "demo", "script", "awaiting_human",
        human_approval_required=True, artifacts={"script": {"title": "T"}})
    client = _client(tmp_path, monkeypatch)
    assert any(p["project_id"] == "demo" for p in client.get("/api/projects").json())
    st = client.get("/api/projects/demo").json()
    assert st["overall_status"] == "awaiting_human"


def test_approve_writes_signal_when_awaiting(tmp_path, monkeypatch):
    _cp(tmp_path, "demo", "script", "awaiting_human",
        human_approval_required=True, artifacts={"script": {"title": "T"}})
    client = _client(tmp_path, monkeypatch)
    r = client.post("/api/projects/demo/approve",
                    json={"stage": "script", "decision": "approve", "notes": "go"})
    assert r.status_code == 200
    sig = tmp_path / "pipelines" / "demo" / "approval_script.json"
    assert json.loads(sig.read_text())["decision"] == "approve"


def test_approve_409_when_not_awaiting(tmp_path, monkeypatch):
    _cp(tmp_path, "demo", "script", "completed", artifacts={"script": {"title": "T"}})
    client = _client(tmp_path, monkeypatch)
    r = client.post("/api/projects/demo/approve",
                    json={"stage": "script", "decision": "approve"})
    assert r.status_code == 409


def test_approve_422_when_decision_invalid(tmp_path, monkeypatch):
    _cp(tmp_path, "demo", "script", "awaiting_human",
        human_approval_required=True, artifacts={"script": {"title": "T"}})
    client = _client(tmp_path, monkeypatch)
    r = client.post("/api/projects/demo/approve",
                    json={"stage": "script", "decision": "bad"})
    assert r.status_code == 422


def test_approve_404_when_project_missing(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    r = client.post("/api/projects/nope/approve",
                    json={"stage": "script", "decision": "approve"})
    assert r.status_code == 404
