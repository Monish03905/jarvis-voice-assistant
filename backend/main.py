"""FastAPI server: REST and WebSocket API for the JARVIS HUD."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Dict, List, Optional

import psutil
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import iterate_in_threadpool

import config as cfg
import backend.db as db
from backend import agents, autonomy, capabilities, coding_factory, debug_engine, evolution, mcp_client, memory, plugins, scheduler, skill_versions, software_factory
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
    log.info("JARVIS server ready on http://%s:%s", cfg.HOST, cfg.PORT)
    yield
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
    if not local and cfg.REMOTE_ACCESS_ENABLED:
        protected = path.startswith("/api/") and path not in _PUBLIC_PATHS
        if protected:
            session = security.authenticate(_request_token(request))
            if not session:
                security.audit("remote_denied", "high", "denied", target=path,
                               channel="http", request_id=request_id, detail={"ip": ip})
                return JSONResponse({"detail": "Pair this device first."}, status_code=401)
            request.state.device = session
    elif not local and not cfg.REMOTE_ACCESS_ENABLED:
        return JSONResponse({"detail": "Remote access is disabled."}, status_code=403)

    response = await call_next(request)
    response.headers[cfg.REQUEST_ID_HEADER] = request_id
    return response


# ---------------------------------------------------------------------------
# models
# ---------------------------------------------------------------------------
class CommandRequest(BaseModel):
    text: str = ""
    source: str = "ui"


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
    await ws.accept()
    _clients.append(ws)
    await ws.send_json({"type": "connected", "version": cfg.VERSION,
                        "time": datetime.now().isoformat()})
    try:
        while True:
            message = await ws.receive_json()
            kind = message.get("type")
            if kind == "command" and agent:
                text = message.get("text") or message.get("command") or ""
                asyncio.create_task(agent.handle_command(text, source="ui"))
            elif kind == "ping":
                await ws.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.debug("websocket error: %s", exc)
    finally:
        if ws in _clients:
            _clients.remove(ws)


# ---------------------------------------------------------------------------
# chat / commands
# ---------------------------------------------------------------------------
@app.post("/api/command")
async def command(req: CommandRequest):
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(400, "Empty command")
    reply = await agent.handle_command(text, source=req.source or "ui")
    return {"reply": reply, "response": reply}


@app.post("/chat")
async def chat_compat(req: CommandRequest):
    return await command(req)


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


@app.post("/api/voice/test")
async def voice_test():
    if agent is None:
        raise HTTPException(503, "JARVIS is still starting up")
    ok, score = await asyncio.to_thread(agent.voice.test_voice)
    return {"ok": ok, "score": score}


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
    return {
        "version": cfg.VERSION,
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
    data = security.create_pairing_code(device_name)
    return {"ok": True, **data}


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
