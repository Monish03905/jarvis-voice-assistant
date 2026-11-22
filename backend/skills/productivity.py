"""Habits, focus sessions, ICS calendars and daily/weekly reports."""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import requests

import config as cfg
from backend import db
from backend.skills import security

log = logging.getLogger(__name__)


# ------------------------------------------------------------------ habits
def add_habit(name: str, cadence: str = "daily") -> str:
    try:
        db.add_habit(name, cadence)
    except ValueError:
        return "Tell me the habit to track, Sir."
    return f"Tracking habit '{name.strip()}'."


def log_habit(name: str) -> str:
    result = db.log_habit(name)
    if not result:
        return f"No habit called '{name}', Sir. Say add habit <name>."
    if result.get("already"):
        return f"'{result['name']}' is already done today. Streak {result['streak']}."
    return f"Logged '{result['name']}'. Streak: {result['streak']} day(s)."


def habits_text() -> str:
    summary = db.habit_summary()
    if not summary["habits"]:
        return "No habits tracked yet, Sir."
    today = date.today().isoformat()
    lines = []
    for habit in summary["habits"]:
        mark = "done" if habit["last_done"] == today else "pending"
        lines.append(f"- {habit['name']}: {habit['streak']} day streak ({mark})")
    return (f"Habits today: {summary['done_today']}/{summary['total']}, "
            f"best streak {summary['best_streak']}.\n" + "\n".join(lines))


# ------------------------------------------------------------------ focus
def start_focus(minutes: int = 25, label: str = "focus") -> str:
    active = db.active_focus()
    if active:
        return f"A focus session '{active['label']}' is already running, Sir."
    minutes = max(1, min(240, int(minutes or 25)))
    db.start_focus(label, minutes)
    return f"Focus timer started for {minutes} minutes on '{label}'."


def stop_focus(completed: bool = True) -> str:
    active = db.active_focus()
    if not active:
        return "No focus session is running, Sir."
    db.finish_focus(active["id"], completed)
    verb = "completed" if completed else "stopped"
    return f"Focus session '{active['label']}' {verb}."


def focus_text() -> str:
    summary = db.focus_summary(7)
    active = summary.get("active")
    line = (f"Last 7 days: {summary['completed']} sessions, "
            f"{summary['minutes']} focused minutes.")
    if active:
        line += f" Running now: {active['label']} ({active['minutes']} min)."
    return line


# ------------------------------------------------------------------ reports
def daily_report() -> str:
    today = date.today().isoformat()
    agenda = db.agenda(today)
    tasks = db.list_tasks()
    due = [task for task in tasks if task.get("due_at") and task["due_at"].startswith(today)]
    summary = db.habit_summary()
    focus = db.focus_summary(1)
    money = db.money_summary()
    lines = [f"Daily report for {datetime.now():%A %d %B}.",
             f"Events: {len(agenda['events'])}. Tasks due: {len(due)}."]
    for event in agenda["events"][:5]:
        lines.append(f"- {event['starts_at'][11:16]} {event['title']}")
    for task in due[:5]:
        lines.append(f"- Task: {task['title']}")
    lines.append(f"Habits: {summary['done_today']}/{summary['total']} done.")
    lines.append(f"Focus today: {focus['minutes']} minutes in {focus['completed']} session(s).")
    lines.append(f"Money this month: spent {money['spent']:.0f}, balance {money['balance']:.0f}.")
    return "\n".join(lines)


def weekly_report() -> str:
    cutoff = (datetime.now() - timedelta(days=7)).isoformat(timespec="seconds")
    events = [event for event in db.list_events(limit=200) if event["starts_at"] >= cutoff]
    focus = db.focus_summary(7)
    habits = db.habit_summary()
    tasks = db.list_tasks(include_done=True)
    done = [task for task in tasks if task.get("completed_at") and task["completed_at"] >= cutoff]
    lines = [
        "Weekly report.",
        f"Upcoming events booked: {len(events)}.",
        f"Tasks completed this week: {len(done)}.",
        f"Focus: {focus['minutes']} minutes across {focus['completed']} sessions.",
        f"Habits: {habits['done_today']}/{habits['total']} today, best streak {habits['best_streak']}.",
    ]
    if focus["recent"]:
        labels = ", ".join(item["label"] for item in focus["recent"][:5])
        lines.append(f"Recent focus labels: {labels}.")
    return "\n".join(lines)


# ------------------------------------------------------------------ ICS
def _escape(text: str) -> str:
    return (text or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _unfold(text: str) -> list[str]:
    lines = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        if raw.startswith((" ", "\t")) and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    return lines


def export_calendar(path: str = "") -> str:
    events = db.list_events(limit=1000)
    tasks = [task for task in db.list_tasks() if task.get("due_at")]
    stamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    rows = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//JARVIS//EN",
        "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
    ]
    for index, event in enumerate(events, start=1):
        start = event["starts_at"].replace("-", "").replace(":", "")
        if len(start) == 13:
            start += "00"
        rows += [
            "BEGIN:VEVENT",
            f"UID:jarvis-event-{event['id']}@local",
            f"DTSTAMP:{stamp}",
            f"DTSTART:{start}",
        ]
        if event.get("ends_at"):
            end = event["ends_at"].replace("-", "").replace(":", "")
            rows.append(f"DTEND:{end}")
        rows.append(f"SUMMARY:{_escape(event['title'])}")
        if event.get("location"):
            rows.append(f"LOCATION:{_escape(event['location'])}")
        if event.get("notes"):
            rows.append(f"DESCRIPTION:{_escape(event['notes'])}")
        rows.append("END:VEVENT")
    for index, task in enumerate(tasks, start=1):
        day = task["due_at"][:10].replace("-", "")
        rows += [
            "BEGIN:VEVENT",
            f"UID:jarvis-task-{task['id']}@local",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{day}",
            f"SUMMARY:{_escape('Task: ' + task['title'])}",
            "END:VEVENT",
        ]
    rows.append("END:VCALENDAR")
    target = Path(path) if path else Path(cfg.DATA_DIR) / "exports" / "jarvis-calendar.ics"
    target = security.safe_path(str(target))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\r\n".join(rows) + "\r\n", encoding="utf-8")
    return f"Exported {len(events)} events and {len(tasks)} tasks to {target}."


def _parse_time(value: str) -> tuple[str, int]:
    clean = value.split(":", 1)[-1].strip()
    if clean.endswith("Z"):
        clean = clean[:-1]
    if "T" in clean:
        base = clean[:15]
        try:
            local = datetime.strptime(base, "%Y%m%dT%H%M%S")
        except ValueError:
            local = datetime.strptime(base[:13], "%Y%m%dT%H%M")
        return local.isoformat(timespec="minutes"), 0
    try:
        day = datetime.strptime(clean[:8], "%Y%m%d")
        return day.date().isoformat(), 1
    except ValueError:
        return "", 0


def _read_source(source: str) -> str:
    if source.lower().startswith(("http://", "https://")):
        response = requests.get(source, timeout=30)
        response.raise_for_status()
        return response.text[:5_000_000]
    resolved = security.safe_path(source)
    return resolved.read_text(encoding="utf-8", errors="replace")[:5_000_000]


def _import_text(text: str, fallback_source: str) -> int:
    imported = 0
    event: dict | None = None
    for line in _unfold(text):
        upper = line.upper()
        if upper.startswith("BEGIN:VEVENT"):
            event = {}
            continue
        if upper.startswith("END:VEVENT"):
            if event and event.get("start") and event.get("title"):
                uid = event.get("uid") or f"{fallback_source}:{event['title']}:{event['start']}"
                db.add_event(
                    event["title"], event["start"], event.get("end"),
                    event.get("location"), event.get("notes"),
                    source="ics", external_id=uid[:200],
                    all_day=event.get("all_day", 0),
                )
                imported += 1
            event = None
            continue
        if event is None or ":" not in line:
            continue
        key, value = line.split(":", 1)
        name = key.split(";", 1)[0].upper()
        if name == "SUMMARY":
            event["title"] = value.replace("\\,", ",").replace("\\;", ";").replace("\\n", " ")
        elif name == "DTSTART":
            event["start"], event["all_day"] = _parse_time(line)
        elif name == "DTEND":
            event["end"], _ = _parse_time(line)
        elif name == "LOCATION":
            event["location"] = value[:300]
        elif name == "DESCRIPTION":
            event["notes"] = value[:1000]
        elif name == "UID":
            event["uid"] = value.strip()
    return imported


def import_calendar(source: str = "") -> str:
    sources: list[str] = []
    if source:
        sources.append(source)
    if cfg.CALENDAR_ICS_URL:
        sources.append(cfg.CALENDAR_ICS_URL)
    for item in (cfg.CALENDAR_ICS_PATHS or "").split(";"):
        if item.strip():
            sources.append(item.strip())
    if not sources:
        return ("No calendar source given, Sir. Pass an .ics path or set "
                "CALENDAR_ICS_URL / CALENDAR_ICS_PATHS.")
    total = 0
    errors = []
    for item in sources:
        try:
            total += _import_text(_read_source(item), item)
        except Exception as exc:
            errors.append(f"{item}: {exc}")
    message = f"Imported {total} calendar events."
    if errors:
        message += " Problems: " + "; ".join(errors[:3])
    return message
