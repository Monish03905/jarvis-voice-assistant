"""Tests for the autonomous software factory (offline, deterministic)."""

from __future__ import annotations

import gc
import json
import sys
import tempfile
import unittest
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg
import backend.db as db
from backend import software_factory


def _offline(prompt, **kwargs):
    raise RuntimeError("model unavailable in tests")


def _tailored(prompt, **kwargs):
    return json.dumps({
        "app_name": "Mileage Tracker",
        "summary": "Track trips and fuel costs.",
        "entity": "trip",
        "plural": "trips",
        "fields": [
            {"name": "route", "type": "text", "required": True},
            {"name": "distance_km", "type": "float", "required": True},
            {"name": "driven_on", "type": "date", "required": True},
            {"name": "notes", "type": "longtext", "required": False},
        ],
        "features": ["authentication", "dashboard"],
    })


class _Isolated(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db = (db.DB_PATH, db._INITIALISED)
        db.DB_PATH = str(Path(self._tmp.name) / "test.db")
        db._INITIALISED = False
        self._flags = (cfg.SOFTWARE_ENABLED, cfg.SOFTWARE_DIR, cfg.SOFTWARE_MAX_FIX_ROUNDS)
        cfg.SOFTWARE_ENABLED = True
        cfg.SOFTWARE_DIR = Path(self._tmp.name) / "software"
        cfg.SOFTWARE_MAX_FIX_ROUNDS = 0

    def tearDown(self):
        cfg.SOFTWARE_ENABLED, cfg.SOFTWARE_DIR, cfg.SOFTWARE_MAX_FIX_ROUNDS = self._flags
        db.DB_PATH, db._INITIALISED = self._db
        gc.collect()
        self._tmp.cleanup()


class SpecTests(unittest.TestCase):
    def test_expense_goal_uses_expense_preset(self):
        spec = software_factory._fallback_spec(
            "build me an expense manager with login and a dashboard")
        self.assertEqual(spec["entity"], "expense")
        self.assertEqual(spec["plural"], "expenses")
        self.assertIn("amount", [field["name"] for field in spec["fields"]])
        self.assertEqual(spec["source"], "preset")

    def test_unknown_goal_uses_generic_preset(self):
        spec = software_factory._fallback_spec("build me something useful")
        self.assertEqual(spec["entity"], "item")
        self.assertGreaterEqual(len(spec["fields"]), 3)

    def test_invalid_model_output_falls_back(self):
        spec = software_factory._clean_spec(
            {"entity": "users", "fields": [{"name": "id"}]}, "expense tracker")
        self.assertEqual(spec["source"], "preset")
        self.assertEqual(spec["entity"], "expense")

    def test_model_spec_is_accepted_and_sanitised(self):
        spec = software_factory._clean_spec(json.loads(_tailored("")), "mileage app")
        self.assertEqual(spec["source"], "model")
        self.assertEqual(spec["entity"], "trip")
        self.assertEqual(spec["app_name"], "Mileage Tracker")
        self.assertEqual(len(spec["fields"]), 4)

    def test_generated_python_compiles_and_has_no_tokens(self):
        spec = software_factory._fallback_spec("expense manager")
        arch = software_factory._architecture(spec)
        files = software_factory._render_files(spec, arch)
        self.assertGreaterEqual(len(files), 15)
        for name, content in files.items():
            self.assertNotIn("@@", content, name)
            if name.endswith(".py"):
                compile(content, name, "exec")


class BuildTests(_Isolated):
    def test_disabled_flag_blocks_build(self):
        cfg.SOFTWARE_ENABLED = False
        result = software_factory.run("anything", chat=_offline)
        self.assertFalse(result["ok"])

    def test_cancel_unknown_build(self):
        self.assertFalse(software_factory.request_cancel(999_999))

    def test_end_to_end_build_and_preview(self):
        result = software_factory.run(
            "build me an expense manager with authentication, dashboard, "
            "database and APIs", chat=_offline)
        self.assertTrue(result["ok"], result)
        build = result["build"]
        self.assertEqual(build["status"], "done")
        self.assertEqual(build["progress"], 100)
        self.assertRegex(build["slug"], r"^[a-z0-9-]+$")

        project = Path(build["path"])
        for name in ("main.py", "app.py", "routes.py", "models.py",
                     "database.py", "auth.py", "migrations/001_init.sql",
                     "static/index.html", "static/app.js", "static/styles.css",
                     "tests/test_app.py", "requirements.txt", "Dockerfile",
                     ".env.example", "README.md"):
            self.assertTrue((project / name).is_file(), name)

        stages = {entry["name"]: entry["status"] for entry in build["stages"]}
        for name in software_factory._STAGE_ORDER:
            self.assertEqual(stages.get(name), "ok", name)

        report = build["report"]
        self.assertTrue(report["tests"]["ok"])
        self.assertGreaterEqual(report["tests"]["tests_run"] or 0, 6)
        self.assertEqual(report["security"]["findings"], [])
        self.assertTrue(report["deploy"]["prepared"])
        self.assertFalse(report["deploy"]["deployed"])
        self.assertEqual(report["spec"]["entity"], "expense")

        preview = software_factory.preview(build["id"])
        self.assertTrue(preview["ok"], preview)
        try:
            health = httpx.get(preview["url"] + "/healthz", timeout=5.0, trust_env=False)
            self.assertEqual(health.status_code, 200)
            self.assertEqual(health.json()["status"], "ok")
        finally:
            software_factory.stop_preview(build["id"])
        self.assertIsNone(software_factory.build(build["id"])["url"])

    def test_model_tailored_build(self):
        result = software_factory.run("track my car trips", chat=_tailored)
        self.assertTrue(result["ok"], result)
        build = result["build"]
        self.assertEqual(build["status"], "done")
        self.assertEqual(build["spec"]["source"], "model")
        self.assertEqual(build["spec"]["entity"], "trip")
        project = Path(build["path"])
        self.assertIn("Mileage Tracker",
                      (project / "static" / "index.html").read_text(encoding="utf-8"))
        self.assertIn("trips", (project / "routes.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
