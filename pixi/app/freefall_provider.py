"""Loopback OpenAI-compatible provider bridge for the upstream Freefall runtime.

The vendored Freefall repository (``pixi/freefall_runtime``) is kept exactly as
upstream and runs its own planner, screen capture, safety gate and Windows
input injection.  Its standard ``openai-compatible:<model>`` provider speaks
``/v1/chat/completions`` with SSE streaming, so PIXI exposes this tiny route on
its loopback server and forwards requests to GitHub Copilot's GPT-4.1 (vision
capable, already connected through opencode) with Groq Qwen3.8 as fallback.
No Freefall source file is modified for this.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, StreamingResponse

log = logging.getLogger("pixi.freefall_provider")

AUTH_JSON = Path.home() / ".local" / "share" / "opencode" / "auth.json"
COPILOT_CHAT_URL = "https://api.githubcopilot.com/chat/completions"
COPILOT_MODEL = "gpt-4.1"
COPILOT_HEADERS = {
    "Copilot-Integration-Id": "vscode-chat",
    "Editor-Version": "vscode/1.100.0",
}


def copilot_token() -> str:
    env = (os.environ.get("GITHUB_COPILOT_TOKEN") or os.environ.get("COPILOT_TOKEN") or "").strip()
    if env:
        return env
    try:
        auth = json.loads(AUTH_JSON.read_text(encoding="utf-8"))
        item = auth.get("github-copilot") or {}
        return str(item.get("access") or item.get("refresh") or "").strip()
    except Exception:
        return ""


def _groq_candidate(payload: dict[str, Any]) -> tuple[str, dict[str, str], dict[str, Any], str] | None:
    try:
        from . import grok

        key, _model, base = grok.credentials()
    except Exception:
        key, base = "", ""
    if not key or not base:
        return None
    model = (os.environ.get("PIXI_GROQ_VISION_MODELS") or "qwen/qwen3.8-27b").split(",")[0].strip()
    body = {**payload, "model": model}
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    return f"{base.rstrip('/')}/chat/completions", headers, body, f"groq:{model}"


def _candidates(payload: dict[str, Any]) -> list[tuple[str, dict[str, str], dict[str, Any], str]]:
    out: list[tuple[str, dict[str, str], dict[str, Any], str]] = []
    token = copilot_token()
    if token:
        requested = str(payload.get("model") or "").strip()
        model = requested if requested and requested != "pixi" else COPILOT_MODEL
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            **COPILOT_HEADERS,
        }
        out.append((COPILOT_CHAT_URL, headers, {**payload, "model": model}, f"copilot:{model}"))
    groq = _groq_candidate(payload)
    if groq:
        out.append(groq)
    return out


def available() -> bool:
    """True when at least one vision backend for upstream Freefall exists."""
    if copilot_token():
        return True
    return _groq_candidate({"messages": []}) is not None


async def chat_completions(request: Request) -> StreamingResponse | JSONResponse:
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"error": {"message": "invalid JSON body"}}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": {"message": "invalid request body"}}, status_code=400)

    errors: list[str] = []
    for endpoint, headers, body, label in _candidates(payload):
        client = httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0))
        try:
            req = client.build_request("POST", endpoint, headers=headers, json=body)
            resp = await client.send(req, stream=True)
            if resp.status_code >= 400:
                raw = await resp.aread()
                snippet = raw.decode("utf-8", errors="replace")[:220]
                errors.append(f"{label}: HTTP {resp.status_code} {snippet}")
                await resp.aclose()
                await client.aclose()
                log.warning("Freefall provider %s failed (%s), trying next", label, resp.status_code)
                continue

            async def _stream(resp: httpx.Response = resp, client: httpx.AsyncClient = client) -> AsyncIterator[bytes]:
                try:
                    async for chunk in resp.aiter_raw():
                        yield chunk
                finally:
                    try:
                        await resp.aclose()
                    finally:
                        await client.aclose()

            log.info("Freefall provider -> %s", label)
            return StreamingResponse(
                _stream(),
                status_code=resp.status_code,
                media_type=resp.headers.get("content-type") or "text/event-stream",
            )
        except Exception as exc:
            await client.aclose()
            errors.append(f"{label}: {str(exc)[:180]}")
            log.warning("Freefall provider %s request failed: %s", label, exc)

    detail = "; ".join(errors)[-700:] or "no vision provider is available"
    log.warning("Freefall provider failed across all backends: %s", detail)
    return JSONResponse({"error": {"message": detail}}, status_code=502)
