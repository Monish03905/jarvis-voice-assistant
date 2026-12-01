"""Offline tests for worktree-isolated evolution and skill versioning."""

from __future__ import annotations

import gc
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg
import backend.db as db
from backend import evolution, skill_versions
from backend.skills import security as security_skill


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(root), capture_output=True,
                          text=True, timeout=120)


def _git_commit(root: Path) -> None:
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "-c", "user.name=Test", "-c", "user.email=test@example.com",
         "commit", "-qm", "init")


def _ok(path):
    return {"ok": True, "code": 0, "command": "fake", "output": "tests pass"}


def _bad(path):
    return {"ok": False, "code": 1, "command": "fake", "output": "tests fail"}


class _Isolated(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db = (db.DB_PATH, db._INITIALISED)
        db.DB_PATH = str(Path(self._tmp.name) / "test.db")
        db._INITIALISED = False
        self._flags = (cfg.DATA_DIR, cfg.EVOLUTION_ENABLED, cfg.EVOLUTION_ISOLATE,
                       cfg.SKILL_VERSIONING)
        cfg.DATA_DIR = Path(self._tmp.name) / "data"
        cfg.EVOLUTION_ENABLED = True
        cfg.EVOLUTION_ISOLATE = True
        cfg.SKILL_VERSIONING = True
        self._safe = mock.patch.object(
            security_skill, "safe_path",
            side_effect=lambda raw, roots=None: Path(raw).expanduser().resolve())
        self._safe.start()

    def tearDown(self):
        self._safe.stop()
        (cfg.DATA_DIR, cfg.EVOLUTION_ENABLED, cfg.EVOLUTION_ISOLATE,
         cfg.SKILL_VERSIONING) = self._flags
        db.DB_PATH, db._INITIALISED = self._db
        gc.collect()
        self._tmp.cleanup()

    def _proposal(self, path: str, content: str, original: str) -> int:
        edits = [{"path": path, "action": "replace", "content": content,
                  "original": original}]
        with db.cursor() as c:
            cur = c.execute(
                "INSERT INTO evolution_proposals(goal,title,rationale,status,edits,"
                "diff,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                ("improve", "t", "r", "proposed", json.dumps(edits), "",
                 "2026-01-01T00:00:00", "2026-01-01T00:00:00"),
            )
            return int(cur.lastrowid)


class WorktreeEvolutionTests(_Isolated):
    def _repo(self) -> Path:
        root = Path(self._tmp.name) / "repo"
        (root / "backend").mkdir(parents=True)
        (root / "tests").mkdir()
        (root / "backend" / "x.py").write_text("value = 1\n", encoding="utf-8")
        (root / "tests" / "test_x.py").write_text("pass\n", encoding="utf-8")
        _git_commit(root)
        return root

    def test_patch_is_verified_in_a_worktree_before_the_live_tree(self):
        root = self._repo()
        proposal_id = self._proposal("backend/x.py", "value = 2\n", "value = 1\n")

        def tester(path):
            fixed = (Path(path) / "backend" / "x.py").read_text(encoding="utf-8")
            ok = fixed == "value = 2\n"
            return {"ok": ok, "code": 0 if ok else 1, "command": "fake",
                    "output": "tests pass" if ok else "tests fail"}

        result = evolution.apply(proposal_id, confirm=True, root=root,
                                 tester=tester, backup=False)
        self.assertTrue(result["ok"])
        self.assertTrue(result["isolation"]["used"])
        self.assertEqual((root / "backend" / "x.py").read_text(encoding="utf-8"),
                         "value = 2\n")
        self.assertFalse(Path(result["isolation"]["worktree"]).exists())

    def test_failed_isolated_run_leaves_live_files_untouched(self):
        root = self._repo()
        proposal_id = self._proposal("backend/x.py", "value = 3\n", "value = 1\n")
        result = evolution.apply(proposal_id, confirm=True, root=root,
                                 tester=_bad, backup=False)
        self.assertTrue(result["rolled_back"])
        self.assertTrue(result["isolation"]["used"])
        self.assertEqual((root / "backend" / "x.py").read_text(encoding="utf-8"),
                         "value = 1\n")
        self.assertIn("live files untouched", result["tests"]["output"])

    def test_dirty_tree_falls_back_to_direct_verification(self):
        root = self._repo()
        (root / "backend" / "scratch.py").write_text("draft = True\n", encoding="utf-8")
        proposal_id = self._proposal("backend/x.py", "value = 2\n", "value = 1\n")
        result = evolution.apply(proposal_id, confirm=True, root=root,
                                 tester=_ok, backup=False)
        self.assertFalse(result["isolation"]["used"])
        self.assertIn("uncommitted", result["isolation"]["reason"])
        self.assertEqual((root / "backend" / "x.py").read_text(encoding="utf-8"),
                         "value = 2\n")


class SkillVersionTests(_Isolated):
    def _base(self) -> Path:
        root = Path(self._tmp.name) / "skills-repo"
        folder = root / "backend" / "skills"
        folder.mkdir(parents=True)
        (folder / "demo.py").write_text("def value():\n    return 1\n", encoding="utf-8")
        (folder / "security.py").write_text("LOCKED = True\n", encoding="utf-8")
        return root

    def test_snapshot_history_diff_and_restore(self):
        root = self._base()
        first = skill_versions.snapshot("baseline", base=root)
        self.assertTrue(first["created"])
        again = skill_versions.snapshot("baseline", base=root)
        self.assertFalse(again["created"])
        target = root / "backend" / "skills" / "demo.py"
        target.write_text("def value():\n    return 2\n", encoding="utf-8")
        second = skill_versions.snapshot("changed", base=root)
        info = skill_versions.changes(second["snapshot"]["id"], base=root)
        self.assertEqual(info["between_snapshots"]["modified"],
                         ["backend/skills/demo.py"])
        patch = skill_versions.diff(second["snapshot"]["id"], "backend/skills/demo.py")
        self.assertIn("return 2", patch)
        result = skill_versions.restore(first["snapshot"]["id"], "backend/skills/demo.py",
                                        confirm=True, run_tests=False, base=root)
        self.assertTrue(result["ok"])
        self.assertIn("return 1", target.read_text(encoding="utf-8"))

    def test_restore_needs_confirmation_and_protects_security(self):
        root = self._base()
        snap = skill_versions.snapshot("baseline", base=root)
        with self.assertRaises(PermissionError):
            skill_versions.restore(snap["snapshot"]["id"], "backend/skills/demo.py",
                                   confirm=False, run_tests=False, base=root)
        with self.assertRaises(PermissionError):
            skill_versions.restore(snap["snapshot"]["id"],
                                   "backend/skills/security.py", confirm=True,
                                   run_tests=False, base=root)

    def test_restore_rolls_back_when_tests_fail(self):
        root = self._base()
        snap = skill_versions.snapshot("baseline", base=root)
        target = root / "backend" / "skills" / "demo.py"
        target.write_text("def value():\n    return 99\n", encoding="utf-8")
        result = skill_versions.restore(snap["snapshot"]["id"], "backend/skills/demo.py",
                                        confirm=True, run_tests=True, base=root,
                                        tester=_bad)
        self.assertTrue(result["rolled_back"])
        self.assertIn("return 99", target.read_text(encoding="utf-8"))

    def test_snapshot_respects_the_flag(self):
        cfg.SKILL_VERSIONING = False
        with self.assertRaises(PermissionError):
            skill_versions.snapshot("off", base=self._base())

    def test_evolution_apply_snapshots_changed_skills(self):
        root = self._base()
        target = root / "backend" / "skills" / "demo.py"
        original = target.read_text(encoding="utf-8")
        proposal_id = self._proposal("backend/skills/demo.py",
                                     "def value():\n    return 3\n", original)
        result = evolution.apply(proposal_id, confirm=True, root=root,
                                 tester=_ok, backup=False)
        self.assertTrue(result["ok"])
        snaps = skill_versions.snapshots(5)
        self.assertTrue(snaps)
        self.assertEqual(snaps[0]["label"], f"evolution-{proposal_id}")
        self.assertIn("return 3", target.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
