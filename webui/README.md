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
