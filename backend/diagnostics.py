"""Secret-free troubleshooting snapshots.

Everything collected here is safe to attach to a bug report: no tokens,
passwords, message bodies or file contents beyond log lines, and log lines
are redacted before they leave the process.
"""

from __future__ import annotations

import logging
import platform
import re
import sys
from datetime import datetime
from pathlib import Path

import psutil

import backend.db as db
import config as cfg
from backend import capabilities, connectivity, mcp_client, plugins
from backend.skills import security

log = logging.getLogger("jarvis.diagnostics")

_EMAIL = re.compile(r"([\w.+-])[\w.+-]*@([\w-]+\.[\w.]+)")
_SECRET = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|xox[abpsr]-[A-Za-z0-9-]{10,}|[A-Fa-f0-9]{32,})\b"
)


def redact(text: str) -> str:
    """Mask email local parts and likely credentials in free text."""
    text = _EMAIL.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", text)
    return _SECRET.sub("<redacted>", text)


def _log_tail(lines: int = 150) -> list[str]:
    path = Path(cfg.LOG_DIR) / "jarvis.log"
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [redact(line) for line in content[-lines:]]


def _offline_now() -> bool:
    try:
        return connectivity.offline_active()
    except Exception:
        return cfg.OFFLINE_MODE == "on"


def _capabilities() -> dict:
    summary = capabilities.summary()
    pending = [
        {key: item.get(key) for key in ("key", "name", "status", "detail")}
        for item in capabilities.registry()
        if item.get("status") != "ready"
    ]
    return {"summary": summary, "not_ready": pending}


def _plugins() -> dict:
    try:
        data = plugins.summary()
    except Exception:  # a broken plugin folder must not break diagnostics
        log.exception("plugin diagnostics failed")
        return {"ready": 0, "broken": 0, "plugins": []}
    return {
        "ready": data.get("ready", 0),
        "broken": data.get("broken", 0),
        "plugins": [
            {"name": item.get("name"), "status": item.get("status"),
             "error": item.get("error")}
            for item in data.get("plugins", [])
        ],
    }


def _mcp() -> dict:
    try:
        data = mcp_client.status()
    except Exception:
        log.exception("mcp diagnostics failed")
        return {"enabled": False, "servers": []}
    # Targets may embed tokens in URLs; report names and transport only.
    return {
        "enabled": data.get("enabled", False),
        "servers": [
            {"name": item.get("name"), "kind": item.get("kind")}
            for item in data.get("servers", [])
        ],
    }


def collect(include_logs: bool = True, include_network: bool = True) -> dict:
    """Build the diagnostics payload. Never include credentials or contents."""
    try:
        database = db.database_stats()
    except Exception:
        log.exception("database diagnostics failed")
        database = {}

    data = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "version": cfg.VERSION,
        "environment": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "machine": platform.machine(),
        },
        "disk_free_gb": round(psutil.disk_usage(str(cfg.ROOT)).free / 1e9, 1),
        "settings": {
            "brain_provider": cfg.BRAIN_PROVIDER,
            "ollama_model": cfg.OLLAMA_MODEL,
            "offline_mode": cfg.OFFLINE_MODE,
            "offline_now": _offline_now(),
            "local_llm": bool(cfg.LOCAL_LLM_BASE_URL),
            "local_llm_model": cfg.LOCAL_LLM_MODEL,
            "kimi_configured": bool(cfg.KIMI_API_KEY),
            "host": cfg.HOST,
            "port": cfg.PORT,
            "trust_loopback": cfg.TRUST_LOOPBACK,
            "remote_access": cfg.REMOTE_ACCESS_ENABLED,
            "allow_shell": cfg.ALLOW_SHELL,
            "home_assistant": bool(cfg.HASS_URL and cfg.HASS_TOKEN),
            "frontend_build": (cfg.ROOT / "frontend" / "build" / "index.html").exists(),
        },
        "security": security.status(),
        "capabilities": _capabilities(),
        "database": database,
        "plugins": _plugins(),
        "mcp": _mcp(),
    }
    if include_network:
        data["warnings"] = cfg.validate_config()
    if include_logs:
        data["log_tail"] = _log_tail()
    return data
