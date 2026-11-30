"""Offline tests for multi-agent delegation, self-evolution and the factory."""

from __future__ import annotations

import json
import gc
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg
import backend.db as db
from backend import agents, coding_factory, evolution
from backend.skills import security as security_skill


def _json_chat(payload):
    def chat(prompt, **kwargs):
        return json.dumps(payload)

    return chat


def _text_chat(text="agent output"):
    def chat(prompt, **kwargs):
        return text

    return chat


def _ok_tester(path):
    return {"ok": True, "code": 0, "command": "fake", "output": "tests pass"}


def _bad_tester(path):
    return {"ok": False, "code": 1, "command": "fake", "output": "tests fail"}


class _IsolatedDB(unittest.TestCase):
    """Point the module DB at a temp file and restore the flags afterwards."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db = (db.DB_PATH, db._INITIALISED)
        db.DB_PATH = str(Path(self._tmp.name) / "test.db")
        db._INITIALISED = False
        self._flags = (cfg.AGENTS_ENABLED, cfg.EVOLUTION_ENABLED, cfg.FACTORY_ENABLED)
        cfg.AGENTS_ENABLED = cfg.EVOLUTION_ENABLED = cfg.FACTORY_ENABLED = True

    def tearDown(self):
        db.DB_PATH, db._INITIALISED = self._db
        cfg.AGENTS_ENABLED, cfg.EVOLUTION_ENABLED, cfg.FACTORY_ENABLED = self._flags
        gc.collect()  # release any sqlite connection init left open on Windows
        self._tmp.cleanup()


class AgentTests(_IsolatedDB):
    def test_delegate_runs_steps_and_persists(self):
        steps = [
            {"role": "planner", "task": "Plan the feature"},
            {"role": "coder", "task": "Write the code"},
            {"role": "bogus", "task": "Unknown role is dropped"},
        ]
        result = agents.delegate("Build a feature", steps=steps, chat=_text_chat())
        self.assertTrue(result["ok"])
        task = result["task"]
        self.assertEqual(task["status"], "done")
        self.assertEqual(len(task["steps"]), 2)
        self.assertTrue(all(step["status"] == "done" for step in task["steps"]))
        self.assertTrue(agents.task(task["id"]))
        self.assertIn(task["id"], [item["id"] for item in agents.tasks()])

    def test_plan_steps_parses_and_filters_roles(self):
        payload = {"steps": [
            {"role": "architect", "task": "Design the modules"},
            {"role": "wizard", "task": "Not a role"},
        ]}
        steps, note = agents.plan_steps("Ship it", chat=_json_chat(payload))
        self.assertEqual(note, "")
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["role"], "architect")

    def test_plan_steps_rejects_garbage(self):
        steps, note = agents.plan_steps("Ship it", chat=_text_chat("no json here"))
        self.assertEqual(steps, [])
        self.assertTrue(note)

    def test_unknown_role_and_missing_cancel(self):
        self.assertFalse(agents.run_role("wizard", "do it")["ok"])
        self.assertFalse(agents.request_cancel(999999))


class EvolutionTests(_IsolatedDB):
    def _repo(self) -> Path:
        root = Path(self._tmp.name) / "repo"
        (root / "docs").mkdir(parents=True)
        (root / "backend").mkdir()
        (root / "docs" / "guide.md").write_text("old\n", encoding="utf-8")
        return root

    def _proposal(self, root: Path, payload: dict) -> dict:
        return evolution.propose("Improve the docs", chat=_json_chat(payload), root=root)

    def test_propose_apply_and_rollback(self):
        root = self._repo()
        payload = {"title": "Docs refresh", "rationale": "Clearer guide",
                   "edits": [
                       {"path": "docs/guide.md", "action": "replace",
                        "content": "new\n"},
                       {"path": "docs/extra.md", "action": "create",
                        "content": "hello\n"},
                   ]}
        item = self._proposal(root, payload)
        self.assertEqual(item["status"], "proposed")
        self.assertIn("new", item["diff"])
        result = evolution.apply(item["id"], confirm=True, root=root,
                                 tester=_ok_tester, backup=False)
        self.assertTrue(result["ok"])
        self.assertEqual((root / "docs" / "guide.md").read_text(encoding="utf-8"), "new\n")
        self.assertTrue((root / "docs" / "extra.md").exists())
        self.assertEqual(evolution.proposal(item["id"])["status"], "applied")

        evolution.rollback(item["id"], root=root)
        self.assertEqual((root / "docs" / "guide.md").read_text(encoding="utf-8"), "old\n")
        self.assertFalse((root / "docs" / "extra.md").exists())
        self.assertEqual(evolution.proposal(item["id"])["status"], "rolled_back")

    def test_apply_requires_confirmation(self):
        root = self._repo()
        item = self._proposal(root, {"edits": [
            {"path": "docs/guide.md", "action": "replace", "content": "new\n"}]})
        with self.assertRaises(PermissionError):
            evolution.apply(item["id"], confirm=False, root=root,
                            tester=_ok_tester, backup=False)

    def test_failed_tests_roll_back_automatically(self):
        root = self._repo()
        item = self._proposal(root, {"edits": [
            {"path": "docs/guide.md", "action": "replace", "content": "broken\n"}]})
        result = evolution.apply(item["id"], confirm=True, root=root,
                                 tester=_bad_tester, backup=False)
        self.assertTrue(result["rolled_back"])
        self.assertEqual((root / "docs" / "guide.md").read_text(encoding="utf-8"), "old\n")
        self.assertEqual(evolution.proposal(item["id"])["status"], "rolled_back")

    def test_rejects_unsafe_paths(self):
        root = self._repo()
        for bad in (".env", "../evil.py", "src/x.py", "config.py",
                    "backend/skills/security.py"):
            with self.assertRaises(ValueError, msg=bad):
                self._proposal(root, {"edits": [
                    {"path": bad, "action": "create", "content": "x\n"}]})

    def test_rejects_too_many_files(self):
        root = self._repo()
        edits = [{"path": f"docs/f{index}.md", "action": "create", "content": "x\n"}
                 for index in range(cfg.EVOLUTION_MAX_FILES + 1)]
        with self.assertRaises(ValueError):
            self._proposal(root, {"edits": edits})

    def test_reject_blocks_later_apply(self):
        root = self._repo()
        item = self._proposal(root, {"edits": [
            {"path": "docs/guide.md", "action": "replace", "content": "new\n"}]})
        evolution.reject(item["id"])
        self.assertEqual(evolution.proposal(item["id"])["status"], "rejected")
        with self.assertRaises(ValueError):
            evolution.apply(item["id"], confirm=True, root=root,
                            tester=_ok_tester, backup=False)


class FactoryTests(_IsolatedDB):
    def setUp(self):
        super().setUp()
        self._safe = mock.patch.object(
            security_skill, "safe_path",
            side_effect=lambda raw, roots=None: Path(raw).expanduser().resolve(),
        )
        self._safe.start()

    def tearDown(self):
        self._safe.stop()
        super().tearDown()

    def _project(self) -> Path:
        project = Path(self._tmp.name) / "proj"
        project.mkdir()
        (project / "README.md").write_text("demo\n", encoding="utf-8")
        return project

    def test_job_writes_code_until_tests_pass(self):
        project = self._project()
        chat = _json_chat({"edits": [
            {"path": "app.py", "action": "create", "content": "print('hi')\n"}]})
        result = coding_factory.run("Add app.py", str(project), max_iterations=1,
                                    chat=chat, tester=_ok_tester, backup=False)
        self.assertEqual(result["status"], "done")
        self.assertTrue((project / "app.py").exists())
        self.assertIn("app.py", result["report"]["files"])

    def test_failed_tests_restore_the_project(self):
        project = self._project()
        chat = _json_chat({"edits": [
            {"path": "app.py", "action": "create", "content": "print('hi')\n"}]})
        result = coding_factory.run("Add app.py", str(project), max_iterations=2,
                                    chat=chat, tester=_bad_tester, backup=False)
        self.assertEqual(result["status"], "failed")
        self.assertFalse((project / "app.py").exists())

    def test_refuses_jarvis_own_source(self):
        result = coding_factory.run("Rewrite JARVIS", str(cfg.ROOT),
                                    chat=_json_chat({"edits": []}), backup=False)
        self.assertFalse(result["ok"])
        self.assertIn("own source", result["error"])

    def test_blocked_paths_fail_the_job(self):
        project = self._project()
        chat = _json_chat({"edits": [
            {"path": ".env", "action": "create", "content": "SECRET=1\n"}]})
        result = coding_factory.run("Leak", str(project), max_iterations=1,
                                    chat=chat, tester=_ok_tester, backup=False)
        self.assertEqual(result["status"], "failed")
        self.assertFalse((project / ".env").exists())

    def test_cancel_unknown_job(self):
        self.assertFalse(coding_factory.request_cancel(999999))


if __name__ == "__main__":
    unittest.main()
