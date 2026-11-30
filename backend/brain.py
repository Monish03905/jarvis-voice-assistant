"""JARVIS reasoning layer.

Local-first by design: Ollama, any OpenAI-compatible local server
(llama.cpp / LM Studio / vLLM / SGLang) and optionally the open-weights
Kimi K3 API. Cloud providers (Gemini / OpenAI / Claude) are optional
fallbacks and are skipped entirely when offline mode is active.

The brain exposes three things:
  * ``chat``        - conversational reply
  * ``parse_intent``- strict-JSON tool routing
  * ``stream_chat`` - token stream for low-latency speech
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections import OrderedDict
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

import requests

import config as cfg
import backend.db as db
from backend import connectivity

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Tool catalogue given to the model. Keep descriptions short: they cost tokens
# on every request and local models degrade with long prompts.
# ---------------------------------------------------------------------------
TOOL_SHEET = """
SYSTEM / APPS
  open_app {name} | close_app {name} | switch_app {name} | list_open_apps
  open_settings | task_manager | open_control_panel | open_device_manager
  lock_screen | sleep_mode | hibernate | shutdown {timer} | restart {timer}
  set_volume {level} | volume_up | volume_down | mute_volume | unmute_volume
  set_brightness {level} | get_battery_status | get_cpu_ram_usage | get_system_info
  screenshot | empty_recycle_bin
  get_ip_address | get_wifi_name | open_network_settings
  type_text {text} | press_key {key} | hotkey {keys:["ctrl","s"]} | click {x,y} | scroll {direction,amount}
  copy_to_clipboard {text} | get_clipboard
WEB / MEDIA
  open_website {url} | search_google {query} | search_youtube {query} | play_youtube {query}
  play_pause_media | next_track | previous_track
FILES
  create_folder {name,location} | create_file {name,location} | list_files {directory}
  search_file {name,location} | open_file {name} | read_file {path} | write_file {path,content}
  move_file {src,dest} | rename_file {old,new} | delete_file {path} | organize_folder {directory}
  disk_usage
COMMUNICATION
  send_whatsapp {contact,message} | send_instagram {contact,message} | open_whatsapp {contact}
  send_email {to,subject,body,account?} | read_emails {limit,account?} | email_accounts
  sync_email_contacts
  call_contact {contact}
  hang_up_call | mute_call | unmute_call | call_volume {level}
INFORMATION
  get_time | get_date | get_weather {city} | get_news {category,count} | news_briefing
  web_search {query} | wikipedia_search {topic} | calculate {expression}
  deep_research {topic, depth?}
PLANNING / AGENDA
  plan {goal} | run_plan {goal}
  add_task {title,when?,priority?} | list_tasks | complete_task {match} | next_task
  add_event {title,when?,location?,notes?} | agenda_summary {day?}
VISION / HARDWARE
  analyze_screen {question?} | read_screen_text | camera_look {question?}
  gpu_stats | temperatures | diagnose_slowdown
HOME
  home_status | home_turn {entity,state} | home_light {name,state,brightness?}
  home_climate {name,temperature} | home_scene {name}
CONTROL
  set_mode {mode: normal|developer|research|system|vision|security|autonomous}
  emergency_stop | privacy_on | privacy_off
MONEY / MEMORY
  add_expense {amount,category,note} | add_income {amount,note} | set_budget {category,amount}
  budget_status | budget_advice {question}
  remember {text} | recall {query} | add_reminder {text,when} | list_reminders
MAINTENANCE
  check_updates | system_health
CONVERSATION
  chat  (use for questions, advice, explanations, small talk)
"""

INTENT_SCHEMA = {
    "action": "one action from the tool sheet, or 'chat'",
    "parameters": "object with only the arguments that action needs",
    "confidence": "0.0-1.0",
    "speech": "short natural sentence to say aloud while performing it",
}

DEEP_HINTS = re.compile(
    r"\b(?:analy[sz]e|compare|research|explain|design|architect|strategy|"
    r"report|essay|step[- ]by[- ]step|in detail|pros and cons)\b",
    re.IGNORECASE,
)
_ACTION_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


def validate_intent(data: Any) -> Optional[Dict[str, Any]]:
    """Normalise a model-produced intent; reject anything that is not a tool call."""
    if not isinstance(data, dict):
        return None
    action = str(data.get("action") or "").strip().lower()
    if not _ACTION_RE.fullmatch(action):
        return None
    params = data.get("parameters") or {}
    if not isinstance(params, dict):
        params = {}
    clean: Dict[str, Any] = {}
    for key, value in list(params.items())[:20]:
        if not isinstance(key, str) or not key.strip():
            continue
        if isinstance(value, str):
            clean[key[:64]] = value[:500]
        elif isinstance(value, (int, float, bool)) or value is None:
            clean[key[:64]] = value
    try:
        confidence = float(data.get("confidence", 0.6))
    except (TypeError, ValueError):
        confidence = 0.6
    return {
        "action": action,
        "parameters": clean,
        "confidence": max(0.0, min(1.0, confidence)),
        "speech": str(data.get("speech") or "").strip()[:220],
    }


def _now_context() -> str:
    now = datetime.now()
    return (
        f"Date: {now:%A, %d %B %Y}. Time: {now:%H:%M}. "
        f"User: {cfg.USER_TITLE}. Assistant: {cfg.ASSISTANT_NAME}."
    )


# ---------------------------------------------------------------------------
# Provider implementations
# ---------------------------------------------------------------------------
class OllamaProvider:
    name = "ollama"
    local = True

    def __init__(self) -> None:
        self.host = cfg.OLLAMA_HOST
        self.model = cfg.OLLAMA_MODEL

    def available(self) -> bool:
        try:
            requests.get(f"{self.host}/api/tags", timeout=2).raise_for_status()
            return True
        except Exception:
            return False

    def chat(self, system: str, messages: List[Dict[str, str]], *,
             json_mode: bool = False, model: Optional[str] = None,
             max_tokens: int = 600, temperature: Optional[float] = None) -> str:
        payload: Dict[str, Any] = {
            "model": model or self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "stream": False,
            "think": False,
            "options": {
                "temperature": cfg.AI_TEMPERATURE if temperature is None else temperature,
                "num_predict": max_tokens,
            },
        }
        if json_mode:
            payload["format"] = "json"
        r = requests.post(f"{self.host}/api/chat", json=payload, timeout=cfg.OLLAMA_TIMEOUT)
        r.raise_for_status()
        data = r.json()
        return (data.get("message", {}) or {}).get("content", "").strip()

    def stream(self, system: str, messages: List[Dict[str, str]], *,
               model: Optional[str] = None, max_tokens: int = 400) -> Iterable[str]:
        payload = {
            "model": model or self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "stream": True,
            "think": False,
            "options": {"temperature": cfg.AI_TEMPERATURE, "num_predict": max_tokens},
        }
        with requests.post(f"{self.host}/api/chat", json=payload,
                           timeout=cfg.OLLAMA_TIMEOUT, stream=True) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    continue
                piece = (chunk.get("message", {}) or {}).get("content", "")
                if piece:
                    yield piece
                if chunk.get("done"):
                    break


class _OpenAICompatProvider:
    """Shared /v1/chat/completions client for local servers and Kimi."""

    name = "compat"
    local = False
    base_url = ""
    model = ""
    key = ""
    timeout = 60

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        return headers

    def _payload(self, system: str, messages: List[Dict[str, str]], *,
                 json_mode: bool, model: Optional[str], max_tokens: int,
                 temperature: Optional[float], stream: bool) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "model": model or self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "max_tokens": max_tokens,
            "temperature": cfg.AI_TEMPERATURE if temperature is None else temperature,
            "stream": stream,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        return body

    def available(self) -> bool:
        return bool(self.base_url and self.model)

    def chat(self, system: str, messages: List[Dict[str, str]], *,
             json_mode: bool = False, model: Optional[str] = None,
             max_tokens: int = 600, temperature: Optional[float] = None) -> str:
        body = self._payload(system, messages, json_mode=json_mode, model=model,
                             max_tokens=max_tokens, temperature=temperature,
                             stream=False)
        r = requests.post(f"{self.base_url}/chat/completions", headers=self._headers(),
                          json=body, timeout=self.timeout)
        r.raise_for_status()
        data = r.json()
        return (data["choices"][0]["message"].get("content") or "").strip()

    def stream(self, system: str, messages: List[Dict[str, str]], *,
               model: Optional[str] = None, max_tokens: int = 400,
               temperature: Optional[float] = None) -> Iterable[str]:
        body = self._payload(system, messages, json_mode=False, model=model,
                             max_tokens=max_tokens, temperature=temperature,
                             stream=True)
        with requests.post(f"{self.base_url}/chat/completions", headers=self._headers(),
                           json=body, timeout=self.timeout, stream=True) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line:
                    continue
                text = line.decode("utf-8", "replace") if isinstance(line, bytes) else line
                if not text.startswith("data:"):
                    continue
                chunk = text[5:].strip()
                if not chunk or chunk == "[DONE]":
                    if chunk == "[DONE]":
                        break
                    continue
                try:
                    data = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
                choices = data.get("choices") or [{}]
                delta = (choices[0] or {}).get("delta") or {}
                piece = delta.get("content") or ""
                if piece:
                    yield piece


class LocalOpenAIProvider(_OpenAICompatProvider):
    """Any local OpenAI-compatible server: llama.cpp, LM Studio, vLLM, SGLang.

    Large open-weight MoE models (DeepSeek, Qwen, Kimi) run here instead of a
    cloud API; point LOCAL_LLM_BASE_URL at the server's /v1 endpoint.
    """

    name = "local"
    local = True

    def __init__(self) -> None:
        self.base_url = cfg.LOCAL_LLM_BASE_URL
        self.model = cfg.LOCAL_LLM_MODEL
        self.key = cfg.LOCAL_LLM_API_KEY
        self.timeout = cfg.LOCAL_LLM_TIMEOUT

    def available(self) -> bool:
        if not super().available():
            return False
        try:
            requests.get(f"{self.base_url}/models", headers=self._headers(), timeout=2)
            return True
        except Exception:
            return False


class KimiProvider(_OpenAICompatProvider):
    """Moonshot Kimi K3 — 2.8T open-weight MoE via its OpenAI-compatible API."""

    name = "kimi"
    local = False

    def __init__(self) -> None:
        self.base_url = cfg.KIMI_BASE_URL
        self.model = cfg.KIMI_MODEL
        self.key = cfg.KIMI_API_KEY
        self.timeout = 120

    def available(self) -> bool:
        return bool(self.key) and len(self.key) > 20 and not self.key.lower().startswith("your")

    def _payload(self, system: str, messages: List[Dict[str, str]], *,
                 json_mode: bool, model: Optional[str], max_tokens: int,
                 temperature: Optional[float], stream: bool) -> Dict[str, Any]:
        # K3 keeps thinking on and fixes sampling params, so send neither
        # temperature nor top_p; reasoning effort is the supported knob.
        body: Dict[str, Any] = {
            "model": model or self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "max_completion_tokens": max_tokens,
            "reasoning_effort": cfg.KIMI_REASONING_EFFORT,
            "stream": stream,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        return body


class GeminiProvider:
    name = "gemini"
    local = False

    def __init__(self) -> None:
        self.key = cfg.GEMINI_API_KEY
        self.model = cfg.GEMINI_MODEL

    def available(self) -> bool:
        return bool(self.key) and len(self.key) > 30 and not self.key.lower().startswith("your")

    def chat(self, system: str, messages: List[Dict[str, str]], *,
             json_mode: bool = False, model: Optional[str] = None,
             max_tokens: int = 600, temperature: Optional[float] = None) -> str:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model or self.model}:generateContent?key={self.key}"
        )
        contents = [
            {"role": "model" if m["role"] in {"assistant", "model"} else "user",
             "parts": [{"text": m["content"]}]}
            for m in messages
        ]
        body: Dict[str, Any] = {
            "system_instruction": {"parts": [{"text": system}]},
            "contents": contents,
            "generationConfig": {
                "temperature": cfg.AI_TEMPERATURE if temperature is None else temperature,
                "maxOutputTokens": max_tokens,
            },
        }
        if json_mode:
            body["generationConfig"]["responseMimeType"] = "application/json"
        r = requests.post(url, json=body, timeout=60)
        r.raise_for_status()
        data = r.json()
        parts = data["candidates"][0]["content"].get("parts", [])
        return "".join(p.get("text", "") for p in parts).strip()

    def stream(self, system: str, messages: List[Dict[str, str]], **kw) -> Iterable[str]:
        yield self.chat(system, messages, **kw)


class OpenAIProvider:
    name = "openai"
    local = False

    def __init__(self) -> None:
        self.key = cfg.OPENAI_API_KEY
        self.model = cfg.OPENAI_MODEL

    def available(self) -> bool:
        return bool(self.key) and len(self.key) > 30 and not self.key.lower().startswith("your")

    def chat(self, system: str, messages: List[Dict[str, str]], *,
             json_mode: bool = False, model: Optional[str] = None,
             max_tokens: int = 600, temperature: Optional[float] = None) -> str:
        body = {
            "model": model or self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "temperature": cfg.AI_TEMPERATURE if temperature is None else temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        r = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {self.key}"},
            json=body, timeout=60,
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip()

    def stream(self, system: str, messages: List[Dict[str, str]], **kw) -> Iterable[str]:
        yield self.chat(system, messages, **kw)


class ClaudeProvider:
    name = "claude"
    local = False

    def __init__(self) -> None:
        self.key = cfg.CLAUDE_API_KEY
        self.model = cfg.CLAUDE_MODEL

    def available(self) -> bool:
        return bool(self.key) and len(self.key) > 30 and not self.key.lower().startswith("your")

    def chat(self, system: str, messages: List[Dict[str, str]], *,
             json_mode: bool = False, model: Optional[str] = None,
             max_tokens: int = 600, temperature: Optional[float] = None) -> str:
        body = {
            "model": model or self.model,
            "system": system,
            "messages": [
                {"role": "assistant" if m["role"] in {"assistant", "model"} else "user",
                 "content": m["content"]}
                for m in messages
            ],
            "max_tokens": max_tokens,
            "temperature": cfg.AI_TEMPERATURE if temperature is None else temperature,
        }
        r = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": self.key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json=body, timeout=60,
        )
        r.raise_for_status()
        return "".join(p.get("text", "") for p in r.json().get("content", [])).strip()

    def stream(self, system: str, messages: List[Dict[str, str]], **kw) -> Iterable[str]:
        yield self.chat(system, messages, **kw)


class Brain:
    def __init__(self) -> None:
        self.providers: List[Any] = []
        preference = cfg.BRAIN_PROVIDER
        candidates = {
            "local": LocalOpenAIProvider,
            "ollama": OllamaProvider,
            "kimi": KimiProvider,
            "gemini": GeminiProvider,
            "openai": OpenAIProvider,
            "claude": ClaudeProvider,
        }
        if preference == "auto":
            self.providers = [
                LocalOpenAIProvider(), OllamaProvider(), KimiProvider(),
                GeminiProvider(), OpenAIProvider(), ClaudeProvider(),
            ]
        elif preference in candidates:
            self.providers = [candidates[preference]()]
            if preference not in {"ollama", "local"}:
                # fall back to a local brain when the requested cloud is down
                self.providers.extend([LocalOpenAIProvider(), OllamaProvider()])
        else:
            self.providers = [LocalOpenAIProvider(), OllamaProvider()]
        self._active: Optional[Any] = None
        self._last_check = 0.0
        self.last_error = ""
        self.mode = cfg.DEFAULT_MODE
        self._failures: Dict[str, int] = {}
        self._cooldown_until: Dict[str, float] = {}
        self._last_latency: Dict[str, float] = {}
        self._intent_cache: "OrderedDict[str, tuple[float, Dict[str, Any]]]" = OrderedDict()

    def set_mode(self, mode: str) -> str:
        mode = (mode or "").lower().strip()
        if mode in cfg.MODES:
            self.mode = mode
        return self.mode

    def _mode_prompt(self) -> str:
        entry = cfg.MODES.get(self.mode) or cfg.MODES["normal"]
        return f"\n\nCurrent interface mode: {entry['label']}. {entry['prompt']}"

    # -------------------------------------------------------------- provider
    def _cooling(self, provider: Any) -> bool:
        return time.time() < self._cooldown_until.get(getattr(provider, "name", "?"), 0.0)

    def _mark_success(self, provider: Any) -> None:
        name = getattr(provider, "name", "?")
        self._failures[name] = 0
        self._cooldown_until[name] = 0.0
        self.last_error = ""

    def _mark_failure(self, provider: Any, exc: Exception) -> None:
        name = getattr(provider, "name", "?")
        self._failures[name] = self._failures.get(name, 0) + 1
        self.last_error = str(exc)
        if self._failures[name] >= 3:
            self._cooldown_until[name] = time.time() + 60
            log.warning("circuit opened for %s after %d failures: %s",
                        name, self._failures[name], exc)
        if self._active is provider:
            self._active = None

    def _record(self, provider: Any, task: str, started: float, ok: bool,
                error: str | None = None, prompt: str = "",
                completion: str = "") -> None:
        latency = (time.time() - started) * 1000
        self._last_latency[getattr(provider, "name", "?")] = round(latency, 1)
        if not cfg.AI_METRICS_ENABLED:
            return
        try:
            db.log_metric(
                getattr(provider, "name", "unknown"),
                getattr(provider, "model", ""),
                task, latency, ok=ok,
                prompt_tokens=len(prompt) // 4,
                completion_tokens=len(completion) // 4,
                error=(error or "")[:300] or None,
            )
        except Exception:
            log.debug("metric write failed", exc_info=True)

    def _route_model(self, provider: Any, text: str, task: str) -> Optional[str]:
        """Send long or analytical requests to the deep model when it differs."""
        if not cfg.AI_ROUTER_ENABLED or not isinstance(provider, OllamaProvider):
            return None
        if task in {"intent", "classify"}:
            return None
        deep = cfg.AI_DEEP_MODEL
        if deep and deep != cfg.OLLAMA_MODEL and (len(text) > 400 or DEEP_HINTS.search(text)):
            return deep
        return None

    def _eligible(self) -> List[Any]:
        """Providers allowed right now; offline mode drops every cloud brain."""
        if connectivity.offline_active():
            return [p for p in self.providers if getattr(p, "local", True)]
        return list(self.providers)

    def _pick(self) -> Any:
        now = time.time()
        eligible = self._eligible()
        if self._active is not None and self._active not in eligible:
            self._active = None
        if (self._active is not None and now - self._last_check < 30
                and not self._cooling(self._active)):
            return self._active
        for provider in eligible:
            if self._cooling(provider):
                continue
            try:
                if provider.available():
                    self._active = provider
                    self._last_check = now
                    return provider
            except Exception as exc:  # pragma: no cover - defensive
                self.last_error = str(exc)
        self._active = None
        return None

    def status(self) -> dict:
        p = self._pick()
        offline = connectivity.offline_active()
        return {
            "provider": getattr(p, "name", "offline"),
            "model": getattr(p, "model", ""),
            "online": p is not None,
            "offline": offline,
            "error": self.last_error,
        }

    def health(self) -> dict:
        now = time.time()
        active = self._pick()
        offline = connectivity.offline_active()
        items = []
        for provider in self._eligible():
            name = getattr(provider, "name", "?")
            items.append({
                "name": name,
                "model": getattr(provider, "model", ""),
                "failures": self._failures.get(name, 0),
                "cooling": now < self._cooldown_until.get(name, 0.0),
                "last_latency_ms": self._last_latency.get(name),
            })
        return {
            "active": getattr(active, "name", "offline"),
            "online": active is not None,
            "offline": offline,
            "provider": getattr(active, "name", "offline"),
            "model": getattr(active, "model", ""),
            "error": self.last_error,
            "route_model": cfg.AI_DEEP_MODEL if cfg.AI_ROUTER_ENABLED else "",
            "providers": items,
        }

    def benchmark(self, timeout: float | None = None) -> dict:
        """One-token probe per provider to compare real latency."""
        limit = max(5.0, timeout or cfg.AI_BENCHMARK_TIMEOUT)
        results = []
        for provider in self._eligible():
            name = getattr(provider, "name", "?")
            started = time.time()
            try:
                if not provider.available():
                    results.append({"name": name, "ok": False, "error": "unavailable"})
                    continue
                provider.chat("Reply with OK only.", [{"role": "user", "content": "ping"}],
                              max_tokens=4, temperature=0.0)
                elapsed = (time.time() - started) * 1000
                if elapsed > limit * 1000:
                    raise TimeoutError("probe exceeded benchmark timeout")
                self._mark_success(provider)
                results.append({"name": name, "ok": True, "latency_ms": round(elapsed, 1)})
            except Exception as exc:
                self._mark_failure(provider, exc)
                results.append({"name": name, "ok": False, "error": str(exc)[:200]})
        results.sort(key=lambda item: item.get("latency_ms", float("inf")))
        return {"results": results, "ts": datetime.now().isoformat(timespec="seconds")}

    def reset_circuit(self, name: str | None = None) -> None:
        if name:
            self._failures.pop(name, None)
            self._cooldown_until.pop(name, None)
        else:
            self._failures.clear()
            self._cooldown_until.clear()
        self.last_error = ""
        self._active = None
        self._last_check = 0.0

    # -------------------------------------------------------------- utilities
    @staticmethod
    def _trim(messages: List[Dict[str, str]], limit: int | None = None) -> List[Dict[str, str]]:
        limit = max(4, int(limit or cfg.AI_CONTEXT_MESSAGES))
        kept: List[Dict[str, str]] = []
        for m in messages[-limit:]:
            content = str(m.get("content") or "")
            if len(content) > 3000:
                content = content[:2000] + "\n...[trimmed]...\n" + content[-800:]
            kept.append({"role": m["role"], "content": content})
        return kept

    @staticmethod
    def _extract_json(raw: str) -> Optional[dict]:
        raw = (raw or "").strip()
        raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.MULTILINE).strip()
        try:
            value = json.loads(raw)
            return value if isinstance(value, dict) else None
        except json.JSONDecodeError:
            pass
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end > start:
            try:
                value = json.loads(raw[start:end + 1])
                return value if isinstance(value, dict) else None
            except json.JSONDecodeError:
                return None
        return None

    def _memory_context(self, query: str) -> str:
        try:
            from backend import memory

            learned = memory.context(query, limit=6)
            money = db.money_summary()
            contacts = db.list_contacts()[:20]
        except Exception:
            return ""
        lines: List[str] = []
        if learned:
            lines.append(learned)
        if contacts:
            lines.append("Known contacts: " + ", ".join(f"{c['name']} ({c['platform']})" for c in contacts))
        if money["income"] or money["spent"]:
            lines.append(
                f"This month's money: income {money['income']:.0f}, spent {money['spent']:.0f}, "
                f"balance {money['balance']:.0f}."
            )
        return "\n".join(lines)

    # -------------------------------------------------------------- public API
    def chat(self, text: str, history: List[Dict[str, str]] | None = None,
             json_mode: bool = False, max_tokens: int = 500) -> str:
        provider = self._pick()
        if provider is None:
            return ""
        system = cfg.JARVIS_SYSTEM_PROMPT + "\n\n" + _now_context() + self._mode_prompt()
        context = self._memory_context(text)
        if context:
            system += "\n\n" + context
        messages = self._trim([*(history or []), {"role": "user", "content": text}])
        model = self._route_model(provider, text, "chat")
        started = time.time()
        try:
            reply = provider.chat(system, messages, json_mode=json_mode,
                                   max_tokens=max_tokens, model=model)
            self._mark_success(provider)
            self._record(provider, "chat", started, True, prompt=system + text,
                         completion=reply or "")
            return reply
        except Exception as exc:
            log.warning("%s chat failed: %s", provider.name, exc)
            self._mark_failure(provider, exc)
            self._record(provider, "chat", started, False, error=str(exc), prompt=text)
            return ""

    def stream_chat(self, text: str, history: List[Dict[str, str]] | None = None,
                    max_tokens: int = 400) -> Iterable[str]:
        provider = self._pick()
        if provider is None:
            yield ""
            return
        system = (cfg.JARVIS_SYSTEM_PROMPT + "\n\n" + _now_context()
                  + self._mode_prompt() + "\n\nKeep the reply short and speakable.")
        learned = self._memory_context(text)
        if learned:
            system += "\n\n" + learned
        messages = self._trim([*(history or []), {"role": "user", "content": text}])
        model = self._route_model(provider, text, "stream")
        started = time.time()
        chars = 0
        extra = {"model": model} if model else {}
        try:
            for token in provider.stream(system, messages, max_tokens=max_tokens, **extra):
                chars += len(token or "")
                yield token
        except Exception as exc:
            log.warning("stream failed: %s", exc)
            self._mark_failure(provider, exc)
            self._record(provider, "stream", started, False, error=str(exc),
                         prompt=text, completion="x" * chars)
            return
        self._mark_success(provider)
        self._record(provider, "stream", started, True, prompt=system + text,
                     completion="x" * chars)

    def parse_intent(self, text: str, history: List[Dict[str, str]] | None = None) -> Dict[str, Any]:
        provider = self._pick()
        fallback = {"action": "chat", "parameters": {}, "confidence": 0.0, "speech": ""}
        if provider is None:
            return fallback

        recent = "\n".join(f"{m['role']}: {m['content']}" for m in (history or [])[-4:])
        cache_key = f"{text}\u0000{recent}"
        cached = self._intent_cache.get(cache_key)
        if cached and time.time() - cached[0] < 90:
            return dict(cached[1])
        prompt = (
            f"{_now_context()}\n\n{TOOL_SHEET}\n\n"
            "Map the user's command to exactly one action. "
            "If it is a question, conversation, advice, or nothing in the list fits, use 'chat'.\n"
            "Reply with JSON only, matching:\n"
            f"{json.dumps(INTENT_SCHEMA)}\n\n"
            + (f"Recent conversation:\n{recent}\n\n" if recent else "")
            + f"User command: {text!r}"
        )
        started = time.time()
        try:
            raw = provider.chat(
                "You convert commands into JSON. Output JSON only.",
                [{"role": "user", "content": prompt}],
                json_mode=True, max_tokens=260, temperature=0.0,
            )
        except Exception as exc:
            log.warning("intent provider failed: %s", exc)
            self._mark_failure(provider, exc)
            self._record(provider, "intent", started, False, error=str(exc), prompt=text)
            return fallback

        data = self._extract_json(raw)
        intent = validate_intent(data)
        if not intent:
            log.debug("unparseable intent: %r", (raw or "")[:200])
            self._record(provider, "intent", started, False,
                         error="invalid intent json", prompt=text, completion=raw or "")
            return fallback
        self._mark_success(provider)
        self._record(provider, "intent", started, True, prompt=prompt, completion=raw or "")
        self._intent_cache[cache_key] = (time.time(), dict(intent))
        while len(self._intent_cache) > 128:
            self._intent_cache.popitem(last=False)
        return intent

    def plan(self, goal: str, history: List[Dict[str, str]] | None = None) -> List[dict]:
        """Break a goal into concrete tool steps. Returns [] when unsure."""
        provider = self._pick()
        if provider is None:
            return []
        recent = "\n".join(f"{m['role']}: {m['content']}" for m in (history or [])[-4:])
        prompt = (
            f"{_now_context()}\n\n{TOOL_SHEET}\n\n"
            "Break the user's goal into two to six concrete steps on this Windows PC. "
            "Each step must use exactly one action from the tool sheet and only the "
            "parameters it needs. Never include shutdown, restart, delete, or shell "
            "commands. Do not repeat an action that has already achieved its purpose. "
            'Reply as JSON: {"steps":[{"action":"...","parameters":{...},'
            '"say":"one short sentence"}]}\n\n'
            + (f"Recent conversation:\n{recent}\n\n" if recent else "")
            + f"Goal: {goal!r}"
        )
        started = time.time()
        try:
            raw = provider.chat(
                "You are a careful task planner. Output JSON only.",
                [{"role": "user", "content": prompt}],
                json_mode=True, max_tokens=650, temperature=0.0,
            )
        except Exception as exc:
            log.warning("planner provider failed: %s", exc)
            self._mark_failure(provider, exc)
            self._record(provider, "plan", started, False, error=str(exc), prompt=goal)
            return []
        data = self._extract_json(raw) or {}
        steps = data.get("steps")
        self._mark_success(provider)
        self._record(provider, "plan", started, True, prompt=prompt, completion=raw or "")
        return steps if isinstance(steps, list) else []

    def summarise(self, text: str, max_words: int = 120) -> str:
        return self.chat(
            f"Summarise the following for a spoken briefing in under {max_words} words. "
            f"Lead with the most important item.\n\n{text}",
            max_tokens=350,
        )

    def quick_model_chat(self, text: str) -> str:
        """Use the tiny model for trivial classification tasks."""
        provider = self._pick()
        if isinstance(provider, OllamaProvider):
            try:
                return provider.chat(
                    "Answer with one word only.", [{"role": "user", "content": text}],
                    model=cfg.OLLAMA_FAST_MODEL, max_tokens=8, temperature=0.0,
                )
            except Exception:
                return ""
        return self.chat(text, max_tokens=20)


brain = Brain()
