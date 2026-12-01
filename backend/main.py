"""FastAPI server: REST and WebSocket API for the JARVIS HUD."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlsplit

import psutil
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import iterate_in_threadpool

import config as cfg
import backend.db as db
from backend import agents, autonomy, capabilities, coding_factory, debug_engine, device_hub, evolution, mcp_client, memory, owner_gateway, plugins, scheduler, skill_versions, software_factory, task_engine, voice
from backend.agent import JarvisAgent
from backend.brain import brain
from backend.skills import browser, knowledge, news, phone, updater
from backend.skills import email_skill, hardware, home, planner, research, security
from backend.skills import devtools, productivity, vision_extra, workflow
from backend.skills import tasks as tasks_skill
from backend.skills import vision
from backend.voice import list_microphones

cfg.setup_logging()
log = logging.getLogger("jarvis.server")

_clients: List[WebSocket] = []
agent: Optional[JarvisAgent] = None


async def hud_emit(payload: Dict[str, Any]) -> None:
    dead = []
    for ws in list(_clients):
        try:
            await ws.send_json(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        if ws in _clients:
            _clients.remove(ws)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global agent
    for warning in cfg.validate_config():
        log.warning(warning)
    agent = JarvisAgent(hud_emit=hud_emit)
    await agent.start()
    loop = asyncio.get_running_loop()

    def _broadcast(payload: Dict[str, Any]) -> None:
        try:
            asyncio.run_coroutine_threadsafe(hud_emit(payload), loop)
        except RuntimeError:
            pass

    device_hub.set_notifier(_broadcast)
    task_engine.set_notifier(_broadcast)
    device_hub.sweep()
    device_hub.prune()
    for paused in task_engine.recover():
        log.info("task %s paused after restart", paused["task_id"])

    async def _hub_upkeep() -> None:
        while True:
            await asyncio.sleep(30)
            try:
                device_hub.sweep()
            except Exception:
                log.debug("hub upkeep failed", exc_info=True)

    upkeep = asyncio.create_task(_hub_upkeep())
    log.info("JARVIS server ready on http://%s:%s", cfg.HOST, cfg.PORT)
    yield
    upkeep.cancel()
    device_hub.set_notifier(None)
    task_engine.set_notifier(None)
    if agent:
        await agent.stop()


app = FastAPI(title="JARVIS", version=cfg.VERSION, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000", "http://127.0.0.1:3000",
        "http://localhost:3001", "http://127.0.0.1:3001",
        "http://localhost:5173", "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_PUBLIC_PATHS = {
    "/", "/manifest.json", "/sw.js", "/favicon.ico", "/logo192.png",
    "/logo512.png", "/healthz", "/readyz", "/api/health", "/api/pair",
}


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _request_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.query_params.get("token")


@app.middleware("http")
async def security_gate(request: Request, call_next):
    request_id = request.headers.get(cfg.REQUEST_ID_HEADER) or uuid.uuid4().hex[:12]
    request.state.request_id = request_id
    if request.method == "OPTIONS":
        return await call_next(request)

    ip = _client_ip(request)
    local = security.is_loopback(ip) and cfg.TRUST_LOOPBACK
    ok, retry = security.rate_limit(f"http:{ip}")
    if not ok:
        security.audit("rate_limited", "medium", "denied", target=request.url.path,
                       channel="http", request_id=request_id, detail={"ip": ip})
        return JSONResponse(
            {"detail": "Too many requests. Slow down."},
            status_code=429, headers={"Retry-After": str(retry)},
        )

    path = request.url.path
    protected = path.startswith("/api/") and path not in _PUBLIC_PATHS
    if path.startswith("/api/"):
        allowed, blocked = owner_gateway.precheck(path)
        if not allowed:
            security.audit("owner_lock_blocked", "high", "denied", target=path,
                           channel="http", request_id=request_id, detail={"ip": ip})
            return JSONResponse(
                {"detail": "JARVIS is locked. Unlock it from an owner device."},
                status_code=423,
                headers={"X-Jarvis-Reason": blocked},
            )
    if not local and cfg.REMOTE_ACCESS_ENABLED:
        if protected:
            session = security.authenticate(_request_token(request))
            if not session:
                security.audit("remote_denied", "high", "denied", target=path,
                               channel="http", request_id=request_id, detail={"ip": ip})
                return JSONResponse({"detail": "Pair this device first."}, status_code=401)
            if cfg.OWNER_REQUIRE_TRUSTED and not owner_gateway.is_trusted(session.get("device_name")):
                security.audit("remote_untrusted_device", "high", "denied", target=path,
                               channel="http", request_id=request_id,
                               detail={"ip": ip, "device": session.get("device_name")})
                return JSONResponse(
                    {"detail": "This device is not in the owner's trusted list."},
                    status_code=403,
                )
            request.state.device = session
    elif not local and not cfg.REMOTE_ACCESS_ENABLED:
        return JSONResponse({"detail": "Remote access is disabled."}, status_code=403)
    request.state.local = local

    response = await call_next(request)
    response.headers[cfg.REQUEST_ID_HEADER] = request_id
    return response


# ---------------------------------------------------------------------------
# models
# ---------------------------------------------------------------------------
class CommandRequest(BaseModel):
    text: str = ""
    source: str = "ui"
    confirm: bool = False
    pin: str = ""
    nonce: str = ""
    voice_verified: Optional[bool] = None
    voice_score: Optional[float] = None
    voice_prompt: Optional[str] = None


class ExpenseRequest(BaseModel):
    amount: float
    category: str = "general"
    note: str = ""


class IncomeRequest(BaseModel):
    amount: float
    note: str = ""


class BudgetRequest(BaseModel):
    category: str
    amount: float


class ContactRequest(BaseModel):
    name: str
    platform: str = "any"
    handle: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    notes: Optional[str] = None


class EmailTestRequest(BaseModel):
    account: Optional[str] = None


class ModeRequest(BaseModel):
    mode: str


class PrivacyRequest(BaseModel):
    on: bool = True


class ResearchRequest(BaseModel):
    topic: str
    depth: int = 3


class TaskRequest(BaseModel):
    title: str
    when: str = ""
    priority: int = 2


class MemoryRequest(BaseModel):
    text: str
    kind: str = "fact"
    layer: str = "long"
    importance: int = 3
    pinned: bool = False


class KnowledgeIngestRequest(BaseModel):
    paths: Optional[str] = None
    title: str = ""
    text: str = ""


class KnowledgeAskRequest(BaseModel):
    question: str
    limit: int = 5


class ScheduleJobRequest(BaseModel):
    goal: str
    when: str = ""
    repeat_seconds: int = 0


class DagRequest(BaseModel):
    goal: str
    steps: List[Dict[str, Any]]
    confirm: bool = False


class StreamRequest(BaseModel):
    text: str
    max_tokens: int = 350


class VoiceEnrollRequest(BaseModel):
    seconds: Optional[int] = None
    name: str = "owner"


class VoiceSamplesRequest(BaseModel):
    samples: List[str] = []
    name: str = "owner"


class VoiceVerifyRequest(BaseModel):
    audio: str = ""
    device: str = ""


class OwnerDeviceRequest(BaseModel):
    name: str
    kind: str = "phone"
    notes: str = ""
    confirm: bool = False


class OwnerUnlockRequest(BaseModel):
    pin: str = ""
    confirm: bool = False


class GatewayRequest(BaseModel):
    action: str = ""
    text: str = ""
    source: str = "api"
    device: Optional[str] = None
    local: Optional[bool] = None
    params: Dict[str, Any] = {}
    confirm: bool = False
    pin: str = ""
    nonce: str = ""
    voice_verified: Optional[bool] = None
    voice_score: Optional[float] = None
    voice_prompt: Optional[str] = None


class ChallengeRequest(BaseModel):
    device: str
    phrase: Optional[str] = None


class StrongAuthRequest(BaseModel):
    action: str = "gateway"
    params: Dict[str, Any] = {}


class HubCommandRequest(BaseModel):
    device: str
    action: str = "command"
    params: Dict[str, Any] = {}
    ttl: Optional[int] = None
    idempotency_key: Optional[str] = None
    text: str = ""
    confirm: bool = False
    pin: str = ""
    nonce: str = ""


class HubResultRequest(BaseModel):
    ok: bool = True
    result: Any = None
    error: str = ""


class HubNotifyRequest(BaseModel):
    device: str
    title: str = "JARVIS"
    text: str = ""


class HubTaskRequest(BaseModel):
    title: str
    target: str = ""
    origin: str = ""
    priority: int = 2
    permissions: List[str] = []
    plan: List[Any] = []
    confirm: bool = False
    pin: str = ""
    nonce: str = ""


class HubTaskStatusRequest(BaseModel):
    state: str
    message: str = ""
    result: Any = None
    error: str = ""
    progress: Optional[int] = None


class HubCheckpointRequest(BaseModel):
    label: str
    progress: Optional[int] = None
    data: Any = None


class HubReassignRequest(BaseModel):
    target: str


class MCPCallRequest(BaseModel):
    server: str
    tool: str
    arguments: Optional[Dict[str, Any]] = None


class HabitRequest(BaseModel):
    name: str
    cadence: str = "daily"


class FocusStartRequest(BaseModel):
    minutes: int = 25
    label: str = "focus"


class CalendarExportRequest(BaseModel):
    path: str = ""


class CalendarImportRequest(BaseModel):
    source: str = ""


class EmailSearchRequest(BaseModel):
    query: str
    account: Optional[str] = None


class DevBackupRequest(BaseModel):
    root: str = "."
    label: str = ""


class AgentRunRequest(BaseModel):
    role: str = "planner"
    task: str = ""
    context: str = ""


class AgentDelegateRequest(BaseModel):
    goal: str = ""
    steps: Optional[List[Dict[str, Any]]] = None


class EvolutionProposeRequest(BaseModel):
    goal: str = ""


class EvolutionApplyRequest(BaseModel):
    confirm: bool = False
    run_tests: bool = True


class FactoryJobRequest(BaseModel):
    goal: str = ""
    project: str = "."
    max_iterations: Optional[int] = None
    confirm: bool = False


class SoftwareBuildRequest(BaseModel):
    goal: str = ""
    confirm: bool = False


class DebugRequest(BaseModel):
    project: str = "."


class DebugRepairRequest(BaseModel):
    project: str = "."
    confirm: bool = False
    max_rounds: Optional[int] = None


class SkillSnapshotRequest(BaseModel):
    label: str = ""


class SkillRestoreRequest(BaseModel):
    skill: str = ""
    confirm: bool = False
    run_tests: bool = True


# ---------------------------------------------------------------------------
# websocket
# ---------------------------------------------------------------------------
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    ip = ws.client.host if ws.client else "unknown"
    local = security.is_loopback(ip) and cfg.TRUST_LOOPBACK
    session = None
    if not local:
        if not cfg.REMOTE_ACCESS_ENABLED:
            await ws.close(code=4403)
            return
        session = security.authenticate(ws.query_params.get("token"))
        if not session:
            security.audit("remote_ws_denied", "high", "denied", channel="ws",
                           detail={"ip": ip})
            await ws.close(code=4401)
            return
        if cfg.OWNER_REQUIRE_TRUSTED and not owner_gateway.is_trusted(session.get("device_name")):
            security.audit("remote_ws_untrusted", "high", "denied", channel="ws",
                           detail={"ip": ip, "device": session.get("device_name")})
            await ws.close(code=4403)
            return
    if owner_gateway.locked():
        await ws.close(code=4423)
        return
    await ws.accept()
    _clients.append(ws)
    await ws.send_json({"type": "connected", "version": cfg.VERSION,
                        "time": datetime.now().isoformat()})
    ws_device: Optional[str] = None
    try:
        while True:
            message = await ws.receive_json()
            kind = message.get("type")
            if kind == "command" and agent:
                text = message.get("text") or message.get("command") or ""
                if not text.strip():
                    continue
                decision = await asyncio.to_thread(
                    owner_gateway.authorize,
                    owner_gateway.command_action(text),
                    source="ws" if not local else "ui",
                    device=(session or {}).get("device_name"),
                    local=local,
                    params={"text": text},
                    confirm=bool(message.get("confirm")),
                    pin=str(message.get("pin", "")),
                    nonce=str(message.get("nonce", "")),
                    text=text,
                    ip=ip,
                    derived_action=True,
                )
                if decision["verdict"] != "allow":
                    await ws.send_json({"type": "gateway", "decision": decision})
                    continue
                asyncio.create_task(agent.handle_command(text, source="ui"))
            elif kind == "device.hello":
                name = str(message.get("name") or (session or {}).get("device_name") or "")
                try:
                    device = await asyncio.to_thread(
                        device_hub.register, name,
                        str(message.get("kind") or ""),
                        message.get("capabilities"),
                        str(message.get("platform") or ""),
                        str(message.get("version") or ""))
                except (PermissionError, ValueError) as exc:
                    await ws.send_json({"type": "hub.error", "error": str(exc)})
                    continue
                ws_device = device["name"]
                await ws.send_json({"type": "hub.ready", "device": device})
                for command in await asyncio.to_thread(device_hub.outbox, ws_device):
                    await ws.send_json({"type": "hub.command", "command": command})
            elif kind == "device.heartbeat":
                name = str(message.get("name") or ws_device
                           or (session or {}).get("device_name") or "")
                try:
                    device = await asyncio.to_thread(device_hub.heartbeat, name)
                except ValueError as exc:
                    await ws.send_json({"type": "hub.error", "error": str(exc)})
                    continue
                ws_device = device["name"]
                await ws.send_json({"type": "hub.heartbeat", "device": device})
            elif kind == "hub.ack":
                try:
                    command = await asyncio.to_thread(
                        device_hub.ack, str(message.get("command_id") or ""),
                        str(message.get("device") or ws_device or "") or None)
                except (PermissionError, ValueError) as exc:
                    await ws.send_json({"type": "hub.error", "error": str(exc)})
                    continue
                await ws.send_json({"type": "hub.ack", "command": command})
            elif kind == "hub.result":
                try:
                    command = await asyncio.to_thread(
                        device_hub.finish, str(message.get("command_id") or ""),
                        bool(message.get("ok", True)), message.get("result"),
                        str(message.get("error") or ""),
                        str(message.get("device") or ws_device or "") or None)
                except (PermissionError, ValueError) as exc:
                    await ws.send_json({"type": "hub.error", "error": str(exc)})
                    continue
                await ws.send_json({"type": "hub.result", "command": command})
            elif kind == "hub.cancel":
                try:
                    command = await asyncio.to_thread(
                        device_hub.cancel, str(message.get("command_id") or ""),
                        str(message.get("reason") or "cancelled by device"))
                except ValueError as exc:
                    await ws.send_json({"type": "hub.error", "error": str(exc)})
                    continue
                await ws.send_json({"type": "hub.cancel", "command": command})
            elif kind == "task.event":
                progress_value = message.get("progress")
                try:
                    task = await asyncio.to_thread(
                        task_engine.checkpoint, str(message.get("task_id") or ""),
                        str(message.get("message") or "checkpoint"),
                        int(progress_value) if progress_value is not None else None,
                        message.get("data"))
                except (ValueError, TypeError) as exc:
                    await ws.send_json({"type": "hub.error", "error": str(exc)})
                    continue
                await ws.send_json({"type": "hub.task", "task": task})
            elif kind == "ping":
                await ws.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.debug("websocket error: %s", exc)
    finally:
        if ws_device:
            try:
                await asyncio.to_thread(device_hub.offline, ws_device)
            except Exception:
                log.debug("could not mark %s offline", ws_device)
        if ws in _clients:
            _clients.remove(ws)


# ---------------------------------------------------------------------------
# chat / commands
# ---------------------------------------------------------------------------
@app.post("/api/command")
async def command(req: CommandRequest, request: Request):
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(400, "Empty command")
    device = getattr(request.state, "device", None) or {}
    voice = None
    if req.source == "voice" or req.voice_verified is not None or req.voice_score is not None:
        voice = {"verified": req.voice_verified, "score": req.voice_score,
                 "prompt": req.voice_prompt}
    decision = owner_gateway.authorize(
        owner_gateway.command_action(text),
        source=req.source or "ui",
        device=device.get("device_name"),
        local=not device,
        voice=voice,
        params={"text": text},
        confirm=req.confirm,
        pin=req.pin,
        nonce=req.nonce,
        text=text,
        ip=_client_ip(request),
        derived_action=True,
    )
    if decision["verdict"] == "denied":
        raise HTTPException(403, {"verdict": "denied", "reason": decision["reason"],
                                  "risk": decision["risk"], "device": decision["device"]})
    if decision["verdict"] != "allow":
        raise HTTPException(409, decision)
    score = 1.0 if not voice or voice.get("score") is None else float(voice["score"])
    verified = voice is None or (
        voice.get("verified") is not False and score >= cfg.VOICE_MATCH_THRESHOLD
    )
    reply = await agent.handle_command(text, source=req.source or "ui",
                                       verified=verified, score=score)
    return {"reply": reply, "response": reply, "gateway": decision}


@app.post("/chat")
async def chat_compat(req: CommandRequest, request: Request):
    return await command(req, request)


@app.get("/api/history")
async def history(limit: int = 30):
    return {"messages": db.recent_messages(limit)}


@app.post("/api/briefing")
async def briefing():
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    text = await agent.morning_briefing()
    return {"briefing": text}


# ---------------------------------------------------------------------------
# voice
# ---------------------------------------------------------------------------
@app.get("/api/voice")
async def voice_status():
    engine = agent.voice if agent else None
    return {
        "enrolled": bool(engine and engine.enrolled),
        "mode": engine.mode if engine else "none",
        "lock": cfg.VOICE_LOCK_ENABLED,
        "threshold": cfg.VOICE_MATCH_THRESHOLD,
        "running": bool(engine and engine.running),
        "microphones": list_microphones(),
        "profiles": engine.profiles() if engine else [],
        "stt_ready": bool(engine and engine.transcriber.ready),
        "barge_in": cfg.BARGE_IN_ENABLED,
    }


@app.get("/api/voice/diagnostics")
async def voice_diagnostics():
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    return await asyncio.to_thread(agent.voice.diagnostics)


@app.get("/api/voice/profiles")
async def voice_profiles():
    engine = agent.voice if agent else None
    return {"profiles": engine.profiles() if engine else []}


@app.delete("/api/voice/profiles/{name}")
async def voice_profile_delete(name: str):
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    return {"ok": agent.voice.remove_profile(name), "profiles": agent.voice.profiles()}


@app.post("/api/voice/enroll")
async def voice_enroll(req: VoiceEnrollRequest | None = None):
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    seconds = req.seconds if req else None
    name = (req.name if req else "owner") or "owner"
    ok, score, mode = await asyncio.to_thread(agent.voice.enroll, seconds, name)
    return {"ok": ok, "score": score, "mode": mode,
            "profiles": agent.voice.profiles()}


@app.post("/api/voice/enroll/samples")
async def voice_enroll_samples(req: VoiceSamplesRequest, request: Request):
    """Enroll from several separate recordings; refused if they disagree."""
    ip = _client_ip(request)
    if not (security.is_loopback(ip) and cfg.TRUST_LOOPBACK):
        raise HTTPException(403, "Enroll the owner voice on the JARVIS laptop.")
    if not 2 <= len(req.samples) <= 5:
        raise HTTPException(400, "Send between 2 and 5 WAV recordings.")
    blobs = []
    for encoded in req.samples:
        try:
            blobs.append(base64.b64decode(encoded, validate=True))
        except Exception:
            raise HTTPException(400, "Each sample must be base64-encoded WAV audio.")
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    try:
        ok, score, mode, detail = await asyncio.to_thread(
            agent.voice.enroll_samples, blobs, req.name)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    security.audit("voice_enrolled", "high", status="ok" if ok else "denied",
                   channel="local", detail={"samples": len(blobs), "score": score})
    return {"ok": ok, "score": score, "mode": mode, "detail": detail,
            "profiles": agent.voice.profiles()}


@app.post("/api/voice/test")
async def voice_test():
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    ok, score = await asyncio.to_thread(agent.voice.test_voice)
    return {"ok": ok, "score": score}


@app.post("/api/voice/verify")
async def voice_verify(req: VoiceVerifyRequest, request: Request):
    """Check a recorded WAV sample against the enrolled owner voiceprint.

    Paired phones record press-to-talk audio and send it here before posting
    the transcript to /api/command, so the server never trusts a client-side
    voice verdict. Verification is convenience-grade, not authentication.
    """
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    if not agent.voice.enrolled:
        raise HTTPException(409, "No voiceprint is enrolled on the laptop.")
    device = getattr(request.state, "device", None) or {}
    if not device and not (security.is_loopback(_client_ip(request)) and cfg.TRUST_LOOPBACK):
        raise HTTPException(403, "Pair this device before verifying voice.")
    try:
        raw = base64.b64decode(req.audio or "", validate=True)
        audio = voice.decode_wav_bytes(raw)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if audio.size < voice.SAMPLE_RATE // 2:
        raise HTTPException(400, "Record at least half a second of speech.")
    ok, score = await asyncio.to_thread(agent.voice.verify, audio)
    security.audit("voice_verified", "high", status="ok" if ok else "denied",
                   target=device.get("device_name") or req.device or "local",
                   channel="api", detail={"score": score,
                                          "seconds": round(audio.size / voice.SAMPLE_RATE, 2)})
    return {"ok": ok, "score": score, "threshold": cfg.VOICE_MATCH_THRESHOLD}


@app.delete("/api/voice")
async def voice_forget():
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    agent.voice.forget_voiceprint()
    return {"ok": True}


# ---------------------------------------------------------------------------
# system / status
# ---------------------------------------------------------------------------
@app.get("/api/status")
async def status():
    lock = owner_gateway.lock_state()
    return {
        "version": cfg.VERSION,
        "owner": {
            "locked": lock["locked"],
            "reason": lock["reason"],
            "trusted_devices": [item["label"] for item in owner_gateway.trusted()],
        },
        "time": datetime.now().isoformat(),
        "brain": brain.status(),
        "voice": {
            "enrolled": bool(agent and agent.voice.enrolled),
            "running": bool(agent and agent.voice.running),
        },
        "user": cfg.USER_TITLE,
        "mode": agent.mode if agent else cfg.DEFAULT_MODE,
        "modes": [
            {"id": key, "label": value["label"], "hint": value["hint"]}
            for key, value in cfg.MODES.items()
        ],
        "safety": security.status(),
        "security": await asyncio.to_thread(security.summary),
        "capabilities": capabilities.summary(),
        "health": await asyncio.to_thread(updater.system_health),
        "stats": db.command_stats(),
        "hub": await asyncio.to_thread(device_hub.status),
        "tasks": await asyncio.to_thread(task_engine.status),
    }


@app.get("/healthz")
@app.get("/api/health")
async def healthz():
    return {"ok": True, "version": cfg.VERSION, "time": datetime.now().isoformat()}


@app.get("/api/diagnostics")
async def diagnostics_view(logs: bool = False):
    from backend import diagnostics

    return await asyncio.to_thread(
        diagnostics.collect, include_logs=logs, include_network=False,
    )


@app.get("/readyz")
async def readyz():
    insight = await asyncio.to_thread(db.integrity_check)
    return JSONResponse(
        {"ok": insight["ok"] and agent is not None, "database": insight,
         "agent": agent is not None},
        status_code=200 if insight["ok"] else 503,
    )


@app.get("/api/capabilities")
async def capabilities_view(refresh: bool = False):
    return {"summary": capabilities.summary(),
            "items": capabilities.registry(refresh=refresh)}


@app.get("/api/security")
async def security_view():
    return await asyncio.to_thread(security.summary)


@app.get("/api/audit")
async def audit_view(limit: int = 50, risk: Optional[str] = None,
                     action: Optional[str] = None):
    return {"events": db.recent_audit(limit=limit, risk=risk, action=action),
            "summary": db.audit_summary()}


@app.get("/api/model-metrics")
async def model_metrics(hours: int = 24):
    return db.metrics_summary(hours=hours)


@app.get("/api/model/health")
async def model_health():
    return await asyncio.to_thread(brain.health)


@app.post("/api/model/benchmark")
async def model_benchmark():
    return await asyncio.to_thread(brain.benchmark)


@app.post("/api/model/reset")
async def model_reset(name: Optional[str] = None):
    brain.reset_circuit(name)
    return {"ok": True, "health": await asyncio.to_thread(brain.health)}


@app.post("/api/chat/stream")
async def chat_stream(req: StreamRequest):
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(400, "Empty message")
    history = list(agent.history)
    tokens = brain.stream_chat(text, history, max_tokens=max(32, req.max_tokens))

    async def events():
        yield "event: start\ndata: " + json.dumps({"text": text}) + "\n\n"
        try:
            async for token in iterate_in_threadpool(tokens):
                if token:
                    yield "data: " + json.dumps({"token": token}) + "\n\n"
        except Exception as exc:
            log.warning("stream endpoint failed: %s", exc)
            yield "event: error\ndata: " + json.dumps({"error": str(exc)[:200]}) + "\n\n"
            return
        yield "event: done\ndata: " + json.dumps({"ok": True}) + "\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/db/stats")
async def db_stats():
    return await asyncio.to_thread(db.database_stats)


@app.post("/api/db/integrity")
async def db_integrity():
    return await asyncio.to_thread(db.integrity_check)


@app.post("/api/backup")
async def create_backup():
    path = await asyncio.to_thread(db.backup)
    security.audit("database_backup", "medium", target=str(path), channel="ui")
    return {"ok": True, "path": str(path)}


@app.post("/api/pair/code")
async def pairing_code(request: Request, device_name: str = "Phone"):
    ip = _client_ip(request)
    if not (security.is_loopback(ip) and cfg.TRUST_LOOPBACK):
        raise HTTPException(403, "Generate pairing codes on the JARVIS computer.")
    try:
        data = security.create_pairing_code(device_name)
    except ValueError as exc:
        raise HTTPException(403, str(exc))
    return {"ok": True, **data}


@app.get("/api/pair/payload")
async def pairing_payload(request: Request, device_name: str = "Nothing Phone 2a Plus"):
    ip = _client_ip(request)
    if not (security.is_loopback(ip) and cfg.TRUST_LOOPBACK):
        raise HTTPException(403, "Generate pairing payloads on the JARVIS computer.")
    try:
        data = security.create_pairing_code(device_name)
    except ValueError as exc:
        raise HTTPException(403, str(exc))
    # The Host header carries the port the server is actually listening on
    # (start.py --port overrides cfg.PORT), so split it instead of appending a
    # second, possibly stale, port.
    target = urlsplit(f"//{request.headers.get('host') or f'{cfg.HOST}:{cfg.PORT}'}")
    host = target.hostname or cfg.HOST
    port = target.port or cfg.PORT
    if ":" in host:
        host = f"[{host}]"
    uri = (f"jarvis://pair?host={quote(host)}&port={port}"
           f"&code={data['code']}&name={quote(device_name)}")
    png = None
    try:
        import base64
        import io

        import qrcode  # optional dependency

        buffer = io.BytesIO()
        qrcode.make(uri).save(buffer)
        png = base64.b64encode(buffer.getvalue()).decode("ascii")
    except Exception:
        png = None
    return {"ok": True, **data, "uri": uri, "qr_png_base64": png}


@app.post("/api/pair")
async def pairing_claim(request: Request, payload: Dict[str, Any]):
    ip = _client_ip(request)
    ok, retry = security.rate_limit(f"pair:{ip}", 10)
    if not ok:
        raise HTTPException(429, f"Try again in {retry} seconds.")
    result = await asyncio.to_thread(
        security.pair_device,
        str(payload.get("code", "")),
        str(payload.get("name", "Phone"))[:60],
        ip,
        request.headers.get("user-agent"),
    )
    if not result:
        raise HTTPException(400, "That pairing code is wrong or expired.")
    return {"ok": True, **result}


@app.get("/api/devices")
async def devices_view():
    return {"devices": db.list_devices()}


@app.post("/api/devices/{device_id}/revoke")
async def device_revoke(device_id: int):
    security.revoke(device_id)
    return {"ok": True, "devices": db.list_devices()}


# ---------------------------------------------------------------------------
# owner authorization gateway (trusted devices, risk, lock)
# ---------------------------------------------------------------------------
@app.get("/api/owner/status")
async def owner_status():
    return {"ok": True, **owner_gateway.status()}


@app.get("/api/owner/attempts")
async def owner_attempts(limit: int = 30):
    return {"attempts": db.gateway_attempts(limit)}


@app.post("/api/owner/lock")
async def owner_lock(request: Request, reason: str = "manual"):
    ip = _client_ip(request)
    if not (security.is_loopback(ip) and cfg.TRUST_LOOPBACK):
        raise HTTPException(403, "Lock JARVIS from the laptop or the emergency hotkey.")
    return {"ok": True, **owner_gateway.lock(reason)}


@app.post("/api/owner/unlock")
async def owner_unlock(req: OwnerUnlockRequest, request: Request):
    ip = _client_ip(request)
    local = security.is_loopback(ip) and cfg.TRUST_LOOPBACK
    try:
        ok = await asyncio.to_thread(owner_gateway.unlock, req.pin, local, req.confirm)
    except PermissionError as exc:
        raise HTTPException(409, str(exc))
    if not ok:
        raise HTTPException(403, "The unlock code or PIN is wrong.")
    return {"ok": True, **owner_gateway.status(5)}


@app.get("/api/owner/devices")
async def owner_devices():
    return {"trusted_devices": owner_gateway.trusted(), "paired": db.list_devices()}


@app.post("/api/owner/devices")
async def owner_enroll(req: OwnerDeviceRequest, request: Request):
    ip = _client_ip(request)
    if not (security.is_loopback(ip) and cfg.TRUST_LOOPBACK):
        raise HTTPException(403, "Enroll devices on the JARVIS laptop.")
    try:
        item = await asyncio.to_thread(
            owner_gateway.enroll, req.name, req.kind, req.notes, req.confirm)
    except PermissionError as exc:
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "device": item,
            "trusted_devices": owner_gateway.trusted()}


@app.delete("/api/owner/devices/{name}")
async def owner_untrust(request: Request, name: str, confirm: bool = False):
    ip = _client_ip(request)
    if not (security.is_loopback(ip) and cfg.TRUST_LOOPBACK):
        raise HTTPException(403, "Manage trusted devices on the JARVIS laptop.")
    try:
        item = await asyncio.to_thread(owner_gateway.untrust, name, confirm)
    except PermissionError as exc:
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, **item, "trusted_devices": owner_gateway.trusted()}


@app.post("/api/owner/challenge")
async def owner_challenge(req: ChallengeRequest):
    try:
        return {"ok": True, **owner_gateway.issue_challenge(req.device, req.phrase)}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/owner/nonce")
async def owner_nonce(device: Optional[str] = None):
    return {"ok": True, **owner_gateway.issue_nonce(device)}


@app.post("/api/owner/strong-auth")
async def owner_strong_auth(req: StrongAuthRequest, request: Request):
    ip = _client_ip(request)
    if not (security.is_loopback(ip) and cfg.TRUST_LOOPBACK):
        raise HTTPException(403, "Codes are issued on the JARVIS laptop only.")
    return {"ok": True, **owner_gateway.start_strong_auth(req.action, req.params)}


@app.post("/api/owner/authorize")
async def owner_authorize(req: GatewayRequest, request: Request):
    session = getattr(request.state, "device", None) or {}
    device_name = req.device or session.get("device_name")
    if req.local is not None:
        local = req.local
    else:
        local = not session and not req.device
    voice = None
    if req.voice_verified is not None or req.voice_score is not None or req.voice_prompt:
        voice = {"verified": req.voice_verified, "score": req.voice_score,
                 "prompt": req.voice_prompt}
    decision = await asyncio.to_thread(
        owner_gateway.authorize,
        req.action or owner_gateway.command_action(req.text),
        source=req.source,
        device=device_name,
        local=local,
        voice=voice,
        params=req.params,
        confirm=req.confirm,
        pin=req.pin,
        nonce=req.nonce,
        text=req.text,
        ip=_client_ip(request),
        derived_action=not req.action,
    )
    return decision


# ---------------------------------------------------------------------------
# device hub and shared tasks
# ---------------------------------------------------------------------------
def _caller_device(request: Request) -> Optional[str]:
    session = getattr(request.state, "device", None) or {}
    return session.get("device_name")


def _local_request(request: Request) -> bool:
    return bool(getattr(request.state, "local", False))


@app.get("/api/hub/status")
async def hub_status_view():
    return {"hub": device_hub.status(), "tasks": task_engine.status()}


@app.get("/api/hub/devices")
async def hub_devices_view():
    return {"devices": device_hub.devices()}


@app.post("/api/hub/heartbeat")
async def hub_heartbeat(request: Request):
    name = _caller_device(request) or cfg.LOCAL_DEVICE_NAME
    try:
        return {"device": device_hub.heartbeat(name)}
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post("/api/hub/command")
async def hub_send_command(req: HubCommandRequest, request: Request):
    local = _local_request(request)
    caller = _caller_device(request)
    text = (req.text or "").strip()
    risk_action = text if text and req.action in ("command", "text") else req.action
    decision = await asyncio.to_thread(
        owner_gateway.authorize, risk_action,
        source="ui" if local else "mobile",
        device=caller, local=local,
        params={**req.params, **({"text": text} if text else {})},
        confirm=req.confirm, pin=req.pin, nonce=req.nonce,
        text=text, ip=_client_ip(request),
        derived_action=bool(text and req.action in ("command", "text")),
    )
    if decision["verdict"] == "denied":
        raise HTTPException(403, {"verdict": "denied", "reason": decision["reason"],
                                  "risk": decision["risk"], "device": decision["device"]})
    if decision["verdict"] != "allow":
        raise HTTPException(409, decision)
    try:
        command = device_hub.send(
            req.device, req.action, req.params, req.ttl, req.idempotency_key,
            requested_by=caller or ("laptop" if local else "owner"),
            risk=decision.get("risk") or "low")
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"command": command, "gateway": decision}


@app.post("/api/hub/notify")
async def hub_notify(req: HubNotifyRequest, request: Request):
    local = _local_request(request)
    caller = _caller_device(request)
    decision = await asyncio.to_thread(
        owner_gateway.authorize, "notify", source="ui" if local else "mobile",
        device=caller, local=local, params={"title": req.title, "text": req.text},
        ip=_client_ip(request), derived_action=False)
    if decision["verdict"] != "allow":
        raise HTTPException(409, decision)
    try:
        command = device_hub.notify(req.device, req.title, req.text)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"command": command, "gateway": decision}


@app.get("/api/hub/commands")
async def hub_commands_view(device: Optional[str] = None, state: Optional[str] = None,
                            limit: int = 50):
    return {"commands": device_hub.commands(device=device, state=state, limit=limit)}


def _own_command(command_id: str, request: Request) -> dict:
    command = device_hub.command(command_id)
    if command is None:
        raise HTTPException(404, "Unknown command.")
    caller = _caller_device(request)
    if not _local_request(request) and caller and caller != command["device"]:
        raise HTTPException(403, "This command belongs to another device.")
    return command


@app.post("/api/hub/commands/{command_id}/cancel")
async def hub_cancel_command(command_id: str, request: Request,
                             reason: str = "cancelled by owner"):
    _own_command(command_id, request)
    return {"command": device_hub.cancel(command_id, reason)}


@app.post("/api/hub/commands/{command_id}/ack")
async def hub_ack_command(command_id: str, request: Request):
    command = _own_command(command_id, request)
    return {"command": device_hub.ack(command_id, command["device"])}


@app.post("/api/hub/commands/{command_id}/result")
async def hub_result_command(command_id: str, req: HubResultRequest, request: Request):
    command = _own_command(command_id, request)
    result = device_hub.finish(command_id, req.ok, req.result, req.error,
                               device=command["device"])
    return {"command": result}


@app.get("/api/hub/tasks")
async def hub_tasks_view(status: Optional[str] = None, limit: int = 50):
    return {"tasks": task_engine.tasks(status=status, limit=limit),
            "summary": task_engine.status()}


@app.post("/api/hub/tasks")
async def hub_task_create(req: HubTaskRequest, request: Request):
    local = _local_request(request)
    caller = _caller_device(request)
    decision = await asyncio.to_thread(
        owner_gateway.authorize, "task", source="ui" if local else "mobile",
        device=caller, local=local, params={"title": req.title},
        confirm=req.confirm, pin=req.pin, nonce=req.nonce, text=req.title,
        ip=_client_ip(request), derived_action=True)
    if decision["verdict"] == "denied":
        raise HTTPException(403, {"verdict": "denied", "reason": decision["reason"]})
    if decision["verdict"] != "allow":
        raise HTTPException(409, decision)
    try:
        task = task_engine.create(req.title, origin=req.origin or caller or "",
                                  target=req.target, priority=req.priority,
                                  permissions=req.permissions, plan=req.plan)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    return {"task": task, "gateway": decision}


def _task_of(task_id: str, request: Request) -> dict:
    try:
        task = task_engine.task(task_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    caller = _caller_device(request)
    if not _local_request(request) and caller and caller not in (task["origin"],
                                                                 task["target"]):
        raise HTTPException(403, "This task belongs to another device.")
    return task


@app.get("/api/hub/tasks/{task_id}")
async def hub_task_view(task_id: str, request: Request):
    task = _task_of(task_id, request)
    return {"task": task, "events": task_engine.events(task_id)}


@app.post("/api/hub/tasks/{task_id}/status")
async def hub_task_status(task_id: str, req: HubTaskStatusRequest, request: Request):
    _task_of(task_id, request)
    try:
        task = task_engine.transition(task_id, req.state, req.message, req.result,
                                      req.error, req.progress)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"task": task}


@app.post("/api/hub/tasks/{task_id}/checkpoint")
async def hub_task_checkpoint(task_id: str, req: HubCheckpointRequest,
                              request: Request):
    _task_of(task_id, request)
    try:
        task = task_engine.checkpoint(task_id, req.label, req.progress, req.data)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"task": task}


@app.post("/api/hub/tasks/{task_id}/cancel")
async def hub_task_cancel(task_id: str, request: Request, reason: str = ""):
    _task_of(task_id, request)
    return {"task": task_engine.cancel(task_id, reason)}


@app.post("/api/hub/tasks/{task_id}/resume")
async def hub_task_resume(task_id: str, request: Request):
    _task_of(task_id, request)
    try:
        return {"task": task_engine.resume(task_id)}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/hub/tasks/{task_id}/retry")
async def hub_task_retry(task_id: str, request: Request):
    _task_of(task_id, request)
    try:
        return {"task": task_engine.retry(task_id)}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/hub/tasks/{task_id}/reassign")
async def hub_task_reassign(task_id: str, req: HubReassignRequest, request: Request):
    _task_of(task_id, request)
    try:
        return {"task": task_engine.reassign(task_id, req.target)}
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/hub/tasks/{task_id}/events")
async def hub_task_events(task_id: str, request: Request, limit: int = 100):
    _task_of(task_id, request)
    return {"events": task_engine.events(task_id, limit)}


@app.get("/system-stats")
async def system_stats():
    battery = psutil.sensors_battery()
    memory = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    network = psutil.net_io_counters()
    try:
        cpu = psutil.cpu_percent(interval=0.2)
    except Exception:
        cpu = 0.0
    return {
        "cpu": cpu,
        "ram": memory.percent,
        "battery": battery.percent if battery else None,
        "charging": battery.power_plugged if battery else None,
        "disk": disk.percent,
        "net_sent_mb": round(network.bytes_sent / (1024 * 1024), 2),
        "net_recv_mb": round(network.bytes_recv / (1024 * 1024), 2),
        "timestamp": datetime.now().isoformat(),
    }


@app.get("/api/vitals")
async def vitals():
    return await asyncio.to_thread(hardware.vitals)


# ---------------------------------------------------------------------------
# agenda / plans / modes / safety
# ---------------------------------------------------------------------------
@app.get("/api/agenda")
async def agenda(day: Optional[str] = None):
    return await asyncio.to_thread(tasks_skill.agenda_data, day)


@app.post("/api/tasks")
async def add_task(req: TaskRequest):
    message = await asyncio.to_thread(
        tasks_skill.add, req.title, req.when, req.priority
    )
    return {"message": message, "agenda": tasks_skill.agenda_data()}


@app.get("/api/plans")
async def plans(limit: int = 10):
    return {"plans": db.recent_plans(limit)}


@app.post("/api/plans/{plan_id}/cancel")
async def cancel_plan(plan_id: int):
    if not autonomy.request_cancel(plan_id):
        raise HTTPException(404, "Plan not found.")
    return {"ok": True, "plan_id": plan_id}


@app.post("/api/plans/{plan_id}/resume")
async def resume_plan(plan_id: int):
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    reply, outcome = await autonomy.resume(plan_id, agent._run_action, agent._emit)
    return {"message": reply, "outcome": outcome}


@app.post("/api/plans/dag")
async def run_dag(req: DagRequest):
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    prepared, error = autonomy.validate(req.steps)
    if not prepared:
        raise HTTPException(400, error)
    if autonomy.needs_authorization(prepared) and not req.confirm:
        raise HTTPException(409, "This plan needs explicit confirmation.")
    reply, outcome = await autonomy.execute(req.goal, prepared, agent._run_action, agent._emit)
    return {"message": reply, "outcome": outcome}


# ---------------------------------------------------------------------------
# agents / self-evolution / coding factory
# ---------------------------------------------------------------------------
@app.get("/api/agents")
async def agents_view():
    return {"enabled": cfg.AGENTS_ENABLED, "roles": agents.roles(),
            "tasks": agents.tasks(20)}


@app.post("/api/agents/run")
async def agents_run(req: AgentRunRequest):
    if not cfg.AGENTS_ENABLED:
        raise HTTPException(403, "Multi-agent delegation is disabled (AGENTS_ENABLED=false).")
    if not req.task.strip():
        raise HTTPException(400, "Give the agent a task.")
    result = await asyncio.to_thread(agents.run_role, req.role, req.task, req.context)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "The agent failed."))
    return result


@app.post("/api/agents/delegate")
async def agents_delegate(req: AgentDelegateRequest):
    if not cfg.AGENTS_ENABLED:
        raise HTTPException(403, "Multi-agent delegation is disabled (AGENTS_ENABLED=false).")
    result = await asyncio.to_thread(agents.delegate, req.goal, req.steps)
    if not result.get("task"):
        raise HTTPException(400, result.get("error", "Delegation failed."))
    security.audit("agent_delegate", "medium", channel="ui",
                   target=str(result["task"].get("id")),
                   detail={"goal": req.goal[:200]})
    return result


@app.get("/api/agents/tasks")
async def agents_tasks(limit: int = 20):
    return {"tasks": agents.tasks(limit)}


@app.get("/api/agents/tasks/{task_id}")
async def agents_task_view(task_id: int):
    item = agents.task(task_id)
    if item is None:
        raise HTTPException(404, "Task not found.")
    return item


@app.post("/api/agents/tasks/{task_id}/cancel")
async def agents_task_cancel(task_id: int):
    if not agents.request_cancel(task_id):
        raise HTTPException(404, "Task not found.")
    return {"ok": True, "task": agents.task(task_id)}


@app.get("/api/evolution/proposals")
async def evolution_proposals(limit: int = 20):
    return {"enabled": cfg.EVOLUTION_ENABLED, "proposals": evolution.proposals(limit)}


@app.post("/api/evolution/proposals")
async def evolution_propose(req: EvolutionProposeRequest):
    if not cfg.EVOLUTION_ENABLED:
        raise HTTPException(403, "Self-evolution is disabled (EVOLUTION_ENABLED=false).")
    try:
        item = await asyncio.to_thread(evolution.propose, req.goal)
    except (ValueError, PermissionError) as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "proposal": item}


@app.post("/api/evolution/proposals/{proposal_id}/apply")
async def evolution_apply(proposal_id: int, req: EvolutionApplyRequest):
    if not req.confirm:
        raise HTTPException(409, "Applying a self-evolution proposal needs confirm=true.")
    try:
        result = await asyncio.to_thread(
            evolution.apply, proposal_id, True, req.run_tests
        )
    except (ValueError, PermissionError) as exc:
        raise HTTPException(400, str(exc))
    return result


@app.post("/api/evolution/proposals/{proposal_id}/rollback")
async def evolution_rollback(proposal_id: int):
    try:
        result = await asyncio.to_thread(evolution.rollback, proposal_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return result


@app.post("/api/evolution/proposals/{proposal_id}/reject")
async def evolution_reject(proposal_id: int):
    try:
        result = evolution.reject(proposal_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return result


@app.get("/api/factory/jobs")
async def factory_jobs(limit: int = 20):
    return {"enabled": cfg.FACTORY_ENABLED, "jobs": coding_factory.jobs(limit)}


@app.post("/api/factory/jobs")
async def factory_start(req: FactoryJobRequest):
    if not cfg.FACTORY_ENABLED:
        raise HTTPException(403, "The coding factory is disabled (FACTORY_ENABLED=false).")
    if not req.confirm:
        raise HTTPException(409, "Starting a factory job needs confirm=true.")
    result = coding_factory.start(req.goal, req.project, req.max_iterations)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "Could not start the job."))
    return result


@app.get("/api/factory/jobs/{job_id}")
async def factory_job_view(job_id: int):
    item = coding_factory.job(job_id)
    if item is None:
        raise HTTPException(404, "Job not found.")
    return item


@app.post("/api/factory/jobs/{job_id}/cancel")
async def factory_job_cancel(job_id: int):
    if not coding_factory.request_cancel(job_id):
        raise HTTPException(409, "Job is missing or already finished.")
    return {"ok": True, "job": coding_factory.job(job_id)}


# ---------------------------------------------------------------------------
# software factory (full-stack project builder)
# ---------------------------------------------------------------------------
@app.get("/software", response_class=HTMLResponse)
async def software_page():
    if not cfg.SOFTWARE_ENABLED:
        raise HTTPException(403, "The software factory is disabled (SOFTWARE_ENABLED=false).")
    return HTMLResponse(software_factory.dashboard_html())


@app.get("/api/software/builds")
async def software_builds(limit: int = 20):
    return {"enabled": cfg.SOFTWARE_ENABLED, "builds": software_factory.builds(limit)}


@app.post("/api/software/builds")
async def software_start(req: SoftwareBuildRequest):
    if not cfg.SOFTWARE_ENABLED:
        raise HTTPException(403, "The software factory is disabled (SOFTWARE_ENABLED=false).")
    if not req.confirm:
        raise HTTPException(409, "Starting a build needs confirm=true.")
    result = software_factory.start(req.goal)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "Could not start the build."))
    return result


@app.get("/api/software/builds/{build_id}")
async def software_build_view(build_id: int):
    item = software_factory.build(build_id)
    if item is None:
        raise HTTPException(404, "Build not found.")
    return item


@app.post("/api/software/builds/{build_id}/cancel")
async def software_build_cancel(build_id: int):
    if not software_factory.request_cancel(build_id):
        raise HTTPException(409, "Build is missing or already finished.")
    return {"ok": True, "build": software_factory.build(build_id)}


@app.post("/api/software/builds/{build_id}/preview")
async def software_build_preview(build_id: int):
    result = await asyncio.to_thread(software_factory.preview, build_id)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "Preview failed."))
    return result


@app.post("/api/software/builds/{build_id}/preview/stop")
async def software_build_preview_stop(build_id: int):
    return await asyncio.to_thread(software_factory.stop_preview, build_id)


# ---------------------------------------------------------------------------
# debugging engine / skill versioning
# ---------------------------------------------------------------------------
@app.get("/api/debug/runs")
async def debug_runs(limit: int = 20):
    return {"enabled": cfg.DEBUG_ENABLED, "runs": debug_engine.runs(limit)}


@app.get("/api/debug/runs/{run_id}")
async def debug_run_view(run_id: int):
    item = debug_engine.run_record(run_id)
    if item is None:
        raise HTTPException(404, "Debug run not found.")
    return item


@app.post("/api/debug/diagnose")
async def debug_diagnose(req: DebugRequest):
    if not cfg.DEBUG_ENABLED:
        raise HTTPException(403, "The debugging engine is disabled (DEBUG_ENABLED=false).")
    try:
        return await asyncio.to_thread(debug_engine.diagnose, req.project)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/debug/repair")
async def debug_repair(req: DebugRepairRequest):
    if not cfg.DEBUG_ENABLED:
        raise HTTPException(403, "The debugging engine is disabled (DEBUG_ENABLED=false).")
    if not req.confirm:
        raise HTTPException(409, "Repairing a project needs confirm=true.")
    try:
        return await asyncio.to_thread(
            debug_engine.repair, req.project, True, req.max_rounds)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/skills/versions")
async def skill_versions_view(limit: int = 20):
    return {"enabled": cfg.SKILL_VERSIONING, "snapshots": skill_versions.snapshots(limit)}


@app.post("/api/skills/versions")
async def skill_versions_create(req: SkillSnapshotRequest):
    if not cfg.SKILL_VERSIONING:
        raise HTTPException(403, "Skill versioning is disabled (SKILL_VERSIONING=false).")
    try:
        return await asyncio.to_thread(skill_versions.snapshot, req.label)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/skills/versions/{snapshot_id}")
async def skill_versions_detail(snapshot_id: int):
    try:
        return await asyncio.to_thread(skill_versions.changes, snapshot_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@app.get("/api/skills/versions/{snapshot_id}/diff")
async def skill_versions_diff(snapshot_id: int, skill: str):
    try:
        return {"skill": skill,
                "diff": await asyncio.to_thread(
                    skill_versions.diff, snapshot_id, skill)}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/skills/versions/{snapshot_id}/restore")
async def skill_versions_restore(snapshot_id: int, req: SkillRestoreRequest):
    if not cfg.SKILL_VERSIONING:
        raise HTTPException(403, "Skill versioning is disabled (SKILL_VERSIONING=false).")
    if not req.confirm:
        raise HTTPException(409, "Restoring skill files needs confirm=true.")
    try:
        return await asyncio.to_thread(
            skill_versions.restore, snapshot_id, req.skill, True, req.run_tests)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


# ---------------------------------------------------------------------------
# memory / knowledge / jobs
# ---------------------------------------------------------------------------
@app.get("/api/memory")
async def memory_view(layer: Optional[str] = None, limit: int = 100):
    return {"stats": memory.stats(), "items": memory.list_memories(layer, limit)}


@app.post("/api/memory")
async def memory_add(req: MemoryRequest):
    result = await asyncio.to_thread(
        memory.remember, req.text, req.kind, req.layer, req.importance,
        "ui", None, req.pinned,
    )
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "Could not store that."))
    return result


@app.delete("/api/memory/{memory_id}")
async def memory_delete(memory_id: int):
    return memory.forget(memory_id)


@app.get("/api/memory/export")
async def memory_export():
    return {"items": memory.export_memories()}


@app.post("/api/memory/import")
async def memory_import(items: List[Dict[str, Any]]):
    return memory.import_memories(items)


@app.get("/api/knowledge")
async def knowledge_view():
    return {"stats": knowledge.stats(), "documents": db.list_knowledge()}


@app.post("/api/knowledge/ingest")
async def knowledge_ingest(req: KnowledgeIngestRequest):
    if req.text.strip():
        result = await asyncio.to_thread(knowledge.ingest_text, req.title, req.text)
    else:
        paths = req.paths or cfg.KNOWLEDGE_DIRS
        result = await asyncio.to_thread(knowledge.ingest, paths)
    security.audit("knowledge_ingest", "medium", channel="ui",
                   detail={"paths": req.paths or "default"})
    return result


@app.delete("/api/knowledge/{doc_id}")
async def knowledge_delete(doc_id: int):
    return knowledge.forget(doc_id)


@app.post("/api/knowledge/ask")
async def knowledge_ask(req: KnowledgeAskRequest):
    return await asyncio.to_thread(knowledge.ask, req.question, req.limit)


@app.get("/api/jobs")
async def jobs_view(limit: int = 50):
    return {"jobs": db.list_jobs(limit)}


@app.post("/api/jobs")
async def job_add(req: ScheduleJobRequest):
    result = scheduler.schedule(req.goal, req.when, req.repeat_seconds or None)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error"))
    security.audit("job_created", "medium", channel="ui",
                   detail={"id": result["id"], "goal": req.goal})
    return result


@app.post("/api/jobs/{job_id}/cancel")
async def job_cancel(job_id: int):
    if not db.cancel_job(job_id):
        raise HTTPException(404, "Job not found or already finished.")
    return {"ok": True, "job_id": job_id}


@app.get("/api/mode")
async def get_mode():
    mode = agent.mode if agent else cfg.DEFAULT_MODE
    entry = cfg.MODES[mode]
    return {"mode": mode, "label": entry["label"], "hint": entry["hint"],
            "modes": [{"id": key, **value} for key, value in cfg.MODES.items()]}


@app.post("/api/mode")
async def set_mode(req: ModeRequest):
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    message = await agent._control("set_mode", {"mode": req.mode})
    if "do not have" in message:
        raise HTTPException(400, message)
    return {"message": message, "mode": agent.mode}


@app.post("/api/privacy")
async def set_privacy(req: PrivacyRequest):
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    message = await agent._control("privacy_on" if req.on else "privacy_off", {})
    return {"message": message, "privacy": security.privacy_enabled()}


@app.post("/api/stop")
async def emergency_stop():
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    message = await agent._control("emergency_stop", {})
    return {"message": message, "safety": security.status()}


@app.post("/api/resume")
async def resume():
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    message = await agent._control("resume", {})
    return {"message": message, "safety": security.status()}


# ---------------------------------------------------------------------------
# vision / research / home
# ---------------------------------------------------------------------------
@app.get("/api/vision/screen")
async def vision_screen(question: str = ""):
    return {"message": await asyncio.to_thread(vision.analyze_screen, question)}


@app.get("/api/vision/text")
async def vision_text():
    return {"message": await asyncio.to_thread(vision.read_screen_text)}


@app.get("/api/vision/camera")
async def vision_camera(question: str = ""):
    return {"message": await asyncio.to_thread(vision.camera_look, question)}


@app.post("/api/research")
async def run_research(req: ResearchRequest):
    message = await asyncio.to_thread(research.deep_research, req.topic, req.depth)
    return {"message": message}


@app.get("/api/home")
async def home_status():
    return await asyncio.to_thread(home.summary_data)


# ---------------------------------------------------------------------------
# news
# ---------------------------------------------------------------------------
@app.get("/api/news")
async def get_news(category: str = "world", limit: int = 8):
    return {"items": news.headlines(category, limit)}


# ---------------------------------------------------------------------------
# money
# ---------------------------------------------------------------------------
@app.get("/api/money")
async def money():
    return db.money_summary()


@app.post("/api/money/expense")
async def money_expense(req: ExpenseRequest):
    from backend.skills import finance

    return {"message": finance.add_expense(req.amount, req.category, req.note)}


@app.post("/api/money/income")
async def money_income(req: IncomeRequest):
    from backend.skills import finance

    return {"message": finance.add_income(req.amount, req.note)}


@app.post("/api/money/budget")
async def money_budget(req: BudgetRequest):
    from backend.skills import finance

    return {"message": finance.set_budget(req.category, req.amount)}


# ---------------------------------------------------------------------------
# contacts
# ---------------------------------------------------------------------------
@app.get("/api/contacts")
async def contacts():
    return {"contacts": db.list_contacts()}


@app.post("/api/contacts")
async def save_contact(req: ContactRequest):
    if not req.name.strip():
        raise HTTPException(400, "Name is required")
    db.upsert_contact(req.name, req.platform, req.handle, req.phone, req.email, req.notes)
    return {"ok": True, "contact": db.find_contact(req.name, req.platform)}


# ---------------------------------------------------------------------------
# integrations
# ---------------------------------------------------------------------------
@app.get("/api/browser/status")
async def browser_status():
    return await asyncio.to_thread(browser.login_status)


@app.post("/api/browser/close")
async def browser_close():
    return {"message": browser.close_browser()}


@app.get("/api/phone/status")
async def phone_status():
    try:
        return await asyncio.to_thread(phone.status_cached)
    except Exception as exc:
        return {"open": False, "error": str(exc)}


@app.get("/api/email/accounts")
async def email_accounts():
    return email_skill.status()


@app.post("/api/email/test")
async def email_test(req: EmailTestRequest):
    return {"message": await asyncio.to_thread(email_skill.test_account, req.account)}


@app.post("/api/email/sync-contacts")
async def email_sync_contacts():
    return {"message": await asyncio.to_thread(email_skill.sync_contacts)}


@app.post("/api/phone/diagnose")
async def phone_diagnose():
    return {"message": await asyncio.to_thread(phone.diagnose)}


@app.get("/api/updates")
async def updates():
    return {"message": await asyncio.to_thread(updater.check_updates)}


# ---------------------------------------------------------------------------
# plugins / MCP
# ---------------------------------------------------------------------------
@app.get("/api/plugins")
async def plugin_registry(refresh: bool = False):
    if refresh:
        plugins.discover(refresh=True)
    return plugins.summary()


@app.get("/api/mcp/servers")
async def mcp_servers():
    return mcp_client.status()


@app.get("/api/mcp/tools")
async def mcp_tools(server: str = ""):
    return await asyncio.to_thread(mcp_client.list_tools, server or None)


@app.post("/api/mcp/call")
async def mcp_call(req: MCPCallRequest):
    try:
        result = await asyncio.to_thread(
            mcp_client.call_tool, req.server, req.tool, req.arguments or {}
        )
    except mcp_client.MCPError as exc:
        security.audit("mcp_call", "medium", "failed", target=f"{req.server}:{req.tool}",
                       channel="http")
        raise HTTPException(400, str(exc)) from exc
    security.audit("mcp_call", "medium", "ok", target=f"{req.server}:{req.tool}",
                   channel="http")
    return result


# ---------------------------------------------------------------------------
# workflows and productivity
# ---------------------------------------------------------------------------
@app.get("/api/workflows")
async def workflow_list():
    return {"workflows": db.list_workflows(), "recording": workflow.recording(),
            "message": workflow.describe()}


@app.delete("/api/workflows/{name}")
async def workflow_delete(name: str):
    return {"message": workflow.remove(name)}


@app.post("/api/workflows/{name}/run")
async def workflow_run(name: str):
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting")
    return {"message": await agent.handle_command(f"run workflow {name}", source="ui")}


@app.get("/api/habits")
async def habit_list():
    return db.habit_summary()


@app.post("/api/habits")
async def habit_add(req: HabitRequest):
    return {"message": productivity.add_habit(req.name, req.cadence)}


@app.post("/api/habits/log")
async def habit_log(req: HabitRequest):
    return {"message": productivity.log_habit(req.name)}


@app.get("/api/focus")
async def focus_status():
    return {"message": productivity.focus_text(), "summary": db.focus_summary(7)}


@app.post("/api/focus/start")
async def focus_start(req: FocusStartRequest):
    return {"message": productivity.start_focus(req.minutes, req.label)}


@app.post("/api/focus/stop")
async def focus_stop(completed: bool = True):
    return {"message": productivity.stop_focus(completed)}


@app.get("/api/reports/daily")
async def report_daily():
    return {"message": productivity.daily_report()}


@app.get("/api/reports/weekly")
async def report_weekly():
    return {"message": productivity.weekly_report()}


@app.post("/api/calendar/export")
async def calendar_export(req: CalendarExportRequest):
    message = await asyncio.to_thread(productivity.export_calendar, req.path)
    security.audit("export_calendar", "low", target=req.path or "default", channel="http")
    return {"message": message}


@app.post("/api/calendar/import")
async def calendar_import(req: CalendarImportRequest):
    message = await asyncio.to_thread(productivity.import_calendar, req.source)
    security.audit("import_calendar", "medium", target=req.source or "config",
                   channel="http")
    return {"message": message}


@app.post("/api/email/triage")
async def email_triage(limit: int = 10, account: str = ""):
    return {"message": await asyncio.to_thread(email_skill.triage, limit, account or None)}


@app.post("/api/email/search")
async def email_search(req: EmailSearchRequest):
    return {"message": await asyncio.to_thread(
        email_skill.search_emails, req.query, 8, req.account
    )}


# ---------------------------------------------------------------------------
# desktop vision and developer backups
# ---------------------------------------------------------------------------
@app.post("/api/vision/qr")
async def vision_qr(source: str = "screen"):
    return {"message": await asyncio.to_thread(vision_extra.scan_qr, source)}


@app.post("/api/vision/faces")
async def vision_faces(source: str = "camera"):
    return {"message": await asyncio.to_thread(vision_extra.detect_faces, source)}


@app.post("/api/vision/presence")
async def vision_presence(source: str = "camera"):
    return {"message": await asyncio.to_thread(vision_extra.presence_check, source)}


@app.post("/api/vision/face-model")
async def vision_face_model():
    return {"message": await asyncio.to_thread(vision_extra.download_face_model)}


@app.get("/api/dev/backups")
async def dev_backups():
    return {"message": devtools.list_backups()}


@app.post("/api/dev/backup")
async def dev_backup(req: DevBackupRequest):
    message = await asyncio.to_thread(devtools.backup_project, req.root, req.label)
    security.audit("backup_project", "low", target=req.root, channel="http")
    return {"message": message}


@app.get("/")
async def root():
    index = cfg.FRONTEND_BUILD / "index.html"
    if index.exists():
        return FileResponse(index)
    return HTMLResponse(_FALLBACK_HTML)


# ---------------------------------------------------------------------------
# static frontend
# ---------------------------------------------------------------------------
if cfg.FRONTEND_BUILD.exists():
    app.mount("/static", StaticFiles(directory=cfg.FRONTEND_BUILD / "static"), name="static")
    app.mount("/", StaticFiles(directory=cfg.FRONTEND_BUILD, html=True), name="app")


_FALLBACK_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>JARVIS</title>
<style>
 body{background:#05080d;color:#7df9ff;font-family:Consolas,monospace;display:grid;
 place-items:center;height:100vh;margin:0}
 .ring{width:220px;height:220px;border:2px solid #7df9ff;border-radius:50%;
 box-shadow:0 0 40px #00e5ff66 inset,0 0 30px #00e5ff44;animation:p 3s linear infinite}
 @keyframes p{to{transform:rotate(360deg)}}
 h1{letter-spacing:.4em;font-weight:300}
 p{color:#9ad}
</style></head>
<body><div style="text-align:center"><div class="ring"></div>
<h1>J.A.R.V.I.S.</h1><p>Backend online. Build the HUD with <code>npm run build</code>.</p></div></body></html>"""
