"""SQLite persistence for JARVIS: contacts, memories, money, reminders, history."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Any, Iterable, Optional

from config import DB_PATH

_LOCK = threading.RLock()
_INITIALISED = False
SCHEMA_VERSION = 3
_FTS_READY = False

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT 'any',
    handle TEXT,
    phone TEXT,
    email TEXT,
    notes TEXT,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_contacts_unique
    ON contacts(lower(name), platform);
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT 'fact',
    text TEXT NOT NULL,
    importance INTEGER NOT NULL DEFAULT 3,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    amount REAL NOT NULL,
    category TEXT NOT NULL DEFAULT 'general',
    note TEXT,
    occurred_on TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS budgets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    amount REAL NOT NULL,
    period TEXT NOT NULL DEFAULT 'month',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    due_at TEXT,
    done INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    priority INTEGER NOT NULL DEFAULT 2,
    due_at TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    ends_at TEXT,
    location TEXT,
    notes TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS commands (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    text TEXT NOT NULL,
    action TEXT,
    success INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    goal TEXT NOT NULL,
    steps TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- JARVIS 2.0 persistence -------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'local',
    channel TEXT NOT NULL DEFAULT 'api',
    action TEXT NOT NULL,
    risk TEXT NOT NULL DEFAULT 'low',
    status TEXT NOT NULL DEFAULT 'ok',
    target TEXT,
    request_id TEXT,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_events(ts DESC);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_events(action, ts DESC);
CREATE INDEX IF NOT EXISTS idx_audit_risk ON audit_events(risk, ts DESC);

CREATE TABLE IF NOT EXISTS model_metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    provider TEXT,
    model TEXT,
    task TEXT,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms REAL NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    ok INTEGER NOT NULL DEFAULT 1,
    error TEXT,
    request_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_metrics_ts ON model_metrics(ts DESC);

CREATE TABLE IF NOT EXISTS memory_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    layer TEXT NOT NULL DEFAULT 'long',
    kind TEXT NOT NULL DEFAULT 'fact',
    text TEXT NOT NULL,
    normalized TEXT NOT NULL,
    hash TEXT NOT NULL,
    importance INTEGER NOT NULL DEFAULT 3,
    source TEXT NOT NULL DEFAULT 'user',
    source_ref TEXT,
    expires_at TEXT,
    pinned INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_used_at TEXT,
    use_count INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_hash ON memory_items(hash);
CREATE INDEX IF NOT EXISTS idx_memory_layer ON memory_items(layer, kind, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_memory_expiry ON memory_items(expires_at);

CREATE TABLE IF NOT EXISTS knowledge_docs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    path TEXT NOT NULL,
    mime TEXT,
    size INTEGER NOT NULL DEFAULT 0,
    hash TEXT NOT NULL,
    chunks INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_knowledge_hash ON knowledge_docs(hash);
CREATE TABLE IF NOT EXISTS knowledge_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id INTEGER NOT NULL REFERENCES knowledge_docs(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    text TEXT NOT NULL,
    hash TEXT NOT NULL,
    embedding BLOB,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON knowledge_chunks(doc_id, ordinal);

CREATE TABLE IF NOT EXISTS voice_profiles (
    name TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    threshold REAL NOT NULL DEFAULT 0.78,
    samples INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_used TEXT
);
CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    scope TEXT NOT NULL DEFAULT 'remote',
    created_at TEXT NOT NULL,
    last_seen TEXT,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS auth_sessions (
    token_hash TEXT PRIMARY KEY,
    device_id INTEGER,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_seen TEXT,
    ip TEXT,
    user_agent TEXT,
    scopes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS pairing_codes (
    code_hash TEXT PRIMARY KEY,
    device_name TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    approved INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS confirmations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action TEXT NOT NULL,
    params_hash TEXT NOT NULL,
    code_hash TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT 'local',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    used_at TEXT
);

CREATE TABLE IF NOT EXISTS plugins (
    name TEXT PRIMARY KEY,
    version TEXT NOT NULL DEFAULT '0.0.0',
    path TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    permissions TEXT NOT NULL DEFAULT '[]',
    manifest TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'loaded',
    last_checked TEXT
);
CREATE TABLE IF NOT EXISTS scheduled_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    goal TEXT NOT NULL,
    run_at TEXT,
    repeat_seconds INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    plan_id INTEGER,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    cancel_requested INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_jobs_due ON scheduled_jobs(status, run_at);

CREATE TABLE IF NOT EXISTS focus_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    minutes INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    completed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS habits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    cadence TEXT NOT NULL DEFAULT 'daily',
    created_at TEXT NOT NULL,
    last_done TEXT,
    streak INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS habit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    habit_id INTEGER NOT NULL REFERENCES habits(id) ON DELETE CASCADE,
    done_on TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_habit_day ON habit_logs(habit_id, done_on);

CREATE TABLE IF NOT EXISTS workflow_recordings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    events TEXT NOT NULL,
    duration REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_meta (
    task_id INTEGER PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
    recurrence TEXT,
    depends_on TEXT,
    progress INTEGER NOT NULL DEFAULT 0,
    tags TEXT
);
CREATE TABLE IF NOT EXISTS crash_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    component TEXT,
    message TEXT,
    trace TEXT,
    resolved INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS developer_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    command TEXT NOT NULL,
    cwd TEXT,
    exit_code INTEGER,
    output TEXT,
    duration_ms REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    goal TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'delegate',
    status TEXT NOT NULL DEFAULT 'running',
    steps TEXT NOT NULL DEFAULT '[]',
    result TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    cancel_requested INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS evolution_proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    goal TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    rationale TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'proposed',
    edits TEXT NOT NULL DEFAULT '[]',
    diff TEXT NOT NULL DEFAULT '',
    tests_ok INTEGER,
    tests_output TEXT,
    backup TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS factory_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    goal TEXT NOT NULL,
    project TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    iteration INTEGER NOT NULL DEFAULT 0,
    max_iterations INTEGER NOT NULL DEFAULT 3,
    log TEXT NOT NULL DEFAULT '[]',
    report TEXT,
    backup TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    cancel_requested INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS software_builds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    goal TEXT NOT NULL,
    slug TEXT NOT NULL,
    path TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    stage TEXT NOT NULL DEFAULT '',
    progress INTEGER NOT NULL DEFAULT 0,
    spec TEXT NOT NULL DEFAULT '{}',
    stages TEXT NOT NULL DEFAULT '[]',
    tests TEXT,
    report TEXT,
    url TEXT,
    port INTEGER,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS debug_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'diagnose',
    status TEXT NOT NULL DEFAULT 'running',
    summary TEXT,
    report TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL DEFAULT '',
    files INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_id INTEGER NOT NULL,
    skill TEXT NOT NULL,
    sha TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trusted_devices (
    key TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'phone',
    trusted_at TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    notes TEXT
);
CREATE TABLE IF NOT EXISTS gateway_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'api',
    device TEXT,
    risk TEXT NOT NULL DEFAULT 'low',
    verdict TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    score REAL,
    ip TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gateway_nonces (
    nonce TEXT PRIMARY KEY,
    device TEXT,
    kind TEXT NOT NULL DEFAULT 'request',
    prompt TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS hub_devices (
    name TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'phone',
    capabilities TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'offline',
    platform TEXT,
    app_version TEXT,
    last_seen TEXT,
    connected_at TEXT
);
CREATE TABLE IF NOT EXISTS hub_commands (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    command_id TEXT NOT NULL UNIQUE,
    device TEXT NOT NULL,
    action TEXT NOT NULL,
    params TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL DEFAULT 'queued',
    risk TEXT NOT NULL DEFAULT 'low',
    requested_by TEXT,
    idempotency_key TEXT UNIQUE,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    delivered_at TEXT,
    acked_at TEXT,
    finished_at TEXT,
    result TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_hub_commands_device ON hub_commands(device, state);
CREATE INDEX IF NOT EXISTS idx_hub_commands_state ON hub_commands(state, created_at DESC);
CREATE TABLE IF NOT EXISTS hub_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT 'laptop',
    target TEXT NOT NULL DEFAULT 'laptop',
    status TEXT NOT NULL DEFAULT 'CREATED',
    priority INTEGER NOT NULL DEFAULT 2,
    permissions TEXT NOT NULL DEFAULT '[]',
    plan TEXT NOT NULL DEFAULT '[]',
    progress INTEGER NOT NULL DEFAULT 0,
    checkpoints TEXT NOT NULL DEFAULT '[]',
    attempts INTEGER NOT NULL DEFAULT 0,
    result TEXT,
    error TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hub_tasks_status ON hub_tasks(status, updated_at DESC);
CREATE TABLE IF NOT EXISTS hub_task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    progress INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hub_events_task ON hub_task_events(task_id, id);
"""

_FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    text, memory_id UNINDEXED, tokenize='unicode61'
);
CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
    text, chunk_id UNINDEXED, doc_id UNINDEXED, tokenize='unicode61'
);
CREATE TRIGGER IF NOT EXISTS memory_fts_ai AFTER INSERT ON memory_items BEGIN
    INSERT INTO memory_fts(text, memory_id) VALUES (new.text, new.id);
END;
CREATE TRIGGER IF NOT EXISTS memory_fts_ad AFTER DELETE ON memory_items BEGIN
    DELETE FROM memory_fts WHERE memory_id = old.id;
END;
CREATE TRIGGER IF NOT EXISTS memory_fts_au AFTER UPDATE OF text ON memory_items BEGIN
    DELETE FROM memory_fts WHERE memory_id = old.id;
    INSERT INTO memory_fts(text, memory_id) VALUES (new.text, new.id);
END;
CREATE TRIGGER IF NOT EXISTS knowledge_fts_ai AFTER INSERT ON knowledge_chunks BEGIN
    INSERT INTO knowledge_fts(text, chunk_id, doc_id) VALUES (new.text, new.id, new.doc_id);
END;
CREATE TRIGGER IF NOT EXISTS knowledge_fts_ad AFTER DELETE ON knowledge_chunks BEGIN
    DELETE FROM knowledge_fts WHERE chunk_id = old.id;
END;
"""

_COLUMNS = {
    "tasks": {
        "recurrence": "TEXT",
        "depends_on": "TEXT",
        "progress": "INTEGER NOT NULL DEFAULT 0",
        "tags": "TEXT",
    },
    "events": {
        "source": "TEXT NOT NULL DEFAULT 'local'",
        "external_id": "TEXT",
        "all_day": "INTEGER NOT NULL DEFAULT 0",
    },
    "plans": {
        "error": "TEXT",
        "graph": "TEXT",
        "parent_id": "INTEGER",
        "cancel_requested": "INTEGER NOT NULL DEFAULT 0",
    },
    "commands": {
        "latency_ms": "REAL NOT NULL DEFAULT 0",
        "request_id": "TEXT",
    },
    "conversations": {
        "session": "TEXT",
        "tokens": "INTEGER NOT NULL DEFAULT 0",
    },
}


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    for table, columns in _COLUMNS.items():
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    if current < SCHEMA_VERSION:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _init_fts(conn: sqlite3.Connection) -> None:
    global _FTS_READY
    try:
        conn.executescript(_FTS_SCHEMA)
        # Backfill only when the index is empty but memories exist.
        indexed = conn.execute("SELECT COUNT(*) FROM memory_fts").fetchone()[0]
        stored = conn.execute("SELECT COUNT(*) FROM memory_items").fetchone()[0]
        if stored and not indexed:
            conn.execute(
                "INSERT INTO memory_fts(text, memory_id) SELECT text, id FROM memory_items"
            )
        chunks = conn.execute("SELECT COUNT(*) FROM knowledge_chunks").fetchone()[0]
        chunk_index = conn.execute("SELECT COUNT(*) FROM knowledge_fts").fetchone()[0]
        if chunks and not chunk_index:
            conn.execute(
                "INSERT INTO knowledge_fts(text, chunk_id, doc_id) "
                "SELECT text, id, doc_id FROM knowledge_chunks"
            )
        _FTS_READY = True
    except sqlite3.OperationalError:
        _FTS_READY = False


def _init() -> None:
    global _INITIALISED
    if _INITIALISED:
        return
    with _LOCK:
        if _INITIALISED:
            return
        with _connect() as conn:
            conn.executescript(SCHEMA)
            _migrate(conn)
            _init_fts(conn)
        _INITIALISED = True


@contextmanager
def cursor():
    _init()
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ------------------------------------------------------------------ settings
def get_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    with cursor() as c:
        row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with cursor() as c:
        c.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


# ------------------------------------------------------------------ contacts
def upsert_contact(
    name: str,
    platform: str = "any",
    handle: str | None = None,
    phone: str | None = None,
    email: str | None = None,
    notes: str | None = None,
) -> None:
    with cursor() as c:
        c.execute(
            """INSERT INTO contacts(name,platform,handle,phone,email,notes,created_at)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(lower(name),platform) DO UPDATE SET
                 handle=COALESCE(excluded.handle, contacts.handle),
                 phone=COALESCE(excluded.phone, contacts.phone),
                 email=COALESCE(excluded.email, contacts.email),
                 notes=COALESCE(excluded.notes, contacts.notes)""",
            (name.strip(), platform, handle, phone, email, notes, _now()),
        )


def find_contact(name: str, platform: str | None = None) -> Optional[dict]:
    with cursor() as c:
        if platform and platform != "any":
            row = c.execute(
                "SELECT * FROM contacts WHERE lower(name) LIKE ? AND (platform=? OR platform='any') "
                "ORDER BY (platform=?) DESC LIMIT 1",
                (f"%{name.lower()}%", platform, platform),
            ).fetchone()
        else:
            row = c.execute(
                "SELECT * FROM contacts WHERE lower(name) LIKE ? ORDER BY id LIMIT 1",
                (f"%{name.lower()}%",),
            ).fetchone()
        return dict(row) if row else None


def list_contacts(platform: str | None = None) -> list[dict]:
    with cursor() as c:
        rows = c.execute(
            "SELECT * FROM contacts WHERE (? IS NULL OR platform=? OR platform='any') ORDER BY name",
            (platform, platform),
        ).fetchall()
        return [dict(r) for r in rows]


# ------------------------------------------------------------------ memories
def remember(text: str, kind: str = "fact", importance: int = 3) -> None:
    with cursor() as c:
        c.execute(
            "INSERT INTO memories(kind,text,importance,created_at) VALUES(?,?,?,?)",
            (kind, text.strip(), importance, _now()),
        )


def recall(query: str | None = None, limit: int = 12) -> list[dict]:
    with cursor() as c:
        if query:
            rows = c.execute(
                "SELECT * FROM memories WHERE text LIKE ? ORDER BY importance DESC, id DESC LIMIT ?",
                (f"%{query}%", limit),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM memories ORDER BY importance DESC, id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]


# ------------------------------------------------------------------ money
def add_transaction(kind: str, amount: float, category: str = "general",
                    note: str = "", occurred_on: str | None = None) -> None:
    day = occurred_on or date.today().isoformat()
    with cursor() as c:
        c.execute(
            "INSERT INTO transactions(kind,amount,category,note,occurred_on,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (kind, float(amount), category.strip().lower() or "general", note, day, _now()),
        )


def set_budget(category: str, amount: float, period: str = "month") -> None:
    with cursor() as c:
        c.execute("DELETE FROM budgets WHERE lower(category)=? AND period=?",
                  (category.strip().lower(), period))
        c.execute(
            "INSERT INTO budgets(category,amount,period,created_at) VALUES(?,?,?,?)",
            (category.strip().lower(), float(amount), period, _now()),
        )


def money_summary(month: str | None = None) -> dict:
    month = month or date.today().strftime("%Y-%m")
    with cursor() as c:
        income = c.execute(
            "SELECT COALESCE(SUM(amount),0) v FROM transactions "
            "WHERE kind='income' AND occurred_on LIKE ?", (month + "%",)
        ).fetchone()["v"]
        spent = c.execute(
            "SELECT COALESCE(SUM(amount),0) v FROM transactions "
            "WHERE kind='expense' AND occurred_on LIKE ?", (month + "%",)
        ).fetchone()["v"]
        by_cat = c.execute(
            "SELECT category, SUM(amount) total FROM transactions "
            "WHERE kind='expense' AND occurred_on LIKE ? GROUP BY category ORDER BY total DESC",
            (month + "%",),
        ).fetchall()
        budgets = c.execute("SELECT * FROM budgets WHERE period='month'").fetchall()
        recent = c.execute(
            "SELECT * FROM transactions ORDER BY id DESC LIMIT 20"
        ).fetchall()
        return {
            "month": month,
            "income": round(income, 2),
            "spent": round(spent, 2),
            "balance": round(income - spent, 2),
            "by_category": [dict(r) for r in by_cat],
            "budgets": [dict(r) for r in budgets],
            "recent": [dict(r) for r in recent],
        }


# ------------------------------------------------------------------ reminders
def add_reminder(text: str, due_at: str | None) -> int:
    with cursor() as c:
        cur = c.execute(
            "INSERT INTO reminders(text,due_at,done,created_at) VALUES(?,?,0,?)",
            (text, due_at, _now()),
        )
        return int(cur.lastrowid)


def due_reminders() -> list[dict]:
    now = datetime.now().isoformat(timespec="minutes")
    with cursor() as c:
        rows = c.execute(
            "SELECT * FROM reminders WHERE done=0 AND due_at IS NOT NULL AND due_at<=? "
            "ORDER BY due_at", (now,)
        ).fetchall()
        return [dict(r) for r in rows]


def complete_reminder(reminder_id: int) -> None:
    with cursor() as c:
        c.execute("UPDATE reminders SET done=1 WHERE id=?", (reminder_id,))


def list_reminders(include_done: bool = False) -> list[dict]:
    with cursor() as c:
        rows = c.execute(
            "SELECT * FROM reminders WHERE (?=1 OR done=0) ORDER BY done, due_at",
            (1 if include_done else 0,),
        ).fetchall()
        return [dict(r) for r in rows]


# ------------------------------------------------------------------ tasks
def add_task(title: str, priority: int = 2, due_at: str | None = None) -> int:
    with cursor() as c:
        cur = c.execute(
            "INSERT INTO tasks(title,status,priority,due_at,created_at) VALUES(?, 'open', ?, ?, ?)",
            (title.strip(), int(priority), due_at, _now()),
        )
        return int(cur.lastrowid)


def list_tasks(include_done: bool = False) -> list[dict]:
    with cursor() as c:
        rows = c.execute(
            "SELECT * FROM tasks WHERE (?=1 OR status='open') ORDER BY status, priority, due_at, id",
            (1 if include_done else 0,),
        ).fetchall()
        return [dict(r) for r in rows]


def complete_task(task_id: int | None = None, match: str | None = None) -> dict | None:
    with cursor() as c:
        row = None
        if task_id is not None:
            row = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        elif match:
            row = c.execute(
                "SELECT * FROM tasks WHERE status='open' AND lower(title) LIKE ? "
                "ORDER BY priority, id LIMIT 1",
                (f"%{match.lower()}%",),
            ).fetchone()
        if not row:
            return None
        c.execute(
            "UPDATE tasks SET status='done', completed_at=? WHERE id=?",
            (_now(), row["id"]),
        )
        return dict(row)


# ------------------------------------------------------------------ events
def add_event(title: str, starts_at: str, ends_at: str | None = None,
              location: str | None = None, notes: str | None = None,
              source: str | None = None, external_id: str | None = None,
              all_day: int = 0) -> int:
    with cursor() as c:
        if external_id:
            existing = c.execute(
                "SELECT id FROM events WHERE source=? AND external_id=?",
                (source or "external", external_id),
            ).fetchone()
            if existing:
                return int(existing["id"])
        cur = c.execute(
            "INSERT INTO events(title,starts_at,ends_at,location,notes,created_at,"
            "source,external_id,all_day) VALUES(?,?,?,?,?,?,?,?,?)",
            (title.strip(), starts_at, ends_at, location, notes, _now(),
             source, external_id, all_day),
        )
        return int(cur.lastrowid)


def external_event_ids() -> set[str]:
    with cursor() as c:
        rows = c.execute(
            "SELECT external_id FROM events WHERE external_id IS NOT NULL"
        ).fetchall()
        return {row["external_id"] for row in rows}


def list_events(day: str | None = None, limit: int = 20) -> list[dict]:
    with cursor() as c:
        if day:
            rows = c.execute(
                "SELECT * FROM events WHERE starts_at LIKE ? ORDER BY starts_at LIMIT ?",
                (f"{day}%", limit),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM events WHERE starts_at >= ? ORDER BY starts_at LIMIT ?",
                (datetime.now().isoformat(timespec="minutes"), limit),
            ).fetchall()
        return [dict(r) for r in rows]


def agenda(day: str | None = None) -> dict:
    day = day or date.today().isoformat()
    tasks = [t for t in list_tasks() if t["due_at"] is None or t["due_at"].startswith(day)]
    return {
        "day": day,
        "events": list_events(day),
        "tasks": tasks[:10],
        "reminders": [r for r in list_reminders() if not r["due_at"] or r["due_at"].startswith(day)],
    }


# ------------------------------------------------------------------ focus
def start_focus(label: str, minutes: int) -> int:
    with cursor() as c:
        cur = c.execute(
            "INSERT INTO focus_sessions(label,minutes,started_at,completed) VALUES(?,?,?,0)",
            ((label or "focus").strip()[:120], max(1, int(minutes)), _now()),
        )
        return int(cur.lastrowid)


def finish_focus(session_id: int, completed: bool = True) -> Optional[dict]:
    with cursor() as c:
        row = c.execute("SELECT * FROM focus_sessions WHERE id=?", (session_id,)).fetchone()
        if not row:
            return None
        c.execute(
            "UPDATE focus_sessions SET ended_at=?, completed=? WHERE id=?",
            (_now(), 1 if completed else 0, session_id),
        )
        return dict(row, ended_at=_now(), completed=1 if completed else 0)


def active_focus() -> Optional[dict]:
    with cursor() as c:
        row = c.execute(
            "SELECT * FROM focus_sessions WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None


def focus_summary(days: int = 7) -> dict:
    cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    with cursor() as c:
        rows = c.execute(
            "SELECT * FROM focus_sessions WHERE started_at>=? ORDER BY started_at DESC",
            (cutoff,),
        ).fetchall()
    done = [r for r in rows if r["completed"]]
    return {
        "days": days,
        "sessions": len(rows),
        "completed": len(done),
        "minutes": sum(r["minutes"] for r in done),
        "recent": [dict(r) for r in rows[:10]],
        "active": active_focus(),
    }


# ------------------------------------------------------------------ habits
def add_habit(name: str, cadence: str = "daily") -> int:
    clean = (name or "").strip()[:120]
    if not clean:
        raise ValueError("habit name is required")
    with cursor() as c:
        cur = c.execute(
            "INSERT OR IGNORE INTO habits(name,cadence,created_at) VALUES(?,?,?)",
            (clean, cadence or "daily", _now()),
        )
        if cur.lastrowid:
            return int(cur.lastrowid)
        row = c.execute("SELECT id FROM habits WHERE name=?", (clean,)).fetchone()
        return int(row["id"]) if row else 0


def list_habits() -> list[dict]:
    with cursor() as c:
        rows = c.execute("SELECT * FROM habits ORDER BY name").fetchall()
        return [dict(r) for r in rows]


def log_habit(name: str) -> Optional[dict]:
    clean = (name or "").strip()
    today = date.today().isoformat()
    with cursor() as c:
        row = c.execute("SELECT * FROM habits WHERE name=?", (clean,)).fetchone()
        if not row:
            return None
        streak = row["streak"] or 0
        last = row["last_done"]
        if last == today:
            return dict(row, already=True)
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        streak = streak + 1 if last == yesterday else 1
        c.execute(
            "INSERT OR IGNORE INTO habit_logs(habit_id,done_on,created_at) VALUES(?,?,?)",
            (row["id"], today, _now()),
        )
        c.execute(
            "UPDATE habits SET last_done=?, streak=? WHERE id=?",
            (today, streak, row["id"]),
        )
        return dict(row, last_done=today, streak=streak, already=False)


def habit_summary() -> dict:
    habits = list_habits()
    today = date.today().isoformat()
    return {
        "habits": habits,
        "done_today": sum(1 for h in habits if h["last_done"] == today),
        "total": len(habits),
        "best_streak": max((h["streak"] or 0 for h in habits), default=0),
    }


# ------------------------------------------------------------------ workflows
def save_workflow(name: str, events: list[dict], duration: float = 0.0) -> int:
    with cursor() as c:
        cur = c.execute(
            "INSERT INTO workflow_recordings(name,events,duration,created_at) VALUES(?,?,?,?)",
            (name[:120], json.dumps(events, default=str), round(duration, 2), _now()),
        )
        return int(cur.lastrowid)


def list_workflows() -> list[dict]:
    with cursor() as c:
        rows = c.execute(
            "SELECT id,name,events,duration,created_at FROM workflow_recordings ORDER BY id DESC"
        ).fetchall()
    out = []
    for row in rows:
        try:
            events = json.loads(row["events"] or "[]")
        except json.JSONDecodeError:
            events = []
        out.append({"id": row["id"], "name": row["name"],
                    "steps": len(events), "duration": row["duration"],
                    "created_at": row["created_at"]})
    return out


def get_workflow(name: str) -> Optional[dict]:
    with cursor() as c:
        row = c.execute(
            "SELECT * FROM workflow_recordings WHERE name=? ORDER BY id DESC LIMIT 1", (name,)
        ).fetchone()
        if not row:
            return None
        try:
            events = json.loads(row["events"] or "[]")
        except json.JSONDecodeError:
            events = []
        return dict(row, events=events)


def delete_workflow(name: str) -> bool:
    with cursor() as c:
        cur = c.execute("DELETE FROM workflow_recordings WHERE name=?", (name,))
        return bool(cur.rowcount)


# ------------------------------------------------------------------ plans
def add_plan(goal: str, steps: list[dict], status: str = "pending") -> int:
    with cursor() as c:
        cur = c.execute(
            "INSERT INTO plans(goal,steps,status,created_at,updated_at) VALUES(?,?,?,?,?)",
            (goal, json.dumps(steps), status, _now(), _now()),
        )
        return int(cur.lastrowid)


def update_plan(plan_id: int, steps: list[dict] | None = None,
                status: str | None = None) -> None:
    with cursor() as c:
        if steps is not None:
            c.execute(
                "UPDATE plans SET steps=?, status=COALESCE(?, status), updated_at=? WHERE id=?",
                (json.dumps(steps), status, _now(), plan_id),
            )
        else:
            c.execute(
                "UPDATE plans SET status=COALESCE(?, status), updated_at=? WHERE id=?",
                (status, _now(), plan_id),
            )


def _plan_row(row: sqlite3.Row) -> dict:
    item = dict(row)
    for key in ("steps", "graph"):
        if item.get(key):
            try:
                item[key] = json.loads(item[key])
            except (TypeError, json.JSONDecodeError):
                item[key] = [] if key == "steps" else {}
    return item


def recent_plans(limit: int = 10) -> list[dict]:
    with cursor() as c:
        rows = c.execute(
            "SELECT * FROM plans ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [_plan_row(row) for row in rows]


def get_plan(plan_id: int) -> dict | None:
    with cursor() as c:
        row = c.execute("SELECT * FROM plans WHERE id=?", (plan_id,)).fetchone()
        return _plan_row(row) if row else None


def update_plan_state(plan_id: int, steps: list[dict] | None = None,
                      status: str | None = None, error: str | None = None,
                      cancel_requested: bool | None = None) -> None:
    with cursor() as c:
        if steps is not None:
            c.execute("UPDATE plans SET steps=?, updated_at=? WHERE id=?",
                      (json.dumps(steps), _now(), plan_id))
        if status is not None:
            c.execute("UPDATE plans SET status=?, updated_at=? WHERE id=?",
                      (status, _now(), plan_id))
        if error is not None:
            c.execute("UPDATE plans SET error=? WHERE id=?", (error[:2000], plan_id))
        if cancel_requested is not None:
            c.execute("UPDATE plans SET cancel_requested=? WHERE id=?",
                      (1 if cancel_requested else 0, plan_id))


def plan_cancel_requested(plan_id: int) -> bool:
    with cursor() as c:
        row = c.execute("SELECT cancel_requested FROM plans WHERE id=?", (plan_id,)).fetchone()
        return bool(row and row["cancel_requested"])


# ------------------------------------------------------------------ scheduled jobs
def add_job(goal: str, run_at: str | None, repeat_seconds: int = 0,
            status: str = "pending") -> int:
    now = _now()
    with cursor() as c:
        cur = c.execute(
            "INSERT INTO scheduled_jobs(goal,run_at,repeat_seconds,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?)",
            (goal, run_at, int(repeat_seconds or 0), status, now, now),
        )
        return int(cur.lastrowid)


def due_jobs(now: str | None = None) -> list[dict]:
    now = now or _now()
    with cursor() as c:
        rows = c.execute(
            "SELECT * FROM scheduled_jobs WHERE status='pending' "
            "AND (run_at IS NULL OR run_at<=?) ORDER BY run_at, id LIMIT 20",
            (now,),
        ).fetchall()
        return [dict(r) for r in rows]


def claim_job(job_id: int) -> bool:
    with cursor() as c:
        cur = c.execute(
            "UPDATE scheduled_jobs SET status='running', updated_at=? "
            "WHERE id=? AND status='pending'", (_now(), job_id),
        )
        return cur.rowcount > 0


def finish_job(job_id: int, status: str, next_run: str | None = None,
               error: str | None = None) -> None:
    with cursor() as c:
        c.execute(
            "UPDATE scheduled_jobs SET status=?, run_at=COALESCE(?, run_at), "
            "attempts=attempts+1, last_error=?, updated_at=? WHERE id=?",
            (status, next_run, error, _now(), job_id),
        )


def list_jobs(limit: int = 50) -> list[dict]:
    with cursor() as c:
        rows = c.execute(
            "SELECT * FROM scheduled_jobs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]


def cancel_job(job_id: int) -> bool:
    with cursor() as c:
        cur = c.execute(
            "UPDATE scheduled_jobs SET status='cancelled', cancel_requested=1, updated_at=? "
            "WHERE id=? AND status IN ('pending','running')", (_now(), job_id),
        )
        return cur.rowcount > 0


# ------------------------------------------------------------------ history
def log_command(source: str, text: str, action: str | None, success: bool) -> None:
    with cursor() as c:
        c.execute(
            "INSERT INTO commands(source,text,action,success,created_at) VALUES(?,?,?,?,?)",
            (source, text, action, 1 if success else 0, _now()),
        )


def log_message(role: str, content: str) -> None:
    with cursor() as c:
        c.execute(
            "INSERT INTO conversations(role,content,created_at) VALUES(?,?,?)",
            (role, content, _now()),
        )


def recent_messages(limit: int = 20) -> list[dict]:
    with cursor() as c:
        rows = c.execute(
            "SELECT role, content FROM conversations ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in reversed(rows)]


def command_stats() -> dict:
    with cursor() as c:
        total = c.execute("SELECT COUNT(*) v FROM commands").fetchone()["v"]
        ok = c.execute("SELECT COUNT(*) v FROM commands WHERE success=1").fetchone()["v"]
        top = c.execute(
            "SELECT action, COUNT(*) n FROM commands WHERE action IS NOT NULL "
            "GROUP BY action ORDER BY n DESC LIMIT 5"
        ).fetchall()
        return {"total": total, "success": ok, "top_actions": [dict(r) for r in top]}


# ------------------------------------------------------------------ maintenance
def schema_version() -> int:
    _init()
    conn = _connect()
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def fts_ready() -> bool:
    _init()
    return _FTS_READY


def database_stats() -> dict:
    _init()
    tables = (
        "contacts", "memories", "memory_items", "knowledge_docs", "knowledge_chunks",
        "transactions", "budgets", "reminders", "tasks", "events", "plans",
        "commands", "conversations", "audit_events", "model_metrics", "devices",
        "scheduled_jobs", "habits", "focus_sessions", "workflow_recordings",
    )
    with cursor() as c:
        counts = {
            table: c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in tables
        }
    path = Path(DB_PATH)
    return {
        "schema_version": schema_version(),
        "fts": _FTS_READY,
        "path": str(path),
        "size_mb": round(path.stat().st_size / 1e6, 2) if path.exists() else 0,
        "counts": counts,
    }


def backup(destination: str | Path | None = None,
           db_path: str | Path | None = None) -> Path:
    """Create a consistent copy using SQLite's online backup API."""
    _init()
    source_path = Path(db_path or DB_PATH)
    if destination is None:
        backups = source_path.parent / "backups"
        backups.mkdir(parents=True, exist_ok=True)
        destination = backups / f"jarvis-{datetime.now():%Y%m%d-%H%M%S}.db"
    dest = Path(destination)
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(source_path)
    out = sqlite3.connect(dest)
    try:
        with out:
            src.backup(out)
    finally:
        out.close()
        src.close()
    return dest


def restore(source: str | Path, db_path: str | Path | None = None) -> None:
    """Replace the live database from a verified backup.

    Stop JARVIS first; a restore while requests are in flight can lose writes.
    """
    global _INITIALISED
    src_path = Path(source)
    if not src_path.exists():
        raise FileNotFoundError(f"Backup not found: {src_path}")
    target_path = Path(db_path or DB_PATH)
    check = sqlite3.connect(src_path)
    try:
        verdict = check.execute("PRAGMA quick_check").fetchone()[0]
        if verdict != "ok":
            raise ValueError(f"Backup is corrupt: {verdict}")
        tables = {row[0] for row in check.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        if "settings" not in tables:
            raise ValueError("Backup does not look like a JARVIS database")
    finally:
        check.close()
    with _LOCK:
        _INITIALISED = False
        src = sqlite3.connect(src_path)
        target = sqlite3.connect(target_path)
        try:
            with target:
                src.backup(target)
        finally:
            target.close()
            src.close()
        _init()


def integrity_check() -> dict:
    _init()
    conn = _connect()
    try:
        verdict = conn.execute("PRAGMA integrity_check").fetchone()[0]
        return {"ok": verdict == "ok", "result": verdict}
    finally:
        conn.close()


def vacuum() -> None:
    _init()
    conn = _connect()
    try:
        conn.execute("VACUUM")
    finally:
        conn.close()


def prune_expired(audit_days: int = 180, metrics_days: int = 90) -> dict:
    _init()
    now = _now()
    audit_cut = (datetime.now() - timedelta(days=audit_days)).isoformat(timespec="seconds")
    metric_cut = (datetime.now() - timedelta(days=metrics_days)).isoformat(timespec="seconds")
    with cursor() as c:
        removed = {}
        removed["memory_items"] = c.execute(
            "DELETE FROM memory_items WHERE expires_at IS NOT NULL AND expires_at < ? AND pinned=0",
            (now,),
        ).rowcount
        removed["auth_sessions"] = c.execute(
            "DELETE FROM auth_sessions WHERE expires_at < ?", (now,)
        ).rowcount
        removed["pairing_codes"] = c.execute(
            "DELETE FROM pairing_codes WHERE expires_at < ?", (now,)
        ).rowcount
        removed["confirmations"] = c.execute(
            "DELETE FROM confirmations WHERE expires_at < ?", (now,)
        ).rowcount
        removed["audit_events"] = c.execute(
            "DELETE FROM audit_events WHERE ts < ?", (audit_cut,)
        ).rowcount
        removed["model_metrics"] = c.execute(
            "DELETE FROM model_metrics WHERE ts < ?", (metric_cut,)
        ).rowcount
        return removed


# ------------------------------------------------------------------ audit log
def log_audit(action: str, risk: str = "low", status: str = "ok",
              target: str | None = None, detail: Any = None,
              actor: str = "local", channel: str = "api",
              request_id: str | None = None) -> None:
    payload = None
    if detail is not None:
        payload = detail if isinstance(detail, str) else json.dumps(detail, default=str)
    with cursor() as c:
        c.execute(
            "INSERT INTO audit_events(ts,actor,channel,action,risk,status,target,request_id,detail) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (_now(), actor, channel, action, risk, status, target, request_id, payload),
        )


def recent_audit(limit: int = 50, risk: str | None = None,
                 action: str | None = None) -> list[dict]:
    clauses, params = [], []
    if risk:
        clauses.append("risk=?")
        params.append(risk)
    if action:
        clauses.append("action LIKE ?")
        params.append(f"%{action}%")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(max(1, min(limit, 500)))
    with cursor() as c:
        rows = c.execute(
            "SELECT * FROM audit_events" + where + " ORDER BY id DESC LIMIT ?", params
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                item["detail"] = json.loads(item["detail"]) if item["detail"] else None
            except (TypeError, json.JSONDecodeError):
                pass
            result.append(item)
        return result


def audit_summary() -> dict:
    today = date.today().isoformat()
    with cursor() as c:
        rows = c.execute(
            "SELECT risk, status, COUNT(*) n FROM audit_events "
            "WHERE substr(ts,1,10)=? GROUP BY risk, status", (today,)
        ).fetchall()
        recent = c.execute(
            "SELECT action, risk, status, ts FROM audit_events ORDER BY id DESC LIMIT 10"
        ).fetchall()
    by_risk: dict[str, int] = {}
    failures = 0
    for row in rows:
        by_risk[row["risk"]] = by_risk.get(row["risk"], 0) + row["n"]
        if row["status"] not in ("ok", "confirmed"):
            failures += row["n"]
    return {
        "today": today,
        "by_risk": by_risk,
        "failures": failures,
        "recent": [dict(r) for r in recent],
    }


# ------------------------------------------------------------------ metrics
def log_metric(provider: str, model: str, task: str, latency_ms: float,
               ok: bool = True, prompt_tokens: int = 0,
               completion_tokens: int = 0, cost_usd: float = 0.0,
               error: str | None = None, request_id: str | None = None) -> None:
    with cursor() as c:
        c.execute(
            "INSERT INTO model_metrics(ts,provider,model,task,prompt_tokens,"
            "completion_tokens,latency_ms,cost_usd,ok,error,request_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (_now(), provider, model, task, prompt_tokens, completion_tokens,
             round(latency_ms, 1), cost_usd, 1 if ok else 0, error, request_id),
        )


def metrics_summary(hours: int = 24) -> dict:
    cutoff = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
    with cursor() as c:
        rows = c.execute(
            "SELECT provider, model, COUNT(*) calls, SUM(ok) ok_calls, "
            "AVG(latency_ms) avg_ms, SUM(prompt_tokens+completion_tokens) tokens, "
            "SUM(cost_usd) cost FROM model_metrics WHERE ts>=? "
            "GROUP BY provider, model ORDER BY calls DESC", (cutoff,)
        ).fetchall()
        total = c.execute(
            "SELECT COUNT(*) calls, AVG(latency_ms) avg_ms, SUM(cost_usd) cost, "
            "SUM(prompt_tokens+completion_tokens) tokens FROM model_metrics WHERE ts>=?",
            (cutoff,),
        ).fetchone()
    return {
        "window_hours": hours,
        "calls": total["calls"] or 0,
        "avg_latency_ms": round(total["avg_ms"] or 0, 1),
        "tokens": total["tokens"] or 0,
        "cost_usd": round(total["cost"] or 0, 6),
        "by_model": [dict(r) for r in rows],
    }


# ------------------------------------------------------------------ devices / sessions
def add_device(name: str, token_hash: str, scope: str = "remote") -> int:
    with cursor() as c:
        cur = c.execute(
            "INSERT INTO devices(name,token_hash,scope,created_at,last_seen) VALUES(?,?,?,?,?)",
            (name, token_hash, scope, _now(), _now()),
        )
        return int(cur.lastrowid)


def touch_device(device_id: int) -> None:
    with cursor() as c:
        c.execute("UPDATE devices SET last_seen=? WHERE id=?", (_now(), device_id))


def device_by_token(token_hash: str) -> dict | None:
    with cursor() as c:
        row = c.execute(
            "SELECT * FROM devices WHERE token_hash=? AND revoked=0", (token_hash,)
        ).fetchone()
        return dict(row) if row else None


def list_devices() -> list[dict]:
    with cursor() as c:
        rows = c.execute(
            "SELECT id,name,scope,created_at,last_seen,revoked FROM devices ORDER BY id"
        ).fetchall()
        return [dict(r) for r in rows]


def revoke_device(device_id: int) -> None:
    with cursor() as c:
        c.execute("UPDATE devices SET revoked=1 WHERE id=?", (device_id,))
        c.execute("DELETE FROM auth_sessions WHERE device_id=?", (device_id,))


def create_session(token_hash: str, device_id: int | None, ttl_hours: int,
                   ip: str | None = None, user_agent: str | None = None,
                   scopes: str = "") -> None:
    now = datetime.now()
    with cursor() as c:
        c.execute(
            "INSERT INTO auth_sessions(token_hash,device_id,created_at,expires_at,last_seen,ip,user_agent,scopes) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (token_hash, device_id, now.isoformat(timespec="seconds"),
             (now + timedelta(hours=ttl_hours)).isoformat(timespec="seconds"),
             now.isoformat(timespec="seconds"), ip, user_agent, scopes),
        )


def get_session(token_hash: str) -> dict | None:
    now = _now()
    with cursor() as c:
        row = c.execute(
            "SELECT s.*, d.name AS device_name, d.revoked FROM auth_sessions s "
            "LEFT JOIN devices d ON d.id=s.device_id "
            "WHERE s.token_hash=? AND s.expires_at>? AND COALESCE(d.revoked,0)=0",
            (token_hash, now),
        ).fetchone()
        if not row:
            return None
        c.execute("UPDATE auth_sessions SET last_seen=? WHERE token_hash=?", (now, token_hash))
        return dict(row)


def delete_session(token_hash: str) -> None:
    with cursor() as c:
        c.execute("DELETE FROM auth_sessions WHERE token_hash=?", (token_hash,))


def create_pairing(code_hash: str, device_name: str | None, ttl_seconds: int) -> None:
    now = datetime.now()
    with cursor() as c:
        c.execute(
            "INSERT OR REPLACE INTO pairing_codes(code_hash,device_name,created_at,expires_at) "
            "VALUES(?,?,?,?)",
            (code_hash, device_name, now.isoformat(timespec="seconds"),
             (now + timedelta(seconds=ttl_seconds)).isoformat(timespec="seconds")),
        )


def pairing_by_hash(code_hash: str) -> dict | None:
    with cursor() as c:
        row = c.execute(
            "SELECT * FROM pairing_codes WHERE code_hash=? AND expires_at>?",
            (code_hash, _now()),
        ).fetchone()
        return dict(row) if row else None


def approve_pairing(code_hash: str) -> None:
    with cursor() as c:
        c.execute("UPDATE pairing_codes SET approved=1 WHERE code_hash=?", (code_hash,))


def consume_pairing(code_hash: str) -> None:
    with cursor() as c:
        c.execute("UPDATE pairing_codes SET used=1 WHERE code_hash=?", (code_hash,))


# ------------------------------------------------------------------ confirmations
def save_confirmation(action: str, params_hash: str, code_hash: str,
                      ttl_seconds: int, channel: str = "local") -> int:
    now = datetime.now()
    with cursor() as c:
        cur = c.execute(
            "INSERT INTO confirmations(action,params_hash,code_hash,channel,created_at,expires_at) "
            "VALUES(?,?,?,?,?,?)",
            (action, params_hash, code_hash, channel,
             now.isoformat(timespec="seconds"),
             (now + timedelta(seconds=ttl_seconds)).isoformat(timespec="seconds")),
        )
        return int(cur.lastrowid)


def consume_confirmation(action: str, params_hash: str, code_hash: str,
                         channel: str = "local") -> bool:
    now = _now()
    with cursor() as c:
        row = c.execute(
            "SELECT id FROM confirmations WHERE action=? AND params_hash=? AND code_hash=? "
            "AND channel=? AND used=0 AND expires_at>? ORDER BY id DESC LIMIT 1",
            (action, params_hash, code_hash, channel, now),
        ).fetchone()
        if not row:
            return False
        c.execute(
            "UPDATE confirmations SET used=1, used_at=? WHERE id=?", (now, row["id"])
        )
        return True


# ------------------------------------------------------------------ knowledge helpers
def knowledge_doc_by_hash(file_hash: str) -> dict | None:
    with cursor() as c:
        row = c.execute(
            "SELECT * FROM knowledge_docs WHERE hash=?", (file_hash,)
        ).fetchone()
        return dict(row) if row else None


def add_knowledge_doc(title: str, path: str, mime: str, size: int,
                      file_hash: str, chunks: list[str],
                      embeddings: list[bytes | None] | None = None) -> int:
    now = _now()
    embeddings = embeddings or [None] * len(chunks)
    with cursor() as c:
        cur = c.execute(
            "INSERT INTO knowledge_docs(title,path,mime,size,hash,chunks,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (title, path, mime, size, file_hash, len(chunks), now),
        )
        doc_id = int(cur.lastrowid)
        for ordinal, text in enumerate(chunks):
            chunk_hash = hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()
            c.execute(
                "INSERT INTO knowledge_chunks(doc_id,ordinal,text,hash,embedding,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (doc_id, ordinal, text, chunk_hash, embeddings[ordinal], now),
            )
        return doc_id


def delete_knowledge_doc(doc_id: int) -> None:
    with cursor() as c:
        c.execute("DELETE FROM knowledge_docs WHERE id=?", (doc_id,))


def list_knowledge() -> list[dict]:
    with cursor() as c:
        rows = c.execute(
            "SELECT id,title,path,mime,size,chunks,created_at FROM knowledge_docs ORDER BY id DESC"
        ).fetchall()
        return [dict(r) for r in rows]


# ------------------------------------------------- owner gateway / trusted devices
def trusted_devices(include_inactive: bool = False) -> list[dict]:
    query = "SELECT key,label,kind,trusted_at,active,notes FROM trusted_devices"
    if not include_inactive:
        query += " WHERE active=1"
    query += " ORDER BY active DESC, key"
    with cursor() as c:
        return [dict(r) for r in c.execute(query).fetchall()]


def trust_device(key: str, label: str, kind: str = "phone", notes: str = "") -> None:
    with cursor() as c:
        c.execute(
            "INSERT INTO trusted_devices(key,label,kind,trusted_at,active,notes) "
            "VALUES(?,?,?,?,1,?) ON CONFLICT(key) DO UPDATE SET "
            "label=excluded.label, kind=excluded.kind, active=1, notes=excluded.notes",
            (key, label, kind, _now(), notes),
        )


def untrust_device(key: str) -> None:
    with cursor() as c:
        c.execute("UPDATE trusted_devices SET active=0 WHERE key=?", (key,))


def log_gateway_attempt(action: str, source: str, device: str | None, risk: str,
                        verdict: str, reason: str = "", score: float | None = None,
                        ip: str | None = None) -> None:
    with cursor() as c:
        c.execute(
            "INSERT INTO gateway_attempts(action,source,device,risk,verdict,reason,score,ip,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (action[:120], source[:20], (device or "")[:80], risk, verdict,
             reason[:120], score, ip, _now()),
        )


def gateway_attempts(limit: int = 50) -> list[dict]:
    with cursor() as c:
        rows = c.execute(
            "SELECT id,action,source,device,risk,verdict,reason,score,ip,created_at "
            "FROM gateway_attempts ORDER BY id DESC LIMIT ?", (max(1, min(limit, 200)),)
        ).fetchall()
        return [dict(r) for r in rows]


def gateway_failures(since: str | None = None, device: str | None = None) -> int:
    query = "SELECT COUNT(*) AS n FROM gateway_attempts WHERE verdict='denied'"
    args: list = []
    if since:
        query += " AND created_at>?"
        args.append(since)
    if device:
        query += " AND device=?"
        args.append(device)
    with cursor() as c:
        return int(c.execute(query, args).fetchone()["n"])


def add_gateway_nonce(nonce: str, device: str | None, kind: str = "request",
                      prompt: str | None = None, ttl_seconds: int = 300) -> None:
    now = datetime.now()
    with cursor() as c:
        c.execute(
            "INSERT OR REPLACE INTO gateway_nonces(nonce,device,kind,prompt,created_at,expires_at,used) "
            "VALUES(?,?,?,?,?,?,0)",
            (nonce, (device or "")[:80], kind, prompt,
             now.isoformat(timespec="seconds"),
             (now + timedelta(seconds=ttl_seconds)).isoformat(timespec="seconds")),
        )


def get_gateway_nonce(nonce: str) -> dict | None:
    with cursor() as c:
        row = c.execute(
            "SELECT * FROM gateway_nonces WHERE nonce=? AND used=0 AND expires_at>?",
            (nonce, _now()),
        ).fetchone()
        return dict(row) if row else None


def consume_gateway_nonce(nonce: str) -> None:
    with cursor() as c:
        c.execute("UPDATE gateway_nonces SET used=1 WHERE nonce=?", (nonce,))


def pending_challenge(device: str) -> dict | None:
    with cursor() as c:
        row = c.execute(
            "SELECT * FROM gateway_nonces WHERE device=? AND kind='challenge' AND used=0 "
            "AND expires_at>? ORDER BY created_at DESC LIMIT 1",
            (device, _now()),
        ).fetchone()
        return dict(row) if row else None


def prune_gateway_nonces() -> None:
    with cursor() as c:
        c.execute("DELETE FROM gateway_nonces WHERE expires_at<?", (_now(),))


def seed_trusted_device(key: str, label: str, kind: str = "phone") -> None:
    """Insert a default trust entry without re-enabling one the owner removed."""
    with cursor() as c:
        c.execute(
            "INSERT OR IGNORE INTO trusted_devices(key,label,kind,trusted_at,active) "
            "VALUES(?,?,?,?,1)",
            (key, label, kind, _now()),
        )
