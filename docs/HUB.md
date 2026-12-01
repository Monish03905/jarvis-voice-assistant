# Secure device hub, shared tasks and the phone client

This document covers the JARVIS 4.0 device layer: the laptop stays the brain,
the phone is a trusted companion, and every client talks to the same owner
gateway. It describes what is built and tested, and what still needs hardware.

## Pieces

| Piece | Location | Status |
| --- | --- | --- |
| Device hub (registry, queue, delivery) | `backend/device_hub.py`, `hub_devices` / `hub_commands` tables | implemented, 28 offline tests |
| Shared task engine (state machine, checkpoints) | `backend/task_engine.py`, `hub_tasks` / `hub_task_events` tables | implemented, tested |
| HTTP + WebSocket protocol | `backend/main.py` (`/api/hub/*`, `/ws`) | implemented, tested |
| Windows desktop supervisor and tray | `desktop/jarvis_tray.py`, `install.ps1` | implemented, 9 offline tests; tray icon rendering not manually verified on hardware |
| React HUD panel | `frontend/src/components/DevicePanel.jsx` (Ops console → Devices) | implemented; production build verified by CI |
| Android companion | `android/` (Kotlin + Compose + Room + OkHttp) | scaffolded; **not compiled or run on a device here** |

## Design rules

1. The laptop's SQLite database is the single source of truth for devices,
   queued commands and tasks.
2. Remote writes carry a single-use, device-bound nonce. High-risk actions also
   need `confirm=true` plus the numeric code or owner PIN.
3. Delivery is at-least-once until the device acknowledges a command; clients
   deduplicate by `command_id` and persist results before reporting them.
4. Only names on the trust list can register, receive commands or pair. The
   phone cannot widen its own permissions, enroll devices or unlock the owner
   lock; those stay laptop-only endpoints.
5. No inbound port forwarding. LAN HTTP plus bearer tokens, or an encrypted
   tunnel (Tailscale/WireGuard) for remote use.

## Endpoints

| Endpoint | Purpose | Notes |
| --- | --- | --- |
| `GET /api/hub/status` | devices, online state, queued counts | trusted devices merged with live rows |
| `GET /api/hub/devices` | device list | same data, narrower shape |
| `POST /api/hub/heartbeat` | mark the caller's device online | also available over WS |
| `POST /api/hub/command` | queue a command for another trusted device | validates trust, size (64 KB), pending cap, idempotency key |
| `POST /api/hub/notify` | low-risk notification command | convenience wrapper |
| `GET /api/hub/commands` | inspect the queue | filter by device/state |
| `POST /api/hub/commands/{id}/ack` | device acknowledges delivery | at-least-once from here |
| `POST /api/hub/commands/{id}/result` | device reports outcome (`ok`, `result`/`error`) | terminal and idempotent |
| `POST /api/hub/commands/{id}/cancel` | cancel a queued command | |
| `GET/POST /api/hub/tasks` | list and create tasks | `target` must be a trusted device or `local`/`laptop` |
| `GET /api/hub/tasks/{id}` | task + events + checkpoints | |
| `POST /api/hub/tasks/{id}/status` | transition state | invalid transitions are refused |
| `POST /api/hub/tasks/{id}/checkpoint` | progress + retained checkpoint | bounded history |
| `POST /api/hub/tasks/{id}/cancel` `/resume` `/retry` `/reassign` | lifecycle | retry is FAILED → QUEUED |

Task states: `CREATED → AUTHENTICATING → QUEUED → PLANNING →
WAITING_FOR_APPROVAL → RUNNING → VERIFYING → COMPLETED`, plus `PAUSED`,
`FAILED`, `CANCELLED`. Terminal states are guarded; a restart pauses tasks that
were mid-flight with the last checkpoint retained.

## WebSocket protocol

Connect to `ws://<laptop>:<port>/ws?token=<session>`. Remote sockets require a
paired session for a trusted device; a locked owner gateway closes with 4423.

Phone → laptop:

```json
{"type":"device.hello","device":"Nothing Phone 2a Plus","kind":"phone",
 "platform":"android","version":"1.0.0",
 "capabilities":["notifications","tasks","voice"]}
{"type":"device.heartbeat","device":"Nothing Phone 2a Plus"}
{"type":"hub.ack","command_id":"c-123","device":"Nothing Phone 2a Plus"}
{"type":"hub.result","command_id":"c-123","ok":true,"result":{"shown":true}}
```

Laptop → phone:

```json
{"type":"connected","version":"4.0.0"}
{"type":"hub.ready"}
{"type":"hub.command","command":{"command_id":"c-123","action":"notify",
 "params":{"title":"JARVIS","text":"Build finished"},"state":"queued"}}
{"type":"hub.result","command":{"command_id":"c-123","state":"done"}}
{"type":"task.event","task_id":"t-1","message":"checkpoint saved"}
```

On `device.hello` the server marks the device online and flushes everything
queued for it. A heartbeat sweeper marks silent devices offline after
`HUB_HEARTBEAT_TIMEOUT`. Commands expire after `HUB_COMMAND_TTL` unless the
device acknowledges them first.

## Windows desktop app

`desktop/jarvis_tray.py` supervises `start.py --no-browser --port <port>`:

```powershell
python desktop/install.ps1          # venv, deps, autostart entry, launcher
python desktop/jarvis_tray.py       # tray icon with the HUD + emergency stop
python desktop/jarvis_tray.py --console   # no tray (pystray/Pillow optional)
python desktop/jarvis_tray.py --no-voice  # text-only HUD
```

- Single instance per user session via a Win32 named mutex.
- Health probe on `/healthz`; crash restarts are budgeted (3 in 10 minutes).
- State is derived from `/api/status` and `/api/owner/status`: INITIALIZING,
  READY, LISTENING, PROCESSING, EXECUTING, SPEAKING, PAUSED, LOCKED, ERROR.
- Emergency stop posts `/api/stop`; autostart is an HKCU Run entry that
  `uninstall.ps1` removes.

Pystray is optional. Without it the supervisor falls back to a console loop;
this was tested offline, but the tray icon itself has not been visually
verified on a desktop here.

## Android companion

See [android/README.md](../android/README.md). Summary:

- QR or six-digit pairing, session token in EncryptedSharedPreferences.
- Biometric gate before the session is usable.
- OkHttp WebSocket with hello/heartbeat/reconnect and Room-backed deduplication
  and pending-result replay.
- SpeechRecognizer transcript plus an optional 3-second foreground-service
  voice sample verified by `POST /api/voice/verify`.
- Task list/create/cancel/resume/retry, device status, emergency stop.

The app has **not** been compiled, installed or run on hardware in this
environment. Treat the UI as unverified until you run it.

## Voice from the phone

`POST /api/voice/verify` accepts `{"audio": "<base64 PCM WAV>"}` from a paired
device and returns `{"ok", "score", "threshold"}`. The sample is decoded at
16 kHz mono; anything under half a second is rejected. The verdict comes from
the laptop's enrolled voiceprint, so the phone never asserts "this is me" on
its own. It is convenience-grade authentication; destructive actions still
require confirmation.

## Config

```ini
DEVICE_HUB_ENABLED=true
LOCAL_DEVICE_NAME=Dell laptop
HUB_COMMAND_TTL=900
HUB_MAX_PENDING=200
HUB_MAX_COMMANDS_KEPT=1000
HUB_HEARTBEAT_TIMEOUT=120
TASK_MAX_CHECKPOINTS=50
TASK_MAX_EVENTS=500
REMOTE_ACCESS_ENABLED=true          # required for phone access
OWNER_TRUSTED_DEVICES=Nothing Phone 2a Plus|phone;Dell laptop|laptop
```

## Honest limits

- No end-to-end encryption beyond TLS or a user-managed tunnel.
- The phone executes only notification/ping-style commands today; richer phone
  skills (SMS, calls, media control) are not implemented.
- Task planning still happens on the laptop; the phone is a client, not a
  second scheduler.
- Android build and behaviour are unverified without an SDK and a device.
- Voiceprint checks on a phone microphone will score differently from the
  laptop microphone; re-enroll from the phone if scores stay low.
