"""Autonomous coding factory: plan, edit, test and fix local projects.

Jobs run on a background thread, persist to `factory_jobs`, and only touch
files inside the target project. Every job snapshots the project first and
rolls back its own edits when the final test run fails. Anything actionable
outside the project still goes through the main agent's confirmation path.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

import config as cfg
from backend import db
from backend.agents import extract_json
from backend.brain import brain
from backend.skills import devtools, security

log = logging.getLogger(__name__)

Chat = Callable[..., str]
Tester = Callable[[Path], dict]

_BLOCKED_PARTS = {".git", ".venv", "venv", "node_modules", "__pycache__",
                  "dist", "build", "data", "logs"}
_BLOCKED_NAMES = {".env"}
_MAX_FILE_KB = max(cfg.EVOLUTION_MAX_FILE_KB, 200)

_EDIT_PROMPT = (
    "You are the coder of the JARVIS coding factory. Implement the goal in the "
    "project by rewriting whole files. Rules: only files inside the project; "
    "complete runnable content, no placeholders; at most {max_files} files per "
    "round; each under {max_kb} KB. {fix_hint}"
    "Reply with JSON only: "
    '{{"edits":[{{"path":"app.py","action":"replace","content":"<entire file>"}}]}}'
)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ------------------------------------------------------------------ storage
def _row(row: Any) -> dict:
    item = dict(row)
    try:
        item["log"] = json.loads(item.get("log") or "[]")
    except (json.JSONDecodeError, TypeError):
        item["log"] = []
    try:
        item["report"] = json.loads(item["report"]) if item.get("report") else None
    except (json.JSONDecodeError, TypeError):
        item["report"] = None
    return item


def job(job_id: int) -> dict | None:
    with db.cursor() as c:
        row = c.execute("SELECT * FROM factory_jobs WHERE id=?", (job_id,)).fetchone()
        return _row(row) if row else None


def jobs(limit: int = 20) -> list[dict]:
    with db.cursor() as c:
        rows = c.execute("SELECT * FROM factory_jobs ORDER BY id DESC LIMIT ?",
                         (max(1, limit),)).fetchall()
        return [_row(row) for row in rows]


def _add_job(goal: str, project: str, max_iterations: int) -> int:
    with db.cursor() as c:
        cur = c.execute(
            "INSERT INTO factory_jobs(goal,project,status,iteration,max_iterations,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (goal, project, "queued", 0, max_iterations, _now(), _now()),
        )
        return int(cur.lastrowid)


def _update(job_id: int, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = _now()
    keys = ", ".join(f"{key}=?" for key in fields)
    with db.cursor() as c:
        c.execute(f"UPDATE factory_jobs SET {keys} WHERE id=?",
                  (*fields.values(), job_id))


def _append_log(job_id: int, event: str) -> None:
    current = job(job_id)
    entries = (current or {}).get("log") or []
    entries.append({"ts": _now(), "event": event[:500]})
    _update(job_id, log=json.dumps(entries[-60:]))


def _cancelled(job_id: int) -> bool:
    with db.cursor() as c:
        row = c.execute("SELECT cancel_requested FROM factory_jobs WHERE id=?",
                        (job_id,)).fetchone()
        return bool(row and row["cancel_requested"])


def request_cancel(job_id: int) -> bool:
    item = job(job_id)
    if item is None:
        return False
    if item["status"] in {"done", "failed", "cancelled"}:
        return False
    with db.cursor() as c:
        c.execute("UPDATE factory_jobs SET cancel_requested=1, updated_at=? WHERE id=?",
                  (_now(), job_id))
    security.audit("factory_cancel", "medium", target=str(job_id), channel="ui")
    return True


# ------------------------------------------------------------------ safety
def _resolve(project: Path, raw: str) -> Path:
    rel = str(raw or "").strip().replace("\\", "/")
    if not rel or rel.startswith("/") or (len(rel) > 1 and rel[1] == ":"):
        raise ValueError(f"'{raw}' is not a relative path.")
    parts = [part for part in rel.split("/") if part not in ("", ".")]
    if not parts or ".." in parts:
        raise ValueError(f"'{raw}' escapes the project.")
    if any(part in _BLOCKED_PARTS for part in parts[:-1]) or parts[-1] in _BLOCKED_NAMES \
            or parts[-1].startswith(".env"):
        raise ValueError(f"{'/'.join(parts)} is protected.")
    target = (project / Path(*parts)).resolve()
    if target != project and project not in target.parents:
        raise ValueError(f"'{raw}' escapes the project.")
    return target


def _validate_edits(project: Path, edits: Any) -> list[dict]:
    if not isinstance(edits, list) or not edits:
        raise ValueError("The model returned no edits.")
    if len(edits) > cfg.EVOLUTION_MAX_FILES:
        raise ValueError(f"Too many files; the limit is {cfg.EVOLUTION_MAX_FILES}.")
    limit = _MAX_FILE_KB * 1024
    clean: list[dict] = []
    for raw in edits:
        if not isinstance(raw, dict):
            raise ValueError("Each edit must be an object.")
        target = _resolve(project, raw.get("path", ""))
        content = raw.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError(f"Edit for {raw.get('path')} is empty.")
        if len(content.encode("utf-8")) > limit:
            raise ValueError(f"{raw.get('path')} exceeds {_MAX_FILE_KB} KB.")
        exists = target.is_file()
        original = target.read_text(encoding="utf-8", errors="replace") if exists else None
        clean.append({
            "path": target.relative_to(project).as_posix(),
            "action": "replace" if exists else "create",
            "content": content,
            "original": original,
            "existed": exists,
        })
    return clean


def _write_edits(project: Path, edits: list[dict]) -> list[dict]:
    tracked: list[dict] = []
    for edit in edits:
        target = project / edit["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(edit["content"], encoding="utf-8")
        tracked.append(edit)
    return tracked


def _merge_tracked(tracked: list[dict], edits: list[dict]) -> None:
    """Keep the job-start original for each path, not a later rewritten copy."""
    seen = {edit["path"] for edit in tracked}
    for edit in edits:
        if edit["path"] not in seen:
            tracked.append(edit)


def _restore(project: Path, edits: list[dict]) -> None:
    for edit in edits:
        target = project / edit["path"]
        if not edit.get("existed"):
            if target.exists():
                target.unlink()
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(edit.get("original") or "", encoding="utf-8")


def _context(project: Path, limit: int = 40) -> str:
    names: list[str] = []
    try:
        for path in sorted(project.rglob("*")):
            rel = path.relative_to(project)
            if any(part in _BLOCKED_PARTS for part in rel.parts):
                continue
            if path.is_file():
                names.append(rel.as_posix())
            if len(names) >= limit:
                break
    except OSError:
        pass
    return ", ".join(names) if names else "(empty project)"


# ------------------------------------------------------------------ pipeline
def _ask_edits(goal: str, project: Path, fix_output: str,
               chat: Optional[Chat]) -> list[dict]:
    fix_hint = ""
    if fix_output:
        fix_hint = ("The last test run failed. Fix it. Failure output:\n"
                    + fix_output[-2500:] + "\n\n")
    prompt = _EDIT_PROMPT.format(
        max_files=cfg.EVOLUTION_MAX_FILES, max_kb=_MAX_FILE_KB, fix_hint=fix_hint
    ) + f"\nProject files: {_context(project)}\n\nGoal:\n{goal}"
    reply = str(chat(prompt, json_mode=True, max_tokens=1600) or "") if chat \
        else (brain.chat(prompt, json_mode=True, max_tokens=1600) or "")
    data = extract_json(reply)
    if not isinstance(data, dict):
        raise ValueError("The model did not return usable edits.")
    return _validate_edits(project, data.get("edits"))


def _execute(job_id: int, goal: str, project: Path, max_iterations: int,
             chat: Optional[Chat], tester: Optional[Tester],
             backup: bool) -> dict:
    run_tests = tester or (lambda path: devtools.test_result(str(path)))
    tracked: list[dict] = []
    archive: Optional[Path] = None
    if backup:
        try:
            archive = devtools.backup_archive(str(project), f"factory-{job_id}")
            _update(job_id, backup=str(archive))
        except Exception as exc:  # a backup failure must not start a job blind
            log.warning("factory backup failed: %s", exc)
    _update(job_id, status="running")
    _append_log(job_id, f"Prepared {project.name}; up to {max_iterations} round(s).")
    last_output = ""
    status = "failed"
    try:
        for iteration in range(1, max_iterations + 1):
            if _cancelled(job_id) or security.halted():
                status = "cancelled"
                _append_log(job_id, "Cancelled before the next round.")
                break
            _update(job_id, iteration=iteration)
            _append_log(job_id, f"Round {iteration}: requesting edits.")
            edits = _ask_edits(goal, project, last_output, chat)
            _merge_tracked(tracked, edits)
            _write_edits(project, edits)
            _append_log(job_id, "Wrote " + ", ".join(e["path"] for e in edits))
            result = run_tests(project)
            last_output = str(result.get("output") or "")
            ok = bool(result.get("ok"))
            _append_log(job_id, f"Tests {'passed' if ok else 'failed'} "
                                f"(exit {result.get('code')}).")
            if ok:
                status = "done"
                break
        if status != "done":
            _restore(project, tracked)
            _append_log(job_id, "Unverified edits rolled back; project left as found.")
    except Exception as exc:
        log.warning("factory job %s error: %s", job_id, exc)
        _restore(project, tracked)
        status = "failed"
        _append_log(job_id, f"Error: {exc}")
    report = {
        "status": status,
        "iterations": (job(job_id) or {}).get("iteration", 0),
        "files": sorted({edit["path"] for edit in tracked}),
        "last_test": last_output[-3000:],
        "backup": str(archive) if archive else None,
    }
    _update(job_id, status=status, report=json.dumps(report))
    security.audit("factory_job", "high",
                   status="ok" if status == "done" else status,
                   target=str(job_id),
                   detail={"goal": goal[:200], "project": str(project),
                           "files": report["files"]})
    return {**(job(job_id) or {}), "report": report}


def run(goal: str, project: str, max_iterations: Optional[int] = None,
        chat: Optional[Chat] = None, tester: Optional[Tester] = None,
        backup: bool = True) -> dict:
    """Run one factory job synchronously (used by tests and the CLI)."""
    if not cfg.FACTORY_ENABLED:
        return {"ok": False, "error": "The coding factory is disabled (FACTORY_ENABLED=false)."}
    goal = (goal or "").strip()
    if not goal:
        return {"ok": False, "error": "What should the factory build?"}
    try:
        root = security.safe_path(project or ".")
    except (PermissionError, FileNotFoundError) as exc:
        return {"ok": False, "error": str(exc)}
    root = root.resolve()
    if not root.is_dir():
        return {"ok": False, "error": f"{root} is not a folder."}
    own = Path(cfg.ROOT).resolve()
    if root == own or own in root.parents:
        return {"ok": False,
                "error": "The factory refuses JARVIS's own source; use the "
                         "evolution proposals flow instead."}
    iterations = max(1, min(int(max_iterations or cfg.FACTORY_MAX_ITERATIONS), 5))
    job_id = _add_job(goal, str(root), iterations)
    security.audit("factory_start", "high", target=str(job_id),
                   detail={"goal": goal[:200], "project": str(root)})
    return _execute(job_id, goal, root, iterations, chat, tester, backup)


def start(goal: str, project: str, max_iterations: Optional[int] = None,
          chat: Optional[Chat] = None, tester: Optional[Tester] = None,
          backup: bool = True) -> dict:
    """Validate, queue and run a factory job on a background thread."""
    if not cfg.FACTORY_ENABLED:
        return {"ok": False, "error": "The coding factory is disabled (FACTORY_ENABLED=false)."}
    goal = (goal or "").strip()
    if not goal:
        return {"ok": False, "error": "What should the factory build?"}
    try:
        root = security.safe_path(project or ".")
    except (PermissionError, FileNotFoundError) as exc:
        return {"ok": False, "error": str(exc)}
    root = root.resolve()
    if not root.is_dir():
        return {"ok": False, "error": f"{root} is not a folder."}
    own = Path(cfg.ROOT).resolve()
    if root == own or own in root.parents:
        return {"ok": False,
                "error": "The factory refuses JARVIS's own source; use the "
                         "evolution proposals flow instead."}
    iterations = max(1, min(int(max_iterations or cfg.FACTORY_MAX_ITERATIONS), 5))
    job_id = _add_job(goal, str(root), iterations)
    security.audit("factory_start", "high", target=str(job_id),
                   detail={"goal": goal[:200], "project": str(root)})

    def worker() -> None:
        try:
            _execute(job_id, goal, root, iterations, chat, tester, backup)
        except Exception:
            log.exception("factory worker crashed")
            _update(job_id, status="failed")

    threading.Thread(target=worker, name=f"factory-{job_id}", daemon=True).start()
    return {"ok": True, "job": job(job_id)}
