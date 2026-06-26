# Pipeline Web Dashboard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A local web page that visualizes an OpenMontage production run (stages, artifacts, assets, cost, reviewer findings) and lets the user approve/reject at human checkpoints.

**Architecture:** A thin FastAPI server reads the JSON the agent already writes to `pipelines/<id>/checkpoint_*.json` (each checkpoint inlines its canonical artifact, review, cost, and approval flags) and serves it to a single-file Alpine.js SPA that polls every ~1.5s. Approve/reject writes a small signal file the agent reads at its checkpoint. The agent and its 546 skills / 115 tools are untouched except one paragraph added to `checkpoint-protocol.md`.

**Tech Stack:** Python 3 + FastAPI 0.111 + uvicorn 0.30 (already installed), Alpine.js 3 via CDN (no build step), pytest.

## Global Constraints

- Server binds `127.0.0.1` only — local, single-user, no auth.
- The read layer (`webui/state.py`) MUST tolerate partial/mid-write JSON: one bad file degrades that stage to `status: "unknown"` and never raises. Do NOT call `lib.checkpoint.read_checkpoint` (it validates-and-raises); read raw JSON.
- Stage ordering comes from `lib.checkpoint.get_pipeline_stages(pipeline_type)`, never a hardcoded list. Any checkpoint whose stage is not in that order is appended (never dropped).
- The canonical artifact for a stage is `lib.checkpoint.CANONICAL_STAGE_ARTIFACTS[stage]`, read from the checkpoint's `artifacts` dict.
- No new dependency beyond what is installed. FastAPI/uvicorn already present; declare them in `requirements.txt` if missing.
- View-only except the single `POST /approve` write. No artifact editing.

---

### Task 1: Read/assembly layer (`webui/state.py`)

**Files:**
- Create: `webui/__init__.py` (empty)
- Create: `webui/state.py`
- Test: `tests/webui/test_state.py`

**Interfaces:**
- Consumes: `lib.checkpoint.get_pipeline_stages(pipeline_type: str|None) -> list[str]`, `lib.checkpoint.CANONICAL_STAGE_ARTIFACTS: dict[str,str]`.
- Produces:
  - `list_projects(pipelines_root: Path) -> list[dict]` — each `{project_id, pipeline_type, overall_status, current_stage, updated_at}`.
  - `load_project(pipelines_root: Path, projects_root: Path, project_id: str) -> dict | None` — the full `ProjectState` (see spec §"ProjectState shape"). `None` if no run dir.
  - `write_approval(pipelines_root: Path, project_id: str, stage: str, decision: str, notes: str, ts: str) -> Path` — writes `pipelines/<id>/approval_<stage>.json`.

- [ ] **Step 1: Write the failing test**

Create `tests/webui/test_state.py`:

```python
import json
from pathlib import Path

from webui import state


def _cp(pipelines: Path, project_id: str, stage: str, status: str, **extra):
    pdir = pipelines / project_id
    pdir.mkdir(parents=True, exist_ok=True)
    cp = {
        "project_id": project_id,
        "pipeline_type": "__test__",  # unknown manifest -> deterministic STAGES fallback
        "stage": stage,
        "status": status,
        "artifacts": {},
    }
    cp.update(extra)
    (pdir / f"checkpoint_{stage}.json").write_text(json.dumps(cp))


def test_load_project_assembles_ordered_stages(tmp_path):
    pipelines, projects = tmp_path / "pipelines", tmp_path / "projects"
    _cp(pipelines, "demo", "research", "completed",
        artifacts={"research_brief": {"topic": "x"}})
    _cp(pipelines, "demo", "script", "awaiting_human",
        human_approval_required=True,
        artifacts={"script": {"title": "T"}},
        cost_snapshot={"spent_usd": 1.5})

    st = state.load_project(pipelines, projects, "demo")
    assert st is not None
    assert st["project_id"] == "demo"
    assert st["pipeline_type"] == "__test__"
    assert st["overall_status"] == "awaiting_human"

    names = [s["name"] for s in st["stages"]]
    assert names.index("research") < names.index("script")

    research = next(s for s in st["stages"] if s["name"] == "research")
    assert research["status"] == "completed"
    assert research["artifact"] == {"topic": "x"}

    script = next(s for s in st["stages"] if s["name"] == "script")
    assert script["status"] == "awaiting_human"
    assert script["artifact"] == {"title": "T"}
    assert script["cost_snapshot"] == {"spent_usd": 1.5}

    proposal = next(s for s in st["stages"] if s["name"] == "proposal")
    assert proposal["status"] == "pending"

    # first non-completed stage in canonical order is proposal
    assert st["current_stage"] == "proposal"


def test_unknown_project_returns_none(tmp_path):
    assert state.load_project(tmp_path / "pipelines", tmp_path / "projects", "nope") is None


def test_malformed_checkpoint_degrades_to_unknown(tmp_path):
    pipelines = tmp_path / "pipelines"
    (pipelines / "demo").mkdir(parents=True)
    (pipelines / "demo" / "checkpoint_script.json").write_text("{ not valid json")
    st = state.load_project(pipelines, tmp_path / "projects", "demo")
    script = next(s for s in st["stages"] if s["name"] == "script")
    assert script["status"] == "unknown"


def test_write_approval_writes_signal_file(tmp_path):
    pipelines = tmp_path / "pipelines"
    (pipelines / "demo").mkdir(parents=True)
    p = state.write_approval(pipelines, "demo", "script", "approve", "lgtm",
                             "2026-06-26T00:00:00Z")
    assert p.name == "approval_script.json"
    assert json.loads(p.read_text()) == {
        "decision": "approve", "notes": "lgtm", "ts": "2026-06-26T00:00:00Z"}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/webui/test_state.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'webui'`.

- [ ] **Step 3: Write minimal implementation**

Create `webui/__init__.py` (empty file).

Create `webui/state.py`:

```python
"""Read/assembly layer for the pipeline dashboard.

Reads the JSON the agent writes (pipelines/<id>/checkpoint_*.json, decision_log.json)
and the asset files under projects/<id>/assets/, and assembles a single
JSON-serializable ProjectState. Tolerant of partial/mid-write files: a bad file
degrades that stage to status "unknown" and never raises.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from lib.checkpoint import CANONICAL_STAGE_ARTIFACTS, get_pipeline_stages

_IMAGE = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_VIDEO = {".mp4", ".mov", ".webm"}
_AUDIO = {".mp3", ".wav", ".m4a"}
_ASSET_EXTS = _IMAGE | _VIDEO | _AUDIO | {".srt"}

_COMPLETED = {"completed"}


def _kind(ext: str) -> str:
    if ext in _IMAGE:
        return "image"
    if ext in _VIDEO:
        return "video"
    if ext in _AUDIO:
        return "audio"
    return "file"


def _read_json(path: Path) -> dict | None:
    """Read a JSON object, returning None on missing/malformed/non-object."""
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _stage_of(cp_file: Path) -> str:
    return cp_file.name[len("checkpoint_"):-len(".json")]


def list_projects(pipelines_root: Path) -> list[dict]:
    out: list[dict] = []
    if not pipelines_root.exists():
        return out
    for d in sorted(p for p in pipelines_root.iterdir() if p.is_dir()):
        cps = sorted(d.glob("checkpoint_*.json"), key=lambda p: p.stat().st_mtime)
        if not cps:
            continue
        latest = _read_json(cps[-1]) or {}
        out.append({
            "project_id": d.name,
            "pipeline_type": latest.get("pipeline_type"),
            "overall_status": latest.get("status"),
            "current_stage": latest.get("stage"),
            "updated_at": cps[-1].stat().st_mtime,
        })
    return out


def load_project(pipelines_root: Path, projects_root: Path,
                 project_id: str) -> dict | None:
    proj_dir = pipelines_root / project_id
    if not proj_dir.is_dir():
        return None

    cp_files = list(proj_dir.glob("checkpoint_*.json"))
    checkpoints: dict[str, dict] = {}
    bad: set[str] = set()
    for f in cp_files:
        stage = _stage_of(f)
        data = _read_json(f)
        if data is None:
            bad.add(stage)
        else:
            checkpoints[stage] = data

    pipeline_type = next(
        (c.get("pipeline_type") for c in checkpoints.values() if c.get("pipeline_type")),
        None,
    )
    ordered = get_pipeline_stages(pipeline_type)
    extras = sorted((set(checkpoints) | bad) - set(ordered))
    all_names = ordered + extras

    stages: list[dict] = []
    for name in all_names:
        if name in bad:
            stages.append({"name": name, "status": "unknown"})
            continue
        cp = checkpoints.get(name)
        if cp is None:
            stages.append({"name": name, "status": "pending"})
            continue
        canonical = CANONICAL_STAGE_ARTIFACTS.get(name)
        artifact = (cp.get("artifacts") or {}).get(canonical) if canonical else None
        stages.append({
            "name": name,
            "status": cp.get("status", "unknown"),
            "human_approval_required": cp.get("human_approval_required", False),
            "human_approved": cp.get("human_approved", False),
            "artifact": artifact,
            "review": cp.get("review"),
            "cost_snapshot": cp.get("cost_snapshot"),
            "error": cp.get("error"),
        })

    current_stage = next(
        (s["name"] for s in stages if s["status"] not in _COMPLETED), None)

    latest = None
    if cp_files:
        latest = checkpoints.get(
            _stage_of(max(cp_files, key=lambda p: p.stat().st_mtime)))
    overall = (latest or {}).get("status", "unknown")

    decisions = (_read_json(proj_dir / "decision_log.json") or {}).get("decisions", [])

    assets: list[dict] = []
    assets_dir = projects_root / project_id / "assets"
    if assets_dir.exists():
        base = projects_root / project_id
        for f in sorted(assets_dir.rglob("*")):
            if f.is_file() and f.suffix.lower() in _ASSET_EXTS:
                rel = f.relative_to(base).as_posix()
                assets.append({
                    "kind": _kind(f.suffix.lower()),
                    "path": rel,
                    "url": f"/media/{project_id}/{rel}",
                })

    blocker = (latest or {}).get("error") if (
        overall == "failed" or (latest or {}).get("error")) else None

    return {
        "project_id": project_id,
        "pipeline_type": pipeline_type,
        "style_playbook": (latest or {}).get("style_playbook"),
        "overall_status": overall,
        "current_stage": current_stage,
        "stages": stages,
        "assets": assets,
        "decision_log": decisions,
        "blocker": blocker,
    }


def write_approval(pipelines_root: Path, project_id: str, stage: str,
                   decision: str, notes: str, ts: str) -> Path:
    path = pipelines_root / project_id / f"approval_{stage}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump({"decision": decision, "notes": notes, "ts": ts}, f, indent=2)
    return path
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/webui/test_state.py -v`
Expected: PASS (4 tests).

- [ ] **Step 5: Commit**

```bash
git add webui/__init__.py webui/state.py tests/webui/test_state.py
git commit -m "feat(webui): pipeline dashboard read/assembly layer"
```

---

### Task 2: FastAPI server (`webui/server.py`)

**Files:**
- Create: `webui/server.py`
- Modify: `requirements.txt` (append fastapi/uvicorn only if absent)
- Test: `tests/webui/test_server.py`

**Interfaces:**
- Consumes: `webui.state.list_projects`, `webui.state.load_project`, `webui.state.write_approval`.
- Produces: `app` (FastAPI). Routes: `GET /api/projects`, `GET /api/projects/{id}`, `POST /api/projects/{id}/approve` (body `{stage, decision, notes?}`), static `/media`, SPA at `/`. Reads roots from env `OPENMONTAGE_ROOT` (default = repo root).

- [ ] **Step 1: Write the failing test**

Create `tests/webui/test_server.py`:

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/webui/test_server.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'webui.server'`.

- [ ] **Step 3: Write minimal implementation**

Create `webui/server.py`:

```python
"""FastAPI app for the pipeline dashboard. Local, single-user, no auth."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from webui import state

ROOT = Path(os.environ.get("OPENMONTAGE_ROOT",
                           Path(__file__).resolve().parent.parent))
PIPELINES = ROOT / "pipelines"
PROJECTS = ROOT / "projects"
STATIC = Path(__file__).resolve().parent / "static"

app = FastAPI(title="OpenMontage Pipeline Dashboard")


class Approval(BaseModel):
    stage: str
    decision: str
    notes: str = ""


@app.get("/api/projects")
def api_projects():
    return state.list_projects(PIPELINES)


@app.get("/api/projects/{project_id}")
def api_project(project_id: str):
    st = state.load_project(PIPELINES, PROJECTS, project_id)
    if st is None:
        raise HTTPException(404, "project not found")
    return st


@app.post("/api/projects/{project_id}/approve")
def api_approve(project_id: str, body: Approval):
    st = state.load_project(PIPELINES, PROJECTS, project_id)
    if st is None:
        raise HTTPException(404, "project not found")
    if body.decision not in ("approve", "reject"):
        raise HTTPException(422, "decision must be 'approve' or 'reject'")
    stage = next((s for s in st["stages"] if s["name"] == body.stage), None)
    if stage is None or stage["status"] != "awaiting_human":
        raise HTTPException(409, f"stage {body.stage!r} is not awaiting_human")
    ts = datetime.now(timezone.utc).isoformat()
    state.write_approval(PIPELINES, project_id, body.stage,
                         body.decision, body.notes, ts)
    return {"ok": True, "ts": ts}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


# Serve generated assets: /media/<project_id>/assets/... -> projects/<project_id>/assets/...
# check_dir=False so the server starts even before any project exists.
app.mount("/media", StaticFiles(directory=str(PROJECTS), check_dir=False), name="media")
```

Then ensure `requirements.txt` declares the deps (already installed; declare for reproducibility). Check first:

```bash
grep -qi '^fastapi' requirements.txt || printf 'fastapi>=0.111\nuvicorn>=0.30\n' >> requirements.txt
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python -m pytest tests/webui/test_server.py -v`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add webui/server.py tests/webui/test_server.py requirements.txt
git commit -m "feat(webui): FastAPI server (projects, approve, media)"
```

---

### Task 3: SPA + README (`webui/static/index.html`, `webui/README.md`)

**Files:**
- Create: `webui/static/index.html`
- Create: `webui/README.md`

**Interfaces:**
- Consumes: the JSON API from Task 2 (`/api/projects`, `/api/projects/{id}`, `POST /api/projects/{id}/approve`, `/media/...`).
- Produces: the user-facing dashboard (no programmatic consumers).

- [ ] **Step 1: Create the SPA**

Create `webui/static/index.html`:

```html
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>OpenMontage — Pipeline Dashboard</title>
<script defer src="https://cdn.jsdelivr.net/npm/alpinejs@3.x.x/dist/cdn.min.js"></script>
<style>
  :root { color-scheme: dark; --bg:#0f1115; --panel:#181b22; --line:#262b36; --txt:#e6e9ef;
          --mut:#8b93a3; --ok:#3fb950; --run:#3b82f6; --wait:#d29922; --fail:#f85149; --pend:#3a4150; }
  * { box-sizing:border-box; }
  body { margin:0; font:14px/1.5 system-ui,sans-serif; background:var(--bg); color:var(--txt); }
  header { padding:14px 20px; border-bottom:1px solid var(--line); display:flex; gap:16px; align-items:center; }
  select { background:var(--panel); color:var(--txt); border:1px solid var(--line); border-radius:6px; padding:6px 10px; }
  .badge { padding:2px 10px; border-radius:999px; font-size:12px; text-transform:capitalize; }
  .b-completed{background:rgba(63,185,80,.15);color:var(--ok)} .b-in_progress{background:rgba(59,130,246,.15);color:var(--run)}
  .b-awaiting_human{background:rgba(210,153,34,.15);color:var(--wait)} .b-failed{background:rgba(248,81,73,.15);color:var(--fail)}
  .b-pending,.b-unknown{background:rgba(58,65,80,.3);color:var(--mut)}
  main { display:grid; grid-template-columns:1fr 1.4fr; gap:16px; padding:20px; }
  .panel { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:16px; }
  .stepper { display:flex; flex-wrap:wrap; gap:8px; }
  .step { padding:8px 12px; border-radius:8px; border:1px solid var(--line); cursor:pointer; }
  .step.sel { outline:2px solid var(--run); }
  .dot { display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:6px; }
  .d-completed{background:var(--ok)} .d-in_progress{background:var(--run)} .d-awaiting_human{background:var(--wait)}
  .d-failed{background:var(--fail)} .d-pending,.d-unknown{background:var(--pend)}
  pre { background:#0c0e13; border:1px solid var(--line); border-radius:8px; padding:12px; overflow:auto; max-height:360px; }
  .assets { display:grid; grid-template-columns:repeat(auto-fill,minmax(120px,1fr)); gap:10px; }
  .assets img,.assets video { width:100%; border-radius:8px; border:1px solid var(--line); }
  button { background:var(--run); color:#fff; border:0; border-radius:6px; padding:8px 14px; cursor:pointer; }
  button.reject { background:var(--fail); }
  textarea { width:100%; background:#0c0e13; color:var(--txt); border:1px solid var(--line); border-radius:6px; padding:8px; }
  .blocker { border:1px solid var(--fail); background:rgba(248,81,73,.08); border-radius:8px; padding:12px; margin:16px 20px; }
  .mut{color:var(--mut)} h3{margin:0 0 10px}
</style>
</head>
<body x-data="dash()" x-init="init()">
<header>
  <strong>OpenMontage</strong>
  <select x-model="selected" @change="loadProject()">
    <option value="" disabled>Select a production…</option>
    <template x-for="p in projects" :key="p.project_id">
      <option :value="p.project_id" x-text="p.project_id + ' — ' + (p.overall_status||'?')"></option>
    </template>
  </select>
  <template x-if="state">
    <span><span class="mut" x-text="state.pipeline_type"></span>
      <span class="badge" :class="'b-'+state.overall_status" x-text="state.overall_status"></span></span>
  </template>
</header>

<template x-if="state && state.blocker">
  <div class="blocker"><strong>Blocker:</strong> <span x-text="state.blocker"></span></div>
</template>

<main x-show="state">
  <section class="panel">
    <h3>Stages</h3>
    <div class="stepper">
      <template x-for="s in state.stages" :key="s.name">
        <div class="step" :class="sel===s.name && 'sel'" @click="sel=s.name">
          <span class="dot" :class="'d-'+s.status"></span><span x-text="s.name"></span>
        </div>
      </template>
    </div>

    <template x-if="current && current.status==='awaiting_human'">
      <div style="margin-top:16px">
        <h3>Approval needed: <span x-text="current.name"></span></h3>
        <textarea x-model="notes" rows="2" placeholder="Notes / change requests…"></textarea>
        <div style="margin-top:8px; display:flex; gap:8px">
          <button @click="approve('approve')">Approve</button>
          <button class="reject" @click="approve('reject')">Request changes</button>
        </div>
        <p class="mut" x-show="msg" x-text="msg"></p>
      </div>
    </template>

    <template x-if="state.decision_log && state.decision_log.length">
      <div style="margin-top:16px">
        <h3>Decisions</h3>
        <pre x-text="JSON.stringify(state.decision_log, null, 2)"></pre>
      </div>
    </template>
  </section>

  <section class="panel">
    <h3>Stage detail <span class="mut" x-text="current ? '· '+current.name : ''"></span></h3>
    <template x-if="current">
      <div>
        <template x-if="current.cost_snapshot">
          <p class="mut">Cost: <span x-text="JSON.stringify(current.cost_snapshot)"></span></p>
        </template>
        <template x-if="current.review">
          <div><strong>Review</strong><pre x-text="JSON.stringify(current.review, null, 2)"></pre></div>
        </template>
        <strong>Artifact</strong>
        <pre x-text="current.artifact ? JSON.stringify(current.artifact, null, 2) : '(none yet)'"></pre>
      </div>
    </template>

    <h3 style="margin-top:16px">Assets</h3>
    <div class="assets">
      <template x-for="a in state.assets" :key="a.url">
        <div>
          <template x-if="a.kind==='image'"><img :src="a.url" :alt="a.path" loading="lazy"></template>
          <template x-if="a.kind==='video'"><video :src="a.url" controls muted></video></template>
          <template x-if="a.kind==='audio'"><audio :src="a.url" controls style="width:100%"></audio></template>
          <template x-if="a.kind==='file'"><a :href="a.url" x-text="a.path" class="mut"></a></template>
        </div>
      </template>
      <template x-if="!state.assets.length"><p class="mut">No assets yet.</p></template>
    </div>
  </section>
</main>

<p x-show="!state" class="mut" style="padding:20px">
  No production selected. Start one in Claude Code, then pick it above.</p>

<script>
function dash(){
  return {
    projects:[], selected:'', state:null, sel:'', notes:'', msg:'', timer:null,
    get current(){ return this.state ? this.state.stages.find(s=>s.name===this.sel) : null; },
    async init(){ await this.loadList(); setInterval(()=>this.loadList(), 5000); },
    async loadList(){ try{ this.projects = await (await fetch('/api/projects')).json(); }catch(e){} },
    async loadProject(){
      if(!this.selected) return;
      clearInterval(this.timer);
      await this.refresh();
      this.timer = setInterval(()=>this.refresh(), 1500);
    },
    async refresh(){
      try{
        const r = await fetch('/api/projects/'+encodeURIComponent(this.selected));
        if(!r.ok) return;
        this.state = await r.json();
        if(!this.sel || !this.state.stages.find(s=>s.name===this.sel))
          this.sel = this.state.current_stage || (this.state.stages[0]&&this.state.stages[0].name) || '';
      }catch(e){}
    },
    async approve(decision){
      this.msg='';
      const r = await fetch('/api/projects/'+encodeURIComponent(this.selected)+'/approve',{
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({stage:this.sel, decision, notes:this.notes})
      });
      this.msg = r.ok ? ('Sent: '+decision) : ('Error '+r.status);
      this.notes='';
      this.refresh();
    }
  };
}
</script>
</body>
</html>
```

- [ ] **Step 2: Create the README**

Create `webui/README.md`:

````markdown
# OpenMontage Pipeline Dashboard (v1)

Local web visualization of a production run. Read-only over the JSON the agent
writes to `pipelines/` and `projects/`, plus Approve / Request-changes at human
checkpoints.

## Run

```bash
python -m uvicorn webui.server:app --host 127.0.0.1 --port 8765
# open http://127.0.0.1:8765
```

Pick a production from the dropdown (any run with `pipelines/<id>/checkpoint_*.json`).
The page polls every ~1.5s.

## Approval

At an `awaiting_human` stage, Approve / Request-changes writes
`pipelines/<id>/approval_<stage>.json`. The agent picks this up at its checkpoint
(see `skills/meta/checkpoint-protocol.md`, Step 5). You can still approve in chat.

## Scope

v1 is observability + approval. Launching a production from the web (headless)
is Phase 2.
````

- [ ] **Step 3: Manual smoke test**

```bash
# create a tiny fake run so there is something to see
mkdir -p pipelines/smoke
python - <<'PY'
import json, pathlib
p = pathlib.Path("pipelines/smoke/checkpoint_script.json")
p.write_text(json.dumps({"project_id":"smoke","pipeline_type":"__test__","stage":"script",
  "status":"awaiting_human","human_approval_required":True,
  "artifacts":{"script":{"title":"Smoke","sections":[]}}}))
PY
python -m uvicorn webui.server:app --host 127.0.0.1 --port 8765 &
sleep 2
curl -s http://127.0.0.1:8765/api/projects | python -m json.tool
curl -s http://127.0.0.1:8765/api/projects/smoke | python -m json.tool
kill %1
rm -rf pipelines/smoke
```

Expected: `/api/projects` lists `smoke`; `/api/projects/smoke` shows `script` as `awaiting_human` with the inlined artifact. (Optionally open the URL in a browser and confirm the stepper + approval bar render.)

- [ ] **Step 4: Commit**

```bash
git add webui/static/index.html webui/README.md
git commit -m "feat(webui): dashboard SPA + run instructions"
```

---

### Task 4: Wire web approval into the checkpoint protocol

**Files:**
- Modify: `skills/meta/checkpoint-protocol.md` (inside `### Step 5: Human Approval (If Required)`, after the "Wait for human response" list ending at the `Abort` bullet)

**Interfaces:**
- Consumes: the `approval_<stage>.json` signal written by `webui.state.write_approval` (Task 1).
- Produces: agent behavior — at `awaiting_human`, accept the web signal as equivalent to chat approval.

- [ ] **Step 1: Add the web-approval paragraph**

In `skills/meta/checkpoint-protocol.md`, immediately after this existing line (the `Abort` bullet, ~line 103):

```
   - **Abort** → stop the pipeline
```

insert a new sub-item:

```

   When the dashboard web UI is running, the human may respond from there
   instead of in chat. At an `awaiting_human` checkpoint, watch for an approval
   signal file at `pipelines/<project_id>/approval_<stage>.json` (use the Monitor
   tool to block until it appears, or check for it each time you resume). Its
   shape is `{"decision": "approve"|"reject", "notes": "...", "ts": "..."}`.
   Treat `decision == "approve"` exactly like a chat **Approved**, and
   `decision == "reject"` like a **Revision requested** with `notes` as the
   feedback. The web signal and chat approval are interchangeable — accept
   whichever arrives first; delete or ignore the signal file once consumed.
```

- [ ] **Step 2: Verify the edit reads cleanly**

Run: `grep -n "approval_<stage>.json" skills/meta/checkpoint-protocol.md`
Expected: one match inside Step 5. Re-read the surrounding lines to confirm the numbered/bulleted structure still parses.

- [ ] **Step 3: Commit**

```bash
git add skills/meta/checkpoint-protocol.md
git commit -m "docs(checkpoint-protocol): accept web approval signal"
```

---

## Self-Review

**1. Spec coverage:**
- Read layer over checkpoints/artifacts/decision_log/assets → Task 1 (`state.py`). ✓
- API (`/api/projects`, `/api/projects/{id}`, `POST /approve`, static media) → Task 2. ✓
- UI: project picker, stage stepper, stage detail (artifact/review/cost), asset gallery, approval bar, blocker banner → Task 3 (`index.html`). ✓
- Approval protocol (write `approval_<stage>.json`, 409 when not awaiting) → Task 1 `write_approval` + Task 2 endpoint; agent side → Task 4. ✓
- Error handling: malformed JSON → `unknown` (Task 1 test), missing project → 404 (Task 2 test), approve when not awaiting → 409 (Task 2 test), missing assets → empty list (Task 1), no auth / 127.0.0.1 → Task 2 + README. ✓
- Testing: `test_state.py` + `test_server.py` → Tasks 1–2. ✓
- Out of scope (headless launch, SSE, React, auth) → not implemented, noted in README. ✓
- Stage ordering from `get_pipeline_stages`, artifact from `CANONICAL_STAGE_ARTIFACTS`, tolerate partial files → Global Constraints, enforced in Task 1. ✓

**2. Placeholder scan:** No "TBD"/"add error handling"/"write tests for the above" — all steps carry concrete code and commands. ✓

**3. Type consistency:** `list_projects`/`load_project`/`write_approval` signatures match between Task 1 (definition), Task 2 (calls), and tests. `Approval` model fields (`stage`, `decision`, `notes`) match the frontend POST body and the `write_approval` call. Asset `url` prefix `/media/...` matches the Task 2 `app.mount("/media", ...)`. `OPENMONTAGE_ROOT` env used in both `server.py` and `test_server.py`. ✓
