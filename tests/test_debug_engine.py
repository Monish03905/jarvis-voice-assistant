"""Offline tests for the debugging and automated-testing engine."""

from __future__ import annotations

import gc
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg
import backend.db as db
from backend import debug_engine
from backend.skills import security as security_skill


FAIL_OUTPUT = """\
======================================================================
FAIL: test_total (tests.test_calc.CalcTests.test_total)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "{test_file}", line 12, in test_total
    self.assertEqual(2, 3)
AssertionError: 2 != 3

======================================================================
ERROR: test_import (tests.test_calc.CalcTests.test_import)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "{test_file}", line 3, in <module>
    import nonexistent_pkg
ModuleNotFoundError: No module named 'nonexistent_pkg'

----------------------------------------------------------------------
Ran 2 tests in 0.010s

FAILED (failures=1, errors=1)
"""

OK_OUTPUT = """\
----------------------------------------------------------------------
Ran 3 tests in 0.005s

OK (skipped=1)
"""


def _failing(path):
    test_file = Path(path) / "tests" / "test_calc.py"
    return {"ok": False, "code": 1, "command": "fake",
            "output": FAIL_OUTPUT.format(test_file=test_file)}


def _edit_chat(content):
    def chat(prompt, **kwargs):
        return json.dumps({"diagnosis": "fix the value",
                           "edits": [{"path": "a.py", "content": content}]})

    return chat


class _Isolated(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db = (db.DB_PATH, db._INITIALISED)
        db.DB_PATH = str(Path(self._tmp.name) / "test.db")
        db._INITIALISED = False
        self._flags = (cfg.DEBUG_ENABLED, cfg.DEBUG_MAX_FIX_ROUNDS, cfg.DATA_DIR)
        cfg.DEBUG_ENABLED = True
        cfg.DEBUG_MAX_FIX_ROUNDS = 1
        cfg.DATA_DIR = Path(self._tmp.name) / "data"
        self._safe = mock.patch.object(
            security_skill, "safe_path",
            side_effect=lambda raw, roots=None: Path(raw).expanduser().resolve())
        self._safe.start()

    def tearDown(self):
        self._safe.stop()
        cfg.DEBUG_ENABLED, cfg.DEBUG_MAX_FIX_ROUNDS, cfg.DATA_DIR = self._flags
        db.DB_PATH, db._INITIALISED = self._db
        gc.collect()
        self._tmp.cleanup()

    def _project(self) -> Path:
        root = Path(self._tmp.name) / "proj"
        (root / "tests").mkdir(parents=True, exist_ok=True)
        (root / "a.py").write_text("value = 1\n", encoding="utf-8")
        (root / "tests" / "test_calc.py").write_text(
            "import unittest\n\n\nclass CalcTests(unittest.TestCase):\n"
            "    def test_total(self):\n        self.assertEqual(2, 3)\n",
            encoding="utf-8")
        return root


class ParserTests(unittest.TestCase):
    def test_failures_and_errors_are_classified(self):
        parsed = debug_engine.parse_output(FAIL_OUTPUT.format(test_file="C:/p/t.py"))
        self.assertFalse(parsed["ok"])
        self.assertTrue(parsed["recognized"])
        self.assertEqual(parsed["ran"], 2)
        self.assertEqual(parsed["failures"], 1)
        self.assertEqual(parsed["errors"], 1)
        self.assertEqual(len(parsed["cases"]), 2)
        by_test = {case["test"]: case for case in parsed["cases"]}
        assertion = by_test["tests.test_calc.CalcTests.test_total"]
        import_case = by_test["tests.test_calc.CalcTests.test_import"]
        self.assertEqual(assertion["category"], "assertion")
        self.assertEqual(import_case["category"], "import")
        self.assertEqual(import_case["type"], "ModuleNotFoundError")
        self.assertIn("C:/p/t.py:3", import_case["location"])
        self.assertTrue(any("nonexistent_pkg" in hint
                            for hint in parsed["suggestions"]))

    def test_success_output_is_green(self):
        parsed = debug_engine.parse_output(OK_OUTPUT)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["ran"], 3)
        self.assertEqual(parsed["skipped"], 1)
        self.assertEqual(parsed["cases"], [])

    def test_pytest_style_failure(self):
        output = ("=========================== test session starts ===========================\n"
                  "FAILED tests/test_api.py::test_login - assert 401 == 200\n"
                  "========================= 1 failed, 2 passed in 0.12s ========================\n")
        parsed = debug_engine.parse_output(output)
        self.assertFalse(parsed["ok"])
        self.assertEqual(parsed["runner"], "pytest")
        self.assertEqual(parsed["failures"], 1)
        self.assertEqual(parsed["cases"][0]["test"], "tests/test_api.py::test_login")

    def test_unknown_output_is_not_treated_as_success(self):
        parsed = debug_engine.parse_output("boom", fallback_ok=None)
        self.assertFalse(parsed["ok"])
        self.assertFalse(parsed["recognized"])
        self.assertTrue(parsed["suggestions"])

    def test_snippet_reads_around_the_line(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            target = root / "tests" / "test_calc.py"
            target.parent.mkdir(parents=True)
            target.write_text("one\ntwo\nthree\nfour\nfive\n", encoding="utf-8")
            snippet = debug_engine._snippet(root, f"{target}:3")
            self.assertIsNotNone(snippet)
            self.assertEqual(snippet["path"], "tests/test_calc.py")
            self.assertIn("three", snippet["code"])
            self.assertIsNone(debug_engine._snippet(root, "C:/elsewhere/file.py:3"))

    def test_snippet_accepts_an_unresolved_root(self):
        # Windows can hand back paths via 8.3 short names (e.g. RUNNER~1) that
        # resolve() expands; the containment check must compare like with like.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            target = root / "pkg" / "mod.py"
            target.parent.mkdir(parents=True)
            target.write_text("a\nb\nc\n", encoding="utf-8")
            unresolved = root / "pkg" / ".."
            snippet = debug_engine._snippet(unresolved, f"{target}:2")
            self.assertIsNotNone(snippet)
            self.assertEqual(snippet["path"], "pkg/mod.py")
            self.assertIn("b", snippet["code"])


class DiagnoseTests(_Isolated):
    def test_diagnose_persists_a_run_with_snippets(self):
        root = self._project()
        result = debug_engine.diagnose(str(root), tester=_failing)
        self.assertFalse(result["passed"])
        self.assertTrue(result["snippets"])
        record = debug_engine.run_record(result["run_id"])
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["summary"]["errors"], 1)

    def test_diagnose_of_a_green_suite(self):
        root = self._project()
        result = debug_engine.diagnose(
            str(root), tester=lambda path: {"ok": True, "output": OK_OUTPUT})
        self.assertTrue(result["passed"])


class RepairTests(_Isolated):
    def test_repair_applies_a_fix_and_verifies(self):
        root = self._project()

        def tester(path):
            fixed = (Path(path) / "a.py").read_text(encoding="utf-8") == "value = 2\n"
            return {"ok": fixed, "code": 0 if fixed else 1, "command": "fake",
                    "output": OK_OUTPUT if fixed else FAIL_OUTPUT.format(
                        test_file=Path(path) / "tests" / "test_calc.py")}

        result = debug_engine.repair(str(root), confirm=True, max_rounds=1,
                                     chat=_edit_chat("value = 2\n"), tester=tester)
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "fixed")
        self.assertEqual((root / "a.py").read_text(encoding="utf-8"), "value = 2\n")
        self.assertEqual(debug_engine.run_record(result["run_id"])["status"], "fixed")

    def test_repair_rolls_back_when_tests_stay_red(self):
        root = self._project()
        result = debug_engine.repair(str(root), confirm=True, max_rounds=1,
                                     chat=_edit_chat("value = 99\n"), tester=_failing)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual((root / "a.py").read_text(encoding="utf-8"), "value = 1\n")

    def test_repair_needs_confirmation(self):
        root = self._project()
        with self.assertRaises(PermissionError):
            debug_engine.repair(str(root), confirm=False, chat=_edit_chat("x\n"),
                                tester=_failing)

    def test_repair_refuses_jarvis_own_source(self):
        with self.assertRaises(PermissionError):
            debug_engine.repair(str(ROOT), confirm=True, chat=_edit_chat("x\n"),
                                tester=_failing)

    def test_repair_without_a_model_reports_needs_model(self):
        root = self._project()
        with mock.patch.object(debug_engine, "_models", return_value=None):
            result = debug_engine.repair(str(root), confirm=True, tester=_failing)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "needs_model")
        self.assertEqual((root / "a.py").read_text(encoding="utf-8"), "value = 1\n")


if __name__ == "__main__":
    unittest.main()
