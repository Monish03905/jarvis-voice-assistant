"""Self-evolution: propose, review, apply and roll back edits to JARVIS itself.

Nothing changes without an explicit confirmed apply. Proposals are strict
JSON, paths are whitelisted, safety-critical files are refused, and an
applied change is automatically rolled back when the test suite fails.
"""

from __future__ import annotations

import difflib
import json
import logging
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

import config as cfg
from backend import db, skill_versions
from backend.agents import extract_json
from backend.brain import brain
from backend.skills import devtools, security

log = logging.getLogger(__name__)

Chat = Callable[..., str]
Tester = Callable[[Path], dict]

_ALLOWED_DIRS = ("backend", "tests", "docs")
_ALLOWED_FILES = {"README.md", "DEVELOPMENT_ROADMAP.md"}
_BLOCKED_PREFIXES = (".git", ".github", ".venv", "data", "logs", "archive",
                     "node_modules", "frontend")
_BLOCKED_FILES = {
    "config.py", "start.py", "setup.py", "install.ps1", ".gitignore",
    "backend/skills/security.py", "tools/link_email.py", "tools/collect_keys.py",
}

_PROPOSAL_PROMPT = (
    "You maintain JARVIS, a Windows-first Python FastAPI personal assistant with a "
    "React HUD. Propose the smallest correct change for the goal. Rules: edit at "
    "most {max_files} files; each under {max_kb} KB; only full-file rewrites or "
    "new files; never touch credentials, config.py, security code or the frontend "
    "build. Reply with JSON only: "
    '{{"title":"...","rationale":"...","edits":[{{"path":"backend/x.py",'
    '"action":"replace","content":"<entire file>"}}]}}'
)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _root(root: Any) -> Path:
    return Path(root or cfg.ROOT).expanduser().resolve()


def resolve_target(root: Path, raw: str) -> Path:
    """Resolve a repo-relative path and refuse anything outside the safe set."""
    rel = str(raw or "").strip().replace("\\", "/")
    if not rel or rel.startswith("/") or re_like_drive(rel):
        raise ValueError(f"'{raw}' is not a relative path.")
    parts = [part for part in rel.split("/") if part not in ("", ".")]
    if not parts or ".." in parts:
        raise ValueError(f"'{raw}' escapes the repository.")
    rel_posix = "/".join(parts)
    if any(part.startswith(".env") for part in parts):
        raise ValueError(f"{rel_posix} holds credentials and is protected.")
    if rel_posix.startswith(_BLOCKED_PREFIXES) or rel_posix in _BLOCKED_FILES:
        raise ValueError(f"{rel_posix} is protected from self-evolution.")
    if parts[0] not in _ALLOWED_DIRS and rel_posix not in _ALLOWED_FILES:
        raise ValueError(f"{rel_posix} is outside the editable roots "
                         f"({', '.join(_ALLOWED_DIRS)} and {', '.join(sorted(_ALLOWED_FILES))}).")
    target = (root / Path(*parts)).resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"'{raw}' escapes the repository.")
    return target


def re_like_drive(rel: str) -> bool:
    return len(rel) > 1 and rel[1] == ":"


def _validate_edits(root: Path, edits: Any) -> list[dict]:
    if not isinstance(edits, list) or not edits:
        raise ValueError("The model returned no edits.")
    if len(edits) > cfg.EVOLUTION_MAX_FILES:
        raise ValueError(f"Too many files; the limit is {cfg.EVOLUTION_MAX_FILES}.")
    limit = cfg.EVOLUTION_MAX_FILE_KB * 1024
    clean: list[dict] = []
    for raw in edits:
        if not isinstance(raw, dict):
            raise ValueError("Each edit must be an object.")
        target = resolve_target(root, raw.get("path", ""))
        action = str(raw.get("action", "replace")).strip().lower()
        if action not in {"create", "replace"}:
            raise ValueError(f"Unsupported action '{action}' for {raw.get('path')}.")
        content = raw.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError(f"Edit for {raw.get('path')} is empty.")
        if len(content.encode("utf-8")) > limit:
            raise ValueError(f"{raw.get('path')} exceeds {cfg.EVOLUTION_MAX_FILE_KB} KB.")
        exists = target.is_file()
        if action == "replace" and not exists:
            raise ValueError(f"{raw.get('path')} does not exist; use action 'create'.")
        if action == "create" and exists:
            action = "replace"
        original = (target.read_text(encoding="utf-8", errors="replace")
                    if exists else None)
        clean.append({
            "path": target.relative_to(root).as_posix(),
            "action": action,
            "content": content,
            "original": original,
        })
    return clean


def _build_diff(edits: list[dict]) -> str:
    chunks: list[str] = []
    for edit in edits:
        before = (edit.get("original") or "").splitlines(keepends=True)
        after = edit["content"].splitlines(keepends=True)
        chunks.extend(difflib.unified_diff(
            before, after,
            fromfile="/dev/null" if edit.get("original") is None else f"a/{edit['path']}",
            tofile=f"b/{edit['path']}",
        ))
    return "".join(chunks)[:20000]


# ------------------------------------------------------------------ isolation
def _git(root: Path, args: list[str], timeout: int = 180) -> dict:
    try:
        proc = subprocess.run(["git", *args], cwd=str(root), capture_output=True,
                              text=True, timeout=timeout, shell=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "output": str(exc)}
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    return {"ok": proc.returncode == 0, "output": output[:2000]}


def _worktree_dir(proposal_id: int) -> Path:
    folder = Path(cfg.DATA_DIR) / "worktrees"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return folder / f"evolution-{proposal_id}-{stamp}"


def _write_live(root: Path, edits: list[dict]) -> None:
    for edit in edits:
        target = root / edit["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(edit["content"], encoding="utf-8")


def _verify_isolated(root: Path, edits: list[dict], proposal_id: int,
                     tester: Optional[Tester]) -> dict:
    """Test the patch in a throwaway git worktree; never touch live files."""
    if not cfg.EVOLUTION_ISOLATE:
        return {"used": False, "reason": "EVOLUTION_ISOLATE=false"}
    if not (root / ".git").exists():
        return {"used": False, "reason": "not a git repository"}
    status = _git(root, ["status", "--porcelain"])
    if not status["ok"]:
        return {"used": False, "reason": "git status failed"}
    if status["output"]:
        return {"used": False, "reason": "uncommitted changes; verified directly"}
    path = _worktree_dir(proposal_id)
    added = _git(root, ["worktree", "add", "--detach", str(path), "HEAD"])
    if not added["ok"]:
        return {"used": False, "reason": f"worktree add failed: {added['output'][:300]}"}
    try:
        _write_live(path, edits)
        interpreter = devtools.python_for(str(root))
        run = tester or (lambda target: devtools.test_result(
            str(target), python=interpreter))
        result = run(path) or {"ok": False, "output": "The test runner returned nothing."}
        return {"used": True, "ok": bool(result.get("ok")),
                "code": result.get("code"), "command": result.get("command", ""),
                "output": str(result.get("output") or "")[:4000],
                "worktree": str(path)}
    finally:
        removed = _git(root, ["worktree", "remove", "--force", str(path)], timeout=120)
        if not removed["ok"]:
            log.warning("worktree cleanup failed: %s", removed["output"])
            _git(root, ["worktree", "prune"], timeout=60)


# ------------------------------------------------------------------ storage
def _row(row: Any) -> dict:
    item = dict(row)
    try:
        item["edits"] = json.loads(item.get("edits") or "[]")
    except (json.JSONDecodeError, TypeError):
        item["edits"] = []
    return item


def proposal(proposal_id: int) -> dict | None:
    with db.cursor() as c:
        row = c.execute("SELECT * FROM evolution_proposals WHERE id=?",
                        (proposal_id,)).fetchone()
        return _row(row) if row else None


def proposals(limit: int = 20) -> list[dict]:
    with db.cursor() as c:
        rows = c.execute(
            "SELECT * FROM evolution_proposals ORDER BY id DESC LIMIT ?",
            (max(1, limit),),
        ).fetchall()
        return [_row(row) for row in rows]


def _update(proposal_id: int, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = _now()
    keys = ", ".join(f"{key}=?" for key in fields)
    with db.cursor() as c:
        c.execute(f"UPDATE evolution_proposals SET {keys} WHERE id=?",
                  (*fields.values(), proposal_id))


# ------------------------------------------------------------------ actions
def propose(goal: str, chat: Optional[Chat] = None,
            root: Any = None) -> dict:
    if not cfg.EVOLUTION_ENABLED:
        raise PermissionError("Self-evolution is disabled (EVOLUTION_ENABLED=false).")
    goal = (goal or "").strip()
    if not goal:
        raise ValueError("What should JARVIS change about itself?")
    base = _root(root)
    prompt = _PROPOSAL_PROMPT.format(
        max_files=cfg.EVOLUTION_MAX_FILES, max_kb=cfg.EVOLUTION_MAX_FILE_KB
    ) + f"\n\nGoal:\n{goal}"
    reply = str(chat(prompt, json_mode=True, max_tokens=1200) or "") if chat \
        else (brain.chat(prompt, json_mode=True, max_tokens=1200) or "")
    data = extract_json(reply)
    if not isinstance(data, dict):
        raise ValueError("The model did not return a usable proposal.")
    edits = _validate_edits(base, data.get("edits"))
    title = str(data.get("title") or goal)[:160]
    rationale = str(data.get("rationale") or "")[:1600]
    diff = _build_diff(edits)
    with db.cursor() as c:
        cur = c.execute(
            "INSERT INTO evolution_proposals(goal,title,rationale,status,edits,diff,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (goal, title, rationale, "proposed", json.dumps(edits), diff,
             _now(), _now()),
        )
        proposal_id = int(cur.lastrowid)
    security.audit("evolution_propose", "high", target=str(proposal_id),
                   detail={"goal": goal[:200], "files": [e["path"] for e in edits]})
    return proposal(proposal_id)


def _restore(root: Path, edits: list[dict]) -> None:
    for edit in edits:
        target = root / edit["path"]
        if edit.get("original") is None:
            if target.exists():
                target.unlink()
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(edit["original"], encoding="utf-8")


def apply(proposal_id: int, confirm: bool = False, run_tests: bool = True,
          chat: Optional[Chat] = None, root: Any = None,
          tester: Optional[Tester] = None, backup: bool = True) -> dict:
    if not cfg.EVOLUTION_ENABLED:
        raise PermissionError("Self-evolution is disabled (EVOLUTION_ENABLED=false).")
    if not confirm:
        raise PermissionError("Applying a self-evolution proposal needs explicit confirmation.")
    item = proposal(proposal_id)
    if item is None:
        raise ValueError("Proposal not found.")
    if item["status"] != "proposed":
        raise ValueError(f"Proposal is '{item['status']}', not proposed.")
    base = _root(root)
    edits = item["edits"]
    for edit in edits:
        resolve_target(base, edit["path"])  # re-validate on every apply
    archive: Optional[Path] = None
    if backup:
        archive = devtools.backup_archive(str(base), "pre-evolution")
    isolation: dict = {"used": False, "reason": "tests skipped"}
    result: dict = {"ok": True, "code": 0, "command": "", "output": "Tests skipped."}
    wrote_live = False
    try:
        if run_tests:
            isolation = _verify_isolated(base, edits, proposal_id, tester)
        if isolation.get("used") and not isolation.get("ok"):
            result = {
                "ok": False,
                "code": isolation.get("code") or 1,
                "command": isolation.get("command") or "isolated worktree",
                "output": isolation.get("output") or "The isolated test run failed.",
            }
        else:
            _write_live(base, edits)
            wrote_live = True
            if isolation.get("used"):
                result = {
                    "ok": True, "code": 0,
                    "command": isolation.get("command") or "isolated worktree",
                    "output": ("Verified in an isolated git worktree.\n"
                               + (isolation.get("output") or "")),
                }
            elif run_tests:
                result = (tester or (lambda path: devtools.test_result(str(path))))(base)
    except Exception:
        if wrote_live:
            _restore(base, edits)
        _update(proposal_id, status="rolled_back",
                tests_output="Apply failed before tests; files restored.")
        security.audit("evolution_apply", "critical", status="failed",
                       target=str(proposal_id))
        raise
    ok = bool(result.get("ok"))
    output = str(result.get("output") or "")[:4000]
    if not ok and run_tests:
        if wrote_live:
            _restore(base, edits)
        if isolation.get("used"):
            output = "Isolated worktree tests failed; live files untouched.\n" + output
        _update(proposal_id, status="rolled_back", tests_ok=0, tests_output=output,
                backup=str(archive) if archive else None)
    else:
        _update(proposal_id, status="applied", tests_ok=int(ok) if run_tests else None,
                tests_output=output, backup=str(archive) if archive else None)
        if wrote_live and cfg.SKILL_VERSIONING \
                and any(edit["path"].startswith("backend/skills/") for edit in edits):
            try:
                skill_versions.snapshot(f"evolution-{proposal_id}", base=base)
            except Exception as exc:
                log.warning("skill snapshot after evolution %s failed: %s",
                            proposal_id, exc)
    security.audit("evolution_apply", "critical",
                   status="ok" if ok or not run_tests else "rolled_back",
                   target=str(proposal_id),
                   detail={"files": [e["path"] for e in edits],
                           "isolation": isolation.get("reason") or "worktree",
                           "tests": ok if run_tests else "skipped"})
    return {"ok": ok or not run_tests, "rolled_back": not ok and run_tests,
            "isolation": isolation,
            "tests": {"ok": ok, "output": output},
            "proposal": proposal(proposal_id)}


def rollback(proposal_id: int, root: Any = None) -> dict:
    item = proposal(proposal_id)
    if item is None:
        raise ValueError("Proposal not found.")
    if item["status"] != "applied":
        raise ValueError(f"Proposal is '{item['status']}'; nothing to roll back.")
    base = _root(root)
    _restore(base, item["edits"])
    _update(proposal_id, status="rolled_back",
            tests_output="Rolled back at the owner's request.")
    security.audit("evolution_rollback", "critical", target=str(proposal_id),
                   detail={"files": [e["path"] for e in item["edits"]]})
    return {"ok": True, "proposal": proposal(proposal_id)}


def reject(proposal_id: int) -> dict:
    item = proposal(proposal_id)
    if item is None:
        raise ValueError("Proposal not found.")
    if item["status"] != "proposed":
        raise ValueError(f"Proposal is '{item['status']}', not proposed.")
    _update(proposal_id, status="rejected")
    security.audit("evolution_reject", "medium", target=str(proposal_id))
    return {"ok": True, "proposal": proposal(proposal_id)}
