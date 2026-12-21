"""Small, policy-gated MCP client for PIXI.

MCP servers are opt-in.  Adding a server is validated by
:func:`policy.check_mcp_server` (plain local program or https URL; no shells or
inline code) and should be confirmed by the user.  Calls are validated by
:func:`policy.check_mcp_call`; tools that are not explicitly read-only, or have
matching risky names, require confirmation.

Supports stdio servers (newline-delimited JSON-RPC) and simple streamable HTTP
JSON-RPC endpoints.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import time
from typing import Any

from . import db, policy

SETTINGS_KEY = "mcp_servers"
MAX_OUTPUT = 60_000


def _load() -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(db.get_setting(SETTINGS_KEY, "{}") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save(data: dict[str, dict[str, Any]]) -> None:
    with db.connect() as conn:
        db.set_setting(conn, SETTINGS_KEY, json.dumps(data, ensure_ascii=False))


def list_servers() -> dict[str, Any]:
    servers = _load()
    out = []
    for name, s in sorted(servers.items()):
        out.append({
            "name": name, "command": s.get("command", ""), "args": list(s.get("args") or []),
            "url": s.get("url", ""), "enabled": bool(s.get("enabled", True)),
            "added_at": int(s.get("added_at") or 0),
        })
    return {"ok": True, "servers": out}


def add_server(name: str, *, command: str = "", args: list[str] | None = None,
               url: str = "", enabled: bool = True) -> dict[str, Any]:
    d = policy.check_mcp_server(name, command, args, url)
    if d.level == policy.DENY:
        return {"ok": False, "error": d.reason, "blocked": True}
    servers = _load()
    key = str(name).strip().lower()
    servers[key] = {
        "name": key, "command": str(command or "").strip(), "args": [str(a) for a in (args or [])][:64],
        "url": str(url or "").strip(), "enabled": bool(enabled), "added_at": int(time.time()),
    }
    _save(servers)
    return {"ok": True, "server": {k: servers[key][k] for k in ("name", "command", "args", "url", "enabled")},
            "needs_approval": d.level == policy.ASK, "reason": d.reason}


def remove_server(name: str) -> dict[str, Any]:
    key = str(name or "").strip().lower()
    servers = _load()
    if key not in servers:
        return {"ok": False, "error": "MCP server not found."}
    servers.pop(key, None)
    _save(servers)
    return {"ok": True, "removed": key}


def _next_id() -> int:
    return int(time.time() * 1000) % 2_000_000_000


def _trim(value: Any) -> Any:
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return {"content": str(value)[:MAX_OUTPUT]}
    if len(text) > MAX_OUTPUT:
        return {"truncated": True, "preview": text[:MAX_OUTPUT]}
    return value


async def _stdio_rpc(server: dict[str, Any], method: str, params: dict[str, Any] | None,
                     timeout: float = 25.0, notify: bool = False) -> Any:
    command = str(server.get("command") or "")
    exe = shutil.which(command) or command
    cmd = [exe, *[str(a) for a in server.get("args") or []]]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=getattr(__import__("subprocess"), "CREATE_NO_WINDOW", 0),
    )
    assert proc.stdin is not None and proc.stdout is not None
    rid = _next_id()

    async def send(obj: dict[str, Any]) -> None:
        proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        await proc.stdin.drain()

    async def read_response(want_id: int, wait: float) -> Any:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        while True:
            left = deadline - loop.time()
            if left <= 0:
                raise asyncio.TimeoutError("MCP server did not answer in time.")
            raw = await asyncio.wait_for(proc.stdout.readline(), timeout=left)
            if not raw:
                raise RuntimeError("MCP server closed its output.")
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if isinstance(msg, dict) and msg.get("id") == want_id:
                if "error" in msg:
                    err = msg.get("error") or {}
                    raise RuntimeError(str(err.get("message") or err)[:500])
                return msg.get("result")

    try:
        await send({"jsonrpc": "2.0", "id": rid, "method": "initialize", "params": {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "PIXI", "version": "5.2.1"},
        }})
        await read_response(rid, timeout)
        await send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        if notify:
            await send({"jsonrpc": "2.0", "method": method, "params": params or {}})
            return None
        rid2 = rid + 1
        await send({"jsonrpc": "2.0", "id": rid2, "method": method, "params": params or {}})
        return await read_response(rid2, timeout)
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


async def _http_rpc(server: dict[str, Any], method: str, params: dict[str, Any] | None,
                    timeout: float = 25.0, notify: bool = False) -> Any:
    import httpx

    payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if not notify:
        payload["id"] = _next_id()
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(str(server.get("url")), json=payload, headers={
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        })
        if r.status_code >= 400:
            raise RuntimeError(f"MCP HTTP {r.status_code}: {r.text[:300]}")
        if notify:
            return None
        try:
            data = r.json()
        except Exception:
            for line in r.text.splitlines():
                if line.startswith("data:"):
                    data = json.loads(line[5:].strip())
                    break
            else:
                raise RuntimeError("MCP server returned no JSON-RPC response.")
        if isinstance(data, dict) and "error" in data:
            raise RuntimeError(str((data.get("error") or {}).get("message") or data["error"])[:500])
        return data.get("result") if isinstance(data, dict) else data


async def _rpc(server: dict[str, Any], method: str, params: dict[str, Any] | None = None,
               timeout: float = 25.0, notify: bool = False) -> Any:
    if server.get("url"):
        return await _http_rpc(server, method, params, timeout, notify)
    return await _stdio_rpc(server, method, params, timeout, notify)


async def list_tools(name: str, timeout: float = 20.0) -> dict[str, Any]:
    server = _load().get(str(name or "").strip().lower())
    if not server:
        return {"ok": False, "error": "MCP server not found."}
    if not server.get("enabled", True):
        return {"ok": False, "error": "MCP server is disabled."}
    try:
        result = await _rpc(server, "tools/list", {}, timeout)
        tools = []
        for t in (result or {}).get("tools", []) or []:
            if not isinstance(t, dict):
                continue
            tools.append({
                "name": str(t.get("name") or ""), "description": str(t.get("description") or "")[:400],
                "inputSchema": t.get("inputSchema") or t.get("input_schema") or {},
                "annotations": t.get("annotations") or {},
            })
        return {"ok": True, "server": server["name"], "tools": tools}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:500]}


async def call_tool(name: str, tool: str, arguments: dict[str, Any] | None = None,
                    *, approved: bool = False, timeout: float = 30.0) -> dict[str, Any]:
    server = _load().get(str(name or "").strip().lower())
    if not server:
        return {"ok": False, "error": "MCP server not found."}
    if not server.get("enabled", True):
        return {"ok": False, "error": "MCP server is disabled."}
    annotations: dict[str, Any] = {}
    try:
        listed = await list_tools(name, timeout=min(timeout, 20.0))
        if listed.get("ok"):
            for t in listed.get("tools", []):
                if t.get("name") == tool:
                    annotations = t.get("annotations") or {}
                    break
            else:
                return {"ok": False, "error": f"Tool '{tool}' was not listed by {name}."}
    except Exception:
        pass
    d = policy.check_mcp_call(tool, annotations)
    if d.level == policy.DENY:
        return {"ok": False, "blocked": True, "error": d.reason}
    if d.level == policy.ASK and not approved:
        return {"ok": False, "needs_approval": True, "reason": d.reason,
                "tool": tool, "server": server["name"]}
    try:
        result = await _rpc(server, "tools/call", {"name": tool, "arguments": arguments or {}}, timeout)
        return {"ok": True, "server": server["name"], "tool": tool, "result": _trim(result)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:500]}
