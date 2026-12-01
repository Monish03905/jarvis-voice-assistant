"""Offline tests for the secure device hub and the shared task engine."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg
import backend.db as db
from backend import device_hub, owner_gateway, task_engine

PHONE = "Nothing Phone 2a Plus"
LAPTOP = "Dell laptop"


class _Isolated(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db = (db.DB_PATH, db._INITIALISED)
        db.DB_PATH = str(Path(self._tmp.name) / "hub.db")
        db._INITIALISED = False
        self._cfg = (
            cfg.OWNER_TRUSTED_DEVICES, cfg.OWNER_REQUIRE_TRUSTED,
            cfg.DEVICE_HUB_ENABLED, cfg.HUB_COMMAND_TTL, cfg.HUB_MAX_PENDING,
            cfg.TRUST_LOOPBACK, cfg.LOCAL_DEVICE_NAME,
        )
        cfg.OWNER_TRUSTED_DEVICES = "Nothing Phone 2a Plus|phone;Dell laptop|laptop"
        cfg.OWNER_REQUIRE_TRUSTED = True
        cfg.DEVICE_HUB_ENABLED = True
        cfg.HUB_COMMAND_TTL = 900
        cfg.HUB_MAX_PENDING = 50
        cfg.TRUST_LOOPBACK = True
        cfg.LOCAL_DEVICE_NAME = LAPTOP
        owner_gateway.ensure_defaults()
        device_hub.set_notifier(None)
        task_engine.set_notifier(None)

    def tearDown(self):
        (cfg.OWNER_TRUSTED_DEVICES, cfg.OWNER_REQUIRE_TRUSTED,
         cfg.DEVICE_HUB_ENABLED, cfg.HUB_COMMAND_TTL, cfg.HUB_MAX_PENDING,
         cfg.TRUST_LOOPBACK, cfg.LOCAL_DEVICE_NAME) = self._cfg
        db.DB_PATH, db._INITIALISED = self._db
        device_hub.set_notifier(None)
        task_engine.set_notifier(None)
        self._tmp.cleanup()


class DeviceRegistryTests(_Isolated):
    def test_only_trusted_devices_can_register(self):
        with self.assertRaises(PermissionError):
            device_hub.register("Random Pixel", "phone")
        device = device_hub.register(PHONE, "phone", ["notify", "tts"],
                                     "android", "1.0")
        self.assertEqual(device["status"], "online")
        self.assertIn("notify", device["capabilities"])

    def test_devices_merge_trust_with_live_state(self):
        device_hub.register(LAPTOP, "laptop", ["command"], "windows", "4.0.0")
        items = {item["name"]: item for item in device_hub.devices()}
        self.assertTrue(items[LAPTOP]["trusted"])
        self.assertTrue(items[LAPTOP]["online"])
        self.assertFalse(items[PHONE]["online"])
        self.assertTrue(items[PHONE]["trusted"])

    def test_heartbeat_and_offline(self):
        device_hub.register(PHONE, "phone")
        device_hub.offline(PHONE)
        self.assertFalse(device_hub.self_device(PHONE)["status"] == "online")
        self.assertTrue(device_hub.heartbeat(PHONE)["status"] == "online")
        with self.assertRaises(ValueError):
            device_hub.heartbeat("Nowhere")

    def test_sweep_marks_silent_devices_offline(self):
        device_hub.register(PHONE, "phone")
        with db.cursor() as c:
            c.execute("UPDATE hub_devices SET last_seen='2000-01-01T00:00:00'"
                      " WHERE name=?", (PHONE,))
        device_hub.sweep()
        self.assertEqual(device_hub.self_device(PHONE)["status"], "offline")


class CommandQueueTests(_Isolated):
    def test_commands_need_a_trusted_device(self):
        with self.assertRaises(PermissionError):
            device_hub.send("Random Pixel", "notify", {"text": "hi"})

    def test_queue_delivery_ack_and_result(self):
        sent = device_hub.send(PHONE, "notify", {"title": "Report", "text": "done"})
        self.assertEqual(sent["state"], "queued")
        outbox = device_hub.outbox(PHONE)
        self.assertEqual([item["command_id"] for item in outbox], [sent["command_id"]])
        self.assertEqual(outbox[0]["state"], "delivered")
        # Delivery is at-least-once until the device acknowledges; clients
        # deduplicate by command_id.
        self.assertEqual(device_hub.outbox(PHONE)[0]["command_id"], sent["command_id"])
        acked = device_hub.ack(sent["command_id"], PHONE)
        self.assertEqual(acked["state"], "acknowledged")
        self.assertEqual(device_hub.outbox(PHONE), [])
        done = device_hub.finish(sent["command_id"], True, {"shown": True}, device=PHONE)
        self.assertEqual(done["state"], "done")
        self.assertTrue(done["result"]["shown"])
        again = device_hub.finish(sent["command_id"], True)
        self.assertTrue(again["duplicate"])

    def test_idempotency_key_prevents_duplicate_commands(self):
        first = device_hub.send(PHONE, "notify", {"title": "A"},
                                idempotency_key="report-42")
        second = device_hub.send(PHONE, "notify", {"title": "B"},
                                 idempotency_key="report-42")
        self.assertEqual(first["command_id"], second["command_id"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(len(device_hub.commands(device=PHONE)), 1)

    def test_commands_expire_and_are_not_delivered(self):
        sent = device_hub.send(PHONE, "notify", {"title": "stale"})
        with db.cursor() as c:
            c.execute("UPDATE hub_commands SET expires_at='2000-01-01T00:00:00'"
                      " WHERE command_id=?", (sent["command_id"],))
        device_hub.sweep()
        self.assertEqual(device_hub.command(sent["command_id"])["state"], "expired")
        self.assertEqual(device_hub.outbox(PHONE), [])

    def test_cancel_and_finish_are_idempotent(self):
        sent = device_hub.send(PHONE, "notify", {"title": "x"})
        cancelled = device_hub.cancel(sent["command_id"], "owner stopped it")
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(device_hub.cancel(sent["command_id"])["state"], "cancelled")
        finished = device_hub.finish(sent["command_id"], True, {"late": True})
        self.assertEqual(finished["state"], "cancelled")
        self.assertTrue(finished["duplicate"])

    def test_offline_queue_flushes_on_reconnect(self):
        first = device_hub.send(PHONE, "notify", {"title": "one"})
        second = device_hub.send(PHONE, "command", {"text": "open notes"})
        device_hub.register(PHONE, "phone", ["notify", "command"])
        outbox = device_hub.outbox(PHONE)
        self.assertEqual([item["command_id"] for item in outbox],
                         [first["command_id"], second["command_id"]])

    def test_notify_is_a_low_risk_command(self):
        command = device_hub.notify(PHONE, "JARVIS report", "All tests pass")
        self.assertEqual(command["action"], "notify")
        self.assertEqual(command["risk"], "low")
        self.assertEqual(command["params"]["title"], "JARVIS report")

    def test_status_summarises_the_queue(self):
        device_hub.send(PHONE, "notify", {"title": "a"})
        state = device_hub.status()
        self.assertTrue(state["enabled"])
        self.assertEqual(state["pending"], 1)
        self.assertEqual(state["commands"]["queued"], 1)
        self.assertEqual({item["name"] for item in state["devices"]}, {PHONE, LAPTOP})

    def test_notifier_receives_command_updates(self):
        events: list[dict] = []
        device_hub.set_notifier(events.append)
        sent = device_hub.send(PHONE, "notify", {"title": "hi"})
        device_hub.finish(sent["command_id"], True, {"ok": True})
        self.assertGreaterEqual(len(events), 2)
        self.assertEqual(events[-1]["command"]["state"], "done")


class TaskEngineTests(_Isolated):
    def _task(self, title: str = "Check the project and fix errors") -> dict:
        return task_engine.create(title, origin=PHONE, target=LAPTOP)

    def test_tasks_require_a_trusted_target(self):
        self.assertEqual(self._task()["status"], "CREATED")
        with self.assertRaises(PermissionError):
            task_engine.create("do it", origin=PHONE, target="Random Pixel")
        self.assertEqual(task_engine.create("local work", target="laptop")["target"],
                         "laptop")

    def test_state_machine_runs_and_completes(self):
        task = self._task()
        for state in ("AUTHENTICATING", "QUEUED", "PLANNING", "RUNNING",
                      "VERIFYING", "COMPLETED"):
            task = task_engine.transition(task["task_id"], state, f"moving to {state}")
        self.assertEqual(task["status"], "COMPLETED")
        with self.assertRaises(ValueError):
            task_engine.transition(task["task_id"], "RUNNING")

    def test_invalid_transition_is_refused(self):
        task = self._task()
        with self.assertRaises(ValueError):
            task_engine.transition(task["task_id"], "RUNNING")
        same = task_engine.transition(task["task_id"], "CREATED")
        self.assertEqual(same["status"], "CREATED")

    def test_cancel_marks_the_task_and_blocks_progress(self):
        task = self._task()
        cancelled = task_engine.cancel(task["task_id"], "owner cancelled")
        self.assertEqual(cancelled["status"], "CANCELLED")
        self.assertTrue(cancelled["cancel_requested"])
        with self.assertRaises(ValueError):
            task_engine.checkpoint(task["task_id"], "too late")

    def test_checkpoints_store_progress_and_events(self):
        task = self._task()
        task_engine.transition(task["task_id"], "AUTHENTICATING")
        task_engine.transition(task["task_id"], "QUEUED")
        task_engine.transition(task["task_id"], "RUNNING")
        saved = task_engine.checkpoint(task["task_id"], "tests fixed", 40,
                                       {"files": ["app.py"]})
        self.assertEqual(saved["progress"], 40)
        self.assertEqual(saved["checkpoints"][-1]["label"], "tests fixed")
        kinds = [event["kind"] for event in task_engine.events(task["task_id"])]
        self.assertIn("checkpoint", kinds)
        self.assertIn("status", kinds)

    def test_restart_pauses_interrupted_tasks(self):
        running = self._task("running work")
        task_engine.transition(running["task_id"], "AUTHENTICATING")
        task_engine.transition(running["task_id"], "QUEUED")
        task_engine.transition(running["task_id"], "RUNNING")
        queued = self._task("queued work")
        task_engine.transition(queued["task_id"], "AUTHENTICATING")
        task_engine.transition(queued["task_id"], "QUEUED")
        paused = task_engine.recover()
        self.assertEqual([item["task_id"] for item in paused], [running["task_id"]])
        self.assertEqual(task_engine.task(running["task_id"])["status"], "PAUSED")
        self.assertEqual(task_engine.task(queued["task_id"])["status"], "QUEUED")
        resumed = task_engine.resume(running["task_id"])
        self.assertEqual(resumed["status"], "RUNNING")

    def test_failed_tasks_can_be_retried(self):
        task = self._task()
        task_engine.transition(task["task_id"], "AUTHENTICATING")
        task_engine.transition(task["task_id"], "FAILED", error="tests red")
        retried = task_engine.retry(task["task_id"])
        self.assertEqual(retried["status"], "QUEUED")
        self.assertEqual(retried["attempts"], 1)
        self.assertEqual(retried["error"], "")

    def test_tasks_can_be_reassigned_to_trusted_devices(self):
        task = self._task()
        moved = task_engine.reassign(task["task_id"], PHONE)
        self.assertEqual(moved["target"], PHONE)
        with self.assertRaises(PermissionError):
            task_engine.reassign(task["task_id"], "Random Pixel")

    def test_status_counts_active_tasks(self):
        first = self._task("one")
        task_engine.transition(first["task_id"], "AUTHENTICATING")
        task_engine.transition(first["task_id"], "QUEUED")
        task_engine.transition(first["task_id"], "RUNNING")
        self._task("two")
        status = task_engine.status()
        self.assertEqual(status["active"], 2)
        self.assertEqual(status["tasks"]["CREATED"], 1)
        self.assertEqual(status["tasks"]["RUNNING"], 1)

    def test_notifier_receives_task_updates(self):
        events: list[dict] = []
        task_engine.set_notifier(events.append)
        task = self._task()
        task_engine.transition(task["task_id"], "AUTHENTICATING")
        self.assertEqual(events[-1]["task"]["status"], "AUTHENTICATING")


class HubRouteTests(_Isolated):
    def test_hub_status_lists_trusted_devices(self):
        from fastapi.testclient import TestClient
        from unittest import mock

        from backend import main
        from backend.skills import security

        with mock.patch.object(security, "is_loopback", return_value=True):
            response = TestClient(main.app).get("/api/hub/status")
        self.assertEqual(response.status_code, 200)
        names = {item["name"] for item in response.json()["hub"]["devices"]}
        self.assertEqual(names, {PHONE, LAPTOP})

    def test_notify_ack_and_result_over_http(self):
        from fastapi.testclient import TestClient
        from unittest import mock

        from backend import main
        from backend.skills import security

        client = TestClient(main.app)
        with mock.patch.object(security, "is_loopback", return_value=True):
            sent = client.post("/api/hub/notify",
                               json={"device": PHONE, "title": "Hi", "text": "Report"})
            self.assertEqual(sent.status_code, 200, sent.text)
            command_id = sent.json()["command"]["command_id"]
            listed = client.get("/api/hub/commands", params={"device": PHONE})
            self.assertEqual(listed.status_code, 200)
            self.assertEqual(len(listed.json()["commands"]), 1)
            acked = client.post(f"/api/hub/commands/{command_id}/ack")
            self.assertEqual(acked.status_code, 200)
            done = client.post(f"/api/hub/commands/{command_id}/result",
                               json={"ok": True, "result": {"shown": True}})
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(done.json()["command"]["state"], "done")

    def test_hub_task_lifecycle_over_http(self):
        from fastapi.testclient import TestClient
        from unittest import mock

        from backend import main
        from backend.skills import security

        client = TestClient(main.app)
        with mock.patch.object(security, "is_loopback", return_value=True):
            created = client.post("/api/hub/tasks",
                                  json={"title": "check my project and fix errors",
                                        "target": LAPTOP})
            self.assertEqual(created.status_code, 200, created.text)
            task_id = created.json()["task"]["task_id"]
            for state in ("AUTHENTICATING", "QUEUED", "PLANNING", "RUNNING"):
                moved = client.post(f"/api/hub/tasks/{task_id}/status",
                                    json={"state": state})
                self.assertEqual(moved.status_code, 200, moved.text)
            point = client.post(f"/api/hub/tasks/{task_id}/checkpoint",
                                json={"label": "tests fixed", "progress": 60})
            self.assertEqual(point.status_code, 200, point.text)
            detail = client.get(f"/api/hub/tasks/{task_id}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["task"]["progress"], 60)
        self.assertTrue(detail.json()["events"])


class PairingPayloadTests(_Isolated):
    def test_pairing_payload_carries_uri_and_qr(self):
        from fastapi.testclient import TestClient
        from unittest import mock

        from backend import main

        client = TestClient(main.app)
        with mock.patch.object(main.security, "is_loopback", return_value=True):
            response = client.get("/api/pair/payload",
                                  params={"device_name": PHONE},
                                  headers={"host": "192.168.1.5:8123"})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertTrue(data["uri"].startswith("jarvis://pair?"))
        self.assertIn("code=", data["uri"])
        self.assertIn("host=192.168.1.5&", data["uri"])
        # The port comes from the Host header, not a stale config default.
        self.assertIn("port=8123", data["uri"])
        self.assertNotIn("%3A", data["uri"])
        self.assertEqual(data["device"], PHONE)


class VoiceVerifyRouteTests(_Isolated):
    def test_verify_route_guards_engine_and_audio(self):
        import base64
        import io
        import wave
        from fastapi.testclient import TestClient
        from unittest import mock

        from backend import main

        class FakeVoice:
            enrolled = False

            def verify(self, audio):
                return True, 0.99

        class FakeAgent:
            def __init__(self):
                self.voice = FakeVoice()

        client = TestClient(main.app)
        with mock.patch.object(main, "agent", None), \
                mock.patch.object(main.security, "is_loopback", return_value=True):
            cold = client.post("/api/voice/verify", json={"audio": "AAAA"})
        self.assertEqual(cold.status_code, 503)

        with mock.patch.object(main, "agent", FakeAgent()), \
                mock.patch.object(main.security, "is_loopback", return_value=True):
            unenrolled = client.post("/api/voice/verify", json={"audio": "AAAA"})
            self.assertEqual(unenrolled.status_code, 409)

            fake = FakeAgent()
            fake.voice.enrolled = True
            with mock.patch.object(main, "agent", fake):
                bad = client.post("/api/voice/verify", json={"audio": "not base64!"})
                self.assertEqual(bad.status_code, 400)

                buffer = io.BytesIO()
                with wave.open(buffer, "wb") as handle:
                    handle.setnchannels(1)
                    handle.setsampwidth(2)
                    handle.setframerate(16000)
                    handle.writeframes(b"\x00\x00" * 800)
                short = client.post("/api/voice/verify",
                                    json={"audio": base64.b64encode(buffer.getvalue()).decode()})
                self.assertEqual(short.status_code, 400)

                buffer = io.BytesIO()
                with wave.open(buffer, "wb") as handle:
                    handle.setnchannels(1)
                    handle.setsampwidth(2)
                    handle.setframerate(16000)
                    handle.writeframes(b"\x00\x00" * 16000)
                good = client.post("/api/voice/verify",
                                   json={"audio": base64.b64encode(buffer.getvalue()).decode()})
        self.assertEqual(good.status_code, 200, good.text)
        self.assertEqual(good.json()["score"], 0.99)


if __name__ == "__main__":
    unittest.main()
