"""Offline tests for developer, workflow, vision and productivity skills."""

from __future__ import annotations

import sys
import tempfile
import shutil
import unittest
import uuid
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import backend.db as db
import config as cfg
from backend.skills import devtools, email_skill, productivity, vision_extra, workflow


def _tmpdir() -> Path:
    return Path(tempfile.mkdtemp(prefix="jarvis-test-", dir=ROOT))


# CI workspaces live outside the user's home, which is the production file sandbox.
cfg.ALLOWED_FILE_ROOTS = f"{cfg.ALLOWED_FILE_ROOTS};{ROOT}"


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        workflow.cancel()
        self.name = f"test-flow-{uuid.uuid4().hex[:8]}"

    def tearDown(self):
        workflow.cancel()
        workflow.set_replaying(False)
        with db.cursor() as c:
            c.execute("DELETE FROM workflow_recordings WHERE name=?", (self.name,))

    def test_record_capture_and_replay_skip(self):
        self.assertIn("Recording", workflow.start(self.name))
        workflow.capture("open_app", {"name": "notepad"})
        workflow.capture("workflow_stop", {})
        workflow.set_replaying(True)
        workflow.capture("open_app", {"name": "ignored"})
        workflow.set_replaying(False)
        message = workflow.stop()
        self.assertIn("1 steps", message)
        steps = workflow.steps(self.name)
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["action"], "open_app")
        self.assertEqual(steps[0]["parameters"], {"name": "notepad"})
        self.assertIn(self.name, workflow.describe())

    def test_empty_recording_is_not_saved(self):
        workflow.start(self.name)
        self.assertIn("did not see", workflow.stop())
        self.assertEqual(workflow.steps(self.name), [])

    def test_remove_missing_workflow(self):
        self.assertIn("No such workflow", workflow.remove(self.name))


class DevtoolsTests(unittest.TestCase):
    def setUp(self):
        self.root = _tmpdir()
        (self.root / "app.py").write_text("print('v1')\n", encoding="utf-8")

    def tearDown(self):
        folder = Path(cfg.DATA_DIR) / "backups" / "projects"
        if folder.exists():
            for path in folder.glob(f"{self.root.name}-*.zip"):
                path.unlink(missing_ok=True)
        shutil.rmtree(self.root, ignore_errors=True)

    def test_re_safe_strips_unsafe_characters(self):
        self.assertEqual(devtools.re_safe("../../evil; rm -rf"), "evilrm-rf")

    def test_restore_rejects_path_outside_backup_folder(self):
        self.assertIn("not in the project backup folder",
                      devtools.restore_backup("../escape.zip", str(self.root)))

    def test_backup_and_restore_round_trip(self):
        self.assertIn("Backed up", devtools.backup_project(str(self.root), "unit"))
        folder = Path(cfg.DATA_DIR) / "backups" / "projects"
        archive = max(folder.glob(f"{self.root.name}-*.zip"), key=lambda p: p.stat().st_mtime)
        with zipfile.ZipFile(archive) as zf:
            self.assertIn("app.py", zf.namelist())
        (self.root / "app.py").write_text("print('broken')\n", encoding="utf-8")
        message = devtools.restore_backup(archive.name, str(self.root))
        self.assertIn("Restored", message)
        self.assertEqual((self.root / "app.py").read_text(encoding="utf-8"), "print('v1')\n")

    def test_project_summary_reports_files(self):
        summary = devtools.project_summary(str(self.root))
        self.assertIn(self.root.name, summary)
        self.assertIn("1 files", summary)
        self.assertIn("Tests: no", summary)


class CalendarTests(unittest.TestCase):
    def setUp(self):
        self.uid = f"test-phase24-{uuid.uuid4().hex}"
        self.export = _tmpdir() / "calendar.ics"

    def tearDown(self):
        with db.cursor() as c:
            c.execute("DELETE FROM events WHERE source='ics' AND external_id=?", (self.uid,))
        shutil.rmtree(self.export.parent, ignore_errors=True)

    def test_escape_and_unfold(self):
        self.assertEqual(productivity._escape("a,b;c\nd"), "a\\,b\\;c\\nd")
        self.assertEqual(productivity._unfold("SUMMARY:Long\r\n  title\r\nUID:1"),
                         ["SUMMARY:Long title", "UID:1"])

    def test_parse_time_variants(self):
        self.assertEqual(productivity._parse_time("DTSTART:20261201T090000Z"),
                         ("2026-12-01T09:00", 0))
        self.assertEqual(productivity._parse_time("DTSTART;VALUE=DATE:20261202"),
                         ("2026-12-02", 1))

    def test_import_dedupes_by_uid(self):
        text = (
            "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\n"
            f"UID:{self.uid}\r\nDTSTART:20261201T090000\r\nDTEND:20261201T100000\r\n"
            "SUMMARY:Test\\, meeting\r\nLOCATION:Room 1\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        self.assertEqual(productivity._import_text(text, "unit"), 1)
        self.assertEqual(productivity._import_text(text, "unit"), 1)
        with db.cursor() as c:
            rows = c.execute(
                "SELECT * FROM events WHERE source='ics' AND external_id=?", (self.uid,)
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "Test, meeting")
        self.assertEqual(rows[0]["starts_at"], "2026-12-01T09:00")

    def test_export_writes_calendar(self):
        message = productivity.export_calendar(str(self.export))
        self.assertIn("Exported", message)
        content = self.export.read_text(encoding="utf-8")
        self.assertIn("BEGIN:VCALENDAR", content)
        self.assertIn("END:VCALENDAR", content)


class VisionExtraTests(unittest.TestCase):
    def setUp(self):
        from PIL import Image

        self.folder = _tmpdir()
        self.blank = self.folder / "blank.png"
        Image.new("RGB", (96, 96), "white").save(self.blank)

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_blank_image_has_no_qr(self):
        self.assertIn("did not find", vision_extra.scan_qr(str(self.blank)))

    def test_blank_image_has_no_faces(self):
        message = vision_extra.detect_faces(str(self.blank))
        self.assertTrue(
            "No faces" in message or "needs a model" in message,
            message,
        )

    def test_missing_image_is_reported(self):
        self.assertIn("could not", vision_extra.scan_qr(str(self.folder / "nope.png")))


def _account(label: str = "unit") -> dict:
    return {
        "label": label,
        "display_name": label.title(),
        "address": f"{label}@example.test",
        "password": "x",
        "smtp_host": "smtp.example.test",
        "smtp_port": 587,
        "smtp_ssl": False,
        "imap_host": "imap.example.test",
        "imap_port": 993,
        "configured": True,
    }


class EmailIntelligenceTests(unittest.TestCase):
    def test_urgency_patterns(self):
        self.assertTrue(email_skill._URGENT.search("Interview deadline tomorrow"))
        self.assertFalse(email_skill._URGENT.search("Lunch plans"))
        self.assertTrue(email_skill._LOW.search("Weekly newsletter"))

    def test_triage_ranks_urgent_unread_first(self):
        rows = [
            {"sender": "mint@newsletter.test", "subject": "Weekly newsletter",
             "snippet": "unsubscribe here", "date": "", "unread": False},
            {"sender": "hr@company.test", "subject": "Interview deadline",
             "snippet": "please confirm", "date": "", "unread": True},
        ]
        with patch.object(email_skill, "_accounts", return_value={"unit": _account()}):
            with patch.object(email_skill, "_fetch_inbox", return_value=rows):
                with patch.object(email_skill, "_db_contacts", return_value=[]):
                    result = email_skill.triage(limit=5)
        lines = result.splitlines()
        self.assertIn("[urgent/unread] Interview deadline", lines[1])
        self.assertIn("routine", lines[2])

    def test_search_requires_query(self):
        self.assertIn("What should I search", email_skill.search_emails(""))


class HabitFocusDbTests(unittest.TestCase):
    def setUp(self):
        self.habit = f"unit-habit-{uuid.uuid4().hex[:8]}"
        self.label = f"unit-focus-{uuid.uuid4().hex[:8]}"

    def tearDown(self):
        with db.cursor() as c:
            c.execute(
                "DELETE FROM habit_logs WHERE habit_id IN "
                "(SELECT id FROM habits WHERE name=?)", (self.habit,)
            )
            c.execute("DELETE FROM habits WHERE name=?", (self.habit,))
            c.execute("DELETE FROM focus_sessions WHERE label=?", (self.label,))

    def test_habit_streak_and_idempotence(self):
        db.add_habit(self.habit)
        first = db.log_habit(self.habit)
        self.assertFalse(first["already"])
        self.assertEqual(first["streak"], 1)
        second = db.log_habit(self.habit)
        self.assertTrue(second["already"])
        self.assertIn(self.habit, [h["name"] for h in db.list_habits()])

    def test_habit_unknown(self):
        self.assertIsNone(db.log_habit("no-such-habit-unit"))

    def test_focus_lifecycle(self):
        session = db.start_focus(self.label, 25)
        active = db.active_focus()
        self.assertIsNotNone(active)
        self.assertGreaterEqual(active["id"], session)
        done = db.finish_focus(session)
        self.assertEqual(done["completed"], 1)
        summary = db.focus_summary(days=1)
        self.assertGreaterEqual(summary["sessions"], 1)


if __name__ == "__main__":
    unittest.main()
