"""Production-readiness tests: logging, versioning, diagnostics redaction."""

from __future__ import annotations

import json
import logging
import logging.handlers
import re
import unittest
from pathlib import Path
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg
from backend import diagnostics


class VersionTests(unittest.TestCase):
    def test_semver_shape(self):
        self.assertRegex(cfg.VERSION, r"^\d+\.\d+\.\d+$")

    def test_status_json_matches(self):
        status_path = ROOT / "status.json"
        if not status_path.exists():
            self.skipTest("status.json is a local runtime cache (gitignored)")
        status = json.loads(status_path.read_text(encoding="utf-8"))
        self.assertEqual(status["version"], cfg.VERSION)


class LoggingTests(unittest.TestCase):
    def test_setup_logging_is_idempotent_and_rotates(self):
        cfg.setup_logging()
        cfg.setup_logging()
        root = logging.getLogger()
        files = [
            h for h in root.handlers
            if isinstance(h, logging.handlers.RotatingFileHandler)
        ]
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].maxBytes, 5_000_000)
        self.assertEqual(files[0].backupCount, 3)

    def test_log_line_reaches_the_file(self):
        cfg.setup_logging()
        logging.getLogger("jarvis.test").info("diagnostics probe line")
        text = (Path(cfg.LOG_DIR) / "jarvis.log").read_text(encoding="utf-8", errors="replace")
        self.assertIn("diagnostics probe line", text)


class RedactionTests(unittest.TestCase):
    def test_masks_email_local_part(self):
        self.assertEqual(
            diagnostics.redact("mail monish.rao@example.com now"),
            "mail m***@example.com now",
        )

    def test_masks_api_keys(self):
        masked = diagnostics.redact("key sk-abcdefgh12345678 and 0123456789abcdef0123456789abcdef")
        self.assertNotIn("sk-abcdefgh12345678", masked)
        self.assertNotIn("0123456789abcdef0123456789abcdef", masked)
        self.assertIn("<redacted>", masked)


class DiagnosticsTests(unittest.TestCase):
    def test_collect_is_offline_and_secret_free(self):
        data = diagnostics.collect(include_logs=False, include_network=False)
        for key in ("generated_at", "version", "environment", "settings",
                    "security", "capabilities", "database", "plugins", "mcp"):
            self.assertIn(key, data)
        self.assertEqual(data["version"], cfg.VERSION)
        self.assertNotIn("log_tail", data)

        blob = json.dumps(data).lower()
        secrets = [
            getattr(cfg, name, "") for name in (
                "GEMINI_API_KEY", "OPENAI_API_KEY", "CLAUDE_API_KEY",
                "ELEVENLABS_API_KEY", "WEATHER_API_KEY", "NEWS_API_KEY",
                "HASS_TOKEN",
            )
        ]
        secrets += [account.get("password", "") for account in cfg.EMAIL_ACCOUNTS.values()]
        for value in secrets:
            if value and len(str(value)) >= 6:
                self.assertNotIn(str(value).lower(), blob)

    def test_capabilities_expose_pending_items(self):
        data = diagnostics.collect(include_logs=False, include_network=False)
        summary = data["capabilities"]["summary"]
        self.assertGreater(summary["total"], 0)
        self.assertIsInstance(data["capabilities"]["not_ready"], list)

    def test_log_tail_is_redacted(self):
        cfg.setup_logging()
        logging.getLogger("jarvis.test").warning(
            "contact monish.rao@example.com with sk-abcdefgh12345678"
        )
        tail = diagnostics._log_tail(20)
        joined = "\n".join(tail)
        self.assertNotIn("monish.rao@example.com", joined)
        self.assertNotIn("sk-abcdefgh12345678", joined)


class InstallerTests(unittest.TestCase):
    def test_installer_and_ci_exist(self):
        self.assertTrue((ROOT / "install.ps1").exists())
        workflow = ROOT / ".github" / "workflows" / "ci.yml"
        self.assertTrue(workflow.exists())
        text = workflow.read_text(encoding="utf-8")
        for token in ("unittest discover", "npm ci", "windows-latest"):
            self.assertIn(token, text)

    def test_diagnose_tool_writes_bundle(self):
        import tempfile

        sys.path.insert(0, str(ROOT / "tools"))
        import diagnose

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(diagnostics, "collect", return_value={
                    "generated_at": "2026-11-22T00:00:00", "version": cfg.VERSION,
                    "log_tail": ["line"],
                }):
            argv = ["diagnose.py", "--out", tmp]
            import contextlib
            import io

            with patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(diagnose.main(), 0)
            bundles = list(Path(tmp).glob("jarvis-diagnostics-*.zip"))
            self.assertEqual(len(bundles), 1)
            import zipfile

            with zipfile.ZipFile(bundles[0]) as bundle:
                self.assertIn("diagnostics.json", bundle.namelist())
                self.assertIn("jarvis.log.tail", bundle.namelist())


if __name__ == "__main__":
    unittest.main()
