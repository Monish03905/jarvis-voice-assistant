# JARVIS Development Roadmap

Status of the JARVIS 2.0 upgrade specification (20 sections) as of **2026-12-01**.
Version: **3.2.0**. Every item marked done has working code plus tests or a
verified manual pass; anything waiting on user-side credentials is called out.

Legend: `[x]` shipped · `[~]` shipped, awaiting user-side setup · `[ ]` not started

---

## Phase 0 — Stabilization and capability registry

- [x] Audit of the legacy project; broken modules fixed or replaced
- [x] Capability registry with per-feature status (`ready`, `needs_dependency`, `needs_setup`, `planned`) — 60+ entries in `backend/capabilities.py`
- [x] SQLite schema migrations, WAL mode, FTS indexes (`backend/db.py`)
- [x] Deterministic start path: `start.py` (port, browser, voice flags) serving `frontend/build`
- [x] `/healthz`, `/readyz`, `/api/status`, `/api/capabilities`

## Phase 1 — Security and permissions

- [x] Owner voiceprint enrollment and lock (Resemblyzer, threshold configurable)
- [x] Confirmation dialog for destructive / external actions (WS `confirm` event + HUD modal)
- [x] Optional numeric second factor with TTL, anti-replay window and expiry audit
- [x] Audit log for every privileged action (`audit_events`, `/api/audit`)
- [x] Rate limiting, loopback trust, paired-device tokens for remote access
- [x] Emergency stop / privacy mode kill switches
- [x] `ALLOW_SHELL=false` by default; allowlisted commands only
- [x] Confirmation TTL and second-factor TTL configurable; timeouts audited

## Phase 2 — Voice 2.0

- [x] Wake word ("Hey Jarvis") + VAD gate
- [x] Speaker verification on every wake and command
- [x] Barge-in aware microphone loop; state machine broadcast to HUD
- [x] Voice diagnostics endpoint (`/api/voice/diagnostics`), profile management
- [x] TTS via edge-tts with local fallback

## Phase 3 — Brain router and model reliability

- [x] Router across Ollama (local default) and cloud providers with health tracking
- [x] Circuit breaker, retry/backoff, latency metrics (`/api/model/metrics`, `/api/model/health`)
- [x] Context compression and intent validation/repair (`validate_intent`)
- [x] SSE streaming chat (`/api/chat/stream`)
- [x] Offline benchmark endpoint (`/api/model/benchmark`)

## Phase 4 — Computer and developer automation

- [x] App launch/close, window focus, volume/brightness, power controls
- [x] File operations with recycle bin, search, archive
- [x] Project scaffolding, git helpers, test runners (`backend/skills/devtools.py`)
- [x] Backup before edit and rollback for project actions (`/api/dev/backups`, restore with audit)
- [x] Workflow recording and replay (`/api/workflows`)

## Phase 5 — Vision

- [x] Screen capture + OCR text extraction (`/api/vision/*`)
- [x] Camera frame analysis, QR/barcode decoding
- [x] Face detection model auto-download and presence baseline checks (`vision_extra`)

## Phase 6 — Autonomous execution

- [x] DAG-based plan executor with dependency edges, retries and cancellation (`/api/plans/dag`)
- [x] Plan persistence, resume, step events streamed to the HUD
- [x] Cron-like scheduler with repeat jobs (`/api/jobs`, `backend/scheduler.py`)

## Phase 7 — Memory and RAG

- [x] Layered memory (working / long-term / preferences) with importance and pinning
- [x] Secret blocking and expiry (`/api/memory`, export/import)
- [x] Document ingestion + FTS hybrid search and grounded answers (`/api/knowledge`, `/api/knowledge/ask`)

## Phase 8 — Productivity

- [x] Tasks, agenda, reminders, ICS calendar import (`/api/agenda`, `/api/tasks`)
- [x] Email intelligence: multi-account IMAP/SMTP, summaries, contact import
- [x] Habits, focus sessions, daily/weekly reports (`/api/habits`, `/api/focus`, `/api/reports/daily`)
- [x] Budget ledger and advisor (`/api/money`)

## Phase 9 — Browser and research

- [x] Chrome automation for YouTube, WhatsApp Web, Instagram
- [x] Deep research pipeline with citation-aware summaries (`/api/research`)
- [x] Web content treated as untrusted input

## Phase 10 — Hardware

- [x] CPU/GPU/RAM/disk/battery/thermal telemetry (`/system-stats`, `/api/vitals`)
- [x] GPU stats via nvidia-smi, disk health, network counters
- [x] Privileged power actions behind confirmation

## Phase 11 — Home Assistant

- [~] Entity listing and service calls (`/api/home`) — set `HASS_URL` / `HASS_TOKEN`
- [ ] Device-specific dashboards (optional future work)

## Phase 12 — Notifications and presence (merged into 13)

- [x] HUD toasts, WS event bus, PWA notifications

## Phase 13 — Cinematic HUD 2.0

- [x] Arc reactor core, waveform, scanline backdrop, responsive layout
- [x] Mode bar (normal/developer/research/system/vision/security/autonomous)
- [x] Ops Drawer: Systems, Security, Memory, Knowledge, Jobs, Automation, Links
- [x] Authorization modal with risk chip, countdown, optional numeric code
- [x] Live transcript, execution plan view, mail/ledger/agenda panels
- [x] Mobile-friendly layout

## Phase 14 — Plugins and MCP

- [x] Local plugin loader with manifest validation and permission checks (`/api/plugins`)
- [x] MCP client (stdio + HTTP/SSE) with per-server tool discovery (`/api/mcp/*`)

## Phase 15 — Mobile PWA and pairing

- [x] Installable PWA (manifest + service worker), responsive HUD
- [x] Pairing code flow, device tokens, revocation (`/api/pair`, `/api/devices`)

## Phase 16 — Proactive suggestions

- [x] Contextual suggestions from agenda, vitals and news
- [x] Briefing command ("good morning") composing agenda + news + health

## Phase 17 — Production readiness

- [x] Structured, rotating file logging (`logs/jarvis.log`, `LOG_JSON=1` for JSON lines)
- [x] `/api/diagnostics` (secret-free) and `python tools/diagnose.py` zip bundles
- [x] One-command Windows installer (`install.ps1`)
- [x] CI: Windows backend tests, Linux compile check, frontend build (`.github/workflows/ci.yml`)
- [x] Version constant (`config.VERSION`) surfaced in status/health
- [x] Docs: `README.md`, `docs/ARCHITECTURE.md`, `docs/OPERATIONS.md`, this roadmap
- [x] 100 offline unit tests (`python -m unittest discover -s tests`)

## Phase 18 — Offline-first operation and open-weight models

- [x] `OFFLINE_MODE=auto|on|off` with a cached network probe (`backend/connectivity.py`)
- [x] Offline routing drops Kimi/Gemini/OpenAI/Claude and keeps Ollama + local servers
- [x] `LOCAL_LLM_BASE_URL` support for llama.cpp, LM Studio, vLLM and SGLang (`/v1`)
- [x] Kimi K3 (2.8T open-weight MoE) provider with reasoning-effort control
- [x] Streaming for OpenAI-compatible local providers (low-latency speech)
- [x] Offline TTS: cached Edge clips still play, otherwise local SAPI (`pyttsx3`)
- [x] Weather, news, search, Wikipedia and research answer instantly when offline
- [x] Offline state exposed in `/api/status`, `/api/model/health` and diagnostics
- [x] `docs/OFFLINE.md` with hardware tiers and serving commands
- [ ] User-side: install Ollama model and/or start a local server (see docs/OFFLINE.md)

## Phase 19 — Autonomous engineering

- [x] Multi-agent roles (planner, architect, coder, reviewer, tester, researcher) with persisted delegated runs (`backend/agents.py`, `/api/agents/*`)
- [x] Self-evolution proposals limited to safe paths, explicit confirmed apply, project backup, auto-rollback on failing tests (`backend/evolution.py`, `/api/evolution/*`)
- [x] Autonomous coding factory: background plan-edit-test-fix loop with iteration cap, per-edit rollback and cancellation (`backend/coding_factory.py`, `/api/factory/*`)
- [x] Refuses JARVIS's own source in the factory; self-changes only through reviewed proposals
- [x] New capability entries (`agents`, `evolution`, `factory`) and `AGENTS_ENABLED` / `EVOLUTION_ENABLED` / `FACTORY_ENABLED` flags
- [x] 15 new offline tests (131 total) covering delegation, path guards, rollback and cancellation
- [x] `docs/AUTONOMY.md` with endpoints, limits and safety model
- [ ] HUD panels for agents, evolution and factory (API is ready; HUD 3.0 work)

## Phase 20 — Autonomous software factory

- [x] One-goal builds through a fixed pipeline: spec → architecture → code generation → dependency check → app start → tests → security scan → latency check → docs → deployment files
- [x] Generated app is complete and runnable: FastAPI + SQLite, PBKDF2 auth and signed tokens, per-user CRUD, summary dashboard, SQL migration, vanilla-JS frontend, unittest suite, Dockerfile and README
- [x] Deterministic domain presets (expense, task, contact, inventory, note, booking) keep builds working offline; model tailoring is used only while a brain is online
- [x] Real verification: the app is spawned on a loopback port and hit over HTTP, the generated tests run, the code is scanned for eval/exec/shell/hardcoded secrets, and health latency is measured
- [x] Persistence in `software_builds` with per-stage status/progress, cancellation, preview and preview-stop endpoints, and the `/software` factory page
- [x] `SOFTWARE_ENABLED`, `SOFTWARE_MAX_FIX_ROUNDS`, `SOFTWARE_RUN_TIMEOUT`, `SOFTWARE_DIR` and a `software_factory` capability entry
- [x] 9 new offline tests (140 total) covering spec parsing, token-free rendering, full build, generated tests, security scan and preview
- [x] `docs/SOFTWARE_FACTORY.md` with endpoints, safety model and honest limits
- [ ] Browser-driven end-to-end verification (HTTP plus the generated API suite today)
- [ ] Deployment execution and rollback (files are prepared and validated only)
- [ ] Component frontend option (React) for richer generated UIs

## Phase 21 — Debugging engine and guarded self-improvement

- [x] Failure parser for unittest/pytest output: failing test, exception type, message, `file:line`, numbered snippet, category and fix hint; unrecognised output never counts as green
- [x] `POST /api/debug/diagnose` persists runs in `debug_runs`; `GET /api/debug/runs` and `/runs/{id}` expose history and reports
- [x] `POST /api/debug/repair` with bounded model rounds, project backup, per-file rollback when the suite ends red, and a `needs_model` result instead of blind edits (`DEBUG_ENABLED`, `DEBUG_MAX_FIX_ROUNDS`)
- [x] Self-evolution applies patches in a throwaway git worktree when the repo is clean, promotes only green runs, and falls back to in-place verification for non-git or dirty trees (`EVOLUTION_ISOLATE`)
- [x] Skill versioning: SHA-256 + content snapshots of `backend/skills/`, drift and inter-snapshot diffs, guarded restore with backup, test run and automatic rollback, security module protected (`SKILL_VERSIONING`, `/api/skills/versions`)
- [x] Successful evolution edits under `backend/skills/` record a labelled snapshot automatically
- [x] New capabilities `debug_engine` and `skill_versions`; 20 new offline tests (160 total)
- [x] `docs/DEBUGGING.md` plus updates to `docs/AUTONOMY.md`, README, operations table and `.env.example`
- [ ] Browser-driven end-to-end verification for repairs (unit/API suites today)
- [ ] AST/symbol-level repair instead of model whole-file rewrites
- [ ] Skill snapshots for plugins and the frontend build, beyond `backend/skills/`

## Phase 22 — Personal device ecosystem and owner gateway

- [x] Trusted-device allowlist in SQLite, seeded with **Nothing Phone 2a Plus** and **Dell laptop** only; unlisted devices are refused at pairing and at the remote API gate (`backend/owner_gateway.py`, `trusted_devices`)
- [x] Owner Authorization Gateway shared by `/api/command`, `/api/owner/authorize` and available to agents/plugins: voice score → trusted device → single-use nonce → voice challenge → risk → confirm/strong auth (`authorize()`)
- [x] Risk policy: low runs, medium needs `confirm=true`, high needs `confirm=true` plus the numeric code or owner PIN; laptop-side destructive commands keep the agent's own modal
- [x] Anti-replay: single-use device-bound nonces for remote writes and random challenge phrases a recording cannot answer
- [x] Emergency lock, manual and automatic after `AUTH_MAX_FAILURES` denials; local unlock, PIN/code for remote; `/api/owner/attempts` for monitoring
- [x] Multi-recording voice enrollment with cross-sample embedding consistency and pitch checks (`/api/voice/enroll/samples`); WAV decoding for phone recordings
- [x] QR/URI pairing payload (`/api/pair/payload`) with optional QR PNG; device revocation already deletes sessions
- [x] Three new capability entries (`owner_gateway`, `trusted_devices`, `emergency_lock`); 21 new offline tests (181 total)
- [x] `docs/DEVICE_ECOSYSTEM.md` plus README, architecture, operations and `.env.example` updates
- [x] Windows desktop client (phase 3): `desktop/jarvis_tray.py` supervisor with tray, states, emergency lock, autostart and single-instance guard; installer `desktop/install.ps1`
- [~] Android companion (phase 4): scaffolded in `android/` (Compose, Room, QR onboarding, biometric gate, visible foreground mic, server-side voice verify); not compiled or run on a device here
- [x] Remote WebSocket clients need a paired trusted session, an unlocked gateway, and their commands pass through the same authorization pipeline
- [ ] End-to-end encrypted transport beyond TLS plus a private tunnel (phase 5)

## Phase 23 — Device hub, shared tasks and client applications (4.0)

- [x] SQLite tables and config for `hub_devices`, `hub_commands`, `hub_tasks`, `hub_task_events`; additive migration on start-up
- [x] `backend/device_hub.py`: trusted-device registry, TTL queue with idempotency keys, at-least-once delivery until ack, offline sweep, notifier hooks
- [x] `backend/task_engine.py`: fixed state machine, checkpoints, events, cancel, pause-on-restart recovery, retry and reassign to trusted devices
- [x] HTTP routes `/api/hub/*` plus WebSocket messages (`device.hello`, `hub.ready`, `hub.command`, `hub.result`, `task.event`) over the existing authenticated socket
- [x] `POST /api/voice/verify`: phone WAV scored against the enrolled laptop voiceprint, with decode/length guards
- [x] HUD **OPS → Devices** tab: hub summary, pairing QR, trusted list and shared tasks (`frontend/src/components/DevicePanel.jsx`)
- [x] Windows tray supervisor (`desktop/jarvis_tray.py`, `install.ps1`, `uninstall.ps1`) with autostart, emergency lock and crash restart
- [x] Android companion scaffold (`android/`): Kotlin 2.0, Compose, Room/KSP, OkHttp, CameraX + ML Kit QR, EncryptedSharedPreferences, biometric gate, foreground microphone service, nonce-carrying commands
- [x] `qrcode[pil]` dependency for pairing PNGs; `docs/HUB.md`, README, operations and `.env.example` updates
- [x] 11 new Python tests (219 total, including 9 desktop-app tests) and 4 JVM tests for pairing URI parsing
- [ ] Compile and install the Android app on the Nothing Phone 2a Plus; verify camera, biometric, foreground service and hub loop on hardware
- [ ] Verify the tray icon rendering on Windows hardware (logic covered by offline tests only)
- [ ] End-to-end encrypted transport for LAN/tunnel use (TLS only today)

---

## User-side setup still pending

These are environmental, not code gaps. The same list lives in the README under **Finish setup** so it is visible to anyone cloning the repo.

- [~] Enroll owner voiceprint (HUD → "Enroll my voice" or `/api/voice/enroll`)
- [~] Link mail accounts: `python tools/link_email.py` (or `MAIL_<LABEL>_*` in `.env`)
- [~] Optional: `python tools/collect_keys.py` for cloud brain keys
- [~] Optional: Home Assistant `HASS_URL` / `HASS_TOKEN`
- [~] Optional: `MCP_SERVERS` for external tool servers
- [~] One-time WhatsApp Web QR scan, Phone Link sign-in

## Known limitations

- Windows-first: hardware, window and Phone Link skills require Windows; the
  server core runs elsewhere but those capabilities report `needs_dependency`.
- Voiceprint verification is convenience-grade authentication, not a
  cryptographic guarantee; destructive actions still require confirmation.
- WhatsApp/Instagram automation depends on their current web UIs.
