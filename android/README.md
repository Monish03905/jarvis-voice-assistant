# JARVIS Android companion

Kotlin + Jetpack Compose phone client for the JARVIS laptop brain. The phone is
a **secure companion**, not a second brain: every command is authorized by the
laptop's owner gateway, and the laptop's task database stays the source of truth.

## What is in this scaffold

| Area | Implementation |
| --- | --- |
| Pairing | 6-digit code or QR (`jarvis://pair?...`) issued by the laptop, `POST /api/pair`, bearer session stored with `EncryptedSharedPreferences` |
| Gate | `BiometricPrompt` (strong biometric) before the session can be used; unpublished pairing state clears the token |
| Secure channel | OkHttp WebSocket `/ws?token=...` with `device.hello`, 20 s heartbeats, exponential-backoff reconnect, `hub.ready` outbox flush |
| Queue semantics | Server queues every command until acked; the app persists executed command ids and pending result payloads in Room, dedupes redeliveries by `command_id` |
| Voice | System `SpeechRecognizer` transcript, plus an optional 3-second voice-check sample recorded by a foreground service with a visible notification, verified by `POST /api/voice/verify` against the laptop's enrolled voiceprint |
| Tasks | List, create, cancel, resume and retry through `/api/hub/tasks*`; cached snapshots shown offline from Room |
| Devices | `/api/hub/status` view of trusted devices, online state and queued command counts |
| Safety | Emergency stop (`POST /api/stop`) and resume (`POST /api/resume`); lock/unlock and trust-list changes remain laptop-only |

Not implemented on purpose (laptop-only, per the owner gateway): enrolling
trusted devices, issuing pairing codes, unlocking the owner lock, changing the
PIN, and widening permissions from the phone.

## Build

Prerequisites: Android Studio Ladybug or newer with JDK 17, and an Android
device or emulator running API 26+.

1. Open the `android/` folder in Android Studio (not the repository root).
   Android Studio will download Gradle 8.9 using `gradle/wrapper/gradle-wrapper.properties`.
   The wrapper JAR is intentionally not committed; `gradle wrapper` or
   Android Studio regenerates it.
2. Let Gradle sync (AGP 8.7.3, Kotlin 2.0.21, Compose BOM 2024.12.01).
3. Run the `app` configuration on the phone.

Unit tests (JVM only, no device needed):

```bash
cd android
gradle :app:testDebugUnitTest
```

`PairPayloadTest` covers the QR parser and address normalisation.

## Pairing

1. On the laptop, start JARVIS and open the HUD → **Devices** (or call
   `GET /api/pair/payload` from the laptop itself).
2. The laptop shows a QR code and a 6-digit code. Both expire after
   `PAIRING_TTL_SECONDS`.
3. In the app, scan the QR (or type the laptop LAN address and the code) and
   pair. The response stores a session token valid for `SESSION_TTL_HOURS`.
4. Unlock with the phone's fingerprint each time the app opens.

Only names in `OWNER_TRUSTED_DEVICES` ("Nothing Phone 2a Plus", "Dell laptop")
can pair. Renaming the phone to something else makes pairing fail with 403.

## Network and security notes

- LAN use is HTTP with bearer tokens. Cleartext is enabled by
  `res/xml/network_security_config.xml` for private networks only; never
  port-forward the laptop API. Use Tailscale/WireGuard for remote access.
- Tokens live in EncryptedSharedPreferences and are never logged.
- Microphone access only happens after a tap. The foreground service shows an
  ongoing notification for the full recording and auto-stops after 3 seconds
  or when the user taps Stop. There is no wake word on the phone.
- Android builds and on-device behaviour have **not** been verified in this
  repository's CI: the machine used to write this scaffold has no Android SDK
  or device. Treat the UI as unproven until you run it on hardware.
