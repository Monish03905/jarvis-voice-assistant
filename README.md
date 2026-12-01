# JARVIS — Voice-First Desktop Assistant for Windows

**Just A Rather Very Intelligent System** — a local-first, voice-controlled AI assistant for Windows that actually operates your computer.

JARVIS listens for **"Hey Jarvis"**, verifies that the speaker is you, reasons with a local LLM, and then acts: opening apps, moving files, sending messages, placing calls, running multi-step plans, reading the screen, diagnosing hardware, and reporting back out loud inside a cinematic HUD.

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-18-61DAFB?logo=react&logoColor=black)
![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6?logo=windows&logoColor=white)
![Local-first](https://img.shields.io/badge/Brain-Local%20Ollama-6B5B95)

```text
"Hey Jarvis"  →  voiceprint check  →  intent  →  action  →  spoken answer
```

> **Status — work in progress.** The backend, skill modules, and React HUD are implemented, and text commands through the HUD or `POST /api/command` are the verified path. The voice pipeline (wake word → STT → speaker check) is implemented but still being validated on the development machine — expect rough edges there, and run the no-microphone check below first. JARVIS **4.0** adds the owner gateway, a secure device hub with shared tasks, a Windows tray supervisor and an Android companion scaffold ([docs/HUB.md](docs/HUB.md)); the Android app has not been run on a device here.

**At a glance**

| | |
| --- | --- |
| What it is | A Windows desktop assistant you talk to: it verifies it is you, plans with a local LLM, then actually operates the PC |
| Stack | Python 3.10 · FastAPI · React 18 HUD · Ollama · Resemblyzer voiceprint · Windows UI Automation |
| Run it | `.\install.ps1` → `.\.venv\Scripts\python.exe start.py` (HUD at `http://127.0.0.1:8000`) |
| No microphone? | Start with `--no-voice` and drive it by text |
| Devices | Dell laptop + Nothing Phone 2a Plus are the only trusted clients; a Windows tray supervisor, a device hub with shared tasks, and an Android companion scaffold live in the repo |
| Privacy | Offline brain by default; cloud models and keys are opt-in |

## Contents

- [Why this project](#why-this-project)
- [What it can do](#what-it-can-do)
- [Requirements](#requirements)
- [Quick start](#quick-start)
- [Verify it runs without a microphone](#verify-it-runs-without-a-microphone)
- [First five minutes](#first-five-minutes)
- [Finish setup](#finish-setup)
- [Command cookbook](#command-cookbook)
- [Voice pipeline](#voice-pipeline)
- [Architecture](#architecture)
- [Project layout](#project-layout)
- [Operating modes](#operating-modes)
- [Plans and agenda](#plans-and-agenda)
- [Vision, hardware, research, smart home](#vision-hardware-research-smart-home)
- [Keys and accounts](#keys-and-accounts)
- [Offline mode and local brains](#offline-mode-and-local-brains)
- [Agents, self-evolution and the coding factory](#agents-self-evolution-and-the-coding-factory)
- [Software factory](#software-factory)
- [Debugging engine and skill versioning](#debugging-engine-and-skill-versioning)
- [Personal device ecosystem](#personal-device-ecosystem)
- [Email accounts](#email-accounts)
- [Browser automation and phone](#browser-automation-and-phone)
- [API surface](#api-surface)
- [Testing](#testing)
- [Operations, diagnostics, and CI](#operations-diagnostics-and-ci)
- [Safety and privacy](#safety-and-privacy)
- [Troubleshooting](#troubleshooting)
- [Credits](#credits)

## Why this project

- **It does real work.** Not a chat wrapper — JARVIS drives Windows through window management, UI Automation, Selenium, `pycaw`, `psutil`, and Windows OCR.
- **It knows who is talking.** A Resemblyzer voiceprint is required before voice commands are obeyed; unverified voices are refused.
- **It runs offline.** The default brain is Ollama on your machine. Cloud models are optional fallbacks, never a requirement.
- **It plans.** Known workflows become deterministic step lists; open-ended goals are planned by the local model and validated against a safe action allow-list.
- **It has a safety model.** Emergency stop, privacy mode, confirmation gates, an allow-listed planner, and prompt-injection fencing around untrusted web content.
- **It looks the part.** The React HUD shows reactor state, waveform, vitals, GPU/thermals, agenda, execution plans, transcript, mail, budget, and world news.

## What it can do

| Area | Capability | Try saying |
| --- | --- | --- |
| **Voice** | Wake word, British TTS, owner-only voiceprint | *"Hey Jarvis"* → *"What's the weather?"* |
| **Power** | Shutdown, restart, sleep, hibernate, lock, cancel | *"Shut down in 5 minutes"* |
| **Apps & media** | Open/close apps, volume, mute, brightness, screenshots | *"Open VS Code"*, *"Set volume to 30"* |
| **Files** | Create, find, read, move, rename, delete to Recycle Bin, organize | *"Open the downloads folder"*, *"Find my resume PDF"* |
| **Browser** | YouTube playback, Google/YouTube search | *"Play lo-fi beats on YouTube"* |
| **Messaging** | WhatsApp Web and Instagram DMs through a dedicated Chrome profile | *"Send message to Ravi on WhatsApp saying I am late"* |
| **Phone** | Calls through Microsoft Phone Link, hang up, mute, call volume | *"Call Amma"*, *"Mute the call"* |
| **Email** | Multiple SMTP/IMAP accounts, read, send, contacts sync | *"Read my college email"*, *"Send an email from personal to Ravi about lunch"* |
| **Knowledge** | Keyless weather, world/tech/science news, Wikipedia, DuckDuckGo, math | *"World news"*, *"What is 12 percent of 4800?"* |
| **Planning** | Multi-step plans with progress in the HUD | *"Prepare my laptop for development"* |
| **Agenda** | Tasks, events, reminders, priorities, upcoming schedule | *"Add a task to call the bank tomorrow at 5"* |
| **Vision** | Windows OCR screen reading, screen/camera description with Gemini | *"Read my screen"*, *"Look at the camera"* |
| **Hardware** | GPU load/temps (NVIDIA), thermals, battery, disk, slowdown diagnosis | *"Why is my laptop slow?"*, *"Check my GPU"* |
| **Smart home** | Home Assistant lights, climate, scenes, status | *"Turn on the living room lights"* |
| **Research** | Deep-research markdown reports saved to `data/reports` | *"Deep research solid-state batteries"* |
| **Money** | Expense/income ledger, budgets, LLM budget advice | *"How much did I spend this month?"* |
| **Memory** | Notes, reminders, contacts, command history in SQLite | *"Remember that my locker code is 4412"* |
| **Ops** | Health report, dependency update check, plugin drop-in folder | *"Run a full diagnostic"* |

## Requirements

- **Windows 10/11**
- **Python 3.10+** (3.11 recommended)
- **Chrome** installed
- A **microphone** for voice control
- [Ollama](https://ollama.com) with two models:

```powershell
ollama pull qwen3.5:4b
ollama pull qwen3:0.6b
```

Optional:

- Microsoft Phone Link, signed in, for phone calls
- SMTP/IMAP app passwords for email
- WhatsApp Web / Instagram logins (one-time QR scan)
- `GEMINI_API_KEY` for screen and camera descriptions
- `HASS_URL` + `HASS_TOKEN` for Home Assistant
- Node.js 18+ only if you want to rebuild the HUD from source

## Quick start

One command on Windows (creates `.venv`, installs dependencies, seeds `.env`, builds the HUD if Node is present):

```powershell
git clone https://github.com/Monish03905/jarvis-voice-assistant.git JARVIS
cd JARVIS
.\install.ps1
.\.venv\Scripts\python.exe start.py
```

Manual path:

```powershell
python -m venv .venv
.venv\Scripts\activate

python -m pip install --upgrade pip
python -m pip install -r requirements.txt

copy .env.example .env      # then edit names, city, optional keys
python setup.py             # checks, voice enrolment, WhatsApp login, contacts
python start.py             # server + HUD at http://127.0.0.1:8000
```

The production HUD is already built in `frontend/build`, so no Node build is needed for normal use.

Useful launcher flags:

```powershell
python start.py --port 8080     # different port
python start.py --no-browser    # headless start
python start.py --no-voice      # type-only session
```

To rebuild the HUD after frontend changes:

```powershell
cd frontend
npm install
npm run build
```

## Verify it runs without a microphone

Start a type-only session first. This exercises the server, brain, database, skills, and HUD without touching the voice stack:

```powershell
python start.py --no-voice
```

Then, in a second terminal:

```powershell
curl http://127.0.0.1:8000/api/status
```

The HUD should show **LINK**, **MIC OFF**, and your mode pill. The status JSON should report `brain`, `voice`, `health`, `mode`, and `safety` blocks.

Interactive API docs live at `http://127.0.0.1:8000/docs` — every HUD action is a plain HTTP or WebSocket call, so any skill can be exercised from there or from `curl` before wiring up voice.

## First five minutes

1. Run `python setup.py`, enrol your voice when prompted (12 seconds of speech).
2. Open the HUD. The top bar should show **LINK**, **VOICE LOCKED**, **MIC LIVE**.
3. Say: **"Hey Jarvis"** → wait for *"Yes?"* → **"What's the weather?"**
4. Try: *"Play lo-fi beats on YouTube"*, *"Open the downloads folder"*, *"How much did I spend this month?"*
5. Try: *"Prepare my laptop for development"*, *"Add a task to call the bank tomorrow"*, *"What is on my agenda?"*, *"Read my screen"*, *"Why is my laptop slow?"*
6. Add contacts in the setup wizard or with: *"Remember that Amma's phone is +91…"* (or edit `data/jarvis.db`).

## Finish setup

The code is complete; these steps bind JARVIS to you and your accounts. Each one is local to your machine — nothing is stored in the repository.

- [ ] **Lock the microphone to your voice.** HUD → **Enroll my voice** (or `POST /api/voice/enroll`), then speak for about 12 seconds. The voiceprint is written to `data/voiceprint.npy`; until you enroll, JARVIS warns that the lock is open.
- [ ] **Trust only your two devices.** The allowlist starts with *Nothing Phone 2a Plus* and *Dell laptop*. Generate a payload on the laptop (`GET /api/pair/payload`) and enter it on the phone; enroll anything else with `POST /api/owner/devices`. Details: [Personal device ecosystem](#personal-device-ecosystem).
- [ ] **Link your mail accounts.** `python tools/link_email.py` for each label (`personal`, `college`, …), or `--test` to verify what is already linked. Use app passwords — see [Email accounts](#email-accounts).
- [ ] **Add cloud keys (optional).** `python tools/collect_keys.py` prompts for Kimi K3, Gemini, OpenAI, Claude, ElevenLabs, weather/news and Home Assistant, and writes only to the git-ignored `.env`. Without keys the local brain stays in charge. Full list: [docs/API_KEYS.md](docs/API_KEYS.md).
- [ ] **Connect Home Assistant (optional).** Put `HASS_URL` and a long-lived `HASS_TOKEN` in `.env`, then try *"Turn off the living room light"*.
- [ ] **Add tool servers (optional).** Set `MCP_SERVERS` in `.env` to attach external MCP tools; they appear in the plugin registry and are audited like any other capability.
- [ ] **Sign in to first-use UIs.** Scan the WhatsApp Web QR once, log into Instagram once, and sign into Phone Link. All of these live in the dedicated Chrome profile and Windows app, never in this repo.
- [ ] **Confirm everything.** `GET /api/diagnostics` (or `python tools/diagnose.py`) shows each capability as ready or `needs_dependency`; the Vitals panel in the HUD shows the same state.

## Command cookbook

**Everyday**

```text
"What is on my agenda?"
"Brief me"                          → weather, agenda, inbox, headlines
"What is the weather in Mumbai?"
"World news"
"How much did I spend this month?"
"Remind me to stretch in 30 minutes"
```

**Workstation**

```text
"Prepare my laptop for development"
"Open downloads folder"
"Search my files for thesis"
"Organize my downloads"
"Run a full diagnostic"
"Why is my laptop slow?"
"Check my GPU and temperatures"
```

**Communication**

```text
"Send message to Ravi on WhatsApp saying I am running late"
"Send an Instagram DM to Priya saying check your mail"
"Read my personal email"
"Send an email from college to professor about the project review"
"Call Amma"
"Mute the call" / "Increase call volume"
```

**Research and screen**

```text
"Deep research local-first AI assistants"
"Brief me on the James Webb telescope"
"Read my screen"
"What is on my screen?"
"Look at the camera"
```

**Modes and safety**

```text
"Enter developer mode" / "Switch to research mode"
"Privacy mode on" / "Privacy mode off"
"Emergency stop" / "Resume"
```

## Voice pipeline

| Stage | Default | Fallback |
| --- | --- | --- |
| Wake word | openWakeWord `hey_jarvis` (ONNX) | Whisper listening windows |
| Speech-to-text | faster-whisper `base.en` int8 | — |
| Speaker check | Resemblyzer voiceprint | NumPy spectral fingerprint |
| Text-to-speech | Edge-TTS `en-GB-RyanNeural` | pyttsx3 |

The voiceprint is stored at `data/voiceprint.npy`. Delete it or use `DELETE /api/voice` to forget it. While unenrolled, JARVIS still replies but warns that the lock is open; once enrolled, unverified voices are refused.

Tuning lives in `.env`:

```ini
VOICE_LOCK_ENABLED=true
VOICE_MATCH_THRESHOLD=0.78
WAKE_THRESHOLD=0.55
MIC_DEVICE=13          # optional sounddevice index; see the HUD's mic list
TTS_ENGINE=edge
TTS_VOICE=en-GB-RyanNeural
```

## Architecture

```text
start.py
  └─► FastAPI (backend/main.py) ──► WebSocket /ws ──► React HUD (frontend/build)
            │
            ├─► JarvisAgent (backend/agent.py)
            │     ├─ fast regex intents            (milliseconds)
            │     ├─ Brain.parse_intent            (strict JSON tool call)
            │     ├─ Planner                       (validated multi-step plans)
            │     └─ safety gate                   (confirmation, halt, privacy)
            ├─► VoiceEngine                        (wake → STT → verify → TTS)
            ├─► SQLite                             (data/jarvis.db, WAL)
            └─► Skills (backend/skills/)
                  system_control · files · browser · phone · email_skill
                  news · finance · info · updater · tasks · planner
                  vision · hardware · home · research · security
```

- **Two-speed routing:** deterministic regex for common commands (~milliseconds), local LLM JSON routing for everything else.
- **Local-first brain:** `BRAIN_PROVIDER=auto` tries Ollama first and only uses Gemini/OpenAI/Claude if a real key is configured.
- **Event-driven HUD:** transcripts, partial speech, voice state, plans, modes, privacy, halt flags, news, and toasts stream over WebSocket.
- **Operator console:** the **OPS** drawer exposes capability status, audit events, memory, knowledge base, scheduled jobs, automation, plugins and MCP servers; high-risk actions raise an authorization card with a countdown and optional numeric code.
- **Persistent state:** conversations, commands, tasks, events, reminders, plans, contacts, budgets, and memories live in one SQLite database.
- **Confirmation gate:** shutdown, restart, delete, recycle bin, sleep, and hibernate require an explicit "yes" within 25 seconds.

## Project layout

```text
JARVIS/
├─ backend/
│  ├─ main.py              FastAPI app, REST + WebSocket, static HUD
│  ├─ agent.py             intent routing, dispatch, confirmations, plans
│  ├─ brain.py             Ollama / Gemini / OpenAI / Claude clients
│  ├─ voice.py             wake word, STT, voiceprint, TTS
│  ├─ owner_gateway.py     device trust, nonces, risk, emergency lock
│  ├─ device_hub.py        device registry, command queue, delivery
│  ├─ task_engine.py       shared task state machine and checkpoints
│  ├─ db.py                SQLite schema and queries
│  ├─ autonomy.py          DAG executor for multi-step plans
│  ├─ scheduler.py         recurring and delayed jobs
│  ├─ memory.py            layered memory and RAG retrieval
│  ├─ capabilities.py      capability registry with live status
│  ├─ plugins.py           local plugin loader
│  ├─ mcp_client.py        MCP stdio + HTTP/SSE client
│  ├─ diagnostics.py       secret-free troubleshooting snapshots
│  └─ skills/              OS, files, browser, phone, email, news,
│                          finance, tasks, planner, vision, hardware,
│                          home, research, security, productivity,
│                          devtools, workflow, knowledge, updater
├─ frontend/
│  ├─ src/                 React HUD components (+ OpsDrawer, DevicePanel, ConfirmDialog)
│  └─ build/               prebuilt production HUD (served by FastAPI)
├─ desktop/                Windows tray supervisor, installer, autostart
├─ android/                Kotlin + Compose companion (scaffold, unverified)
├─ tests/                  offline unit and routing tests
├─ tools/                  link_email.py, collect_keys.py, diagnose.py
├─ docs/                   ARCHITECTURE.md, OPERATIONS.md
├─ .github/workflows/      CI: Windows tests, Linux compile, HUD build
├─ assets/                 UI assets
├─ config.py               environment-backed configuration
├─ install.ps1             one-command Windows installer
├─ setup.py                first-run wizard
├─ start.py                launcher
├─ DEVELOPMENT_ROADMAP.md  upgrade status by phase
├─ requirements.txt
└─ .env.example
```

Runtime files such as `.env`, `data/`, `logs/`, `archive/`, `status.json`, and virtual environments are git-ignored.

## Operating modes

Modes change JARVIS's tone and default behaviour. Switch by voice or from the HUD.

| Mode | Focus |
| --- | --- |
| **Normal** | Balanced assistant |
| **Developer** | Code, repositories, diagnostics, precise answers |
| **Research** | Sources, summaries, reports |
| **System** | Hardware, processes, performance |
| **Vision** | Screen and camera analysis |
| **Security** | Terse, cautious, confirms more |
| **Autonomous** | Plans and executes without step-by-step chatter |

Set the startup mode with `DEFAULT_MODE=normal` in `.env`.

## Plans and agenda

JARVIS can break a goal into a short, validated sequence of safe actions and execute it step by step, streaming progress to the HUD's **Execution plan** panel and persisting every run to SQLite.

```text
"Prepare my laptop for development"   → usage, VS Code, terminal, health
"Start my day"                        → agenda, weather, inbox, headlines
"Run a full diagnostic"               → health, CPU/RAM, GPU, thermals, slowdown
"Organize my downloads"               → sort files into folders
"Close everything"                    → close common apps
```

Known workflows use deterministic plans. Anything else is planned by the local model, filtered against an allow-list (power, deletion, and financial actions are never buried inside a plan), capped at 8 steps, and paused for confirmation when a step sends a message or email. Say **"stop"** or press **STOP ALL** to halt immediately.

Tasks and events live in the same database and feed the agenda panel:

```text
"Add a task to call the bank tomorrow at 5"      (urgent / low priorities understood)
"Remind me to stretch in 30 minutes"
"Add a meeting with Ravi on Friday at 3 pm"
"List my tasks"  ·  "Mark the bank task done"  ·  "What is next?"
"What is on my agenda?"  (falls back to the next upcoming item when today is clear)
```

## Vision, hardware, research, smart home

- **Screen text** uses Windows' built-in OCR (`winocr`); no cloud key required.
- **Screen/camera description** uses Gemini when `GEMINI_API_KEY` is set; without it, JARVIS falls back to OCR and face counting.
- **Hardware** reads NVIDIA telemetry through `nvidia-smi`, thermals through `psutil` and WMI, and produces a slowdown diagnosis with top processes and memory hogs.
- **Research** searches DuckDuckGo, fetches public pages, fences the text as untrusted data, rejects prompt-injection patterns, and writes a markdown report to `data/reports/`.
- **Home Assistant** talks to the REST API with a long-lived token; it never stores your token anywhere except `.env`.

```ini
GEMINI_API_KEY=
HASS_URL=http://homeassistant.local:8123
HASS_TOKEN=
```

## Keys and accounts

Everything below is optional; JARVIS runs fully local without it.

| Feature | Setting |
| --- | --- |
| Cloud brain | `GEMINI_API_KEY` / `OPENAI_API_KEY` / `CLAUDE_API_KEY` |
| Open-weights Kimi K3 | `KIMI_API_KEY` (+ `KIMI_REASONING_EFFORT`) |
| Local model server | `LOCAL_LLM_BASE_URL`, `LOCAL_LLM_MODEL`, `LOCAL_LLM_API_KEY` |
| Email (any number of accounts) | `MAIL_<LABEL>_ADDRESS` + `MAIL_<LABEL>_PASSWORD` |
| Better TTS | `ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID`, `TTS_ENGINE=elevenlabs` |
| Location & news | `DEFAULT_CITY` (Open-Meteo/RSS are keyless; `WEATHER_API_KEY`, `NEWS_API_KEY` optional) |
| Calendar | `CALENDAR_ICS_URL` (secret iCal address) or `CALENDAR_ICS_PATHS` |
| Smart home | `HASS_URL`, `HASS_TOKEN` |
| External tools | `MCP_SERVERS` |
| Interface | `DEFAULT_MODE`, `PRIVACY_ON_START` |
| Permissions | `ALLOW_POWER_ACTIONS`, `ALLOW_FILE_DELETE`, `ALLOW_SHELL` |

API keys are issued by each provider after you sign in; JARVIS cannot create them. Run `python tools/collect_keys.py`, `python tools/link_email.py` (or `python setup.py`) and paste each value at the hidden prompt; it is stored only in the git-ignored `.env`. The complete inventory with provider links and keyless fallbacks is in [docs/API_KEYS.md](docs/API_KEYS.md).

## Offline mode and local brains

JARVIS works with no internet at all. `OFFLINE_MODE=auto` (the default) probes the network and, while it is down, skips every cloud provider and cloud TTS call — the local brain, faster-whisper, pyttsx3 speech, memory, Windows skills, OCR and the HUD keep working. Set `OFFLINE_MODE=on` to force it, or `off` to never restrict providers.

The reasoning layer is a chain, not a single model:

1. **Ollama** — default `qwen3.5:4b` locally; change `OLLAMA_MODEL`.
2. **Any OpenAI-compatible local server** — point `LOCAL_LLM_BASE_URL` at llama.cpp, LM Studio, vLLM or SGLang (`/v1` endpoint) and set `LOCAL_LLM_MODEL`. This is how 70B–600B+ open-weight MoE models run on your own hardware.
3. **Kimi K3** — the 2.8-trillion-parameter open-weight MoE. Hosted API via `KIMI_API_KEY` (model `kimi-k3`, 1M-token context), or self-host the open weights and connect through `LOCAL_LLM_BASE_URL`.
4. Gemini / OpenAI / Claude — optional cloud fallbacks, never used offline.

Pick a model tier for your hardware and see serving commands in [docs/OFFLINE.md](docs/OFFLINE.md).

```ini
OFFLINE_MODE=auto
LOCAL_LLM_BASE_URL=http://127.0.0.1:8080/v1
LOCAL_LLM_MODEL=
KIMI_API_KEY=
KIMI_REASONING_EFFORT=low
```

## Agents, self-evolution and the coding factory

Three autonomy subsystems share the same brain chain (so they work offline) and all of their state is in SQLite and the audit log. Full guide: [docs/AUTONOMY.md](docs/AUTONOMY.md).

**Multi-agent delegation** — six roles (planner, architect, coder, reviewer, tester, researcher). Agents reason and return text; acting on it still needs the normal confirmation.

```bash
curl -X POST http://127.0.0.1:8000/api/agents/delegate \
  -H "Content-Type: application/json" \
  -d '{"goal": "Add rate limiting to the research endpoint"}'
```

**Self-evolution** — JARVIS proposes patches to its own code, you review the diff, and applying requires `confirm: true`. Paths are whitelisted (`backend/`, `tests/`, `docs/`), credentials and security code are refused, the project is backed up, and a failing test run rolls the change back automatically. On a clean git repository the patch is first tested in a throwaway worktree; only a green isolated run reaches the live files, and changes under `backend/skills/` record a skill snapshot.

```bash
curl -X POST http://127.0.0.1:8000/api/evolution/proposals -d '{"goal":"..."}'
curl -X POST http://127.0.0.1:8000/api/evolution/proposals/1/apply \
  -H "Content-Type: application/json" -d '{"confirm": true}'
```

**Coding factory** — an autonomous plan-edit-test-fix loop for *other* projects (it refuses JARVIS's own source). Jobs run in the background, snapshot the project, cap iterations (`FACTORY_MAX_ITERATIONS`), and roll back every unverified edit on failure or cancel.

```bash
curl -X POST http://127.0.0.1:8000/api/factory/jobs \
  -H "Content-Type: application/json" \
  -d '{"goal":"Add input validation and tests","project":"C:/dev/my-app","confirm":true}'
```

```ini
AGENTS_ENABLED=true
EVOLUTION_ENABLED=true
FACTORY_ENABLED=true
```

## Software factory

The coding factory edits projects that already exist. The **software factory**
builds a complete one from a single sentence: spec, architecture, backend,
frontend, database migration, tests, documentation and deployment files. Every
stage is verified for real — the app is started, hit over HTTP, its test suite
runs, and the generated code is scanned for common security mistakes.

```bash
curl -X POST http://127.0.0.1:8000/api/software/builds \
  -H "Content-Type: application/json" \
  -d '{"goal":"build an expense manager with login, dashboard and records","confirm":true}'
```

Open <http://127.0.0.1:8000/software> for stage-by-stage progress, cancellation,
and an in-page preview of the finished app. Builds land in
`data/software/<slug>/`; deployment is prepared but never executed. Known
domains (expense, task, contact, inventory, note, booking) use curated presets,
so a build succeeds offline; when a brain is online it tailors the entity and
fields first.

```ini
SOFTWARE_ENABLED=true
SOFTWARE_MAX_FIX_ROUNDS=2
SOFTWARE_RUN_TIMEOUT=120
```

Guide and limits: [docs/SOFTWARE_FACTORY.md](docs/SOFTWARE_FACTORY.md).

## Debugging engine and skill versioning

**Diagnose** a project's red tests without changing anything. The engine parses unittest/pytest output into the failing test, exception type, `file:line`, a numbered snippet, a category (import, assertion, syntax, value, timeout, filesystem, network) and a fix hint, then stores the run in SQLite.

```bash
curl -X POST http://127.0.0.1:8000/api/debug/diagnose \
  -H "Content-Type: application/json" -d '{"project":"C:/dev/my-app"}'
curl -X POST http://127.0.0.1:8000/api/debug/repair \
  -H "Content-Type: application/json" \
  -d '{"project":"C:/dev/my-app","confirm":true,"max_rounds":2}'
```

**Repair** spends bounded rounds on whole-file fixes, replays the suite, and restores every touched file if it ends red. It refuses JARVIS's own source (that is the evolution flow) and reports `needs_model` instead of guessing when no brain is online.

**Skill versioning** snapshots every module under `backend/skills/` with SHA-256 and full content. History, drift, diffs and guarded restores are available at `/api/skills/versions`; a restore needs `confirm: true`, takes a backup, runs the suite and rolls back on failure. The security module is never restored from a snapshot.

```bash
curl -X POST http://127.0.0.1:8000/api/skills/versions -d '{"label":"before refactor"}'
curl -X POST http://127.0.0.1:8000/api/skills/versions/1/restore \
  -H "Content-Type: application/json" \
  -d '{"skill":"backend/skills/research.py","confirm":true,"run_tests":true}'
```

```ini
DEBUG_ENABLED=true
DEBUG_MAX_FIX_ROUNDS=2
SKILL_VERSIONING=true
EVOLUTION_ISOLATE=true
```

Guide and limits: [docs/DEBUGGING.md](docs/DEBUGGING.md).

## Personal device ecosystem

JARVIS is one brain with two bodies. The **Dell laptop** runs the core — model,
memory, agents, skills — and the **Nothing Phone 2a Plus** is a companion
client that can reach it. Those two devices are trusted out of the box; every
other device is refused at pairing time until you enroll it explicitly.

```mermaid
flowchart LR
    Phone["Nothing Phone 2a Plus"] -->|"Bearer session + nonce"| GW
    subgraph Laptop["Dell laptop — JARVIS Core"]
        HUD["Cinematic HUD"] --> GW["Owner Authorization Gateway"]
        GW -->|"low: run"| Core["Brain · memory · agents · skills"]
        GW -->|"medium: confirm"| Core
        GW -->|"high: confirm + code"| Core
    end
```

**The gate, in one line**

```text
voice score → trusted device → fresh nonce → voice challenge → risk level
            → confirm / strong auth → execute → verify → report → audit
```

| Situation | Result |
| --- | --- |
| Owner, laptop, low risk | runs |
| Owner, phone, medium risk (`open chrome`, write a file) | runs after `confirm: true` |
| Owner, phone, high risk (delete, shutdown, send mail, pay) | `confirm: true` **and** the code shown on the laptop HUD |
| Different speaker / low confidence | refused, or asked to repeat and answer a challenge |
| Replayed recording or reused nonce | refused as suspicious |
| Unknown device | refused at pairing and at the API gate |
| Phone lost | revoke it; its sessions die immediately |
| Too many failures | automatic emergency lock (`423 Locked`) |

<details>
<summary><b>Try it in 60 seconds (laptop only)</b></summary>

```bash
# 1. who is trusted, is the gate locked?
curl http://127.0.0.1:8000/api/owner/status

# 2. a QR/URI pairing payload for the phone (local only)
curl "http://127.0.0.1:8000/api/pair/payload?device_name=Nothing%20Phone%202a%20Plus"

# 3. enroll a second phone explicitly
curl -X POST http://127.0.0.1:8000/api/owner/devices   -H "Content-Type: application/json"   -d '{"name":"Pixel 9","kind":"phone","confirm":true}'

# 4. freeze everything, then lift it
curl -X POST "http://127.0.0.1:8000/api/owner/lock?reason=testing"
curl -X POST http://127.0.0.1:8000/api/owner/unlock -d '{"pin":""}'
```
</details>

<details>
<summary><b>Enroll the owner voice from several recordings</b></summary>

`POST /api/voice/enroll/samples` takes 2–5 base64 WAV clips recorded on the
laptop. The profile is built only if the clips agree on pitch (ratio ≥ 0.65)
and embedding similarity; two different speakers are rejected, so a sample
cannot be slipped into someone else's enrollment.

```bash
python - <<'PY'
import base64, json, pathlib, urllib.request
clips = [base64.b64encode(pathlib.Path(p).read_bytes()).decode() for p in
         ("data/enroll1.wav", "data/enroll2.wav", "data/enroll3.wav")]
req = urllib.request.Request("http://127.0.0.1:8000/api/voice/enroll/samples",
      data=json.dumps({"samples": clips}).encode(),
      headers={"Content-Type": "application/json"})
print(urllib.request.urlopen(req).read().decode())
PY
```
</details>

<details>
<summary><b>Gateway endpoints</b></summary>

| Endpoint | Purpose |
| --- | --- |
| `GET /api/owner/status` | trust list, lock state, thresholds, recent attempts |
| `GET /api/owner/attempts` | failed-authentication monitoring |
| `GET/POST/DELETE /api/owner/devices` | list, enroll, untrust |
| `POST /api/owner/nonce` | single-use nonce for a state-changing remote call |
| `POST /api/owner/challenge` | random phrase a voice command must repeat |
| `POST /api/owner/strong-auth` | numeric code, shown on the laptop HUD only |
| `POST /api/owner/authorize` | dry-run the pipeline for any proposed action |
| `POST /api/owner/lock`, `/api/owner/unlock` | emergency lock control |
| `GET /api/pair/payload` | QR/URI for a trusted device (PNG if `qrcode` is installed) |

`POST /api/command` accepts `confirm`, `pin`, `nonce`, `voice_verified`,
`voice_score` and `voice_prompt`; it answers `409` with the decision when more
proof is needed and `403` when the gateway refuses.
</details>

<details>
<summary><b>Settings and the 12-phase plan</b></summary>

```ini
OWNER_TRUSTED_DEVICES=Nothing Phone 2a Plus|phone;Dell laptop|laptop
OWNER_REQUIRE_TRUSTED=true
OWNER_VOICE_REQUIRED=true
OWNER_PIN_HASH=            # sha256 hex; empty = HUD-issued codes
AUTH_MAX_FAILURES=5
AUTH_FAILURE_WINDOW_MINUTES=15
AUTH_LOCK_MINUTES=30
GATEWAY_CHALLENGE_TTL=120
GATEWAY_NONCE_TTL=300
```

| Phase | Status |
| --- | --- |
| 1. Owner identity and voice authentication | shipped |
| 2. Trusted-device pairing and the authorization gateway | shipped |
| 3. Windows desktop client (installer, tray, autostart) | shipped — `desktop/jarvis_tray.py`; tray icon not visually verified on hardware |
| 4. Android companion (Kotlin + Compose, foreground mic) | scaffolded in `android/`; not compiled or run on a device here |
| 5. Secure communication (LAN/tunnel, WebSocket, revocation) | pairing, revocation and trusted-session WebSocket auth shipped; tunnel setup is user-side |
| 6. Device skill integration | Windows skills shipped; the phone handles `notify`, `command` and `ping` over the hub |
| 7. Shared memory and task sync | memory/tasks shared through the core API and the hub task engine |
| 8. Remote laptop control | `/api/command` from a paired phone, with nonce and risk gates |
| 9. Background voice experience | laptop only; the phone records in a visible foreground service and the laptop verifies the voiceprint |
| 10. Cross-device autonomous tasks | plans and agents run on the core; tasks can be created, targeted, cancelled and resumed from any trusted device |
| 11. Advanced HUD and mobile UI | HUD shipped with a **Devices** tab; mobile UI scaffolded |
| 12. Proactive personal intelligence | suggestions and briefing shipped |

### Device hub and clients (4.0)

- **Hub** — `backend/device_hub.py` registers trusted devices, queues commands
  with TTL and idempotency keys, delivers at-least-once until acknowledgement,
  and sweeps silent devices offline. Clients stay connected over the existing
  authenticated `/ws` socket, so no inbound port forwarding is involved.
- **Shared tasks** — `backend/task_engine.py` runs one fixed state machine
  (`CREATED → AUTHENTICATING → QUEUED → PLANNING → RUNNING → VERIFYING →
  COMPLETED`) with checkpoints, events, pause-on-restart, retry and reassign;
  the SQLite database is the source of truth.
- **HUD** — open **OPS → Devices** for the hub summary, pairing QR, the trusted
  list and shared tasks.
- **Windows tray** — `desktop/install.ps1` installs `pystray`/`pillow`, then
  `desktop/jarvis_tray.py` supervises the backend, shows state, offers emergency
  lock and can register itself to start with Windows. It never records audio.
- **Android** — `android/` contains a Kotlin + Jetpack Compose companion
  (QR onboarding, biometric gate, Room, visible foreground microphone service,
  server-side voice verification). See [android/README.md](android/README.md);
  it has **not** been compiled or run on hardware here.

```powershell
# Windows tray (from the repo root)
.\desktop\install.ps1
.\.venv\Scripts\python.exe desktop\jarvis_tray.py --port 8000   # or --no-voice

# Hub endpoints
curl http://127.0.0.1:8000/api/hub/status
curl -X POST http://127.0.0.1:8000/api/hub/notify -H "Content-Type: application/json" -d '{"device":"Nothing Phone 2a Plus","title":"Hi","text":"Report"}'
```

Full protocol, JSON examples and honest limits: [docs/HUB.md](docs/HUB.md).

Full detail, client contract and honest limits:
[docs/DEVICE_ECOSYSTEM.md](docs/DEVICE_ECOSYSTEM.md).
</details>

## Email accounts

Use the local linker; it hides the password, tests IMAP + SMTP, and writes only to the git-ignored `.env`:

```bash
python tools/link_email.py            # add or update one account
python tools/link_email.py --list     # show linked labels
python tools/link_email.py --test     # verify logins without sending mail
```

Add any labels you like: `personal`, `college`, `work`. The label is spoken:

- *"Read my college email"*
- *"Send an email from personal to Ravi about lunch"*
- *"Which email accounts are linked?"*
- *"Sync my email contacts"* (imports inbox senders into `data/jarvis.db`)

Hosts are inferred from the domain (`smtp.gmail.com`, `smtp.office365.com`, `smtp.mail.yahoo.com`, `smtp.mail.me.com`, `smtp.zoho.com`, otherwise `smtp.<domain>`). Override with `MAIL_<LABEL>_SMTP_HOST/PORT/SSL` and `MAIL_<LABEL>_IMAP_HOST/PORT` if needed.

**Use app passwords, not your normal password.** Gmail and Microsoft reject plain passwords from third-party apps.

| Provider | Where to create an app password |
| --- | --- |
| Gmail / Google Workspace | `myaccount.google.com/apppasswords` (2-Step Verification on) |
| Outlook / Microsoft 365 | `account.microsoft.com/security` → App passwords, or ask IT |
| Yahoo | `account.yahoo.com` → Security → App passwords |
| iCloud | `appleid.apple.com` → App-specific passwords |

The HUD shows each linked account as `Mail · <label>` with `ready` or `incomplete` in the Vitals panel, and `GET /api/email/accounts` returns the same state.

## Browser automation and phone

- Dedicated Chrome profile: `%LOCALAPPDATA%\JARVIS\chrome-profile` (outside OneDrive).
- First WhatsApp use shows a QR code — scan it once.
- Instagram: log in once in the same profile.
- If the automation profile is already open in a normal Chrome window, close it first.

Phone Link has no public API. JARVIS drives its UI through Windows UI Automation: it opens the app, searches for the contact, clicks Call, then exposes hang-up, mute, and call volume. Run `POST /api/phone/diagnose` if a button cannot be found; it writes the full control tree to `data/phone_link_tree.txt`.

## API surface

| Method | Path | Purpose |
| --- | --- | --- |
| WS | `/ws` | transcripts, voice state, plans, modes, privacy, halt, news, toasts |
| POST | `/api/command` | run a command, return the spoken reply |
| POST | `/chat` | plain chat without a tool action |
| GET | `/api/history` | recent conversation messages |
| POST | `/api/briefing` | morning briefing |
| GET | `/api/status` | brain, voice, health, mode, safety |
| GET | `/system-stats` | CPU / RAM / battery / disk / network |
| GET | `/api/vitals` | GPU, thermals, battery, charging |
| GET | `/api/agenda` | today's events, tasks, reminders, upcoming items |
| POST | `/api/tasks` | add a task (`{title, when, priority}`) |
| GET | `/api/plans` | recent plan runs |
| GET/POST | `/api/mode` | read or set the operating mode |
| POST | `/api/privacy` | privacy mode on/off |
| POST | `/api/stop`, `/api/resume` | emergency stop / resume |
| GET | `/api/vision/screen`, `/api/vision/text`, `/api/vision/camera` | vision |
| POST | `/api/research` | deep-research report (`{topic, depth}`) |
| GET | `/api/home` | Home Assistant summary |
| GET | `/api/news?category=technology` | headlines |
| GET | `/api/voice` | voice status |
| POST | `/api/voice/enroll`, `/api/voice/enroll/samples`, `/api/voice/test` | enrol (single recording or 2–5 WAV samples) or verify a voiceprint |
| DELETE | `/api/voice` | forget the voiceprint |
| GET | `/api/owner/status`, `/api/owner/attempts` | owner gate state, trusted devices, failed authentications |
| POST | `/api/owner/authorize`, `/api/owner/nonce`, `/api/owner/challenge` | run the gate, issue a nonce, issue a voice challenge |
| POST | `/api/owner/strong-auth`, `/api/owner/lock`, `/api/owner/unlock` | code for high-risk actions, emergency lock and unlock |
| GET/POST/DELETE | `/api/owner/devices` | list, enroll and untrust devices |
| GET | `/api/pair/payload` | QR/URI payload for a trusted device |
| POST | `/api/voice/verify` | score a phone-recorded WAV against the laptop voiceprint |
| GET | `/api/hub/status`, `/api/hub/devices` | hub summary and trusted devices |
| POST | `/api/hub/heartbeat`, `/api/hub/command`, `/api/hub/notify` | device liveness and queued commands |
| GET | `/api/hub/commands` | a device's outbox (delivers and marks at-least-once) |
| POST | `/api/hub/commands/{id}/ack`, `/cancel`, `/result` | acknowledge, cancel or report a command |
| GET/POST | `/api/hub/tasks` | create and list shared tasks |
| GET | `/api/hub/tasks/{id}` | task detail, checkpoints and events |
| POST | `/api/hub/tasks/{id}/status`, `/checkpoint`, `/cancel`, `/resume`, `/retry`, `/reassign` | drive the task state machine |
| GET/POST | `/api/money`, `/api/money/expense`, `/api/money/income`, `/api/money/budget` | ledger |
| GET/POST | `/api/contacts` | contact book |
| GET | `/api/browser/status` | automation Chrome profile |
| POST | `/api/browser/close` | close the automation browser |
| GET | `/api/phone/status` | Phone Link state |
| GET | `/api/email/accounts` | linked mail labels and readiness |
| POST | `/api/email/test` | verify IMAP/SMTP logins |
| POST | `/api/email/sync-contacts` | import inbox senders as contacts |
| POST | `/api/phone/diagnose` | dump the Phone Link control tree |
| GET | `/api/updates` | dependency update check |

Interactive docs: `http://127.0.0.1:8000/docs`.

## Testing

The offline suite covers routing, email accounts, task/time parsing, plan validation, the DAG executor, brain routing, plugins/MCP, memory/knowledge, voice preprocessing, security switches, logging, versioning, diagnostics redaction, the owner gateway, the device hub, the shared task engine, the Windows tray supervisor, pairing payloads and phone voice verification. It does not require a microphone, network, or a model.

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Current result: **219 tests passing** (includes 9 desktop-app tests).

Continuous integration (`.github/workflows/ci.yml`) runs the full suite on Windows, a compile check on Linux, and a production HUD build on every push and pull request.

Frontend checks:

```powershell
cd frontend
npm run build
```

The build completes without errors. The HUD was verified in Chrome with all modes, agenda, plan history, waveform, and safety pills rendering without console errors.

Manual verification checklist:

1. `python start.py --no-voice` and open the HUD.
2. Confirm **LINK**, **MIC OFF**, and the **NORMAL** pill.
3. Switch modes from the Mode panel.
4. Add a task and confirm it appears under Agenda or Upcoming.
5. Run *"Run a full diagnostic"* and watch the Execution plan panel.
6. Toggle privacy and confirm screen reading is refused.
7. Press **STOP ALL**, then **RESUME**.

The voice pipeline needs a real microphone and voice enrolment, so it is verified manually with the checklist in [Voice pipeline](#voice-pipeline) rather than in the automated suite.

## Operations, diagnostics, and CI

JARVIS 4.0.0 is designed to be operated, not just demoed.

- **Structured logs:** `logs/jarvis.log` rotates at 5 MB × 3; set `LOG_JSON=1` for JSON lines.
- **Live snapshot:** `GET /api/diagnostics` returns version, platform, settings, security switches, capability status, DB counts, plugin/MCP names and disk space — no secrets. Add `?logs=true` for a redacted log tail.
- **Shareable bundle:** `python tools/diagnose.py` writes `data/diagnostics/jarvis-diagnostics-<timestamp>.zip` with `diagnostics.json` and a redacted log tail (emails masked, API-key-shaped strings scrubbed).
- **Backups:** `POST /api/backup` (or Ops → Security) snapshots the database; project edits can be backed up and restored with audit records.
- **Installer:** `install.ps1` is idempotent — re-running keeps `.env` and `.venv`.
- **Versioning:** `config.VERSION` is the single source of truth, surfaced by `/api/status` and `/healthz`.
- **CI:** Windows backend tests, Linux compile check, and HUD production build.

Full details: [docs/OPERATIONS.md](docs/OPERATIONS.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Phase-by-phase status: [DEVELOPMENT_ROADMAP.md](DEVELOPMENT_ROADMAP.md).

## Safety and privacy

JARVIS is an assistant, not an administrator.

- The server binds to `127.0.0.1` only.
- Power actions, file deletion, and other destructive actions require an explicit confirmation.
- File deletion goes to the Recycle Bin via `send2trash`.
- Arbitrary shell execution is disabled unless `ALLOW_SHELL=true`.
- Voice commands are refused when the speaker does not match the enrolled voiceprint.
- Plans may only contain allow-listed steps; messages and emails inside a plan confirm first.
- **STOP ALL** / `POST /api/stop` halts plans and command execution immediately; **RESUME** restores normal operation.
- Privacy mode stops the microphone loop and refuses screen and camera access.
- Fetched web text is fenced as untrusted data and checked for prompt-injection patterns.
- `.env`, `data/`, `logs/`, `archive/`, `status.json`, virtual environments, and browser profiles are never committed.

Known limitations: UI Automation and web automation can break when Windows apps or third-party sites change their layout; call and message features require the relevant account to be signed in; Windows-only features are unavailable on other platforms.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| HUD says **NO LINK** | Backend is not running; run `python start.py` |
| "Ollama is not reachable" | Run `ollama serve`, then check `OLLAMA_MODEL` |
| No wake word | Try `WAKE_ENGINE=whisper`, or check the microphone index in the HUD |
| Voice rejected | Re-enrol in a quiet room; lower `VOICE_MATCH_THRESHOLD` slightly |
| WhatsApp QR every time | Profile folder deleted or Chrome already using that profile |
| Phone Link button missing | Run the diagnose endpoint and inspect `data/phone_link_tree.txt` |
| Email does nothing | Run `python tools/link_email.py`; Gmail/Outlook need an app password |
| Screen reading fails | Install the Windows OCR language pack; check `winocr` |
| Home Assistant unreachable | Verify `HASS_URL`, `HASS_TOKEN`, and the local network |
| Port 8000 already in use | `python start.py --port 8080` |
| PowerShell `pip` hangs | Use `python -m pip` or `uv pip install -r requirements.txt` |

Logs: `logs/jarvis.log`. Data: `data/jarvis.db`, `data/voiceprint.npy`, `data/reports/`.

Additional docs: [QUICK_START.md](QUICK_START.md) for a short setup path, [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md) for operations and deployment notes, [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/OPERATIONS.md](docs/OPERATIONS.md), [docs/API_KEYS.md](docs/API_KEYS.md) for every credential and its fallback, [docs/OFFLINE.md](docs/OFFLINE.md) for offline and local-model setups, [docs/AUTONOMY.md](docs/AUTONOMY.md) for agents, self-evolution and the coding factory, [docs/SOFTWARE_FACTORY.md](docs/SOFTWARE_FACTORY.md) for building complete apps from one goal, [docs/DEBUGGING.md](docs/DEBUGGING.md) for the debugging engine and skill versioning, [docs/HUB.md](docs/HUB.md) for the device hub, task engine and clients, and [DEVELOPMENT_ROADMAP.md](DEVELOPMENT_ROADMAP.md).

## Credits

- Name and spirit are a fan tribute to Tony Stark's JARVIS. This project is not affiliated with Marvel.
- Inspired by the open-source [open-jarvis/OpenJarvis](https://github.com/open-jarvis/OpenJarvis) concept; this repository is a heavily rewritten, working Windows implementation.
- Built with FastAPI, React, Ollama, faster-whisper, openWakeWord, Resemblyzer, Edge-TTS, Selenium, pywinauto, and psutil.

This repository is published for portfolio review. No open-source license is granted for reuse unless one is added.
