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


def test_off_manifest_stage_is_appended_not_dropped(tmp_path):
    pipelines, projects = tmp_path / "pipelines", tmp_path / "projects"
    _cp(pipelines, "demo", "research", "completed",
        artifacts={"research_brief": {"topic": "x"}})
    # a stage absent from the pipeline's stage list must still surface, not vanish
    _cp(pipelines, "demo", "weird_stage", "in_progress", artifacts={})
    st = state.load_project(pipelines, projects, "demo")
    names = [s["name"] for s in st["stages"]]
    assert "weird_stage" in names
    weird = next(s for s in st["stages"] if s["name"] == "weird_stage")
    assert weird["status"] == "in_progress"
