"""Thin async HTTP client for the Decepticon LangGraph Platform API.

Mirrors the contract used by Decepticon's own MCP bridge (threads.create,
runs.create, runs.list, threads.get_state, runs.cancel) without requiring
``langgraph_sdk`` to be installed in PIXI's venv.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx

from . import findings as findings_mod
from . import paths, runtime

DEFAULT_URL = "http://127.0.0.1:2024"


class LangGraphError(RuntimeError):
    def __init__(self, message: str, status_code: int = 0) -> None:
        super().__init__(message)
        self.status_code = status_code


class LangGraphClient:
    def __init__(self, base_url: str = DEFAULT_URL, *, timeout: float = 30.0,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.base_url = (base_url or DEFAULT_URL).rstrip("/")
        self.timeout = float(timeout)
        self._transport = transport

    def _client(self, timeout: float | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, timeout=timeout or self.timeout,
                                 transport=self._transport)

    async def _request(self, method: str, path: str, *, json_body: Any = None,
                       timeout: float | None = None) -> Any:
        try:
            async with self._client(timeout) as client:
                r = await client.request(method, path, json=json_body)
        except Exception as exc:
            raise LangGraphError(f"Decepticon server unreachable at {self.base_url}: {exc}") from exc
        if r.status_code >= 400:
            detail = (r.text or "")[:500]
            raise LangGraphError(f"Decepticon server HTTP {r.status_code}: {detail}", r.status_code)
        if not (r.content or b"").strip():
            return None
        try:
            return r.json()
        except Exception:
            return r.text

    async def health(self) -> bool:
        try:
            await self._request("GET", "/ok", timeout=5)
            return True
        except LangGraphError:
            return False

    async def search_assistants(self, limit: int = 100) -> list[dict[str, Any]]:
        data = await self._request("POST", "/assistants/search", json_body={"limit": limit, "offset": 0})
        return data if isinstance(data, list) else []

    async def resolve_assistant(self, wanted: str = "decepticon") -> str:
        try:
            items = await self.search_assistants()
        except LangGraphError:
            items = []
        for it in items:
            if not isinstance(it, dict):
                continue
            if str(it.get("assistant_id") or "") == wanted or str(it.get("graph_id") or "") == wanted:
                return str(it.get("assistant_id") or wanted)
        for it in items:
            if isinstance(it, dict) and str(it.get("graph_id") or "") in ("decepticon", "decepticon-v1"):
                return str(it.get("assistant_id") or wanted)
        return wanted

    async def create_thread(self, metadata: dict[str, Any] | None = None) -> str:
        data = await self._request("POST", "/threads", json_body={"metadata": dict(metadata or {})})
        tid = str((data or {}).get("thread_id") or "")
        if not tid:
            raise LangGraphError("Decepticon server did not return a thread_id")
        return tid

    async def create_run(self, *, thread_id: str, assistant_id: str, run_input: dict[str, Any],
                         config: dict[str, Any] | None = None,
                         multitask_strategy: str = "") -> dict[str, Any]:
        body: dict[str, Any] = {"assistant_id": assistant_id, "input": run_input}
        if config:
            body["config"] = config
        if multitask_strategy:
            body["multitask_strategy"] = multitask_strategy
        data = await self._request("POST", f"/threads/{thread_id}/runs", json_body=body, timeout=60.0)
        if not isinstance(data, dict) or not data.get("run_id"):
            raise LangGraphError("Decepticon server did not return a run_id")
        return data

    async def latest_run(self, thread_id: str) -> dict[str, Any] | None:
        data = await self._request("GET", f"/threads/{thread_id}/runs?limit=1")
        if isinstance(data, list) and data:
            return data[0] if isinstance(data[0], dict) else None
        return None

    async def get_state(self, thread_id: str) -> dict[str, Any]:
        data = await self._request("GET", f"/threads/{thread_id}/state")
        return data if isinstance(data, dict) else {}

    async def cancel_run(self, thread_id: str, run_id: str) -> Any:
        return await self._request("POST", f"/threads/{thread_id}/runs/{run_id}/cancel")

    async def list_threads(self, limit: int = 20) -> list[dict[str, Any]]:
        data = await self._request("POST", "/threads/search", json_body={"limit": limit, "offset": 0})
        return data if isinstance(data, list) else []


def _message_text(msg: Any) -> str:
    if isinstance(msg, str):
        return msg
    if isinstance(msg, dict):
        content = msg.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, str):
                    parts.append(part)
                elif isinstance(part, dict) and part.get("text"):
                    parts.append(str(part["text"]))
            return " ".join(parts)
        if isinstance(content, dict) and content.get("text"):
            return str(content["text"])
        return str(msg.get("text") or "")
    if isinstance(msg, list) and msg:
        # LangChain serialized message: ["human", "content"] or ["ai", {...}]
        return _message_text(msg[-1])
    return ""


def transcript_from_state(state: dict[str, Any], limit: int = 30) -> list[str]:
    """Extract a readable transcript tail from a LangGraph thread state."""
    values = state.get("values") if isinstance(state, dict) else {}
    if not isinstance(values, dict):
        return []
    lines: list[str] = []
    for msg in values.get("messages") or []:
        text = _message_text(msg).strip()
        if not text:
            continue
        role = ""
        if isinstance(msg, dict):
            role = str(msg.get("role") or msg.get("type") or "")
        elif isinstance(msg, list) and msg:
            role = str(msg[0])
        role = {"human": "operator", "user": "operator", "ai": "decepticon", "assistant": "decepticon"}.get(role, role)
        prefix = f"{role}: " if role else ""
        lines.append((prefix + text).replace("\n", " ")[:600])
    # Some Decepticon states also expose a structured narrative log.
    for key in ("transcript", "narrative", "events"):
        extra = values.get(key)
        if isinstance(extra, list):
            for item in extra[-10:]:
                s = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False, default=str)
                if s.strip():
                    lines.append(s.replace("\n", " ")[:600])
    return lines[-limit:]


def state_progress_hint(state: dict[str, Any]) -> str:
    """Pull a short human progress line out of LangGraph thread state, if present."""
    values = state.get("values") if isinstance(state, dict) else {}
    if not isinstance(values, dict):
        return ""
    for key in ("current_phase", "phase", "current_stage", "stage", "active_agent", "next_step", "status"):
        val = values.get(key)
        if isinstance(val, str) and val.strip():
            return f"{key.replace('_', ' ')}: {val.strip()[:160]}"
    opplan = values.get("opplan") or values.get("plan")
    if isinstance(opplan, dict):
        for key in ("phase", "objective", "current_objective", "summary"):
            val = opplan.get(key)
            if isinstance(val, str) and val.strip():
                return f"{key.replace('_', ' ')}: {val.strip()[:160]}"
    return ""


class DecepticonService:
    """High-level operations against a running stack + host workspace."""

    def __init__(self, client: LangGraphClient | None = None) -> None:
        self.client = client or LangGraphClient()

    async def stack_ready(self) -> bool:
        return await self.client.health()

    async def start(self, record: dict[str, Any]) -> dict[str, Any]:
        """Provision RoE in-container, create thread + dispatch run."""
        eid = str(record["id"])
        ws_host = Path(record.get("host_workspace") or (paths.workspace_root() / eid))
        ws_host.mkdir(parents=True, exist_ok=True)
        prov = runtime.provision_roe(eid, list(record.get("targets") or []), list(record.get("out_of_scope") or []))
        if not prov.get("ok"):
            return {"ok": False, "error": prov.get("error") or "RoE provisioning failed"}
        workspace_path = str(prov.get("workspace_path") or "")
        if not workspace_path.startswith("/workspace"):
            return {"ok": False, "error": f"unexpected workspace_path from runtime: {workspace_path!r}"}
        assistant = await self.client.resolve_assistant(str(record.get("assistant") or "decepticon"))
        scope_payload = {
            "targets": list(record.get("targets") or []),
            "scope_mode": "full",
            "diff_files": [],
            "scan_mode": record.get("scan_mode") or "standard",
            "instruction": str(record.get("instruction") or ""),
        }
        run_input = {
            "messages": [{
                "role": "user",
                "content": "Run an authorized security engagement. Scope and rules of engagement are attached as JSON:\n\n"
                           + json.dumps(scope_payload, indent=2)
                           + f"\n\nWorkspace and engagement identity are fixed: engagement_name={eid!r}, "
                             f"workspace_path={workspace_path!r}. Pass this exact engagement_name to "
                             "commit_opplan and other plan tools; never rename the engagement.",
            }],
            "engagement_name": eid,
            "workspace_path": workspace_path,
            "scan_scope": scope_payload,
        }
        config = {"configurable": {
            "engagement_name": eid,
            "workspace_path": workspace_path,
            "scan_mode": record.get("scan_mode") or "standard",
        }}
        try:
            thread_id = await self.client.create_thread(metadata={
                "engagement_name": eid,
                "workspace_path": workspace_path,
                "assistantId": assistant,
                "source": "pixi",
            })
            run = await self.client.create_run(thread_id=thread_id, assistant_id=assistant,
                                               run_input=run_input, config=config)
        except LangGraphError as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "thread_id": thread_id,
            "run_id": str(run.get("run_id") or ""),
            "status": str(run.get("status") or "pending"),
            "workspace_path": workspace_path,
            "assistant": assistant,
        }

    async def send_message(self, thread_id: str, message: str) -> dict[str, Any]:
        try:
            latest = await self.client.latest_run(thread_id)
            assistant = str((latest or {}).get("assistant_id") or "decepticon")
            run = await self.client.create_run(
                thread_id=thread_id, assistant_id=assistant,
                run_input={"messages": [{"role": "user", "content": message}]},
                multitask_strategy="enqueue",
            )
            return {"ok": True, "run_id": str(run.get("run_id") or ""), "status": str(run.get("status") or "")}
        except LangGraphError as exc:
            return {"ok": False, "error": str(exc)}

    async def cancel(self, record: dict[str, Any]) -> dict[str, Any]:
        thread_id = str(record.get("thread_id") or "")
        if not thread_id:
            return {"ok": False, "error": "engagement has no thread yet"}
        try:
            latest = await self.client.latest_run(thread_id)
            run_id = str(record.get("run_id") or (latest or {}).get("run_id") or "")
            active = str((latest or {}).get("status") or "") in ("pending", "running")
            if run_id and active:
                await self.client.cancel_run(thread_id, run_id)
            return {"ok": True, "cancelled_run_id": run_id if active else ""}
        except LangGraphError as exc:
            return {"ok": False, "error": str(exc)}

    async def poll(self, record: dict[str, Any]) -> dict[str, Any]:
        """Read latest run/state and local findings for progress reporting."""
        thread_id = str(record.get("thread_id") or "")
        eid = str(record.get("id") or "")
        host_ws = Path(record.get("host_workspace") or (paths.workspace_root() / eid))
        try:
            await asyncio.to_thread(runtime.sync_sandbox_workspace, eid, host_ws)
        except Exception:
            pass
        result = findings_mod.collect_findings(host_ws)
        out: dict[str, Any] = {
            "ok": True,
            "run_status": "unknown",
            "run_id": str(record.get("run_id") or ""),
            "hint": "",
            "transcript_tail": [],
            "findings": result,
        }
        if not thread_id:
            out["run_status"] = "none"
            return out
        try:
            latest = await self.client.latest_run(thread_id)
            if latest:
                out["run_status"] = str(latest.get("status") or "unknown")
                out["run_id"] = str(latest.get("run_id") or out["run_id"])
            try:
                state = await self.client.get_state(thread_id)
            except LangGraphError:
                state = {}
            out["hint"] = state_progress_hint(state)
            out["transcript_tail"] = transcript_from_state(state)
        except LangGraphError as exc:
            out["ok"] = False
            out["error"] = str(exc)
        return out
