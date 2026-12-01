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


class WavDecodeTests(unittest.TestCase):
    @staticmethod
    def _wav(samples, sr=16000, channels=1) -> bytes:
        import io
        import wave

        pcm = np.clip(np.asarray(samples), -32768, 32767).astype(np.int16)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as handle:
            handle.setnchannels(channels)
            handle.setsampwidth(2)
            handle.setframerate(sr)
            handle.writeframes(pcm.tobytes())
        return buffer.getvalue()

    def test_decodes_and_resamples_to_16k(self):
        from backend.voice import SAMPLE_RATE, decode_wav_bytes

        t = np.arange(int(8000 * 1.0)) / 8000.0
        audio = decode_wav_bytes(self._wav(np.sin(2 * np.pi * 220 * t) * 8000, sr=8000))
        self.assertEqual(audio.dtype, np.float32)
        self.assertLessEqual(abs(audio.size - SAMPLE_RATE), 4)

    def test_stereo_is_mixed_to_mono(self):
        from backend.voice import decode_wav_bytes

        stereo = np.zeros((3200, 2), dtype=np.int16)
        stereo[:, 0] = 6000
        stereo[:, 1] = -6000
        audio = decode_wav_bytes(self._wav(stereo, channels=2))
        self.assertEqual(audio.size, 3200)
        self.assertLess(float(np.max(np.abs(audio))), 1.0)

    def test_rejects_non_wav(self):
        from backend.voice import decode_wav_bytes

        with self.assertRaises(ValueError):
            decode_wav_bytes(b"definitely not a wav file")


class MultiEnrollmentTests(unittest.TestCase):
    @staticmethod
    def _verifier(root):
        from backend.voice import SpeakerVerifier

        verifier = SpeakerVerifier.__new__(SpeakerVerifier)
        verifier.path = Path(root) / "owner.npy"
        verifier.profiles_dir = Path(root) / "profiles"
        verifier._encoder = None
        verifier._mode = "spectral"
        verifier._profiles = {}
        verifier._print = None
        return verifier

    @staticmethod
    def _voice(freq: float, seconds: float = 1.6, seed: int = 0) -> np.ndarray:
        t = np.arange(int(16000 * seconds)) / 16000.0
        envelope = 0.55 + 0.45 * np.sin(2 * np.pi * 3.0 * t + seed)
        wave_ = (np.sin(2 * np.pi * freq * t) + 0.4 * np.sin(2 * np.pi * freq * 2 * t))
        rng = np.random.default_rng(seed)
        return (wave_ * envelope * 5000 + rng.normal(0, 120, t.size)).astype(np.float32)

    def test_consistent_recordings_create_profile(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            verifier = self._verifier(tmp)
            ok, score, detail = verifier.enroll_samples(
                [self._voice(220, seed=1), self._voice(220, seed=2)], name="owner")
            self.assertTrue(ok, detail)
            self.assertGreater(score, 0.0)
            self.assertTrue(verifier.path.exists())
            self.assertEqual(detail["samples"], 2)

    def test_mismatched_recordings_are_refused(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            verifier = self._verifier(tmp)
            ok, score, detail = verifier.enroll_samples(
                [self._voice(220, seed=1), self._voice(880, seed=5)], name="owner")
            self.assertFalse(ok)
            self.assertIn("different speakers", detail["reason"])
            self.assertFalse(verifier.path.exists())

    def test_too_few_usable_samples(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            verifier = self._verifier(tmp)
            short = np.zeros(1600, dtype=np.float32)
            ok, _, detail = verifier.enroll_samples([short, short])
            self.assertFalse(ok)
            self.assertIn("two usable", detail["reason"])
