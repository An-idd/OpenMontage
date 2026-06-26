# Pipeline Web Dashboard — Design

**Date:** 2026-06-26
**Status:** Approved design, pre-implementation
**Scope:** v1 (observability + web approval). Headless web-launch is Phase 2, out of scope here.

## Goal

A local web page that **visualizes the OpenMontage production pipeline as it runs**: which
pipeline, which stage, each stage's artifact, generated assets, cost, reviewer findings, and
checkpoint/approval status. The agent (Claude Code) still drives production; the web page is a
read-only cockpit over the JSON state the agent already writes to disk — plus an Approve/Reject
control at human checkpoints.

This does **not** replace the agent or its orchestration. The 546 skill files and 115 tools are
untouched. The only behavioral change is one paragraph in `checkpoint-protocol.md` so the agent
can accept an approval signal from the web instead of only from chat.

## Non-goals (v1)

- Launching/driving production from the web (headless agent launcher) — **Phase 2**.
- SSE/websocket live push — polling is sufficient for a single-user local dashboard.
- Auth, multi-user, remote hosting — binds to `127.0.0.1`.
- Editing artifacts in the browser — view-only plus approve/reject.
- React / build pipeline — single static HTML file, no build step.
- Rewriting orchestration as deterministic Python (the "MoneyPrinterTurbo" path) — explicitly rejected; it would discard the instruction-driven architecture.

## Why this is cheap

The agent already persists everything the dashboard needs as JSON on disk:

- `pipelines/<project_id>/checkpoint_<stage>.json` — per stage: `stage`, `status`
  (`completed` | `in_progress` | `awaiting_human` | `failed`), `human_approval_required`,
  `human_approved`, `artifacts`, `review`, `cost_snapshot`, `error`, `style_playbook`, `pipeline_type`.
- `projects/<name>/artifacts/*.json` — full canonical artifacts (brief, script, scene_plan,
  asset_manifest, edit_decisions, render_report, decision_log, etc.).
- `projects/<name>/assets/` — generated images / video / audio / music + `subtitles.srt`.
- `projects/<name>/renders/final.mp4` — deliverable.

The checkpoint files alone cover ~90% of the dashboard. The web app reads, it does not compute.

## Architecture

Greenfield `webui/` directory. Three small units plus one one-paragraph edit to an existing skill.

```
Agent (Claude Code) ──writes──> pipelines/<id>/checkpoint_*.json
                                 projects/<name>/artifacts/*.json
                                 projects/<name>/assets/*
                                        │
                          webui/state.py (pure read layer)
                                        │
                          webui/server.py (FastAPI, thin)
                                        │  GET /api/projects, /api/projects/{id}
                                        │  POST /api/projects/{id}/approve
                                        │  static /assets, SPA
                                        ▼
                          webui/static/index.html (Alpine SPA, polls ~1.5s)
```

### Components

| Unit | Purpose | Depends on | Independently testable? |
|---|---|---|---|
| `webui/state.py` | Pure read/assembly layer. Scans the project dirs, returns one JSON-serializable `ProjectState`. No web/IO side effects beyond reads. | stdlib + project schema paths | Yes — point at a fixture dir, assert the assembled state |
| `webui/server.py` | Thin FastAPI app: routes + static file serving. No business logic beyond request → `state` → JSON, and the approve write. | `state.py`, FastAPI | Yes — TestClient over a fixture dir |
| `webui/static/index.html` | Single-file SPA (Alpine.js via CDN, no build). Polls the API, renders the UI. | the JSON API shape only | Manual/visual |
| edit: `skills/meta/checkpoint-protocol.md` | One paragraph: at `awaiting_human`, the agent also accepts the web approval signal file (via the Monitor tool) as an alternative to chat approval. | — | — |

### `ProjectState` shape (the API contract)

`GET /api/projects/{id}` returns:

```json
{
  "project_id": "hidden-math-of-nature",
  "pipeline_type": "animated-explainer",
  "style_playbook": "flat-motion-graphics",
  "overall_status": "awaiting_human",
  "current_stage": "script",
  "stages": [
    {
      "name": "research",
      "status": "completed",
      "human_approval_required": false,
      "human_approved": true,
      "artifact": { "...": "canonical artifact JSON, inlined" },
      "review": { "findings": [ { "severity": "suggestion", "text": "..." } ] },
      "cost_snapshot": { "spent_usd": 0.0, "reserved_usd": 0.0 }
    }
  ],
  "assets": [
    { "kind": "image", "path": "assets/images/scene01.png", "url": "/assets/hidden-math-of-nature/images/scene01.png" }
  ],
  "decision_log": [ { "decision": "video_provider_selection", "chosen": "...", "options_considered": ["..."] } ],
  "blocker": null
}
```

`GET /api/projects` returns a lightweight list: `[{project_id, pipeline_type, overall_status, current_stage, updated_at}]`.

### Stage ordering

The stepper order comes from the pipeline's real stage list, not a hardcoded constant. `state.py`
derives it from `lib/pipeline_loader.py` / `lib/checkpoint.get_pipeline_stages(pipeline_type)` so it
matches whatever pipeline is running (the canonical sequence is `research → proposal → script →
scene_plan → assets → edit → compose → publish`, but pipelines vary). A stage with no checkpoint
file yet renders as `pending`.

### project_id ↔ project-name mapping

Checkpoints live under `pipelines/<project_id>/`; artifacts/assets under `projects/<name>/`. v1
assumes `project_id == <name>` (both kebab-case from the title, per `AGENT_GUIDE.md`). `state.py`
resolves the artifacts/assets dir from the checkpoint's `project_id`; if no matching `projects/<id>/`
exists, the stage state still renders from the checkpoint and assets show empty. **Verify this
mapping holds during implementation** (read `lib/checkpoint.py` write paths); if it diverges, add an
explicit id→name lookup.

## UI

- **Project picker** — list of runs (from `GET /api/projects`), select one.
- **Header** — pipeline name, style playbook, overall status badge.
- **Stage stepper** — one node per pipeline stage, colored by status
  (completed / in_progress / awaiting_human / failed / pending). Click → stage detail.
- **Stage detail** — the canonical artifact rendered readably: a generic pretty-printer with a few
  per-artifact niceties (brief → hook/platform/duration/tone; script → sections + timing;
  scene_plan → scenes table; asset_manifest → thumbnails). Plus that stage's reviewer findings
  (critical/suggestion/nitpick) and cost snapshot.
- **Asset gallery** — inline previews of images/video/audio under `projects/<name>/assets/`.
- **Approval bar** (when `status == awaiting_human`) — Approve / Request-changes (+notes). Shows the
  `decision_log` (announced provider/model + `options_considered`) so the user sees what is about to
  run before approving.
- **Blocker banner** (when `status == failed` or `error` present) — the structured blocker
  (attempted / failed / cause / options).

## Approval protocol

1. User clicks Approve or Request-changes in the web UI.
2. `POST /api/projects/{id}/approve` with `{stage, decision: "approve"|"reject", notes}`.
3. Server writes `pipelines/<project_id>/approval_<stage>.json` = `{decision, notes, ts}`.
   - If the stage is not currently `awaiting_human`, return `409` — no signal written.
4. The agent, at an `awaiting_human` checkpoint, waits on that file (via the Monitor tool) as an
   alternative to chat approval. On `approve` → proceed; on `reject` → revise per `notes`.

**Single change to existing behavior:** one paragraph in `skills/meta/checkpoint-protocol.md`
describing this signal. The agent may still be approved via chat exactly as today; the web signal is
additive.

**Lazy fallback (decision recorded):** if touching the agent's checkpoint behavior is undesirable in
v1, drop step 3–4 and the skill edit — the dashboard becomes pure view-only and approval stays in
chat. The chosen v1 default is **web approval ON** (with the skill edit).

## Error handling

- Mid-write / malformed JSON (agent writing while page polls) → caught per file; that stage shows
  `unknown`; the rest of the page renders. One bad file never crashes the view.
- No projects yet → empty state with a one-line "start a production in Claude Code" hint.
- Missing/!found asset file → broken-thumbnail placeholder, not a 500.
- Approve when stage is not `awaiting_human` → `409` with a message.
- Local single-user → no auth; server binds `127.0.0.1` only.

## Testing

Ponytail rule — one runnable check on the only non-trivial logic:

- `tests/webui/test_state.py` — fixture dir with a couple of fake `checkpoint_*.json` + artifact
  JSONs → assert the assembled `ProjectState`: stage order matches the pipeline, statuses map
  correctly, `current_stage` is the first non-completed stage, cost aggregates, a malformed file
  degrades to `unknown` without raising.
- One assert that `POST /approve` writes `approval_<stage>.json` with the right fields, and returns
  `409` when the stage is not `awaiting_human` (FastAPI `TestClient` over the fixture dir).

pytest only (the project already uses `tests/`). No new framework, no fixtures beyond a temp dir.

## File inventory

```
webui/
  state.py                 # read/assembly layer
  server.py                # FastAPI app
  static/index.html        # SPA (Alpine via CDN)
  README.md                # how to run: `python -m webui.server` → http://127.0.0.1:8765
tests/webui/test_state.py  # the one check
skills/meta/checkpoint-protocol.md   # +1 paragraph (web approval signal)
```

New dependency: `fastapi` + `uvicorn` (or `starlette`); both are standard, single-purpose, and the
project is already Python-first. If avoiding any new dep is preferred, `state.py` is framework-free
and `server.py` could fall back to stdlib `http.server` — noted, not chosen, because FastAPI's JSON +
static handling is a few lines vs. a hand-rolled handler.

## Phases

- **v1 (this spec):** observability + web approval. ~3 new files + 1 paragraph edit.
- **Phase 2:** headless launch — a "new production" form that spawns the agent (Claude Agent SDK /
  `claude` headless) against a fresh project dir, with log streaming. Reuses the entire v1 read/UI
  layer; adds a launcher + process management. Separate spec.
