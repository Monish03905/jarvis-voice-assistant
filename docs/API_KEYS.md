# Keys and credentials

Every credential JARVIS can use, what it unlocks, and what works without it.
Nothing here is required: the local brain (Ollama or any OpenAI-compatible
server) plus keyless weather/news keeps the whole assistant running offline.

Keys are issued by each provider after you sign in — they cannot be fetched
automatically. Enter them with the hidden-prompt tools; they are written only
to the git-ignored `.env` and never appear in logs or the repo.

```powershell
python tools/collect_keys.py   # cloud + optional API keys
python tools/link_email.py     # mail accounts (tests IMAP/SMTP before saving)
```

Or edit `.env` (copy of [.env.example](../.env.example)) and restart JARVIS.

## API keys

| Variable | Provider (get it at) | Unlocks | Without it |
| --- | --- | --- | --- |
| `KIMI_API_KEY` | https://platform.moonshot.ai/console/api-keys | Open-weight Kimi K3 (2.8T MoE, `kimi-k3`) as a cloud fallback; `KIMI_REASONING_EFFORT` = `low`, `high` or `max` | Local brain answers; self-host the open weights via `LOCAL_LLM_BASE_URL` |
| `GEMINI_API_KEY` | https://aistudio.google.com/apikey | Google Gemini (`gemini-2.5-flash`) fallback | Cloud fallback others / local brain |
| `OPENAI_API_KEY` | https://platform.openai.com/api-keys | OpenAI (`gpt-4o-mini`) fallback | as above |
| `CLAUDE_API_KEY` | https://console.anthropic.com/settings/keys | Anthropic Claude (`claude-sonnet-4`) fallback | as above |
| `LOCAL_LLM_API_KEY` | your local server (`--api-key` flag) | Auth for a llama.cpp / LM Studio / vLLM / SGLang server started with a key | Local servers usually run without auth |
| `ELEVENLABS_API_KEY` | https://elevenlabs.io/app/settings/api-keys | Premium neural TTS; pair `ELEVENLABS_VOICE_ID` + `TTS_ENGINE=elevenlabs` | Edge TTS, and pyttsx3 SAPI fully offline |
| `WEATHER_API_KEY` | https://openweathermap.org/api | OpenWeatherMap fallback if Open-Meteo fails | Weather works keyless via Open-Meteo |
| `NEWS_API_KEY` | https://newsapi.org/register | Reserved for a NewsAPI source | News works keyless via Google/ BBC RSS |

## Account credentials (not API keys)

| Variable(s) | Where | Unlocks | Without it |
| --- | --- | --- | --- |
| `MAIL_<LABEL>_ADDRESS`, `MAIL_<LABEL>_PASSWORD` | your provider's "app password" page (Gmail, Outlook, college) | Multi-account email read/summarise/send; optional `MAIL_<LABEL>_SMTP_HOST`, `_IMAP_HOST`, `_SMTP_PORT`, `_IMAP_PORT`, `_SMTP_SSL`, `_DISPLAY_NAME` | Mail skills report `needs_setup` |
| `SMTP_*` / `IMAP_*` | same | Legacy single-account mail | — |
| `HASS_URL` + `HASS_TOKEN` | Home Assistant → Profile → Long-lived access tokens | Lights, switches, sensors and service calls via `/api/home` | Home Assistant skills report `needs_setup` |
| `CALENDAR_ICS_URL` | Google/Outlook calendar "secret address in iCal format" (treat as a password) | Live calendar import beyond local ICS files (`CALENDAR_ICS_PATHS`) | Local ICS files in `CALENDAR_ICS_PATHS` still import |
| `MCP_SERVERS` | your MCP servers | Attaches external tool servers; tokens may be embedded in HTTP URLs — keep it in `.env` only | Plugins and built-in skills still work |

## How keys are handled

- Stored only in `.env`, which is git-ignored; `docs/diagnostics` and
  `/api/diagnostics` are secret-free and never print them.
- `python tools/diagnose.py` zips redact email local parts and credential-like
  strings before anything leaves the machine.
- Cloud providers are dropped automatically when offline
  (`OFFLINE_MODE=auto`); see [OFFLINE.md](OFFLINE.md).
