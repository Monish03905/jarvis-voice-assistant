#!/usr/bin/env python3
"""Store optional provider API keys in .env (hidden input, no shell history).

Run:
    python tools/collect_keys.py

Keys are issued by the providers themselves; this only records the ones you
paste. Press Enter to skip any entry. The file is git-ignored.
"""

from __future__ import annotations

import getpass
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tools.link_email import read_env, upsert_env

# (env key, label, where to get it, is_secret)
CHOICES = [
    ("KIMI_API_KEY", "Kimi K3 (open weights, cloud fallback)",
     "https://platform.moonshot.ai/console/api-keys", True),
    ("GEMINI_API_KEY", "Gemini", "https://aistudio.google.com/apikey", True),
    ("OPENAI_API_KEY", "OpenAI", "https://platform.openai.com/api-keys", True),
    ("CLAUDE_API_KEY", "Claude", "https://console.anthropic.com/settings/keys", True),
    ("ELEVENLABS_API_KEY", "ElevenLabs TTS (Edge/pyttsx3 work without it)",
     "https://elevenlabs.io/app/settings/api-keys", True),
    ("WEATHER_API_KEY", "OpenWeatherMap (Open-Meteo works without it)",
     "https://openweathermap.org/api", True),
    ("NEWS_API_KEY", "NewsAPI (RSS works without it)",
     "https://newsapi.org/register", True),
    ("HASS_URL", "Home Assistant URL (e.g. http://192.168.1.10:8123)", "", False),
    ("HASS_TOKEN", "Home Assistant long-lived token (with HASS_URL)",
     "https://my.home-assistant.io/ (Profile -> Security)", True),
    ("CALENDAR_ICS_URL", "Calendar secret iCal address (treat like a password)",
     "https://calendar.google.com -> Settings -> secret iCal address", True),
]


def main() -> int:
    current = {}
    for line in read_env():
        match = re.match(r"^([A-Z0-9_]+)=(.*)$", line)
        if match:
            current[match.group(1)] = match.group(2).strip().strip('"')
    print("Optional keys and credentials. Paste at the prompt (hidden) or press Enter to skip.")
    print("JARVIS stays fully local without any of these. Full list: docs/API_KEYS.md\n")
    updates = {}
    for key, label, url, secret in CHOICES:
        state = "already set" if current.get(key) else "empty"
        hint = f" [{state}]" + (f" {url}" if url else "")
        try:
            if secret:
                value = getpass.getpass(f"{label}{hint}\n  value (hidden): ")
            else:
                value = input(f"{label}{hint}\n  value: ")
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if value.strip():
            updates[key] = value.strip()
    if not updates:
        print("Nothing changed.")
        return 0
    upsert_env(updates)
    print(f"Stored {len(updates)} key(s) in .env. Restart JARVIS to use them.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
