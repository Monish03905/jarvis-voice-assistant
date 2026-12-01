"""JARVIS configuration.

Everything is overridable through environment variables or the .env file.
The defaults are tuned for a local-first setup: Ollama for reasoning,
Edge-TTS for speech, and faster-whisper for transcription.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

def _env(key: str, default: str = "") -> str:
    value = os.getenv(key)
    return default if value is None else value.strip()

def _env_bool(key: str, default: bool = False) -> bool:
    return _env(key, "true" if default else "false").lower() in {"1", "true", "yes", "on"}

def _env_int(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except ValueError:
        return default

def _env_float(key: str, default: float) -> float:
    try:
        return float(_env(key, str(default)))
    except ValueError:
        return default


# ---------------------------------------------------------------- identity
USER_NAME = _env("USER_NAME", "Sir")
ASSISTANT_NAME = _env("ASSISTANT_NAME", "JARVIS")
WAKE_WORD = _env("WAKE_WORD", "hey jarvis").lower()
USER_TITLE = _env("USER_TITLE", USER_NAME)

# ---------------------------------------------------------------- paths
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "jarvis.db"
VOICEPRINT_PATH = DATA_DIR / "voiceprint.npy"
LOG_DIR = ROOT / "logs"
ASSETS_DIR = ROOT / "assets"
FRONTEND_BUILD = ROOT / "frontend" / "build"

# Large, machine-local caches live outside OneDrive so they are not synced.
CACHE_DIR = Path(os.getenv("LOCALAPPDATA", str(DATA_DIR))) / "JARVIS"
MODELS_DIR = CACHE_DIR / "models"
CHROME_PROFILE_DIR = Path(os.getenv("JARVIS_CHROME_PROFILE", str(CACHE_DIR / "chrome-profile")))

for _d in (DATA_DIR, LOG_DIR, ASSETS_DIR, CACHE_DIR, CHROME_PROFILE_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------- brain
# auto = try Ollama first, then cloud providers that have a real key.
BRAIN_PROVIDER = _env("BRAIN_PROVIDER", "auto").lower()
OLLAMA_HOST = _env("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = _env("OLLAMA_MODEL", "qwen3.5:4b")
OLLAMA_FAST_MODEL = _env("OLLAMA_FAST_MODEL", "qwen3:0.6b")
OLLAMA_TIMEOUT = _env_int("OLLAMA_TIMEOUT", 120)

GEMINI_API_KEY = _env("GEMINI_API_KEY")
GEMINI_MODEL = _env("GEMINI_MODEL", "gemini-2.5-flash")
OPENAI_API_KEY = _env("OPENAI_API_KEY")
OPENAI_MODEL = _env("OPENAI_MODEL", "gpt-4o-mini")
CLAUDE_API_KEY = _env("CLAUDE_API_KEY")
CLAUDE_MODEL = _env("CLAUDE_MODEL", "claude-sonnet-4-20250514")

# Open-weights Kimi K3 (2.8T MoE). Cloud API by default; point BASE_URL at a
# self-hosted vLLM/SGLang server to keep even this model private.
KIMI_API_KEY = _env("KIMI_API_KEY")
KIMI_BASE_URL = _env("KIMI_BASE_URL", "https://api.moonshot.ai/v1").rstrip("/")
KIMI_MODEL = _env("KIMI_MODEL", "kimi-k3")
KIMI_REASONING_EFFORT = _env("KIMI_REASONING_EFFORT", "low").lower()  # low | high | max

# Any OpenAI-compatible local server: llama.cpp, LM Studio, vLLM, SGLang.
# This is how large open MoE weights (DeepSeek, Qwen, Kimi) run without a cloud.
LOCAL_LLM_BASE_URL = _env("LOCAL_LLM_BASE_URL").rstrip("/")
LOCAL_LLM_MODEL = _env("LOCAL_LLM_MODEL")
LOCAL_LLM_API_KEY = _env("LOCAL_LLM_API_KEY")
LOCAL_LLM_TIMEOUT = _env_int("LOCAL_LLM_TIMEOUT", 180)

# auto = probe the network; on = never touch cloud providers; off = always allow.
OFFLINE_MODE = _env("OFFLINE_MODE", "auto").lower()
if OFFLINE_MODE not in {"auto", "on", "off"}:
    OFFLINE_MODE = "auto"

AI_TEMPERATURE = _env_float("AI_TEMPERATURE", 0.6)
AI_MAX_TOKENS = _env_int("AI_MAX_TOKENS", 600)
AI_TIMEOUT = _env_int("AI_TIMEOUT", 60)
AI_DEEP_MODEL = _env("AI_DEEP_MODEL", OLLAMA_MODEL)
AI_ROUTER_ENABLED = _env_bool("AI_ROUTER_ENABLED", True)
AI_METRICS_ENABLED = _env_bool("AI_METRICS_ENABLED", True)
AI_CONTEXT_MESSAGES = _env_int("AI_CONTEXT_MESSAGES", 14)
AI_SUMMARY_TRIGGER = _env_int("AI_SUMMARY_TRIGGER", 24)
AI_BENCHMARK_TIMEOUT = _env_int("AI_BENCHMARK_TIMEOUT", 45)
OLLAMA_EMBED_MODEL = _env("OLLAMA_EMBED_MODEL", "nomic-embed-text")

# ---------------------------------------------------------------- voice
STT_MODEL = _env("STT_MODEL", "base.en")          # tiny.en is faster, small.en smarter
STT_DEVICE = _env("STT_DEVICE", "cpu")
STT_COMPUTE_TYPE = _env("STT_COMPUTE_TYPE", "int8")
WAKE_ENGINE = _env("WAKE_ENGINE", "openwakeword").lower()  # openwakeword | whisper
WAKE_THRESHOLD = _env_float("WAKE_THRESHOLD", 0.55)
MIC_DEVICE = os.getenv("MIC_DEVICE") or None

TTS_ENGINE = _env("TTS_ENGINE", "edge").lower()   # edge | elevenlabs | pyttsx3
TTS_VOICE = _env("TTS_VOICE", "en-GB-RyanNeural")
TTS_RATE = _env("TTS_RATE", "+8%")
VOICE_SPEED = _env_float("VOICE_SPEED", 1.0)
ELEVENLABS_API_KEY = _env("ELEVENLABS_API_KEY")
ELEVENLABS_VOICE_ID = _env("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM")

# Speaker lock: only accept commands from the enrolled voice.
VOICE_LOCK_ENABLED = _env_bool("VOICE_LOCK_ENABLED", True)
VOICE_MATCH_THRESHOLD = _env_float("VOICE_MATCH_THRESHOLD", 0.78)
VOICE_ENROLL_SECONDS = _env_int("VOICE_ENROLL_SECONDS", 12)
VOICE_PROFILES_DIR = DATA_DIR / "voiceprints"
VOICE_PROFILES_DIR.mkdir(parents=True, exist_ok=True)

# Multi-language / Indian English / Roman Telugu support.
STT_LANGUAGE = _env("STT_LANGUAGE", "auto")  # auto | en | te | hi
STT_INITIAL_PROMPT = _env(
    "STT_INITIAL_PROMPT",
    "Jarvis, open VS Code, volume penchu, tindi chesanu, weather in Vijayawada, "
    "send message to Ravi on WhatsApp.",
)
STT_MIN_CONFIDENCE = _env_float("STT_MIN_CONFIDENCE", 0.45)
VAD_ENGINE = _env("VAD_ENGINE", "auto").lower()  # auto | webrtcvad | energy
VAD_AGGRESSIVENESS = _env_int("VAD_AGGRESSIVENESS", 2)
VAD_SILENCE_MS = _env_int("VAD_SILENCE_MS", 850)
NOISE_SUPPRESSION = _env_bool("NOISE_SUPPRESSION", True)
ECHO_CANCELLATION = _env_bool("ECHO_CANCELLATION", True)
ECHO_GUARD_MS = _env_int("ECHO_GUARD_MS", 350)
BARGE_IN_ENABLED = _env_bool("BARGE_IN_ENABLED", True)
MIC_RETRY_SECONDS = _env_int("MIC_RETRY_SECONDS", 5)
VOICE_STYLE = _env("VOICE_STYLE", "assistant").lower()  # casual | professional | developer | assistant

# ---------------------------------------------------------------- safety
CONFIRM_DESTRUCTIVE = _env_bool("CONFIRM_DESTRUCTIVE", True)
CONFIRM_TTL_SECONDS = _env_int("CONFIRM_TTL_SECONDS", 25)
ALLOW_POWER_ACTIONS = _env_bool("ALLOW_POWER_ACTIONS", True)
ALLOW_SHELL = _env_bool("ALLOW_SHELL", False)
ALLOW_FILE_DELETE = _env_bool("ALLOW_FILE_DELETE", True)
PRIVACY_ON_START = _env_bool("PRIVACY_ON_START", False)
REQUIRE_SECOND_FACTOR = _env_bool("REQUIRE_SECOND_FACTOR", True)
SECOND_FACTOR_TTL = _env_int("SECOND_FACTOR_TTL", 90)
SECOND_FACTOR_DIGITS = _env_int("SECOND_FACTOR_DIGITS", 4)
AUDIT_ENABLED = _env_bool("AUDIT_ENABLED", True)
SESSION_TTL_HOURS = _env_int("SESSION_TTL_HOURS", 72)
PAIRING_TTL_SECONDS = _env_int("PAIRING_TTL_SECONDS", 180)
REMOTE_ACCESS_ENABLED = _env_bool("REMOTE_ACCESS_ENABLED", True)
RATE_LIMIT_PER_MINUTE = _env_int("RATE_LIMIT_PER_MINUTE", 180)
ALLOWED_FILE_ROOTS = _env(
    "ALLOWED_FILE_ROOTS", f"{Path.home()}"
)
ADMIN_ACTIONS_ALLOWED = _env_bool("ADMIN_ACTIONS_ALLOWED", False)

# ---------------------------------------------------------------- developer automation
DEV_ROOTS = _env("DEV_ROOTS", "")  # extra ;-separated folders the agent may edit
DEV_COMMAND_TIMEOUT = _env_int("DEV_COMMAND_TIMEOUT", 300)
ALLOW_GIT_PUSH = _env_bool("ALLOW_GIT_PUSH", False)
ALLOW_DEPENDENCY_INSTALL = _env_bool("ALLOW_DEPENDENCY_INSTALL", False)
ALLOW_DEV_SERVERS = _env_bool("ALLOW_DEV_SERVERS", True)

# ---------------------------------------------------------------- memory / RAG
MEMORY_VECTOR_SEARCH = _env("MEMORY_VECTOR_SEARCH", "auto").lower()  # auto | off | ollama
MEMORY_EXTRACT_ENABLED = _env_bool("MEMORY_EXTRACT_ENABLED", True)
MEMORY_DEFAULT_TTL_DAYS = _env_int("MEMORY_DEFAULT_TTL_DAYS", 0)  # 0 = never expires
KNOWLEDGE_DIRS = _env("KNOWLEDGE_DIRS", str(Path.home() / "Documents"))
MAX_KNOWLEDGE_FILE_MB = _env_int("MAX_KNOWLEDGE_FILE_MB", 25)

# ---------------------------------------------------------------- autonomy
MAX_PARALLEL_STEPS = _env_int("MAX_PARALLEL_STEPS", 4)
STEP_TIMEOUT_SECONDS = _env_int("STEP_TIMEOUT_SECONDS", 90)
PLAN_TIMEOUT_SECONDS = _env_int("PLAN_TIMEOUT_SECONDS", 600)
STEP_MAX_RETRIES = _env_int("STEP_MAX_RETRIES", 1)
SCHEDULER_ENABLED = _env_bool("SCHEDULER_ENABLED", True)

# ------------------------------------------- agents, evolution, coding factory
AGENTS_ENABLED = _env_bool("AGENTS_ENABLED", True)
AGENT_MAX_STEPS = max(1, min(_env_int("AGENT_MAX_STEPS", 6), 10))
EVOLUTION_ENABLED = _env_bool("EVOLUTION_ENABLED", True)
EVOLUTION_MAX_FILES = max(1, min(_env_int("EVOLUTION_MAX_FILES", 4), 8))
EVOLUTION_MAX_FILE_KB = max(8, min(_env_int("EVOLUTION_MAX_FILE_KB", 120), 400))
FACTORY_ENABLED = _env_bool("FACTORY_ENABLED", True)
FACTORY_MAX_ITERATIONS = max(1, min(_env_int("FACTORY_MAX_ITERATIONS", 3), 5))
FACTORY_STEP_TIMEOUT = max(30, _env_int("FACTORY_STEP_TIMEOUT", 600))

# ------------------------------------------------------- software factory
# Builds complete runnable projects (not edits to existing ones). Generated
# projects live under DATA_DIR/software; nothing is deployed automatically.
SOFTWARE_ENABLED = _env_bool("SOFTWARE_ENABLED", True)
SOFTWARE_DIR = Path(_env("SOFTWARE_DIR", str(DATA_DIR / "software")))
SOFTWARE_MAX_FIX_ROUNDS = max(0, min(_env_int("SOFTWARE_MAX_FIX_ROUNDS", 2), 4))
SOFTWARE_RUN_TIMEOUT = max(30, _env_int("SOFTWARE_RUN_TIMEOUT", 120))

# ------------------------------------------------- debug / self-improvement
DEBUG_ENABLED = _env_bool("DEBUG_ENABLED", True)
DEBUG_MAX_FIX_ROUNDS = max(0, min(_env_int("DEBUG_MAX_FIX_ROUNDS", 2), 4))
EVOLUTION_ISOLATE = _env_bool("EVOLUTION_ISOLATE", True)
SKILL_VERSIONING = _env_bool("SKILL_VERSIONING", True)

# ------------------------------------------- personal device ecosystem (gateway)
# Only the owner's own devices are trusted. Anything else is refused at pairing
# time unless it is explicitly enrolled.
OWNER_TRUSTED_DEVICES = _env(
    "OWNER_TRUSTED_DEVICES", "Nothing Phone 2a Plus|phone;Dell laptop|laptop"
)
OWNER_REQUIRE_TRUSTED = _env_bool("OWNER_REQUIRE_TRUSTED", True)
OWNER_VOICE_REQUIRED = _env_bool("OWNER_VOICE_REQUIRED", True)
OWNER_PIN_HASH = (_env("OWNER_PIN_HASH", "") or "").strip().lower()
AUTH_MAX_FAILURES = max(2, _env_int("AUTH_MAX_FAILURES", 5))
AUTH_FAILURE_WINDOW_MINUTES = max(1, _env_int("AUTH_FAILURE_WINDOW_MINUTES", 15))
AUTH_LOCK_MINUTES = max(1, _env_int("AUTH_LOCK_MINUTES", 30))
GATEWAY_CHALLENGE_TTL = max(30, _env_int("GATEWAY_CHALLENGE_TTL", 120))
GATEWAY_NONCE_TTL = max(60, _env_int("GATEWAY_NONCE_TTL", 300))

# ------------------------------------------------ secure device hub & tasks
# Commands are queued per device, delivered over the paired WebSocket and
# acknowledged; the database is the source of truth, not the socket.
DEVICE_HUB_ENABLED = _env_bool("DEVICE_HUB_ENABLED", True)
LOCAL_DEVICE_NAME = _env("LOCAL_DEVICE_NAME", "Dell laptop").strip() or "Dell laptop"
HUB_COMMAND_TTL = max(30, _env_int("HUB_COMMAND_TTL", 900))
HUB_MAX_PENDING = max(10, _env_int("HUB_MAX_PENDING", 200))
HUB_MAX_COMMANDS_KEPT = max(50, _env_int("HUB_MAX_COMMANDS_KEPT", 1000))
HUB_HEARTBEAT_TIMEOUT = max(30, _env_int("HUB_HEARTBEAT_TIMEOUT", 120))
TASK_MAX_CHECKPOINTS = max(5, _env_int("TASK_MAX_CHECKPOINTS", 50))
TASK_MAX_EVENTS = max(50, _env_int("TASK_MAX_EVENTS", 500))

# ---------------------------------------------------------------- calendar
CALENDAR_ICS_URL = _env("CALENDAR_ICS_URL")
CALENDAR_ICS_PATHS = _env("CALENDAR_ICS_PATHS", "")

# ---------------------------------------------------------------- production
LOG_JSON = _env_bool("LOG_JSON", False)
BACKUP_INTERVAL_HOURS = _env_int("BACKUP_INTERVAL_HOURS", 24)
BACKUP_KEEP = _env_int("BACKUP_KEEP", 7)
MOBILE_ENABLED = _env_bool("MOBILE_ENABLED", True)
REQUEST_ID_HEADER = "X-Request-ID"
TRUST_LOOPBACK = _env_bool("TRUST_LOOPBACK", True)

# ---------------------------------------------------------------- services
WEATHER_API_KEY = _env("WEATHER_API_KEY")       # optional; Open-Meteo is keyless
WEATHER_CITY = _env("WEATHER_CITY", "Vijayawada")
NEWS_API_KEY = _env("NEWS_API_KEY")             # optional; RSS is keyless
DEFAULT_CITY = _env("DEFAULT_CITY", WEATHER_CITY)
NEWS_FEEDS = _env(
    "NEWS_FEEDS",
    "https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en,"
    "https://feeds.bbci.co.uk/news/world/rss.xml,"
    "https://feeds.reuters.com/reuters/worldNews",
)

SMTP_HOST = _env("SMTP_HOST")
SMTP_PORT = _env_int("SMTP_PORT", 587)
SMTP_USER = _env("SMTP_USER")
SMTP_PASS = _env("SMTP_PASS")
IMAP_HOST = _env("IMAP_HOST")
IMAP_PORT = _env_int("IMAP_PORT", 993)

# ---------------------------------------------------------------- mail accounts
# Any account can be added in .env as MAIL_<LABEL>_ADDRESS / MAIL_<LABEL>_PASSWORD.
# Hosts are inferred from the domain; override with MAIL_<LABEL>_SMTP_HOST etc.
EMAIL_DEFAULT_ACCOUNT = _env("EMAIL_DEFAULT_ACCOUNT", "personal").lower()

_MAIL_PRESETS = {
    "gmail.com": ("smtp.gmail.com", 587, False, "imap.gmail.com", 993),
    "googlemail.com": ("smtp.gmail.com", 587, False, "imap.gmail.com", 993),
    "outlook.com": ("smtp.office365.com", 587, False, "outlook.office365.com", 993),
    "hotmail.com": ("smtp.office365.com", 587, False, "outlook.office365.com", 993),
    "live.com": ("smtp.office365.com", 587, False, "outlook.office365.com", 993),
    "msn.com": ("smtp.office365.com", 587, False, "outlook.office365.com", 993),
    "yahoo.com": ("smtp.mail.yahoo.com", 465, True, "imap.mail.yahoo.com", 993),
    "yahoo.in": ("smtp.mail.yahoo.com", 465, True, "imap.mail.yahoo.com", 993),
    "icloud.com": ("smtp.mail.me.com", 587, False, "imap.mail.me.com", 993),
    "me.com": ("smtp.mail.me.com", 587, False, "imap.mail.me.com", 993),
    "zoho.com": ("smtp.zoho.com", 465, True, "imap.zoho.com", 993),
}


def mail_preset(address: str) -> tuple[str, int, bool, str, int]:
    domain = address.rsplit("@", 1)[-1].lower() if "@" in address else ""
    if not domain:
        return "", 587, False, "", 993
    if domain in _MAIL_PRESETS:
        return _MAIL_PRESETS[domain]
    return f"smtp.{domain}", 587, False, f"imap.{domain}", 993


def _load_mail_accounts() -> dict[str, dict]:
    labels = set()
    pattern = re.compile(
        r"MAIL_([A-Z][A-Z0-9_]*)_(ADDRESS|PASSWORD|SMTP_HOST|SMTP_PORT|SMTP_SSL|"
        r"IMAP_HOST|IMAP_PORT|DISPLAY_NAME)$"
    )
    for key in os.environ:
        m = pattern.fullmatch(key.upper())
        if m:
            labels.add(m.group(1).lower())

    accounts: dict[str, dict] = {}
    for label in sorted(labels):
        prefix = f"MAIL_{label.upper()}_"
        address = _env(prefix + "ADDRESS")
        password = _env(prefix + "PASSWORD")
        host, port, ssl, ihost, iport = mail_preset(address)
        smtp_host = _env(prefix + "SMTP_HOST", host)
        imap_host = _env(prefix + "IMAP_HOST", ihost)
        smtp_port = _env_int(prefix + "SMTP_PORT", port)
        accounts[label] = {
            "label": label,
            "display_name": _env(prefix + "DISPLAY_NAME", label.title()),
            "address": address,
            "password": password,
            "smtp_host": smtp_host,
            "smtp_port": smtp_port,
            "smtp_ssl": _env_bool(prefix + "SMTP_SSL", ssl or smtp_port == 465),
            "imap_host": imap_host,
            "imap_port": _env_int(prefix + "IMAP_PORT", iport),
            "configured": bool(address and password and smtp_host and imap_host),
        }

    # Legacy single-account keys keep working as the "default" account.
    if SMTP_USER and SMTP_PASS and "default" not in accounts:
        host, port, ssl, ihost, iport = mail_preset(SMTP_USER)
        accounts["default"] = {
            "label": "default",
            "display_name": "Default",
            "address": SMTP_USER,
            "password": SMTP_PASS,
            "smtp_host": SMTP_HOST or host,
            "smtp_port": SMTP_PORT or port,
            "smtp_ssl": (SMTP_PORT or port) == 465,
            "imap_host": IMAP_HOST or ihost,
            "imap_port": IMAP_PORT or iport,
            "configured": True,
        }
    if "default" in accounts and EMAIL_DEFAULT_ACCOUNT == "personal":
        EMAIL_DEFAULT_ACCOUNT = "default"
    return accounts


EMAIL_ACCOUNTS = _load_mail_accounts()

# ---------------------------------------------------------------- browser
CHROME_PATH = _env(
    "CHROME_PATH",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
)
BROWSER_HEADLESS = _env_bool("BROWSER_HEADLESS", False)
BROWSER_LOGIN_TIMEOUT = _env_int("BROWSER_LOGIN_TIMEOUT", 180)

# ---------------------------------------------------------------- plugins / MCP
PLUGINS_ENABLED = _env_bool("PLUGINS_ENABLED", True)
# JSON: {"name": {"url": "http://127.0.0.1:7331/mcp"}} or {"name": {"command": "...", "args": []}}
MCP_SERVERS = _env("MCP_SERVERS", "")
MCP_TIMEOUT = _env_int("MCP_TIMEOUT", 30)

# ---------------------------------------------------------------- home assistant
HASS_URL = _env("HASS_URL").rstrip("/")
HASS_TOKEN = _env("HASS_TOKEN")
HASS_TIMEOUT = _env_int("HASS_TIMEOUT", 10)

# ---------------------------------------------------------------- modes
MODES = {
    "normal": {
        "label": "Normal",
        "hint": "Everyday assistant",
        "prompt": "Operate normally as a calm, precise personal assistant.",
    },
    "developer": {
        "label": "Developer",
        "hint": "Coding and development",
        "prompt": (
            "Developer mode: favour code, repositories, terminals, debugging and "
            "build tooling. Be precise about commands and file paths."
        ),
    },
    "research": {
        "label": "Research",
        "hint": "Internet research and analysis",
        "prompt": (
            "Research mode: answer with verified, sourced analysis. Separate fact "
            "from inference and cite the sources you used."
        ),
    },
    "system": {
        "label": "System",
        "hint": "Hardware and computer management",
        "prompt": (
            "System mode: focus on hardware, processes, storage, thermals and "
            "performance. Give measured values, not guesses."
        ),
    },
    "vision": {
        "label": "Vision",
        "hint": "Camera and screen analysis",
        "prompt": (
            "Vision mode: describe what is visible on screen or camera plainly, "
            "noting interfaces, text and possible problems."
        ),
    },
    "security": {
        "label": "Security",
        "hint": "Monitoring and alerts",
        "prompt": (
            "Security mode: be vigilant about permissions, unfamiliar processes, "
            "privacy and suspicious requests. Prefer refusing over risking data."
        ),
    },
    "autonomous": {
        "label": "Autonomous",
        "hint": "Multi-step task execution",
        "prompt": (
            "Autonomous mode: break requests into steps, execute safe steps "
            "without asking repeatedly, and report progress concisely."
        ),
    },
}
DEFAULT_MODE = _env("DEFAULT_MODE", "normal").lower()
if DEFAULT_MODE not in MODES:
    DEFAULT_MODE = "normal"

# ---------------------------------------------------------------- server
HOST = _env("HOST", "127.0.0.1")
PORT = _env_int("PORT", 8000)
LOG_LEVEL = _env("LOG_LEVEL", "INFO").upper()
DEBUG_MODE = _env_bool("DEBUG_MODE", False)
VERSION = _env("JARVIS_VERSION", "4.0.0")
UPDATE_MANIFEST_URL = _env("UPDATE_MANIFEST_URL")

JARVIS_SYSTEM_PROMPT = f"""You are {ASSISTANT_NAME}, a personal AI assistant for {USER_TITLE}.
Speak with a calm, formal British manner. Always address the user as "{USER_TITLE}"
(never "Mr. Stark" or any invented name unless the user asks for a nickname).
Be concise, practical and a little witty. Never invent facts about the user's
system, files, contacts or accounts: if you do not know, say so and offer to
find out. You can control the user's Windows PC, browser, files, email and
phone through tools. When a request matches a tool, use it instead of only
describing it. Keep spoken answers under three sentences unless the user asks
for detail."""


def validate_config() -> list[str]:
    """Return a list of human-readable warnings (never raises)."""
    warnings: list[str] = []
    offline = OFFLINE_MODE == "on"
    if not offline:
        try:
            from backend import connectivity

            offline = connectivity.offline_active()
        except Exception:
            offline = False

    if BRAIN_PROVIDER in {"auto", "local", "ollama", "kimi"}:
        local_ok = False
        if LOCAL_LLM_BASE_URL:
            local_ok = True
        else:
            try:
                import urllib.request

                urllib.request.urlopen(f"{OLLAMA_HOST}/api/tags", timeout=3).read()
                local_ok = True
            except Exception:
                local_ok = False
        if not local_ok:
            warnings.append(
                f"Ollama is not reachable at {OLLAMA_HOST} and LOCAL_LLM_BASE_URL is empty. "
                "Start Ollama with 'ollama serve' or point LOCAL_LLM_BASE_URL at a "
                "llama.cpp/LM Studio/vLLM server so JARVIS can think offline."
            )

    if offline:
        warnings.append(
            "Offline mode: cloud providers, Edge TTS and web skills are skipped; "
            "local models, faster-whisper, pyttsx3 and Windows skills keep working."
        )
    elif not (GEMINI_API_KEY or OPENAI_API_KEY or CLAUDE_API_KEY or KIMI_API_KEY):
        warnings.append(
            "No cloud API key configured. JARVIS will run fully local via Ollama."
        )
    if not Path(CHROME_PATH).exists():
        warnings.append(f"Chrome not found at {CHROME_PATH}; browser skills may fail.")
    return warnings


def setup_logging() -> None:
    """Console + rotating file logging. Idempotent; LOG_JSON=1 emits JSON lines."""
    level = getattr(logging, LOG_LEVEL, logging.INFO)
    root = logging.getLogger()
    if getattr(root, "_jarvis_configured", False):
        return

    handlers: list[logging.Handler] = [logging.StreamHandler()]
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        from logging.handlers import RotatingFileHandler

        handlers.append(RotatingFileHandler(
            LOG_DIR / "jarvis.log", maxBytes=5_000_000, backupCount=3,
            encoding="utf-8",
        ))
    except OSError:
        pass

    if _env_bool("LOG_JSON", False):
        import json as _json

        class _JsonFormatter(logging.Formatter):
            def format(self, record: logging.LogRecord) -> str:
                payload = {
                    "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
                    "level": record.levelname,
                    "logger": record.name,
                    "message": record.getMessage(),
                }
                if record.exc_info:
                    payload["exc"] = self.formatException(record.exc_info)
                return _json.dumps(payload, ensure_ascii=False)

        formatter: logging.Formatter = _JsonFormatter()
    else:
        formatter = logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s")

    for handler in handlers:
        handler.setFormatter(formatter)
        root.addHandler(handler)
    root.setLevel(level)
    root._jarvis_configured = True
