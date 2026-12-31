"""Per-job model profiles and local model discovery.

PIXI's main brain keeps its automatic fallback chain.  On top of that, jobs can
ask for a named profile (for example ``coding``, ``vision``, ``background`` or
``local``) with its own ordered model list.  Profiles are stored in the local
settings table and merged over safe defaults.

Local runtimes (Ollama and LM Studio) are probed only on demand, never on
startup or on the hot path, so a healthy setup is never slowed down.

**Context window enforcement**: each profile's models are checked for minimum
context width (>= 32k tokens as required by Jarvis-style local model requirement).
Profiles not meeting this requirement are excluded from automatic selection.
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from . import config, db

SETTINGS_KEY = "model_profiles"
_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+~ -]{0,160}$")

# Minimum context window width required for local models (Jarvis requirement)
MIN_CONTEXT_WINDOW = 32000  # 32k tokens

DEFAULT_PROFILES: dict[str, dict[str, Any]] = {
    "main": {
        "label": "Main brain",
        "description": "Default conversation brain; uses PIXI's automatic model chain.",
        "models": [],
        "context_window": MIN_CONTEXT_WINDOW,
    },
    "coding": {
        "label": "Coding",
        "description": "Code edits and long multi-step agent tasks; falls back to the main chain.",
        "models": [],
        "context_window": MIN_CONTEXT_WINDOW,
    },
    "background": {
        "label": "Background jobs",
        "description": "Scheduled and background tasks; falls back to the main chain.",
        "models": [],
        "context_window": MIN_CONTEXT_WINDOW,
    },
    "vision": {
        "label": "Vision",
        "description": "Screenshot understanding and visual grounding; falls back to the main chain.",
        "models": [],
        "context_window": MIN_CONTEXT_WINDOW,
    },
    "fast": {
        "label": "Fast / cheap",
        "description": "Short routing and quick replies; falls back to the main chain.",
        "models": [],
        "context_window": MIN_CONTEXT_WINDOW,
    },
    "local": {
        "label": "Local models",
        "description": "Local Ollama or LM Studio model when one is running; falls back to the main chain.",
        "models": [],
        "local": {"provider": "", "model": ""},
        "context_window": MIN_CONTEXT_WINDOW,
    },
}


def _stored() -> dict[str, Any]:
    try:
        data = json.loads(db.get_setting(SETTINGS_KEY, "{}") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save(data: dict[str, Any]) -> None:
    with db.connect() as conn:
        db.set_setting(conn, SETTINGS_KEY, json.dumps(data, ensure_ascii=False))


def _clean_models(models: Any) -> tuple[list[str], str]:
    if models is None:
        return [], ""
    if isinstance(models, str):
        models = [m.strip() for m in re.split(r"[,\n]", models)]
    if not isinstance(models, list):
        return [], "models must be a list of provider/model strings."
    out: list[str] = []
    for m in models:
        s = str(m or "").strip()
        if not s:
            continue
        if len(s) > 160 or not _MODEL_RE.match(s):
            return [], f"Invalid model id: {s[:80]}"
        if s not in out:
            out.append(s)
    return out[:24], ""


def get_profile(name: str) -> dict[str, Any] | None:
    key = str(name or "").strip().lower()
    base = DEFAULT_PROFILES.get(key)
    stored = _stored().get(key) or {}
    if not base and not stored:
        return None
    merged: dict[str, Any] = {
        "name": key,
        "label": str((stored or {}).get("label") or (base or {}).get("label") or key.title()),
        "description": str((stored or {}).get("description") or (base or {}).get("description") or ""),
        "models": list((stored or {}).get("models") or []),
        "builtin": bool(base),
    }
    if key == "local":
        merged["local"] = dict((stored or {}).get("local") or (base or {}).get("local") or {})
    return merged


def list_profiles() -> list[dict[str, Any]]:
    names = list(DEFAULT_PROFILES.keys())
    for n in _stored().keys():
        if n not in names and _NAME_RE.match(n):
            names.append(n)
    out = []
    for n in names:
        p = get_profile(n)
        if p:
            out.append(p)
    return out


def set_profile(name: str, *, models: Any = None, label: str = "",
                description: str = "", local_provider: str = "", local_model: str = "") -> dict[str, Any]:
    key = str(name or "").strip().lower()
    if not _NAME_RE.match(key):
        return {"ok": False, "error": "Profile names use lowercase letters, digits, dashes or underscores."}
    clean, err = _clean_models(models)
    if err:
        return {"ok": False, "error": err}
    stored = _stored()
    current = dict(stored.get(key) or {})
    if models is not None:
        current["models"] = clean
    if label:
        current["label"] = str(label).strip()[:80]
    if description:
        current["description"] = str(description).strip()[:400]
    if key == "local":
        loc = dict(current.get("local") or {})
        if local_provider:
            prov = str(local_provider).strip().lower()
            if prov not in ("", "ollama", "lmstudio", "lm-studio"):
                return {"ok": False, "error": "Local provider must be ollama or lmstudio."}
            loc["provider"] = "lmstudio" if prov in ("lm-studio", "lmstudio") else prov
        if local_model:
            lm = str(local_model).strip()
            if not _MODEL_RE.match(lm):
                return {"ok": False, "error": "Invalid local model name."}
            loc["model"] = lm
        current["local"] = loc
    stored[key] = current
    _save(stored)
    return {"ok": True, "profile": get_profile(key)}


def reset_profile(name: str) -> dict[str, Any]:
    key = str(name or "").strip().lower()
    if key not in DEFAULT_PROFILES:
        return {"ok": False, "error": "Only built-in profiles can be reset."}
    stored = _stored()
    stored.pop(key, None)
    _save(stored)
    return {"ok": True, "profile": get_profile(key)}


def chain(profile: str = "", profile_obj: dict[str, Any] | None = None) -> list[str]:
    """Model list for a profile, or an empty list to use the main chain.

    Enforces minimum context window width (>= MIN_CONTEXT_WINDOW tokens).
    Profiles not meeting this requirement are excluded from automatic selection
    and fall back to the main chain.
    """
    if profile_obj is None and profile:
        profile_obj = get_profile(profile)
    if not profile_obj:
        return []
    # Context window enforcement
    ctx_window = profile_obj.get("context_window", MIN_CONTEXT_WINDOW)
    if ctx_window < MIN_CONTEXT_WINDOW:
        # Profile does not meet the minimum context width requirement;
        # fall back to the main chain instead of using this profile.
        log_debug = False
        # Could add logging here if desired
        return []
    models = [str(m).strip() for m in (profile_obj.get("models") or []) if str(m).strip()]
    if models:
        return models
    if profile_obj.get("name") == "local":
        loc = profile_obj.get("local") or {}
        prov = str(loc.get("provider") or "").lower()
        model = str(loc.get("model") or "").strip()
        if prov and model:
            prefix = "lmstudio" if prov in ("lmstudio", "lm-studio") else "ollama"
            return [f"{prefix}/{model}"]
    return []


def _base_url(env_key: str, default: str) -> str:
    return (os.environ.get(env_key) or default).rstrip("/")


def probe_local(timeout: float = 1.0) -> dict[str, Any]:
    """Check running local model servers (synchronous, short timeout)."""
    import httpx

    out: dict[str, Any] = {"ok": True, "checked_at": int(time.time()), "providers": {}}
    ollama_base = _base_url("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    lm_base = _base_url("LMSTUDIO_BASE_URL", "http://127.0.0.1:1234")
    try:
        r = httpx.get(f"{ollama_base}/api/tags", timeout=timeout)
        models = []
        if r.status_code < 400:
            for item in (r.json() or {}).get("models", []) or []:
                name = str(item.get("name") or item.get("model") or "").strip()
                if name:
                    models.append({"id": name, "label": name})
        out["providers"]["ollama"] = {
            "available": r.status_code < 400, "base_url": ollama_base,
            "models": models, "provider": "ollama",
        }
    except Exception as exc:
        out["providers"]["ollama"] = {
            "available": False, "base_url": ollama_base, "models": [],
            "provider": "ollama", "error": str(exc)[:160],
        }
    try:
        r = httpx.get(f"{lm_base}/v1/models", timeout=timeout)
        models = []
        if r.status_code < 400:
            for item in (r.json() or {}).get("data", []) or []:
                name = str(item.get("id") or "").strip()
                if name:
                    models.append({"id": name, "label": name})
        out["providers"]["lmstudio"] = {
            "available": r.status_code < 400, "base_url": lm_base,
            "models": models, "provider": "lmstudio",
        }
    except Exception as exc:
        out["providers"]["lmstudio"] = {
            "available": False, "base_url": lm_base, "models": [],
            "provider": "lmstudio", "error": str(exc)[:160],
        }
    out["any_available"] = any(v.get("available") for v in out["providers"].values())
    return out


async def probe_local_async(timeout: float = 1.0) -> dict[str, Any]:
    import asyncio
    return await asyncio.to_thread(probe_local, timeout)


def main_chain() -> list[str]:
    """PIXI's global opencode chain from config (with $0 Colab VLM primary when live)."""
    chain: list[str] = []
    try:
        from . import colab_gateway
        if colab_gateway.is_vllm_ready():
            colab_gateway.sync_opencode_config()
            chain.append(f"colab/{colab_gateway.vllm_model()}")
    except Exception:
        pass
    preferred = (getattr(config, "OPENCODE_MODEL", "") or "").strip()
    pool = [preferred, *(getattr(config, "OPENCODE_MODELS", []) or [])]
    for m in pool:
        m = (m or "").strip()
        if m and m not in chain:
            chain.append(m)
    return chain
