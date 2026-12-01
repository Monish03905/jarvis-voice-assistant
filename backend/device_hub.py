"""Secure device hub: registry, command queue and delivery for paired clients.

The database is the source of truth. The WebSocket only speeds delivery up:
commands are queued per device, survive disconnects, expire after a TTL, and
are finished exactly once through idempotent acknowledgements. Only devices
on the owner's trusted allowlist can register or receive commands.

The hub never executes anything itself. A command is delivered to the target
device's client, which performs the action locally after its own authorization
gateway check, then reports the verifiable result back here.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

import config as cfg
from backend import db, owner_gateway
from backend.skills import security

log = logging.getLogger(__name__)

Notifier = Callable[[dict], None]
_notifier: Optional[Notifier] = None

COMMAND_STATES = ("queued", "delivered", "acknowledged", "done", "failed",
                  "expired", "cancelled")
ACTIVE_STATES = ("queued", "delivered", "acknowledged")
TERMINAL_STATES = ("done", "failed", "expired", "cancelled")

_DEVICE_KINDS = {"phone", "laptop", "tablet", "watch", "desktop"}


def set_notifier(fn: Optional[Notifier]) -> None:
    global _notifier
    _notifier = fn


def _emit(payload: dict) -> None:
    if _notifier is None:
        return
    try:
        _notifier(payload)
    except Exception:  # a dead HUD must not break delivery
        log.exception("hub notifier failed")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _clean(text: Any, limit: int = 120) -> str:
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


# ------------------------------------------------------------------ registry
def _trusted_kind(name: str) -> Optional[str]:
    owner_gateway.ensure_defaults()
    key = owner_gateway.normalize(name)
    for item in owner_gateway.trusted():
        if item["key"] == key:
            return item.get("kind") or "phone"
    return None


def _device_row(row: Any) -> dict:
    return {
        "name": row["name"],
        "kind": row["kind"],
        "capabilities": _load(row["capabilities"], []),
        "status": row["status"],
        "platform": row["platform"] or "",
        "app_version": row["app_version"] or "",
        "last_seen": row["last_seen"],
        "connected_at": row["connected_at"],
    }


def _ensure_row(name: str, kind: str = "phone") -> None:
    with db.cursor() as c:
        c.execute(
            "INSERT OR IGNORE INTO hub_devices (name, kind, status) VALUES (?, ?, 'offline')",
            (name, kind if kind in _DEVICE_KINDS else "phone"),
        )


def register(name: str, kind: str = "", capabilities: Any = None,
             platform: str = "", version: str = "") -> dict:
    """A paired client announced itself; mark it online and store capabilities."""
    if not cfg.DEVICE_HUB_ENABLED:
        raise PermissionError("The device hub is disabled (DEVICE_HUB_ENABLED=false).")
    label = _clean(name, 80)
    if not label:
        raise ValueError("A device name is required.")
    trusted_kind = _trusted_kind(label)
    if trusted_kind is None:
        security.audit("hub_register_denied", "high", status="denied",
                       target=label, channel="hub")
        raise PermissionError("This device is not in the owner's trusted list.")
    kind = (kind or trusted_kind).lower()
    if kind not in _DEVICE_KINDS:
        kind = trusted_kind
    caps = capabilities if isinstance(capabilities, list) else []
    caps = [str(item)[:64] for item in caps][:50]
    now = _now()
    with db.cursor() as c:
        c.execute(
            "INSERT INTO hub_devices (name, kind, capabilities, status, platform,"
            " app_version, last_seen, connected_at) VALUES (?,?,?,?,?,?,?,?)"
            " ON CONFLICT(name) DO UPDATE SET kind=excluded.kind,"
            " capabilities=excluded.capabilities, status='online',"
            " platform=excluded.platform, app_version=excluded.app_version,"
            " last_seen=excluded.last_seen, connected_at=excluded.connected_at",
            (label, kind, _json(caps), "online", platform[:80], version[:40],
             now, now),
        )
    security.audit("hub_register", "low", target=label, channel="hub",
                   detail={"kind": kind, "capabilities": caps[:20]})
    device = self_device(label)
    _emit({"type": "hub.device", "device": device})
    return device


def heartbeat(name: str) -> dict:
    label = _clean(name, 80)
    with db.cursor() as c:
        row = c.execute("SELECT * FROM hub_devices WHERE name=?", (label,)).fetchone()
        if row is None:
            raise ValueError(f"Unknown device '{label}'.")
        now = _now()
        c.execute("UPDATE hub_devices SET status='online', last_seen=? WHERE name=?",
                  (now, label))
        row = c.execute("SELECT * FROM hub_devices WHERE name=?", (label,)).fetchone()
    device = _device_row(row)
    _emit({"type": "hub.device", "device": device})
    return device


def offline(name: str) -> None:
    label = _clean(name, 80)
    with db.cursor() as c:
        c.execute("UPDATE hub_devices SET status='offline' WHERE name=?", (label,))
        row = c.execute("SELECT * FROM hub_devices WHERE name=?", (label,)).fetchone()
    if row is not None and _trusted_kind(label) is not None:
        _emit({"type": "hub.device", "device": _device_row(row)})


def sweep(now: Optional[datetime] = None) -> int:
    """Mark silent devices offline and expire stale commands. Returns count."""
    moment = now or datetime.now()
    cutoff = (moment - timedelta(seconds=cfg.HUB_HEARTBEAT_TIMEOUT)).isoformat(timespec="seconds")
    with db.cursor() as c:
        c.execute("UPDATE hub_devices SET status='offline' WHERE status='online'"
                  " AND (last_seen IS NULL OR last_seen < ?)", (cutoff,))
    return expire(moment)


def self_device(name: str) -> dict:
    with db.cursor() as c:
        row = c.execute("SELECT * FROM hub_devices WHERE name=?", (_clean(name, 80),)).fetchone()
    if row is None:
        raise ValueError(f"Unknown device '{name}'.")
    return _device_row(row)


def devices() -> list[dict]:
    """Trusted devices merged with live hub state and pending counts."""
    owner_gateway.ensure_defaults()
    with db.cursor() as c:
        rows = {row["name"]: _device_row(row)
                for row in c.execute("SELECT * FROM hub_devices").fetchall()}
        pending = {row["device"]: row["n"] for row in c.execute(
            "SELECT device, COUNT(*) AS n FROM hub_commands WHERE state IN"
            " ('queued','delivered','acknowledged') GROUP BY device").fetchall()}
    items: list[dict] = []
    for item in owner_gateway.trusted():
        label = item["label"]
        live = rows.get(label) or {
            "name": label, "kind": item.get("kind") or "phone",
            "capabilities": [], "status": "offline", "platform": "",
            "app_version": "", "last_seen": None, "connected_at": None,
        }
        items.append({**live, "trusted": True,
                      "online": live["status"] == "online",
                      "pending": int(pending.get(label, 0))})
    for label, live in rows.items():
        if not any(live["name"] == item["label"] for item in owner_gateway.trusted()):
            items.append({**live, "trusted": False, "online": live["status"] == "online",
                          "pending": int(pending.get(label, 0))})
    return items


# ------------------------------------------------------------------ commands
def _command_row(row: Any) -> dict:
    return {
        "command_id": row["command_id"],
        "device": row["device"],
        "action": row["action"],
        "params": _load(row["params"], {}),
        "state": row["state"],
        "risk": row["risk"],
        "requested_by": row["requested_by"],
        "idempotency_key": row["idempotency_key"],
        "attempts": row["attempts"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "delivered_at": row["delivered_at"],
        "acked_at": row["acked_at"],
        "finished_at": row["finished_at"],
        "result": _load(row["result"], None),
        "error": row["error"] or "",
    }


def _get(command_id: str) -> Optional[dict]:
    with db.cursor() as c:
        row = c.execute("SELECT * FROM hub_commands WHERE command_id=?",
                        (_clean(command_id, 64),)).fetchone()
    return _command_row(row) if row else None


def _set_state(command_id: str, **fields: Any) -> None:
    if not fields:
        return
    keys = ", ".join(f"{key}=?" for key in fields)
    with db.cursor() as c:
        c.execute(f"UPDATE hub_commands SET {keys} WHERE command_id=?",
                  (*fields.values(), command_id))


def send(device: str, action: str, params: Any = None, ttl: Optional[int] = None,
         idempotency_key: Optional[str] = None, requested_by: str = "owner",
         risk: str = "low") -> dict:
    """Queue an authorized command for a trusted device.

    Callers authorize first (owner gateway); this function only enforces the
    trusted-device allowlist, queue limits, TTL and idempotency.
    """
    if not cfg.DEVICE_HUB_ENABLED:
        raise PermissionError("The device hub is disabled (DEVICE_HUB_ENABLED=false).")
    label = _clean(device, 80)
    verb = _clean(action, 120)
    if not label or not verb:
        raise ValueError("A device and an action are required.")
    trusted_kind = _trusted_kind(label)
    if trusted_kind is None:
        security.audit("hub_command_denied", "high", status="denied",
                       target=label, channel="hub", detail={"action": verb})
        raise PermissionError("Commands are only accepted for trusted devices.")
    payload = params if params is None else params
    if not isinstance(payload, dict):
        payload = {"value": payload}
    if len(_json(payload)) > 64 * 1024:
        raise ValueError("Command parameters are too large.")
    key = _clean(idempotency_key, 120) or None
    if key:
        with db.cursor() as c:
            row = c.execute("SELECT * FROM hub_commands WHERE idempotency_key=?",
                            (key,)).fetchone()
        if row:
            return {**_command_row(row), "duplicate": True}
    expire()
    with db.cursor() as c:
        pending = c.execute(
            "SELECT COUNT(*) FROM hub_commands WHERE device=? AND state IN"
            " ('queued','delivered','acknowledged')", (label,)).fetchone()[0]
    if pending >= cfg.HUB_MAX_PENDING:
        raise ValueError(f"{label} already has {pending} pending commands; wait for results.")
    seconds = max(30, int(ttl or cfg.HUB_COMMAND_TTL))
    now = datetime.now()
    command_id = uuid.uuid4().hex
    _ensure_row(label, trusted_kind)
    with db.cursor() as c:
        c.execute(
            "INSERT INTO hub_commands (command_id, device, action, params, state,"
            " risk, requested_by, idempotency_key, created_at, expires_at)"
            " VALUES (?,?,?,?,'queued',?,?,?,?,?)",
            (command_id, label, verb, _json(payload),
             risk if risk in ("low", "medium", "high") else "low",
             _clean(requested_by, 40), key, _iso(now),
             _iso(now + timedelta(seconds=seconds))),
        )
    security.audit("hub_command_sent", risk, target=label, channel="hub",
                   detail={"action": verb, "command_id": command_id})
    command = _get(command_id)
    _emit({"type": "hub.command", "command": command})
    return command


def notify(device: str, title: str, text: str) -> dict:
    return send(device, "notify",
                {"title": _clean(title, 120), "text": _clean(text, 2000)},
                requested_by="owner", risk="low")


def expire(now: Optional[datetime] = None) -> int:
    moment = _iso(now or datetime.now())
    with db.cursor() as c:
        cur = c.execute(
            "UPDATE hub_commands SET state='expired', finished_at=?,"
            " error='expired before delivery' WHERE state IN ('queued','delivered')"
            " AND expires_at < ?", (moment, moment))
        changed = cur.rowcount
    return int(changed or 0)


def outbox(device: str) -> list[dict]:
    """Undelivered commands for a reconnecting device, oldest first."""
    label = _clean(device, 80)
    expire()
    with db.cursor() as c:
        rows = c.execute(
            "SELECT * FROM hub_commands WHERE device=? AND state IN"
            " ('queued','delivered') ORDER BY id", (label,)).fetchall()
    items: list[dict] = []
    for row in rows:
        command = _command_row(row)
        if command["state"] == "queued":
            _set_state(command["command_id"], state="delivered", delivered_at=_now(),
                       attempts=command["attempts"] + 1)
            command = _get(command["command_id"]) or command
        items.append(command)
    return items


def ack(command_id: str, device: Optional[str] = None) -> dict:
    command = _get(command_id)
    if command is None:
        raise ValueError("Unknown command.")
    if device and _clean(device, 80) != command["device"]:
        raise PermissionError("This command belongs to another device.")
    if command["state"] in TERMINAL_STATES:
        return command
    now = _now()
    fields: dict[str, Any] = {"state": "acknowledged", "acked_at": now}
    if not command["delivered_at"]:
        fields["delivered_at"] = now
    _set_state(command["command_id"], **fields)
    command = _get(command_id) or command
    _emit({"type": "hub.command", "command": command})
    return command


def finish(command_id: str, ok: bool = True, result: Any = None,
           error: str = "", device: Optional[str] = None) -> dict:
    command = _get(command_id)
    if command is None:
        raise ValueError("Unknown command.")
    if device and _clean(device, 80) != command["device"]:
        raise PermissionError("This command belongs to another device.")
    if command["state"] in TERMINAL_STATES:
        return {**command, "duplicate": True}
    now = _now()
    state = "done" if ok else "failed"
    _set_state(command["command_id"], state=state, finished_at=now,
               acked_at=command["acked_at"] or now,
               delivered_at=command["delivered_at"] or now,
               result=_json(result) if result is not None else None,
               error=_clean(error, 500))
    security.audit("hub_command_finished", "low",
                   status="ok" if ok else "failed", target=command["device"],
                   channel="hub", detail={"action": command["action"],
                                          "command_id": command["command_id"]})
    command = _get(command_id) or command
    _emit({"type": "hub.command", "command": command})
    return command


def cancel(command_id: str, reason: str = "") -> dict:
    command = _get(command_id)
    if command is None:
        raise ValueError("Unknown command.")
    if command["state"] in TERMINAL_STATES:
        return command
    _set_state(command["command_id"], state="cancelled", finished_at=_now(),
               error=_clean(reason, 200) or "cancelled")
    command = _get(command_id) or command
    _emit({"type": "hub.command", "command": command})
    return command


def command(command_id: str) -> Optional[dict]:
    return _get(command_id)


def commands(device: Optional[str] = None, state: Optional[str] = None,
             limit: int = 50) -> list[dict]:
    query = "SELECT * FROM hub_commands"
    where: list[str] = []
    args: list[Any] = []
    if device:
        where.append("device=?")
        args.append(_clean(device, 80))
    if state and state in COMMAND_STATES:
        where.append("state=?")
        args.append(state)
    if where:
        query += " WHERE " + " AND ".join(where)
    query += " ORDER BY id DESC LIMIT ?"
    args.append(max(1, min(int(limit or 50), 500)))
    with db.cursor() as c:
        rows = c.execute(query, tuple(args)).fetchall()
    return [_command_row(row) for row in rows]


def prune() -> int:
    """Keep the command log bounded; never removes active commands."""
    with db.cursor() as c:
        cur = c.execute(
            "DELETE FROM hub_commands WHERE state IN ('done','failed','expired','cancelled')"
            " AND id NOT IN (SELECT id FROM hub_commands ORDER BY id DESC LIMIT ?)",
            (cfg.HUB_MAX_COMMANDS_KEPT,))
    return int(cur.rowcount or 0)


def status() -> dict:
    sweep()
    with db.cursor() as c:
        counts = {row["state"]: row["n"] for row in c.execute(
            "SELECT state, COUNT(*) AS n FROM hub_commands GROUP BY state").fetchall()}
    items = devices()
    return {
        "enabled": cfg.DEVICE_HUB_ENABLED,
        "heartbeat_timeout": cfg.HUB_HEARTBEAT_TIMEOUT,
        "command_ttl": cfg.HUB_COMMAND_TTL,
        "devices": items,
        "online": sum(1 for item in items if item["online"]),
        "pending": sum(int(counts.get(state, 0)) for state in ACTIVE_STATES),
        "commands": {state: int(counts.get(state, 0)) for state in COMMAND_STATES},
        "recent": commands(limit=10),
    }
