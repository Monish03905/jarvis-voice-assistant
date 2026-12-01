"""Owner Authorization Gateway for the personal device ecosystem.

Every execution route — HUD, Windows tray client, phone app, agents and
plugins — is expected to pass through :func:`authorize` before it runs. The
gateway joins the signals the owner asked for:

    voice score  ->  trusted device  ->  fresh nonce  ->  risk level
                                                        low    = run
                                                        medium = confirm
                                                        high   = confirm + code

Voice is convenience-grade. It never replaces device authentication: a remote
request must come from a paired, explicitly trusted device, carry a single-use
nonce for state-changing work, and a high-risk action also needs the numeric
code shown on the owner's laptop HUD. The owner's own workstation (loopback)
is trusted directly; its destructive commands still go through the agent's
confirmation modal.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from datetime import datetime, timedelta

import config as cfg
from backend import db
from backend.skills import security

log = logging.getLogger(__name__)

RISK_ORDER = {"low": 0, "medium": 1, "high": 2}

LOCK_KEY = "gateway_lock"
LOCK_REASON = "gateway_lock_reason"
LOCK_UNTIL = "gateway_lock_until"

# Paths that stay reachable while the gateway is locked so the owner can see
# the state and unlock it.
LOCK_ALLOWED = {
    "/healthz", "/readyz", "/api/health", "/api/status",
    "/api/owner/status", "/api/owner/unlock", "/api/owner/attempts",
}

_CHALLENGE_WORDS = (
    "amber", "anchor", "atlas", "beacon", "birch", "cobalt", "comet", "coral",
    "delta", "ember", "falcon", "fjord", "garnet", "harbor", "indigo", "jasmine",
    "kelp", "linen", "maple", "nectar", "onyx", "orbit", "pearl", "quill",
    "raven", "saffron", "sable", "timber", "umber", "violet", "willow", "zephyr",
)

_HIGH_PATTERNS = (
    r"\b(delete|remove|erase|format|wipe)\b.*\b(file|folder|drive|disk|everything|all|data)\b",
    r"\b(shut ?down|restart|reboot|hibernate|log ?off|sign ?out|factory reset)\b",
    r"\b(send|email|reply|whatsapp|telegram|message|sms|tweet|post|publish|dm)\b",
    r"\b(call|dial)\b",
    r"\b(transfer|pay|payment|purchase|buy|checkout)\b",
    r"\b(uninstall|install|upgrade|update)\b",
    r"\b(shell|powershell|cmd|command prompt|terminal)\b",
    r"\b(registry|firewall|credential|password|api key|token)\b",
    r"\b(git push|deploy|npm publish)\b",
)
_MEDIUM_PATTERNS = (
    r"\b(open|launch|start|close|quit|kill)\b",
    r"\b(write|create|save|move|copy|rename|edit|append)\b",
    r"\b(browse|download|upload|scroll|click|type|search)\b",
    r"\b(volume|brightness|mute|unmute|play|pause|skip)\b",
    r"\b(screenshot|camera|record|scan|ocr)\b",
    r"\b(workflow|plan|schedule|remind|timer|alarm|focus)\b",
)
_HIGH_RE = re.compile("|".join(_HIGH_PATTERNS), re.IGNORECASE)
_MEDIUM_RE = re.compile("|".join(_MEDIUM_PATTERNS), re.IGNORECASE)

# Actions that only read state. security.classify() treats any non-local source
# as at least medium, so pure reads are lifted back down here.
_READ_ACTIONS = {
    "status", "health", "list", "get", "search", "weather", "time", "today",
    "info", "diagnostics", "briefing", "recall", "agenda", "tasks", "summary",
}

# Denials that represent a failed authentication attempt (they feed the
# automatic lockout). A missing confirmation code is not counted.
FAIL_REASONS = {
    "speaker_mismatch", "replay", "challenge_mismatch",
    "bad_pin", "unknown_device", "missing_nonce", "voice_required",
}


# ------------------------------------------------------------------ helpers
def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def normalize(name: str | None) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", (name or "").lower()).strip()


def ensure_defaults() -> None:
    """Seed the owner's two devices once; never re-enable a removed one."""
    for item in (cfg.OWNER_TRUSTED_DEVICES or "").split(";"):
        item = item.strip()
        if not item:
            continue
        label, _, kind = item.partition("|")
        label = label.strip()
        if not label:
            continue
        db.seed_trusted_device(normalize(label), label, (kind.strip() or "phone").lower())


def trusted() -> list[dict]:
    ensure_defaults()
    return db.trusted_devices()


def is_trusted(name: str | None) -> bool:
    key = normalize(name)
    if not key:
        return False
    return any(device["key"] == key for device in trusted())


def enroll(name: str, kind: str = "phone", notes: str = "", confirm: bool = False) -> dict:
    """Add a device to the trusted allowlist. Explicit confirmation required."""
    label = (name or "").strip()
    if not label:
        raise ValueError("A device name is required.")
    if not confirm:
        raise PermissionError("Enrolling a device changes who can control JARVIS; pass confirm=true.")
    kind = (kind or "phone").strip().lower()
    if kind not in ("phone", "laptop", "tablet", "watch", "desktop"):
        kind = "phone"
    db.trust_device(normalize(label), label, kind, notes)
    security.audit("device_trusted", "high", target=label, channel="local",
                   detail={"kind": kind})
    return {"key": normalize(label), "label": label, "kind": kind, "notes": notes}


def untrust(name: str, confirm: bool = False) -> dict:
    key = normalize(name)
    if not key:
        raise ValueError("A device name is required.")
    if not confirm:
        raise PermissionError("Removing a trusted device needs confirm=true.")
    db.untrust_device(key)
    security.audit("device_untrusted", "high", target=key, channel="local")
    return {"key": key, "active": False}


# ------------------------------------------------------------------ emergency lock
def lock(reason: str = "manual") -> dict:
    until = (datetime.now() + timedelta(minutes=cfg.AUTH_LOCK_MINUTES)).isoformat(timespec="seconds")
    db.set_setting(LOCK_KEY, "1")
    db.set_setting(LOCK_REASON, reason)
    db.set_setting(LOCK_UNTIL, until)
    security.audit("owner_lock", "critical", target="gateway",
                   detail={"reason": reason, "until": until})
    return {"locked": True, "reason": reason, "until": until}


def _clear_lock() -> None:
    db.set_setting(LOCK_KEY, "0")
    db.set_setting(LOCK_REASON, "")
    db.set_setting(LOCK_UNTIL, "")


def lock_state() -> dict:
    if db.get_setting(LOCK_KEY, "0") != "1":
        return {"locked": False, "reason": "", "until": ""}
    until = db.get_setting(LOCK_UNTIL, "") or ""
    if until and until <= _now():
        _clear_lock()
        return {"locked": False, "reason": "", "until": ""}
    return {"locked": True, "reason": db.get_setting(LOCK_REASON, "") or "", "until": until}


def locked() -> bool:
    return bool(lock_state()["locked"])


def unlock(pin: str = "", local: bool = False, confirm: bool = False) -> bool:
    if not (local or confirm):
        raise PermissionError("Unlocking JARVIS needs confirm=true or a local request.")
    if cfg.OWNER_PIN_HASH and not verify_pin("owner_unlock", {}, pin):
        security.audit("owner_unlock", "critical", status="denied", target="gateway",
                       detail={"reason": "bad_pin"})
        return False
    _clear_lock()
    security.audit("owner_unlock", "high", target="gateway",
                   detail={"channel": "local" if local else "remote"})
    return True


# ------------------------------------------------------------------ nonces & challenges
def issue_nonce(device: str | None, ttl: int | None = None) -> dict:
    nonce = secrets.token_urlsafe(18)
    db.add_gateway_nonce(nonce, normalize(device), "request", None, ttl or cfg.GATEWAY_NONCE_TTL)
    return {"nonce": nonce, "expires_in": ttl or cfg.GATEWAY_NONCE_TTL}


def issue_challenge(device: str | None, phrase: str | None = None) -> dict:
    if not device:
        raise ValueError("A device name is required for a voice challenge.")
    words = phrase.split() if phrase else [secrets.choice(_CHALLENGE_WORDS) for _ in range(3)]
    prompt = " ".join(words)
    nonce = secrets.token_urlsafe(18)
    db.add_gateway_nonce(nonce, normalize(device), "challenge", prompt, cfg.GATEWAY_CHALLENGE_TTL)
    return {
        "nonce": nonce,
        "challenge": prompt,
        "expires_in": cfg.GATEWAY_CHALLENGE_TTL,
        "instruction": f'Say the challenge phrase exactly: "{prompt}"',
    }


def _challenge_check(device: str, spoken: str) -> bool | None:
    pending = db.pending_challenge(normalize(device))
    if not pending:
        return None
    if normalize(pending.get("prompt") or "") in normalize(spoken):
        db.consume_gateway_nonce(pending["nonce"])
        return True
    return False


# ------------------------------------------------------------------ risk
def risk_for_command(text: str) -> str:
    clean = (text or "").strip()
    if not clean:
        return "low"
    if _HIGH_RE.search(clean):
        return "high"
    if _MEDIUM_RE.search(clean):
        return "medium"
    return "low"


def risk(action: str, params: dict | None = None, source: str = "api") -> str:
    key = (action or "").strip().lower()
    if key in _READ_ACTIONS or key.split(" ")[0] in _READ_ACTIONS:
        return "low"
    try:
        base = security.classify(action or "gateway", params or {}, source)
    except Exception:  # pragma: no cover - defensive
        base = "medium"
    if base in ("critical", "high"):
        return "high"
    if base == "medium":
        return "medium"
    return "low"


def _max_risk(*levels: str) -> str:
    return max(levels, key=lambda item: RISK_ORDER.get(item, 0))


def command_action(text: str) -> str:
    words = re.findall(r"[a-z]+", (text or "").lower())
    return " ".join(words[:3]) or "command"


# ------------------------------------------------------------------ strong auth
def verify_pin(action: str, params: dict | None, pin: str) -> bool:
    clean = re.sub(r"\D", "", pin or "")
    if len(clean) < 4:
        return False
    if cfg.OWNER_PIN_HASH:
        return hmac.compare_digest(
            hashlib.sha256(clean.encode("utf-8")).hexdigest(), cfg.OWNER_PIN_HASH
        )
    return security.verify_second_factor(action or "gateway", params or {}, clean,
                                         channel="gateway")


def start_strong_auth(action: str, params: dict | None = None) -> dict:
    if cfg.OWNER_PIN_HASH:
        return {
            "mode": "pin",
            "instruction": "Enter the owner PIN on the device that requested the action.",
            "expires_in": cfg.SECOND_FACTOR_TTL,
        }
    code = security.start_second_factor(action or "gateway", params or {},
                                        channel="gateway")
    return {
        "mode": "code",
        "code": code,
        "expires_in": cfg.SECOND_FACTOR_TTL,
        "instruction": "A code was issued. It is shown on the JARVIS laptop HUD only.",
    }


# ------------------------------------------------------------------ gateway
def authorize(action: str = "", *, source: str = "api", device: str | None = None,
              local: bool = False, voice: dict | None = None,
              params: dict | None = None, confirm: bool = False, pin: str = "",
              nonce: str = "", text: str = "", ip: str | None = None,
              derived_action: bool = False) -> dict:
    """Run the full identity -> device -> nonce -> risk pipeline.

    Returns a decision dict; callers must honor ``verdict``:
    ``allow`` runs, ``denied`` refuses, and the ``needs_*``/``ask_verification``
    verdicts ask the owner for more proof before retrying.
    """
    db.prune_gateway_nonces()
    ensure_defaults()
    local = bool(local)
    device_key = normalize(device)
    label = device or ("Dell laptop (local)" if local else "unknown")
    # A command's action label is derived from the text; the text classifier is
    # then the source of truth. Explicit action names (routes, plugins) are used
    # as given.
    base = "low" if derived_action else risk(action, params or {}, source)
    level = _max_risk(base, risk_for_command(text) if text else "low")
    score = None
    verdict, reason = "allow", ""

    if local:
        trusted_ok = bool(cfg.TRUST_LOOPBACK)
    elif device_key:
        trusted_ok = is_trusted(device_key) or not cfg.OWNER_REQUIRE_TRUSTED
    else:
        trusted_ok = False

    if lock_state()["locked"]:
        verdict, reason = "denied", "owner_lock"
    elif not trusted_ok:
        verdict, reason = "denied", "unknown_device"
    elif not local and nonce:
        record = db.get_gateway_nonce(nonce)
        if not record or (record.get("device") and record["device"] != device_key):
            verdict, reason = "denied", "replay"
        else:
            db.consume_gateway_nonce(nonce)
    elif not local and level != "low" and cfg.OWNER_REQUIRE_TRUSTED:
        verdict, reason = "denied", "missing_nonce"

    if verdict == "allow" and voice:
        score = voice.get("score")
        prompt = voice.get("prompt")
        if prompt:
            checked = _challenge_check(device_key or label, prompt)
            if checked is False:
                verdict, reason = "denied", "challenge_mismatch"
        if verdict == "allow":
            failed = voice.get("verified") is False or (
                score is not None and score < cfg.VOICE_MATCH_THRESHOLD
            )
            if failed:
                if score is not None and score > 0.4:
                    verdict, reason = "ask_verification", "low_confidence"
                else:
                    verdict, reason = "denied", "speaker_mismatch"
    elif verdict == "allow" and source == "voice" and cfg.OWNER_VOICE_REQUIRED and cfg.VOICE_LOCK_ENABLED:
        verdict, reason = "denied", "voice_required"

    if verdict == "allow":
        if local:
            reason = "delegate_confirmation" if level == "high" else "local_owner"
        elif level == "low":
            reason = "trusted_device"
        elif level == "medium":
            if confirm:
                reason = "confirmed"
            else:
                verdict, reason = "needs_confirmation", "medium risk"
        else:
            if not confirm:
                verdict, reason = "needs_confirmation", "high risk"
            elif verify_pin(action or "gateway", params or {}, pin):
                reason = "strong_auth"
            else:
                verdict = "needs_strong_auth"
                reason = "bad_pin" if pin else "pin_required"

    attempt_device = label
    db.log_gateway_attempt(action or "gateway", source, attempt_device, level,
                           verdict, reason, score, ip)
    if verdict != "allow" or level == "high":
        security.audit(action or "gateway", level, verdict, target=attempt_device,
                       channel=source,
                       detail={"reason": reason, "device": attempt_device, "score": score})

    if reason in FAIL_REASONS:
        cutoff = (datetime.now() - timedelta(minutes=cfg.AUTH_FAILURE_WINDOW_MINUTES)).isoformat(timespec="seconds")
        if db.gateway_failures(since=cutoff) >= cfg.AUTH_MAX_FAILURES:
            lock("too many failed authentications")

    return {
        "ok": verdict == "allow",
        "verdict": verdict,
        "risk": level,
        "reason": reason,
        "action": action or "gateway",
        "device": attempt_device,
        "source": source,
        "voice_score": score,
        "locked": locked(),
    }


def precheck(path: str) -> tuple[bool, str]:
    """Cheap middleware check: emergency lock only."""
    if locked() and path not in LOCK_ALLOWED:
        return False, "owner_lock"
    return True, ""


# ------------------------------------------------------------------ status
def status(limit: int = 10) -> dict:
    cutoff = (datetime.now() - timedelta(minutes=cfg.AUTH_FAILURE_WINDOW_MINUTES)).isoformat(timespec="seconds")
    state = lock_state()
    return {
        "locked": state["locked"],
        "lock_reason": state["reason"],
        "lock_until": state["until"],
        "trusted_devices": trusted(),
        "require_trusted": cfg.OWNER_REQUIRE_TRUSTED,
        "voice_required": cfg.OWNER_VOICE_REQUIRED,
        "voice_threshold": cfg.VOICE_MATCH_THRESHOLD,
        "pin_configured": bool(cfg.OWNER_PIN_HASH),
        "strong_auth_mode": "pin" if cfg.OWNER_PIN_HASH else "code",
        "max_failures": cfg.AUTH_MAX_FAILURES,
        "failure_window_minutes": cfg.AUTH_FAILURE_WINDOW_MINUTES,
        "recent_failures": db.gateway_failures(since=cutoff),
        "recent_attempts": db.gateway_attempts(limit),
    }
