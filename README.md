# ACE Lab (v0.1.1)

**a fully vibe alpha-ing system**

Local-first multi-agent quantitative research workbench and Electron desktop orchestrator built for **WorldQuant BRAIN** alpha discovery, evolution, ranking, and project governance.

## What’s new in v0.1.1

Telegram alerts cover BRAIN authentication and expiry. The durable Alpha DB supports incremental sync. Local research budgets can be unlimited, and routine approvals can run automatically. Bot Auto-Submit is a separate opt-in. The desktop release includes a docked BRAIN WebView and removes the Persona selector. Agents use WebView only for Community, official notices, rules and documentation, current Themes or competitions unavailable locally, and human sign-in or Persona verification. Use local Alpha DB, Studio and Master tools for alpha research, catalog discovery and simulations.

## Prerequisites & External Materials (Not Included)

> [!IMPORTANT]
> **ACE Lab runs standalone** using its built-in `BrainClient` (`httpx`) — no `ace_api` Python package is required to start the app.
>
> This repository does **not** include any proprietary WorldQuant BRAIN `ace_api` / `ace_lib` libraries, `ace_api` documentation, API keys, credentials, browser sessions, or local simulation databases. If you want AI agents to consult your own external `ace_api` docs or reference materials, place them locally outside git. All runtime data, SQLite databases, and session secrets stay inside `.ace-lab/` (excluded via `.gitignore`).

Requirements:
- **Python** `3.12+`
- **Node.js** `20+` and `npm`
- **Git** (required for workspace checkpoints)
- Optional agent CLIs (configured in `config/routing.toml`): `agy` (Antigravity ACP) and/or `@agentclientprotocol/codex-acp` (Codex ACP) — or connect OpenRouter, OpenAI, Anthropic, Gemini, or Ollama via **Agents & Skills → Add Provider** using environment variable names.

## Highlights

- **Standalone Embedded Quant Engine (`127.0.0.1:8788`)**: FastAPI + SQLite WAL engine covering simulation tracking, local catalog screening, FastExpr validation, correlation checks, and session management with zero external daemon required.
- **AI Missions & Auto-Orchestrator**: Launch full-workflow research blueprints (`power_pool_hunt`, `regular_evolve`, `atom_single_dataset`, `super_alpha_combo`, `rescue_and_tune`, `submission_prep`) with a 5-stage live stepper (`Discover → Synthesize → Orchestrate → Human Gate → Triage`), auto-resume after approval, `max_cycles` cap, pause-on-rejection, and `Orchestrator Log`.
- **Auto-Approve** supports project presets, per-mission research overrides, optional UTC simulation limits, Sweep Pending, a kill switch and a rolling audit log. Bot Auto-Submit has separate operator controls.
- **Live Jobs & Activity Monitor**: Real-time job telemetry (`percent`, `elapsed_ms`, `eta_seconds`, rolling step logs, result summaries, cooperative cancellation) unified across `Quant Jobs`, `Agent Threads`, `Active Missions`, and `Master Runs` — accessible from the global Titlebar `Jobs` slide-over drawer and the full-width `Live Jobs & Activity` tab.
- **Master Regular & Master SuperAlphas**: Multi-engine Regular orchestration (7 engines across `REGULAR`, `POWER_POOL`, `ATOM`, with a tucked-away `Manual Override` drawer) and SuperAlpha pipeline (`SELECTION` + `COMBO` validation, 0-spend Source Manifest, 8×8 MAP-Elites).
- **Alpha Rankings & Submission Copilot**: Track-separated H-Score rankings (`POWER_POOL`, `REGULAR`, `ATOM`, `SUPER`) with local PnL correlation and governed review batch staging.
- **85 MCP Tools & 13 Progressive-Disclosure Skills**: Stdio/HTTP MCP server exposing typed research, catalog, master, super, ranking, webview, and governance tools backed by 13 modular skills synced to project workspaces.
- **Electron Desktop App & WebView Lab**: Native desktop shell with custom `acefile://` protocol, persistent origin-restricted browser tabs, and safe agent web inspection.

## Repository Layout

- `backend/` — Python package (`ace_lab`): FastAPI API, SQLite repositories, embedded Quant Engine, ACP orchestrator, governance/auto-approve engine, and MCP server.
- `frontend/` — React 18 + TypeScript + Vite 5 dark research workbench UI.
- `desktop/` — Electron 35 desktop shell and WebView RPC bridge.
- `config/` — Default `lab.toml`, `routing.toml`, `permissions.toml`, 5 agent personas (`critic` locked to `read`), and 13 skill extensions.
- `run.ps1` — Portable PowerShell launcher for web mode (`http://127.0.0.1:8788`).
- `run-desktop.ps1` — Portable PowerShell launcher for the Electron desktop app.

## Quick Start

### 1. Install Dependencies

> [!NOTE]
> Editable install (`-e`) is **required** so ACE Lab locates `config/` and `frontend/dist/` from the repository root.

**Windows (PowerShell):**

```powershell
# Python backend (from repo root)
python -m venv .venv
.\.venv\Scripts\pip install -e "./backend[dev]"

# Frontend
Set-Location frontend
npm install
npm run build

# Electron desktop shell (optional)
Set-Location ..\desktop
npm install
npm run build
Set-Location ..
```

**macOS / Linux (`bash` / `zsh`):**

```bash
# Python backend (from repo root)
python3 -m venv .venv
./.venv/bin/pip install -e "./backend[dev]"

# Frontend
cd frontend && npm install && npm run build && cd ..

# Electron desktop shell (optional)
cd desktop && npm install && npm run build && cd ..
```

### 2. Launch

**Windows (PowerShell):**

```powershell
# Desktop app (recommended)
.\run-desktop.ps1

# Or web server + UI at http://127.0.0.1:8788
.\run.ps1
```

**macOS / Linux (`bash` / `zsh`):**

```bash
# Web server + UI at http://127.0.0.1:8788
ACE_LAB_HOME="$PWD/.ace-lab" ./.venv/bin/python -m ace_lab serve --host 127.0.0.1 --port 8788

# Or Electron desktop shell (after building frontend & desktop)
ACE_LAB_HOME="$PWD/.ace-lab" ./desktop/node_modules/.bin/electron desktop/dist/main.js
```

Runtime state is written to `./.ace-lab/` by default (override with `ACE_LAB_HOME`). The desktop sidecar automatically resolves Python from `ACE_LAB_PYTHON` → `./.venv` → `../.venv` → `python`/`python3` on `PATH`.

### 3. First-Run Setup (Fresh Install)

On a fresh clone, `.ace-lab/` starts empty (`0` datasets, `0` fields, `0` operators). Complete these four steps once after opening the app:

1. **Create your first project & sync skills**: Open **Workspace & Notes → Projects** (or run `ace-lab init --name "My Alpha Lab" --research-type alpha`) and click **Sync Skills (`13/13`)**.
2. **Connect an AI Agent / LLM provider**: Use the preconfigured ACP CLIs (`agy` / `codex-acp`), **or** go to **Agents & Skills → Add Provider** (OpenRouter, OpenAI, Anthropic, Gemini, or Ollama). Set your API key environment variable before launching (e.g. `$env:OPENROUTER_API_KEY="..."` on PowerShell or `export OPENROUTER_API_KEY="..."` on bash/zsh), then assign task routing to your provider.
3. **Sign in to WorldQuant BRAIN & refresh account scope**: Click **BRAIN · Sign in** on the Titlebar (supports Biometric / Persona verification if prompted), then click **Refresh Account Options** to load valid `region / delay / universe / neutralization` choices for your account.
4. **Populate the local catalog**: Open **Data & Catalog** and sync **Operators / Datasets / Fields** for your target scope (and optionally sync existing alphas in **Portfolio & Ops**).

### Telegram Notifications Setup

For optional BRAIN sign-in and expiry alerts, create a bot with BotFather, start a chat with it and use your numeric chat ID. In Windows PowerShell, replace the placeholders locally.

```powershell
setx ACE_LAB_TELEGRAM_BOT_TOKEN "<token_from_BotFather>"
setx ACE_LAB_TELEGRAM_CHAT_ID "<numeric_chat_id>"
setx ACE_LAB_TELEGRAM_ENABLED "true"
```

You can also enable alerts with top-level `telegram_enabled = true` in `config/lab.toml`. Optional environment settings default to `ACE_LAB_TELEGRAM_EXPIRY_WARNING_SECONDS=900`, `ACE_LAB_TELEGRAM_POLL_SECONDS=60.0` and `ACE_LAB_TELEGRAM_MAX_RETRIES=5`.

Open a new terminal after `setx`, restart ACE Lab and check `GET http://127.0.0.1:8788/api/studio/meta/capabilities` for `"telegram_enabled": true`. ACE Lab does **not** auto-load `.env`. No real secrets are stored in the repository. Keep credentials out of source files and logs.

### 4. CLI Reference

```powershell
ace-lab status --json
ace-lab mcp --list-tools
ace-lab mcp
ace-lab init --name "My Research" --research-type alpha
ace-lab watch tick --project <project_id>
ace-lab gate --item <item_id> --gate hypothesis_register
ace-lab export --project <project_id>
```

## Safety Boundaries

- **Bot Auto-Submit is OFF by default.** A human can set `allow_bot_submit` through Approvals or `PATCH /api/v1/projects/{project_id}/auto-approve` without restarting. Global `bot_submit_enabled = true` or `ACE_LAB_BOT_SUBMIT_ENABLED=true` also opts in. Explicit environment `false` or `0` locks all projects. Presets, missions and MCP tools cannot grant this permission.
- Only `ace_lab_hub_propose_dispatch` can request automated dispatch of a sealed review. It requires Auto-Approve on, a writable project thread, the kill switch off, fresh and complete official BRAIN checks with every result `PASS`, and remaining UTC quota. The operator’s `daily_submit_cap` defaults to 4. Zero blocks all submissions. Agents may lower the cap. Each submission rechecks policy and records actor, evidence, quota and outcome in the audit log. Direct Studio, WebView and generic submit or confirm actions stay blocked.
- **Opt-in Auto-Approve**: New projects start with Auto-Approve **OFF** (`enabled: false`). Enable it in **Approvals** with explicit sim caps and an always-available red **Kill Switch**.
- **Loopback Only & Secret Redaction**: Services bind strictly to loopback (`127.0.0.1`), API keys are referenced only by environment variable name, and credentials are scrubbed from logs, audit entries, and exports.

## Verification & Tests

```powershell
# Backend tests & lint
Set-Location backend
pytest -q
ruff check ace_lab tests

# Frontend typecheck & build
Set-Location ..\frontend
npm run typecheck
npm run build

# Desktop tests
Set-Location ..\desktop
npm test
```

## License

MIT — see [LICENSE](LICENSE).
