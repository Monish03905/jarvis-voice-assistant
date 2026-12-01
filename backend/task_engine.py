"""Shared task engine for laptop and phone with a persistent state machine.

The database is the source of truth: every transition, checkpoint and result
is written to SQLite before clients are notified, so a restart or a dropped
socket loses nothing. Tasks can be resumed from their last checkpoint, retried
after failure, cancelled and reassigned to another trusted device.

Execution itself still goes through the owner authorization gateway; this
module only records and coordinates the work.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime
from typing import Any, Callable, Optional

import config as cfg
from backend import db, owner_gateway
from backend.skills import security

log = logging.getLogger(__name__)

Notifier = Callable[[dict], None]
_notifier: Optional[Notifier] = None

STATES = ("CREATED", "AUTHENTICATING", "QUEUED", "PLANNING",
          "WAITING_FOR_APPROVAL", "RUNNING", "PAUSED", "FAILED", "CANCELLED",
          "VERIFYING", "COMPLETED")
TERMINAL = {"FAILED", "CANCELLED", "COMPLETED"}
INTERRUPTED = {"AUTHENTICATING", "PLANNING", "RUNNING", "VERIFYING"}

_TRANSITIONS: dict[str, set[str]] = {
    "CREATED": {"AUTHENTICATING", "QUEUED", "CANCELLED", "FAILED"},
    "AUTHENTICATING": {"QUEUED", "WAITING_FOR_APPROVAL", "FAILED", "CANCELLED"},
    "QUEUED": {"PLANNING", "RUNNING", "PAUSED", "FAILED", "CANCELLED"},
    "PLANNING": {"WAITING_FOR_APPROVAL", "RUNNING", "PAUSED", "FAILED", "CANCELLED"},
    "WAITING_FOR_APPROVAL": {"RUNNING", "AUTHENTICATING", "PAUSED", "FAILED", "CANCELLED"},
    "RUNNING": {"PAUSED", "VERIFYING", "FAILED", "CANCELLED"},
    "PAUSED": {"RUNNING", "QUEUED", "CANCELLED", "FAILED"},
    "VERIFYING": {"COMPLETED", "RUNNING", "FAILED"},
    "FAILED": set(),
    "CANCELLED": set(),
    "COMPLETED": set(),
}


def set_notifier(fn: Optional[Notifier]) -> None:
    global _notifier
    _notifier = fn


def _emit(payload: dict) -> None:
    if _notifier is None:
        return
    try:
        _notifier(payload)
    except Exception:
        log.exception("task notifier failed")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _clean(text: Any, limit: int = 300) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _load(raw: Any, default: Any) -> Any:
    if raw in (None, ""):
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _row(row: Any) -> dict:
    return {
        "task_id": row["task_id"],
        "title": row["title"],
        "origin": row["origin"],
        "target": row["target"],
        "status": row["status"],
        "priority": row["priority"],
        "permissions": _load(row["permissions"], []),
        "plan": _load(row["plan"], []),
        "progress": row["progress"],
        "checkpoints": _load(row["checkpoints"], []),
        "attempts": row["attempts"],
        "result": _load(row["result"], None),
        "error": row["error"] or "",
        "cancel_requested": bool(row["cancel_requested"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _get(task_id: str) -> Optional[dict]:
    with db.cursor() as c:
        row = c.execute("SELECT * FROM hub_tasks WHERE task_id=?",
                        (_clean(task_id, 64),)).fetchone()
    return _row(row) if row else None


def _require(task_id: str) -> dict:
    task = _get(task_id)
    if task is None:
        raise ValueError("Unknown task.")
    return task


def _target_ok(target: str) -> bool:
    if not target:
        return False
    if target.lower() in ("local", "laptop"):
        return True
    owner_gateway.ensure_defaults()
    if not cfg.OWNER_REQUIRE_TRUSTED:
        return True
    return owner_gateway.is_trusted(target)


def _event(task_id: str, kind: str, message: str = "",
           progress: Optional[int] = None) -> None:
    with db.cursor() as c:
        c.execute("INSERT INTO hub_task_events (task_id, kind, message, progress,"
                  " created_at) VALUES (?,?,?,?,?)",
                  (task_id, _clean(kind, 32), _clean(message, 500), progress, _now()))
        keep = max(10, int(cfg.TASK_MAX_EVENTS))
        c.execute(
            "DELETE FROM hub_task_events WHERE task_id=? AND id NOT IN"
            " (SELECT id FROM hub_task_events WHERE task_id=? ORDER BY id DESC LIMIT ?)",
            (task_id, task_id, keep))


def create(title: str, origin: str = "", target: str = "", priority: int = 2,
           permissions: Any = None, plan: Any = None) -> dict:
    if not cfg.DEVICE_HUB_ENABLED:
        raise PermissionError("The task engine is disabled (DEVICE_HUB_ENABLED=false).")
    label = _clean(title, 200)
    if not label:
        raise ValueError("A task title is required.")
    origin = _clean(origin, 80) or cfg.LOCAL_DEVICE_NAME
    target = _clean(target, 80) or cfg.LOCAL_DEVICE_NAME
    if not _target_ok(target):
        raise PermissionError("Tasks can only target the owner's trusted devices.")
    perms = [str(item)[:64] for item in permissions] if isinstance(permissions, list) else []
    steps = plan if isinstance(plan, list) else []
    task_id = "T" + uuid.uuid4().hex[:12]
    now = _now()
    with db.cursor() as c:
        c.execute(
            "INSERT INTO hub_tasks (task_id, title, origin, target, status,"
            " priority, permissions, plan, created_at, updated_at)"
            " VALUES (?,?,?,?,'CREATED',?,?,?,?,?)",
            (task_id, label, origin, target,
             max(0, min(int(priority or 2), 4)), _json(perms), _json(steps),
             now, now))
    _event(task_id, "created", f"created by {origin} for {target}")
    security.audit("task_created", "low", target=target,
                   detail={"task_id": task_id, "origin": origin})
    task = _require(task_id)
    _emit({"type": "hub.task", "task": task})
    return task


def transition(task_id: str, state: str, message: str = "", result: Any = None,
               error: str = "", progress: Optional[int] = None) -> dict:
    task = _require(task_id)
    wanted = (state or "").strip().upper()
    if wanted not in STATES:
        raise ValueError(f"Unknown state '{state}'.")
    if task["status"] == wanted:
        return task
    if wanted not in _TRANSITIONS.get(task["status"], set()):
        raise ValueError(f"Cannot move a task from {task['status']} to {wanted}.")
    fields: dict[str, Any] = {"status": wanted, "updated_at": _now()}
    if result is not None:
        fields["result"] = _json(result)
    if error:
        fields["error"] = _clean(error, 500)
    if progress is not None:
        fields["progress"] = max(0, min(int(progress), 100))
    if wanted == "CANCELLED":
        fields["cancel_requested"] = 1
    keys = ", ".join(f"{key}=?" for key in fields)
    with db.cursor() as c:
        c.execute(f"UPDATE hub_tasks SET {keys} WHERE task_id=?",
                  (*fields.values(), task["task_id"]))
    detail = _clean(message, 500)
    _event(task_id, "status", detail or f"{task['status']} -> {wanted}",
           progress if progress is not None else None)
    if wanted in ("FAILED", "COMPLETED", "CANCELLED"):
        security.audit(f"task_{wanted.lower()}", "low", status="ok",
                       target=task["target"], detail={"task_id": task_id})
    task = _require(task_id)
    _emit({"type": "hub.task", "task": task})
    return task


def checkpoint(task_id: str, label: str, progress: Optional[int] = None,
               data: Any = None) -> dict:
    task = _require(task_id)
    if task["status"] in TERMINAL:
        raise ValueError("This task has already finished.")
    point = {"label": _clean(label, 120), "at": _now(),
             "progress": progress, "data": data}
    points = task["checkpoints"] + [point]
    points = points[-max(5, int(cfg.TASK_MAX_CHECKPOINTS)):]
    fields: dict[str, Any] = {"checkpoints": _json(points), "updated_at": _now()}
    if progress is not None:
        fields["progress"] = max(0, min(int(progress), 100))
    keys = ", ".join(f"{key}=?" for key in fields)
    with db.cursor() as c:
        c.execute(f"UPDATE hub_tasks SET {keys} WHERE task_id=?", 
                  (*fields.values(), task["task_id"]))
    _event(task_id, "checkpoint", point["label"],
           progress if progress is not None else None)
    task = _require(task_id)
    _emit({"type": "hub.task", "task": task})
    return task


def set_plan(task_id: str, steps: Any) -> dict:
    task = _require(task_id)
    if task["status"] in TERMINAL:
        raise ValueError("This task has already finished.")
    steps = steps if isinstance(steps, list) else []
    clean = [_clean(step, 300) if not isinstance(step, dict) else step
             for step in steps][:50]
    with db.cursor() as c:
        c.execute("UPDATE hub_tasks SET plan=?, updated_at=? WHERE task_id=?",
                  (_json(clean), _now(), task["task_id"]))
    _event(task_id, "plan", f"plan updated with {len(clean)} step(s)")
    task = _require(task_id)
    _emit({"type": "hub.task", "task": task})
    return task


def cancel(task_id: str, reason: str = "") -> dict:
    task = _require(task_id)
    if task["status"] in TERMINAL:
        return task
    return transition(task_id, "CANCELLED", message=reason or "cancelled by owner",
                      error=reason or "cancelled")


def pause(task_id: str, reason: str = "") -> dict:
    return transition(task_id, "PAUSED", message=reason or "paused")


def resume(task_id: str) -> dict:
    return transition(task_id, "RUNNING", message="resumed from the last checkpoint")


def retry(task_id: str) -> dict:
    task = _require(task_id)
    if task["status"] != "FAILED":
        raise ValueError("Only failed tasks can be retried.")
    with db.cursor() as c:
        c.execute("UPDATE hub_tasks SET status='QUEUED', attempts=attempts+1,"
                  " error=NULL, cancel_requested=0, updated_at=? WHERE task_id=?",
                  (_now(), task["task_id"]))
    _event(task_id, "retry", f"retry #{task['attempts'] + 1} queued")
    security.audit("task_retried", "low", target=task["target"],
                   detail={"task_id": task_id, "attempt": task["attempts"] + 1})
    task = _require(task_id)
    _emit({"type": "hub.task", "task": task})
    return task


def reassign(task_id: str, target: str) -> dict:
    task = _require(task_id)
    if task["status"] in TERMINAL:
        raise ValueError("This task has already finished.")
    label = _clean(target, 80)
    if not _target_ok(label):
        raise PermissionError("Tasks can only target the owner's trusted devices.")
    with db.cursor() as c:
        c.execute("UPDATE hub_tasks SET target=?, updated_at=? WHERE task_id=?",
                  (label, _now(), task["task_id"]))
    _event(task_id, "reassigned", f"moved from {task['target']} to {label}")
    task = _require(task_id)
    _emit({"type": "hub.task", "task": task})
    return task


def events(task_id: str, limit: int = 100) -> list[dict]:
    _require(task_id)
    with db.cursor() as c:
        rows = c.execute(
            "SELECT * FROM hub_task_events WHERE task_id=? ORDER BY id DESC LIMIT ?",
            (task_id, max(1, min(int(limit or 100), 500)))).fetchall()
    return [{"kind": row["kind"], "message": row["message"],
             "progress": row["progress"], "created_at": row["created_at"]}
            for row in reversed(rows)]


def task(task_id: str) -> dict:
    return _require(task_id)


def tasks(status: Optional[str] = None, limit: int = 50) -> list[dict]:
    query = "SELECT * FROM hub_tasks"
    args: list[Any] = []
    if status:
        wanted = [part.strip().upper() for part in status.split(",") if part.strip()]
        wanted = [part for part in wanted if part in STATES]
        if wanted:
            query += " WHERE status IN (" + ",".join("?" for _ in wanted) + ")"
            args.extend(wanted)
    query += " ORDER BY updated_at DESC LIMIT ?"
    args.append(max(1, min(int(limit or 50), 500)))
    with db.cursor() as c:
        rows = c.execute(query, tuple(args)).fetchall()
    return [_row(row) for row in rows]


def recover() -> list[dict]:
    """Pause tasks that were mid-flight when the process stopped."""
    paused: list[dict] = []
    with db.cursor() as c:
        rows = c.execute(
            "SELECT * FROM hub_tasks WHERE status IN ('AUTHENTICATING','PLANNING',"
            "'RUNNING','VERIFYING')").fetchall()
        ids = [row["task_id"] for row in rows]
        if ids:
            c.executemany(
                "UPDATE hub_tasks SET status='PAUSED', error=?, updated_at=?"
                " WHERE task_id=?",
                [("interrupted by restart; checkpoint retained", _now(), item)
                 for item in ids])
    for item in ids:
        _event(item, "recovered", "interrupted by restart; paused at the last checkpoint")
        task_row = _require(item)
        paused.append(task_row)
        _emit({"type": "hub.task", "task": task_row})
    return paused


def status() -> dict:
    with db.cursor() as c:
        counts = {row["status"]: row["n"] for row in c.execute(
            "SELECT status, COUNT(*) AS n FROM hub_tasks GROUP BY status").fetchall()}
    active = sum(int(counts.get(state, 0))
                 for state in STATES if state not in TERMINAL)
    return {
        "tasks": {state: int(counts.get(state, 0)) for state in STATES},
        "active": active,
        "recent": tasks(limit=10),
    }
