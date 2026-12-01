"""Offline tests for the Windows desktop supervisor logic."""

from __future__ import annotations

import sys
import unittest
import urllib.error
import uuid
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from desktop import jarvis_tray as tray


class StateTests(unittest.TestCase):
    def test_classify_state(self):
        self.assertEqual(tray.classify_state(None, None), "ERROR")
        self.assertEqual(tray.classify_state({"version": "4.0.0"}, {"locked": True}),
                         "LOCKED")
        self.assertEqual(tray.classify_state({"version": "4.0.0"}, {"locked": False}),
                         "READY")

    def test_backend_command_uses_the_existing_launcher(self):
        command = tray.backend_command(sys.executable, 8123, no_voice=True)
        self.assertEqual(command[1], str(tray.ROOT / "start.py"))
        self.assertIn("--no-browser", command)
        self.assertEqual(command[command.index("--port") + 1], "8123")
        self.assertIn("--no-voice", command)

    def test_wait_until_ready_retries_then_succeeds(self):
        calls = {"n": 0}

        def probe(_base: str) -> bool:
            calls["n"] += 1
            return calls["n"] >= 3

        self.assertTrue(tray.wait_until_ready("http://127.0.0.1:9", timeout=5,
                                              interval=0.01, probe=probe))
        self.assertTrue(tray.wait_until_ready("http://127.0.0.1:9", timeout=0.05,
                                              interval=0.01,
                                              probe=lambda _b: False) is not None)

    def test_version_comparison(self):
        self.assertEqual(tray.version_tuple("v4.1.2"), (4, 1, 2))
        self.assertTrue(tray.is_newer("4.0.1", "4.0.0"))
        self.assertTrue(tray.is_newer("v4.1", "3.9.9"))
        self.assertFalse(tray.is_newer("4.0.0", "4.0.0"))
        self.assertFalse(tray.is_newer("3.9", "4.0.0"))

    def test_restart_budget_window(self):
        now = 1000.0
        self.assertTrue(tray._should_restart([], now))
        self.assertTrue(tray._should_restart([now - 10, now - 20], now))
        self.assertFalse(tray._should_restart([now - 10, now - 20, now - 30], now))
        self.assertTrue(tray._should_restart([now - 700, now - 800, now - 900], now))

    def test_autostart_command_quotes_pythonw(self):
        command = tray.autostart_command(r"C:\JARVIS\.venv\Scripts\pythonw.exe")
        self.assertTrue(command.startswith('"C:\\JARVIS\\.venv\\Scripts\\pythonw.exe"'))
        self.assertIn("--minimized", command)
        self.assertIn(str(tray.tray_entry()), command)


class InstanceLockTests(unittest.TestCase):
    def test_second_instance_is_refused_until_released(self):
        name = f"JARVIS-desktop-test-{uuid.uuid4().hex}"
        first = tray.InstanceLock(name)
        second = tray.InstanceLock(name)
        try:
            self.assertTrue(first.acquire())
            self.assertFalse(second.acquire())
        finally:
            first.release()
        again = tray.InstanceLock(name)
        try:
            self.assertTrue(again.acquire())
        finally:
            again.release()


class SupervisorTests(unittest.TestCase):
    def test_emergency_stop_reports_failure_when_backend_is_down(self):
        supervisor = tray.Supervisor(port=9)
        with mock.patch.object(tray, "_post_json",
                               side_effect=urllib.error.URLError("down")):
            self.assertFalse(supervisor.emergency_stop())
        self.assertNotEqual(supervisor.state, "LOCKED")

    def test_diagnostics_shape(self):
        supervisor = tray.Supervisor(port=8000)
        info = supervisor.diagnostics()
        self.assertEqual(info["port"], 8000)
        self.assertIn("state", info)
        self.assertTrue(info["log"].endswith("desktop.log"))


if __name__ == "__main__":
    unittest.main()
