"""Validated DAG execution with retries, timeouts, cancellation and resume."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Awaitable, Callable

import config as cfg
from backend import db
from backend.skills import planner, security

log = logging.getLogger(__name__)

Runner = Callable[[str, dict], Awaitable[str]]
Emitter = Callable[[dict], Awaitable[Any]]


def _deps(raw: dict) -> list[str]:
    value = raw.get("depends_on") or raw.get("after") or []
    if isinstance(value, str):
        value = [part.strip() for part in re.split(r"[,;]", value) if part.strip()]
    return [str(item) for item in value if str(item)]


def validate(raw_steps: list[dict]) -> tuple[list[dict], str]:
    """Normalise ids/dependencies, drop unsafe actions and reject cycles."""
    prepared: list[dict] = []
    declared_deps = any(_deps(raw) for raw in raw_steps or [] if isinstance(raw, dict))
    for index, raw in enumerate(raw_steps or []):
        if not isinstance(raw, dict):
            continue
        action = str(raw.get("action", "")).strip()
        if action not in planner.PLANNABLE:
            continue
        params = raw.get("parameters") or raw.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        step_id = str(raw.get("id") or f"s{index + 1}")
        step = {
            "id": step_id,
            "action": action,
            "parameters": params,
            "depends_on": _deps(raw),
            "retries": max(0, min(int(raw.get("retries", cfg.STEP_MAX_RETRIES) or 0), 3)),
            "timeout": max(5, min(int(raw.get("timeout", cfg.STEP_TIMEOUT_SECONDS) or 60), 600)),
            "say": str(raw.get("say") or "").strip(),
            "status": "pending",
            "result": "",
        }
        prepared.append(step)
        if len(prepared) >= planner.MAX_STEPS:
            break
    if not prepared:
        return [], "No safe steps were available."
    ids = {step["id"] for step in prepared}
    for step in prepared:
        step["depends_on"] = [dep for dep in step["depends_on"] if dep in ids]
    if not declared_deps:
        for previous, step in zip(prepared, prepared[1:]):
            step["depends_on"] = [previous["id"]]
    # Kahn's algorithm detects dependency cycles before anything runs.
    remaining = {step["id"]: set(step["depends_on"]) for step in prepared}
    ordered = []
    while remaining:
        ready = [step_id for step_id, deps in remaining.items() if not deps]
        if not ready:
            bad = ", ".join(sorted(remaining))
            return [], f"The plan has a dependency cycle around {bad}."
        for step_id in ready:
            ordered.append(step_id)
            remaining.pop(step_id)
        for deps in remaining.values():
            deps.difference_update(ready)
    order = {step_id: index for index, step_id in enumerate(ordered)}
    prepared.sort(key=lambda step: order.get(step["id"], 999))
    return prepared, ""


def plan_goal(goal: str, history: list[dict] | None = None) -> tuple[list[dict], str]:
    steps, note = planner.make_plan(goal, history)
    if not steps:
        return [], note
    prepared, error = validate(steps)
    return (prepared, note) if prepared else ([], error or note)


def needs_authorization(steps: list[dict]) -> bool:
    return any(
        security.needs_explicit_authorization(
            str(step.get("action", "")), step.get("parameters") or {}
        )
        for step in steps
    )


def _ok(result: str) -> bool:
    return not str(result).lower().startswith(("i could not", "i cannot", "that action"))


class DagRun:
    def __init__(self, goal: str, steps: list[dict], plan_id: int | None = None):
        self.goal = goal
        self.steps = [dict(step) for step in steps]
        for index, step in enumerate(self.steps):
            step.setdefault("id", f"s{index + 1}")
            step.setdefault("depends_on", [])
            step.setdefault("retries", cfg.STEP_MAX_RETRIES)
            step.setdefault("timeout", cfg.STEP_TIMEOUT_SECONDS)
            step["status"] = step.get("status") or "pending"
            step["result"] = step.get("result") or ""
        self.by_id = {step["id"]: step for step in self.steps}
        self.id = plan_id or db.add_plan(goal, self.steps, status="running")
        db.update_plan_state(self.id, self.steps, status="running", cancel_requested=False)

    def _index(self, step_id: str) -> int:
        return next((i for i, step in enumerate(self.steps) if step["id"] == step_id), -1)

    def _persist(self, status: str | None = None, error: str | None = None) -> None:
        db.update_plan_state(self.id, self.steps, status=status, error=error)

    def _stopped(self) -> tuple[bool, str]:
        if security.halted():
            return True, "stopped"
        if db.plan_cancel_requested(self.id):
            return True, "cancelled"
        return False, ""

    async def run(self, run_action: Runner, emit: Emitter) -> dict:
        await emit({"type": "plan", "status": "running", "id": self.id,
                    "goal": self.goal, "steps": self.steps})
        started = time.time()
        failed: list[str] = []
        while True:
            stop, reason = self._stopped()
            if stop:
                for step in self.steps:
                    if step["status"] == "pending":
                        step["status"] = "skipped"
                self._persist(status=reason)
                await emit({"type": "plan", "status": reason, "id": self.id,
                            "goal": self.goal, "steps": self.steps})
                return {"id": self.id, "status": reason, "steps": self.steps,
                        "done": sum(s["status"] == "done" for s in self.steps),
                        "failed": failed, "seconds": round(time.time() - started, 1)}
            pending = [step for step in self.steps if step["status"] == "pending"]
            if not pending:
                break
            ready = [
                step for step in pending
                if all(
                    self.by_id.get(dep, {}).get("status") == "done"
                    for dep in step["depends_on"]
                )
            ]
            blocked = [
                step for step in pending
                if any(self.by_id.get(dep, {}).get("status") in ("failed", "skipped")
                       for dep in step["depends_on"])
            ]
            if blocked:
                for step in blocked:
                    step["status"] = "skipped"
                    step["result"] = "An earlier step failed."
                self._persist()
                await emit({"type": "plan", "status": "running", "id": self.id,
                            "goal": self.goal, "steps": self.steps})
            if not ready:
                if not blocked:
                    break
                continue

            batch = ready[:cfg.MAX_PARALLEL_STEPS]
            for step in batch:
                step["status"] = "running"
                await emit({"type": "plan", "status": "step", "id": self.id,
                            "goal": self.goal, "index": self._index(step["id"]),
                            "current": step["id"], "steps": self.steps})

            async def execute(step: dict) -> tuple[dict, str]:
                attempts = int(step.get("retries", 0)) + 1
                result = ""
                for attempt in range(attempts):
                    stop, reason = self._stopped()
                    if stop:
                        return step, "Stopped on your order."
                    try:
                        result = await asyncio.wait_for(
                            run_action(step["action"], step["parameters"]),
                            timeout=step.get("timeout", cfg.STEP_TIMEOUT_SECONDS),
                        )
                    except asyncio.TimeoutError:
                        result = f"{step['action']} timed out."
                    except Exception as exc:
                        log.warning("DAG step %s failed: %s", step["id"], exc)
                        result = f"I could not run {step['action']}. {exc}"
                    if _ok(result):
                        return step, str(result)
                    if attempt + 1 < attempts:
                        await asyncio.sleep(min(1.5 * (attempt + 1), 4))
                return step, str(result)

            outcomes = await asyncio.gather(*(execute(step) for step in batch))
            for step, result in outcomes:
                stop, reason = self._stopped()
                if stop:
                    step["status"] = "skipped"
                    step["result"] = "Stopped."
                else:
                    step["status"] = "done" if _ok(result) else "failed"
                    step["result"] = result[:1200]
                    if step["status"] == "failed":
                        failed.append(step["id"])
            self._persist()
            await emit({"type": "plan", "status": "running", "id": self.id,
                        "goal": self.goal, "steps": self.steps})

        status = "failed" if failed else "done"
        done = sum(1 for step in self.steps if step["status"] == "done")
        error = f"{len(failed)} step(s) failed: {', '.join(failed)}" if failed else None
        self._persist(status=status, error=error)
        await emit({"type": "plan", "status": status, "id": self.id,
                    "goal": self.goal, "steps": self.steps})
        return {
            "id": self.id,
            "status": status,
            "steps": self.steps,
            "done": done,
            "failed": failed,
            "seconds": round(time.time() - started, 1),
        }

    def summary(self, outcome: dict) -> str:
        done = outcome.get("done", 0)
        total = len(self.steps)
        last = next((step["result"] for step in reversed(self.steps)
                     if step["result"]), "")
        if outcome["status"] == "done":
            return f"Plan complete, Sir. {done} of {total} steps done. {last}".strip()
        if outcome["status"] == "stopped":
            return f"Stopped, Sir. {done} of {total} steps completed."
        if outcome["status"] == "cancelled":
            return f"Plan cancelled, Sir. {done} of {total} steps completed."
        return f"The plan failed after {done} of {total} steps, Sir. {last}".strip()


async def execute(goal: str, steps: list[dict] | None, run_action: Runner,
                  emit: Emitter) -> tuple[str, dict | None]:
    if steps is None:
        steps, note = plan_goal(goal)
        if not steps:
            return note, None
    prepared, error = validate(steps)
    if not prepared:
        return error or "I could not build a safe plan, Sir.", None
    run = DagRun(goal, prepared)
    outcome = await run.run(run_action, emit)
    return run.summary(outcome), outcome


async def resume(plan_id: int, run_action: Runner, emit: Emitter) -> tuple[str, dict | None]:
    data = db.get_plan(plan_id)
    if not data:
        return "I cannot find that plan, Sir.", None
    steps = data.get("steps") or []
    for step in steps:
        if step.get("status") in ("failed", "running", "skipped"):
            step["status"] = "pending"
            step["result"] = ""
    run = DagRun(data["goal"], steps, plan_id=plan_id)
    outcome = await run.run(run_action, emit)
    return run.summary(outcome), outcome


def request_cancel(plan_id: int) -> bool:
    if not db.get_plan(plan_id):
        return False
    db.update_plan_state(plan_id, cancel_requested=True)
    security.audit("plan_cancel", "medium", target=str(plan_id), channel="ui")
    return True
