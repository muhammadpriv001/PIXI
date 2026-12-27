"""OpenAI-compatible proxy auth for the Decepticon stack.

The Decepticon langgraph container talks to a tiny ``litellm`` TCP bridge that
forwards to PIXI's ``/api/decepticon/v1`` endpoints.  Requests from containers
arrive over the Docker bridge (not loopback), so they must present the generated
runtime token (mounted as ``/run/secrets/decepticon_litellm_key``) as a Bearer
token.  Loopback callers keep working without a token for local debugging.

The actual model routing is delegated to :mod:`app.noca_provider`, so Decepticon
reuses PIXI's shared provider chain and there is no second credential store.
"""
from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from .. import noca_provider
from . import runtime

LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost", "testclient")


def _is_loopback(host: str) -> bool:
    return (host or "").strip() in LOOPBACK_HOSTS


def _presented_tokens(request: Request) -> list[str]:
    tokens: list[str] = []
    auth = str(request.headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        tokens.append(auth[7:].strip())
    elif auth:
        tokens.append(auth)
    for header in ("x-pixi-token", "x-api-key"):
        val = str(request.headers.get(header) or "").strip()
        if val:
            tokens.append(val)
    return [t for t in tokens if t]


def authorize(host: str, presented: list[str], expected: str) -> bool:
    """Pure auth check used by the endpoint and by tests."""
    if _is_loopback(host):
        return True
    exp = str(expected or "").strip()
    if not exp:
        return False
    for tok in presented:
        val = tok[len("bearer "):].strip() if tok.lower().startswith("bearer ") else tok
        if val and val == exp:
            return True
    return False


def is_authorized(request: Request) -> bool:
    host = request.client.host if request.client else ""
    if _is_loopback(host):
        return True
    try:
        expected = runtime.ensure_token()
    except Exception:
        expected = ""
    return authorize(host, _presented_tokens(request), expected)


async def chat_completions(request: Request) -> Any:
    if not is_authorized(request):
        return JSONResponse({"error": {"message": "Unauthorized Decepticon proxy request."}}, status_code=401)
    return await noca_provider.chat_completions(request)


def models(request: Request) -> Any:
    if not is_authorized(request):
        return JSONResponse({"error": {"message": "Unauthorized Decepticon proxy request."}}, status_code=401)
    return noca_provider.list_models()
