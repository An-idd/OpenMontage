# Dashboard Config Panel — Design

**Date:** 2026-06-26
**Status:** Approved design, pre-implementation
**Builds on:** the v1 pipeline web dashboard (`webui/`, spec `2026-06-26-pipeline-web-dashboard-design.md`).
**Branch:** `feat/pipeline-web-dashboard` (same branch — incremental extension of the dashboard).

## Goal

Move OpenMontage's provider/key setup and key global settings out of the Claude Code chat and into the web dashboard. Today the agent runs preflight, presents the capability menu, and offers "add `SUNO_API_KEY` to `.env`" as chat back-and-forth (AGENT_GUIDE → "Provider Menu" + "Setup Offer Protocol"). This feature gives the dashboard a **Config tab** where the user can:

- see the capability menu ("N of M configured" per capability) with each provider's status,
- fill in / enable / disable API keys (writes `.env`),
- edit key `config.yaml` settings (budget, output defaults, checkpoint policy).

The agent still drives production in Claude Code; it consumes the web-written `.env` automatically at its next `registry.discover()`. No headless launcher, no agent rewrite.

## Non-goals (explicit)

- Headless launch / driving the creative conversation (brief, concept picks) from the web — out of scope.
- Editing arbitrary `.env` / `config.yaml` keys — only a known allowlist is writable.
- Encrypting `.env` at rest — it is plaintext today; unchanged.
- Per-capability "preferred provider" persistence — the engine has **no** such store today (selectors route by key-presence + discovery order; a grep for `preferred_provider`/`user_preference` finds nothing). Adding one would require selector changes. Flagged for a later iteration; "selection" in v1 means **which providers are enabled** (= which keys are set).

## Grounding (verified against the code)

- **Provider status** is computed by `BaseTool.check_dependencies()`: a dep string is `cmd:<x>`, `env:<VAR>`, or `python:<mod>`. A provider is UNAVAILABLE if any `env:<VAR>` is unset. So **a provider's required keys = `[d[4:] for d in tool.dependencies if d.startswith("env:")]`**.
- **`registry.provider_menu()`** returns per-capability `{available:[], unavailable:[], total, configured}`; each entry has `name, provider, runtime, best_for, install_instructions, status`. `provider_menu_summary()` adds `composition_runtimes`, `runtime_warnings`, grouped `setup_offers`. `get_info()` exposes `dependencies`.
- **`.env`** is loaded by `registry._load_dotenv()` on `discover()`; it sets keys **not already in `os.environ`**. Consequence: the server must mirror `.env` writes into its own `os.environ` to show accurate live status after a write (see Data Flow).
- **`config.yaml`** holds `llm`, `budget`, `output`, `checkpoint`, `paths`. The writable subset here: `budget.{mode,total_usd,single_action_approval_usd}`, `output.{default_resolution,default_fps,default_codec,default_audio_codec,default_format,default_crf}`, `checkpoint.policy`.
- **`.env.example`** is the canonical list of known env vars — the basis for the write allowlist.

## Architecture

Extends `webui/`. One new module, four new routes, a new Config tab, and a JS split.

```
Config tab (app.js) ──GET /api/capabilities──> registry.provider_menu()  (status, providers, env_vars)
                    ──GET /api/config──────────> config_io: config.yaml values + per-env-var {set: bool}
                    ──POST /api/config/env─────> config_io.write_env() -> .env  (+ mirror into os.environ)
                    ──POST /api/config/settings> config_io.write_settings() -> config.yaml (validated)
Agent (Claude Code) ──registry.discover() at preflight──> reads the web-written .env
```

### Components

| Unit | Purpose | Depends on | Testable |
|---|---|---|---|
| `webui/config_io.py` | Pure config read/write: provider→env-var map from the registry; `.env` comment-preserving upsert; `config.yaml` read + validated write; env-var allowlist. No web deps. | `tools.tool_registry`, stdlib, `yaml` | Yes — temp `.env`/`config.yaml` fixtures |
| `webui/server.py` | +4 routes; thin (request → `config_io`/registry → JSON). | `config_io`, registry | Yes — TestClient |
| `webui/static/app.js` | Extracted SPA logic (was inline in `index.html`) + the new Config tab behavior. | the JSON API | Manual |
| `webui/static/index.html` | Markup + tab shell; `<script src="app.js">`. | — | Manual |
| edit: `skills/meta/checkpoint-protocol.md` (or preflight note) | One sentence: provider/key setup may be done in the dashboard Config tab; re-run `discover()` to pick up changes. | — | — |

### `config_io.py` interface (the contract)

```python
KNOWN_ENV_VARS: set[str]                      # from .env.example, the write allowlist

def capability_menu() -> dict                  # registry.discover() + provider_menu(summary);
                                               # each provider entry gains env_vars: list[str] (its env: deps)
def read_config(env_path, config_path) -> dict # {settings: <config.yaml subset>, env: {VAR: {"set": bool}}}
def write_env(env_path, updates: dict) -> None # {VAR: "value"|None}; None clears. Allowlist-checked,
                                               # comment-preserving upsert, atomic temp+replace, also mirrors os.environ
def write_settings(config_path, updates: dict) -> None  # validated subset only; atomic write
```

`read_config` NEVER returns env values — only `{"set": bool}`.

## API

- `GET /api/capabilities` → `config_io.capability_menu()` (the provider menu + env_vars per provider + summary fields).
- `GET /api/config` → `config_io.read_config()` (config.yaml subset + per-env-var presence).
- `POST /api/config/env` body `{updates: {VAR: "value"|null}}` → validate names ∈ allowlist (else `422`), `write_env`, return `{ok: true}`. After write, the next `GET /api/capabilities` reflects new status (os.environ mirrored).
- `POST /api/config/settings` body `{updates: {...}}` → validate keys/types (else `422` naming the bad field), `write_settings`, return `{ok: true}`.

## Security (hard requirements — not simplified away)

1. **Secrets write-only.** No endpoint ever returns a stored key value. `GET /api/config` returns `{VAR: {set: true|false}}`. The UI field shows `•••• configured` when set and is blank unless the user types a new value.
2. **Write allowlist.** `write_env` rejects any `VAR ∉ KNOWN_ENV_VARS` (`422`). No arbitrary env injection.
3. **Comment-preserving, atomic `.env` upsert.** Update the matching `KEY=` line in place or append a new one; preserve all comments/blank lines. Write to a temp file and `os.replace` to avoid a half-written `.env`. Create from `.env.example` if `.env` is missing.
4. **`config.yaml` validation.** Only the writable subset; each value type/enum-checked before write. Reject unknown keys and bad values with `422`. Atomic write; preserve unedited sections (load → update subset → dump).
5. **Local only.** Server binds `127.0.0.1`, no auth (unchanged). A one-line note in `webui/README.md` that the Config tab writes plaintext secrets to `.env` on this machine.

## UI / workflow

Two tabs in the SPA: **Config** | **Run**.

- **Config tab:**
  - Per capability: "N/M configured" header; each provider row = status badge + `best_for` + a masked key input per required env var + Save/Disable.
  - Grouped **setup offers** (e.g. "`FAL_KEY` unlocks 3 providers") so one field enables several providers.
  - **Composition runtimes** indicators (ffmpeg/remotion/hyperframes) and **runtime warnings** shown verbatim.
  - A **Settings** card for the `config.yaml` subset (budget mode + total, output resolution/fps/codec, checkpoint policy).
  - Saving any change re-fetches `/api/capabilities` + `/api/config` so status/counters update live.
- **Run tab:** the existing v1 observability + approval, unchanged.
- Empty-state pairing: when nothing is configured, point the user to the Config tab first ("configure providers here, then start a production in Claude Code").

## Error handling

- Malformed `.env`/`config.yaml` on read → surfaced as a structured error, page still renders; never crash the panel.
- Invalid setting value → `422` naming the field; no partial write.
- `.env`/`config.yaml` write failure (permission, disk) → `500` with reason; atomic temp+replace guarantees no half-written file.
- Unknown env var name → `422`, nothing written.
- Registry discovery error → `/api/capabilities` returns a structured error object the tab can show, not a 500 that blanks the page.

## Testing

`tests/webui/test_config_io.py`:
- `write_env` adds a new key, updates an existing key, and clears (removes/blanks) a key — **comments and unrelated lines preserved** each time.
- `read_config` reports `set: true/false` correctly and **never includes any secret value** in its output.
- `write_env` rejects a name not in `KNOWN_ENV_VARS`.
- `write_settings` accepts a valid `budget.mode`/resolution and **rejects** a bad enum and a wrong type.
- provider→env-var mapping extracts `env:` deps (and ignores `cmd:`/`python:` deps).

`tests/webui/test_server.py` (additions):
- `POST /api/config/env` writes the var and a subsequent `GET /api/config` shows `set: true` (and no value).
- `POST /api/config/env` with an off-allowlist name → `422`.
- `POST /api/config/settings` with a bad enum → `422`.

pytest only; temp-dir fixtures via `OPENMONTAGE_ROOT` (existing pattern).

## File inventory

```
webui/config_io.py                     # new — config read/write + provider/env mapping
webui/server.py                        # +4 routes
webui/static/app.js                    # new — extracted SPA logic + Config tab
webui/static/index.html                # markup + tabs + <script src=app.js>
webui/README.md                        # +note on Config tab / plaintext secrets
tests/webui/test_config_io.py          # new
tests/webui/test_server.py             # + config-route tests
skills/meta/checkpoint-protocol.md     # +1 sentence (or preflight note)
```

New dependency: none beyond installed (`pyyaml` is already a project dep via config loading).

## Phasing note

This is still v1-of-the-dashboard scope (config + approval, agent in Claude Code). The headless launcher and web-driven creative conversation remain a separate future spec.
