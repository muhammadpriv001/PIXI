"""LLM client (Groq by default, OpenAI-compatible) plus a small offline fallback."""
from __future__ import annotations

import os
from typing import Any

import httpx

from .config import GROQ_BASE_URL, GROQ_MODEL
from . import db


class NoKey(RuntimeError):
    pass


def credentials() -> tuple[str, str, str]:
    keys = db.api_keys()
    key = (
        (keys.get("groq") or "").strip()
        or (keys.get("xai") or "").strip()
        or os.environ.get("GROQ_API_KEY", "").strip()
        or os.environ.get("XAI_API_KEY", "").strip()
    )
    model = (
        (keys.get("groq_model") or "").strip()
        or (keys.get("xai_model") or "").strip()
        or os.environ.get("GROQ_MODEL", "").strip()
        or os.environ.get("XAI_MODEL", "").strip()
        or GROQ_MODEL
    )
    base = (
        os.environ.get("GROQ_BASE_URL", "").strip()
        or os.environ.get("XAI_BASE_URL", "").strip()
        or GROQ_BASE_URL
    ).rstrip("/")
    return key, model, base


def has_key() -> bool:
    return bool(credentials()[0])


def key_source() -> str:
    """Where the active key comes from: 'settings', 'env', or ''."""
    keys = db.api_keys()
    if (keys.get("groq") or "").strip() or (keys.get("xai") or "").strip():
        return "settings"
    if os.environ.get("GROQ_API_KEY", "").strip() or os.environ.get("XAI_API_KEY", "").strip():
        return "env"
    return ""


async def complete(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    temperature: float = 0.7,
    max_tokens: int = 1200,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    key, model, base = credentials()
    if not key:
        raise NoKey("No API key configured.")

    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=120) as client:
        r = await client.post(f"{base}/chat/completions", headers=headers, json=payload)
        if r.status_code >= 400:
            raise RuntimeError(f"LLM API error {r.status_code}: {r.text[:500]}")
        data = r.json()

    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    calls = []
    for call in msg.get("tool_calls") or []:
        fn = call.get("function") or {}
        calls.append({
            "id": call.get("id") or db.uid(),
            "name": fn.get("name") or "",
            "arguments": fn.get("arguments") or "{}",
        })
    content = msg.get("content") or ""
    # Some models may place text in reasoning; prefer content, fallback to reasoning if empty.
    if not content and msg.get("reasoning"):
        content = msg.get("reasoning") or ""
    return {
        "content": content,
        "tool_calls": calls,
        "finish_reason": choice.get("finish_reason"),
        "model": data.get("model") or model,
        "usage": data.get("usage") or {},
    }


async def complete_text(system: str, user: str, temperature: float = 0.4,
                        max_tokens: int = 900, reasoning_effort: str | None = None) -> str:
    out = await complete(
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        temperature=temperature,
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
    )
    return out["content"].strip()


async def json_task(system: str, user: str, max_tokens: int = 1200) -> Any:
    import json

    text = await complete_text(system, user, temperature=0.2, max_tokens=max_tokens)
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```")[1]
        if text.lstrip().startswith("json"):
            text = text.lstrip()[4:]
    start = min([i for i in (text.find("["), text.find("{")) if i >= 0], default=-1)
    if start > 0:
        text = text[start:]
    return json.loads(text)
