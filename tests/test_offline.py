"""Offline behavior: provider routing, local endpoints, Kimi, TTS and skills."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config as cfg
from backend import brain as brain_mod
from backend import connectivity
from backend.brain import (
    Brain,
    KimiProvider,
    LocalOpenAIProvider,
    OllamaProvider,
)


class _FakeJSON:
    def __init__(self, payload: dict):
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class _FakeStream:
    def __init__(self, lines: list[bytes]):
        self._lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self) -> None:
        return None

    def iter_lines(self):
        return iter(self._lines)


class OfflineRoutingTests(unittest.TestCase):
    def setUp(self):
        self._saved = (cfg.OFFLINE_MODE, cfg.BRAIN_PROVIDER, cfg.LOCAL_LLM_BASE_URL,
                       cfg.LOCAL_LLM_MODEL, cfg.KIMI_API_KEY)

    def tearDown(self):
        (cfg.OFFLINE_MODE, cfg.BRAIN_PROVIDER, cfg.LOCAL_LLM_BASE_URL,
         cfg.LOCAL_LLM_MODEL, cfg.KIMI_API_KEY) = self._saved

    def test_offline_on_drops_every_cloud_provider(self):
        cfg.OFFLINE_MODE = "on"
        cfg.BRAIN_PROVIDER = "auto"
        b = Brain()
        names = [p.name for p in b._eligible()]
        self.assertEqual(names, ["local", "ollama"])
        self.assertTrue(b.status()["offline"])
        self.assertTrue(b.health()["offline"])

    def test_auto_mode_without_internet_is_local_only(self):
        cfg.OFFLINE_MODE = "auto"
        cfg.BRAIN_PROVIDER = "auto"
        with patch.object(connectivity, "offline_active", return_value=True):
            b = Brain()
            self.assertEqual([p.name for p in b._eligible()], ["local", "ollama"])

    def test_online_mode_keeps_cloud_providers(self):
        cfg.OFFLINE_MODE = "off"
        cfg.BRAIN_PROVIDER = "auto"
        b = Brain()
        names = [p.name for p in b._eligible()]
        self.assertIn("kimi", names)
        self.assertIn("gemini", names)
        self.assertFalse(b.status()["offline"])

    def test_kimi_preference_falls_back_to_local(self):
        cfg.BRAIN_PROVIDER = "kimi"
        b = Brain()
        names = [p.name for p in b.providers]
        self.assertEqual(names[0], "kimi")
        self.assertIn("ollama", names)

    def test_cloud_provider_is_dropped_when_offline_turns_on(self):
        cfg.OFFLINE_MODE = "auto"
        b = Brain()
        cloud = MagicMock()
        cloud.name = "gemini"
        cloud.local = False
        local = MagicMock()
        local.name = "fake-local"
        local.local = True
        local.available.return_value = True
        b.providers = [cloud, local]
        b._active = cloud
        with patch.object(connectivity, "offline_active", return_value=True):
            self.assertIs(b._pick(), local)

    def test_offline_probe_values(self):
        cfg.OFFLINE_MODE = "on"
        self.assertTrue(connectivity.offline_active())
        cfg.OFFLINE_MODE = "off"
        self.assertFalse(connectivity.offline_active())
        cfg.OFFLINE_MODE = "auto"
        with patch.object(connectivity, "is_online", return_value=False):
            self.assertTrue(connectivity.offline_active())
        with patch.object(connectivity, "is_online", return_value=True):
            self.assertFalse(connectivity.offline_active())


class LocalProviderTests(unittest.TestCase):
    def setUp(self):
        self._saved = (cfg.LOCAL_LLM_BASE_URL, cfg.LOCAL_LLM_MODEL)

    def tearDown(self):
        cfg.LOCAL_LLM_BASE_URL, cfg.LOCAL_LLM_MODEL = self._saved

    def test_unconfigured_local_provider_is_unavailable(self):
        cfg.LOCAL_LLM_BASE_URL = ""
        cfg.LOCAL_LLM_MODEL = ""
        self.assertFalse(LocalOpenAIProvider().available())

    def test_local_provider_probes_models_endpoint(self):
        cfg.LOCAL_LLM_BASE_URL = "http://127.0.0.1:8080/v1"
        cfg.LOCAL_LLM_MODEL = "qwen3-coder-30b"
        with patch.object(brain_mod.requests, "get", return_value=_FakeJSON({})):
            provider = LocalOpenAIProvider()
            self.assertTrue(provider.available())
            self.assertTrue(provider.local)
            self.assertIn("127.0.0.1:8080", provider.base_url)

    def test_local_chat_parses_openai_response(self):
        cfg.LOCAL_LLM_BASE_URL = "http://127.0.0.1:8080/v1"
        cfg.LOCAL_LLM_MODEL = "local-model"
        payload = {"choices": [{"message": {"content": " Hello Sir. "}}]}
        with patch.object(brain_mod.requests, "post", return_value=_FakeJSON(payload)):
            reply = LocalOpenAIProvider().chat(
                "sys", [{"role": "user", "content": "hi"}], max_tokens=16)
        self.assertEqual(reply, "Hello Sir.")

    def test_local_stream_parses_sse_chunks(self):
        cfg.LOCAL_LLM_BASE_URL = "http://127.0.0.1:8080/v1"
        cfg.LOCAL_LLM_MODEL = "local-model"
        lines = [
            b'data: {"choices":[{"delta":{"content":"Hel"}}]}',
            b'data: {"choices":[{"delta":{"content":"lo"}}]}',
            b"data: [DONE]",
        ]
        with patch.object(brain_mod.requests, "post", return_value=_FakeStream(lines)):
            tokens = list(LocalOpenAIProvider().stream(
                "sys", [{"role": "user", "content": "hi"}]))
        self.assertEqual(tokens, ["Hel", "lo"])


class KimiProviderTests(unittest.TestCase):
    def setUp(self):
        self._saved = (cfg.KIMI_API_KEY, cfg.KIMI_MODEL, cfg.KIMI_REASONING_EFFORT)

    def tearDown(self):
        cfg.KIMI_API_KEY, cfg.KIMI_MODEL, cfg.KIMI_REASONING_EFFORT = self._saved

    def test_kimi_needs_a_key(self):
        cfg.KIMI_API_KEY = ""
        self.assertFalse(KimiProvider().available())
        cfg.KIMI_API_KEY = "sk-" + "x" * 30
        self.assertTrue(KimiProvider().available())
        self.assertFalse(KimiProvider().local)

    def test_kimi_payload_uses_reasoning_effort_not_temperature(self):
        cfg.KIMI_API_KEY = "sk-" + "x" * 30
        cfg.KIMI_REASONING_EFFORT = "high"
        body = KimiProvider()._payload(
            "system", [{"role": "user", "content": "hi"}],
            json_mode=False, model=None, max_tokens=64,
            temperature=0.1, stream=False,
        )
        self.assertEqual(body["model"], cfg.KIMI_MODEL)
        self.assertEqual(body["max_completion_tokens"], 64)
        self.assertEqual(body["reasoning_effort"], "high")
        self.assertNotIn("temperature", body)
        self.assertNotIn("top_p", body)
        self.assertEqual(body["messages"][0], {"role": "system", "content": "system"})

    def test_kimi_chat_returns_content(self):
        cfg.KIMI_API_KEY = "sk-" + "x" * 30
        payload = {"choices": [{"message": {"content": "K3 online."}}]}
        with patch.object(brain_mod.requests, "post", return_value=_FakeJSON(payload)):
            reply = KimiProvider().chat("sys", [{"role": "user", "content": "hi"}])
        self.assertEqual(reply, "K3 online.")


class OfflineSkillTests(unittest.TestCase):
    def test_tts_skips_edge_when_offline(self):
        from backend.voice import Speaker

        with patch.object(connectivity, "offline_active", return_value=True):
            with patch.object(cfg, "TTS_ENGINE", "edge"):
                speaker = Speaker()
                self.assertFalse(speaker._speak_chunk("offline probe phrase 9137"))

    def test_weather_news_and_research_report_offline(self):
        from backend.skills import info, news, research

        with patch.object(connectivity, "offline_active", return_value=True):
            self.assertIn("offline", info.get_weather().lower())
            self.assertIn("offline", news.get_news().lower())
            self.assertIn("offline", research.deep_research("fusion").lower())

    def test_diagnostics_reports_offline_settings(self):
        from backend import diagnostics

        data = diagnostics.collect(include_logs=False, include_network=False)
        settings = data["settings"]
        self.assertIn("offline_mode", settings)
        self.assertIn("offline_now", settings)
        self.assertIsInstance(settings["local_llm"], bool)


if __name__ == "__main__":
    unittest.main()
