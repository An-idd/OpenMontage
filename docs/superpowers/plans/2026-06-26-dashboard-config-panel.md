# Dashboard Config Panel Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a web Config tab to the dashboard for managing providers/API keys (`.env`) and key `config.yaml` settings, replacing the chat-based preflight/setup-offer dance.

**Architecture:** A new pure module `webui/config_io.py` reads the provider menu from the registry (enriching each provider with its `env:` deps) and read/writes `.env` (comment-preserving, atomic) and the writable `config.yaml` subset (validated, line-preserving). `webui/server.py` exposes 4 routes; the SPA gains a Config tab (logic extracted into `webui/static/app.js`). The agent consumes the web-written `.env` at its next `registry.discover()`.

**Tech Stack:** Python 3 + FastAPI + PyYAML (all installed), Alpine.js 3 via CDN, pytest.

## Global Constraints

- **Secrets are write-only.** No endpoint or function ever returns a stored key value. `read_env_status` returns only `{VAR: {"set": bool}}`.
- **Write allowlist.** `write_env` rejects any var name not declared in `.env.example` (raises `ValueError`).
- **`.env` writes preserve comments/blank lines and are atomic** (temp file + `os.replace`); a `None`/empty value removes (disables) the var; new keys are appended; `write_env` also mirrors the change into the server's `os.environ` so the next `/api/capabilities` reflects it.
- **`config.yaml` writes are validated** (only the subset `budget.{mode,total_usd,single_action_approval_usd}`, `output.{default_resolution,default_fps,default_codec,default_audio_codec,default_format,default_crf}`, `checkpoint.policy`), **line-preserving** (only edited value lines change; comments/structure kept), and atomic. Bad value/enum/type/unknown-key raises `SettingsError`.
- **Provider's required env vars** = `[d[4:] for d in tool.dependencies if d.startswith("env:")]`.
- Server binds `127.0.0.1`, no auth (unchanged). No new dependency.
- Stage/run behavior from v1 (`state.py`, existing routes, observability+approval) is untouched.

---

### Task 1: `config_io.py` — env + capability layer

**Files:**
- Create: `webui/config_io.py`
- Test: `tests/webui/test_config_io.py`

**Interfaces:**
- Consumes: `tools.tool_registry.registry` (`.discover()`, `.provider_menu()`, `.support_envelope()`, `.provider_menu_summary()`).
- Produces (used by Task 2 and Task 3):
  - `known_env_vars(example_path: Path | None = None) -> set[str]`
  - `env_vars_from_deps(deps: list[str]) -> list[str]`
  - `capability_menu() -> dict` — `{capabilities, composition_runtimes, runtime_warnings, setup_offers}`
  - `read_env_status(env_path: Path) -> dict[str, dict]` — `{VAR: {"set": bool}}`, never values
  - `write_env(env_path: Path, updates: dict[str, str | None]) -> None`
  - `_split_inline_comment(line: str) -> str` (reused by Task 2)

- [ ] **Step 1: Write the failing tests**

Create `tests/webui/test_config_io.py`:

```python
import json
import pytest

from webui import config_io


@pytest.fixture(autouse=True)
def _restore_environ():
    import os
    snap = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(snap)


def test_env_vars_from_deps():
    assert config_io.env_vars_from_deps(
        ["env:FAL_KEY", "cmd:ffmpeg", "python:torch", "env:GOOGLE_API_KEY"]
    ) == ["FAL_KEY", "GOOGLE_API_KEY"]


def test_read_env_status_hides_values(tmp_path, monkeypatch):
    monkeypatch.delenv("SUNO_API_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text("FAL_KEY=supersecret\n")
    status = config_io.read_env_status(env)
    assert status["FAL_KEY"]["set"] is True
    assert status["SUNO_API_KEY"]["set"] is False
    assert "supersecret" not in json.dumps(status)


def test_write_env_preserves_comments_and_updates(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# --- Voice ---\nELEVENLABS_API_KEY=    # TTS narration\nSUNO_API_KEY=\n")
    config_io.write_env(env, {"ELEVENLABS_API_KEY": "k123"})
    text = env.read_text()
    assert "# --- Voice ---" in text
    assert "ELEVENLABS_API_KEY=k123" in text
    assert "# TTS narration" in text
    assert "SUNO_API_KEY=" in text


def test_write_env_clear_removes_line(tmp_path):
    env = tmp_path / ".env"
    env.write_text("FAL_KEY=abc\nSUNO_API_KEY=xyz\n")
    config_io.write_env(env, {"FAL_KEY": None})
    text = env.read_text()
    assert "FAL_KEY" not in text
    assert "SUNO_API_KEY=xyz" in text


def test_write_env_rejects_unknown_var(tmp_path):
    env = tmp_path / ".env"
    env.write_text("FAL_KEY=\n")
    with pytest.raises(ValueError):
        config_io.write_env(env, {"TOTALLY_BOGUS_VAR": "x"})


def test_capability_menu_structure():
    menu = config_io.capability_menu()
    assert {"capabilities", "composition_runtimes", "runtime_warnings",
            "setup_offers"} <= set(menu)
    for bucket in menu["capabilities"].values():
        for entry in bucket["available"] + bucket["unavailable"]:
            assert isinstance(entry["env_vars"], list)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/webui/test_config_io.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'webui.config_io'`.

- [ ] **Step 3: Write minimal implementation**

Create `webui/config_io.py`:

```python
"""Config read/write for the dashboard Config tab.

Sources of truth: .env (API keys) and the tool registry (provider status),
plus config.yaml (Task 2). Secrets are write-only — read_env_status reports
presence, never values.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from tools.tool_registry import registry

_REPO_ROOT = Path(__file__).resolve().parent.parent
_ENV_KEY_RE = re.compile(r"^([A-Z][A-Z0-9_]*)=")


def _env_example_path() -> Path:
    return _REPO_ROOT / ".env.example"


def known_env_vars(example_path: Path | None = None) -> set[str]:
    """Env var names declared in .env.example — the write allowlist."""
    path = example_path or _env_example_path()
    names: set[str] = set()
    if not path.exists():
        return names
    for line in path.read_text().splitlines():
        m = _ENV_KEY_RE.match(line.strip())
        if m:
            names.add(m.group(1))
    return names


def env_vars_from_deps(deps: list[str]) -> list[str]:
    """The env: dependencies of a tool, in order (the keys it needs)."""
    return [d[4:] for d in deps if d.startswith("env:")]


def capability_menu() -> dict:
    """Provider menu grouped by capability, each provider enriched with its
    required env vars, plus composition runtimes / warnings / setup offers."""
    registry.discover()
    menu = registry.provider_menu()
    envelope = registry.support_envelope()
    summary = registry.provider_menu_summary()
    for bucket in menu.values():
        for entry in bucket["available"] + bucket["unavailable"]:
            info = envelope.get(entry["name"], {})
            entry["env_vars"] = env_vars_from_deps(info.get("dependencies", []))
    return {
        "capabilities": menu,
        "composition_runtimes": summary.get("composition_runtimes", {}),
        "runtime_warnings": summary.get("runtime_warnings", []),
        "setup_offers": summary.get("setup_offers", []),
    }


def _parse_env(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, _, v = s.partition("=")
        out[k.strip()] = v.strip()
    return out


def read_env_status(env_path: Path) -> dict[str, dict]:
    """{VAR: {"set": bool}} for every known var. Never returns values.
    set = non-empty in the .env file or in the process environment."""
    file_vals = _parse_env(env_path.read_text()) if env_path.exists() else {}
    status: dict[str, dict] = {}
    for name in sorted(known_env_vars()):
        present = bool(file_vals.get(name)) or bool(os.environ.get(name))
        status[name] = {"set": present}
    return status


def _split_inline_comment(line: str) -> str:
    """Return the trailing ' # ...' inline comment of a line (incl. leading
    space), or '' if none. Used to preserve inline docs on rewrite."""
    idx = line.find(" #")
    return line[idx:] if idx != -1 else ""


def _is_clear(v: str | None) -> bool:
    return v is None or v == ""


def write_env(env_path: Path, updates: dict[str, str | None]) -> None:
    """Upsert env vars into .env (comment/blank-line preserving, atomic).
    None/empty value removes (disables) the var. Names must be in the
    allowlist. Mirrors changes into os.environ for live status."""
    allow = known_env_vars()
    bad = [k for k in updates if k not in allow]
    if bad:
        raise ValueError(f"unknown env var(s): {sorted(bad)}")

    if not env_path.exists():
        example = _env_example_path()
        env_path.write_text(example.read_text() if example.exists() else "")

    remaining = dict(updates)
    new_lines: list[str] = []
    for line in env_path.read_text().splitlines():
        m = _ENV_KEY_RE.match(line.strip())
        key = m.group(1) if m else None
        if key is not None and key in remaining:
            v = remaining.pop(key)
            if _is_clear(v):
                continue  # drop the line -> disabled
            new_lines.append(f"{key}={v}{_split_inline_comment(line)}")
        else:
            new_lines.append(line)
    for key, v in remaining.items():
        if not _is_clear(v):
            new_lines.append(f"{key}={v}")

    tmp = env_path.with_name(env_path.name + ".tmp")
    tmp.write_text("\n".join(new_lines) + "\n")
    os.replace(tmp, env_path)

    for key, v in updates.items():
        if _is_clear(v):
            os.environ.pop(key, None)
        else:
            os.environ[key] = v
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/webui/test_config_io.py -v`
Expected: PASS (6 tests).

- [ ] **Step 5: Commit**

```bash
git add webui/config_io.py tests/webui/test_config_io.py
git commit -m "feat(webui): config_io env + capability layer"
```

---

### Task 2: `config_io.py` — settings (config.yaml) layer

**Files:**
- Modify: `webui/config_io.py` (append settings functions)
- Test: `tests/webui/test_config_io.py` (append settings tests)

**Interfaces:**
- Consumes: `_split_inline_comment` (Task 1), `yaml` (PyYAML).
- Produces (used by Task 3):
  - `read_settings(config_path: Path) -> dict` — `{budget:{...}, output:{...}, checkpoint:{...}}`
  - `write_settings(config_path: Path, updates: dict) -> None`
  - `SettingsError(ValueError)`
  - `ALLOWED_SETTINGS: dict[str, set[str]]`

- [ ] **Step 1: Write the failing tests**

Append to `tests/webui/test_config_io.py`:

```python
def test_read_settings_subset(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "budget:\n  mode: warn\n  total_usd: 10.0\n"
        "output:\n  default_fps: 30\n"
        "checkpoint:\n  policy: guided\n"
    )
    s = config_io.read_settings(cfg)
    assert s["budget"]["mode"] == "warn"
    assert s["output"]["default_fps"] == 30
    assert s["checkpoint"]["policy"] == "guided"


def test_write_settings_valid_preserves_comments(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "# global\nbudget:\n  mode: warn   # observe | warn | cap\n"
        "  total_usd: 10.0\noutput:\n  default_fps: 30\n"
    )
    config_io.write_settings(cfg, {"budget": {"mode": "cap"},
                                   "output": {"default_fps": 24}})
    text = cfg.read_text()
    assert "# global" in text
    assert "# observe | warn | cap" in text
    assert 'mode: "cap"' in text
    assert "default_fps: 24" in text


def test_write_settings_rejects_bad_enum(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("budget:\n  mode: warn\n")
    with pytest.raises(config_io.SettingsError):
        config_io.write_settings(cfg, {"budget": {"mode": "nope"}})


def test_write_settings_rejects_bad_type(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("output:\n  default_fps: 30\n")
    with pytest.raises(config_io.SettingsError):
        config_io.write_settings(cfg, {"output": {"default_fps": "lots"}})


def test_write_settings_rejects_unknown_key(tmp_path):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("budget:\n  mode: warn\n")
    with pytest.raises(config_io.SettingsError):
        config_io.write_settings(cfg, {"budget": {"secret_flag": True}})
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/webui/test_config_io.py -k settings -v`
Expected: FAIL — `AttributeError: module 'webui.config_io' has no attribute 'read_settings'`.

- [ ] **Step 3: Write minimal implementation**

Append to `webui/config_io.py` (add `import yaml` to the import block at the top):

```python
import yaml

ALLOWED_SETTINGS: dict[str, set[str]] = {
    "budget": {"mode", "total_usd", "single_action_approval_usd"},
    "output": {"default_resolution", "default_fps", "default_codec",
               "default_audio_codec", "default_format", "default_crf"},
    "checkpoint": {"policy"},
}
_BUDGET_MODES = {"observe", "warn", "cap"}
_CKPT_POLICIES = {"guided", "manual_all", "auto_noncreative"}
_RESOLUTION_RE = re.compile(r"^\d{2,5}x\d{2,5}$")
_SECTION_RE = re.compile(r"^([a-z_]+):\s*$")
_KV_RE = re.compile(r"^(\s+)([a-z_]+):\s*(.*)$")


class SettingsError(ValueError):
    """Invalid config.yaml settings update."""


def read_settings(config_path: Path) -> dict:
    data = yaml.safe_load(config_path.read_text()) if config_path.exists() else {}
    data = data or {}
    out: dict = {}
    for section, keys in ALLOWED_SETTINGS.items():
        sec = data.get(section) or {}
        out[section] = {k: sec.get(k) for k in sorted(keys)}
    return out


def _validate_settings(updates: dict) -> None:
    for section, vals in updates.items():
        if section not in ALLOWED_SETTINGS:
            raise SettingsError(f"unknown settings section: {section}")
        if not isinstance(vals, dict):
            raise SettingsError(f"{section} must be an object")
        for k, v in vals.items():
            if k not in ALLOWED_SETTINGS[section]:
                raise SettingsError(f"unknown key: {section}.{k}")
            _validate_value(section, k, v)


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _validate_value(section: str, k: str, v) -> None:
    if section == "budget":
        if k == "mode":
            if v not in _BUDGET_MODES:
                raise SettingsError(f"budget.mode must be one of {sorted(_BUDGET_MODES)}")
        elif not _is_number(v) or v < 0:
            raise SettingsError(f"budget.{k} must be a number >= 0")
    elif section == "output":
        if k == "default_resolution":
            if not (isinstance(v, str) and _RESOLUTION_RE.match(v)):
                raise SettingsError("output.default_resolution must look like 1920x1080")
        elif k == "default_fps":
            if not isinstance(v, int) or isinstance(v, bool) or v <= 0:
                raise SettingsError("output.default_fps must be a positive integer")
        elif k == "default_crf":
            if not isinstance(v, int) or isinstance(v, bool) or not (0 <= v <= 51):
                raise SettingsError("output.default_crf must be an integer 0..51")
        elif not isinstance(v, str) or not v:
            raise SettingsError(f"output.{k} must be a non-empty string")
    elif section == "checkpoint":
        if k == "policy" and v not in _CKPT_POLICIES:
            raise SettingsError(f"checkpoint.policy must be one of {sorted(_CKPT_POLICIES)}")


def _yaml_scalar(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    return '"' + str(v).replace('"', '\\"') + '"'


def write_settings(config_path: Path, updates: dict) -> None:
    """Update only the edited value lines of config.yaml, preserving comments,
    structure, and unrelated sections. Validated and atomic."""
    _validate_settings(updates)
    flat = {(s, k): v for s, vals in updates.items() for k, v in vals.items()}
    lines = config_path.read_text().splitlines() if config_path.exists() else []
    section = None
    applied: set = set()
    out: list[str] = []
    for line in lines:
        m_sec = _SECTION_RE.match(line)
        if m_sec:
            section = m_sec.group(1)
            out.append(line)
            continue
        m_kv = _KV_RE.match(line)
        if m_kv and section and (section, m_kv.group(2)) in flat:
            indent, key = m_kv.group(1), m_kv.group(2)
            v = flat[(section, key)]
            out.append(f"{indent}{key}: {_yaml_scalar(v)}{_split_inline_comment(line)}")
            applied.add((section, key))
        else:
            out.append(line)
    missing = set(flat) - applied
    if missing:
        raise SettingsError(f"settings keys not found in config.yaml: {sorted(missing)}")

    tmp = config_path.with_name(config_path.name + ".tmp")
    tmp.write_text("\n".join(out) + "\n")
    os.replace(tmp, config_path)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/webui/test_config_io.py -v`
Expected: PASS (11 tests total).

- [ ] **Step 5: Commit**

```bash
git add webui/config_io.py tests/webui/test_config_io.py
git commit -m "feat(webui): config_io settings (config.yaml) layer"
```

---

### Task 3: server routes

**Files:**
- Modify: `webui/server.py`
- Test: `tests/webui/test_server.py` (append config-route tests)

**Interfaces:**
- Consumes: `config_io.capability_menu`, `read_settings`, `read_env_status`, `write_env`, `write_settings`, `SettingsError`.
- Produces: `GET /api/capabilities`, `GET /api/config`, `POST /api/config/env`, `POST /api/config/settings`, `GET /app.js`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/webui/test_server.py`:

```python
@pytest.fixture(autouse=True)
def _restore_environ_server():
    import os
    snap = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(snap)


def test_set_env_then_status_hides_value(tmp_path, monkeypatch):
    monkeypatch.delenv("SUNO_API_KEY", raising=False)
    (tmp_path / ".env").write_text("SUNO_API_KEY=\n")
    client = _client(tmp_path, monkeypatch)
    r = client.post("/api/config/env", json={"updates": {"SUNO_API_KEY": "sk-test"}})
    assert r.status_code == 200
    cfg = client.get("/api/config").json()
    assert cfg["env"]["SUNO_API_KEY"]["set"] is True
    assert "sk-test" not in r.text
    import json as _json
    assert "sk-test" not in _json.dumps(cfg)


def test_set_env_rejects_unknown_var(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("\n")
    client = _client(tmp_path, monkeypatch)
    r = client.post("/api/config/env", json={"updates": {"BOGUS_VAR_XYZ": "x"}})
    assert r.status_code == 422


def test_set_settings_rejects_bad_enum(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text("budget:\n  mode: warn\n")
    client = _client(tmp_path, monkeypatch)
    r = client.post("/api/config/settings", json={"updates": {"budget": {"mode": "nope"}}})
    assert r.status_code == 422
```

This relies on the existing `_client(tmp_path, monkeypatch)` helper in `test_server.py` (sets `OPENMONTAGE_ROOT` and reloads `webui.server`). `pytest` is already imported there.

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/webui/test_server.py -k "env or settings" -v`
Expected: FAIL — `404` for the new routes (not yet defined).

- [ ] **Step 3: Write minimal implementation**

In `webui/server.py`, add near the other root-path constants (after `PROJECTS = ROOT / "projects"`):

```python
ENV_PATH = ROOT / ".env"
CONFIG_PATH = ROOT / "config.yaml"
```

Add the import (top of file, with the other webui import):

```python
from webui import config_io
```

Add the request models (near the existing `Approval` model):

```python
class EnvUpdate(BaseModel):
    updates: dict[str, str | None]


class SettingsUpdate(BaseModel):
    updates: dict[str, dict]
```

Add the routes (after the existing `/api/projects` routes, before the `/` route):

```python
@app.get("/api/capabilities")
def api_capabilities():
    try:
        return config_io.capability_menu()
    except Exception as exc:  # discovery must never blank the page
        return {"error": str(exc), "capabilities": {},
                "composition_runtimes": {}, "runtime_warnings": [], "setup_offers": []}


@app.get("/api/config")
def api_config():
    return {
        "settings": config_io.read_settings(CONFIG_PATH),
        "env": config_io.read_env_status(ENV_PATH),
    }


@app.post("/api/config/env")
def api_set_env(body: EnvUpdate):
    try:
        config_io.write_env(ENV_PATH, body.updates)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return {"ok": True}


@app.post("/api/config/settings")
def api_set_settings(body: SettingsUpdate):
    try:
        config_io.write_settings(CONFIG_PATH, body.updates)
    except config_io.SettingsError as exc:
        raise HTTPException(422, str(exc))
    return {"ok": True}


@app.get("/app.js")
def app_js():
    return FileResponse(STATIC / "app.js", media_type="application/javascript")
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest tests/webui/test_server.py -v`
Expected: PASS (existing 5 + 3 new = 8).

- [ ] **Step 5: Commit**

```bash
git add webui/server.py tests/webui/test_server.py
git commit -m "feat(webui): config + capabilities routes"
```

---

### Task 4: SPA — extract app.js, add Config tab

**Files:**
- Create: `webui/static/app.js`
- Modify: `webui/static/index.html` (tab shell + `<script src="/app.js">`, remove inline script)
- Modify: `webui/README.md` (+note on Config tab / plaintext secrets)

**Interfaces:**
- Consumes: `/api/capabilities`, `/api/config`, `POST /api/config/env`, `POST /api/config/settings` (Task 3), plus the v1 `/api/projects*` endpoints.
- Produces: the user-facing two-tab dashboard.

- [ ] **Step 1: Create `webui/static/app.js`**

Create `webui/static/app.js` (this combines the v1 run-dashboard logic, moved verbatim, with the new config logic, under one Alpine component with a `tab` switch):

```javascript
function app(){
  return {
    tab: 'config',
    // ---- run tab (from v1) ----
    projects:[], selected:'', state:null, sel:'', notes:'', msg:'', timer:null,
    // ---- config tab ----
    caps:null, cfg:null, envEdits:{}, cfgMsg:'',

    get current(){ return this.state ? this.state.stages.find(s=>s.name===this.sel) : null; },

    async init(){
      await this.loadCaps();
      await this.loadCfg();
      await this.loadList();
      setInterval(()=>{ if(this.tab==='run') this.loadList(); }, 5000);
    },

    // ---- config tab methods ----
    async loadCaps(){ try{ this.caps = await (await fetch('/api/capabilities')).json(); }catch(e){} },
    async loadCfg(){ try{ this.cfg = await (await fetch('/api/config')).json(); }catch(e){} },
    async saveEnv(){
      this.cfgMsg='';
      const updates={}; for(const k in this.envEdits){ if(this.envEdits[k]!=='') updates[k]=this.envEdits[k]; }
      if(!Object.keys(updates).length){ this.cfgMsg='Nothing to save'; return; }
      const r = await fetch('/api/config/env',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({updates})});
      this.cfgMsg = r.ok ? 'Saved.' : ('Error '+r.status+': '+(await r.text()));
      this.envEdits={}; await this.loadCaps(); await this.loadCfg();
    },
    async disableVar(name){
      const r = await fetch('/api/config/env',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({updates:{[name]:null}})});
      this.cfgMsg = r.ok ? (name+' disabled.') : ('Error '+r.status);
      await this.loadCaps(); await this.loadCfg();
    },
    async saveSettings(){
      this.cfgMsg='';
      const u = this.cfg.settings;
      const r = await fetch('/api/config/settings',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({updates:u})});
      this.cfgMsg = r.ok ? 'Settings saved.' : ('Error '+r.status+': '+(await r.text()));
      await this.loadCfg();
    },
    envSet(name){ return this.cfg && this.cfg.env[name] && this.cfg.env[name].set; },

    // ---- run tab methods (verbatim from v1) ----
    async loadList(){ try{ this.projects = await (await fetch('/api/projects')).json(); }catch(e){} },
    async loadProject(){
      if(!this.selected) return;
      this.msg='';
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
```

- [ ] **Step 2: Replace `webui/static/index.html`**

Overwrite `webui/static/index.html` with the tabbed shell (keeps the v1 Run markup; adds the Config tab and the external script):

```html
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>OpenMontage — Dashboard</title>
<script defer src="https://cdn.jsdelivr.net/npm/alpinejs@3.14.9/dist/cdn.min.js"></script>
<script defer src="/app.js"></script>
<style>
  :root { color-scheme: dark; --bg:#0f1115; --panel:#181b22; --line:#262b36; --txt:#e6e9ef;
          --mut:#8b93a3; --ok:#3fb950; --run:#3b82f6; --wait:#d29922; --fail:#f85149; --pend:#3a4150; }
  * { box-sizing:border-box; }
  body { margin:0; font:14px/1.5 system-ui,sans-serif; background:var(--bg); color:var(--txt); }
  header { padding:14px 20px; border-bottom:1px solid var(--line); display:flex; gap:16px; align-items:center; }
  .tabs { display:flex; gap:8px; }
  .tabs button { background:transparent; color:var(--mut); border:1px solid var(--line); border-radius:6px; padding:6px 14px; cursor:pointer; }
  .tabs button.on { background:var(--panel); color:var(--txt); border-color:var(--run); }
  select { background:var(--panel); color:var(--txt); border:1px solid var(--line); border-radius:6px; padding:6px 10px; }
  .badge { padding:2px 10px; border-radius:999px; font-size:12px; text-transform:capitalize; }
  .b-completed,.b-available{background:rgba(63,185,80,.15);color:var(--ok)} .b-in_progress{background:rgba(59,130,246,.15);color:var(--run)}
  .b-awaiting_human{background:rgba(210,153,34,.15);color:var(--wait)} .b-failed,.b-unavailable{background:rgba(248,81,73,.15);color:var(--fail)}
  .b-pending,.b-unknown{background:rgba(58,65,80,.3);color:var(--mut)}
  main { display:grid; grid-template-columns:1fr 1.4fr; gap:16px; padding:20px; }
  .full { display:block; padding:20px; }
  .panel { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:16px; margin-bottom:16px; }
  .stepper { display:flex; flex-wrap:wrap; gap:8px; }
  .step { padding:8px 12px; border-radius:8px; border:1px solid var(--line); cursor:pointer; }
  .step.sel { outline:2px solid var(--run); }
  .dot { display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:6px; }
  .d-completed{background:var(--ok)} .d-in_progress{background:var(--run)} .d-awaiting_human{background:var(--wait)}
  .d-failed{background:var(--fail)} .d-pending,.d-unknown{background:var(--pend)}
  pre { background:#0c0e13; border:1px solid var(--line); border-radius:8px; padding:12px; overflow:auto; max-height:360px; }
  .assets { display:grid; grid-template-columns:repeat(auto-fill,minmax(120px,1fr)); gap:10px; }
  .assets img,.assets video { width:100%; border-radius:8px; border:1px solid var(--line); }
  button.act { background:var(--run); color:#fff; border:0; border-radius:6px; padding:8px 14px; cursor:pointer; }
  button.reject { background:var(--fail); }
  input,textarea { width:100%; background:#0c0e13; color:var(--txt); border:1px solid var(--line); border-radius:6px; padding:8px; }
  .row { display:grid; grid-template-columns:1fr; gap:6px; padding:10px 0; border-top:1px solid var(--line); }
  .prov { display:flex; gap:10px; align-items:center; justify-content:space-between; }
  .kv { display:flex; gap:8px; align-items:center; }
  .blocker,.warn { border:1px solid var(--fail); background:rgba(248,81,73,.08); border-radius:8px; padding:12px; margin:16px 20px; }
  .warn { border-color:var(--wait); background:rgba(210,153,34,.08); }
  .mut{color:var(--mut)} h3{margin:0 0 10px} h4{margin:14px 0 6px}
  .grid2 { display:grid; grid-template-columns:repeat(auto-fill,minmax(220px,1fr)); gap:10px; }
</style>
</head>
<body x-data="app()" x-init="init()">
<header>
  <strong>OpenMontage</strong>
  <div class="tabs">
    <button :class="tab==='config' && 'on'" @click="tab='config'">Config</button>
    <button :class="tab==='run' && 'on'" @click="tab='run'">Run</button>
  </div>
</header>

<!-- ===================== CONFIG TAB ===================== -->
<div x-show="tab==='config'" class="full">
  <template x-if="caps && caps.error">
    <div class="warn"><strong>Discovery error:</strong> <span x-text="caps.error"></span></div>
  </template>

  <template x-if="caps && caps.runtime_warnings && caps.runtime_warnings.length">
    <div class="warn"><strong>Runtime warnings</strong>
      <template x-for="w in caps.runtime_warnings" :key="w"><div x-text="w"></div></template>
    </div>
  </template>

  <div class="panel">
    <h3>Settings (config.yaml)</h3>
    <template x-if="cfg">
      <div class="grid2">
        <label class="mut">budget.mode
          <select x-model="cfg.settings.budget.mode">
            <option>observe</option><option>warn</option><option>cap</option></select></label>
        <label class="mut">budget.total_usd
          <input type="number" step="0.01" x-model.number="cfg.settings.budget.total_usd"></label>
        <label class="mut">output.default_resolution
          <input x-model="cfg.settings.output.default_resolution" placeholder="1920x1080"></label>
        <label class="mut">output.default_fps
          <input type="number" x-model.number="cfg.settings.output.default_fps"></label>
        <label class="mut">checkpoint.policy
          <select x-model="cfg.settings.checkpoint.policy">
            <option>guided</option><option>manual_all</option><option>auto_noncreative</option></select></label>
      </div>
    </template>
    <div style="margin-top:10px"><button class="act" @click="saveSettings()">Save settings</button>
      <span class="mut" x-text="cfgMsg"></span></div>
  </div>

  <template x-if="caps && caps.capabilities">
    <div>
      <template x-for="(bucket,cap) in caps.capabilities" :key="cap">
        <div class="panel">
          <h3><span x-text="cap"></span>
            <span class="mut" x-text="'· '+bucket.configured+'/'+bucket.total+' configured'"></span></h3>
          <template x-for="p in bucket.available.concat(bucket.unavailable)" :key="p.name">
            <div class="row">
              <div class="prov">
                <div><strong x-text="p.provider"></strong>
                  <span class="mut" x-text="' — '+(p.best_for||p.name)"></span></div>
                <span class="badge" :class="'b-'+p.status" x-text="p.status"></span>
              </div>
              <template x-for="v in p.env_vars" :key="v">
                <div class="kv">
                  <code class="mut" x-text="v"></code>
                  <input type="password" :placeholder="envSet(v) ? '•••• configured' : 'paste key'"
                         x-model="envEdits[v]">
                  <button class="act reject" x-show="envSet(v)" @click="disableVar(v)">Disable</button>
                </div>
              </template>
            </div>
          </template>
        </div>
      </template>
      <div class="panel">
        <button class="act" @click="saveEnv()">Save keys</button>
        <span class="mut" x-text="cfgMsg"></span>
      </div>
    </div>
  </template>
</div>

<!-- ===================== RUN TAB (v1) ===================== -->
<div x-show="tab==='run'">
  <header style="border-top:0">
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
        <template x-for="s in (state ? state.stages : [])" :key="s.name">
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
            <button class="act" @click="approve('approve')">Approve</button>
            <button class="act reject" @click="approve('reject')">Request changes</button>
          </div>
          <p class="mut" x-show="msg" x-text="msg"></p>
        </div>
      </template>
      <template x-if="state && state.decision_log && state.decision_log.length">
        <div style="margin-top:16px"><h3>Decisions</h3>
          <pre x-text="JSON.stringify(state.decision_log, null, 2)"></pre></div>
      </template>
    </section>

    <section class="panel">
      <h3>Stage detail <span class="mut" x-text="current ? '· '+current.name : ''"></span></h3>
      <template x-if="current">
        <div>
          <template x-if="current.cost_snapshot">
            <p class="mut">Cost: <span x-text="JSON.stringify(current.cost_snapshot)"></span></p></template>
          <template x-if="current.review">
            <div><strong>Review</strong><pre x-text="JSON.stringify(current.review, null, 2)"></pre></div></template>
          <strong>Artifact</strong>
          <pre x-text="current.artifact ? JSON.stringify(current.artifact, null, 2) : '(none yet)'"></pre>
        </div>
      </template>
      <h3 style="margin-top:16px">Assets</h3>
      <div class="assets">
        <template x-for="a in (state ? state.assets : [])" :key="a.url">
          <div>
            <template x-if="a.kind==='image'"><img :src="a.url" :alt="a.path" loading="lazy"></template>
            <template x-if="a.kind==='video'"><video :src="a.url" controls muted></video></template>
            <template x-if="a.kind==='audio'"><audio :src="a.url" controls style="width:100%"></audio></template>
            <template x-if="a.kind==='file'"><a :href="a.url" x-text="a.path" class="mut"></a></template>
          </div>
        </template>
        <template x-if="state && !state.assets.length"><p class="mut">No assets yet.</p></template>
      </div>
    </section>
  </main>
  <p x-show="!state" class="mut" style="padding:20px">
    No production selected. Configure providers in the Config tab, then start one in Claude Code and pick it here.</p>
</div>
</body>
</html>
```

- [ ] **Step 3: Add a note to `webui/README.md`**

Add this section to the end of `webui/README.md`:

```markdown
## Config tab

The Config tab manages providers and settings:
- **API keys** → written to `.env` (plaintext, on this machine). Keys are
  write-only in the UI: the page shows whether a key is set, never its value.
  "Disable" removes the key from `.env`.
- **Settings** → the writable `config.yaml` subset (budget, output, checkpoint).

The agent picks up `.env` changes at its next `registry.discover()` (preflight).
```

- [ ] **Step 4: Manual smoke test**

```bash
python -m uvicorn webui.server:app --host 127.0.0.1 --port 8765 &
sleep 2
curl -s http://127.0.0.1:8765/api/capabilities | python -c "import sys,json; d=json.load(sys.stdin); print('caps keys:', sorted(d)[:4])"
curl -s http://127.0.0.1:8765/api/config | python -c "import sys,json; d=json.load(sys.stdin); print('has settings+env:', 'settings' in d and 'env' in d)"
curl -s -o /dev/null -w "app.js: %{http_code}\n" http://127.0.0.1:8765/app.js
kill %1
```

Expected: capabilities returns the four keys; `/api/config` has `settings` and `env`; `/app.js` returns `200`. (Optionally open `http://127.0.0.1:8765` and confirm the Config/Run tabs render.)

- [ ] **Step 5: Commit**

```bash
git add webui/static/app.js webui/static/index.html webui/README.md
git commit -m "feat(webui): two-tab SPA with provider/config panel"
```

---

### Task 5: Wire web config into the preflight skill

**Files:**
- Modify: `skills/meta/checkpoint-protocol.md` (or the preflight section of AGENT_GUIDE — use checkpoint-protocol.md Step 5 area where the dashboard is already referenced)

**Interfaces:**
- Consumes: the Config tab (Task 4) writing `.env`.
- Produces: agent guidance that provider/key setup can come from the dashboard.

- [ ] **Step 1: Add the sentence**

In `skills/meta/checkpoint-protocol.md`, in the existing web-approval paragraph added earlier (the one mentioning `approval_<stage>.json`), append this sentence at the end of that paragraph:

```
   Provider and API-key setup may also be done in the dashboard's Config tab
   (it writes `.env`); if the user configures keys there mid-session, re-run
   `registry.discover()` before relying on the updated capability menu.
```

- [ ] **Step 2: Verify**

Run: `grep -n "Config tab" skills/meta/checkpoint-protocol.md`
Expected: one match. Re-read the surrounding lines to confirm the paragraph still reads cleanly.

- [ ] **Step 3: Commit**

```bash
git add skills/meta/checkpoint-protocol.md
git commit -m "docs(checkpoint-protocol): note web Config tab for provider setup"
```

---

## Self-Review

**1. Spec coverage:**
- `GET /api/capabilities` (provider menu + env_vars + summary) → Task 1 `capability_menu` + Task 3 route. ✓
- `GET /api/config` (config.yaml subset + env presence) → Task 1 `read_env_status` + Task 2 `read_settings` + Task 3 route. ✓
- `POST /api/config/env` (allowlist, write .env, 422) → Task 1 `write_env` + Task 3 route. ✓
- `POST /api/config/settings` (validate, write config.yaml, 422) → Task 2 `write_settings` + Task 3 route. ✓
- Secrets write-only → Task 1 `read_env_status` (presence only) + tests in Tasks 1 & 3. ✓
- Env-name allowlist → Task 1 `write_env` + tests. ✓
- Comment-preserving atomic `.env` upsert + os.environ mirror → Task 1 `write_env` + tests. ✓
- config.yaml validation + line-preserving atomic write → Task 2 + tests. ✓
- provider→env-var mapping (`env:` deps) → Task 1 `env_vars_from_deps` + test. ✓
- UI: two tabs, capability menu, masked key inputs, disable, setup offers/runtime warnings, settings card → Task 4. ✓
- README secret note + skill note → Tasks 4 & 5. ✓
- Out of scope (launcher, creative conversation, arbitrary keys, preferred-provider persistence) → not implemented. ✓

**2. Placeholder scan:** Every code step contains complete code; every command has expected output. No TBD/"handle errors"/"similar to". ✓

**3. Type consistency:** `write_env(env_path, updates: dict[str,str|None])`, `write_settings(config_path, updates: dict)`, `read_env_status -> {VAR:{"set":bool}}`, `read_settings -> {section:{key:val}}`, `capability_menu -> {capabilities,composition_runtimes,runtime_warnings,setup_offers}` are used identically in Task 3 routes and Task 4 fetches. `EnvUpdate.updates`/`SettingsUpdate.updates` match the frontend POST bodies (`{updates:{...}}`). `_split_inline_comment` defined in Task 1, reused in Task 2. Asset/run-tab field names unchanged from v1. ✓
