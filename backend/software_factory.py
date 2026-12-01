"""Autonomous software factory: one goal in, a runnable full-stack app out.

The factory generates a complete project from deterministic, offline-safe
templates (FastAPI + SQLite + a vanilla-JS frontend), tailors the entity and
fields to the goal (optionally with the local LLM), then proves the result:
it starts the app, checks HTTP, runs the generated test suite, scans for
common security mistakes, measures health latency and writes deployment
files. Generated projects live only under `SOFTWARE_DIR`; deployment is
prepared, never executed automatically.

Honest limits, also written into every build report:
- the generated frontend is dependency-free JavaScript, not React;
- deployment artifacts are produced but nothing is pushed or run remotely;
- browser-driven end-to-end testing is not performed; the HTTP + HTML
  smoke checks and the API test suite are the verification.
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

import config as cfg
from backend import db
from backend.agents import extract_json
from backend.brain import brain
from backend.skills import security

log = logging.getLogger(__name__)

Chat = Callable[..., str]

FIELD_TYPES = ("text", "longtext", "int", "float", "bool", "date")
_RESERVED = {"id", "created_at", "owner_id", "email", "password", "password_hash"}
_STAGE_ORDER = ["spec", "architecture", "codegen", "dependencies", "run",
                "tests", "security", "performance", "docs", "deploy"]


def _field(name: str, kind: str = "text", required: bool = True) -> dict:
    return {"name": name, "label": name.replace("_", " ").title(),
            "type": kind, "required": required}


_PRESETS: list[tuple[tuple[str, ...], dict]] = [
    (("expense", "budget", "spend", "cost", "finance", "invoice"), {
        "label": "Expense Manager",
        "entity": "expense",
        "fields": [
            _field("title"), _field("amount", "float"), _field("category"),
            _field("spent_on", "date"), _field("notes", "longtext", False),
        ],
    }),
    (("task", "todo", "to-do", "checklist", "sprint"), {
        "label": "Task Tracker",
        "entity": "task",
        "fields": [
            _field("title"), _field("due_on", "date", False),
            _field("status"), _field("priority", "int", False),
            _field("notes", "longtext", False),
        ],
    }),
    (("contact", "crm", "customer", "client", "lead"), {
        "label": "Contact Book",
        "entity": "contact",
        "fields": [
            _field("name"), _field("email"), _field("phone", required=False),
            _field("company", required=False), _field("notes", "longtext", False),
        ],
    }),
    (("inventory", "stock", "product", "warehouse", "shop"), {
        "label": "Inventory Manager",
        "entity": "product",
        "fields": [
            _field("name"), _field("quantity", "int"), _field("price", "float"),
            _field("sku", required=False), _field("notes", "longtext", False),
        ],
    }),
    (("note", "journal", "diary", "memo", "blog"), {
        "label": "Notes",
        "entity": "note",
        "fields": [
            _field("title"), _field("body", "longtext"),
            _field("created_on", "date", False),
        ],
    }),
    (("booking", "appointment", "reservation", "schedule"), {
        "label": "Booking Manager",
        "entity": "booking",
        "fields": [
            _field("customer"), _field("service"), _field("booking_date", "date"),
            _field("price", "float", False), _field("notes", "longtext", False),
        ],
    }),
]

_DEFAULT_PRESET = {
    "label": "Records Manager",
    "entity": "item",
    "fields": [
        _field("title"), _field("description", "longtext", False),
        _field("status", required=False), _field("amount", "float", False),
        _field("notes", "longtext", False),
    ],
}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _ident(value: Any, fallback: str = "") -> str:
    clean = re.sub(r"[^a-z0-9_]", "_", str(value or "").strip().lower())
    clean = re.sub(r"_+", "_", clean).strip("_")
    if not clean or not clean[0].isalpha():
        return fallback
    return clean[:24]


def _plural(entity: str) -> str:
    if entity.endswith("s"):
        return entity
    if entity.endswith("y") and entity[-2:-1] not in "aeiou":
        return entity[:-1] + "ies"
    return entity + "s"


# ------------------------------------------------------------------ spec
def _preset_for(goal: str) -> dict:
    text = (goal or "").lower()
    best: Optional[dict] = None
    best_hits = 0
    for words, preset in _PRESETS:
        hits = sum(1 for word in words if word in text)
        if hits > best_hits:
            best, best_hits = preset, hits
    return best or _DEFAULT_PRESET


def _clean_app_name(raw: Any, preset: dict, goal: str) -> str:
    name = re.sub(r"[^A-Za-z0-9 .,:\-]", "", str(raw or "")).strip()
    name = re.sub(r"\s+", " ", name)[:60].strip(" .-")
    return name or preset["label"]


def _fallback_spec(goal: str) -> dict:
    preset = _preset_for(goal)
    entity = preset["entity"]
    return {
        "app_name": preset["label"],
        "summary": (goal or "").strip()[:400],
        "entity": entity,
        "plural": _plural(entity),
        "fields": [dict(field) for field in preset["fields"]],
        "features": ["authentication", "dashboard", "crud", "rest-api", "sqlite"],
        "pages": ["sign-in", "dashboard"],
        "stack": {"backend": "fastapi", "database": "sqlite",
                  "frontend": "vanilla-js", "tests": "unittest"},
        "source": "preset",
    }


def _spec_prompt(goal: str) -> str:
    return (
        "You are the product architect of JARVIS's software factory. Turn the "
        "goal into a minimal data-driven web app. Reply with JSON only:\n"
        '{"app_name":"...","summary":"...","entity":"expense","plural":"expenses",'
        '"fields":[{"name":"title","type":"text","required":true}],'
        '"features":["authentication","dashboard"]}\n'
        "Rules: entity is a single lowercase noun; 2 to 8 fields; field types "
        "are text, longtext, int, float, bool or date; no id/email/password "
        "fields (authentication is always generated).\n\nGoal:\n" + goal[:1500]
    )


def _clean_spec(raw: Any, goal: str) -> dict:
    base = _fallback_spec(goal)
    if not isinstance(raw, dict):
        return base
    entity = _ident(raw.get("entity"), base["entity"])
    plural = _ident(raw.get("plural"), _plural(entity))
    if entity in _RESERVED or plural in {"users", "user"}:
        return base
    fields: list[dict] = []
    for item in raw.get("fields") or []:
        if not isinstance(item, dict) or len(fields) >= 8:
            continue
        name = _ident(item.get("name"))
        if not name or name in _RESERVED or name == entity:
            continue
        if any(field["name"] == name for field in fields):
            continue
        kind = str(item.get("type") or "text").lower()
        if kind not in FIELD_TYPES:
            kind = "text"
        fields.append({
            "name": name,
            "label": re.sub(r"[^A-Za-z0-9 ]", "", str(item.get("label") or ""))[:40]
            or name.replace("_", " ").title(),
            "type": kind,
            "required": bool(item.get("required", True)),
        })
    if len(fields) < 2:
        return base
    features = [str(f)[:40] for f in (raw.get("features") or []) if isinstance(f, str)][:8]
    preset = _preset_for(goal)
    return {
        "app_name": _clean_app_name(raw.get("app_name"), preset, goal),
        "summary": str(raw.get("summary") or base["summary"])[:400],
        "entity": entity,
        "plural": plural,
        "fields": fields,
        "features": features or base["features"],
        "pages": base["pages"],
        "stack": base["stack"],
        "source": "model",
    }


def _architecture(spec: dict) -> dict:
    entity, plural = spec["entity"], spec["plural"]
    files = [
        {"path": "main.py", "purpose": "Uvicorn entrypoint"},
        {"path": "app.py", "purpose": "FastAPI app, health check, static mount"},
        {"path": "routes.py", "purpose": "Auth and CRUD REST endpoints"},
        {"path": "models.py", "purpose": "Pydantic request models"},
        {"path": "database.py", "purpose": "SQLite helpers and migrations"},
        {"path": "auth.py", "purpose": "PBKDF2 hashing and signed tokens"},
        {"path": f"migrations/001_init.sql", "purpose": "Initial schema"},
        {"path": "static/index.html", "purpose": "Single-page frontend"},
        {"path": "static/app.js", "purpose": "Frontend logic"},
        {"path": "static/styles.css", "purpose": "Styling"},
        {"path": "tests/test_app.py", "purpose": "API test suite"},
        {"path": "requirements.txt", "purpose": "Runtime dependencies"},
        {"path": "Dockerfile", "purpose": "Deployment image"},
        {"path": ".env.example", "purpose": "Environment template"},
        {"path": "README.md", "purpose": "Project documentation"},
    ]
    endpoints = [
        "GET /healthz",
        "POST /api/auth/register",
        "POST /api/auth/login",
        "GET /api/me",
        f"GET /api/{plural}",
        f"POST /api/{plural}",
        f"GET /api/{plural}/{{id}}",
        f"PUT /api/{plural}/{{id}}",
        f"DELETE /api/{plural}/{{id}}",
        "GET /api/summary",
    ]
    ddl = _ddl(spec)
    return {"files": files, "endpoints": endpoints, "schema": ddl,
            "entity": entity, "tables": ["users", plural]}


def _column_ddl(field: dict) -> str:
    kind = field["type"]
    sql_type = {"text": "TEXT", "longtext": "TEXT", "int": "INTEGER",
                "float": "REAL", "bool": "INTEGER", "date": "TEXT"}[kind]
    if not field["required"]:
        return f"  {field['name']} {sql_type} NULL"
    if kind in ("int", "float", "bool"):
        return f"  {field['name']} {sql_type} NOT NULL DEFAULT 0"
    return f"  {field['name']} {sql_type} NOT NULL"


def _ddl(spec: dict) -> str:
    columns = ",\n".join(_column_ddl(field) for field in spec["fields"])
    return (
        "CREATE TABLE IF NOT EXISTS users (\n"
        "  id INTEGER PRIMARY KEY AUTOINCREMENT,\n"
        "  email TEXT NOT NULL UNIQUE,\n"
        "  password_hash TEXT NOT NULL,\n"
        "  created_at TEXT NOT NULL\n"
        ");\n"
        f"CREATE TABLE IF NOT EXISTS {spec['plural']} (\n"
        "  id INTEGER PRIMARY KEY AUTOINCREMENT,\n"
        f"{columns},\n"
        "  owner_id INTEGER NOT NULL,\n"
        "  created_at TEXT NOT NULL,\n"
        "  FOREIGN KEY(owner_id) REFERENCES users(id)\n"
        ");\n"
    )


# ------------------------------------------------------------------ storage
def _row(row: Any) -> dict:
    item = dict(row)
    for key in ("spec", "stages", "tests", "report"):
        try:
            item[key] = json.loads(item[key]) if item.get(key) else None
        except (json.JSONDecodeError, TypeError):
            item[key] = None
    return item


def build(build_id: int) -> dict | None:
    with db.cursor() as c:
        row = c.execute("SELECT * FROM software_builds WHERE id=?", (build_id,)).fetchone()
        return _row(row) if row else None


def builds(limit: int = 20) -> list[dict]:
    with db.cursor() as c:
        rows = c.execute("SELECT * FROM software_builds ORDER BY id DESC LIMIT ?",
                         (max(1, limit),)).fetchall()
        return [_row(row) for row in rows]


def _add_build(goal: str, slug: str, path: Path, spec: dict) -> int:
    with db.cursor() as c:
        cur = c.execute(
            "INSERT INTO software_builds(goal,slug,path,status,stage,progress,"
            "spec,stages,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (goal, slug, str(path), "queued", "", 0, json.dumps(spec), "[]",
             _now(), _now()),
        )
        return int(cur.lastrowid)


def _update(build_id: int, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = _now()
    keys = ", ".join(f"{key}=?" for key in fields)
    with db.cursor() as c:
        c.execute(f"UPDATE software_builds SET {keys} WHERE id=?",
                  (*fields.values(), build_id))


def _stage(build_id: int, name: str, status: str, detail: str = "",
           progress: Optional[int] = None) -> None:
    current = build(build_id) or {}
    stages = current.get("stages") or []
    entry = {"name": name, "status": status, "detail": detail[:400], "ts": _now()}
    replaced = False
    for index, existing in enumerate(stages):
        if existing.get("name") == name:
            stages[index] = entry
            replaced = True
            break
    if not replaced:
        stages.append(entry)
    fields: dict[str, Any] = {"stages": json.dumps(stages), "stage": name}
    if progress is not None:
        fields["progress"] = max(0, min(int(progress), 100))
    _update(build_id, **fields)


def _cancelled(build_id: int) -> bool:
    with db.cursor() as c:
        row = c.execute("SELECT cancel_requested FROM software_builds WHERE id=?",
                        (build_id,)).fetchone()
        return bool(row and row["cancel_requested"])


def request_cancel(build_id: int) -> bool:
    item = build(build_id)
    if item is None or item["status"] in {"done", "failed", "cancelled"}:
        return False
    with db.cursor() as c:
        c.execute("UPDATE software_builds SET cancel_requested=1, updated_at=? WHERE id=?",
                  (_now(), build_id))
    security.audit("software_cancel", "medium", target=str(build_id), channel="ui")
    return True


# ------------------------------------------------------------------ codegen
def _py_model_lines(fields: list[dict]) -> str:
    lines: list[str] = []
    date_pattern = 'pattern=r"^\\d{4}-\\d{2}-\\d{2}$"'
    for field in fields:
        name = field["name"]
        required = field["required"]
        kind = field["type"]
        if kind == "text":
            if required:
                lines.append(f'    {name}: str = Field(min_length=1, max_length=300)')
            else:
                lines.append(f'    {name}: Optional[str] = Field(default=None, max_length=300)')
        elif kind == "longtext":
            if required:
                lines.append(f'    {name}: str = Field(min_length=1, max_length=5000)')
            else:
                lines.append(f'    {name}: Optional[str] = Field(default=None, max_length=5000)')
        elif kind == "date":
            if required:
                lines.append(f'    {name}: str = Field({date_pattern})')
            else:
                lines.append(f'    {name}: Optional[str] = Field(default=None, {date_pattern})')
        elif kind == "int":
            lines.append(f'    {name}: int' if required else f'    {name}: Optional[int] = None')
        elif kind == "float":
            lines.append(f'    {name}: float' if required else f'    {name}: Optional[float] = None')
        else:  # bool
            lines.append(f'    {name}: bool' if required else f'    {name}: Optional[bool] = None')
    return "\n".join(lines)


def _form_html(fields: list[dict]) -> str:
    parts: list[str] = []
    for field in fields:
        label = html.escape(field["label"])
        name = field["name"]
        required = " required" if field["required"] else ""
        if field["type"] == "longtext":
            control = f'<textarea data-field="{name}" rows="3"{required}></textarea>'
        elif field["type"] == "bool":
            control = f'<input type="checkbox" data-field="{name}">'
            parts.append(f'<label class="check">{control} {label}</label>')
            continue
        elif field["type"] in ("int", "float"):
            step = "1" if field["type"] == "int" else "0.01"
            control = f'<input type="number" step="{step}" data-field="{name}"{required}>'
        elif field["type"] == "date":
            control = f'<input type="date" data-field="{name}"{required}>'
        else:
            control = f'<input type="text" data-field="{name}"{required}>'
        parts.append(f'<label>{label}{control}</label>')
    return "\n        ".join(parts)


def _table_head(fields: list[dict]) -> str:
    return "".join(f"<th>{html.escape(field['label'])}</th>" for field in fields)


def _fields_js(fields: list[dict]) -> str:
    return json.dumps([{"name": f["name"], "label": f["label"], "type": f["type"]}
                       for f in fields])


def _first_text_field(fields: list[dict]) -> str:
    for field in fields:
        if field["type"] in ("text", "longtext"):
            return field["name"]
    return fields[0]["name"]


def _update_value(fields: list[dict]) -> Any:
    name = _first_text_field(fields)
    field = next(f for f in fields if f["name"] == name)
    return {"text": "Updated record", "longtext": "Updated record",
            "int": 99, "float": 99.5, "bool": False,
            "date": "2024-02-20"}[field["type"]]


def _sample_value(field: dict) -> Any:
    name = field["name"]
    if field["type"] in ("int",):
        return 3
    if field["type"] == "float":
        return 12.5
    if field["type"] == "bool":
        return True
    if field["type"] == "date":
        return "2024-01-15"
    presets = {"title": "Sample record", "name": "Sample name",
               "category": "General", "status": "open", "email": "sample@example.com",
               "phone": "+1 555 0100", "company": "Example Co", "sku": "SKU-001",
               "body": "Generated by the JARVIS software factory.",
               "notes": "Generated by the JARVIS software factory.",
               "description": "Generated by the JARVIS software factory.",
               "customer": "Sample customer", "service": "Consultation",
               "booking_date": "2024-01-15", "due_on": "2024-01-15",
               "spent_on": "2024-01-15", "created_on": "2024-01-15",
               "priority": 2, "quantity": 5, "price": 9.99, "amount": 12.5}
    return presets.get(name, f"Sample {field['label'].lower()}")


def _numeric_fields(spec: dict) -> list[dict]:
    return [field for field in spec["fields"] if field["type"] in ("int", "float")]


def _fill(template: str, tokens: dict[str, str]) -> str:
    text = template
    for key, value in tokens.items():
        text = text.replace(f"@@{key}@@", value)
    return text


_MIGRATION = """-- Initial schema for @@APP_TITLE@@ (generated by JARVIS software factory)
@@DDL@@
"""

_DATABASE_PY = '''"""SQLite helpers and migrations for @@APP_TITLE@@."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("APP_DB", str(BASE_DIR / "data" / "app.db")))
MIGRATIONS_DIR = BASE_DIR / "migrations"


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init() -> None:
    with connect() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        for script in sorted(MIGRATIONS_DIR.glob("*.sql")):
            conn.executescript(script.read_text(encoding="utf-8"))
        conn.commit()


def query(sql: str, params: tuple = ()) -> list[dict]:
    with connect() as conn:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def one(sql: str, params: tuple = ()) -> dict | None:
    with connect() as conn:
        row = conn.execute(sql, params).fetchone()
        return dict(row) if row else None


def execute(sql: str, params: tuple = ()) -> int:
    with connect() as conn:
        cur = conn.execute(sql, params)
        conn.commit()
        return int(cur.lastrowid)
'''

_AUTH_PY = '''"""Password hashing and signed tokens using only the standard library."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
_SECRET_FILE = BASE_DIR / "data" / "secret.key"
_ITERATIONS = 120_000
_TTL_SECONDS = 60 * 60 * 12


def _secret() -> bytes:
    value = os.getenv("APP_SECRET", "").strip()
    if value:
        return value.encode("utf-8")
    if _SECRET_FILE.exists():
        return _SECRET_FILE.read_bytes().strip()
    _SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    generated = base64.urlsafe_b64encode(os.urandom(32))
    _SECRET_FILE.write_bytes(generated)
    return generated


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ITERATIONS)
    return salt.hex() + "$" + digest.hex()


def check_password(password: str, stored: str) -> bool:
    try:
        salt_hex, digest_hex = stored.split("$", 1)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                     bytes.fromhex(salt_hex), _ITERATIONS)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def make_token(user_id: int) -> str:
    payload = _b64(json.dumps({"uid": user_id, "exp": int(time.time()) + _TTL_SECONDS}).encode())
    signature = _b64(hmac.new(_secret(), payload.encode(), hashlib.sha256).digest())
    return payload + "." + signature


def verify_token(token: str) -> int | None:
    if not token or "." not in token:
        return None
    payload, signature = token.split(".", 1)
    expected = _b64(hmac.new(_secret(), payload.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        data = json.loads(_unb64(payload))
    except (ValueError, json.JSONDecodeError):
        return None
    if int(data.get("exp", 0)) < int(time.time()):
        return None
    return int(data["uid"]) if data.get("uid") else None
'''

_MODELS_PY = '''"""Request models for @@APP_TITLE@@."""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=8, max_length=200)


class @@MODEL@@(BaseModel):
@@MODEL_FIELDS@@
'''

_ROUTES_PY = '''"""REST endpoints for @@APP_TITLE@@."""
from __future__ import annotations

import sqlite3
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

import auth
import database
from models import Credentials, @@MODEL@@

router = APIRouter()
TABLE = "@@TABLE@@"
COLUMNS = @@COLUMNS_JSON@@
NUMERIC_COLUMNS = @@NUMERIC_JSON@@
FIRST_TEXT = "@@FIRST_TEXT@@"


def current_user(authorization: str = Header(default="")) -> int:
    token = authorization[7:] if authorization.lower().startswith("bearer ") else ""
    user_id = auth.verify_token(token)
    if not user_id:
        raise HTTPException(status_code=401, detail="Sign in first.")
    return user_id


def _clean(payload: BaseModel) -> dict:
    return {key: value for key, value in payload.model_dump().items()
            if value is not None}


def _get_row(item_id: int, user_id: int) -> dict:
    row = database.one(
        "SELECT * FROM " + TABLE + " WHERE id=? AND owner_id=?", (item_id, user_id))
    if row is None:
        raise HTTPException(status_code=404, detail="Record not found.")
    return row


@router.post("/api/auth/register")
def register(payload: Credentials):
    email = payload.email.strip().lower()
    if "@" not in email or email.startswith("@") or email.endswith("@"):
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    try:
        user_id = database.execute(
            "INSERT INTO users (email, password_hash, created_at) VALUES (?,?,?)",
            (email, auth.hash_password(payload.password), datetime.utcnow().isoformat()),
        )
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=400, detail="That email is already registered.")
    return {"token": auth.make_token(user_id), "email": email}


@router.post("/api/auth/login")
def login(payload: Credentials):
    email = payload.email.strip().lower()
    row = database.one("SELECT * FROM users WHERE email=?", (email,))
    if row is None or not auth.check_password(payload.password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="Wrong email or password.")
    return {"token": auth.make_token(int(row["id"])), "email": email}


@router.get("/api/me")
def me(user_id: int = Depends(current_user)):
    row = database.one("SELECT id, email, created_at FROM users WHERE id=?", (user_id,))
    if row is None:
        raise HTTPException(status_code=401, detail="Account not found.")
    return row


@router.get("/api/@@PLURAL@@")
def list_items(user_id: int = Depends(current_user)):
    return database.query(
        "SELECT * FROM @@TABLE@@ WHERE owner_id=? ORDER BY id DESC", (user_id,))


@router.post("/api/@@PLURAL@@")
def create_item(payload: @@MODEL@@, user_id: int = Depends(current_user)):
    data = _clean(payload)
    columns = [column for column in COLUMNS if column in data]
    values = [data[column] for column in columns]
    placeholders = ",".join("?" for _ in range(len(columns) + 2))
    sql = ("INSERT INTO @@TABLE@@ (" + ",".join(columns + ["owner_id", "created_at"])
           + ") VALUES (" + placeholders + ")")
    item_id = database.execute(
        sql, tuple(values) + (user_id, datetime.utcnow().isoformat()))
    return _get_row(item_id, user_id)


@router.get("/api/@@PLURAL@@/{item_id}")
def get_item(item_id: int, user_id: int = Depends(current_user)):
    return _get_row(item_id, user_id)


@router.put("/api/@@PLURAL@@/{item_id}")
def update_item(item_id: int, payload: @@MODEL@@,
                user_id: int = Depends(current_user)):
    _get_row(item_id, user_id)
    data = _clean(payload)
    if not data:
        raise HTTPException(status_code=400, detail="Nothing to update.")
    assignments = ",".join(column + "=?" for column in data)
    database.execute(
        "UPDATE @@TABLE@@ SET " + assignments + " WHERE id=? AND owner_id=?",
        tuple(data.values()) + (item_id, user_id))
    return _get_row(item_id, user_id)


@router.delete("/api/@@PLURAL@@/{item_id}")
def delete_item(item_id: int, user_id: int = Depends(current_user)):
    _get_row(item_id, user_id)
    database.execute("DELETE FROM @@TABLE@@ WHERE id=? AND owner_id=?",
                     (item_id, user_id))
    return {"ok": True, "id": item_id}


@router.get("/api/summary")
def summary(user_id: int = Depends(current_user)):
    rows = database.query(
        "SELECT * FROM @@TABLE@@ WHERE owner_id=?", (user_id,))
    totals = {}
    for column in NUMERIC_COLUMNS:
        total = 0.0
        for row in rows:
            if row.get(column) is not None:
                total += float(row[column])
        totals[column] = round(total, 2)
    return {"count": len(rows), "totals": totals}
'''

_APP_PY = '''"""FastAPI application for @@APP_TITLE@@."""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

import database
import routes

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="@@APP_TITLE@@", version="1.0.0")
database.init()
app.include_router(routes.router)


@app.get("/healthz")
def healthz():
    return {"status": "ok", "app": "@@APP_TITLE@@", "database": "sqlite"}


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/assets", StaticFiles(directory=STATIC_DIR), name="assets")
'''

_MAIN_PY = '''"""Run @@APP_TITLE@@: python main.py (or python -m uvicorn app:app)."""
from __future__ import annotations

import os

import uvicorn

from app import app  # noqa: F401  (re-exported for tests)

if __name__ == "__main__":
    uvicorn.run("app:app", host="127.0.0.1", port=int(os.getenv("PORT", "8000")))
'''

_INDEX_HTML = '''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>@@HTML_TITLE@@</title>
  <link rel="stylesheet" href="/assets/styles.css">
</head>
<body>
  <header>
    <h1>@@HTML_TITLE@@</h1>
    <div class="who"><span id="who"></span>
      <button id="logout" class="ghost" hidden>Sign out</button></div>
  </header>
  <main>
    <section id="auth" class="card">
      <h2>Sign in</h2>
      <p class="sub">@@SUMMARY@@</p>
      <input id="email" type="email" placeholder="you@example.com" autocomplete="username">
      <input id="password" type="password" placeholder="Password (8+ characters)" autocomplete="current-password">
      <div class="row">
        <button id="login">Sign in</button>
        <button id="register" class="ghost">Create account</button>
      </div>
      <p id="auth-msg" class="msg"></p>
    </section>

    <section id="app" hidden>
      <div class="cards">
        <div class="card stat"><span>Records</span><strong id="stat-count">0</strong></div>
        <div class="card stat"><span>@@AGG_LABEL@@</span><strong id="stat-total">&mdash;</strong></div>
      </div>

      <section class="card">
        <h2>Add @@ENTITY_LABEL@@</h2>
        <form id="create-form">
        @@FORM_FIELDS@@
          <button type="submit">Save</button>
        </form>
        <p id="form-msg" class="msg"></p>
      </section>

      <section class="card">
        <h2>Your @@PLURAL_LABEL@@</h2>
        <div class="table-wrap">
          <table>
            <thead><tr>@@TABLE_HEAD@@<th></th></tr></thead>
            <tbody id="rows"></tbody>
          </table>
        </div>
        <p id="empty" class="msg">Nothing here yet.</p>
      </section>
    </section>
  </main>
  <script src="/assets/app.js"></script>
</body>
</html>
'''

_APP_JS = '''const FIELDS = @@FIELDS_JS@@;
const API = "/api/@@PLURAL@@";
let token = localStorage.getItem("factory_token") || "";

const $ = (id) => document.getElementById(id);

function message(id, text) {
  const node = $(id);
  node.textContent = text || "";
  node.hidden = !text;
}

function signOut() {
  token = "";
  localStorage.removeItem("factory_token");
  $("app").hidden = true;
  $("auth").hidden = false;
  $("logout").hidden = true;
  $("who").textContent = "";
}

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json" };
  if (token) headers.Authorization = "Bearer " + token;
  const res = await fetch(path, Object.assign({}, options, { headers }));
  const data = await res.json().catch(() => ({}));
  if (res.status === 401) { signOut(); throw new Error("Please sign in again."); }
  if (!res.ok) throw new Error(data.detail || "Request failed");
  return data;
}

function readForm() {
  const payload = {};
  for (const field of FIELDS) {
    const input = document.querySelector('[data-field="' + field.name + '"]');
    if (!input) continue;
    if (field.type === "bool") { payload[field.name] = input.checked; continue; }
    if (input.value === "") continue;
    if (field.type === "int") payload[field.name] = parseInt(input.value, 10);
    else if (field.type === "float") payload[field.name] = parseFloat(input.value);
    else payload[field.name] = input.value;
  }
  return payload;
}

function render(items) {
  const body = $("rows");
  body.innerHTML = "";
  for (const item of items) {
    const tr = document.createElement("tr");
    for (const field of FIELDS) {
      const td = document.createElement("td");
      const value = item[field.name];
      td.textContent = field.type === "bool" ? (value ? "Yes" : "No")
        : (value === null || value === undefined ? "" : String(value));
      tr.appendChild(td);
    }
    const actions = document.createElement("td");
    const del = document.createElement("button");
    del.textContent = "Delete";
    del.className = "danger";
    del.addEventListener("click", () => remove(item.id));
    actions.appendChild(del);
    tr.appendChild(actions);
    body.appendChild(tr);
  }
  $("empty").hidden = items.length > 0;
}

async function refresh() {
  const [items, summary] = await Promise.all([api(API), api("/api/summary")]);
  render(items);
  $("stat-count").textContent = summary.count;
  const keys = Object.keys(summary.totals || {});
  $("stat-total").textContent = keys.length ? summary.totals[keys[0]] : "\\u2014";
}

async function start() {
  try { await refresh(); } catch (error) { message("auth-msg", error.message); }
}

async function remove(id) {
  if (!confirm("Delete this record?")) return;
  try { await api(API + "/" + id, { method: "DELETE" }); await refresh(); }
  catch (error) { alert(error.message); }
}

async function submitAuth(endpoint) {
  message("auth-msg", "");
  const body = { email: $("email").value.trim(), password: $("password").value };
  try {
    const data = await api(endpoint, { method: "POST", body: JSON.stringify(body) });
    token = data.token;
    localStorage.setItem("factory_token", token);
    $("who").textContent = data.email;
    $("logout").hidden = false;
    $("auth").hidden = true;
    $("app").hidden = false;
    await refresh();
  } catch (error) { message("auth-msg", error.message); }
}

$("login").addEventListener("click", () => submitAuth("/api/auth/login"));
$("register").addEventListener("click", () => submitAuth("/api/auth/register"));
$("logout").addEventListener("click", signOut);
$("create-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  message("form-msg", "");
  try {
    await api(API, { method: "POST", body: JSON.stringify(readForm()) });
    $("create-form").reset();
    await refresh();
  } catch (error) { message("form-msg", error.message); }
});

if (token) {
  $("auth").hidden = true;
  $("app").hidden = false;
  $("logout").hidden = false;
  start();
}
'''

_STYLES_CSS = '''* { box-sizing: border-box; }
body {
  margin: 0; min-height: 100vh; color: #e8ecf4;
  background: radial-gradient(1200px 600px at 20% -10%, #1c2f4a 0%, #0b1220 55%, #070b14 100%);
  font: 15px/1.5 "Segoe UI", system-ui, sans-serif;
}
header {
  display: flex; justify-content: space-between; align-items: center;
  padding: 18px 28px; border-bottom: 1px solid rgba(255,255,255,.08);
}
h1 { font-size: 20px; margin: 0; letter-spacing: .3px; }
h2 { font-size: 16px; margin: 0 0 12px; color: #a9baf2; }
main { max-width: 980px; margin: 0 auto; padding: 28px 18px 60px; display: grid; gap: 18px; }
.card {
  background: rgba(18, 27, 46, .82); border: 1px solid rgba(120,160,255,.14);
  border-radius: 14px; padding: 18px 20px; box-shadow: 0 14px 40px rgba(0,0,0,.35);
}
.sub { color: #8b9bbd; margin-top: 0; }
input, textarea, select {
  width: 100%; margin: 6px 0 12px; padding: 10px 12px; color: #e8ecf4;
  background: rgba(9, 15, 28, .85); border: 1px solid rgba(120,160,255,.22);
  border-radius: 9px; font: inherit;
}
label { display: block; font-size: 13px; color: #93a4c7; }
label.check { display: flex; gap: 8px; align-items: center; margin: 4px 0 14px; }
label.check input { width: auto; margin: 0; }
button {
  padding: 10px 16px; margin-right: 8px; border: 0; border-radius: 9px; cursor: pointer;
  background: linear-gradient(135deg, #4d7cff, #6a5cff); color: #fff; font: inherit;
}
button.ghost { background: rgba(120,160,255,.14); color: #cbd6f2; }
button.danger { background: rgba(255, 90, 110, .18); color: #ff8d9d; padding: 6px 10px; }
.row { display: flex; gap: 8px; flex-wrap: wrap; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 14px; }
.stat { display: flex; flex-direction: column; gap: 4px; }
.stat span { color: #8b9bbd; font-size: 13px; }
.stat strong { font-size: 26px; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; }
th, td { text-align: left; padding: 9px 10px; border-bottom: 1px solid rgba(255,255,255,.06); }
th { color: #8b9bbd; font-weight: 600; font-size: 13px; }
.msg { color: #ff8d9d; min-height: 18px; margin: 4px 0 0; }
.who { display: flex; gap: 12px; align-items: center; color: #93a4c7; font-size: 13px; }
@media (max-width: 640px) { header { padding: 14px 16px; } main { padding: 18px 12px 40px; } }
'''

_TESTS_PY = '''"""API tests for @@APP_TITLE@@ (generated by JARVIS)."""
from __future__ import annotations

import os
import secrets
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["APP_DB"] = str(Path(tempfile.mkdtemp()) / "test.db")
os.environ.setdefault("APP_SECRET", secrets.token_hex(32))

from fastapi.testclient import TestClient  # noqa: E402

from main import app  # noqa: E402

client = TestClient(app)
PAYLOAD = @@SAMPLE_LITERAL@@
PLURAL = "@@PLURAL@@"
FIRST_TEXT = "@@FIRST_TEXT@@"
UPDATE_VALUE = @@UPDATE_VALUE@@


def register() -> dict:
    email = "user" + secrets.token_hex(5) + "@example.com"
    res = client.post("/api/auth/register",
                      json={"email": email, "password": "correct-horse-9"})
    assert res.status_code == 200, res.text
    data = res.json()
    return {"email": email, "token": data["token"],
            "headers": {"Authorization": "Bearer " + data["token"]}}


class ApiTests(unittest.TestCase):
    def test_health(self):
        res = client.get("/healthz")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "ok")

    def test_home_page(self):
        res = client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertIn(@@HTML_TITLE_JSON@@, res.text)

    def test_requires_authentication(self):
        self.assertEqual(client.get("/api/" + PLURAL).status_code, 401)

    def test_auth_and_crud_flow(self):
        user = register()
        me = client.get("/api/me", headers=user["headers"])
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["email"], user["email"])

        created = client.post("/api/" + PLURAL, json=PAYLOAD, headers=user["headers"])
        self.assertEqual(created.status_code, 200, created.text)
        item = created.json()
        self.assertIn("id", item)

        listed = client.get("/api/" + PLURAL, headers=user["headers"]).json()
        self.assertTrue(any(row["id"] == item["id"] for row in listed))

        fetched = client.get("/api/" + PLURAL + "/" + str(item["id"]),
                             headers=user["headers"])
        self.assertEqual(fetched.status_code, 200)

        update = dict(PAYLOAD)
        update[FIRST_TEXT] = UPDATE_VALUE
        edited = client.put("/api/" + PLURAL + "/" + str(item["id"]),
                            json=update, headers=user["headers"])
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()[FIRST_TEXT], UPDATE_VALUE)

        summary = client.get("/api/summary", headers=user["headers"]).json()
        self.assertGreaterEqual(summary["count"], 1)

        removed = client.delete("/api/" + PLURAL + "/" + str(item["id"]),
                                headers=user["headers"])
        self.assertEqual(removed.status_code, 200)
        gone = client.get("/api/" + PLURAL + "/" + str(item["id"]),
                          headers=user["headers"])
        self.assertEqual(gone.status_code, 404)

    def test_wrong_password_is_rejected(self):
        user = register()
        res = client.post("/api/auth/login",
                          json={"email": user["email"], "password": "definitely-wrong"})
        self.assertEqual(res.status_code, 401)

    def test_duplicate_email_is_rejected(self):
        user = register()
        res = client.post("/api/auth/register",
                          json={"email": user["email"], "password": "another-pass-1"})
        self.assertEqual(res.status_code, 400)


if __name__ == "__main__":
    unittest.main()
'''

_REQUIREMENTS = """fastapi>=0.110
uvicorn[standard]>=0.29
httpx>=0.27
"""

_DOCKERFILE = """FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN mkdir -p /data
ENV APP_DB=/data/app.db PORT=8000
EXPOSE 8000
CMD ["python", "main.py"]
"""

_DOCKERIGNORE = """.git
__pycache__/
*.pyc
data/
.env
tests/
"""

_ENV_EXAMPLE = """# @@APP_TITLE@@
# APP_SECRET signs login tokens. Leave empty once and one is generated in data/.
APP_SECRET=
# SQLite database file. Defaults to data/app.db next to the code.
APP_DB=
# Port for python main.py
PORT=8000
"""

_GITIGNORE = """__pycache__/
*.pyc
data/
.env
"""

_README = """# @@APP_TITLE@@

@@SUMMARY@@

Generated by the JARVIS software factory. FastAPI + SQLite + a dependency-free
JavaScript frontend, with account sign-up, per-user records and a summary
dashboard.

## Run

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt   # Windows
# .venv/bin/python -m pip install -r requirements.txt     # macOS / Linux
.venv/Scripts/python main.py
```

Open http://127.0.0.1:8000, create an account, then add @@ENTITY_LABEL@@s.

## Test

```bash
python -m unittest discover -s tests -v
```

## API

@@ENDPOINT_LIST@@

Numeric totals are returned by `GET /api/summary` for the signed-in user.

## Environment

| Variable | Meaning |
| --- | --- |
| `APP_SECRET` | Token signing key. Auto-generated under `data/` if unset. |
| `APP_DB` | SQLite file path (default `data/app.db`). |
| `PORT` | Port used by `python main.py` (default 8000). |

## Deploy

`Dockerfile` builds a self-contained image on port 8000. The database lives
at `/data/app.db`; mount a volume there. The factory prepares these files but
never deploys for you.

## Structure

```
app.py            FastAPI app, health check, static files
routes.py         Auth and CRUD endpoints
models.py         Request models
database.py       SQLite helpers and migration loader
auth.py           PBKDF2 hashing and signed tokens
migrations/       SQL schema history
static/           Frontend (HTML/CSS/JS)
tests/            API test suite
```
"""


def _render_files(spec: dict, arch: dict) -> dict[str, str]:
    fields = spec["fields"]
    plural = spec["plural"]
    model = "".join(part[:1].upper() + part[1:] for part in spec["entity"].split("_"))
    model += "In"
    primary = fields[0]
    numeric = _numeric_fields(spec)
    agg_label = ("Total " + numeric[0]["label"].lower()) if numeric else "Numeric total"
    sample = {field["name"]: _sample_value(field) for field in fields}
    title_html = html.escape(spec["app_name"])
    tokens = {
        "APP_TITLE": spec["app_name"],
        "HTML_TITLE": title_html,
        "SUMMARY": html.escape(spec["summary"] or "A small generated web app."),
        "ENTITY_LABEL": html.escape(primary["label"]),
        "PLURAL_LABEL": html.escape(plural.replace("_", " ").title()),
        "PLURAL": plural,
        "TABLE": plural,
        "MODEL": model,
        "MODEL_FIELDS": _py_model_lines(fields),
        "FORM_FIELDS": _form_html(fields),
        "TABLE_HEAD": _table_head(fields),
        "FIELDS_JS": _fields_js(fields),
        "COLUMNS_JSON": json.dumps([field["name"] for field in fields]),
        "NUMERIC_JSON": json.dumps([field["name"] for field in numeric]),
        "FIRST_TEXT": _first_text_field(fields),
        "SAMPLE_LITERAL": repr(sample),
        "UPDATE_VALUE": repr(_update_value(fields)),
        "HTML_TITLE_JSON": json.dumps(spec["app_name"]),
        "AGG_LABEL": html.escape(agg_label),
        "DDL": _ddl(spec),
    }
    endpoint_list = "\n".join(f"- `{line}`" for line in arch["endpoints"])
    files = {
        "main.py": _fill(_MAIN_PY, tokens),
        "app.py": _fill(_APP_PY, tokens),
        "routes.py": _fill(_ROUTES_PY, tokens),
        "models.py": _fill(_MODELS_PY, tokens),
        "database.py": _fill(_DATABASE_PY, tokens),
        "auth.py": _fill(_AUTH_PY, tokens),
        "migrations/001_init.sql": _fill(_MIGRATION, tokens),
        "static/index.html": _fill(_INDEX_HTML, tokens),
        "static/app.js": _fill(_APP_JS, tokens),
        "static/styles.css": _STYLES_CSS,
        "tests/test_app.py": _fill(_TESTS_PY, tokens),
        "requirements.txt": _REQUIREMENTS,
        "Dockerfile": _DOCKERFILE,
        ".dockerignore": _DOCKERIGNORE,
        ".env.example": _fill(_ENV_EXAMPLE, tokens),
        ".gitignore": _GITIGNORE,
        "README.md": _fill(_README, {**tokens, "ENDPOINT_LIST": endpoint_list}),
    }
    return files


# ------------------------------------------------------------------ probes
def _python_for(project: Path) -> str:
    for candidate in (project / ".venv" / "Scripts" / "python.exe",
                      project / ".venv" / "bin" / "python"):
        if candidate.exists():
            return str(candidate)
    return sys.executable


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _spawn(project: Path, log_name: str) -> tuple[subprocess.Popen, int, str]:
    port = _free_port()
    env = os.environ.copy()
    env["APP_DB"] = str(project / "data" / "app.db")
    env["PYTHONUNBUFFERED"] = "1"
    env.pop("APP_SECRET", None)
    log_path = project / "data" / log_name
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [_python_for(project), "-m", "uvicorn", "app:app",
         "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(project), stdout=handle, stderr=subprocess.STDOUT,
        env=env, text=True,
    )
    proc._jarvis_log = handle  # type: ignore[attr-defined]
    proc._jarvis_log_path = log_path  # type: ignore[attr-defined]
    return proc, port, f"http://127.0.0.1:{port}"


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=4)
    handle = getattr(proc, "_jarvis_log", None)
    if handle:
        try:
            handle.close()
        except OSError:
            pass


def _log_tail(proc: subprocess.Popen, limit: int = 1200) -> str:
    path = getattr(proc, "_jarvis_log_path", None)
    if not path or not Path(path).exists():
        return ""
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")[-limit:]
    except OSError:
        return ""


def _get(url: str, timeout: float = 3.0) -> httpx.Response:
    # Loopback probes must ignore proxy environment variables: some systems
    # (and this sandbox) set NO_PROXY values httpx cannot parse.
    return httpx.get(url, timeout=timeout, trust_env=False)


def _wait_healthy(url: str, proc: subprocess.Popen) -> bool:
    deadline = time.time() + cfg.SOFTWARE_RUN_TIMEOUT
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        try:
            response = _get(url + "/healthz", timeout=1.5)
            if response.status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.35)
    return False


# ------------------------------------------------------------------ checks
_SECURITY_PATTERNS = [
    (re.compile(r"(?<![\w.])eval\s*\("), "eval() call"),
    (re.compile(r"(?<![\w.])exec\s*\("), "exec() call"),
    (re.compile(r"shell\s*=\s*True"), "shell=True subprocess"),
    (re.compile(r"pickle\.loads\("), "pickle.loads()"),
    (re.compile(r"verify\s*=\s*False"), "TLS verification disabled"),
    (re.compile(r"(?i)\bpassword\s*=\s*[\"'][^\"']{4,}[\"']"), "hardcoded password"),
    (re.compile(r"(?i)\bapi_key\s*=\s*[\"'][A-Za-z0-9_\-]{8,}[\"']"), "hardcoded API key"),
]


def _security_scan(project: Path) -> list[dict]:
    findings: list[dict] = []
    for path in sorted(project.rglob("*")):
        if not path.is_file() or path.suffix not in {".py", ".js", ".html", ".css", ".md"}:
            continue
        rel = path.relative_to(project)
        if any(part in {"data", "node_modules", ".venv", "__pycache__"} for part in rel.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for pattern, label in _SECURITY_PATTERNS:
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                findings.append({"file": path.relative_to(project).as_posix(),
                                 "line": line, "issue": label})
    return findings


def _run_tests(project: Path) -> dict:
    command = [_python_for(project), "-m", "unittest", "discover", "-s", "tests", "-v"]
    try:
        proc = subprocess.run(command, cwd=str(project), capture_output=True,
                              text=True, timeout=cfg.FACTORY_STEP_TIMEOUT)
        output = ((proc.stdout or "") + (proc.stderr or "")).strip()
        match = re.search(r"Ran (\d+) test", output)
        return {"ok": proc.returncode == 0, "code": proc.returncode,
                "command": " ".join(command),
                "tests_run": int(match.group(1)) if match else None,
                "output": output[-6000:]}
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": -1, "command": " ".join(command),
                "tests_run": None, "output": f"Timed out after {cfg.FACTORY_STEP_TIMEOUT}s."}
    except OSError as exc:
        return {"ok": False, "code": -1, "command": " ".join(command),
                "tests_run": None, "output": str(exc)}


def _measure(url: str) -> dict:
    samples: list[float] = []
    for _ in range(5):
        started = time.perf_counter()
        try:
            response = _get(url + "/healthz", timeout=3.0)
        except httpx.HTTPError as exc:
            return {"ok": False, "error": str(exc)}
        if response.status_code != 200:
            return {"ok": False, "error": f"healthz returned {response.status_code}"}
        samples.append(time.perf_counter() - started)
    samples.sort()
    return {"ok": True, "median_ms": round(samples[len(samples) // 2] * 1000, 1),
            "max_ms": round(samples[-1] * 1000, 1), "samples": len(samples)}


# ------------------------------------------------------------------ fix loop
_FIX_PROMPT = (
    "The generated project's tests failed. Fix the code. Only edit files that "
    "already exist or new files under the project. At most {max_files} files, "
    "each complete and under {max_kb} KB. Reply with JSON only: "
    '{{"edits":[{{"path":"routes.py","action":"replace","content":"<entire file>"}}]}}'
)


def _safe_target(project: Path, raw: str) -> Path:
    rel = str(raw or "").strip().replace("\\", "/")
    parts = [part for part in rel.split("/") if part not in ("", ".")]
    if not parts or ".." in parts or parts[0].startswith("."):
        raise ValueError(f"'{raw}' is not allowed.")
    if any(part in {"data", "__pycache__", ".venv"} for part in parts):
        raise ValueError(f"'{raw}' is not allowed.")
    target = (project / Path(*parts)).resolve()
    if target != project and project not in target.parents:
        raise ValueError(f"'{raw}' escapes the project.")
    return target


def _apply_fix(project: Path, failure: str, chat: Chat) -> int:
    prompt = _FIX_PROMPT.format(max_files=min(cfg.EVOLUTION_MAX_FILES, 4),
                                max_kb=max(cfg.EVOLUTION_MAX_FILE_KB, 200))
    reply = str(chat(prompt + "\n\nFailure output:\n" + failure[-2500:],
                     json_mode=True, max_tokens=2000) or "")
    data = extract_json(reply)
    edits = (data or {}).get("edits") if isinstance(data, dict) else None
    if not isinstance(edits, list) or not edits:
        raise ValueError("The model returned no fixes.")
    applied = 0
    for edit in edits[:4]:
        if not isinstance(edit, dict):
            continue
        target = _safe_target(project, edit.get("path", ""))
        content = edit.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        if len(content.encode("utf-8")) > max(cfg.EVOLUTION_MAX_FILE_KB, 200) * 1024:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        applied += 1
    if not applied:
        raise ValueError("No usable fixes were returned.")
    return applied


# ------------------------------------------------------------------ pipeline
def _dependencies(project: Path) -> dict:
    required = {"fastapi": "fastapi", "uvicorn": "uvicorn", "httpx": "httpx"}
    missing = []
    for package, module in required.items():
        try:
            __import__(module)
        except ImportError:
            missing.append(package)
    installed = False
    if missing and cfg.ALLOW_DEPENDENCY_INSTALL:
        try:
            proc = subprocess.run(
                [_python_for(project), "-m", "pip", "install", *missing],
                cwd=str(project), capture_output=True, text=True, timeout=600)
            installed = proc.returncode == 0
            missing = [] if installed else missing
        except (OSError, subprocess.TimeoutExpired):
            pass
    return {"ok": not missing, "missing": missing, "installed_now": installed}


def _project_stats(project: Path) -> dict:
    files = 0
    size = 0
    for path in project.rglob("*"):
        if path.is_file() and "data" not in path.relative_to(project).parts:
            files += 1
            try:
                size += path.stat().st_size
            except OSError:
                pass
    return {"files": files, "kb": round(size / 1024, 1)}


def _resolve_model(chat: Optional[Chat]) -> Optional[Chat]:
    """Use an injected model, else the brain only while one is reachable."""
    if chat is not None:
        return chat
    try:
        if brain.status().get("online"):
            return brain.chat
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("brain availability check failed: %s", exc)
    return None


def _execute(build_id: int, goal: str, chat: Optional[Chat]) -> dict:
    item = build(build_id) or {}
    project = Path(item["path"])
    spec: dict = item.get("spec") or {}
    report: dict[str, Any] = {"honest_notes": [
        "Frontend is dependency-free JavaScript, not React.",
        "Deployment files are prepared; nothing is deployed or pushed.",
        "Verification is HTTP-level plus the generated API test suite; "
        "no browser-driven end-to-end run is performed.",
    ]}
    tests: Optional[dict] = None
    status = "failed"
    model = _resolve_model(chat)
    _update(build_id, status="running")
    try:
        # spec ------------------------------------------------------------
        _stage(build_id, "spec", "running", "Turning the goal into a spec.", 5)
        if model is not None:
            try:
                reply = str(model(_spec_prompt(goal), json_mode=True, max_tokens=900) or "")
                spec = _clean_spec(extract_json(reply), goal)
            except Exception as exc:
                log.warning("software spec model call failed: %s", exc)
                spec = _clean_spec(None, goal)
        else:
            spec = _clean_spec(None, goal)
        _update(build_id, spec=json.dumps(spec))
        report["spec"] = spec
        _stage(build_id, "spec", "ok",
               f"{spec['app_name']}: {len(spec['fields'])} fields, "
               f"{spec['source']} spec.", 10)

        # architecture ----------------------------------------------------
        _stage(build_id, "architecture", "running", "Planning files and endpoints.", 15)
        arch = _architecture(spec)
        report["architecture"] = {"files": len(arch["files"]),
                                  "endpoints": arch["endpoints"],
                                  "tables": arch["tables"]}
        _stage(build_id, "architecture", "ok",
               f"{len(arch['files'])} files, {len(arch['endpoints'])} endpoints.", 20)

        # codegen ---------------------------------------------------------
        if _cancelled(build_id):
            raise InterruptedError("Cancelled before code generation.")
        _stage(build_id, "codegen", "running", "Writing the project files.", 25)
        files = _render_files(spec, arch)
        written = 0
        for name, content in files.items():
            target = project / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            written += 1
        stats = _project_stats(project)
        report["codegen"] = {"files_written": written, **stats}
        _stage(build_id, "codegen", "ok",
               f"Wrote {written} files ({stats['kb']} KB).", 40)

        # dependencies ----------------------------------------------------
        _stage(build_id, "dependencies", "running", "Checking runtime packages.", 45)
        deps = _dependencies(project)
        report["dependencies"] = deps
        if not deps["ok"]:
            _stage(build_id, "dependencies", "failed",
                   "Missing packages: " + ", ".join(deps["missing"]), 50)
            raise RuntimeError("Required packages are missing and installs are disabled.")
        _stage(build_id, "dependencies", "ok",
               "all runtime packages present" if not deps["installed_now"]
               else "installed missing packages", 50)

        # run -------------------------------------------------------------
        if _cancelled(build_id):
            raise InterruptedError("Cancelled before the run check.")
        _stage(build_id, "run", "running", "Starting the app and checking HTTP.", 55)
        proc, port, url = _spawn(project, "factory-run.log")
        try:
            healthy = _wait_healthy(url, proc)
            home_ok = False
            if healthy:
                try:
                    home = _get(url + "/", timeout=3.0)
                    home_ok = home.status_code == 200 and "<html" in home.text.lower()
                except httpx.HTTPError:
                    home_ok = False
            if not healthy or not home_ok:
                output = _log_tail(proc)
                report["run"] = {"ok": False, "url": url, "output": output}
                _stage(build_id, "run", "failed",
                       "The app did not answer healthy HTTP." +
                       (" Log: " + output[-160:] if output else ""), 60)
                raise RuntimeError("The generated app failed its startup check.")
            report["run"] = {"ok": True, "url": url, "home_ok": True}
            _stage(build_id, "run", "ok", f"App answered on {url}.", 60)
        finally:
            _stop(proc)

        # tests -----------------------------------------------------------
        _stage(build_id, "tests", "running", "Running the generated test suite.", 65)
        tests = _run_tests(project)
        rounds = 0
        while not tests["ok"] and model is not None and rounds < cfg.SOFTWARE_MAX_FIX_ROUNDS:
            rounds += 1
            _stage(build_id, "tests", "running",
                   f"Tests failed; asking the model for fixes (round {rounds}).", 66)
            try:
                applied = _apply_fix(project, tests.get("output", ""), model)
                report.setdefault("fix_rounds", []).append(
                    {"round": rounds, "files": applied})
            except Exception as exc:
                report.setdefault("fix_rounds", []).append(
                    {"round": rounds, "error": str(exc)[:300]})
                break
            tests = _run_tests(project)
        report["tests"] = tests
        _update(build_id, tests=json.dumps(tests))
        if tests["ok"]:
            _stage(build_id, "tests", "ok",
                   f"{tests['tests_run'] or 'All'} tests passed"
                   + (f" after {rounds} fix round(s)" if rounds else "") + ".", 75)
        else:
            _stage(build_id, "tests", "failed",
                   "The generated tests did not pass; see the report.", 75)
            raise RuntimeError("Generated tests failed.")

        # security --------------------------------------------------------
        _stage(build_id, "security", "running", "Scanning the generated code.", 80)
        findings = _security_scan(project)
        report["security"] = {"findings": findings, "ok": not findings}
        if findings:
            _stage(build_id, "security", "failed",
                   f"{len(findings)} finding(s); see the report.", 82)
            raise RuntimeError("Security scan found issues in generated code.")
        _stage(build_id, "security", "ok", "No eval/exec, shell use, or hardcoded secrets found.", 82)

        # performance -----------------------------------------------------
        _stage(build_id, "performance", "running", "Measuring health latency.", 85)
        proc, _port, url = _spawn(project, "factory-perf.log")
        try:
            healthy = _wait_healthy(url, proc)
            perf = _measure(url) if healthy else {"ok": False,
                                                  "error": "app did not become healthy"}
        finally:
            _stop(proc)
        perf["ok"] = bool(perf.get("ok")) and perf.get("median_ms", 9999) < 500
        report["performance"] = perf
        _stage(build_id, "performance", "ok" if perf["ok"] else "failed",
               (f"median health latency {perf.get('median_ms')} ms"
                if perf.get("median_ms") is not None else perf.get("error", "failed")), 88)
        if not perf["ok"]:
            raise RuntimeError("Performance check failed.")

        # docs ------------------------------------------------------------
        _stage(build_id, "docs", "running", "Checking generated documentation.", 91)
        readme = project / "README.md"
        if not readme.is_file() or readme.stat().st_size < 200:
            raise RuntimeError("The project README is missing.")
        _stage(build_id, "docs", "ok", "README with API and deploy notes written.", 92)

        # deploy ----------------------------------------------------------
        _stage(build_id, "deploy", "running", "Preparing deployment artifacts.", 94)
        required = ["Dockerfile", "requirements.txt", ".env.example",
                    "migrations/001_init.sql"]
        missing = [name for name in required if not (project / name).is_file()]
        report["deploy"] = {"prepared": not missing, "deployed": False,
                            "files": required, "missing": missing}
        if missing:
            raise RuntimeError("Missing deployment files: " + ", ".join(missing))
        _stage(build_id, "deploy", "ok",
               "Dockerfile and env template ready; deploy manually.", 98)

        status = "done"
    except InterruptedError as exc:
        status = "cancelled"
        report["error"] = str(exc)
    except Exception as exc:
        log.warning("software build %s failed: %s", build_id, exc)
        report["error"] = str(exc)[:500]
    finally:
        report["status"] = status
        report["stage"] = (build(build_id) or {}).get("stage")
        report["project"] = {"path": str(project), "slug": project.name,
                             **_project_stats(project)}
        _update(build_id, status=status, report=json.dumps(report),
                progress=100 if status == "done" else (build(build_id) or {}).get("progress", 0))
        security.audit("software_build", "high", status=status,
                       target=str(build_id),
                       detail={"goal": goal[:200], "path": str(project),
                               "tests": bool(tests and tests.get("ok"))})
    return {"ok": status == "done", **report, "build": build(build_id)}


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (slug or "app")[:40]


def start(goal: str, chat: Optional[Chat] = None) -> dict:
    """Validate, create the project folder and build on a background thread."""
    if not cfg.SOFTWARE_ENABLED:
        return {"ok": False, "error": "The software factory is disabled (SOFTWARE_ENABLED=false)."}
    goal = (goal or "").strip()
    if not goal:
        return {"ok": False, "error": "What should JARVIS build?"}
    spec = _fallback_spec(goal)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    slug = f"{_slugify(spec['app_name'])}-{stamp}"
    root = Path(cfg.SOFTWARE_DIR).resolve()
    project = root / slug
    try:
        project.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        return {"ok": False, "error": f"Could not create the project folder: {exc}"}
    build_id = _add_build(goal, slug, project, spec)
    security.audit("software_start", "high", target=str(build_id),
                   detail={"goal": goal[:200], "project": str(project)})

    def worker() -> None:
        try:
            _execute(build_id, goal, chat)
        except Exception:
            log.exception("software build worker crashed")
            _update(build_id, status="failed")

    threading.Thread(target=worker, name=f"software-{build_id}", daemon=True).start()
    return {"ok": True, "build": build(build_id)}


def run(goal: str, chat: Optional[Chat] = None) -> dict:
    """Build synchronously (used by tests and the CLI)."""
    if not cfg.SOFTWARE_ENABLED:
        return {"ok": False, "error": "The software factory is disabled (SOFTWARE_ENABLED=false)."}
    goal = (goal or "").strip()
    if not goal:
        return {"ok": False, "error": "What should JARVIS build?"}
    spec = _fallback_spec(goal)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    slug = f"{_slugify(spec['app_name'])}-{stamp}"
    project = Path(cfg.SOFTWARE_DIR).resolve() / slug
    try:
        project.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        return {"ok": False, "error": f"Could not create the project folder: {exc}"}
    build_id = _add_build(goal, slug, project, spec)
    security.audit("software_start", "high", target=str(build_id),
                   detail={"goal": goal[:200], "project": str(project)})
    return _execute(build_id, goal, chat)


# ------------------------------------------------------------------ preview
_running: dict[int, subprocess.Popen] = {}
_running_lock = threading.Lock()


def preview(build_id: int) -> dict:
    item = build(build_id)
    if item is None:
        return {"ok": False, "error": "Build not found."}
    if item["status"] != "done":
        return {"ok": False, "error": "Only finished builds can be previewed."}
    with _running_lock:
        proc = _running.get(build_id)
        if proc is not None and proc.poll() is None:
            return {"ok": True, "url": item.get("url")}
    project = Path(item["path"])
    proc, port, url = _spawn(project, "preview.log")
    if not _wait_healthy(url, proc):
        output = _log_tail(proc)
        _stop(proc)
        return {"ok": False, "error": "The app did not start.", "output": output}
    with _running_lock:
        _running[build_id] = proc
    _update(build_id, url=url, port=port)
    security.audit("software_preview", "low", target=str(build_id), channel="ui")
    return {"ok": True, "url": url, "build": build(build_id)}


def stop_preview(build_id: int) -> dict:
    with _running_lock:
        proc = _running.pop(build_id, None)
    if proc is not None:
        _stop(proc)
    _update(build_id, url=None, port=None)
    return {"ok": True, "running": False}


# ------------------------------------------------------------------ HUD page
_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>JARVIS Factory</title>
<style>
  :root { color-scheme: dark; }
  body { margin: 0; font: 14px/1.5 "Segoe UI", system-ui, sans-serif; color: #e8ecf4;
         background: radial-gradient(1100px 540px at 15% -10%, #1b2f4c, #0a101d 60%); }
  header { padding: 16px 22px; border-bottom: 1px solid rgba(255,255,255,.08);
           display: flex; justify-content: space-between; align-items: center; }
  h1 { font-size: 18px; margin: 0; } a { color: #8fb0ff; }
  main { max-width: 1100px; margin: 0 auto; padding: 20px 16px 60px; display: grid; gap: 16px; }
  .card { background: rgba(17,26,44,.86); border: 1px solid rgba(120,160,255,.15);
          border-radius: 14px; padding: 16px 18px; }
  textarea { width: 100%; min-height: 64px; padding: 10px; border-radius: 9px;
             background: rgba(8,14,26,.9); color: inherit; border: 1px solid rgba(120,160,255,.22); }
  button { padding: 8px 14px; border: 0; border-radius: 8px; cursor: pointer; margin: 6px 6px 0 0;
           background: linear-gradient(135deg,#4d7cff,#6a5cff); color: #fff; }
  button.ghost { background: rgba(120,160,255,.15); color: #cbd6f2; }
  button.danger { background: rgba(255,90,110,.18); color: #ff8d9d; }
  .build { border-top: 1px solid rgba(255,255,255,.06); padding: 14px 0; display: grid; gap: 8px; }
  .head { display: flex; gap: 12px; align-items: baseline; flex-wrap: wrap; }
  .pill { font-size: 12px; padding: 2px 9px; border-radius: 999px; background: rgba(120,160,255,.15); }
  .pill.done { background: rgba(80,220,150,.16); color: #8bf0bb; }
  .pill.failed { background: rgba(255,90,110,.16); color: #ff9dab; }
  .bar { height: 8px; border-radius: 999px; background: rgba(255,255,255,.08); overflow: hidden; }
  .bar > div { height: 100%; background: linear-gradient(90deg,#4d7cff,#66e0c2); }
  .stages { display: flex; gap: 6px; flex-wrap: wrap; font-size: 12px; color: #93a4c7; }
  .stages span { padding: 2px 8px; border-radius: 6px; background: rgba(255,255,255,.05); }
  .stages span.ok { color: #8bf0bb; } .stages span.failed { color: #ff9dab; }
  iframe { width: 100%; height: 420px; border: 1px solid rgba(255,255,255,.12); border-radius: 10px; }
  .muted { color: #8b9bbd; font-size: 12px; }
  label.check { display: inline-flex; gap: 6px; align-items: center; margin-left: 6px; }
</style>
</head>
<body>
<header>
  <h1>JARVIS &middot; Software Factory</h1>
  <span class="muted">Builds run on this machine. Deployment is prepared, not executed.</span>
</header>
<main>
  <section class="card">
    <h2 style="margin:0 0 10px;font-size:15px">Build a complete application</h2>
    <textarea id="goal" placeholder="e.g. build an expense manager with login, dashboard and records"></textarea>
    <label class="check"><input type="checkbox" id="confirm"> I understand this writes a new project under data/software.</label>
    <br><button id="build">Build</button>
    <span id="msg" class="muted"></span>
  </section>
  <section id="list"></section>
</main>
<script>
const list = document.getElementById("list");

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

async function call(path, options) {
  const res = await fetch(path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || "Request failed");
  return data;
}

async function act(id, action) {
  try {
    const data = await call("/api/software/builds/" + id + "/" + action, { method: "POST" });
    if (data.url) window.open(data.url, "_blank");
    render();
  } catch (error) { alert(error.message); }
}

function renderBuild(build) {
  const card = el("div", "build");
  const head = el("div", "head");
  head.appendChild(el("strong", "", "#" + build.id + " " + build.goal.slice(0, 90)));
  head.appendChild(el("span", "pill " + build.status, build.status));
  head.appendChild(el("span", "muted", "stage: " + (build.stage || "-")));
  card.appendChild(head);
  const bar = el("div", "bar");
  const fill = el("div");
  fill.style.width = (build.progress || 0) + "%";
  bar.appendChild(fill);
  card.appendChild(bar);
  const stages = el("div", "stages");
  for (const stage of build.stages || []) {
    stages.appendChild(el("span", stage.status, stage.name + ": " + stage.status));
  }
  card.appendChild(stages);
  if (build.report && build.report.tests) {
    card.appendChild(el("div", "muted",
      "tests: " + (build.report.tests.ok ? "passed" : "failed") +
      " | security: " + ((build.report.security && build.report.security.findings.length) || 0) +
      " finding(s) | project: " + (build.report.project ? build.report.project.path : "")));
  }
  const actions = el("div");
  if (build.status === "done") {
    const run = el("button", "", build.url ? "Restart preview" : "Preview");
    run.onclick = () => act(build.id, "preview");
    actions.appendChild(run);
    if (build.url) {
      const stop = el("button", "ghost", "Stop preview");
      stop.onclick = async () => { await act(build.id, "preview/stop"); render(); };
      actions.appendChild(stop);
    }
  }
  if (["queued", "running"].includes(build.status)) {
    const cancel = el("button", "danger", "Cancel");
    cancel.onclick = () => act(build.id, "cancel");
    actions.appendChild(cancel);
  }
  card.appendChild(actions);
  if (build.url) {
    const frame = el("iframe");
    frame.src = build.url;
    card.appendChild(frame);
  }
  return card;
}

let lastSignature = "";

async function render() {
  try {
    const data = await call("/api/software/builds?limit=10");
    const signature = JSON.stringify((data.builds || []).map(
      (b) => [b.id, b.status, b.progress, b.stage, b.url]));
    if (signature === lastSignature) return;
    lastSignature = signature;
    list.innerHTML = "";
    if (!data.enabled) {
      list.appendChild(el("p", "muted", "The software factory is disabled in config."));
      return;
    }
    if (!data.builds.length) {
      list.appendChild(el("p", "muted", "No builds yet."));
      return;
    }
    for (const build of data.builds) list.appendChild(renderBuild(build));
  } catch (error) {
    list.innerHTML = "";
    list.appendChild(el("p", "muted", error.message));
  }
}

document.getElementById("build").onclick = async () => {
  const goal = document.getElementById("goal").value.trim();
  const confirm = document.getElementById("confirm").checked;
  const msg = document.getElementById("msg");
  msg.textContent = "";
  try {
    await call("/api/software/builds", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ goal, confirm }),
    });
    msg.textContent = "Build queued.";
    render();
  } catch (error) { msg.textContent = error.message; }
};

render();
setInterval(render, 2500);
</script>
</body>
</html>
"""


def dashboard_html() -> str:
    return _PAGE
