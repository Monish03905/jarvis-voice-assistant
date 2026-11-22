"""Offline tests for intent validation, context trimming and the circuit breaker."""

from __future__ import annotations

import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.brain import Brain, validate_intent


class FakeProvider:
    name = "fake"
    model = "fake-model"

    def __init__(self) -> None:
        self.down = False
        self.calls = 0

    def available(self) -> bool:
        return not self.down

    def chat(self, *args, **kwargs):
        self.calls += 1
        if self.down:
            raise RuntimeError("provider down")
        return '{"action":"get_time","parameters":{},"confidence":0.9,"speech":"Checking."}'


class IntentValidationTests(unittest.TestCase):
    def test_valid_intent_is_normalised(self):
        intent = validate_intent({
            "action": "Open_App",
            "parameters": {"name": "code", "nested": [1, 2]},
            "confidence": 3,
            "speech": "x" * 400,
        })
        self.assertEqual(intent["action"], "open_app")
        self.assertEqual(intent["parameters"], {"name": "code"})
        self.assertEqual(intent["confidence"], 1.0)
        self.assertEqual(len(intent["speech"]), 220)

    def test_rejects_non_tool_payloads(self):
        for payload in (None, [], "shutdown", {"action": ""},
                        {"action": "drop table; --"}, {"action": "rm -rf"}):
            self.assertIsNone(validate_intent(payload))

    def test_tolerates_bad_parameters(self):
        intent = validate_intent({"action": "chat", "parameters": "nope"})
        self.assertEqual(intent["parameters"], {})
        self.assertEqual(intent["confidence"], 0.6)


class TrimTests(unittest.TestCase):
    def test_keeps_recent_turns_and_clamps_long_content(self):
        messages = [{"role": "user", "content": f"m{i}"} for i in range(30)]
        messages[-1]["content"] = "z" * 6000
        kept = Brain._trim(messages, limit=6)
        self.assertEqual(len(kept), 6)
        self.assertEqual(kept[0]["content"], "m24")
        self.assertLess(len(kept[-1]["content"]), 3100)


class CircuitBreakerTests(unittest.TestCase):
    def setUp(self):
        self.brain = Brain()
        self.fake = FakeProvider()
        self.brain.providers = [self.fake]
        self.brain._active = None

    def test_three_failures_open_the_circuit(self):
        for _ in range(3):
            self.brain._mark_failure(self.fake, RuntimeError("down"))
        self.assertTrue(self.brain._cooling(self.fake))
        self.assertIsNone(self.brain._pick())

    def test_success_closes_the_circuit(self):
        for _ in range(3):
            self.brain._mark_failure(self.fake, RuntimeError("down"))
        self.brain._mark_success(self.fake)
        self.assertFalse(self.brain._cooling(self.fake))
        self.assertIs(self.brain._pick(), self.fake)

    def test_reset_restores_provider(self):
        self.fake.down = True
        for _ in range(3):
            self.brain._mark_failure(self.fake, RuntimeError("down"))
        self.fake.down = False
        self.brain.reset_circuit("fake")
        self.assertIs(self.brain._pick(), self.fake)
        self.assertEqual(self.brain.last_error, "")

    def test_health_reports_latency_and_state(self):
        self.brain._last_latency["fake"] = 12.5
        health = self.brain.health()
        self.assertTrue(health["online"])
        self.assertEqual(health["providers"][0]["last_latency_ms"], 12.5)


if __name__ == "__main__":
    unittest.main()
