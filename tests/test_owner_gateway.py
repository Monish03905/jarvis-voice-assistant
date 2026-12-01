"""Offline tests for the owner authorization gateway and trusted devices."""

from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg
import backend.db as db
from backend import owner_gateway
from backend.skills import security

PHONE = "Nothing Phone 2a Plus"


class _Isolated(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._db = (db.DB_PATH, db._INITIALISED)
        db.DB_PATH = str(Path(self._tmp.name) / "gateway.db")
        db._INITIALISED = False
        self._cfg = (
            cfg.OWNER_TRUSTED_DEVICES, cfg.OWNER_REQUIRE_TRUSTED,
            cfg.OWNER_VOICE_REQUIRED, cfg.OWNER_PIN_HASH,
            cfg.AUTH_MAX_FAILURES, cfg.TRUST_LOOPBACK,
        )
        cfg.OWNER_TRUSTED_DEVICES = "Nothing Phone 2a Plus|phone;Dell laptop|laptop"
        cfg.OWNER_REQUIRE_TRUSTED = True
        cfg.OWNER_VOICE_REQUIRED = True
        cfg.OWNER_PIN_HASH = ""
        cfg.AUTH_MAX_FAILURES = 5
        cfg.TRUST_LOOPBACK = True
        owner_gateway.ensure_defaults()

    def tearDown(self):
        (cfg.OWNER_TRUSTED_DEVICES, cfg.OWNER_REQUIRE_TRUSTED,
         cfg.OWNER_VOICE_REQUIRED, cfg.OWNER_PIN_HASH,
         cfg.AUTH_MAX_FAILURES, cfg.TRUST_LOOPBACK) = self._cfg
        db.DB_PATH, db._INITIALISED = self._db
        self._tmp.cleanup()


class TrustedDeviceTests(_Isolated):
    def test_defaults_seed_the_owners_two_devices(self):
        labels = {item["label"] for item in owner_gateway.trusted()}
        self.assertEqual(labels, {"Nothing Phone 2a Plus", "Dell laptop"})
        self.assertTrue(owner_gateway.is_trusted("  nothing phone 2A plus "))
        self.assertFalse(owner_gateway.is_trusted("Random Pixel"))

    def test_enroll_and_untrust_need_confirmation(self):
        with self.assertRaises(PermissionError):
            owner_gateway.enroll("Pixel 9")
        owner_gateway.enroll("Pixel 9", "phone", "tablet drawer", confirm=True)
        self.assertTrue(owner_gateway.is_trusted("Pixel 9"))
        with self.assertRaises(PermissionError):
            owner_gateway.untrust("Pixel 9")
        owner_gateway.untrust("Pixel 9", confirm=True)
        self.assertFalse(owner_gateway.is_trusted("Pixel 9"))

    def test_untouched_defaults_survive_bootstrap(self):
        owner_gateway.untrust("Dell laptop", confirm=True)
        owner_gateway.ensure_defaults()
        self.assertFalse(owner_gateway.is_trusted("Dell laptop"))

    def test_pairing_refuses_untrusted_devices(self):
        with self.assertRaises(ValueError):
            security.create_pairing_code("Random Pixel")
        data = security.create_pairing_code(PHONE)
        self.assertEqual(len(data["code"]), 6)
        self.assertIsNone(security.pair_device(data["code"], "Random Pixel"))
        # the code is still single-use even when the device check fails
        paired = security.pair_device(data["code"], PHONE)
        self.assertTrue(paired and paired["token"])


class GatewayRiskTests(_Isolated):
    def _authorize(self, **kwargs):
        kwargs.setdefault("source", "mobile")
        kwargs.setdefault("device", PHONE)
        return owner_gateway.authorize(**kwargs)

    def test_local_owner_runs_and_delegates_destructive_confirm(self):
        low = owner_gateway.authorize("status", local=True, source="ui")
        self.assertEqual(low["verdict"], "allow")
        high = owner_gateway.authorize("shutdown", local=True, source="ui",
                                       text="shut down the laptop")
        self.assertEqual(high["verdict"], "allow")
        self.assertEqual(high["reason"], "delegate_confirmation")
        self.assertEqual(high["risk"], "high")

    def test_remote_low_risk_runs_medium_needs_confirmation(self):
        low = self._authorize(action="status", params={"text": "what is the weather"})
        self.assertEqual(low["verdict"], "allow")
        medium = self._authorize(action="open_app", text="open chrome",
                                 nonce=owner_gateway.issue_nonce(PHONE)["nonce"])
        self.assertEqual(medium["verdict"], "needs_confirmation")
        self.assertEqual(medium["risk"], "medium")
        confirmed = self._authorize(action="open_app", text="open chrome", confirm=True,
                                    nonce=owner_gateway.issue_nonce(PHONE)["nonce"])
        self.assertEqual(confirmed["verdict"], "allow")

    def test_high_risk_needs_confirm_then_strong_auth(self):
        high = self._authorize(action="delete_file", text="delete the project folder",
                               nonce=owner_gateway.issue_nonce(PHONE)["nonce"])
        self.assertEqual(high["verdict"], "needs_confirmation")
        self.assertEqual(high["risk"], "high")
        no_pin = self._authorize(action="delete_file", text="delete the project folder",
                                 confirm=True,
                                 nonce=owner_gateway.issue_nonce(PHONE)["nonce"])
        self.assertEqual(no_pin["verdict"], "needs_strong_auth")
        cfg.OWNER_PIN_HASH = hashlib.sha256(b"2468").hexdigest()
        good = self._authorize(action="delete_file", text="delete the project folder",
                               confirm=True, pin="2468",
                               nonce=owner_gateway.issue_nonce(PHONE)["nonce"])
        self.assertEqual(good["verdict"], "allow")
        bad = self._authorize(action="delete_file", text="delete the project folder",
                              confirm=True, pin="1111",
                              nonce=owner_gateway.issue_nonce(PHONE)["nonce"])
        self.assertEqual(bad["verdict"], "needs_strong_auth")

    def test_unknown_device_is_rejected(self):
        decision = owner_gateway.authorize("status", source="mobile", device="Random Pixel")
        self.assertEqual(decision["verdict"], "denied")
        self.assertEqual(decision["reason"], "unknown_device")

    def test_remote_writes_need_a_fresh_single_use_nonce(self):
        missing = self._authorize(action="open_app", text="open chrome", confirm=True)
        self.assertEqual(missing["reason"], "missing_nonce")
        nonce = owner_gateway.issue_nonce(PHONE)["nonce"]
        first = self._authorize(action="open_app", text="open chrome", confirm=True, nonce=nonce)
        self.assertEqual(first["verdict"], "allow")
        replay = self._authorize(action="open_app", text="open chrome", confirm=True, nonce=nonce)
        self.assertEqual(replay["verdict"], "denied")
        self.assertEqual(replay["reason"], "replay")

    def test_voice_scores_and_challenges(self):
        weak = self._authorize(action="status", source="voice",
                               device=PHONE, voice={"verified": False, "score": 0.62})
        self.assertEqual(weak["verdict"], "ask_verification")
        wrong_speaker = self._authorize(action="status", source="voice",
                                        device=PHONE, voice={"verified": False, "score": 0.1})
        self.assertEqual(wrong_speaker["verdict"], "denied")
        self.assertEqual(wrong_speaker["reason"], "speaker_mismatch")
        missing = self._authorize(action="status", source="voice", device=PHONE)
        self.assertEqual(missing["reason"], "voice_required")

        challenge = owner_gateway.issue_challenge(PHONE)
        ok = self._authorize(action="status", source="voice", device=PHONE,
                             voice={"verified": True, "score": 0.93,
                                    "prompt": challenge["challenge"]})
        self.assertEqual(ok["verdict"], "allow")
        challenge2 = owner_gateway.issue_challenge(PHONE)
        bad = self._authorize(action="status", source="voice", device=PHONE,
                              voice={"verified": True, "score": 0.93,
                                     "prompt": "amber comet wrong phrase"})
        self.assertEqual(bad["verdict"], "denied")
        self.assertEqual(bad["reason"], "challenge_mismatch")
        self.assertNotEqual(challenge2["challenge"], "")

    def test_repeated_failures_trigger_emergency_lock(self):
        cfg.AUTH_MAX_FAILURES = 2
        for _ in range(2):
            owner_gateway.authorize("status", source="voice", device=PHONE,
                                    voice={"verified": False, "score": 0.05})
        self.assertTrue(owner_gateway.locked())
        blocked = owner_gateway.authorize("status", local=True, source="ui")
        self.assertEqual(blocked["verdict"], "denied")
        self.assertEqual(blocked["reason"], "owner_lock")
        # A local request can clear the lock when no PIN is configured.
        self.assertTrue(owner_gateway.unlock(pin="", local=True))
        self.assertFalse(owner_gateway.locked())

    def test_manual_lock_requires_local_or_confirm_to_unlock(self):
        owner_gateway.lock("manual test")
        self.assertTrue(owner_gateway.locked())
        with self.assertRaises(PermissionError):
            owner_gateway.unlock(confirm=False)
        self.assertTrue(owner_gateway.unlock(confirm=True))
        self.assertFalse(owner_gateway.locked())

    def test_status_surfaces_failures_and_thresholds(self):
        self._authorize(action="status", source="voice", device=PHONE,
                        voice={"verified": False, "score": 0.05})
        data = owner_gateway.status()
        self.assertGreaterEqual(data["recent_failures"], 1)
        self.assertEqual(len(data["trusted_devices"]), 2)
        self.assertFalse(data["pin_configured"])


class GatewayRouteTests(_Isolated):
    def test_status_route_reports_trusted_devices(self):
        from fastapi.testclient import TestClient

        from backend import main

        with mock.patch.object(security, "is_loopback", return_value=True):
            response = TestClient(main.app).get("/api/owner/status")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body["locked"])
        self.assertEqual({item["label"] for item in body["trusted_devices"]},
                         {"Nothing Phone 2a Plus", "Dell laptop"})

    def test_locked_gateway_blocks_api_but_allows_unlock(self):
        from fastapi.testclient import TestClient

        from backend import main

        owner_gateway.lock("test")
        client = TestClient(main.app)
        with mock.patch.object(security, "is_loopback", return_value=True):
            blocked = client.get("/api/devices")
            allowed = client.get("/api/owner/status")
        self.assertEqual(blocked.status_code, 423)
        self.assertEqual(allowed.status_code, 200)


if __name__ == "__main__":
    unittest.main()
