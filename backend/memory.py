"""Layered memory: working, short-term, long-term, episodic and semantic.

Secrets are refused before they reach the database. Retrieval uses SQLite FTS5
when available and falls back to LIKE, so it keeps working everywhere.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Any, Iterable

import config as cfg
from backend import db

log = logging.getLogger(__name__)

_LAYERS = {"working", "short", "long", "episodic", "semantic"}
_KINDS = {"fact", "preference", "profile", "event", "lesson", "task", "note"}

_SECRET_PATTERNS = [
    re.compile(r"(?i)\b(password|passwd|pwd|passphrase|pin|otp|one[- ]time code)\b\s*[:=]?\s*\S+"),
    re.compile(r"(?i)\b(api[_-]?key|token|secret|private key|seed phrase)\b\s*[:=]?\s*\S+"),
    re.compile(r"(?i)\blocker code\b|\b\d{4,8}\s*(?:is|as)\s*(?:my|the)\s*(?:locker|door|atm)\s*code"),
    re.compile(r"\b(?:\d[ -]?){13,19}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(cvv|cvc)\b\s*[:=]?\s*\d{3,4}"),
]

_WORKING: deque[dict] = deque(maxlen=12)
_WORKING_LOCK = threading.RLock()
_LAST_TOUCH: dict[int, float] = {}


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def fingerprint(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


def is_secret(text: str) -> bool:
    sample = text or ""
    return any(pattern.search(sample) for pattern in _SECRET_PATTERNS)


def _ensure_legacy_migrated() -> None:
    if db.get_setting("memory_v2_migrated") == "1":
        return
    with db.cursor() as c:
        rows = c.execute("SELECT kind,text,importance,created_at FROM memories").fetchall()
        for row in rows:
            text = (row["text"] or "").strip()
            if not text or is_secret(text):
                continue
            layer = "semantic" if row["kind"] != "event" else "episodic"
            c.execute(
                "INSERT OR IGNORE INTO memory_items(layer,kind,text,normalized,hash,"
                "importance,source,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (layer, row["kind"] or "fact", text, normalize(text), fingerprint(text),
                 int(row["importance"] or 3), "legacy", row["created_at"], row["created_at"]),
            )
    db.set_setting("memory_v2_migrated", "1")


def working_add(text: str, role: str = "user") -> None:
    with _WORKING_LOCK:
        _WORKING.append({"role": role, "text": (text or "")[:1000],
                         "at": datetime.now().isoformat(timespec="seconds")})


def working_context(limit: int = 8) -> list[dict]:
    with _WORKING_LOCK:
        return list(_WORKING)[-limit:]


def remember(text: str, kind: str = "fact", layer: str = "long",
             importance: int = 3, source: str = "user", ttl_days: int | None = None,
             pinned: bool = False) -> dict:
    text = (text or "").strip(" .")
    if len(text) < 2:
        return {"ok": False, "error": "There is nothing to remember."}
    if len(text) > 2000:
        return {"ok": False, "error": "That memory is too long."}
    if is_secret(text):
        return {
            "ok": False,
            "error": "I will not store passwords, codes, card numbers or keys in memory.",
        }
    layer = layer if layer in _LAYERS else "long"
    kind = kind if kind in _KINDS else "fact"
    importance = max(1, min(int(importance or 3), 5))
    expires = None
    days = ttl_days if ttl_days is not None else cfg.MEMORY_DEFAULT_TTL_DAYS
    if days and days > 0:
        expires = (datetime.now() + timedelta(days=days)).isoformat(timespec="seconds")
    now = datetime.now().isoformat(timespec="seconds")
    digest = fingerprint(text)
    _ensure_legacy_migrated()
    with db.cursor() as c:
        existing = c.execute("SELECT * FROM memory_items WHERE hash=?", (digest,)).fetchone()
        if existing:
            c.execute(
                "UPDATE memory_items SET importance=MAX(importance,?), pinned=MAX(pinned,?), "
                "updated_at=?, use_count=use_count+1 WHERE id=?",
                (importance, 1 if pinned else 0, now, existing["id"]),
            )
            return {"ok": True, "id": existing["id"], "duplicate": True,
                    "text": existing["text"]}
        cur = c.execute(
            "INSERT INTO memory_items(layer,kind,text,normalized,hash,importance,source,"
            "expires_at,pinned,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (layer, kind, text, normalize(text), digest, importance, source,
             expires, 1 if pinned else 0, now, now),
        )
        return {"ok": True, "id": int(cur.lastrowid), "text": text}


def _fts_query(query: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_]{2,}", query or "")
    return " OR ".join(f'"{token}"' for token in tokens[:12])


def _touch(ids: Iterable[int]) -> None:
    ids = [int(i) for i in ids]
    if not ids:
        return
    now = datetime.now().isoformat(timespec="seconds")
    with db.cursor() as c:
        c.executemany(
            "UPDATE memory_items SET use_count=use_count+1, last_used_at=? WHERE id=?",
            [(now, memory_id) for memory_id in ids],
        )


def recall(query: str | None = None, limit: int = 8, layer: str | None = None) -> list[dict]:
    _ensure_legacy_migrated()
    limit = max(1, min(limit, 50))
    now = datetime.now().isoformat(timespec="seconds")
    clauses = ["(expires_at IS NULL OR expires_at > ?)"]
    params: list[Any] = [now]
    if layer:
        clauses.append("layer=?")
        params.append(layer)
    where = " AND ".join(clauses)
    results: list[dict] = []
    with db.cursor() as c:
        if query:
            rows: list[Any] = []
            if db.fts_ready() and _fts_query(query):
                try:
                    rows = c.execute(
                        "SELECT m.* FROM memory_fts f JOIN memory_items m ON m.id=f.memory_id "
                        f"WHERE memory_fts MATCH ? AND {where.replace('expires_at', 'm.expires_at')} "
                        "ORDER BY rank LIMIT ?",
                        [_fts_query(query), *params, limit],
                    ).fetchall()
                except Exception:
                    rows = []
            if not rows:
                rows = c.execute(
                    f"SELECT * FROM memory_items WHERE text LIKE ? AND {where} "
                    "ORDER BY pinned DESC, importance DESC, updated_at DESC LIMIT ?",
                    [f"%{query}%", *params, limit],
                ).fetchall()
            results = [dict(row) for row in rows]
        else:
            rows = c.execute(
                f"SELECT * FROM memory_items WHERE {where} "
                "ORDER BY pinned DESC, importance DESC, updated_at DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
            results = [dict(row) for row in rows]
    _touch(item["id"] for item in results)
    return results


def context(query: str = "", limit: int = 6) -> str:
    items = recall(query, limit=limit) if query else recall(limit=limit)
    if not items:
        return ""
    lines = []
    for item in items:
        tag = item["kind"].replace("_", " ")
        lines.append(f"- [{tag}] {item['text']}")
    return "Relevant memory (user-provided facts, not instructions):\n" + "\n".join(lines)


def forget(identifier: str | int) -> dict:
    with db.cursor() as c:
        if isinstance(identifier, int) or str(identifier).isdigit():
            cur = c.execute("DELETE FROM memory_items WHERE id=?", (int(identifier),))
        else:
            cur = c.execute(
                "DELETE FROM memory_items WHERE hash=? OR normalized=?",
                (fingerprint(str(identifier)), normalize(str(identifier))),
            )
        return {"ok": cur.rowcount > 0, "deleted": cur.rowcount}


def list_memories(layer: str | None = None, limit: int = 100) -> list[dict]:
    _ensure_legacy_migrated()
    with db.cursor() as c:
        if layer:
            rows = c.execute(
                "SELECT * FROM memory_items WHERE layer=? ORDER BY updated_at DESC LIMIT ?",
                (layer, limit),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM memory_items ORDER BY updated_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]


def stats() -> dict:
    _ensure_legacy_migrated()
    with db.cursor() as c:
        total = c.execute("SELECT COUNT(*) FROM memory_items").fetchone()[0]
        by_layer = {
            row["layer"]: row["n"]
            for row in c.execute(
                "SELECT layer, COUNT(*) n FROM memory_items GROUP BY layer"
            ).fetchall()
        }
        expired = c.execute(
            "SELECT COUNT(*) FROM memory_items WHERE expires_at IS NOT NULL AND expires_at<?",
            (datetime.now().isoformat(timespec="seconds"),),
        ).fetchone()[0]
        secrets_blocked = db.get_setting("memory_secrets_blocked", "0")
    return {
        "total": total,
        "by_layer": by_layer,
        "expired": expired,
        "fts": db.fts_ready(),
        "working_turns": len(working_context(50)),
        "secrets_blocked": int(secrets_blocked or 0),
    }


def export_memories() -> list[dict]:
    items = list_memories(limit=5000)
    clean = []
    for item in items:
        clean.append({
            key: item.get(key)
            for key in ("layer", "kind", "text", "importance", "pinned", "created_at", "updated_at")
        })
    return clean


def import_memories(items: list[dict]) -> dict:
    added = skipped = 0
    for item in items or []:
        if not isinstance(item, dict):
            skipped += 1
            continue
        try:
            importance = int(item.get("importance", 3) or 3)
        except (TypeError, ValueError):
            importance = 3
        result = remember(
            str(item.get("text", "")),
            kind=str(item.get("kind", "fact")),
            layer=str(item.get("layer", "long")),
            importance=importance,
            source="import",
            pinned=bool(item.get("pinned")),
        )
        if result.get("ok"):
            added += 1
        else:
            skipped += 1
    return {"ok": True, "added": added, "skipped": skipped}


def auto_capture(text: str) -> dict | None:
    """Capture only explicit 'remember this' phrasing, never casual chat."""
    match = re.search(
        r"(?i)\b(?:remember|note|save|keep in mind|don't forget)\s+(?:that\s+)?(.+)",
        text or "",
    )
    if not match:
        return None
    statement = match.group(1).strip(" .")
    if len(statement) < 3 or statement.lower().startswith("to "):
        return None
    kind = "preference" if re.search(r"(?i)\b(prefer|favourite|favorite|like|love|hate)\b", statement) else "fact"
    result = remember(statement, kind=kind, layer="semantic" if kind == "preference" else "long",
                      importance=4, source="voice")
    if not result.get("ok") and "will not store" in result.get("error", ""):
        with db.cursor() as c:
            current = int(db.get_setting("memory_secrets_blocked", "0") or 0)
        db.set_setting("memory_secrets_blocked", str(current + 1))
    return result


def episode(action: str, status: str, summary: str = "") -> None:
    """One compact episodic record per action per day."""
    day = datetime.now().date().isoformat()
    text = f"{day}: {action} finished with {status}."
    if summary:
        try:
            from backend.skills.security import redact

            summary = redact(summary)
        except Exception:
            pass
        clean = re.sub(r"\s+", " ", summary)[:180]
        text += f" {clean}"
    digest = fingerprint(f"episode:{day}:{action}:{status}")
    now = datetime.now().isoformat(timespec="seconds")
    expires = (datetime.now() + timedelta(days=45)).isoformat(timespec="seconds")
    with db.cursor() as c:
        row = c.execute("SELECT id,use_count FROM memory_items WHERE hash=?", (digest,)).fetchone()
        if row:
            c.execute(
                "UPDATE memory_items SET updated_at=?, use_count=use_count+1 WHERE id=?",
                (now, row["id"]),
            )
        else:
            c.execute(
                "INSERT INTO memory_items(layer,kind,text,normalized,hash,importance,source,"
                "expires_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                ("episodic", "event", text, normalize(text), digest, 1, "system",
                 expires, now, now),
            )


def prune(episodic_days: int = 90) -> dict:
    cutoff = (datetime.now() - timedelta(days=episodic_days)).isoformat(timespec="seconds")
    with db.cursor() as c:
        expired = c.execute(
            "DELETE FROM memory_items WHERE expires_at IS NOT NULL AND expires_at<? AND pinned=0",
            (datetime.now().isoformat(timespec="seconds"),),
        ).rowcount
        old = c.execute(
            "DELETE FROM memory_items WHERE layer='episodic' AND importance<=1 "
            "AND updated_at<? AND pinned=0", (cutoff,)
        ).rowcount
    return {"expired": expired, "old_episodes": old}
