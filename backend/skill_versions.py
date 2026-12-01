"""Versioned snapshots of JARVIS's skill modules.

Every snapshot stores the full content and SHA-256 of each skill file, so a
self-evolution change can be inspected and reverted later. Restores need an
explicit confirmation, take a project backup first and roll back when the
test suite fails. The security module is never restored this way.
"""

from __future__ import annotations

import difflib
import hashlib
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import config as cfg
from backend import db
from backend.skills import devtools, security

log = logging.getLogger(__name__)

_SCOPE_DIR = "backend/skills"
_PROTECTED = {"backend/skills/security.py"}
_MAX_FILE_BYTES = 400_000
_KEEP_SNAPSHOTS = 30


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _root(base: Any) -> Path:
    return Path(base or cfg.ROOT).expanduser().resolve()


def _skill_dir(root: Path) -> Path:
    return root / Path(*_SCOPE_DIR.split("/"))


def _files(root: Path) -> dict[str, str]:
    folder = _skill_dir(root)
    found: dict[str, str] = {}
    if not folder.is_dir():
        return found
    for path in sorted(folder.rglob("*.py")):
        rel = path.relative_to(root)
        if "__pycache__" in rel.parts:
            continue
        try:
            if path.stat().st_size > _MAX_FILE_BYTES:
                continue
            found[rel.as_posix()] = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    return found


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ storage
def snapshots(limit: int = 20) -> list[dict]:
    with db.cursor() as c:
        rows = c.execute(
            "SELECT * FROM skill_snapshots ORDER BY id DESC LIMIT ?",
            (max(1, limit),)).fetchall()
        return [dict(row) for row in rows]


def _snapshot_row(snapshot_id: int) -> Optional[dict]:
    with db.cursor() as c:
        row = c.execute("SELECT * FROM skill_snapshots WHERE id=?",
                        (snapshot_id,)).fetchone()
        return dict(row) if row else None


def _versions(snapshot_id: int) -> list[dict]:
    with db.cursor() as c:
        rows = c.execute(
            "SELECT skill, sha, content FROM skill_versions WHERE snapshot_id=? "
            "ORDER BY skill", (snapshot_id,)).fetchall()
        return [dict(row) for row in rows]


def _previous_id(snapshot_id: int) -> Optional[int]:
    with db.cursor() as c:
        row = c.execute(
            "SELECT id FROM skill_snapshots WHERE id<? ORDER BY id DESC LIMIT 1",
            (snapshot_id,)).fetchone()
        return int(row["id"]) if row else None


def _prune(keep: int = _KEEP_SNAPSHOTS) -> None:
    with db.cursor() as c:
        old = c.execute(
            "SELECT id FROM skill_snapshots ORDER BY id DESC LIMIT -1 OFFSET ?",
            (keep,)).fetchall()
        for row in old:
            c.execute("DELETE FROM skill_versions WHERE snapshot_id=?", (row["id"],))
            c.execute("DELETE FROM skill_snapshots WHERE id=?", (row["id"],))


# ------------------------------------------------------------------ actions
def snapshot(label: str = "", base: Any = None) -> dict:
    if not cfg.SKILL_VERSIONING:
        raise PermissionError("Skill versioning is disabled (SKILL_VERSIONING=false).")
    root = _root(base)
    files = _files(root)
    if not files:
        raise ValueError("No skill modules were found to snapshot.")
    hashes = {skill: _sha(text) for skill, text in files.items()}
    latest = snapshots(1)
    if latest:
        previous = {item["skill"]: item["sha"] for item in _versions(latest[0]["id"])}
        if previous == hashes:
            return {"created": False, "unchanged": True, "snapshot": latest[0],
                    "files": len(files)}
    with db.cursor() as c:
        cur = c.execute(
            "INSERT INTO skill_snapshots(label,files,created_at) VALUES(?,?,?)",
            (str(label or "")[:120], len(files), _now()),
        )
        snapshot_id = int(cur.lastrowid)
        c.executemany(
            "INSERT INTO skill_versions(snapshot_id,skill,sha,content,created_at) "
            "VALUES(?,?,?,?,?)",
            [(snapshot_id, skill, hashes[skill], files[skill], _now())
             for skill in files],
        )
    _prune()
    security.audit("skill_snapshot", "low", target=str(snapshot_id),
                   detail={"label": label[:80], "files": len(files)})
    return {"created": True, "unchanged": False,
            "snapshot": _snapshot_row(snapshot_id), "files": len(files)}


def changes(snapshot_id: int, base: Any = None) -> dict:
    root = _root(base)
    versions = {item["skill"]: item["sha"] for item in _versions(snapshot_id)}
    if not versions:
        raise ValueError("Snapshot not found or empty.")
    previous_id = _previous_id(snapshot_id)
    previous = ({item["skill"]: item["sha"] for item in _versions(previous_id)}
                if previous_id else {})
    current = {skill: _sha(text) for skill, text in _files(root).items()}
    return {
        "snapshot": _snapshot_row(snapshot_id),
        "drift": {
            "added": sorted(set(current) - set(versions)),
            "modified": sorted(skill for skill in set(current) & set(versions)
                               if current[skill] != versions[skill]),
            "removed": sorted(set(versions) - set(current)),
        },
        "between_snapshots": {
            "added": sorted(set(versions) - set(previous)),
            "modified": sorted(skill for skill in set(versions) & set(previous)
                               if versions[skill] != previous[skill]),
            "removed": sorted(set(previous) - set(versions)),
        },
    }


def diff(snapshot_id: int, skill: str) -> str:
    versions = {item["skill"]: item["content"] for item in _versions(snapshot_id)}
    if skill not in versions:
        raise ValueError(f"{skill} is not part of that snapshot.")
    previous_id = _previous_id(snapshot_id)
    before = ""
    if previous_id:
        before = {item["skill"]: item["content"]
                  for item in _versions(previous_id)}.get(skill, "")
    chunks = difflib.unified_diff(
        before.splitlines(keepends=True),
        versions[skill].splitlines(keepends=True),
        fromfile=f"a/{skill}" if before else "/dev/null",
        tofile=f"b/{skill}",
    )
    return "".join(chunks)[:20000]


def restore(snapshot_id: int, skill: str = "", confirm: bool = False,
            run_tests: bool = True, base: Any = None,
            tester: Optional[Any] = None) -> dict:
    if not cfg.SKILL_VERSIONING:
        raise PermissionError("Skill versioning is disabled (SKILL_VERSIONING=false).")
    if not confirm:
        raise PermissionError("Restoring skill files needs explicit confirmation.")
    root = _root(base)
    versions = _versions(snapshot_id)
    if not versions:
        raise ValueError("Snapshot not found or empty.")
    wanted = [item for item in versions
              if not skill or item["skill"] == skill.replace("\\", "/")]
    if not wanted:
        raise ValueError(f"{skill} is not part of snapshot {snapshot_id}.")
    if any(item["skill"] in _PROTECTED for item in wanted):
        raise PermissionError("The security module is not restored from snapshots.")
    folder = _skill_dir(root).resolve()
    for item in wanted:
        target = (root / item["skill"]).resolve()
        if target == folder or folder not in target.parents:
            raise ValueError(f"{item['skill']} escapes the skills folder.")

    current = {item["skill"]: (
        (root / item["skill"]).read_text(encoding="utf-8", errors="replace")
        if (root / item["skill"]).is_file() else None) for item in wanted}
    archive: Optional[Path] = None
    try:
        archive = devtools.backup_archive(str(root), f"skill-restore-{snapshot_id}")
    except Exception as exc:
        log.warning("skill restore backup failed: %s", exc)

    for item in wanted:
        target = root / item["skill"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(item["content"], encoding="utf-8")

    result = {"ok": True, "output": "Tests skipped.", "code": 0}
    if run_tests:
        runner = tester or (lambda path: devtools.test_result(str(path)))
        result = runner(root) or {"ok": False, "output": "The test runner returned nothing."}
    ok = bool(result.get("ok")) or not run_tests
    output = str(result.get("output") or "")[:4000]
    if not ok:
        for name, text in current.items():
            target = root / name
            if text is None:
                if target.exists():
                    target.unlink()
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
    security.audit("skill_restore", "critical",
                   status="ok" if ok else "rolled_back",
                   target=str(snapshot_id),
                   detail={"skills": [item["skill"] for item in wanted]})
    return {"ok": ok, "rolled_back": not ok,
            "skills": [item["skill"] for item in wanted],
            "snapshot": _snapshot_row(snapshot_id),
            "tests": {"ok": bool(result.get("ok")), "output": output},
            "backup": str(archive) if archive else None}
