"""Minimal MCP client for servers configured in ``MCP_SERVERS``.

``MCP_SERVERS`` is a JSON object::

    {"files": {"url": "http://127.0.0.1:7331/mcp"},
     "notes": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-notes"]}}

HTTP servers use the Streamable HTTP transport; command servers use stdio with
newline-delimited JSON-RPC. Nothing here runs a shell: commands are spawned
directly from the owner's configuration.
"""

from __future__ import annotations

import json
import logging
import queue
import re
import subprocess
import threading
from typing import Any, Optional
from urllib.parse import urlparse

import requests

import config as cfg
from backend.skills import security

log = logging.getLogger(__name__)

_PROTOCOL = "2025-06-18"
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,40}")
_CLIENTS = "jarvis-mcp-client"


class MCPError(RuntimeError):
    pass


def _raw() -> str:
    return getattr(cfg, "MCP_SERVERS", "") or ""


def servers() -> dict[str, dict]:
    raw = _raw().strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        log.warning("MCP_SERVERS is not valid JSON: %s", exc)
        return {}
    items = data.items() if isinstance(data, dict) else []
    result: dict[str, dict] = {}
    for name, conf in items:
        if not isinstance(conf, dict) or not _NAME.fullmatch(str(name)):
            continue
        if conf.get("url"):
            url = str(conf["url"])
            if urlparse(url).scheme not in {"http", "https"}:
                continue
            result[str(name)] = {"kind": "http", "url": url,
                                 "headers": conf.get("headers") or {}}
        elif conf.get("command"):
            args = conf.get("args") or []
            if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                continue
            result[str(name)] = {
                "kind": "stdio",
                "command": str(conf["command"]),
                "args": [str(a) for a in args],
                "cwd": str(conf.get("cwd") or cfg.ROOT),
            }
    return result


def _initialize_params() -> dict:
    return {
        "protocolVersion": _PROTOCOL,
        "capabilities": {},
        "clientInfo": {"name": _CLIENTS, "version": getattr(cfg, "VERSION", "1.0")},
    }


def _http_exchange(url: str, payload: dict, session: Optional[str],
                   headers: Optional[dict], timeout: int) -> tuple[dict, Optional[str]]:
    request_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": _PROTOCOL,
    }
    request_headers.update({str(k): str(v) for k, v in (headers or {}).items()})
    if session:
        request_headers["Mcp-Session-Id"] = session
    response = requests.post(url, json=payload, headers=request_headers, timeout=timeout)
    if response.status_code >= 400:
        raise MCPError(f"HTTP {response.status_code}: {response.text[:200]}")
    new_session = response.headers.get("Mcp-Session-Id") or session
    content_type = response.headers.get("content-type", "")
    if "text/event-stream" in content_type:
        messages = []
        for line in response.text.splitlines():
            if not line.startswith("data:"):
                continue
            try:
                messages.append(json.loads(line[5:].strip()))
            except json.JSONDecodeError:
                continue
        if not messages:
            raise MCPError("empty event stream")
        wanted = payload.get("id")
        for message in messages:
            if message.get("id") == wanted:
                return message, new_session
        return messages[-1], new_session
    return response.json(), new_session


def _check(message: dict, method: str) -> dict:
    if "error" in message:
        detail = message["error"]
        text = detail.get("message") if isinstance(detail, dict) else str(detail)
        raise MCPError(f"{method}: {text}")
    result = message.get("result")
    return result if isinstance(result, dict) else {}


class _StdioSession:
    def __init__(self, conf: dict, timeout: int):
        self.timeout = timeout
        self.lines: queue.Queue[str] = queue.Queue()
        self.proc = subprocess.Popen(
            [conf["command"], *conf["args"]],
            cwd=conf.get("cwd") or None,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        threading.Thread(target=self._pump, daemon=True).start()
        self._next = 0

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            if line.strip():
                self.lines.put(line)
        self.lines.put("")

    def send(self, method: str, params: dict, *, notify: bool = False) -> dict:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params:
            payload["params"] = params
        if not notify:
            self._next += 1
            payload["id"] = self._next
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()
        if notify:
            return {}
        while True:
            try:
                line = self.lines.get(timeout=self.timeout)
            except queue.Empty:
                raise MCPError(f"{method} timed out after {self.timeout}s") from None
            if not line:
                raise MCPError(f"{method}: server closed the stream")
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if message.get("id") == payload["id"]:
                return _check(message, method)

    def close(self) -> None:
        try:
            self.proc.terminate()
            self.proc.wait(timeout=3)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass


def _with_server(name: str, action) -> Any:
    conf = servers().get(name)
    if conf is None:
        raise MCPError(f"unknown MCP server '{name}'")
    timeout = getattr(cfg, "MCP_TIMEOUT", 30)
    if conf["kind"] == "stdio":
        session = _StdioSession(conf, timeout)
        try:
            session.send("initialize", _initialize_params())
            session.send("notifications/initialized", {}, notify=True)
            return action(session.send)
        finally:
            session.close()

    state: dict[str, Optional[str]] = {"session": None}

    def rpc(method: str, params: dict, *, notify: bool = False) -> dict:
        if notify:
            payload = {"jsonrpc": "2.0", "method": method}
        else:
            payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        message, session_id = _http_exchange(
            conf["url"], payload, state["session"], conf.get("headers"), timeout
        )
        state["session"] = session_id
        return {} if notify else _check(message, method)

    rpc("initialize", _initialize_params())
    rpc("notifications/initialized", {}, notify=True)
    return action(rpc)


def _tool_list(rpc) -> list[dict]:
    tools: list[dict] = []
    cursor = ""
    for _ in range(10):
        params = {"cursor": cursor} if cursor else {}
        result = rpc("tools/list", params)
        for tool in result.get("tools", []) or []:
            if not isinstance(tool, dict) or not tool.get("name"):
                continue
            tools.append({
                "name": str(tool["name"]),
                "description": str(tool.get("description") or "")[:240],
                "input": tool.get("inputSchema") or {},
            })
        cursor = str(result.get("nextCursor") or "")
        if not cursor:
            break
    return tools


def list_tools(server: Optional[str] = None) -> dict:
    configured = servers()
    if server and server not in configured:
        return {"error": f"unknown MCP server '{server}'", "servers": []}
    names = [server] if server else list(configured)
    data = []
    for name in names:
        try:
            tools = _with_server(name, _tool_list)
            data.append({"server": name, "tools": tools})
        except Exception as exc:
            data.append({"server": name, "tools": [], "error": security.redact(str(exc))[:300]})
    return {"servers": data}


def _content_text(result: dict) -> str:
    parts = []
    for item in result.get("content", []) or []:
        if isinstance(item, dict) and item.get("type") == "text":
            parts.append(str(item.get("text") or ""))
    if parts:
        return "\n".join(parts)
    return json.dumps(result, ensure_ascii=False, default=str)


def call_tool(server: str, tool: str, arguments: Optional[dict] = None) -> dict:
    if not _NAME.fullmatch((tool or "").strip()):
        raise MCPError("invalid tool name")
    payload = {"name": tool.strip(), "arguments": arguments or {}}

    def invoke(rpc) -> dict:
        return rpc("tools/call", payload)

    try:
        result = _with_server(server, invoke)
        text = security.redact(_content_text(result))[:6000]
        return {"ok": not result.get("isError"), "server": server,
                "tool": tool, "text": text}
    except MCPError:
        raise
    except Exception as exc:
        raise MCPError(security.redact(str(exc))[:300]) from exc


def status() -> dict:
    configured = servers()
    raw = _raw().strip()
    errors = []
    if raw and not configured:
        errors.append("MCP_SERVERS is set but has no valid entries.")
    items = []
    for name, conf in configured.items():
        items.append({
            "name": name,
            "kind": conf["kind"],
            "target": conf.get("url") or conf.get("command"),
        })
    return {"enabled": bool(configured), "servers": items, "errors": errors,
            "timeout": getattr(cfg, "MCP_TIMEOUT", 30)}
