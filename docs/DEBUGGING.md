# Debugging engine and skill versioning

Two additions that make JARVIS safer when it changes code: a debugging
engine that turns red tests into a diagnosis (and can repair a project), and
version snapshots of its own skill modules.

## 1. Debugging engine (`backend/debug_engine.py`)

`POST /api/debug/diagnose {"project": "C:/dev/my-app"}` runs the project's
suite and returns, for every failing case:

- the test id, failure kind (`failure` / `error`) and exception type,
- the message, e.g. `AssertionError: 2 != 3`,
- the reported `file:line` and a numbered code snippet around it,
- a category (`import`, `syntax`, `reference`, `assertion`, `value`,
  `timeout`, `filesystem`, `network`, `unknown`) and a fix hint.

```
POST /api/debug/diagnose  → {"passed": false, "result": {"cases": [...]}, "snippets": [...], "run_id": 7}
GET  /api/debug/runs      → recent diagnoses and repairs, newest first
GET  /api/debug/runs/7    → the stored report for one run
```

The parser understands unittest output (the default here) and common pytest
lines. Output it cannot recognise is reported as `recognized: false` and is
never treated as a passing suite.

`POST /api/debug/repair {"project": "...", "confirm": true, "max_rounds": 2}`
spends up to `DEBUG_MAX_FIX_ROUNDS` rounds asking the model for whole-file
edits, replays the suite after each round, and stops on green. Rules:

- The project is zipped to `data/backups/projects` before the first edit.
- Edits are limited to files inside the project (`EVOLUTION_MAX_FILES`,
  `EVOLUTION_MAX_FILE_KB`); `.env*`, VCS folders, virtualenvs and generated
  output are refused.
- **Any final red suite restores every file the round touched.** A repair
  reports `status: fixed`, `failed`, `needs_model`, `diagnosed` or
  `already_passing`.
- JARVIS's own source is refused; use the evolution proposals flow for that.
- No model online means diagnosis only (`needs_model`), never a blind edit.

```bash
curl -X POST http://127.0.0.1:8000/api/debug/diagnose \
  -H "Content-Type: application/json" -d '{"project": "C:/dev/my-app"}'
curl -X POST http://127.0.0.1:8000/api/debug/repair \
  -H "Content-Type: application/json" \
  -d '{"project": "C:/dev/my-app", "confirm": true, "max_rounds": 2}'
```

## 2. Skill version snapshots (`backend/skill_versions.py`)

Every file under `backend/skills/` can be snapshotted with its SHA-256 and
full content, so a change can be reviewed and reverted without git.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/skills/versions` | Snapshot history |
| `POST /api/skills/versions` | `{label}` — snapshot now (skipped when nothing changed) |
| `GET /api/skills/versions/{id}` | Files in the snapshot plus drift vs the working tree and the previous snapshot |
| `GET /api/skills/versions/{id}/diff?skill=backend/skills/x.py` | Unified diff against the previous snapshot |
| `POST /api/skills/versions/{id}/restore` | `{skill?, confirm: true, run_tests: true}` — restore one file (or the whole snapshot) |

Restores require `confirm: true`, take a project backup first, and **roll
back when the test suite fails** afterwards. `backend/skills/security.py`
can be snapshotted but never restored this way; changing security policy
stays a manual, reviewed action. The newest 30 snapshots are kept.

A successful self-evolution apply that edits `backend/skills/` records a
snapshot automatically, labelled `evolution-<proposal id>`.

## Settings

```ini
DEBUG_ENABLED=true
DEBUG_MAX_FIX_ROUNDS=2
SKILL_VERSIONING=true
EVOLUTION_ISOLATE=true
```

## Honest limits

- Repairs are whole-file rewrites driven by the active model; there is no
  symbolic reasoner. Quality tracks the model — a small local model makes
  small, careful changes.
- Verification is the project's own automated suite (unittest/pytest) plus
  the compiler; there is no browser-driven end-to-end check yet.
- The parser targets Python's unittest and pytest output; other runners are
  reported as unrecognised instead of guessed at.
- Skill snapshots cover `backend/skills/` only, not the whole repo, and
  restoring the security module is intentionally blocked.
