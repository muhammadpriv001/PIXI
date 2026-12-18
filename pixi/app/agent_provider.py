"""Loopback OpenAI-compatible bridge for the Agent S3 PC-control runtime.

Agent S3 (``gui-agents``) runs in its own virtualenv and talks to an
OpenAI-compatible endpoint for both its planner and its visual grounding
model.  PIXI exposes this bridge on its loopback server so Agent S3 never needs
provider credentials of its own:

* planner and grounding requests are sent to GitHub Copilot's GPT-4.1 (vision
  capable, already connected through opencode),
* any HTTP / transport / malformed-response error automatically falls back to
  Groq's Qwen vision model,
* both streaming (used by simpler clients) and non-streaming (used by the
  official OpenAI Python SDK inside Agent S3) requests are supported.

Only loopback clients can reach this route (enforced in ``main.py``).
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

log = logging.getLogger("pixi.agent_provider")

AUTH_JSON = Path.home() / ".local" / "share" / "opencode" / "auth.json"
COPILOT_CHAT_URL = "https://api.githubcopilot.com/chat/completions"
COPILOT_MODEL = "gpt-4.1"
COPILOT_HEADERS = {
    "Copilot-Integration-Id": "vscode-chat",
    "Editor-Version": "vscode/1.100.0",
}

Candidate = tuple[str, dict[str, str], dict[str, Any], str]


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


def _groq_candidate(payload: dict[str, Any], forced_model: str = "") -> Candidate | None:
    try:
        from . import grok

        key, _model, base = grok.credentials()
    except Exception:
        key, base = "", ""
    if not key or not base:
        return None
    model = forced_model or (os.environ.get("PIXI_GROQ_VISION_MODELS") or "qwen/qwen3.8-27b").split(",")[0].strip()
    if not model:
        return None
    body = {**payload, "model": model}
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    return f"{base.rstrip('/')}/chat/completions", headers, body, f"groq:{model}"


def _copilot_model(payload: dict[str, Any]) -> str:
    """Resolve PIXI aliases to the concrete Copilot model.

    Agent S3 is configured with PIXI aliases (``pixi-planner`` /
    ``pixi-grounding``) so PIXI can change providers without touching the
    runtime configuration.  A concrete model name is passed through for
    diagnostics.
    """
    requested = str(payload.get("model") or "").strip()
    low = requested.lower()
    if not requested or low in {"pixi", "pixi-planner", "pixi-grounding", "pixi-gui", "agent-s3"}:
        return COPILOT_MODEL
    if low.startswith("copilot:"):
        return requested.split(":", 1)[1].strip() or COPILOT_MODEL
    return requested


def _candidates(payload: dict[str, Any]) -> list[Candidate]:
    out: list[Candidate] = []
    requested = str(payload.get("model") or "").strip()
    # ``groq/<model>`` explicitly requests Groq first (useful when testing the
    # fallback path or when a user wants a specific hosted grounding model).
    if requested.lower().startswith("groq/"):
        groq = _groq_candidate(payload, forced_model=requested.split("/", 1)[1].strip())
        return [groq] if groq else []

    token = copilot_token()
    if token:
        model = _copilot_model(payload)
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
    """True when at least one vision backend exists for Agent S3."""
    if copilot_token():
        return True
    return _groq_candidate({"messages": []}) is not None


def _error_text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")[:240]


async def _non_stream(candidates: list[Candidate]) -> JSONResponse:
    """Try each candidate until one returns a valid chat completion."""
    errors: list[str] = []
    timeout = httpx.Timeout(150.0, connect=15.0)
    for endpoint, headers, body, label in candidates:
        client = httpx.AsyncClient(timeout=timeout)
        try:
            resp = await client.post(endpoint, headers=headers, json=body)
            if resp.status_code >= 400:
                errors.append(f"{label}: HTTP {resp.status_code} {_error_text(resp.content)}")
                log.warning("Agent S3 provider %s failed (%s), trying next", label, resp.status_code)
                continue
            try:
                data = resp.json()
            except Exception as exc:
                errors.append(f"{label}: invalid JSON ({str(exc)[:120]})")
                log.warning("Agent S3 provider %s returned invalid JSON, trying next", label)
                continue
            choices = data.get("choices") if isinstance(data, dict) else None
            if not isinstance(choices, list) or not choices:
                detail = ""
                if isinstance(data, dict):
                    err = data.get("error")
                    detail = str(err)[:200] if err else str(data)[:200]
                errors.append(f"{label}: response had no choices ({detail})")
                log.warning("Agent S3 provider %s returned no choices, trying next", label)
                continue
            log.info("Agent S3 provider -> %s (non-stream)", label)
            return JSONResponse(content=data, status_code=200)
        except Exception as exc:
            errors.append(f"{label}: {str(exc)[:180]}")
            log.warning("Agent S3 provider %s request failed: %s", label, exc)
        finally:
            await client.aclose()

    detail = "; ".join(errors)[-800:] or "no vision provider is available"
    log.warning("Agent S3 provider failed across all backends: %s", detail)
    return JSONResponse({"error": {"message": detail}}, status_code=502)


async def _stream(candidates: list[Candidate]) -> StreamingResponse | JSONResponse:
    """Streaming pass-through with fallback before the first byte is sent."""
    errors: list[str] = []
    timeout = httpx.Timeout(150.0, connect=15.0)
    for endpoint, headers, body, label in candidates:
        client = httpx.AsyncClient(timeout=timeout)
        try:
            req = client.build_request("POST", endpoint, headers=headers, json=body)
            resp = await client.send(req, stream=True)
            if resp.status_code >= 400:
                raw = await resp.aread()
                errors.append(f"{label}: HTTP {resp.status_code} {_error_text(raw)}")
                await resp.aclose()
                await client.aclose()
                log.warning("Agent S3 provider %s failed (%s), trying next", label, resp.status_code)
                continue

            async def _relay(resp: httpx.Response = resp, client: httpx.AsyncClient = client) -> AsyncIterator[bytes]:
                try:
                    async for chunk in resp.aiter_raw():
                        yield chunk
                finally:
                    try:
                        await resp.aclose()
                    finally:
                        await client.aclose()

            log.info("Agent S3 provider -> %s (stream)", label)
            return StreamingResponse(
                _relay(),
                status_code=resp.status_code,
                media_type=resp.headers.get("content-type") or "text/event-stream",
            )
        except Exception as exc:
            await client.aclose()
            errors.append(f"{label}: {str(exc)[:180]}")
            log.warning("Agent S3 provider %s request failed: %s", label, exc)

    detail = "; ".join(errors)[-800:] or "no vision provider is available"
    log.warning("Agent S3 provider failed across all backends: %s", detail)
    return JSONResponse({"error": {"message": detail}}, status_code=502)


async def chat_completions(request: Request) -> StreamingResponse | JSONResponse:
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"error": {"message": "invalid JSON body"}}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": {"message": "invalid request body"}}, status_code=400)

    candidates = _candidates(payload)
    if not candidates:
        return JSONResponse({"error": {"message": "no vision provider is available"}}, status_code=502)
    if bool(payload.get("stream")):
        return await _stream(candidates)
    return await _non_stream(candidates)
