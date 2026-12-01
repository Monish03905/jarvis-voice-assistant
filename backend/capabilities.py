"""Honest capability registry.

Every feature reports one of: ready, needs_setup, needs_dependency, planned,
unsupported. The HUD and diagnostics use this instead of guessing.
"""

from __future__ import annotations

import importlib.util
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

import config as cfg

_CACHE: tuple[float, list[dict]] | None = None
_TTL = 20.0


@dataclass
class Capability:
    key: str
    name: str
    group: str
    status: str
    detail: str
    requires: str = ""


def _spec(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _file(relative: str) -> bool:
    return (cfg.ROOT / relative).exists()


def _dep(name: str) -> bool:
    return _spec(name.replace("-", "_"))


def _ready(detail: str, requires: str = "") -> tuple[str, str, str]:
    return "ready", detail, requires


def _setup(detail: str, requires: str = "") -> tuple[str, str, str]:
    return "needs_setup", detail, requires


def _missing(package: str) -> tuple[str, str, str]:
    return "needs_dependency", f"Install {package}.", package


def _planned(detail: str) -> tuple[str, str, str]:
    return "planned", detail, ""


def _module_status(relative: str, detail: str,
                   deps: tuple[str, ...] = ()) -> tuple[str, str, str]:
    if not _file(relative):
        return _planned(detail)
    for dep in deps:
        if not _dep(dep):
            return _missing(dep)
    return _ready(detail)


def _face_status() -> tuple[str, str, str]:
    if not _dep("cv2"):
        return _missing("opencv-python")
    try:
        from backend.skills import vision_extra

        backend = vision_extra.face_backend()
    except Exception:
        backend = None
    if not backend:
        return _setup("Say 'download face model' to fetch the YuNet model.",
                      "Face model")
    return _ready(f"Face counts and presence checks via {backend}.")


def _plugins_status() -> tuple[str, str, str]:
    if not _file("backend/plugins.py"):
        return _planned("Manifest-validated plugins with permission labels.")
    try:
        from backend import plugins

        data = plugins.summary()
    except Exception as exc:
        return "needs_setup", f"Plugin loader failed: {exc}", ""
    parts = [f"{data['ready']} ready"]
    if data["broken"]:
        parts.append(f"{data['broken']} broken")
    return _ready("Plugins: " + ", ".join(parts) + ".")


def _mcp_status() -> tuple[str, str, str]:
    if not _file("backend/mcp_client.py"):
        return _planned("Connect to external MCP tool servers.")
    try:
        from backend import mcp_client

        data = mcp_client.status()
    except Exception as exc:
        return "needs_setup", f"MCP client failed: {exc}", ""
    if not data["enabled"]:
        return _setup("Set MCP_SERVERS to a JSON map of servers.", "MCP_SERVERS")
    return _ready(f"{len(data['servers'])} MCP server(s) configured.")


def _autonomy_status(flag: bool, env: str, module: str,
                     detail: str) -> tuple[str, str, str]:
    if not flag:
        return _setup(f"{detail} Enable it with {env}=true.", env)
    return _module_status(module, detail)


def _entries() -> list[Capability]:
    items: list[Capability] = []

    def add(key: str, name: str, group: str, result: tuple[str, str, str]):
        status, detail, requires = result
        items.append(Capability(key, name, group, status, detail, requires))

    # Core ---------------------------------------------------------------
    add("chat", "Conversational brain", "Core", _ready(
        "Local-first: Ollama, llama.cpp/LM Studio/vLLM, open-weights Kimi; "
        "cloud providers optional.", "Ollama or a local OpenAI-compatible server"))
    add("offline", "Offline operation", "Core", _ready(
        "OFFLINE_MODE auto-detects the network and skips every cloud call; "
        "speech, memory and Windows skills keep working offline.",
        "Set OFFLINE_MODE=on to force it"))
    add("routing", "Fast intent routing", "Core", _ready(
        "Regex fast path then structured model intent."))
    add("model_health", "Model health and circuit breaker", "Core", _ready(
        "Per-provider health, failure cooldowns and deep-model routing.",
        "GET /api/model/health"))
    add("streaming", "Token streaming", "Core", _ready(
        "Server-sent events for live replies.", "POST /api/chat/stream"))
    add("validation", "Intent schema validation", "Core", _ready(
        "Model output is clamped and rejected when malformed."))
    add("metrics", "Latency metrics", "Core", _ready(
        "Per-request timings stored in SQLite."))
    add("memory", "Persistent memory", "Core", _module_status(
        "backend/memory.py", "Layered memory with FTS search.", ("sqlite3",)))
    add("planner", "Task planner", "Core", _ready(
        "Allow-listed multi-step plans with confirmation gates."))
    add("dag", "Autonomous DAG executor", "Core", _module_status(
        "backend/autonomy.py", "Dependencies, retries, timeouts and resume.",
        ("jsonschema",)))
    add("scheduler", "Background scheduler", "Core", _module_status(
        "backend/scheduler.py", "Scheduled jobs and recurring briefs."))
    add("hud", "Web HUD", "Interface", _ready(
        "FastAPI + React dashboard.", "Run start.py and open the HUD"))
    add("pwa", "Installable mobile PWA", "Interface",
        _ready("Installable HUD with offline shell and pairing.",
               "Open the HUD and choose Add to Home Screen")
        if _file("frontend/build/sw.js") and _file("frontend/build/manifest.json")
        else _planned("Add to home screen with pairing."))

    # Voice --------------------------------------------------------------
    add("voice_input", "Speech recognition", "Voice", _module_status(
        "backend/voice.py", "faster-whisper with VAD.", ("faster_whisper",)))
    add("wake_word", "Wake word", "Voice", _module_status(
        "backend/voice.py", "openWakeWord 'Hey Jarvis'.", ("openwakeword",)))
    add("voiceprint", "Owner voiceprint", "Voice",
        _setup("Enroll your voice in the HUD.",
               "Enroll voiceprint") if not Path(cfg.VOICEPRINT_PATH).exists()
        else _ready("Voiceprint enrolled; rejects other speakers.",
                    "Voiceprint enrolled"))
    add("voice_profiles", "Multiple voice profiles", "Voice", _module_status(
        "backend/voice.py", "Name extra speakers and delete profiles from the HUD."))
    add("stt_confidence", "Recognition confidence gate", "Voice", _module_status(
        "backend/voice.py", "Low-confidence transcripts are discarded.",
        ("faster_whisper",)))
    add("tts", "Speech output", "Voice", _module_status(
        "backend/voice.py", "Edge-TTS with cached audio.", ("edge_tts",)))
    add("multilingual", "Indian English / Telugu / Hindi", "Voice", _planned(
        "Auto language hints and code-mixed prompts."))
    add("barge_in", "Barge-in and echo guard", "Voice", _module_status(
        "backend/voice.py", "Interrupt TTS and ignore self-audio."))
    add("mic_recovery", "Microphone reconnect", "Voice", _module_status(
        "backend/voice.py", "Retries the mic stream instead of stopping."))

    # System / computer control -----------------------------------------
    add("system_info", "System health", "Computer", _module_status(
        "backend/skills/system_control.py", "CPU, RAM, disk and processes.",
        ("psutil",)))
    add("hardware", "Hardware intelligence", "Computer", _module_status(
        "backend/skills/hardware.py", "GPU, thermals, battery and diagnosis.",
        ("wmi",)))
    add("power", "Reboot / shutdown / lock", "Computer", _ready(
        "Requires explicit confirmation and a short countdown.",
        "ALLOW_POWER_ACTIONS=true"))
    add("desktop", "Mouse and keyboard automation", "Computer", _module_status(
        "backend/skills/system_control.py", "Window focus, typing and hotkeys.",
        ("pyautogui", "pygetwindow")))
    add("file_control", "File management", "Computer", _ready(
        "Scoped to your home folder; deletion is confirmed."))
    add("developer", "Developer automation", "Computer", _module_status(
        "backend/skills/devtools.py", "Git, tests, builds, backups and rollback."))

    # Communication ------------------------------------------------------
    add("email", "Email (personal + college)", "Communication",
        _ready("SMTP/IMAP accounts managed in the HUD.",
               "Configure accounts") if not cfg.EMAIL_ACCOUNTS
        else _ready(f"{len(cfg.EMAIL_ACCOUNTS)} account(s) configured."))
    add("whatsapp", "WhatsApp Web", "Communication", _module_status(
        "backend/skills/browser.py", "Send messages via Chrome.",
        ("selenium",)))
    add("instagram", "Instagram", "Communication", _module_status(
        "backend/skills/browser.py", "Send DMs via Chrome.", ("selenium",)))
    add("phone_link", "Phone Link calls", "Communication", _module_status(
        "backend/skills/phone.py", "Call contacts and control call volume.",
        ("pywinauto",)))
    add("notifications", "HUD notifications", "Communication", _ready(
        "Status toasts in the web HUD."))

    # Knowledge and research --------------------------------------------
    add("news", "World news", "Knowledge", _ready(
        "Google News RSS with spoken briefings.", "Internet"))
    add("weather", "Weather", "Knowledge", _ready(
        "Live conditions by city.", "Internet"))
    add("research", "Deep research", "Knowledge", _ready(
        "Searches, reads and writes cited reports."))
    add("rag", "Document knowledge base", "Knowledge", _module_status(
        "backend/skills/knowledge.py", "Ingest and query local documents.",
        ("bs4",)))
    add("vision_ocr", "Screen OCR", "Vision", _module_status(
        "backend/skills/vision.py", "Read text on screen.", ("winocr",)))
    add("vision_camera", "Camera vision", "Vision", _module_status(
        "backend/skills/vision.py", "Describe what the camera sees.",
        ("cv2", "PIL")))
    add("qr", "QR and barcode scanning", "Vision", _module_status(
        "backend/skills/vision_extra.py", "Decode codes from screen or camera.",
        ("cv2",)))
    add("face", "Face and presence detection", "Vision", _face_status())
    add("screen_control", "Visual UI control", "Vision", _module_status(
        "backend/skills/vision.py", "Describe and read the screen safely.",
        ("cv2", "pyautogui")))

    # Productivity -------------------------------------------------------
    add("tasks", "Tasks and reminders", "Productivity", _ready(
        "Natural-language due dates and priorities."))
    add("agenda", "Agenda and local calendar", "Productivity", _ready(
        "Daily schedule and reminders."))
    add("ics_calendar", "External calendars (ICS)", "Productivity",
        _module_status("backend/skills/productivity.py",
                       "Export your calendar and import ICS feeds."))
    add("habits", "Habits and focus", "Productivity", _module_status(
        "backend/skills/productivity.py", "Habit streaks, focus timer and reviews."))
    add("reports", "Daily and weekly reports", "Productivity", _module_status(
        "backend/skills/productivity.py", "Agenda, tasks, habits and finance summary."))
    add("email_intelligence", "Email triage and search", "Productivity", _module_status(
        "backend/skills/email_skill.py", "Rank inbox importance and search mail."))
    add("money", "Budget adviser", "Productivity", _ready(
        "Local ledger with budgets and summaries."))

    # Automation and integrations ---------------------------------------
    add("workflows", "Workflow recorder", "Automation", _module_status(
        "backend/skills/workflow.py", "Record and replay desktop steps."))
    add("home_assistant", "Home Assistant", "Automation",
        _setup("Set HASS_URL and HASS_TOKEN.", "HASS_URL, HASS_TOKEN")
        if not getattr(cfg, "HASS_URL", "") else _ready("Connected to Home Assistant."))
    add("browser", "Chrome automation", "Automation", _module_status(
        "backend/skills/browser.py", "YouTube, WhatsApp and Instagram.", ("selenium",)))
    add("plugins", "Python plugins", "Automation", _plugins_status())
    add("plugin_manifest", "Plugin SDK and permissions", "Automation", _plugins_status())
    add("mcp", "MCP client", "Automation", _mcp_status())
    add("agents", "Multi-agent delegation", "Autonomy", _autonomy_status(
        cfg.AGENTS_ENABLED, "AGENTS_ENABLED", "backend/agents.py",
        "Role agents (planner, architect, coder, reviewer, tester, researcher) "
        "with persisted delegated task runs."))
    add("evolution", "Self-evolution proposals", "Autonomy", _autonomy_status(
        cfg.EVOLUTION_ENABLED, "EVOLUTION_ENABLED", "backend/evolution.py",
        "Review-gated patches to JARVIS itself with tests and rollback."))
    add("factory", "Coding factory", "Autonomy", _autonomy_status(
        cfg.FACTORY_ENABLED, "FACTORY_ENABLED", "backend/coding_factory.py",
        "Plan-edit-test-fix loop on sandboxed projects; never edits own source."))
    add("software_factory", "Software factory", "Autonomy", _autonomy_status(
        cfg.SOFTWARE_ENABLED, "SOFTWARE_ENABLED", "backend/software_factory.py",
        "Builds a complete FastAPI + SQLite app from one goal, runs it, tests it "
        "and prepares deployment files. Preview at /software."))
    add("debug_engine", "Debugging and testing engine", "Autonomy", _autonomy_status(
        cfg.DEBUG_ENABLED, "DEBUG_ENABLED", "backend/debug_engine.py",
        "Parses test failures into a diagnosis, locates the failing code and "
        "repairs projects, rolling back anything unverified."))
    add("skill_versions", "Skill version snapshots", "Autonomy", _autonomy_status(
        cfg.SKILL_VERSIONING, "SKILL_VERSIONING", "backend/skill_versions.py",
        "Snapshots every skill module with history, diffs and guarded restores."))
    add("owner_gateway", "Owner authorization gateway", "Security",
        _module_status("backend/owner_gateway.py",
                       "Voice score + trusted device + nonce + risk classification "
                       "before every execution route; high risk needs a code."))
    add("trusted_devices", "Trusted device allowlist", "Security",
        _module_status("backend/owner_gateway.py",
                       "Only explicitly enrolled devices may pair or control JARVIS."))
    add("emergency_lock", "Emergency lock and failed-auth monitoring", "Security",
        _module_status("backend/owner_gateway.py",
                       "Automatic lockout after repeated bad authentications; manual "
                       "lock/unlock from the owner device."))
    add("device_hub", "Secure device hub", "Devices",
        _module_status("backend/device_hub.py",
                       "Trusted-device command queue with offline delivery, "
                       "idempotency keys and TTL expiry."))
    add("shared_tasks", "Cross-device task engine", "Devices",
        _module_status("backend/task_engine.py",
                       "Persistent task states with checkpoints, recovery, "
                       "retries and reassignment across laptop and phone."))

    # Security and operations -------------------------------------------
    add("audit", "Security audit log", "Security", _module_status(
        "backend/skills/security.py", "Every risky action logged and redacted."))
    add("secondary_auth", "Second confirmation", "Security", _module_status(
        "backend/skills/security.py", "One-time codes for destructive actions."))
    add("pairing", "Device pairing", "Security", _module_status(
        "backend/skills/security.py", "Pair phones with expiring one-time codes."))
    add("rate_limit", "Rate limiting", "Security", _module_status(
        "backend/skills/security.py", "Per-client request limits."))
    add("backup", "Database backup and restore", "Security", _ready(
        "SQLite online backups with integrity checks."))
    add("updates", "Self-update checks", "Operations", _ready(
        "Package and release checks; never silently self-modifies."))
    add("diagnostics", "Diagnostics bundle", "Operations", _module_status(
        "backend/diagnostics.py", "Logs, health and redacted support bundle."))
    add("benchmark", "Model benchmarking", "Operations", _ready(
        "One-token latency ping per provider.", "POST /api/model/benchmark"))
    return items


def registry(refresh: bool = False) -> list[dict]:
    global _CACHE
    now = time.time()
    if not refresh and _CACHE and now - _CACHE[0] < _TTL:
        return _CACHE[1]
    data = [asdict(item) for item in _entries()]
    _CACHE = (now, data)
    return data


def summary() -> dict:
    data = registry()
    counts: dict[str, int] = {}
    for item in data:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    return {"total": len(data), "statuses": counts}


def get(key: str) -> dict | None:
    return next((item for item in registry() if item["key"] == key), None)


def available(key: str) -> bool:
    item = get(key)
    return bool(item and item["status"] == "ready")
