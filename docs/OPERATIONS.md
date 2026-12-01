# Operating JARVIS

## Install

Windows 10/11, Python 3.10+:

```powershell
.\install.ps1            # venv + deps + .env + HUD build
.\.venv\Scripts\python.exe start.py
```

Manual equivalent:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env    # then edit
cd frontend; npm ci; npm run build; cd ..
.\.venv\Scripts\python.exe start.py
```

`start.py` flags: `--port 8000`, `--no-browser`, `--no-voice`.

## Everyday use

- Open <http://127.0.0.1:8000>, click **Enroll my voice**, and follow the prompt.
- Say **"Hey Jarvis"**, then the command. Typed commands work identically.
- **OPS** opens the console: Systems (capability status), Security (audit,
  devices, backups), Devices (hub, pairing, shared tasks), Memory, Knowledge,
  Jobs, Automation, Links (plugins/MCP).
- **STOP** halts all automation immediately; **RESUME** restores it. Privacy mode
  turns off microphone and camera.
- High-risk actions raise an authorization card. Confirm within the window,
  optionally entering the numeric code when second factor is enabled.

## Configuration

Everything lives in `.env` (never committed). Key groups:

| Group | Variables |
| --- | --- |
| Server | `HOST`, `PORT`, `LOG_LEVEL`, `LOG_JSON` |
| Brain | `BRAIN_PROVIDER`, `OLLAMA_HOST`, `OLLAMA_MODEL`, `GEMINI_API_KEY`, `OPENAI_API_KEY`, `CLAUDE_API_KEY` |
| Offline / local models | `OFFLINE_MODE`, `LOCAL_LLM_BASE_URL`, `LOCAL_LLM_MODEL`, `KIMI_API_KEY`, `KIMI_REASONING_EFFORT` (see `docs/OFFLINE.md`) |
| Autonomy | `AGENTS_ENABLED`, `AGENT_MAX_STEPS`, `EVOLUTION_ENABLED`, `EVOLUTION_MAX_FILES`, `EVOLUTION_MAX_FILE_KB`, `EVOLUTION_ISOLATE`, `FACTORY_ENABLED`, `FACTORY_MAX_ITERATIONS` (see `docs/AUTONOMY.md`) |
| Software factory | `SOFTWARE_ENABLED`, `SOFTWARE_MAX_FIX_ROUNDS`, `SOFTWARE_RUN_TIMEOUT`, `SOFTWARE_DIR` (see `docs/SOFTWARE_FACTORY.md`) |
| Debugging / skills | `DEBUG_ENABLED`, `DEBUG_MAX_FIX_ROUNDS`, `SKILL_VERSIONING` (see `docs/DEBUGGING.md`) |
| Owner gateway / devices | `OWNER_TRUSTED_DEVICES`, `OWNER_REQUIRE_TRUSTED`, `OWNER_VOICE_REQUIRED`, `OWNER_PIN_HASH`, `AUTH_MAX_FAILURES`, `AUTH_FAILURE_WINDOW_MINUTES`, `AUTH_LOCK_MINUTES`, `GATEWAY_CHALLENGE_TTL`, `GATEWAY_NONCE_TTL` (see `docs/DEVICE_ECOSYSTEM.md`) |
| Device hub / tasks | `DEVICE_HUB_ENABLED`, `LOCAL_DEVICE_NAME`, `HUB_COMMAND_TTL`, `HUB_MAX_PENDING`, `HUB_MAX_COMMANDS_KEPT`, `HUB_HEARTBEAT_TIMEOUT`, `TASK_MAX_CHECKPOINTS`, `TASK_MAX_EVENTS` (see `docs/HUB.md`) |
| Voice | `VOICE_*`, `WAKE_*`, `TTS_*`, `SPEAKER_THRESHOLD` |
| Security | `TRUST_LOOPBACK`, `REMOTE_ACCESS_ENABLED`, `REQUIRE_SECOND_FACTOR`, `RATE_LIMIT_PER_MINUTE`, `CONFIRM_TTL_SECONDS`, `SECOND_FACTOR_TTL`, `ALLOW_SHELL` |
| Mail | `MAIL_<LABEL>_ADDRESS`, `MAIL_<LABEL>_PASSWORD`, `MAIL_<LABEL>_SMTP_HOST`, … |
| Integrations | `HASS_URL`, `HASS_TOKEN`, `MCP_SERVERS`, `NEWS_API_KEY`, `WEATHER_API_KEY` |

Secrets helpers:

```powershell
.\.venv\Scripts\python.exe tools\collect_keys.py   # guided key entry, writes .env
.\.venv\Scripts\python.exe tools\link_email.py     # guided mail account setup
```

## Device hub, tray and phone clients

- **Hub state:** `GET /api/hub/status` (devices, pending counts) and
  `GET /api/hub/devices`. HUD → **OPS → Devices** shows the same data.
- **Pair a phone:** HUD → **Devices → Pairing**, or
  `GET /api/pair/payload?device_name=Nothing%20Phone%202a%20Plus`; the QR/URI is
  single-use and only works for a trusted name.
- **Windows tray:** `.\desktop\install.ps1` installs the extras;
  `.\.venv\Scripts\python.exe desktop\jarvis_tray.py` supervises the backend,
  restarts it on exit, exposes emergency lock and can autostart with Windows.
  Its log is `logs/desktop.log`. Single-instance is enforced by a named mutex.
- **Queued work:** commands expire after `HUB_COMMAND_TTL`; silent devices flip
  to `offline` after `HUB_HEARTBEAT_TIMEOUT`. Clients replay pending results on
  reconnect, so at-least-once delivery is safe.
- **Tasks:** `POST /api/hub/tasks` then drive `status` → `checkpoint` →
  `status`; `cancel`, `resume`, `retry` and `reassign` are all audited.
- **Network:** keep the server on `127.0.0.1` or your LAN. For remote use put an
  encrypted tunnel (Tailscale/WireGuard) in front — never port-forward the API.

## Logs and diagnostics

- Logs: `logs/jarvis.log`, rotated at 5 MB × 3. `LOG_JSON=1` switches to JSON
  lines for ingestion by other tools.
- Live snapshot: `GET /api/diagnostics` (secret-free; add `?logs=true` for a
  redacted tail).
- Bundle for a bug report:

```powershell
.\.venv\Scripts\python.exe tools\diagnose.py
# -> data/diagnostics/jarvis-diagnostics-YYYYmmdd-HHMMSS.zip
```

The bundle contains version, platform, settings, security switches, capability
status, DB counts, plugin/MCP names and a redacted log tail. Emails and
API-key-shaped strings are masked. No tokens or message bodies are included.

## Backup and recovery

- Database snapshot: `POST /api/backup` (or Ops → Security) → `data/backups/jarvis-*.db`.
  Restore by stopping the server and copying a backup over `data/jarvis.db`.
- Project rollback: `python tools/…` or voice — "back up my project" /
  "restore project <name>" (`/api/dev/backups`). Backups are zip files under
  `data/backups/projects/`; restores are audited.
- If JARVIS misbehaves: press **STOP**, set `PRIVACY` on, read Ops → Security
  audit, then generate a diagnostics bundle.

## Tests and CI

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

CI (`.github/workflows/ci.yml`) runs the suite on Windows, a compile check on
Linux, and a production HUD build. Runs on every push/PR to `main`.

## Versioning and releases

`config.VERSION` (4.0.0) is the single source of truth; it is exposed by
`/api/status` and `/healthz` and mirrored in `status.json` (asserted by tests).
Bump it when behaviour changes, rebuild the HUD (`npm run build` inside
`frontend`), run the tests, commit, and push.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| HUD shows NO LINK | Is the server running? `curl http://127.0.0.1:8000/healthz` |
| MIC OFF | `--no-voice` used, or voice engine failed; see `/api/voice/diagnostics` |
| Brain offline | `ollama serve`, model pulled (`ollama pull <model>`), or set a cloud key |
| Voice rejected | Re-enroll; check `SPEAKER_THRESHOLD`; ambient noise matters |
| 429 responses | Rate limit hit; wait or raise `RATE_LIMIT_PER_MINUTE` |
| Confirmation expires | Answer in chat with `confirm` / `cancel` or the code before TTL |
| Remote device denied | Re-pair (`/api/pair/code`) and verify the token header; the name must be on `/api/owner/devices` |
| 423 Locked | Emergency lock engaged: unlock from the laptop or with the PIN/code (`/api/owner/unlock`) |
| 409 on a phone command | The gateway wants confirmation, a nonce, or the strong-auth code; resend with `confirm`/`nonce`/`pin` |
| WhatsApp asks for QR | Scan once in Chrome; the session persists |
