"""Background scheduler for one-off and recurring JARVIS goals."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta
from typing import Awaitable, Callable

import config as cfg
from backend import db
from backend.skills import tasks

log = logging.getLogger(__name__)

Runner = Callable[[str], Awaitable[str]]
Emitter = Callable[[dict], Awaitable[object]]


def _repeat_seconds(text: str) -> int:
    t = (text or "").lower()
    if re.search(r"\b(?:every day|daily|each day)\b", t):
        return 86400
    if re.search(r"\b(?:every hour|hourly)\b", t):
        return 3600
    match = re.search(r"every\s+(\d+)\s*(minute|min|hour|day)", t)
    if match:
        value = int(match.group(1))
        unit = match.group(2)
        if unit.startswith("min"):
            return value * 60
        if unit.startswith("hour"):
            return value * 3600
        return value * 86400
    return 0


def _daily_target(base: datetime, hour: int, minute: int = 0) -> datetime:
    target = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return target if target > base else target + timedelta(days=1)


def when_to_iso(when: str, base: datetime | None = None) -> tuple[str | None, int, str]:
    """Return (run_at, repeat_seconds, error)."""
    when = (when or "").strip()
    base = base or datetime.now()
    repeat = _repeat_seconds(when)
    if not when:
        if repeat:
            return (base + timedelta(seconds=repeat)).isoformat(timespec="minutes"), repeat, ""
        return None, 0, "Tell me when to run it."
    daily = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", when, re.IGNORECASE)
    if repeat == 86400 and daily:
        hour = int(daily.group(1))
        minute = int(daily.group(2) or 0)
        suffix = (daily.group(3) or "").lower()
        if suffix == "pm" and hour < 12:
            hour += 12
        if suffix == "am" and hour == 12:
            hour = 0
        if 0 <= hour <= 23:
            return _daily_target(base, hour, minute).isoformat(timespec="minutes"), repeat, ""
    parsed = tasks.parse_when(when, base)
    if not parsed:
        return None, repeat, f"I could not understand the time in '{when}'."
    if repeat and len(parsed) == 16:
        parsed += ":00"
    return parsed, repeat, ""


class Scheduler:
    def __init__(self, runner: Runner, emit: Emitter):
        self.runner = runner
        self.emit = emit
        self.task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        if not cfg.SCHEDULER_ENABLED or self.task:
            return
        self._stop.clear()
        self.task = asyncio.create_task(self._loop(), name="jarvis-scheduler")
        log.info("scheduler started")

    async def stop(self) -> None:
        self._stop.set()
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):
                pass
            self.task = None

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                for job in db.due_jobs():
                    if self._stop.is_set():
                        break
                    if db.claim_job(job["id"]):
                        await self._run(job)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("scheduler tick failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=20)
            except asyncio.TimeoutError:
                pass

    async def _run(self, job: dict) -> None:
        job = dict(job)
        if job.get("cancel_requested"):
            db.finish_job(job["id"], "cancelled")
            return
        await self.emit({"type": "job", "status": "running", "id": job["id"],
                         "goal": job["goal"]})
        reply = ""
        try:
            reply = await asyncio.wait_for(self.runner(job["goal"]), timeout=cfg.PLAN_TIMEOUT_SECONDS)
            ok = not str(reply).lower().startswith(
                ("i could not", "i cannot", "i need your confirmation", "no safe")
            )
        except asyncio.TimeoutError:
            reply = "The scheduled job timed out."
            ok = False
        except Exception as exc:
            log.exception("scheduled job %s failed", job["id"])
            reply = str(exc)
            ok = False
        repeat = int(job.get("repeat_seconds") or 0)
        if repeat and ok:
            next_run = (datetime.now() + timedelta(seconds=repeat)).isoformat(timespec="minutes")
            db.finish_job(job["id"], "pending", next_run=next_run)
        else:
            db.finish_job(job["id"], "done" if ok else "failed",
                          error=None if ok else str(reply)[:500])
        await self.emit({"type": "job", "status": "done" if ok else "failed",
                         "id": job["id"], "goal": job["goal"],
                         "message": str(reply)[:400]})


def schedule(goal: str, when: str = "", repeat_seconds: int | None = None) -> dict:
    goal = (goal or "").strip()
    if not goal:
        return {"ok": False, "error": "Tell me what to run."}
    run_at, repeat, error = when_to_iso(when)
    if error:
        return {"ok": False, "error": error}
    if repeat_seconds is not None:
        repeat = max(0, int(repeat_seconds))
    job_id = db.add_job(goal, run_at, repeat)
    return {"ok": True, "id": job_id, "goal": goal, "run_at": run_at,
            "repeat_seconds": repeat}


def describe_jobs(limit: int = 10) -> str:
    jobs = db.list_jobs(limit)
    if not jobs:
        return "Nothing is scheduled, Sir."
    lines = []
    for job in jobs[:8]:
        repeat = ""
        if job["repeat_seconds"]:
            repeat = f", every {job['repeat_seconds'] // 60} min"
        lines.append(f"{job['id']}: {job['goal']} ({job['status']}{repeat})")
    return "Scheduled: " + "; ".join(lines) + "."
