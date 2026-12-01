"""Voice engine: wake word, speech-to-text, text-to-speech, speaker lock.

Pipeline
--------
openWakeWord ("hey jarvis") -> record command -> faster-whisper -> voiceprint
check -> agent. Speech is played through Edge-TTS with a British voice.

Every stage degrades gracefully: if a heavy dependency is missing the engine
falls back to a simpler implementation instead of crashing the assistant.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import numpy as np

import config as cfg
from backend import connectivity

log = logging.getLogger(__name__)

_WAKE_ASSETS = {
    "hey_jarvis_v0.1.onnx": "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/hey_jarvis_v0.1.onnx",
    "melspectrogram.onnx": "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/melspectrogram.onnx",
    "embedding_model.onnx": "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/embedding_model.onnx",
}


def _ensure_wake_assets() -> None:
    """Fetch the openWakeWord ONNX assets on first run (they are not shipped in the wheel)."""
    try:
        import shutil
        import urllib.request

        import openwakeword  # type: ignore

        base = Path(openwakeword.__file__).resolve().parent / "resources" / "models"
        base.mkdir(parents=True, exist_ok=True)
        for name, url in _WAKE_ASSETS.items():
            target = base / name
            if target.exists() and target.stat().st_size > 100_000:
                continue
            log.info("Downloading wake-word asset %s", name)
            tmp = target.with_suffix(target.suffix + ".part")
            with urllib.request.urlopen(url, timeout=45) as response, open(tmp, "wb") as handle:
                shutil.copyfileobj(response, handle)
            tmp.replace(target)
    except Exception as exc:
        log.warning("Wake-word asset download failed: %s", exc)

SAMPLE_RATE = 16000
BLOCK = 1280  # 80 ms at 16 kHz - openWakeWord's expected chunk

_PROFILE_NAME = re.compile(r"[A-Za-z0-9_-]{1,24}")


def preprocess(audio: np.ndarray, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Mono float audio with DC removal, pre-emphasis and a light noise gate."""
    x = np.asarray(audio, dtype=np.float32).flatten()
    if x.size == 0:
        return x
    if np.max(np.abs(x)) > 1.5:
        x = x / 32768.0
    x = x - float(np.mean(x))
    if not cfg.NOISE_SUPPRESSION:
        return x.astype(np.float32)
    # Pre-emphasis lifts speech over low-frequency rumbles without a scipy dependency.
    x = np.concatenate((x[:1], x[1:] - 0.97 * x[:-1])).astype(np.float32)
    frame = max(1, int(sr * 0.02))
    padded = np.pad(x, (0, (-x.size) % frame))
    frames = padded.reshape(-1, frame)
    rms = np.sqrt(np.mean(frames ** 2, axis=1) + 1e-9)
    floor = max(0.003, float(np.percentile(rms, 20)) * 1.6)
    gain = np.clip((rms - floor) / (floor + 1e-9), 0.0, 1.0)
    return (frames * gain[:, None]).flatten()[:x.size].astype(np.float32)


def decode_wav_bytes(data: bytes, target_sr: int = SAMPLE_RATE) -> np.ndarray:
    """Decode a PCM WAV upload into mono float32 audio at ``target_sr``.

    Only PCM WAV is accepted (what phones and Windows record by default);
    anything else raises ValueError so the caller can answer with a clear 400.
    """
    import io
    import wave

    if not data:
        raise ValueError("Empty audio sample.")
    if len(data) > 12_000_000:
        raise ValueError("Audio sample is too large (limit 12 MB).")
    try:
        with wave.open(io.BytesIO(data), "rb") as handle:
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            rate = handle.getframerate()
            frames = handle.readframes(handle.getnframes())
    except (wave.Error, EOFError) as exc:
        raise ValueError(f"Not a PCM WAV file: {exc}") from exc
    if width == 1:
        audio = (np.frombuffer(frames, np.uint8).astype(np.float32) - 128.0) / 128.0
    elif width == 2:
        audio = np.frombuffer(frames, np.int16).astype(np.float32)
    elif width == 3:
        raw = np.frombuffer(frames, np.uint8).reshape(-1, 3).astype(np.int32)
        values = raw[:, 0] | (raw[:, 1] << 8) | (raw[:, 2] << 16)
        values = np.where(values >= (1 << 23), values - (1 << 24), values)
        audio = values.astype(np.float32) / 256.0
    elif width == 4:
        audio = np.frombuffer(frames, np.int32).astype(np.float32) / 65536.0
    else:
        raise ValueError(f"Unsupported WAV bit depth: {width * 8} bits.")
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    audio = audio.astype(np.float32)
    if rate != target_sr and audio.size:
        duration = audio.size / float(rate)
        positions = np.linspace(0.0, audio.size - 1.0, int(duration * target_sr))
        audio = np.interp(positions, np.arange(audio.size), audio).astype(np.float32)
    return audio


# ---------------------------------------------------------------------------
# Speaker verification
# ---------------------------------------------------------------------------
class SpeakerVerifier:
    """Resemblyzer voiceprint with a numpy-only fallback."""

    def __init__(self) -> None:
        self.path = Path(cfg.VOICEPRINT_PATH)
        self.profiles_dir = Path(cfg.VOICE_PROFILES_DIR)
        self._encoder = None
        self._mode = "none"
        self._profiles: dict[str, np.ndarray] = {}
        self._print: Optional[np.ndarray] = None
        self._init_backend()
        self._load()

    def _init_backend(self) -> None:
        try:
            from resemblyzer import VoiceEncoder  # type: ignore

            self._encoder = VoiceEncoder("cpu", verbose=False)
            self._mode = "resemblyzer"
            log.info("Speaker verification: resemblyzer")
        except Exception as exc:
            log.warning("resemblyzer unavailable (%s); using spectral fallback", exc)
            self._mode = "spectral"

    # ---------------------------------------------------------------- helpers
    def _embed(self, audio: np.ndarray, sr: int = SAMPLE_RATE) -> Optional[np.ndarray]:
        audio = np.asarray(audio, dtype=np.float32).flatten()
        if audio.size < sr * 0.6:
            return None
        if np.max(np.abs(audio)) > 1.5:
            audio = audio / 32768.0
        try:
            if self._mode == "resemblyzer" and self._encoder is not None:
                from resemblyzer import preprocess_wav  # type: ignore

                wav = preprocess_wav(audio, source_sr=sr)
                vec = self._encoder.embed_utterance(wav)
            else:
                vec = self._spectral_embedding(audio, sr)
            norm = np.linalg.norm(vec)
            return vec / norm if norm else None
        except Exception as exc:
            log.warning("embedding failed: %s", exc)
            return None

    @staticmethod
    def _spectral_embedding(audio: np.ndarray, sr: int) -> np.ndarray:
        """Cheap timbre fingerprint: log-mel-ish band energies per frame."""
        frame, hop = 400, 160
        if audio.size < frame:
            audio = np.pad(audio, (0, frame - audio.size))
        frames = np.lib.stride_tricks.sliding_window_view(audio, frame)[::hop]
        window = np.hanning(frame)
        spec = np.abs(np.fft.rfft(frames * window, axis=1))
        freqs = np.fft.rfftfreq(frame, 1.0 / sr)
        bands = np.array_split(np.arange(len(freqs)), 32)
        energy = np.array([spec[:, b].mean(axis=1) for b in bands]).T
        energy = np.log(energy + 1e-8)
        feat = np.concatenate([energy.mean(axis=0), energy.std(axis=0)])
        return feat.astype(np.float64)

    def _load(self) -> None:
        if self.path.exists():
            try:
                vector = np.load(self.path)
                norm = np.linalg.norm(vector)
                if norm:
                    self._profiles["owner"] = vector / norm
            except Exception as exc:
                log.warning("Could not load voiceprint: %s", exc)
        if self.profiles_dir.exists():
            for file in sorted(self.profiles_dir.glob("*.npy")):
                if file.stem in self._profiles:
                    continue
                try:
                    vector = np.load(file)
                    norm = np.linalg.norm(vector)
                    if norm:
                        self._profiles[file.stem] = vector / norm
                except Exception as exc:
                    log.warning("Could not load voice profile %s: %s", file.name, exc)
        if self._profiles:
            self._print = self._profiles.get("owner") or next(iter(self._profiles.values()))
            log.info("Voiceprints loaded: %s (%s)", ", ".join(sorted(self._profiles)), self._mode)

    # ------------------------------------------------------------------ API
    @property
    def enrolled(self) -> bool:
        return bool(self._profiles)

    @property
    def mode(self) -> str:
        return self._mode

    def profiles(self) -> list[str]:
        return sorted(self._profiles, key=lambda name: (name != "owner", name))

    def enroll(self, audio: np.ndarray, sr: int = SAMPLE_RATE,
               name: str = "owner") -> tuple[bool, float]:
        """Build a voiceprint from several windows of the same recording."""
        audio = preprocess(audio, sr)
        if audio.size < sr * 3:
            return False, 0.0
        window = sr * 2
        vectors = []
        for start in range(0, max(1, audio.size - window), window // 2):
            vec = self._embed(audio[start:start + window], sr)
            if vec is not None:
                vectors.append(vec)
        if not vectors:
            return False, 0.0
        mean = np.mean(vectors, axis=0)
        mean /= np.linalg.norm(mean) or 1.0
        name = self._save(mean, name)
        spread = float(np.mean([np.dot(v, mean) for v in vectors]))
        return True, spread

    def _save(self, vector: np.ndarray, name: str) -> str:
        name = name if _PROFILE_NAME.fullmatch(name or "") else "owner"
        if name == "owner":
            self.path.parent.mkdir(parents=True, exist_ok=True)
            np.save(self.path, vector)
        else:
            self.profiles_dir.mkdir(parents=True, exist_ok=True)
            np.save(self.profiles_dir / f"{name}.npy", vector)
        self._profiles[name] = vector
        self._print = vector
        return name

    @staticmethod
    def _pitch(audio: np.ndarray, sr: int) -> float:
        """Median fundamental frequency; 0 when no voiced frame is found."""
        x = np.asarray(audio, dtype=np.float32).flatten()
        if x.size < sr * 0.4:
            return 0.0
        if np.max(np.abs(x)) > 1.5:
            x = x / 32768.0
        x = x - float(np.mean(x))
        frame = max(256, int(sr * 0.04))
        hop = frame // 2
        frames = np.lib.stride_tricks.sliding_window_view(x, frame)[::hop][:150]
        low, high = int(sr / 1000.0), int(sr / 60.0)
        found: list[float] = []
        for chunk in frames:
            if float(np.sqrt(np.mean(chunk ** 2))) < 0.01:
                continue
            chunk = chunk - float(np.mean(chunk))
            auto = np.correlate(chunk, chunk, "full")[frame - 1:]
            auto = auto / (auto[0] + 1e-9)
            region = auto[low:high]
            if region.size == 0:
                continue
            offset = int(np.argmax(region))
            if auto[low + offset] < 0.3:
                continue
            found.append(sr / float(low + offset))
        return float(np.median(found)) if found else 0.0

    def enroll_samples(self, samples: list[np.ndarray], name: str = "owner"
                       ) -> tuple[bool, float, dict]:
        """Build a voiceprint from several separate recordings.

        Each recording is embedded on its own. If two of them sound like
        different speakers the enrollment is refused, so a stranger cannot
        poison the owner profile by slipping a sample into the set.
        """
        vectors: list[np.ndarray] = []
        pitches: list[float] = []
        used = 0
        for audio in samples:
            raw = np.asarray(audio, dtype=np.float32)
            clean = preprocess(raw, SAMPLE_RATE)
            if clean.size < SAMPLE_RATE:
                continue
            vector = self._embed(clean, SAMPLE_RATE)
            if vector is not None:
                vectors.append(vector)
                used += 1
                pitch = self._pitch(raw, SAMPLE_RATE)
                if pitch:
                    pitches.append(pitch)
        if len(vectors) < 2:
            return False, 0.0, {
                "reason": "Need at least two usable recordings (1 second or longer each).",
                "samples": used,
            }
        if len(pitches) >= 2:
            ratio = min(pitches) / max(pitches)
            if ratio < 0.65:
                return False, round(ratio, 3), {
                    "reason": "Those recordings sound like different speakers.",
                    "pitch_ratio": round(ratio, 3),
                    "samples": used,
                }
        consistency = min(
            float(np.dot(vectors[i], vectors[j]))
            for i in range(len(vectors))
            for j in range(i + 1, len(vectors))
        )
        limit = 0.60 if self._mode == "resemblyzer" else 0.80
        if consistency < limit:
            return False, round(consistency, 3), {
                "reason": "Those recordings sound like different speakers.",
                "consistency": round(consistency, 3),
                "samples": used,
            }
        mean = np.mean(vectors, axis=0)
        mean /= np.linalg.norm(mean) or 1.0
        self._save(mean, name)
        spread = float(np.mean([np.dot(v, mean) for v in vectors]))
        return True, round(spread, 3), {
            "consistency": round(consistency, 3),
            "samples": used,
            "mode": self._mode,
        }

    def verify(self, audio: np.ndarray, sr: int = SAMPLE_RATE) -> tuple[bool, float]:
        if not cfg.VOICE_LOCK_ENABLED:
            return True, 1.0
        if not self._profiles:
            return False, 0.0
        vec = self._embed(preprocess(audio, sr), sr)
        if vec is None:
            return False, 0.0
        score = max(float(np.dot(vec, vector)) for vector in self._profiles.values())
        threshold = cfg.VOICE_MATCH_THRESHOLD
        if self._mode == "spectral":
            threshold = max(threshold, 0.88)
        return score >= threshold, round(score, 3)

    def remove(self, name: str) -> bool:
        if name not in self._profiles:
            return False
        self._profiles.pop(name, None)
        if name == "owner":
            self.path.unlink(missing_ok=True)
        (self.profiles_dir / f"{name}.npy").unlink(missing_ok=True)
        self._print = self._profiles.get("owner") or next(iter(self._profiles.values()), None)
        return True

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)
        if self.profiles_dir.exists():
            for file in self.profiles_dir.glob("*.npy"):
                file.unlink(missing_ok=True)
        self._profiles.clear()
        self._print = None


# ---------------------------------------------------------------------------
# Speech-to-text
# ---------------------------------------------------------------------------
class Transcriber:
    def __init__(self) -> None:
        self._model = None
        self._lock = threading.Lock()
        self._failed = False
        self.last_confidence = 0.0
        self.last_language = ""
        self.last_duration = 0.0

    @staticmethod
    def _language() -> Optional[str]:
        value = (cfg.STT_LANGUAGE or "auto").strip()
        if value.lower() in {"", "auto", "detect"}:
            return None
        return "en" if value.lower().startswith("en") else value

    @property
    def ready(self) -> bool:
        return self._model is not None

    def _ensure(self):
        if self._model is not None or self._failed:
            return self._model
        with self._lock:
            if self._model is not None or self._failed:
                return self._model
            try:
                from faster_whisper import WhisperModel  # type: ignore

                log.info("Loading faster-whisper model %s ...", cfg.STT_MODEL)
                self._model = WhisperModel(
                    cfg.STT_MODEL,
                    device=cfg.STT_DEVICE,
                    compute_type=cfg.STT_COMPUTE_TYPE,
                    download_root=str(cfg.MODELS_DIR),
                )
                log.info("Whisper ready.")
            except Exception as exc:
                log.error("Whisper unavailable: %s", exc)
                self._failed = True
        return self._model

    def warm(self) -> None:
        threading.Thread(target=self._ensure, daemon=True).start()

    def transcribe_details(self, audio: np.ndarray,
                           sr: int = SAMPLE_RATE) -> dict:
        audio = preprocess(audio, sr)
        if audio.size < sr * 0.25:
            return {"text": "", "confidence": 0.0, "language": "", "duration": 0.0}
        model = self._ensure()
        if model is None:
            return {"text": "", "confidence": 0.0, "language": "", "duration": 0.0}
        try:
            segments, info = model.transcribe(
                audio,
                language=self._language(),
                initial_prompt=cfg.STT_INITIAL_PROMPT or None,
                beam_size=1,
                vad_filter=True,
                vad_parameters={
                    "threshold": max(0.2, min(0.8, 0.5 + (cfg.VAD_AGGRESSIVENESS - 2) * 0.1)),
                    "min_silence_duration_ms": cfg.VAD_SILENCE_MS,
                },
                condition_on_previous_text=False,
            )
            parts = []
            logprobs = []
            for seg in segments:
                parts.append(seg.text)
                if seg.avg_logprob is not None:
                    logprobs.append(float(seg.avg_logprob))
            text = re.sub(r"\s+", " ", " ".join(parts)).strip()
            confidence = float(np.exp(np.mean(logprobs))) if logprobs else 0.0
            self.last_confidence = round(confidence, 3)
            self.last_language = getattr(info, "language", "") or ""
            self.last_duration = float(getattr(info, "duration", 0.0) or 0.0)
            return {
                "text": text,
                "confidence": round(confidence, 3),
                "language": self.last_language,
                "duration": self.last_duration,
            }
        except Exception as exc:
            log.warning("transcription failed: %s", exc)
            return {"text": "", "confidence": 0.0, "language": "", "duration": 0.0}

    def transcribe(self, audio: np.ndarray, sr: int = SAMPLE_RATE) -> str:
        details = self.transcribe_details(audio, sr)
        if details["confidence"] and details["confidence"] < cfg.STT_MIN_CONFIDENCE:
            log.info("Discarding low-confidence transcript (%.2f)", details["confidence"])
            return ""
        return details["text"]


# ---------------------------------------------------------------------------
# Text-to-speech
# ---------------------------------------------------------------------------
class Speaker:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._speaking = threading.Event()
        self._interrupted = threading.Event()
        self._started_at = 0.0
        self._proc = None
        self._pyttsx3 = None
        self._sentence = re.compile(r"[^.!?]+[.!?]?")

    @property
    def busy(self) -> bool:
        return self._speaking.is_set()

    @property
    def busy_for(self) -> float:
        return time.time() - self._started_at if self._speaking.is_set() else 0.0

    def stop(self) -> None:
        """Interrupt playback for barge-in or emergency stop."""
        self._interrupted.set()
        try:
            import sounddevice as sd  # type: ignore

            sd.stop()
        except Exception:
            pass
        proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
        if self._pyttsx3 is not None:
            try:
                self._pyttsx3.stop()
            except Exception:
                pass

    def _chunks(self, text: str) -> list[str]:
        parts = [p.strip() for p in self._sentence.findall(text or "") if p.strip()]
        return parts or ([text] if text else [])

    def speak(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        with self._lock:
            self._interrupted.clear()
            self._speaking.set()
            self._started_at = time.time()
            try:
                for chunk in self._chunks(text):
                    if self._interrupted.is_set():
                        break
                    if not self._speak_chunk(chunk) and not self._interrupted.is_set():
                        self._pyttsx3_speak(chunk)
            except Exception as exc:
                log.warning("TTS failed: %s", exc)
                try:
                    self._pyttsx3_speak(text)
                except Exception:
                    pass
            finally:
                self._speaking.clear()
                self._started_at = 0.0

    def _speak_chunk(self, text: str) -> bool:
        if cfg.TTS_ENGINE in {"off", "none", "mute"}:
            return True
        if cfg.TTS_ENGINE == "pyttsx3":
            return False
        if connectivity.offline_active():
            # Cached Edge-TTS clips still play offline; everything else goes
            # straight to the local SAPI voice instead of waiting on a timeout.
            return self._edge(text)
        if cfg.TTS_ENGINE == "elevenlabs" and cfg.ELEVENLABS_API_KEY:
            if self._elevenlabs(text):
                return True
        return self._edge(text)

    def _edge(self, text: str) -> bool:
        try:
            import edge_tts  # type: ignore
        except Exception:
            return False
        try:
            import hashlib

            cache_dir = Path(cfg.CACHE_DIR) / "tts"
            cache_dir.mkdir(parents=True, exist_ok=True)
            key = hashlib.sha1(
                f"{text}|{cfg.TTS_VOICE}|{cfg.TTS_RATE}".encode("utf-8")
            ).hexdigest()[:20]
            cached = cache_dir / f"{key}.mp3"
            if cached.exists() and cached.stat().st_size > 1024:
                return self._play_file(cached)
        except Exception:
            cached = None

        if connectivity.offline_active():
            return False

        tmp = Path(tempfile.gettempdir()) / f"jarvis_tts_{os.getpid()}_{int(time.time()*1000)}.mp3"
        try:
            async def synth():
                comm = edge_tts.Communicate(text, cfg.TTS_VOICE, rate=cfg.TTS_RATE)
                await comm.save(str(tmp))

            asyncio.run(synth())
            if cached:
                try:
                    tmp.replace(cached)
                    tmp = cached
                except Exception:
                    pass
            return self._play_file(tmp)
        except Exception as exc:
            log.debug("edge-tts failed: %s", exc)
            return False
        finally:
            if cached is None or tmp != cached:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass

    def _elevenlabs(self, text: str) -> bool:
        try:
            import requests  # local import keeps startup fast

            r = requests.post(
                f"https://api.elevenlabs.io/v1/text-to-speech/{cfg.ELEVENLABS_VOICE_ID}",
                headers={"xi-api-key": cfg.ELEVENLABS_API_KEY},
                json={"text": text, "model_id": "eleven_turbo_v2_5"},
                timeout=30,
            )
            if r.status_code != 200:
                return False
            tmp = Path(tempfile.gettempdir()) / f"jarvis_el_{int(time.time()*1000)}.mp3"
            tmp.write_bytes(r.content)
            try:
                return self._play_file(tmp)
            finally:
                tmp.unlink(missing_ok=True)
        except Exception as exc:
            log.debug("elevenlabs failed: %s", exc)
            return False

    def _play_file(self, path: Path) -> bool:
        if self._interrupted.is_set():
            return True
        try:
            import miniaudio  # type: ignore
            import sounddevice as sd  # type: ignore

            decoded = miniaudio.decode_file(str(path))
            samples = np.frombuffer(decoded.samples, dtype=np.int16)
            if decoded.nchannels > 1:
                samples = samples.reshape(-1, decoded.nchannels).mean(axis=1).astype(np.int16)
            sd.play(samples, samplerate=decoded.sample_rate, blocking=True)
            return True
        except Exception:
            pass
        # ffplay is present on most machines that already have ffmpeg
        try:
            self._proc = subprocess.Popen(
                ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(path)],
            )
            self._proc.wait(timeout=120)
            code = self._proc.returncode
            self._proc = None
            return code == 0 or self._interrupted.is_set()
        except Exception:
            self._proc = None
            return False

    def _pyttsx3_speak(self, text: str) -> None:
        if self._pyttsx3 is None:
            import pyttsx3  # type: ignore

            engine = pyttsx3.init()
            engine.setProperty("rate", int(185 * (cfg.VOICE_SPEED or 1.0)))
            engine.setProperty("volume", 0.95)
            for voice in engine.getProperty("voices"):
                if "english" in (voice.name or "").lower() and (
                    "great britain" in (voice.name or "").lower() or "george" in (voice.name or "").lower()
                ):
                    engine.setProperty("voice", voice.id)
                    break
            self._pyttsx3 = engine
        self._pyttsx3.say(text)
        self._pyttsx3.runAndWait()


# ---------------------------------------------------------------------------
# Microphone helpers
# ---------------------------------------------------------------------------
def list_microphones() -> list[dict]:
    try:
        import sounddevice as sd  # type: ignore

        devices = []
        for idx, dev in enumerate(sd.query_devices()):
            if dev.get("max_input_channels", 0) > 0:
                devices.append({"index": idx, "name": dev["name"]})
        return devices
    except Exception:
        return []


def _open_input():
    import sounddevice as sd  # type: ignore

    device = None
    if cfg.MIC_DEVICE not in (None, ""):
        try:
            device = int(cfg.MIC_DEVICE)
        except ValueError:
            device = cfg.MIC_DEVICE
    return sd.InputStream(
        channels=1,
        samplerate=SAMPLE_RATE,
        blocksize=BLOCK,
        dtype="int16",
        device=device,
    )


def record_command(max_seconds: float = 12.0, silence: float = 0.9,
                   min_seconds: float = 0.5) -> np.ndarray:
    """Standalone recording used for voice enrollment and the web UI."""
    chunks: list[np.ndarray] = []
    speech_started = False
    silent_for = 0.0
    elapsed = 0.0
    with _open_input() as stream:
        # estimate noise floor
        noise = []
        for _ in range(5):
            data, _ = stream.read(BLOCK)
            noise.append(float(np.sqrt(np.mean(data.astype(np.float32) ** 2))))
        floor = max(120.0, float(np.mean(noise)) * 2.2)
        while elapsed < max_seconds:
            data, _ = stream.read(BLOCK)
            chunks.append(data.copy())
            elapsed += BLOCK / SAMPLE_RATE
            rms = float(np.sqrt(np.mean(data.astype(np.float32) ** 2)))
            if rms > floor:
                speech_started = True
                silent_for = 0.0
            elif speech_started:
                silent_for += BLOCK / SAMPLE_RATE
            if speech_started and silent_for >= silence and elapsed >= min_seconds:
                break
    if not chunks:
        return np.zeros(0, dtype=np.int16)
    return np.concatenate(chunks).flatten()


# ---------------------------------------------------------------------------
# Wake-word engine
# ---------------------------------------------------------------------------
class VoiceEngine:
    def __init__(self) -> None:
        self.transcriber = Transcriber()
        self.speaker = Speaker()
        self._verifier: Optional[SpeakerVerifier] = None
        self._verifier_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._oww = None
        self._state_cb: Optional[Callable[[str], None]] = None

    @property
    def verifier(self) -> SpeakerVerifier:
        # Loading resemblyzer pulls in torch (~10-15 s), so do it lazily and only once.
        if self._verifier is None:
            with self._verifier_lock:
                if self._verifier is None:
                    self._verifier = SpeakerVerifier()
        return self._verifier

    @property
    def enrolled(self) -> bool:
        if self._verifier is not None:
            return self._verifier.enrolled
        if Path(cfg.VOICEPRINT_PATH).exists():
            return True
        return any(Path(cfg.VOICE_PROFILES_DIR).glob("*.npy"))

    @property
    def mode(self) -> str:
        return self._verifier.mode if self._verifier else "loading"

    def profiles(self) -> list[str]:
        if self._verifier is not None:
            return self._verifier.profiles()
        names = {path.stem for path in Path(cfg.VOICE_PROFILES_DIR).glob("*.npy")}
        if Path(cfg.VOICEPRINT_PATH).exists():
            names.add("owner")
        return sorted(names, key=lambda name: (name != "owner", name))

    def remove_profile(self, name: str) -> bool:
        if self._verifier is not None:
            return self._verifier.remove(name)
        if name == "owner":
            Path(cfg.VOICEPRINT_PATH).unlink(missing_ok=True)
        target = Path(cfg.VOICE_PROFILES_DIR) / f"{name}.npy"
        existed = target.exists()
        target.unlink(missing_ok=True)
        return existed or name == "owner"

    def forget_voiceprint(self) -> None:
        if self._verifier is not None:
            self._verifier.clear()
        else:
            Path(cfg.VOICEPRINT_PATH).unlink(missing_ok=True)
            for file in Path(cfg.VOICE_PROFILES_DIR).glob("*.npy"):
                file.unlink(missing_ok=True)

    def diagnostics(self) -> dict:
        return {
            "enrolled": self.enrolled,
            "profiles": self.profiles(),
            "verifier_mode": self.mode,
            "stt_ready": self.transcriber.ready,
            "stt_model": cfg.STT_MODEL,
            "stt_language": cfg.STT_LANGUAGE,
            "last_confidence": self.transcriber.last_confidence,
            "last_language": self.transcriber.last_language,
            "wake_engine": "openwakeword" if self._oww is not None else cfg.WAKE_ENGINE,
            "wake_threshold": cfg.WAKE_THRESHOLD,
            "vad": {"engine": cfg.VAD_ENGINE, "aggressiveness": cfg.VAD_AGGRESSIVENESS,
                    "silence_ms": cfg.VAD_SILENCE_MS},
            "noise_suppression": cfg.NOISE_SUPPRESSION,
            "echo_cancellation": cfg.ECHO_CANCELLATION,
            "echo_guard_ms": cfg.ECHO_GUARD_MS,
            "barge_in": cfg.BARGE_IN_ENABLED,
            "speaking": self.speaker.busy,
            "microphones": list_microphones(),
            "running": self.running,
        }

    # ------------------------------------------------------------------ state
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self) -> None:
        self._stop.set()

    def enroll(self, seconds: int | None = None,
               name: str = "owner") -> tuple[bool, float, str]:
        seconds = seconds or cfg.VOICE_ENROLL_SECONDS
        self.speaker.speak(
            "Please read this sentence aloud: The quick brown fox jumps over the lazy dog, "
            "and Jarvis keeps the house in order."
        )
        time.sleep(0.4)
        audio = record_command(max_seconds=seconds, silence=1.2, min_seconds=seconds * 0.5)
        ok, score = self.verifier.enroll(audio, name=name)
        if ok:
            self.speaker.speak("Voice profile saved. I will only take orders from you now.")
        else:
            self.speaker.speak("I could not capture enough speech. Please try again.")
        return ok, round(score, 3), self.verifier.mode

    def enroll_samples(self, blobs: list[bytes], name: str = "owner"
                       ) -> tuple[bool, float, str, dict]:
        verifier = self.verifier
        if verifier is None:
            return False, 0.0, "loading", {"reason": "Voice engine is still loading."}
        audios = [decode_wav_bytes(blob) for blob in blobs]
        ok, score, detail = verifier.enroll_samples(audios, name=name)
        return ok, score, verifier.mode, detail

    def test_voice(self) -> tuple[bool, float]:
        self.speaker.speak("Say a few words so I can check your voice.")
        time.sleep(0.3)
        audio = record_command(max_seconds=6, silence=0.8, min_seconds=1.0)
        return self.verifier.verify(audio)

    # ------------------------------------------------------------- wake model
    def _load_oww(self):
        if self._oww is not None:
            return self._oww
        try:
            from openwakeword.model import Model  # type: ignore

            _ensure_wake_assets()
            self._oww = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
            log.info("openWakeWord 'hey_jarvis' loaded")
            return self._oww
        except Exception as exc:
            log.warning("openWakeWord unavailable: %s", exc)
            return None

    # ------------------------------------------------------------------- loop
    def run_loop(self, on_command: Callable[[str, bool, float], None],
                 on_state: Optional[Callable[[str], None]] = None) -> None:
        """Blocking loop; start it in a daemon thread. Recovers from mic failures."""
        self._stop.clear()
        self._state_cb = on_state
        _ = self.verifier  # load the voiceprint model in this worker thread
        self.transcriber.warm()
        wake_model = self._load_oww()
        try:
            while not self._stop.is_set():
                try:
                    if wake_model is None:
                        self._whisper_loop(on_command)
                    else:
                        self._stream_loop(wake_model, on_command)
                except Exception as exc:
                    log.exception("Voice loop crashed: %s", exc)
                    self._emit("ERROR")
                    if self._stop.wait(max(1, cfg.MIC_RETRY_SECONDS)):
                        break
                    self._emit("RECONNECTING")
        finally:
            try:
                if self._oww is not None:
                    self._oww.reset()
            except Exception:
                pass

    def _stream_loop(self, wake_model, on_command) -> None:
        self._emit("LISTENING")
        buffer: list[np.ndarray] = []
        triggered = False
        speech_started = False
        silence = 0.0
        elapsed = 0.0
        guard_until = 0.0
        was_busy = False

        with _open_input() as stream:
            noise = []
            for _ in range(8):
                data, _ = stream.read(BLOCK)
                noise.append(float(np.sqrt(np.mean(data.astype(np.float32) ** 2))))
            floor = max(150.0, float(np.mean(noise)) * 2.0)

            while not self._stop.is_set():
                data, _ = stream.read(BLOCK)
                pcm = data.flatten()
                busy = self.speaker.busy

                if busy:
                    if not cfg.BARGE_IN_ENABLED or self.speaker.busy_for * 1000 < cfg.ECHO_GUARD_MS:
                        was_busy = True
                        continue
                elif was_busy:
                    was_busy = False
                    guard_until = time.time() + cfg.ECHO_GUARD_MS / 1000
                if time.time() < guard_until:
                    continue

                if not triggered:
                    try:
                        scores = wake_model.predict(pcm)
                        score = float(max(scores.values())) if scores else 0.0
                    except Exception:
                        score = 0.0
                    threshold = cfg.WAKE_THRESHOLD + (0.2 if busy else 0.0)
                    if score < threshold:
                        continue
                    if busy:
                        self.speaker.stop()
                    log.info("Wake word detected (%.2f)", score)
                    triggered = True
                    buffer = []
                    speech_started = False
                    silence = 0.0
                    elapsed = 0.0
                    try:
                        wake_model.reset()
                    except Exception:
                        pass
                    self._emit("HEARD")
                    self.speaker.speak("Yes?")
                    guard_until = time.time() + cfg.ECHO_GUARD_MS / 1000
                    self._emit("LISTENING")
                    continue

                buffer.append(pcm.copy())
                elapsed += BLOCK / SAMPLE_RATE
                rms = float(np.sqrt(np.mean(pcm.astype(np.float32) ** 2)))
                if rms > floor:
                    speech_started = True
                    silence = 0.0
                elif speech_started:
                    silence += BLOCK / SAMPLE_RATE

                silence_limit = max(0.3, cfg.VAD_SILENCE_MS / 1000)
                done = (speech_started and silence >= silence_limit and elapsed > 0.6) or elapsed > 12
                if not done:
                    continue

                triggered = False
                audio = preprocess(np.concatenate(buffer))
                self._emit("PROCESSING")
                details = self.transcriber.transcribe_details(audio)
                text = details["text"]
                if text and (not details["confidence"]
                             or details["confidence"] >= cfg.STT_MIN_CONFIDENCE):
                    self._emit("VERIFYING")
                    ok, score = self.verifier.verify(audio)
                    on_command(text, ok, score)
                self._emit("LISTENING")

    def _whisper_loop(self, on_command: Callable[[str, bool, float], None]) -> None:
        """Fallback: listen in short windows and look for the wake word."""
        self._emit("LISTENING")
        while not self._stop.is_set():
            if self.speaker.busy:
                time.sleep(0.2)
                continue
            audio = record_command(max_seconds=4.0, silence=0.7, min_seconds=0.4)
            if audio.size == 0:
                continue
            audio_f = preprocess(audio)
            text = self.transcriber.transcribe(audio_f)
            if not text:
                continue
            low = text.lower()
            if "jarvis" not in low and cfg.WAKE_WORD not in low:
                continue
            remainder = re.sub(r".*?(hey\s+)?jarvis[,:]?", "", low).strip()
            if len(remainder.split()) < 2:
                self.speaker.speak("Yes?")
                audio = record_command(max_seconds=12, silence=0.9)
                audio_f = preprocess(audio)
                remainder = self.transcriber.transcribe(audio_f)
                text = remainder
            if text:
                ok, score = self.verifier.verify(audio_f)
                on_command(text, ok, score)

    def _emit(self, state: str) -> None:
        if self._state_cb:
            try:
                self._state_cb(state)
            except Exception:
                pass

    def start(self, on_command, on_state=None) -> None:
        if os.getenv("VOICE_DISABLED", "").lower() in {"1", "true", "yes"}:
            log.info("Microphone loop disabled via VOICE_DISABLED.")
            return
        if self.running:
            return
        self._stop.clear()
        # Drain any dead thread before replacing it.
        if self._thread is not None:
            self._thread.join(timeout=1)
        self._thread = threading.Thread(
            target=self.run_loop, args=(on_command, on_state), daemon=True, name="voice-loop"
        )
        self._thread.start()
