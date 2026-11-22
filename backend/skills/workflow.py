"""Record and replay short action workflows ("routines")."""

from __future__ import annotations

import logging
import re
import threading
import time

from backend import db

log = logging.getLogger(__name__)

_SKIP = {
    "workflow_start", "workflow_stop", "list_workflows", "run_workflow",
    "delete_workflow", "plan", "run_plan", "chat", "remember", "recall",
}
_LOCK = threading.RLock()
_recording: dict | None = None
_replaying = False


def start(name: str) -> str:
    global _recording
    clean = re.sub(r"[^A-Za-z0-9 _-]", "", (name or "").strip())[:80]
    if not clean:
        return "Give the workflow a name first, Sir."
    with _LOCK:
        if _recording:
            return f"Already recording '{_recording['name']}'. Say stop recording first."
        _recording = {"name": clean, "started": time.time(), "events": []}
    return f"Recording '{clean}'. Do what you want me to repeat, then say stop recording."


def stop() -> str:
    global _recording
    with _LOCK:
        if not _recording:
            return "I am not recording anything, Sir."
        name = _recording["name"]
        events = [event for event in _recording["events"] if event.get("action") not in _SKIP]
        duration = time.time() - _recording["started"]
        _recording = None
    if not events:
        return "I did not see any actions to save, Sir."
    db.save_workflow(name, events, duration)
    names = ", ".join(event["action"] for event in events)
    return f"Saved '{name}' with {len(events)} steps: {names}."


def cancel() -> str:
    global _recording
    with _LOCK:
        _recording = None
    return "Recording cancelled, Sir."


def recording() -> dict | None:
    return _recording


def capture(action: str, params: dict) -> None:
    """Called for every executed action while recording (replay is ignored)."""
    if not _recording or _replaying or action in _SKIP:
        return
    with _LOCK:
        if _recording is not None:
            _recording["events"].append({
                "action": action,
                "parameters": dict(params or {}),
                "at": round(time.time() - _recording["started"], 2),
            })


def set_replaying(value: bool) -> None:
    global _replaying
    _replaying = bool(value)


def steps(name: str) -> list[dict]:
    record = db.get_workflow((name or "").strip())
    if not record:
        return []
    return [
        {"action": event.get("action", ""), "parameters": event.get("parameters", {}), "say": ""}
        for event in record["events"]
        if event.get("action")
    ]


def describe() -> str:
    items = db.list_workflows()
    if not items:
        return "No workflows recorded yet, Sir. Say record workflow <name>."
    return "Workflows:\n" + "\n".join(
        f"- {item['name']} ({item['steps']} steps)" for item in items[:20]
    )


def remove(name: str) -> str:
    return f"Deleted '{name}'." if db.delete_workflow((name or "").strip()) else "No such workflow, Sir."
