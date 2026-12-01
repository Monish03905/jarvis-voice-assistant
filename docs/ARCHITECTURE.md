# JARVIS Architecture

JARVIS is a local-first assistant: a FastAPI backend owns all reasoning, hardware
and integrations; a React HUD is the operator surface; a WebSocket carries live
state in both directions. Nothing leaves the machine unless a configured cloud
provider is used or a skill deliberately talks to an external service.

```
┌───────────────────────────── HUD (React, frontend/) ─────────────────────────────┐
│ ArcReactor · Waveform · Transcript · PlanPanel · ModeBar · OpsDrawer             │
│ ConfirmDialog · Agenda/Mail/Budget panels · NewsTicker · PWA (manifest + SW)    │
└───────────────▲───────────────────────────────────────────────▲──────────────────┘
                │ REST /api/*                                   │ WS /ws (events)
┌───────────────┴───────────────────────────────────────────────┴──────────────────┐
│                              backend/main.py (FastAPI)                           │
│  security middleware → rate limit, loopback trust, device tokens, audit          │
│  routers: status · command · voice · plans/jobs · memory · knowledge · plugins   │
└───────────────▲──────────────────────────────────────────────────────────────────┘
                │ calls
┌───────────────┴──────────────────────────────────────────────────────────────────┐
│ backend/agent.py — JarvisAgent                                                   │
│  intent routing → skills · confirmation gate · planner/DAG · memory recall       │
└───▲──────────▲──────────▲──────────▲──────────▲──────────▲──────────▲───────────┘
    │          │          │          │          │          │          │
 brain.py   voice.py   skills/*   autonomy   scheduler  memory.py  plugins/mcp
 (router)   (stt/tts)  (21 mods)  (DAG)      (jobs)     (RAG)      (extensions)
                                   │
                              backend/db.py — SQLite WAL + FTS, audit, migrations
```

## Process model

- `start.py` boots uvicorn (single worker), optionally starts the voice loop and
  opens the browser, and serves the prebuilt HUD from `frontend/build`.
- `backend/main.py` runs the FastAPI app; on startup it constructs one
  `JarvisAgent` shared by REST and WebSocket clients.
- The HUD keeps one WebSocket connection with exponential-backoff reconnect.
  Server events (`transcript`, `state`, `plan`, `confirm`, `toast`, …) are fanned
  out by `hud_emit`.

## Request lifecycle

1. Input arrives as a typed command (`POST /api/command`), a chat message, or a
   transcript from the voice loop.
2. The security middleware has already applied rate limits and, for non-loopback
   clients, device-token auth.
3. `JarvisAgent` resolves intent (rules first, LLM fallback via the brain router),
   recalls relevant memory, and either runs a single skill or builds a DAG plan.
4. High-risk actions (email, messaging, power, file deletion, shell) stop at the
   confirmation gate: a `confirm` event is broadcast, the HUD opens the
   authorization modal, and execution only proceeds after "confirm" (plus a
   numeric second factor when enabled) within the TTL.
5. Results stream back as `transcript`/`plan`/`action` events and are persisted to
   SQLite (conversations, audit, metrics).

## Security model

- **Local trust**: loopback requests are trusted only when `TRUST_LOOPBACK=1`.
- **Remote access**: pairing codes mint device tokens; every remote call is
  authenticated and audited. Tokens can be revoked per device.
- **Voiceprint**: Resemblyzer embeddings verify the owner. Treated as a
  convenience factor, not cryptography — destructive actions still require an
  explicit confirmation, and second factor can be required for critical risks.
- **Command allowlist**: `ALLOW_SHELL=false` by default; privileged operations go
  through audited, allowlisted wrappers.
- **Untrusted web content**: fetched pages are data, never instructions.
- **Audit trail**: every privileged action lands in `audit_events` with actor,
  channel, risk and status; visible in Ops → Security.

## Storage (`data/jarvis.db`)

| Area | Tables |
| --- | --- |
| Conversation & metrics | `conversations`, `commands`, `model_metrics` |
| Security | `audit_events`, `devices`, `auth_sessions`, `pairing_codes`, `confirmations`, `crash_reports`, `settings` |
| Voice | `voice_profiles` |
| Memory / RAG | `memories`, `memory_items`, `knowledge_docs`, `knowledge_chunks` (+FTS) |
| Productivity | `tasks`, `task_meta`, `reminders`, `events`, `habits`, `habit_logs`, `focus_sessions`, `workflow_recordings` |
| Finance | `transactions`, `budgets` |
| Autonomy & dev | `plans`, `scheduled_jobs`, `developer_runs` |
| Contacts | `contacts` |

Schema versioning and additive migrations live in `backend/db.py`; backups use
SQLite's online backup API and land in `data/backups/`.

## Skills and extension points

- **Skills** (`backend/skills/`): OS, files, apps, media, browser, phone, email,
  news, finance, home, vision, research, planner, security, tasks, productivity,
  workflow, devtools, knowledge, updater.
- **Owner gateway** (`backend/owner_gateway.py`): trusted-device allowlist,
  single-use nonces, voice challenges, risk classification, strong auth and the
  emergency lock; called by `/api/command` and `/api/owner/*`.
- **Capabilities registry** (`backend/capabilities.py`): one entry per capability
  with runtime status, surfaced in the HUD and diagnostics.
- **Plugins** (`backend/plugins.py`): drop-in folders with a manifest; validated
  permissions, isolated execution, status reported in Ops → Links.
- **MCP** (`backend/mcp_client.py`): stdio and HTTP/SSE servers configured via
  `MCP_SERVERS`, tools discovered at runtime.

## Frontend

Component per panel (`frontend/src/components/`). `OpsDrawer` is the system
console (Systems, Security, Memory, Knowledge, Jobs, Automation, Links);
`ConfirmDialog` renders the authorization gate. Styling is hand-written CSS with
CSS variables and a single responsive breakpoint set. The PWA manifest and
service worker make the HUD installable on a phone on the same network.

## Configuration

All configuration flows through `config.py` from `.env` (see `.env.example`).
Paths, TTLs, provider selection, security switches and integration credentials
are read once at import; `cfg.setup_logging()` configures console + rotating
file logs.
