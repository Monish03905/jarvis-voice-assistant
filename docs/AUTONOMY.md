# Autonomous engineering: agents, self-evolution, coding factory

Additions to JARVIS's autonomy layer. All of them are local-first (they use
the current brain provider chain, so they work offline with Ollama or a local
server), persist their state in SQLite, and are audited like every other
privileged action.

Nothing here runs silently: delegation is visible task-by-task, self-edits
require an explicit confirmed apply plus a passing test run, and factory jobs
can be cancelled at any round and roll their edits back.

## 1. Multi-agent delegation (`backend/agents.py`)

Six roles with fixed prompts: **planner, architect, coder, reviewer, tester,
researcher**. Agents reason and return text only — they never execute
actions themselves; anything actionable still goes through the main agent's
confirmation path.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/agents` | Roles, enablement and the 20 most recent runs |
| `POST /api/agents/run` | `{role, task, context}` — one role, one answer |
| `POST /api/agents/delegate` | `{goal, steps?}` — plan (or use given steps) and run them in order |
| `GET /api/agents/tasks` | Delegated task history |
| `GET /api/agents/tasks/{id}` | Steps, statuses and outputs |
| `POST /api/agents/tasks/{id}/cancel` | Cancel between steps |

`POST /api/agents/delegate` example:

```json
{"goal": "Add rate limiting to the research endpoint"}
```

The planner returns a strict JSON step list (`AGENT_MAX_STEPS`, default 6),
unknown roles are dropped, and each step receives the previous outputs as
context. Runs are stored in `agent_tasks`.

## 2. Self-evolution (`backend/evolution.py`)

JARVIS can propose changes to its **own** code, but only as review-gated
proposals:

1. `POST /api/evolution/proposals {"goal": "..."}` — the model returns strict
   JSON: title, rationale and whole-file edits. Paths are whitelisted to
   `backend/`, `tests/`, `docs/`, `README.md` and `DEVELOPMENT_ROADMAP.md`.
   Credentials (`.env*`), `config.py`, `setup.py`, `start.py`, security code,
   CI config, data and logs are refused outright.
2. Inspect the proposal (`GET /api/evolution/proposals`, includes a unified
   diff).
3. `POST /api/evolution/proposals/{id}/apply {"confirm": true}` — JARVIS
   zips the project and, on a clean git repository, applies the patch to a
   throwaway **git worktree** first and runs the suite there. Only a green
   isolated run is promoted to the live files. Non-git or dirty repositories
   fall back to writing the files and testing in place. Either way, **a
   failing suite rolls the change back** and the live tree is left as found.
   The proposal is recorded as `applied` or `rolled_back`.
4. `.../rollback` restores the original files; `.../reject` discards a
   proposal. Applies that touch `backend/skills/` also record a skill
   version snapshot (see [docs/DEBUGGING.md](DEBUGGING.md)).

Limits: `EVOLUTION_MAX_FILES` (default 4) and `EVOLUTION_MAX_FILE_KB`
(default 120) per proposal; whole-file rewrites only, so every diff is
reviewable. Every propose/apply/rollback is audited at `high`/`critical`
risk. With `EVOLUTION_ISOLATE=false` the patch is written and tested in the
live tree (still rolled back on failure).

## 3. Coding factory (`backend/coding_factory.py`)

An autonomous plan–edit–test–fix loop for **other** projects (it refuses
JARVIS's own source; that is the evolution flow):

| Endpoint | Purpose |
| --- | --- |
| `POST /api/factory/jobs` | `{goal, project, max_iterations?, confirm: true}` — starts a background job |
| `GET /api/factory/jobs` | Recent jobs |
| `GET /api/factory/jobs/{id}` | Status, event log, report (files touched, last test output, backup path) |
| `POST /api/factory/jobs/{id}/cancel` | Cancel; unverified edits are rolled back |

Per round the factory asks the coder role for whole-file edits inside the
project, writes them, runs the project's tests, and feeds failures into the
next round (up to 5). The project is snapshotted (`data/backups/projects`)
before the first edit, and **any non-`done` outcome restores the files it
touched**. The project folder must be inside `ALLOWED_FILE_ROOTS` or
`DEV_ROOTS`.

## 4. Debugging engine (`backend/debug_engine.py`)

Parses unittest/pytest failures into a diagnosis (test id, exception type,
`file:line`, snippet, category, hint) and can repair a project with bounded,
backed-up, rollback-protected edit rounds. Full guide:
[docs/DEBUGGING.md](DEBUGGING.md).

## 5. Skill versioning (`backend/skill_versions.py`)

Snapshots every module under `backend/skills/` with content and SHA-256,
offering history, diffs and guarded restores (confirmation required, test
run afterwards, automatic rollback on failure, security module protected).
See [docs/DEBUGGING.md](DEBUGGING.md).

## Settings

```ini
AGENTS_ENABLED=true
AGENT_MAX_STEPS=6
EVOLUTION_ENABLED=true
EVOLUTION_MAX_FILES=4
EVOLUTION_MAX_FILE_KB=120
EVOLUTION_ISOLATE=true
FACTORY_ENABLED=true
FACTORY_MAX_ITERATIONS=3
FACTORY_STEP_TIMEOUT=600
DEBUG_ENABLED=true
DEBUG_MAX_FIX_ROUNDS=2
SKILL_VERSIONING=true
```

Set any `*_ENABLED` to `false` to turn that subsystem off; its capability
entry then reports `needs_setup`.

## Current limits (honest list)

- The HUD has API access but no dedicated panels for these screens yet;
  use the endpoints or `curl` from the JARVIS computer.
- Agents return analysis and code as text; acting on it is a normal JARVIS
  command with confirmation, by design.
- Self-evolution cannot change credentials, security policy or config, and
  cannot add dependencies; proposals that need either must be done by hand.
- Factory and debugging quality depend on the active model; small local
  models produce smaller, more careful changes than cloud models.
- The debugging engine needs an online brain to repair (diagnosis always
  works); stale snapshots restore a full file, not a partial patch.

## Building brand-new apps

This page covers editing projects and JARVIS itself. To generate a complete new
application from one sentence (spec, backend, frontend, migration, tests,
deployment files and a live preview), see
[docs/SOFTWARE_FACTORY.md](SOFTWARE_FACTORY.md).
