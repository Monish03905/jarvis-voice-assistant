"""Offline tests for voice preprocessing helpers."""

from __future__ import annotations

import unittest
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.voice import Transcriber, preprocess


class PreprocessTests(unittest.TestCase):
    def test_int16_audio_is_scaled(self):
        audio = np.full(1600, 16000, dtype=np.int16)
        out = preprocess(audio)
        self.assertEqual(out.dtype, np.float32)
        self.assertLessEqual(float(np.max(np.abs(out))), 1.0)

    def test_silence_is_attenuated(self):
        silence = np.zeros(3200, dtype=np.int16)
        out = preprocess(silence)
        self.assertEqual(out.size, 3200)
        self.assertLess(float(np.max(np.abs(out))), 1e-4)

    def test_empty_audio_survives(self):
        self.assertEqual(preprocess(np.zeros(0, dtype=np.int16)).size, 0)


class LanguageTests(unittest.TestCase):
    def test_indian_english_maps_to_english(self):
        import config as cfg

        original = cfg.STT_LANGUAGE
        try:
            cfg.STT_LANGUAGE = "en-IN"
            self.assertEqual(Transcriber._language(), "en")
            cfg.STT_LANGUAGE = "auto"
            self.assertIsNone(Transcriber._language())
            cfg.STT_LANGUAGE = "hi"
            self.assertEqual(Transcriber._language(), "hi")
        finally:
            cfg.STT_LANGUAGE = original


if __name__ == "__main__":
    unittest.main()
