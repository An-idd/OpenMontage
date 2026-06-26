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
# Note: this exposes the whole projects/<id>/ tree (assets, renders, artifacts) as
# web-readable. Acceptable for a 127.0.0.1 single-user tool; StaticFiles blocks ../ traversal.
app.mount("/media", StaticFiles(directory=str(PROJECTS), check_dir=False), name="media")
