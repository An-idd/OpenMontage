"""Read/assembly layer for the pipeline dashboard.

Reads the JSON the agent writes (pipelines/<id>/checkpoint_*.json, decision_log.json)
and the asset files under projects/<id>/assets/, and assembles a single
JSON-serializable ProjectState. Tolerant of partial/mid-write files: a bad file
degrades that stage to status "unknown" and never raises.
"""

from __future__ import annotations

import json
from pathlib import Path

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
        status_by_stage = {
            _stage_of(f): (_read_json(f) or {}).get("status", "unknown") for f in cps
        }
        ordered = get_pipeline_stages(latest.get("pipeline_type"))
        all_names = ordered + sorted(set(status_by_stage) - set(ordered))
        current = next(
            (n for n in all_names
             if status_by_stage.get(n, "pending") not in _COMPLETED), None)
        out.append({
            "project_id": d.name,
            "pipeline_type": latest.get("pipeline_type"),
            "overall_status": latest.get("status"),
            "current_stage": current,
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

    blocker = (latest or {}).get("error")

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
