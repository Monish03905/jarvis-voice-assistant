# JARVIS Personal Device Ecosystem

JARVIS stays the single brain. The laptop runs the core; a phone (Nothing
Phone 2a Plus) and the Windows workstation (Dell laptop) are the only trusted
devices, and every execution route passes the Owner Authorization Gateway.

**Status:** phases 1–2 are implemented and tested (identity, voice hardening,
trusted-device pairing, gateway, anti-replay, emergency lock). The native
Windows and Android clients are phase 3–4 and are specified — not yet built.
Nothing here is described as finished unless it runs.

## Architecture

```mermaid
flowchart LR
    subgraph Laptop["Dell laptop (JARVIS Core)"]
        Core["Brain · memory · agents · skills"]
        GW["Owner Authorization Gateway"]
        HUD["Cinematic HUD"]
        Core --- GW
        HUD --> GW
    end
    Phone["Nothing Phone 2a Plus\ncompanion app"] -->|"LAN / tunnel\nBearer session + nonce"| GW
    Desktop["Windows tray client\n(phase 3)"] -->|"loopback + session"| GW
    GW -->|"low: run"| Core
    GW -->|"medium: confirm"| Core
    GW -->|"high: confirm + code"| Core
```

The laptop's control API is never exposed directly to the public internet:
remote calls need a paired device session, and the recommended path outside
the home is a private tunnel (Tailscale/WireGuard) in front of the loopback
server. `REMOTE_ACCESS_ENABLED` can turn remote access off entirely.

## Owner identity and voice

| Signal | Where it lives | What it buys |
| --- | --- | --- |
| Voiceprint (Resemblyzer, spectral fallback) | `data/voiceprints/` | "this sounds like the owner" — convenience grade |
| Multi-recording enrollment | `POST /api/voice/enroll/samples` | profile is refused if the samples disagree (pitch ratio < 0.65) |
| Device session token | `devices` + `auth_sessions` | proof this is the owner's enrolled hardware |
| Single-use nonce | `gateway_nonces` | a captured request cannot be replayed |
| Challenge phrase | `gateway_nonces` (`kind='challenge'`) | a recording cannot answer a fresh random phrase |
| Numeric code / PIN | `confirmations` or `OWNER_PIN_HASH` | step-up for high-risk actions |

Behaviour the gateway enforces:

| Situation | Verdict |
| --- | --- |
| Owner, trusted device, low risk | run |
| Owner, trusted device, medium risk | run only with `confirm=true` |
| Owner, trusted device, high risk | `confirm=true` **and** the numeric code shown on the laptop HUD |
| Different speaker | `denied` (`speaker_mismatch`) and counted as a failure |
| Low voice confidence | `ask_verification` — the owner is asked to repeat or answer a challenge |
| Recorded/replayed audio | `denied` (`replay` / `challenge_mismatch`) |
| Unknown device | `denied` at the API gate (`403`) and at pairing time |
| Lost phone | revoke it; sessions are deleted immediately |
| Too many failed authentications | automatic emergency lock |

Voice is never treated as sufficient on its own. A high-risk remote action
always needs a device-bound session plus the code, so a convincing recording
alone cannot empty a folder or move money.

## Trusted devices

Defaults come from `OWNER_TRUSTED_DEVICES`:

```ini
OWNER_TRUSTED_DEVICES=Nothing Phone 2a Plus|phone;Dell laptop|laptop
```

Pairing only succeeds for a name that is on the list (`OWNER_REQUIRE_TRUSTED`):

```powershell
# on the laptop — lists the allowlist
curl http://127.0.0.1:8000/api/owner/status

# enroll another device explicitly (confirmation required)
curl -X POST http://127.0.0.1:8000/api/owner/devices `
  -H "Content-Type: application/json" `
  -d '{"name":"Pixel 9","kind":"phone","confirm":true}'

# pairing payload for the phone (local only). Returns a jarvis:// URI and,
# when the optional qrcode package is installed, a base64 QR PNG.
curl "http://127.0.0.1:8000/api/pair/payload?device_name=Nothing%20Phone%202a%20Plus"

# pair from the phone
curl -X POST http://127.0.0.1:8000/api/pair `
  -H "Content-Type: application/json" `
  -d '{"code":"123456","name":"Nothing Phone 2a Plus"}'
```

The laptop is trusted through loopback (`TRUST_LOOPBACK`); it does not need a
pairing code. Removing a device deletes its sessions on the next request.

## The gateway pipeline

`backend/owner_gateway.py` implements one function — `authorize()` — used by
`POST /api/command`, `POST /api/owner/authorize`, and available to plugins and
agents:

```text
voice score → trusted device → single-use nonce → voice challenge
            → risk level → confirm / strong auth → execute → audit
```

Risk levels:

| Level | Examples | Remote requirement |
| --- | --- | --- |
| low | status, search, weather, agenda, diagnostics | nothing beyond a trusted session |
| medium | open/close apps, write files, browser actions, screenshots | `confirm=true` + fresh nonce |
| high | delete, shutdown, send email/WhatsApp, calls, payments, install, shell, git push | `confirm=true` + nonce + numeric code/PIN |

Local (loopback) requests run without extra prompts; destructive commands
still go through the agent's confirmation modal, so the HUD experience is
unchanged.

### Anti-replay

* State-changing remote calls must carry a `nonce` issued by
  `POST /api/owner/nonce`; each nonce is single-use and bound to the device.
* Voice commands can be challenged: `POST /api/owner/challenge` returns a
  random three-word phrase; the caller must return it in
  `voice_prompt` within `GATEWAY_CHALLENGE_TTL` seconds. A recording cannot
  answer a phrase it has not heard.
* Every decision is written to `gateway_attempts` and the audit log.

### Emergency lock

* `POST /api/owner/lock` (laptop only) freezes every `/api/` route except
  status, attempts and unlock — the HUD and phone get `423 Locked`.
* After `AUTH_MAX_FAILURES` denied authentications inside
  `AUTH_FAILURE_WINDOW_MINUTES`, the lock engages automatically.
* Local unlock works immediately unless `OWNER_PIN_HASH` is configured; remote
  unlock then needs the PIN, and without a PIN it needs `confirm=true` from a
  trusted session. The lock also freezes pairing and device enrollment.

## Endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /api/owner/status` | trust list, lock state, thresholds, recent attempts |
| `GET /api/owner/attempts?limit=30` | failed-auth monitoring |
| `POST /api/owner/lock?reason=` | emergency lock (laptop only) |
| `POST /api/owner/unlock` | `{pin, confirm}` |
| `GET/POST/DELETE /api/owner/devices` | list (any trusted session), enroll/untrust (laptop only) |
| `POST /api/owner/nonce` | issue a single-use request nonce |
| `POST /api/owner/challenge` | issue a voice challenge phrase |
| `POST /api/owner/strong-auth` | issue the numeric code on the laptop HUD |
| `POST /api/owner/authorize` | run the pipeline against a proposed action |
| `POST /api/voice/enroll/samples` | 2–5 base64 WAV recordings, consistency checked |
| `GET /api/pair/payload` | QR/URI payload for a trusted device |

`POST /api/command` now accepts `confirm`, `pin`, `nonce`, `voice_verified`,
`voice_score` and `voice_prompt`, and answers `409` with the decision when the
gateway needs more proof, `403` when it refuses.

## Settings

```ini
OWNER_TRUSTED_DEVICES=Nothing Phone 2a Plus|phone;Dell laptop|laptop
OWNER_REQUIRE_TRUSTED=true
OWNER_VOICE_REQUIRED=true
OWNER_PIN_HASH=            # sha256 hex of a numeric PIN; empty = HUD-issued codes
AUTH_MAX_FAILURES=5
AUTH_FAILURE_WINDOW_MINUTES=15
AUTH_LOCK_MINUTES=30
GATEWAY_CHALLENGE_TTL=120
GATEWAY_NONCE_TTL=300
```

## Client contract (phases 3–4)

The Windows tray client and the Android app consume the same REST/WS API:

1. Pair once with a code from the laptop; store the returned device `token`.
2. Send `Authorization: Bearer <token>` on every call.
3. Call `POST /api/owner/nonce` before a state-changing action and send the
   nonce; retry once with a new nonce on `409`/`401`.
4. For high-risk actions, call `POST /api/owner/strong-auth` on the laptop
   (or read the code off the HUD) and pass it as `pin`.
5. Subscribe to `ws://<host>/ws` for transcript, state and task events.

Android notes: background microphone needs a foreground service with a
visible notification; there is no silent always-listening mode. Location,
camera, notifications and calls require runtime permissions, and message
sending must use approved integrations rather than hijacking the SMS app.
Both clients must degrade to text commands when voice is unavailable.

## JARVIS 4.0 — device hub, shared tasks and clients

Phase 3–4 are now implemented as a scaffold on top of this gateway:

- `backend/device_hub.py` registers trusted devices, queues commands with
  idempotency keys and TTLs, delivers at-least-once until acked, and sweeps
  heartbeats.
- `backend/task_engine.py` provides the shared task state machine with
  checkpoints, events, restart recovery and reassignment to trusted targets.
- `desktop/jarvis_tray.py` is the Windows supervisor (single instance,
  restart budget, autostart, emergency stop).
- `android/` is the Kotlin + Jetpack Compose companion (QR pairing, biometric
  gate, Room queue/dedup, foreground mic voice check, tasks).
- The HUD Ops console has a **Devices** tab for pairing QR codes, hub state and
  queued work.

Full API, WebSocket protocol, configuration and honest limits:
[docs/HUB.md](HUB.md).

## Honest limits

* Voice is convenience-grade authentication; the code/PIN step is what makes
  a high-risk action strong.
* The spectral fallback voiceprint is weaker than Resemblyzer and raises its
  own threshold; install `resemblyzer` for real use.
* Pitch/consistency checks catch obvious enrollment poisoning, not a skilled
  mimic; they are an extra gate, not a biometric guarantee.
* The Android app in `android/` has not been compiled or run on a device in
  this environment; the desktop tray code is offline-tested but the icon has
  not been visually verified.
* Voice commands inside the laptop process still use the in-process speaker
  gate and the agent's confirmation modal; the gateway governs HTTP and
  WebSocket callers, which is where a bypass would otherwise be possible.
* WebSocket clients are checked for a paired trusted session and an unlocked
  gateway, and their `command` messages go through `authorize()`; event
  payloads themselves are not filtered per device.
* Remote access is LAN HTTP plus bearer tokens or a user-managed tunnel; no
  end-to-end encryption layer ships here and the control API must never be
  port-forwarded.
