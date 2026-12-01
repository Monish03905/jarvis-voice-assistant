# Autonomous software factory

One sentence in, a complete runnable web application out. The factory is a
pipeline rather than a single model call, so a build succeeds even when no
model is reachable.

```
goal -> spec -> architecture -> code generation -> dependency check
     -> start the app -> API tests -> security scan -> latency check
     -> documentation -> deployment files -> preview
```

Everything is persisted in SQLite (`software_builds`) and the security audit
log. Generated projects live under `data/software/<slug>-<timestamp>/` — the
factory never writes anywhere else and never touches JARVIS's own source.

## What a build produces

A FastAPI + SQLite application with:

- account registration and login (PBKDF2 hashing, HMAC-signed tokens, stdlib only);
- per-user records for the entity inferred from the goal;
- a summary dashboard endpoint (`GET /api/summary`);
- a dependency-free JavaScript frontend served by the app;
- an SQL migration (`migrations/001_init.sql`) executed on startup;
- a unittest API suite;
- `Dockerfile`, `.env.example`, `requirements.txt` and a project `README.md`.

The entity and fields come from the goal. Known domains (expense, task,
contact, inventory, note, booking) use curated presets; anything else falls
back to a generic records app. When a brain is online it tailors the spec
(app name, entity, fields); when it is not, the preset is used immediately
instead of waiting on a dead model.

## API

| Method | Path | Notes |
| --- | --- | --- |
| `GET` | `/software` | Factory page: start builds, watch stage progress, preview the app in an iframe |
| `GET` | `/api/software/builds` | Recent builds with stages and reports |
| `POST` | `/api/software/builds` | `{"goal": "...", "confirm": true}` — starts a background build |
| `GET` | `/api/software/builds/{id}` | One build, including the full report |
| `POST` | `/api/software/builds/{id}/cancel` | Stops between stages |
| `POST` | `/api/software/builds/{id}/preview` | Starts the finished app on a free loopback port |
| `POST` | `/api/software/builds/{id}/preview/stop` | Stops the preview server |

```bash
curl -X POST http://127.0.0.1:8000/api/software/builds \
  -H "Content-Type: application/json" \
  -d '{"goal":"build an expense manager with login, dashboard and records","confirm":true}'
```

Then open <http://127.0.0.1:8000/software> or poll `GET /api/software/builds/1`.
Each stage is recorded (`ok`, `failed`, `running`) with a short detail, so the
HUD page shows real progress rather than a spinner.

## Safety model

- One goal per build; nothing existing is modified.
- `confirm: true` is required to start; `SOFTWARE_ENABLED=false` disables it.
- Projects are created only under `SOFTWARE_DIR` (default `data/software`).
- No shell: the app is started with fixed uvicorn arguments on `127.0.0.1`.
- The security stage refuses to pass code containing `eval`, `exec`,
  `shell=True`, `pickle.loads`, disabled TLS verification or hardcoded
  passwords/keys.
- Deployment files are prepared; **nothing is deployed, pushed or published**.
- Preview servers are loopback-only and can be stopped from the page or API.

## Tests and the fix loop

The generated suite covers health, the home page, registration, login, auth
enforcement, CRUD, the summary endpoint and the two expected rejections
(wrong password, duplicate email). If the suite fails and a brain is online,
the factory asks for whole-file fixes (bounded by `SOFTWARE_MAX_FIX_ROUNDS`)
and re-runs the tests. Fixes are restricted to the new project.

## Settings

```ini
SOFTWARE_ENABLED=true
SOFTWARE_MAX_FIX_ROUNDS=2
SOFTWARE_RUN_TIMEOUT=120
# SOFTWARE_DIR=C:/path/to/projects   # optional override
```

Capability status appears on `/api/capabilities` as `software_factory`.

## Honest limits

- The frontend is dependency-free JavaScript, not React; it is intentionally
  small (sign-in, form, table, two counters).
- Verification is HTTP-level plus the generated API test suite. No
  browser-driven end-to-end automation runs during a build.
- Deployment artifacts are generated and validated; the build does not run
  `docker build` or publish anywhere.
- Quality of tailored apps depends on the model; the deterministic presets
  keep every build runnable regardless.
- This builds new apps from a spec — for editing existing projects use the
  coding factory (`/api/factory/jobs`), and for changes to JARVIS itself use
  reviewed evolution proposals (`/api/evolution/proposals`).
