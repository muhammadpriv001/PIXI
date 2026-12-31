"""Zero-API-cost Google Colab Pro Unified Gateway manager for PIXI.

Manages the persistent local state file (``pixi/data/colab_state.json``,
gitignored), probes ``GET <health_url>`` (3 s timeout, cached briefly so
hot-path LLM requests add zero latency), keeps OpenCode's custom ``colab``
provider config synchronized so OpenCode CLI uses the $0 Colab VLM as primary,
and can trigger an automatic notebook wake-up (open ``notebook_url`` +
``Ctrl+F9``) when Colab has idled out.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from . import config

log = logging.getLogger("pixi.colab_gateway")

STATE_PATH = config.DATA / "colab_state.json"
_HEALTH_CACHE: dict[str, Any] = {
    "ts": 0.0,
    "ok": False,
    "vllm_ready": False,
    "personaplex_ready": False,
    "model": "",
    "gpu": "",
    "vram_gb": 0,
    "error": "",
}
_HEALTH_TTL_OK = 15.0
_HEALTH_TTL_ERR = 8.0


def _clean_url(url: str) -> str:
    return (url or "").strip().rstrip("/")


def _derive_urls(gateway_url: str) -> tuple[str, str, str]:
    gw = _clean_url(gateway_url)
    if not gw:
        return "", "", ""
    health_url = f"{gw}/health"
    ws_base = gw.replace("https://", "wss://").replace("http://", "ws://")
    ws_url = f"{ws_base}/ws/app"
    return gw, health_url, ws_url


def load_state() -> dict[str, Any]:
    """Load persisted Colab gateway state, seeded from .env if present."""
    state: dict[str, Any] = {
        "notebook_url": "",
        "gateway_url": "",
        "health_url": "",
        "ws_url": "",
        "vllm_model": "",
        "auto_restart": True,
        "last_healthy_at": 0,
    }
    try:
        if STATE_PATH.is_file():
            raw = json.loads(STATE_PATH.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(raw, dict):
                state.update(raw)
    except Exception:
        pass

    env_gw = _clean_url(os.environ.get("COLAB_GATEWAY_URL", "") or config.PERSONAPLEX_URL)
    env_nb = _clean_url(os.environ.get("COLAB_NOTEBOOK_URL", ""))
    env_model = (os.environ.get("COLAB_VLLM_MODEL", "") or "").strip()

    if not state.get("gateway_url") and env_gw:
        gw, health_url, ws_url = _derive_urls(env_gw)
        state["gateway_url"] = gw
        state["health_url"] = health_url
        state["ws_url"] = ws_url
    elif state.get("gateway_url"):
        gw, health_url, ws_url = _derive_urls(str(state["gateway_url"]))
        state["gateway_url"] = gw
        state["health_url"] = state.get("health_url") or health_url
        state["ws_url"] = state.get("ws_url") or ws_url

    if not state.get("notebook_url") and env_nb:
        state["notebook_url"] = env_nb
    if not state.get("vllm_model") and env_model:
        state["vllm_model"] = env_model
    return state


def save_state(
    *,
    notebook_url: str | None = None,
    gateway_url: str | None = None,
    vllm_model: str | None = None,
    auto_restart: bool | None = None,
    sync_env: bool = True,
) -> dict[str, Any]:
    """Persist Colab gateway URLs to ``pixi/data/colab_state.json`` and sync OpenCode."""
    state = load_state()
    if notebook_url is not None:
        state["notebook_url"] = _clean_url(notebook_url)
    if gateway_url is not None:
        gw, health_url, ws_url = _derive_urls(gateway_url)
        state["gateway_url"] = gw
        state["health_url"] = health_url
        state["ws_url"] = ws_url
        # Update live runtime config immediately (no restart required)
        os.environ["COLAB_GATEWAY_URL"] = gw
        if gw:
            os.environ["PERSONAPLEX_URL"] = gw
            config.PERSONAPLEX_URL = gw
    if vllm_model is not None:
        state["vllm_model"] = vllm_model.strip()
        if state["vllm_model"]:
            os.environ["COLAB_VLLM_MODEL"] = state["vllm_model"]
    if auto_restart is not None:
        state["auto_restart"] = bool(auto_restart)

    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except Exception as exc:
        log.warning("could not write colab_state.json: %s", exc)

    # Invalidate cached health so next call probes the new URL immediately
    _HEALTH_CACHE["ts"] = 0.0

    if sync_env:
        _sync_dotenv(state)
    sync_opencode_config(state)
    return state


def _sync_dotenv(state: dict[str, Any]) -> None:
    """Update COLAB_GATEWAY_URL / PERSONAPLEX_URL / COLAB_NOTEBOOK_URL in pixi/.env."""
    env_path = config.ROOT / ".env"
    if not env_path.is_file():
        return
    try:
        lines = env_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception:
        return
    updates = {}
    if state.get("gateway_url"):
        updates["COLAB_GATEWAY_URL"] = state["gateway_url"]
        updates["PERSONAPLEX_URL"] = state["gateway_url"]
    if state.get("notebook_url"):
        updates["COLAB_NOTEBOOK_URL"] = state["notebook_url"]
    if state.get("vllm_model"):
        updates["COLAB_VLLM_MODEL"] = state["vllm_model"]
    if not updates:
        return

    seen: set[str] = set()
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        matched_key = None
        for k in updates:
            if stripped.startswith(f"{k}=") or stripped.startswith(f"# {k}="):
                matched_key = k
                break
        if matched_key and matched_key not in seen:
            new_lines.append(f"{matched_key}={updates[matched_key]}")
            seen.add(matched_key)
        else:
            new_lines.append(line)
    for k, v in updates.items():
        if k not in seen:
            new_lines.append(f"{k}={v}")
    try:
        env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    except Exception as exc:
        log.debug("could not sync .env: %s", exc)


def gateway_url() -> str:
    return str(load_state().get("gateway_url") or "").strip().rstrip("/")


def vllm_base_url() -> str:
    gw = gateway_url()
    return f"{gw}/v1" if gw else ""


def vllm_model() -> str:
    if _HEALTH_CACHE.get("model"):
        return str(_HEALTH_CACHE["model"])
    return str(load_state().get("vllm_model") or "Qwen/Qwen2.5-VL-7B-Instruct").strip()


def probe_health_sync(force: bool = False, timeout: float = 3.0) -> dict[str, Any]:
    """Synchronous 3-second health probe against ``GET <health_url>``."""
    now = time.monotonic()
    ttl = _HEALTH_TTL_OK if _HEALTH_CACHE.get("ok") else _HEALTH_TTL_ERR
    if not force and _HEALTH_CACHE.get("ts") and (now - float(_HEALTH_CACHE["ts"])) < ttl:
        return dict(_HEALTH_CACHE)

    state = load_state()
    hurl = str(state.get("health_url") or "").strip()
    if not hurl:
        _HEALTH_CACHE.update(ts=now, ok=False, vllm_ready=False, personaplex_ready=False, error="not_configured")
        return dict(_HEALTH_CACHE)

    try:
        with httpx.Client(timeout=timeout, verify=False, follow_redirects=True) as client:
            r = client.get(hurl)
        if r.status_code == 200:
            data = r.json() if r.content else {}
            model = str(data.get("model") or state.get("vllm_model") or "").strip()
            vllm_ready = bool(data.get("vllm_ready"))
            pp_ready = bool(data.get("personaplex_ready"))
            _HEALTH_CACHE.update(
                ts=now,
                ok=True,
                vllm_ready=vllm_ready,
                personaplex_ready=pp_ready,
                model=model,
                gpu=str(data.get("gpu") or ""),
                vram_gb=int(data.get("vram_gb") or 0),
                error="",
            )
            if model and model != state.get("vllm_model"):
                save_state(vllm_model=model, sync_env=False)
            return dict(_HEALTH_CACHE)
        _HEALTH_CACHE.update(ts=now, ok=False, vllm_ready=False, personaplex_ready=False, error=f"http_{r.status_code}")
    except Exception as exc:
        _HEALTH_CACHE.update(ts=now, ok=False, vllm_ready=False, personaplex_ready=False, error=str(exc)[:180])
    return dict(_HEALTH_CACHE)


async def probe_health(force: bool = False, timeout: float = 3.0) -> dict[str, Any]:
    """Async 3-second health probe against ``GET <health_url>``."""
    now = time.monotonic()
    ttl = _HEALTH_TTL_OK if _HEALTH_CACHE.get("ok") else _HEALTH_TTL_ERR
    if not force and _HEALTH_CACHE.get("ts") and (now - float(_HEALTH_CACHE["ts"])) < ttl:
        return dict(_HEALTH_CACHE)

    state = load_state()
    hurl = str(state.get("health_url") or "").strip()
    if not hurl:
        _HEALTH_CACHE.update(ts=now, ok=False, vllm_ready=False, personaplex_ready=False, error="not_configured")
        return dict(_HEALTH_CACHE)

    try:
        async with httpx.AsyncClient(timeout=timeout, verify=False, follow_redirects=True) as client:
            r = await client.get(hurl)
        if r.status_code == 200:
            data = r.json() if r.content else {}
            model = str(data.get("model") or state.get("vllm_model") or "").strip()
            vllm_ready = bool(data.get("vllm_ready"))
            pp_ready = bool(data.get("personaplex_ready"))
            _HEALTH_CACHE.update(
                ts=now,
                ok=True,
                vllm_ready=vllm_ready,
                personaplex_ready=pp_ready,
                model=model,
                gpu=str(data.get("gpu") or ""),
                vram_gb=int(data.get("vram_gb") or 0),
                error="",
            )
            if model and model != state.get("vllm_model"):
                save_state(vllm_model=model, sync_env=False)
            return dict(_HEALTH_CACHE)
        _HEALTH_CACHE.update(ts=now, ok=False, vllm_ready=False, personaplex_ready=False, error=f"http_{r.status_code}")
    except Exception as exc:
        _HEALTH_CACHE.update(ts=now, ok=False, vllm_ready=False, personaplex_ready=False, error=str(exc)[:180])
    return dict(_HEALTH_CACHE)


def is_vllm_ready(force: bool = False) -> bool:
    if not gateway_url():
        return False
    h = probe_health_sync(force=force)
    return bool(h.get("ok") and h.get("vllm_ready"))


def sync_opencode_config(state: dict[str, Any] | None = None) -> list[str]:
    """Write/update ``opencode.json`` so OpenCode CLI natively routes ``colab/<model>``
    to the $0 self-hosted Colab vLLM endpoint (with vision enabled)."""
    st = state or load_state()
    gw = str(st.get("gateway_url") or "").strip().rstrip("/")
    model_id = str(st.get("vllm_model") or "Qwen/Qwen2.5-VL-7B-Instruct").strip()
    if not gw:
        return []

    provider_block = {
        "npm": "@ai-sdk/openai-compatible",
        "name": "Colab Self-Hosted VLM (Zero Cost)",
        "options": {
            "baseURL": f"{gw}/v1",
            "apiKey": "colab-local",
        },
        "models": {
            model_id: {
                "name": f"{model_id} (Colab GPU)",
                "attachment": True,
                "modalities": {"input": ["text", "image"], "output": ["text"]},
                "limit": {"context": 4096, "output": 2048},
            },
            "auto": {
                "name": "Colab Active VLM",
                "id": model_id,
                "attachment": True,
                "modalities": {"input": ["text", "image"], "output": ["text"]},
                "limit": {"context": 4096, "output": 2048},
            },
        },
    }

    written: list[str] = []
    targets = [
        config.ROOT / "opencode.json",
        Path.home() / ".config" / "opencode" / "opencode.json",
    ]
    for path in targets:
        try:
            existing: dict[str, Any] = {}
            if path.is_file():
                parsed = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(parsed, dict):
                    existing = parsed
            existing.setdefault("$schema", "https://opencode.ai/config.json")
            providers = existing.get("provider")
            if not isinstance(providers, dict):
                providers = {}
            providers["colab"] = provider_block
            existing["provider"] = providers
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(existing, indent=2), encoding="utf-8")
            written.append(str(path))
        except Exception as exc:
            log.debug("could not update OpenCode config %s: %s", path, exc)
    return written


def trigger_auto_restart() -> dict[str, Any]:
    """Launch ``scripts/colab_auto_restart.py`` to wake an idle Colab notebook."""
    state = load_state()
    nb = str(state.get("notebook_url") or "").strip()
    if not nb:
        return {"ok": False, "error": "No Colab notebook URL saved yet. Add your notebook URL in Settings -> Colab GPU Server."}
    script = config.ROOT / "scripts" / "colab_auto_restart.py"
    if not script.is_file():
        return {"ok": False, "error": f"Auto-restart helper missing: {script}"}
    try:
        subprocess.Popen(
            [sys.executable, str(script), "--force"],
            cwd=str(config.ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return {"ok": True, "notebook_url": nb, "message": "Opening Colab notebook and triggering Run All (Ctrl+F9)…"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}


async def status_summary(force: bool = False) -> dict[str, Any]:
    state = load_state()
    health = await probe_health(force=force)
    return {
        "configured": bool(state.get("gateway_url")),
        "notebook_url": state.get("notebook_url") or "",
        "gateway_url": state.get("gateway_url") or "",
        "health_url": state.get("health_url") or "",
        "ws_url": state.get("ws_url") or "",
        "vllm_model": health.get("model") or state.get("vllm_model") or "",
        "auto_restart": bool(state.get("auto_restart", True)),
        "healthy": bool(health.get("ok")),
        "vllm_ready": bool(health.get("vllm_ready")),
        "personaplex_ready": bool(health.get("personaplex_ready")),
        "gpu": health.get("gpu") or "",
        "vram_gb": int(health.get("vram_gb") or 0),
        "error": health.get("error") or "",
        "notebook_file": str(config.ROOT / "scripts" / "personaplex_colab.ipynb"),
    }
