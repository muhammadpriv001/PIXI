"""PIXI FastAPI server.

Serves the single-pane UI, the JSON API and a WebSocket for live events.
Voice identity is the gate: until the owner's voice (or enrolled face) is
verified, the OS tools and the conversation stay sealed.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import asyncio
import json
import logging
import mimetypes
import os
import platform
import random
import re
import shutil
import socket
import subprocess
import time
from datetime import datetime

log = logging.getLogger("pixi.main")
from pathlib import Path
from typing import Any, Dict

import httpx
from fastapi import FastAPI, File, Form, Header, UploadFile, Request, Response, WebSocket
from fastapi.exceptions import HTTPException
from fastapi.responses import FileResponse, JSONResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import db, voice, face, memory, agent, tools, events, grok, config, characters, mood, google, agent_s, freefall, noca, noca_provider, automation, agent_provider, whatsapp_ws_server, whatsapp_bridge, whatsapp, media, spotify, startup_brief, ar, stt, orchestrator, monitor, verification, vision, visual_intelligence
from .decepticon import brain as dc_brain, client as dc_client, engagements as dc_engagements, findings as dc_findings, proxy as dc_proxy, runtime as dc_runtime, store as dc_store
from . import audio as audio_mod
from . import speech

# Path to the static directory (relative to this file)
STATIC = Path(__file__).resolve().parent.parent / "static"

# Ensure ES modules and WebAssembly are served with browser-accepted MIME types
# on Windows (where the registry may map .mjs to text/plain).
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("application/wasm", ".wasm")

app = FastAPI(title="PIXI", version="9.0.0")


# --------------------------------------------------------------------------- #
# cache-control middleware â€” forces browsers to revalidate every asset on each load
# --------------------------------------------------------------------------- #
@app.middleware("http")
async def no_cache_middleware(request: Request, call_next) -> Response:
    response: Response = await call_next(request)
    # Disallow caching for everything; this ensures UI CSS/JS/HTML are always fresh
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


# --------------------------------------------------------------------------- #
# unlock tokens
# --------------------------------------------------------------------------- #
TOKENS: dict[str, dict[str, Any]] = {}
TOKEN_TTL = 12 * 3600  # unlock sessions last 12 hours


def issue_token(subject: str, stage: str = "full") -> str:
    tok = db.uid()
    TOKENS[tok] = {"subject": subject, "stage": stage, "exp": time.time() + TOKEN_TTL}
    return tok


def pin_digest(pin: str) -> str:
    return "pixi::" + hashlib.sha256(pin.encode("utf-8")).hexdigest()


def pin_ok(pin: str) -> bool:
    stored = db.get_setting("pin_hash", "")
    if not stored:
        return False
    legacy = "aura::" + hashlib.sha256(pin.encode("utf-8")).hexdigest()
    return hmac.compare_digest(stored, pin_digest(pin)) or hmac.compare_digest(stored, legacy)


def token_info(tok: str | None) -> dict[str, Any] | None:
    if not tok:
        return None
    item = TOKENS.get(tok)
    if not item:
        return None
    if item["exp"] < time.time():
        TOKENS.pop(tok, None)
        return None
    return item


def app_lock_enabled() -> bool:
    """Optional privacy lock. Off by default: the app opens straight away.

    Speaker identification is *not* an app lock â€” it filters who can command
    PIXI by voice. Typed commands work without any verification. Turning this
    on adds a launch/manual lock that accepts voice or PIN.
    """
    return db.get_setting("app_lock", "0") == "1"


def gated(tok: str | None) -> None:
    """Raise 401 only when the optional app lock is enabled and not unlocked."""
    if not app_lock_enabled():
        return
    item = token_info(tok)
    if not item or item["stage"] != "full":
        raise HTTPException(401, "Locked. Unlock with your voice or PIN.")

def _monitor_summary(text: str, limit: int = 220) -> str:
    t = str(text or "").strip()
    t = re.sub(r"^(CRITICAL|OK)\s*:\s*", "", t, flags=re.IGNORECASE)
    lines = [ln.strip(" -*\t") for ln in re.split(r"[\r\n]+", t) if ln.strip()]
    summary = lines[0] if lines else t
    summary = re.sub(r"\s+", " ", summary).strip()
    if len(summary) > limit:
        summary = summary[: limit - 1].rstrip() + "â€¦"
    return summary or "Critical issue detected."


def _monitor_signature(persona_id: str, text: str) -> str:
    base = _monitor_summary(text, limit=300).lower()
    base = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", base)
    base = re.sub(r"\b\d{1,2}:\d{2}(:\d{2})?\b", " ", base)
    base = re.sub(r"\b\d+(?:\.\d+)?\s*(gb|mb|tb|kb|%|ms|s|m|h|days?)\b", " ", base)
    base = re.sub(r"\b\d+(?:\.\d+)?\b", " ", base)
    base = re.sub(r"[^a-z]+", " ", base)
    base = re.sub(r"\s+", " ", base).strip()
    raw = f"{(persona_id or '').strip().lower()}|{base}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _monitor_ignored_signatures() -> dict[str, int]:
    try:
        raw = db.get_setting("monitor_ignored_signatures", "{}") or "{}"
        data = json.loads(raw)
        if isinstance(data, dict):
            out = {}
            for k, v in data.items():
                if isinstance(k, str) and k:
                    out[k] = int(v) if isinstance(v, (int, float)) else db.now()
            return out
    except Exception:
        pass
    return {}


def _monitor_is_ignored(signature: str) -> bool:
    if not signature:
        return False
    return signature in _monitor_ignored_signatures()


def _monitor_ignore(signature: str) -> None:
    if not signature:
        return
    data = _monitor_ignored_signatures()
    data[signature] = db.now()
    if len(data) > 500:
        for k in sorted(data, key=lambda x: data.get(x, 0))[: len(data) - 500]:
            data.pop(k, None)
    with db.connect() as conn:
        db.set_setting(conn, "monitor_ignored_signatures", json.dumps(data, ensure_ascii=False))


async def _run_due_monitors() -> None:
    DQ3 = chr(34)*3
    "Run periodic monitor personas. Alerts manager only on critical findings."
    now = db.now()
    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "select * from personas where monitor_enabled=1 and coalesce(monitor_prompt,'')!=''"
        ).fetchall()]
    for p in rows:
        interval = max(1, min(24*60, int(p.get("monitor_interval_min") or 30)))
        last = int(p.get("monitor_last_run") or 0)
        if last and (now - last) < interval * 60:
            continue
        pid = str(p.get("id") or "")
        prompt = str(p.get("monitor_prompt") or "").strip()
        if not pid or not prompt:
            continue
        with db.connect() as conn:
            conn.execute("update personas set monitor_last_run=? where id=?", (now, pid))
        monitor_prompt = (
            "SYSTEM MONITOR CHECK (background). Perform this monitoring check now: "
            + prompt
            + "\n\nRules: be concise. If there is a CRITICAL issue that needs the manager's attention, start your reply with 'CRITICAL:' and explain briefly. "
            + "If everything is normal, start with 'OK:' and give a one-line status. Do not ask questions."
        )
        try:
            main_persona = agent.persona(pid)
            result = await agent._character_reply(main_persona, monitor_prompt, manager_chat=False)
            reply = str((result or {}).get("reply") or "").strip()
        except Exception as e:
            log.warning("monitor %s failed: %s", pid, e)
            continue
        if not reply:
            continue
        is_critical = reply.upper().startswith("CRITICAL:") or ("CRITICAL" in reply.upper() and not reply.upper().startswith("OK:"))
        if is_critical:
            summary = _monitor_summary(reply)
            signature = _monitor_signature(pid, reply)
            if _monitor_is_ignored(signature):
                log.info("monitor %s critical suppressed (ignored signature %s)", pid, signature)
                continue
            manager_id = agent.manager_persona_id()
            msg = f"[System Monitor/{p.get('name') or pid}] {reply}"
            try:
                with db.connect() as conn:
                    conn.execute(
                        "insert into turns(session_id,persona_id,role,text,lang,created_at) values(?,?,?,?,?,?)",
                        (db.get_setting("active_session_id", "") or "system", manager_id, "assistant", msg, "auto", db.now()),
                    )
            except Exception:
                pass
            ntf = None
            try:
                ntf, _nstate = await monitor.notify_async(
                    dedupe_key=f"persona:{pid}:{signature}",
                    source="persona",
                    reason="Persona monitor reported a critical issue",
                    message=f"{p.get('name') or 'System Monitor'}: {summary}",
                    priority="critical",
                    data={"persona_id": pid, "persona_name": p.get("name") or "System Monitor",
                          "signature": signature, "text": reply[:1000]},
                )
            except Exception:
                ntf = None
            await events.broadcast({
                "type": "monitor.alert",
                "persona_id": pid,
                "persona_name": p.get("name") or "System Monitor",
                "manager_id": manager_id,
                "critical": True,
                "text": reply,
                "summary": summary,
                "signature": signature,
                "notification_id": (ntf or {}).get("id", ""),
                "ts": db.now(),
            })


_PERSONA_MONITOR_TASK: asyncio.Task | None = None
_MEMORY_GROWTH_TASK: asyncio.Task | None = None


async def _memory_growth_loop() -> None:
    """Keep PIXI growing: backfill/learn from history, sync calendar events, reflect."""
    await asyncio.sleep(3)
    while True:
        try:
            await asyncio.to_thread(memory.backfill_history)
        except Exception:
            log.exception("memory history backfill failed")
        try:
            await memory.sync_calendar(None)
        except Exception:
            log.debug("calendar memory sync failed", exc_info=True)
        try:
            await memory.reflect(None, use_llm=False)
        except Exception:
            log.debug("heuristic memory reflection failed", exc_info=True)
        await asyncio.sleep(900)


async def _monitor_loop() -> None:
    import asyncio
    while True:
        await asyncio.sleep(60)
        try:
            await _run_due_monitors()
        except Exception:
            log.exception("monitor loop error")



@app.on_event("startup")
async def _startup() -> None:
    db.init()
    try:
        visual_intelligence.get_service().ensure_ready()
    except Exception:
        log.debug("visual intelligence init failed", exc_info=True)
    try:
        orchestrator.restore_tasks()
    except Exception:
        pass
    # Load pixi/.env. Real environment variables win, but an empty/blank one
    # (a common `set XAI_API_KEY=` accident) is treated as unset so the file
    # still supplies the key.
    try:
        from dotenv import dotenv_values, load_dotenv

        env_path = Path(__file__).resolve().parent.parent / ".env"
        load_dotenv(dotenv_path=env_path, override=False)
        if env_path.exists():
            for k, v in (dotenv_values(env_path) or {}).items():
                if v and not os.environ.get(k, "").strip():
                    os.environ[k] = v
    except Exception:
        pass
    try:
        voice.import_packages()
    except Exception:
        pass
    # Persistent background cleanup of stray .txt files (pixi_prompt_*.txt, etc.)
    # so the user never sees them.  Runs every 2 seconds.  Models are never
    # pinged or prewarmed: the active model only rolls forward on real failures.
    try:
        import asyncio as _asyncio
        _asyncio.create_task(tools.start_cleanup_task())
    except Exception:
        pass
    # Also clean immediately on startup.
    try:
        tools.cleanup_stray_txt_files()
    except Exception:
        pass
    try:
        _ensure_visual_worker()
    except Exception:
        pass
    try:
        _ensure_visual_worker()
    except Exception:
        pass
    # Keep the system snapshot warm; the world satellite UI reads it from cache.
    try:
        _asyncio.create_task(_system_cache_loop())
    except Exception:
        pass
    # Periodic System Monitor checks (background).
    global _PERSONA_MONITOR_TASK
    try:
        _PERSONA_MONITOR_TASK = _asyncio.create_task(_monitor_loop())
    except Exception:
        _PERSONA_MONITOR_TASK = None
    # Proactive background monitor (deterministic checks, clean start/stop).
    try:
        monitor.set_snapshot_provider(
            lambda: _SYSTEM_CACHE.get("data") or _refresh_system_cache()
        )
        await monitor.start()
    except Exception:
        log.exception("proactive monitor failed to start")
    # Companion memory growth: learn from existing/new turns, import calendar
    # events worth remembering, and periodically reflect.
    global _MEMORY_GROWTH_TASK
    try:
        _MEMORY_GROWTH_TASK = _asyncio.create_task(_memory_growth_loop())
    except Exception:
        _MEMORY_GROWTH_TASK = None
    # Native control overlay (breathing border / Drop cursor) is disabled for
    # NOCA background automation; only launch it if legacy fallback is enabled.
    try:
        if config.LEGACY_AUTOMATION_FALLBACK:
            agent_s.ensure_overlay(force=True)
        else:
            agent_s.stop_overlay()
    except Exception:
        pass
    # WhatsApp WebSocket bridge server: accepts connections from the Node.js
    # WhatsApp bridge (pixi/app/whatsapp_bridge.js) and forwards messages to
    # PIXI's agent. No screenshots â€” messages flow directly over WebSocket.
    try:
        asyncio.create_task(whatsapp_ws_server.start())
    except Exception:
        pass
    # Launch (and supervise) the Node.js WhatsApp bridge automatically so
    # starting PIXI also brings WhatsApp online.  Keep the linked session on
    # normal restarts; stale bridge processes are killed, and a fresh QR is
    # only needed when no saved session exists.
    try:
        whatsapp_bridge.clear_session(preserve_auth=True)
    except Exception:
        pass
    try:
        whatsapp_bridge.start()
    except Exception:
        pass
    # Scheduled WhatsApp messages are sent by this loop when they come due.
    try:
        whatsapp.start_scheduler()
    except Exception:
        pass
    # AR phone hardware relay (LAN side server on port 8767).
    try:
        ar.start_mobile_relay()
    except Exception:
        pass


@app.on_event("shutdown")
async def _shutdown() -> None:
    global _PERSONA_MONITOR_TASK
    global _MEMORY_GROWTH_TASK
    try:
        await monitor.stop()
    except Exception:
        pass
    try:
        if _MEMORY_GROWTH_TASK and not _MEMORY_GROWTH_TASK.done():
            _MEMORY_GROWTH_TASK.cancel()
            try:
                await _MEMORY_GROWTH_TASK
            except (asyncio.CancelledError, Exception):
                pass
        _MEMORY_GROWTH_TASK = None
    except Exception:
        pass
    try:
        if _PERSONA_MONITOR_TASK and not _PERSONA_MONITOR_TASK.done():
            _PERSONA_MONITOR_TASK.cancel()
            try:
                await _PERSONA_MONITOR_TASK
            except (asyncio.CancelledError, Exception):
                pass
        _PERSONA_MONITOR_TASK = None
    except Exception:
        pass
    try:
        await noca.stop_all()
    except Exception:
        pass
    try:
        await agent_s.stop_all()
    except Exception:
        pass
    try:
        if freefall.is_active():
            await freefall.stop()
    except Exception:
        pass
    try:
        await whatsapp.stop_scheduler()
    except Exception:
        pass
    try:
        await whatsapp_bridge.stop()
    except Exception:
        pass
    try:
        await whatsapp_ws_server.stop()
    except Exception:
        pass
    try:
        await tools.stop_cleanup_task()
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Agent S3 whole-PC control
# --------------------------------------------------------------------------- #
class ControlIn(BaseModel):
    task: str = ""
    max_turns: int | None = None


@app.get("/api/control/state")
def control_state() -> dict[str, Any]:
    """State polled by the desktop overlay and the UI (no auth: localhost only)."""
    return {
        "ok": True,
        **noca.get_state(),
        "available": noca.available(),
        "noca": noca.get_state(),
        "noca_available": noca.available(),
        "noca_status": noca.status_summary(),
        "agent_s": agent_s.get_state(),
        "agent_s_available": agent_s.available(),
        "freefall": freefall.get_state(),
        "freefall_available": freefall.available(),
        "desktop_mode": automation.desktop_mode_state(),
        "displays": automation.desktop_displays(),
    }


@app.get("/api/noca/status")
def noca_status() -> dict[str, Any]:
    """Readiness diagnostics for NVIDIA NOCA and the second display."""
    return {"ok": True, **noca.status_summary()}


@app.get("/api/personaplex/status")
async def personaplex_status() -> dict[str, Any]:
    """Readiness diagnostics for NVIDIA PersonaPlex (light local vs full-duplex server)."""
    from . import personaplex
    return {"ok": True, **(await personaplex.status_summary())}


@app.get("/api/personaplex/voices")
def personaplex_voices() -> dict[str, Any]:
    """List the 18 official NVIDIA PersonaPlex voice prompts (NATF/NATM/VARF/VARM)."""
    from . import personaplex
    return {"ok": True, "voices": personaplex.VOICES, "default": config.PERSONAPLEX_VOICE}


class WorkspaceLifeIn(BaseModel):
    idle_ids: list[str] = []
    recent: list[str] = []


@app.post("/api/workspace/life")
async def workspace_life(body: WorkspaceLifeIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """Generate a spontaneous, personality-aligned idle action or 2-character
    peer banter for free characters in Character Workspace (zero hardcoded lines)."""
    gated(token)
    ids = [str(x).strip() for x in (body.idle_ids or []) if str(x).strip()][:8]
    if not ids:
        return {"ok": False, "error": "No idle characters."}
    with db.connect() as conn:
        rows = conn.execute("select id, name, role, tagline, system_prompt, voice_tone from personas").fetchall()
    by_id = {str(r["id"]): dict(r) for r in rows}
    roster = [by_id[i] for i in ids if i in by_id]
    if not roster:
        return {"ok": False, "error": "No matching personas."}

    roster_desc = "\n".join(
        f"- id={p['id']} | name={p['name']} | role={p.get('role') or 'companion'} | tone={p.get('voice_tone') or 'natural'} | personality={str(p.get('tagline') or p.get('system_prompt') or '')[:160]}"
        for p in roster
    )
    recent_txt = ("\nAvoid repeating these recent bubbles:\n- " + "\n- ".join(str(x)[:80] for x in (body.recent or [])[-6:])) if body.recent else ""
    can_banter = len(roster) >= 2
    sys_prompt = (
        "You direct autonomous ambient life in a cozy 2D AI character office (zones: 'desk', 'lounge', 'coffee', 'cooler').\n"
        "Pick either ONE idle character doing a spontaneous personality-aligned moment (kind='solo') "
        + ("OR TWO idle characters having a brief, natural, witty 2-line peer chat in cloud bubbles (kind='banter', prefer banter ~60% of the time).\n" if can_banter else "(kind='solo').\n")
        + "Every thought/line MUST reflect that character's specific role, personality, and tone — never generic filler like 'coffee time' or 'recharging'.\n"
        "Keep each bubble super short and punchy (max 9 words, natural spoken style, no quotes).\n"
        "Return ONLY JSON: "
        "{\"kind\":\"solo\"|\"banter\",\"actor_a\":\"<id>\",\"actor_b\":\"<id or empty>\",\"place\":\"desk\"|\"lounge\"|\"coffee\"|\"cooler\","
        "\"line_a\":\"<short bubble for actor_a>\",\"line_b\":\"<short reply for actor_b or empty>\","
        "\"pose_a\":\"idle\"|\"happy\"|\"surprised\"|\"side\",\"pose_b\":\"idle\"|\"happy\"|\"surprised\"|\"side\"}"
    )
    user_prompt = f"Currently free characters:\n{roster_desc}{recent_txt}\nGenerate one fresh office moment:"
    try:
        data = await asyncio.wait_for(
            grok.json_task(sys_prompt, user_prompt, max_tokens=220, profile="fast"),
            timeout=8.0,
        )
        if not isinstance(data, dict):
            return {"ok": False, "error": "No moment generated."}
        a_id = str(data.get("actor_a") or "").strip()
        if a_id not in by_id:
            a_id = roster[0]["id"]
        b_id = str(data.get("actor_b") or "").strip()
        if b_id == a_id or b_id not in by_id:
            b_id = ""
        kind = "banter" if (data.get("kind") == "banter" and b_id and str(data.get("line_b") or "").strip()) else "solo"
        place = str(data.get("place") or "lounge").strip().lower()
        if place not in ("desk", "lounge", "coffee", "cooler"):
            place = "lounge"
        valid_poses = ("idle", "happy", "surprised", "side")
        pose_a = str(data.get("pose_a") or "idle").strip().lower()
        pose_b = str(data.get("pose_b") or "happy").strip().lower()
        return {
            "ok": True,
            "kind": kind,
            "actor_a": a_id,
            "actor_b": b_id if kind == "banter" else "",
            "place": place,
            "line_a": str(data.get("line_a") or "").strip()[:90],
            "line_b": str(data.get("line_b") or "").strip()[:90] if kind == "banter" else "",
            "pose_a": pose_a if pose_a in valid_poses else "idle",
            "pose_b": pose_b if pose_b in valid_poses else "happy",
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:180]}


@app.post("/api/personaplex/chat")
async def personaplex_chat(body: ChatIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """Direct PersonaPlex conversational turn using the local per-user persona profile."""
    gated(token)
    from . import personaplex
    if not body.text.strip():
        raise HTTPException(400, "Empty message.")
    pid = (body.persona_id or "").strip()
    with db.connect() as conn:
        row = (
            conn.execute("select * from personas where id=?", (pid,)).fetchone()
            if pid else conn.execute("select * from personas where is_active=1").fetchone()
        )
    if not row:
        raise HTTPException(404, "No active persona found.")
    return await personaplex.converse(dict(row), body.text.strip(), lang=body.lang or "auto")


class ColabConfigIn(BaseModel):
    notebook_url: str | None = None
    gateway_url: str | None = None
    vllm_model: str | None = None
    auto_restart: bool | None = None


@app.get("/api/colab/status")
async def colab_status(force: bool = False) -> dict[str, Any]:
    """Status of the zero-API-cost Google Colab Unified Gateway (vLLM + PersonaPlex)."""
    from . import colab_gateway
    return {"ok": True, **(await colab_gateway.status_summary(force=force))}


@app.post("/api/colab/config")
async def colab_save_config(body: ColabConfigIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """Save Colab notebook URL / gateway tunnel URL, sync .env & OpenCode, and probe health."""
    gated(token)
    from . import colab_gateway
    colab_gateway.save_state(
        notebook_url=body.notebook_url,
        gateway_url=body.gateway_url,
        vllm_model=body.vllm_model,
        auto_restart=body.auto_restart,
        sync_env=True,
    )
    return {"ok": True, **(await colab_gateway.status_summary(force=True))}


@app.post("/api/colab/restart")
async def colab_restart(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """Open the saved Colab notebook URL and trigger Ctrl+F9 (Run All) to wake the GPU VM."""
    gated(token)
    from . import colab_gateway
    return colab_gateway.trigger_auto_restart()


@app.websocket("/ws/personaplex/{persona_id}")
async def personaplex_ws_proxy(ws: WebSocket, persona_id: str) -> None:
    """Full-duplex binary WebSocket proxy to the unified Colab gateway (/ws/app) or
    local PersonaPlex moshi.server (/api/chat).

    Enforces Windows websockets v14+ invariants:
    - ssl=ssl.create_default_context() for public wss:// tunnels
    - family=socket.AF_INET (avoids Windows IPv6 timeouts on Cloudflare AAAA)
    - ping_interval=None + auto-reconnect loop (prevents proxy 1011 drops)
    - binary frames chunked under 44 KB (prevents reverse-proxy buffering stalls)
    """
    from . import personaplex
    await ws.accept()
    with db.connect() as conn:
        row = conn.execute("select * from personas where id=?", (persona_id,)).fetchone()
    if not row:
        await ws.send_json({"ok": False, "error": "Persona not found."})
        await ws.close()
        return
    profile = personaplex.load_persona_profile(dict(row))
    if not await personaplex.probe_server():
        await ws.send_json({
            "ok": False,
            "mode": "light",
            "error": "No live PersonaPlex GPU server reachable; using lightweight local PersonaPlex mode via /api/chat.",
            "voice_prompt": profile["voice_prompt"],
            "persona_id": profile["persona_id"],
        })
        await ws.close()
        return

    MAX_BIN_CHUNK = 44_000
    try:
        import socket
        import ssl
        import websockets  # type: ignore

        target_url = personaplex.server_ws_url(profile["voice_prompt"], profile["text_prompt"])
        is_local = "127.0.0.1" in target_url or "localhost" in target_url
        if target_url.startswith("wss://"):
            ssl_ctx = ssl._create_unverified_context() if is_local else ssl.create_default_context()
        else:
            ssl_ctx = None

        client_closed = False
        for attempt in range(3):
            if client_closed:
                break
            try:
                async with websockets.connect(
                    target_url,
                    ssl=ssl_ctx,
                    family=socket.AF_INET,
                    ping_interval=None,
                    max_size=8 * 1024 * 1024,
                    open_timeout=15,
                ) as upstream:
                    async def _client_to_upstream() -> None:
                        nonlocal client_closed
                        while True:
                            msg = await ws.receive()
                            if msg.get("type") == "websocket.disconnect":
                                client_closed = True
                                break
                            if msg.get("bytes") is not None:
                                raw = bytes(msg["bytes"])
                                if len(raw) > MAX_BIN_CHUNK + 1 and raw[:1] in (b"\x01", b"\x03"):
                                    prefix = raw[:1]
                                    body = raw[1:]
                                    for i in range(0, len(body), MAX_BIN_CHUNK):
                                        await upstream.send(prefix + body[i:i + MAX_BIN_CHUNK])
                                else:
                                    await upstream.send(raw)
                            elif msg.get("text") is not None:
                                await upstream.send(msg["text"])

                    async def _upstream_to_client() -> None:
                        async for data in upstream:
                            if isinstance(data, (bytes, bytearray)):
                                await ws.send_bytes(bytes(data))
                            else:
                                await ws.send_text(str(data))

                    t1 = asyncio.create_task(_client_to_upstream())
                    t2 = asyncio.create_task(_upstream_to_client())
                    done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
                    for p in pending:
                        p.cancel()
                    if client_closed:
                        break
            except Exception as exc:
                if client_closed or attempt >= 2:
                    try:
                        await ws.send_json({"ok": False, "error": str(exc)[:240]})
                    except Exception:
                        pass
                    break
                await asyncio.sleep(1.5)
    finally:
        try:
            await ws.close()
        except Exception:
            pass


@app.post("/api/apps/catalog")
async def apps_catalog(request: Request) -> dict[str, Any]:
    """Electron posts the applicationRibbon catalogue so automation can open
    the exact same app ids the ribbon uses."""
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(403, "Loopback only.")
    try:
        body = await request.json()
    except Exception:
        body = {}
    apps = body.get("apps") if isinstance(body, dict) else body
    count = freefall.store_catalog(apps)
    return {"ok": count > 0, "count": count}


@app.post("/api/automation/app-ready")
async def automation_app_ready(request: Request) -> dict[str, Any]:
    """The UI reports that the automation app opened/embedded (or fell back to
    its standalone window) with the physical-pixel bounds Freefall must respect."""
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(403, "Loopback only.")
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        raise HTTPException(400, "Invalid payload.")
    accepted = noca.resolve_app_ready(body) or freefall.resolve_app_ready(body)
    return {"ok": True, "accepted": accepted}


class DesktopModeIn(BaseModel):
    active: bool = False


@app.post("/api/automation/desktop-mode")
async def automation_desktop_mode(
    body: DesktopModeIn, token: str = Header("", alias="X-Pixi-Token")
) -> dict[str, Any]:
    """The UI reports whether Desktop (Whole Screen) mode is active so all
    automation stays restricted to the primary desktop area."""
    gated(token)
    automation.set_desktop_mode(bool(body.active))
    return {"ok": True, **automation.desktop_mode_state()}


@app.post("/api/automation/interrupt")
async def automation_interrupt(
    token: str = Header("", alias="X-Pixi-Token")
) -> dict[str, Any]:
    """Early voice-input hook: stop running automation immediately while the
    utterance is still being recorded/transcribed.  The final transcript sent to
    /api/chat then decides stop / resume / modify / answer."""
    gated(token)
    return await agent.interrupt_active_automation("voice_input")


@app.post("/api/control/start")
async def control_start(body: ControlIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    task = (body.task or "").strip()
    if not task:
        raise HTTPException(400, "No task text.")
    if noca.is_active():
        raise HTTPException(409, "NOCA is already controlling the second desktop.")
    if noca.available():
        asyncio.create_task(noca.run_task(task))
        await asyncio.sleep(0)
        return {"ok": True, **noca.get_state()}
    if agent_s.is_active():
        raise HTTPException(409, "Agent S3 is already controlling the PC.")
    if agent_s.available():
        asyncio.create_task(agent_s.run_task(task, max_turns=body.max_turns))
        await asyncio.sleep(0)
        return {"ok": True, **agent_s.get_state()}
    raise HTTPException(503, noca.setup_hint())


@app.post("/api/control/stop")
async def control_stop(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    if noca.is_active():
        await noca.stop()
    await agent_s.stop()
    if freefall.is_active():
        await freefall.stop()
    return {"ok": True, **noca.get_state(), "noca": noca.get_state(), "freefall": freefall.get_state()}


# Loopback OpenAI-compatible model-chain proxy for NVIDIA NOCA (free/mixed
# model fallback with automatic cooldown, matching OpenCode's model chain).
@app.post("/api/noca/v1/chat/completions")
async def noca_chat_completions(request: Request):
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(403, "Loopback only.")
    return await noca_provider.chat_completions(request)


@app.get("/api/noca/v1/models")
async def noca_list_models(request: Request):
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(403, "Loopback only.")
    return noca_provider.list_models()


# --------------------------------------------------------------------------- #
# Decepticon (red-team / security-maker) - PIXI face, Docker execution engine
# --------------------------------------------------------------------------- #
@app.post("/api/decepticon/v1/chat/completions")
async def decepticon_chat_completions(request: Request):
    """OpenAI-compatible proxy for the Decepticon Docker stack (token or loopback)."""
    return await dc_proxy.chat_completions(request)


@app.get("/api/decepticon/v1/models")
async def decepticon_list_models(request: Request):
    return dc_proxy.models(request)


@app.get("/api/decepticon/status")
def decepticon_status(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return dc_runtime.status()


@app.post("/api/decepticon/runtime/up")
async def decepticon_runtime_up(body: dict[str, Any] | None = None,
                                token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    update = bool((body or {}).get("update"))
    res = await dc_runtime.up_async(update=update)
    if not res.get("ok"):
        raise HTTPException(503, res.get("error") or "Decepticon runtime failed to start")
    return res


@app.post("/api/decepticon/runtime/down")
async def decepticon_runtime_down(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    res = await dc_runtime.down_async()
    if not res.get("ok"):
        raise HTTPException(503, res.get("error") or "Decepticon runtime failed to stop")
    return res


@app.post("/api/decepticon/runtime/update")
async def decepticon_runtime_update(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    res = await dc_runtime.up_async(update=True)
    if not res.get("ok"):
        raise HTTPException(503, res.get("error") or "Decepticon update failed")
    return res


@app.post("/api/decepticon/runtime/rollback")
def decepticon_runtime_rollback(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    res = dc_runtime.rollback()
    if not res.get("ok"):
        raise HTTPException(400, res.get("error") or "Rollback failed")
    return res


class DecepticonEngagementIn(BaseModel):
    title: str = ""
    targets: list[str] | str = []
    instruction: str = ""
    out_of_scope: list[str] | str = []
    scan_mode: str = "standard"
    requested_by: str = "operator"


class DecepticonMakerIn(BaseModel):
    title: str = ""
    goal: str = ""
    deliverable: str = ""
    requested_by: str = "operator"


class DecepticonApprovalIn(BaseModel):
    approve: bool = True
    operator: str = "operator"
    note: str = ""
    execute: bool = False


@app.get("/api/decepticon/engagements")
def decepticon_list_engagements(limit: int = 50, status: str = "", mode: str = "",
                                token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return {"ok": True, "engagements": [dc_store.public_view(r) for r in dc_store.list_records(limit=limit, status=status, mode=mode)]}


@app.post("/api/decepticon/engagements/redteam")
def decepticon_propose_redteam(body: DecepticonEngagementIn,
                               token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    res = dc_engagements.propose_redteam(
        title=body.title, targets=body.targets, instruction=body.instruction,
        out_of_scope=body.out_of_scope, scan_mode=body.scan_mode, requested_by=body.requested_by,
    )
    if not res.get("ok"):
        raise HTTPException(400, res.get("error") or "Invalid engagement")
    return res


@app.post("/api/decepticon/engagements/maker")
def decepticon_propose_maker(body: DecepticonMakerIn,
                             token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    res = dc_engagements.propose_maker(
        title=body.title, goal=body.goal, deliverable=body.deliverable, requested_by=body.requested_by,
    )
    if not res.get("ok"):
        raise HTTPException(400, res.get("error") or "Invalid maker project")
    return res


@app.get("/api/decepticon/engagements/{engagement_id}")
def decepticon_get_engagement(engagement_id: str,
                              token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    rec = dc_store.load_record(engagement_id)
    if not rec:
        raise HTTPException(404, "Engagement not found")
    return {"ok": True, "engagement": dc_store.public_view(rec)}


@app.post("/api/decepticon/engagements/{engagement_id}/approve")
async def decepticon_approve_engagement(engagement_id: str, body: DecepticonApprovalIn,
                                        token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    res = dc_engagements.approve(engagement_id, operator=body.operator or "operator",
                                 note=body.note, approve_run=body.approve)
    if not res.get("ok"):
        raise HTTPException(400, res.get("error") or "Approval failed")
    if body.approve and body.execute:
        rec = dc_store.load_record(engagement_id)
        if rec and dc_store.approval_valid(rec):
            async def _run() -> None:
                await dc_engagements.execute_engagement(engagement_id)
            asyncio.create_task(_run())
            res["started"] = True
    return res


@app.post("/api/decepticon/engagements/{engagement_id}/cancel")
async def decepticon_cancel_engagement(engagement_id: str,
                                       token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return await dc_engagements.cancel_engagement(engagement_id)


@app.get("/api/decepticon/engagements/{engagement_id}/findings")
def decepticon_engagement_findings(engagement_id: str,
                                   token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    res = dc_engagements.findings_for(engagement_id)
    if not res.get("ok"):
        raise HTTPException(404, res.get("error") or "Not found")
    return res


# Loopback OpenAI-compatible endpoint used by the local Agent S3 runtime for
# both its planner and visual grounding model.  Kept outside the app-lock gate
# because it only talks to the model API for the local Agent S3 subprocess.
# Also accepts the Decepticon runtime bearer token so the Docker langgraph
# bridge (socat -> host:PIXI_PORT) can use /v1/* as its LiteLLM-style base URL.
@app.post("/v1/chat/completions")
async def agent_chat_completions(request: Request):
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost"):
        if dc_proxy.is_authorized(request):
            return await dc_proxy.chat_completions(request)
        raise HTTPException(403, "Loopback only.")
    # If a Decepticon token is presented, route to the shared noca chain.
    if dc_proxy.is_authorized(request):
        auth = (request.headers.get("authorization") or "").strip()
        if auth.lower().startswith("bearer pixi-dc-"):
            return await dc_proxy.chat_completions(request)
    return await agent_provider.chat_completions(request)


@app.get("/v1/models")
async def agent_models(request: Request):
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost"):
        if dc_proxy.is_authorized(request):
            return dc_proxy.models(request)
        raise HTTPException(403, "Loopback only.")
    auth = (request.headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer pixi-dc-"):
        return dc_proxy.models(request)
    return {
        "object": "list",
        "data": [
            {"id": "pixi-planner", "object": "model", "owned_by": "pixi"},
            {"id": "pixi-grounding", "object": "model", "owned_by": "pixi"},
        ],
    }


@app.get("/api/whatsapp/status")
def whatsapp_status() -> dict[str, Any]:
    """Status of the WhatsApp WebSocket bridge."""
    return {
        "ok": True,
        "group": os.environ.get("WHATSAPP_GROUP", "PIXI"),
        "running": whatsapp_ws_server.is_running(),
        "ws_host": os.environ.get("WHATSAPP_WS_HOST", "0.0.0.0"),
        "ws_port": int(os.environ.get("WHATSAPP_WS_PORT") or "8766"),
        "bridge_running": whatsapp_bridge.is_running(),
        "bridge_connected": whatsapp_ws_server.has_bridge(),
        "bridge_ready": whatsapp_ws_server.is_bridge_ready(),
        **whatsapp.status(),
    }


@app.get("/api/whatsapp/scheduled")
def whatsapp_scheduled(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return {"ok": True, "items": whatsapp.list_scheduled_messages(include_done=True)}


class WhatsAppScheduleIn(BaseModel):
    to: str = ""
    message: str = ""
    when_ts: float | None = None
    when: str = ""
    target_jid: str = ""
    target_name: str = ""


@app.post("/api/whatsapp/schedule")
async def whatsapp_schedule_create(body: WhatsAppScheduleIn,
                                   token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    msg = (body.message or "").strip()
    if not msg:
        raise HTTPException(400, "message required")
    if body.target_jid:
        due = int(body.when_ts or 0)
        if not due and body.when:
            try:
                dt = datetime.fromisoformat(body.when.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.astimezone()
                due = int(dt.timestamp())
            except Exception:
                raise HTTPException(400, "Invalid schedule time.")
        if due <= int(time.time()):
            raise HTTPException(400, "Schedule time must be in the future.")
        row = whatsapp.schedule_message_row(body.target_jid, body.target_name or body.target_jid, msg, due)
        return {"ok": True, **row}
    res = await whatsapp.tool_schedule(body.to, msg, float(body.when_ts or 0))
    return res


@app.post("/api/whatsapp/scheduled/cancel")
async def whatsapp_scheduled_cancel(body: dict[str, Any], token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return whatsapp.cancel_scheduled_reply(str(body.get("which") or body.get("id") or ""))


@app.get("/api/whatsapp/contacts")
async def whatsapp_contacts_api(q: str = "", kind: str = "all",
                                token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    if kind == "groups":
        return await whatsapp.list_groups_reply(q)
    return await whatsapp.list_contacts_reply(q)


# --------------------------------------------------------------------------- #
# User profile / character perceptions / relationships / user memories
# --------------------------------------------------------------------------- #
class UserProfileIn(BaseModel):
    name: str = ""
    preferred_address: str = ""
    pronouns: str = ""
    location: str = ""
    language: str = "auto"


@app.get("/api/user/profile")
def user_profile_get(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return {"ok": True, "profile": db.get_user_profile()}


@app.post("/api/user/profile")
def user_profile_set(body: UserProfileIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    db.set_user_profile(
        body.name, body.preferred_address, body.pronouns,
        body.location, body.language,
    )
    return {"ok": True, "profile": db.get_user_profile()}


class PerceptionIn(BaseModel):
    persona_id: str
    perception: str = ""
    tone: str = ""


@app.get("/api/user/perceptions")
def user_perceptions_get(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return {"ok": True, "perceptions": db.get_character_perceptions()}


@app.post("/api/user/perceptions")
def user_perceptions_set(body: PerceptionIn,
                         token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    db.set_character_perception(body.persona_id, body.perception, body.tone)
    return {"ok": True}


class RelationshipIn(BaseModel):
    persona_id: str
    relationship: str = ""
    closeness: float | None = None
    trust_level: float | None = None
    interaction_count: int | None = None


@app.get("/api/user/relationships")
def user_relationships_get(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return {"ok": True, "relationships": db.get_relationships()}


@app.post("/api/user/relationships")
def user_relationships_set(body: RelationshipIn,
                           token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    db.set_relationship(
        body.persona_id, body.relationship, body.closeness,
        body.trust_level, body.interaction_count,
    )
    return {"ok": True}


class UserMemoryIn(BaseModel):
    text: str
    kind: str = "fact"
    importance: float = 0.6
    source: str = "chat"
    tags: list[str] | None = None


@app.get("/api/user/memories")
def user_memories_get(limit: int = 50,
                      token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return {"ok": True, "memories": db.recall_user(limit=limit)}


@app.post("/api/user/memories")
def user_memories_add(body: UserMemoryIn,
                      token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    res = db.remember_user(
        body.text, body.kind, body.importance, body.source, body.tags,
    )
    return {"ok": bool(res), "memory": res}


# --------------------------------------------------------------------------- #
# bootstrap state
# --------------------------------------------------------------------------- #
@app.get("/api/state")
def state(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """Everything the shell needs after unlock: identity, persona and settings."""
    s = db.all_settings()
    manager_id = agent.manager_persona_id()
    with db.connect() as conn:
        personas = [dict(r) for r in conn.execute(
            "select * from personas order by is_active desc, created_at").fetchall()]
    for p in personas:
        p["is_manager"] = bool(str(p.get("id") or "") == manager_id)
    active = next((p for p in personas if p.get("is_active")), personas[0] if personas else None)
    mcfg = monitor.get_settings()
    # An explicit onboarding flag always wins (so "run setup again" works).
    # A legacy install with a name/voice but no flag is treated as set up.
    if "onboarded" in s:
        onboarded = s["onboarded"] == "1"
    else:
        # Legacy installs already have a preferred name; a wiped DB does not,
        # even if the voice package folder is re-imported on startup.
        onboarded = bool(s.get("user_name"))
    return {
        "ok": True,
        "app": config.APP_NAME,
        "personas": personas,
        "active": active,
        "manager_persona_id": manager_id,
        "tasks": agent.list_tasks(limit=60),
        "settings": {
            "user_name": s.get("user_name", ""),
            "user_gender": s.get("user_gender", ""),
            "user_language": s.get("user_language", "auto"),
            "has_key": bool(__import__('shutil').which('opencode')),
            "key_source": "opencode" if __import__('shutil').which('opencode') else "none",
            "groq_model": s.get("groq_model", "") or s.get("xai_model", ""),
            "xai_model": s.get("xai_model", ""),
            "opencode_model": s.get("opencode_model", ""),
            "brain": "opencode",
            "voice_threshold": float(s.get("voice_threshold", "2.5") or 2.5),
            "face_threshold": float(s.get("face_threshold", "0.363") or 0.363),
            "face_required": s.get("face_required", "0") == "1",
            "has_pin": bool(s.get("pin_hash")),
            "app_lock": s.get("app_lock", "0") == "1",
            "google_connected": google.connected(),
            "google_email": s.get("google_email", ""),
            "google_configured": google.configured(),
            "monitor_enabled": bool(mcfg["enabled"]),
            "monitor_interval_sec": int(mcfg["interval_seconds"]),
            "monitor_calendar_lookahead_min": int(mcfg["calendar_lookahead_min"]),
            "monitor_quiet_start": mcfg["quiet_start"],
            "monitor_quiet_end": mcfg["quiet_end"],
            "monitor_autonomy_level": int(mcfg["autonomy_level"]),
            "monitor_autonomy_mode": mcfg["autonomy_mode"],
            "monitor_project_paths": "\n".join(mcfg["project_paths"]),
            "monitor_approved_actions": ", ".join(monitor.approved_automations()),
            "monitor_available_actions": sorted(monitor.AUTOMATION_ACTIONS.keys()),
            "monitor_git_fetch": bool(mcfg["git_fetch"]),
            "monitor_git_fetch_interval_sec": int(mcfg["git_fetch_interval_seconds"]),
            "monitor_github_repos": "\n".join(mcfg["github_repos"]),
            "github_token_set": bool(mcfg["github_configured"]),
            "github_token": "",
            "monitor_pending_notifications": monitor.pending_count(),
        },
        "voices": voice.enrolled(),
        "faces": face.profiles(),
        "voice_dir": str(config.VOICE_DIR),
        "needs_setup": not voice.any_voice(),
        "onboarded": onboarded,
        "face_enrolled": face.any_face(),
        "face_models_ready": face.models_ready(),
        "stats": memory.stats(),
    }


class OnboardingIn(BaseModel):
    user_name: str = ""
    user_gender: str = ""
    language: str = "auto"
    persona_name: str = "Pixi"
    persona_role: str = "Personal companion"
    persona_tagline: str = "A companion that lives inside your PC."
    persona_prompt: str = ""
    persona_color: str = "#22d3ee"
    persona_avatar: str = ""
    persona_avatar_img: str = ""
    persona_voice_id: str = "pixi"
    persona_voice_tone: str = ""
    persona_voice_pitch: float | None = None
    app_lock: bool = False
    pin: str = ""


@app.post("/api/onboarding")
def complete_onboarding(body: OnboardingIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """Save the first-run account, companion persona and privacy choice."""
    # Re-running setup while the optional app lock is on needs an unlocked app.
    if app_lock_enabled():
        gated(token)
    name = body.persona_name.strip() or "Pixi"
    user = body.user_name.strip() or "there"
    prompt = body.persona_prompt.strip() or (
        f"You are {name}, {user}'s personal companion living inside their Windows PC. "
        "Be warm, direct and concise. You can open apps, run PowerShell, read and write "
        "files, take screenshots and delegate bigger jobs to opencode â€” use those tools "
        "instead of guessing. Keep private things on this PC, and ask before doing "
        "anything destructive."
    )
    tone_value = _clean_voice_tone(body.persona_voice_tone)
    pitch_value = _clean_voice_pitch(body.persona_voice_pitch)
    with db.connect() as conn:
        row = conn.execute(
            "select id, voice_tone, voice_pitch from personas where is_active=1 order by created_at limit 1"
        ).fetchone() or conn.execute(
            "select id, voice_tone, voice_pitch from personas where id='pixi'"
        ).fetchone()
        now = db.now()
        if row:
            persona_id = row["id"]
            if not tone_value:
                try:
                    tone_value = row["voice_tone"] or ""
                except (KeyError, IndexError):
                    tone_value = ""
            if pitch_value is None:
                try:
                    pitch_value = row["voice_pitch"]
                except (KeyError, IndexError):
                    pitch_value = None
            tone_value, pitch_value = _materialize_voice_shaping(
                body.persona_voice_id or "pixi", tone_value, pitch_value
            )
            conn.execute(
                "update personas set name=?, role=?, tagline=?, system_prompt=?, language=?, "
                "avatar=?, avatar_img=?, voice_id=?, voice_tone=?, voice_pitch=?, color=?, updated_at=? where id=?",
                (name, body.persona_role.strip() or "Personal companion",
                 body.persona_tagline.strip() or "A companion that lives inside your PC.",
                 prompt, body.language or "auto", (body.persona_avatar or name[:1]).upper()[:2],
                 body.persona_avatar_img, body.persona_voice_id or "pixi",
                 tone_value, pitch_value,
                 body.persona_color or "#22d3ee", now, persona_id),
            )
        else:
            persona_id = db.uid()
            tone_value, pitch_value = _materialize_voice_shaping(
                body.persona_voice_id or "pixi", tone_value, pitch_value
            )
            conn.execute(
                "insert into personas(id,name,role,tagline,system_prompt,voice,voice_id,voice_tone,voice_pitch,language,"
                "avatar,avatar_img,color,is_active,created_at,updated_at) values(?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
                (persona_id, name, body.persona_role.strip() or "Personal companion",
                 body.persona_tagline.strip() or "A companion that lives inside your PC.",
                 prompt, "", body.persona_voice_id or "pixi", tone_value, pitch_value,
                 body.language or "auto",
                 (body.persona_avatar or name[:1]).upper()[:2], body.persona_avatar_img,
                 body.persona_color or "#22d3ee", now, now),
            )
        db.set_setting(conn, "user_name", body.user_name.strip())
        db.set_setting(conn, "user_gender", body.user_gender.strip() or "prefer_not_to_say")
        db.set_setting(conn, "user_language", body.language or "auto")
        db.set_setting(conn, "app_lock", "1" if body.app_lock else "0")
        db.set_setting(conn, "onboarded", "1")
        if body.pin.strip():
            db.set_setting(conn, "pin_hash", pin_digest(body.pin.strip()))
    db.log_event("onboarding.complete", {"user": body.user_name.strip(), "persona": name})
    return {"ok": True, "persona_id": persona_id, "app_lock": body.app_lock,
            "token": issue_token("owner", "full") if body.app_lock else ""}


@app.post("/api/onboarding/reset")
def reset_onboarding(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    with db.connect() as conn:
        db.set_setting(conn, "onboarded", "0")
    return {"ok": True}


class HistoryIn(BaseModel):
    clear: bool = True
    persona_id: str | None = None


@app.post("/api/history")
def clear_history(body: HistoryIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    if not body.clear:
        return {"ok": True, "cleared": False, "removed": 0}
    removed = memory.clear_history(body.persona_id)
    return {"ok": True, "cleared": True, "removed": removed}


@app.post("/api/unlock/pin")
def unlock_pin(pin: str = Form(...)) -> dict[str, Any]:
    if not db.get_setting("pin_hash"):
        raise HTTPException(400, "No PIN has been set.")
    if not pin_ok(pin):
        return {"ok": False, "message": "Wrong PIN."}
    db.log_event("unlock.pin", {"ok": True})
    return {"ok": True, "token": issue_token("owner", "full"), "stage": "full"}


@app.get("/api/world")
async def world(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """Daily briefing: three things worth the owner's attention today."""
    gated(token)
    stats = memory.stats()
    top = memory.list_memories(None, "", 8)
    due = []
    with db.connect() as conn:
        due = [dict(r) for r in conn.execute(
            "select text, due_at from intentions where status='open' order by coalesce(due_at, created_at) limit 5"
        ).fetchall()]
    today = time.strftime("%A, %d %B %Y")
    cal_events = []
    emails = []
    if google.connected():
        try:
            cal_events = await google.list_upcoming_events(5)
        except Exception:
            cal_events = []
        try:
            emails = await google.list_recent_emails(5)
        except Exception:
            emails = []

    cards: list[dict[str, Any]] = []
    if grok.has_key():
        try:
            data = await grok.json_task(
                "You write a short daily briefing for a personal desktop assistant dashboard. "
                "Use the user's stored memories and open follow-ups. Return ONLY JSON: "
                '{"cards":[{"title":"...","text":"...","tag":"..."}]} with exactly 3 cards. '
                "Titles are 2-5 words. Text is one warm, useful sentence (max 28 words). "
                "Tag is a short label such as MEMORY, FOCUS, FOLLOW-UP, IDEA, SYSTEM. "
                "Do not invent news or facts not present in the input. Write in the language "
                "the memories use; keep Roman Hindi/Urdu in Roman letters.",
                json.dumps({"date": today, "memories": [m["text"] for m in top],
                            "followups": [d["text"] for d in due], "stats": stats},
                           ensure_ascii=False),
                max_tokens=700,
            )
            if isinstance(data, dict) and isinstance(data.get("cards"), list):
                cards = [c for c in data["cards"] if isinstance(c, dict)][:3]
        except Exception:
            cards = []
    if not cards:
        if cal_events:
            ev = cal_events[0]
            cards.append({"title": ev.get("summary", "Upcoming event")[:46], "text": f"Starts {ev.get('start','')}{(' @ ' + ev.get('location')) if ev.get('location') else ''}", "tag": "CALENDAR"})
        if emails:
            em = emails[0]
            cards.append({"title": (em.get("subject") or "New email")[:46], "text": f"From {em.get('from','')[:60]}", "tag": "GMAIL"})
        for m in top[:2]:
            if len(cards) >= 3: break
            cards.append({"title": (m.get("summary") or m.get("text") or "Memory")[:46],
                          "text": m.get("text", ""), "tag": "MEMORY"})
        if due and len(cards) < 3:
            cards.append({"title": due[0]["text"][:46], "text": "Still open from earlier â€” want to close it today?",
                          "tag": "FOLLOW-UP"})
        while len(cards) < 3:
            fallback = [
                {"title": "Your space is ready", "text": "Voice gate is active and everything stays on this PC.", "tag": "SYSTEM"},
                {"title": "Ask me anything", "text": "Talk or type â€” I can open apps, run commands and keep notes.", "tag": "PIXI"},
                {"title": "Teach me a habit", "text": "Tell me what matters and I will remember it for next time.", "tag": "IDEA"},
            ][len(cards)]
            cards.append(fallback)
    return {"ok": True, "date": today, "cards": cards[:3],
            "stats": stats, "followups": due, "calendar": cal_events, "emails": emails,
            "google": google.status()}


# --------------------------------------------------------------------------- #
# world satellites â€” summaries from Gmail, Calendar and the local machine
# --------------------------------------------------------------------------- #
_WORLD_DATA_CACHE: dict[str, dict[str, Any]] = {}
_WORLD_DATA_TTL = 45.0
_SYSTEM_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_SYSTEM_REFRESH_SECONDS = 60.0


def _human_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def _build_system_snapshot() -> dict[str, Any]:
    out: dict[str, Any] = {
        "time": time.strftime("%H:%M:%S"),
        "date": time.strftime("%a, %d %b %Y"),
        "hostname": platform.node() or "",
        "os": f"{platform.system()} {platform.release()}".strip(),
        "machine": platform.machine(),
        "user": os.environ.get("USERNAME") or os.environ.get("USER") or "",
        "cpu_count": os.cpu_count() or 0,
        "opencode": bool(shutil.which("opencode")),
    }
    try:
        import psutil

        out["cpu"] = round(float(psutil.cpu_percent(interval=0.1)), 1)
        mem = psutil.virtual_memory()
        out["memory"] = round(float(mem.percent), 1)
        out["memory_used_gb"] = round(mem.used / 1e9, 1)
        out["memory_total_gb"] = round(mem.total / 1e9, 1)
        try:
            out["uptime"] = _human_duration(time.time() - psutil.boot_time())
        except Exception:
            pass
        try:
            out["processes"] = len(psutil.pids())
        except Exception:
            pass
        try:
            bat = psutil.sensors_battery()
            if bat is not None:
                out["battery"] = round(float(bat.percent))
                out["plugged"] = bool(bat.power_plugged)
                try:
                    if bat.secsleft not in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN) and bat.secsleft > 0:
                        out["battery_time"] = _human_duration(bat.secsleft)
                except Exception:
                    pass
        except Exception:
            pass
        try:
            net = psutil.net_io_counters()
            out["net_sent_gb"] = round(net.bytes_sent / 1e9, 2)
            out["net_recv_gb"] = round(net.bytes_recv / 1e9, 2)
        except Exception:
            pass
        try:
            top: list[tuple[float, str]] = []
            for proc in psutil.process_iter(["name", "memory_percent"]):
                try:
                    info = proc.info
                    top.append((float(info.get("memory_percent") or 0.0), info.get("name") or "?"))
                except Exception:
                    continue
            top.sort(reverse=True)
            if top:
                out["top_process"] = {"name": top[0][1], "mem": round(top[0][0], 1)}
        except Exception:
            pass
    except Exception as exc:
        out["psutil_error"] = str(exc)[:120]
    try:
        home = str(Path.home())
        root = (os.path.splitdrive(home)[0] + os.sep) if os.name == "nt" else "/"
        usage = shutil.disk_usage(root)
        out["disk_root"] = root
        out["disk"] = round(usage.used / usage.total * 100, 1)
        out["disk_used_gb"] = round(usage.used / 1e9, 1)
        out["disk_total_gb"] = round(usage.total / 1e9, 1)
        out["disk_free_gb"] = round(usage.free / 1e9, 1)
    except Exception:
        pass
    try:
        out["ip"] = socket.gethostbyname(socket.gethostname())
    except Exception:
        out["ip"] = ""
    return out


def _refresh_system_cache() -> dict[str, Any]:
    data = _build_system_snapshot()
    _SYSTEM_CACHE["ts"] = time.time()
    _SYSTEM_CACHE["data"] = data
    return data


async def _system_cache_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_refresh_system_cache)
        except Exception:
            log.exception("system snapshot refresh failed")
        await asyncio.sleep(_SYSTEM_REFRESH_SECONDS)


async def _world_google(kind: str, max_items: int = 8) -> dict[str, Any]:
    """Cached Gmail / Calendar summary for the world satellites."""
    now = time.time()
    cached = _WORLD_DATA_CACHE.get(kind)
    if cached and now - cached["ts"] < _WORLD_DATA_TTL:
        payload = dict(cached["payload"])
        payload["items"] = [dict(x) for x in cached["payload"].get("items", [])[:max_items]]
        payload["cached"] = True
        payload["age"] = int(now - cached["ts"])
        return payload
    account = google.status().get("email", "")
    if not google.connected():
        payload = {
            "ok": True, "connected": False, "account": "", "items": [],
            "message": "Google account not connected. Connect it in Settings.",
            "ts": int(now),
        }
    else:
        try:
            if kind == "gmail":
                items = await google.list_recent_emails(8)
                for it in items:
                    it["link"] = f"https://mail.google.com/mail/u/0/#inbox/{it.get('id', '')}"
            else:
                items = await google.list_upcoming_events(8)
            payload = {"ok": True, "connected": True, "account": account, "items": items, "ts": int(now)}
        except Exception as exc:
            err_text = (str(exc) or exc.__class__.__name__)[:200]
            if cached:
                payload = dict(cached["payload"])
                payload["items"] = [dict(x) for x in payload.get("items", [])[:max_items]]
                payload["stale"] = True
                payload["error"] = err_text
                payload["cached"] = True
                payload["age"] = int(now - cached["ts"])
                return payload
            payload = {
                "ok": False, "connected": True, "account": account, "items": [],
                "error": err_text, "ts": int(now),
            }
    _WORLD_DATA_CACHE[kind] = {"ts": now, "payload": payload}
    out = dict(payload)
    out["items"] = [dict(x) for x in payload.get("items", [])[:max_items]]
    out["cached"] = False
    out["age"] = 0
    return out


@app.get("/api/world/gmail")
async def world_gmail(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return await _world_google("gmail", 8)


@app.get("/api/world/calendar")
async def world_calendar(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return await _world_google("calendar", 8)


@app.get("/api/world/system")
def world_system(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    data = _SYSTEM_CACHE.get("data")
    age_raw = time.time() - float(_SYSTEM_CACHE.get("ts") or 0)
    if not data or age_raw > _SYSTEM_REFRESH_SECONDS * 3:
        try:
            data = _refresh_system_cache()
        except Exception as exc:
            if not data:
                return {"ok": False, "error": str(exc)[:200]}
    age = max(0, int(time.time() - float(_SYSTEM_CACHE.get("ts") or time.time())))
    return {"ok": True, "cached": True, "age": age,
            "refreshed_at": int(_SYSTEM_CACHE.get("ts") or 0), **data}


@app.get("/api/skills")
def skills(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """The editable skillset.md, split into sections for the Skills node."""
    gated(token)
    try:
        text = (Path(__file__).resolve().parent.parent / "skillset.md").read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    sections: list[dict[str, str]] = []
    title = "Overview"
    body: list[str] = []
    for line in text.splitlines():
        if line.startswith("## "):
            if body:
                sections.append({"title": title, "body": "\n".join(body).strip()})
            title = line[3:].strip()
            body = []
        elif line.startswith("# "):
            continue
        else:
            body.append(line)
    if body:
        sections.append({"title": title, "body": "\n".join(body).strip()})
    return {"ok": True, "sections": [s for s in sections if s["body"]]}


import uuid
_VISUAL_JOBS: dict[str, dict[str, Any]] = {}
_VISUAL_QUEUE: asyncio.Queue[dict[str, str]] | None = None
_VISUAL_WORKER_STARTED = False
_VISUAL_EPOCH = 0

class VisualIn(BaseModel):
    prompt: str = ""
    reset: bool = False
    job_id: str = ""
    visual_id: str = ""


def _visual_manifest_path() -> Path:
    return config.VISUALS / "manifest.json"


def _visual_load_manifest() -> list[dict[str, Any]]:
    p = _visual_manifest_path()
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _visual_save_manifest(items: list[dict[str, Any]]) -> None:
    _visual_manifest_path().write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def _visual_next_id() -> str:
    return uuid.uuid4().hex[:12]


def _visual_file_path(item_id: str) -> Path:
    return config.VISUALS / f"{item_id}.html"


def _visual_gallery_with_html() -> list[dict[str, Any]]:
    """Manifest items plus their HTML, for Vega to reason about and edit."""
    out: list[dict[str, Any]] = []
    for it in _visual_load_manifest():
        item = dict(it)
        fp = config.VISUALS / (it.get("file") or "")
        try:
            item["html"] = fp.read_text(encoding="utf-8", errors="replace") if fp.exists() else ""
        except Exception:
            item["html"] = ""
        out.append(item)
    return out


def _cleanup_visual_jobs() -> None:
    now = time.time()
    stale = [k for k, v in _VISUAL_JOBS.items() if now - float(v.get("ts", now)) > 7200]
    for k in stale:
        _VISUAL_JOBS.pop(k, None)


async def _run_visual_generation(prompt: str, selected_id: str = "") -> dict[str, Any]:
    """Run Vega for one request and persist the result in the visual gallery."""
    gallery = _visual_gallery_with_html()
    result = await agent.visual_generate(prompt, reset=False, gallery=gallery, selected_id=selected_id)
    if not result.get("ok"):
        return {"ok": False, "status": "error",
                "error": result.get("error") or "Visual generation failed.", "prompt": prompt}
    html = str(result.get("html") or "")
    mode = str(result.get("mode") or "new")
    target_id = str(result.get("target_id") or "")
    items = _visual_load_manifest()
    existing = {str(it.get("id")): it for it in items}
    if mode == "load":
        if target_id not in existing:
            return {"ok": False, "status": "error", "error": "That visual was not found.", "prompt": prompt}
        item = existing[target_id]
        if not html:
            fp = config.VISUALS / (item.get("file") or f"{target_id}.html")
            try:
                html = fp.read_text(encoding="utf-8", errors="replace") if fp.exists() else ""
            except Exception:
                html = ""
        if not html:
            return {"ok": False, "status": "error", "error": "That visual has no saved HTML.", "prompt": prompt}
        db.log_event("visual.load", {"prompt": str(item.get("prompt") or prompt)[:300], "id": target_id})
        return {"ok": True, "status": "done", "html": html,
                "prompt": str(item.get("prompt") or prompt),
                "session_id": result.get("session_id", ""), "engine": "vega",
                "mode": "load", "ts": time.time(), "item_id": target_id}
    if mode == "edit" and target_id in existing:
        item_id = target_id
        _visual_file_path(item_id).write_text(html, encoding="utf-8", errors="replace")
        item = existing[item_id]
        item["origin_prompt"] = item.get("origin_prompt") or item.get("prompt", "")
        item["prompt"] = prompt
        item["revision"] = int(item.get("revision") or 1) + 1
        item["updated_at"] = int(time.time())
    else:
        mode = "new"
        item_id = _visual_next_id()
        _visual_file_path(item_id).write_text(html, encoding="utf-8", errors="replace")
        item = {"id": item_id, "prompt": prompt, "file": f"{item_id}.html",
                "created_at": int(time.time()), "revision": 1}
        items.append(item)
    _visual_save_manifest(items)
    db.log_event("visual.make", {"prompt": prompt[:300], "session_id": result.get("session_id", ""),
                                 "id": item_id, "mode": mode})
    return {"ok": True, "status": "done", "html": html, "prompt": prompt,
            "session_id": result.get("session_id", ""), "engine": "vega",
            "mode": mode, "ts": time.time(), "item_id": item_id}


async def enqueue_visual_job(prompt: str, selected_id: str = "") -> str:
    """Queue a visual generation/load using the shared gallery worker."""
    _cleanup_visual_jobs()
    _ensure_visual_worker()
    job_id = uuid.uuid4().hex[:12]
    _VISUAL_JOBS[job_id] = {"ok": True, "status": "queued", "prompt": prompt,
                            "visual_id": selected_id, "ts": time.time()}
    assert _VISUAL_QUEUE is not None
    await _VISUAL_QUEUE.put({"job_id": job_id, "prompt": prompt,
                             "selected_id": selected_id, "epoch": str(_VISUAL_EPOCH)})
    return job_id


async def _visual_worker() -> None:
    global _VISUAL_QUEUE
    assert _VISUAL_QUEUE is not None
    while True:
        job = await _VISUAL_QUEUE.get()
        job_id = job["job_id"]
        prompt = job["prompt"]
        selected_id = str(job.get("selected_id") or "")
        try:
            _VISUAL_JOBS[job_id] = {"ok": True, "status": "running", "prompt": prompt, "ts": time.time()}
            result = await _run_visual_generation(prompt, selected_id)
            if int(job.get("epoch", 0)) != _VISUAL_EPOCH:
                # Gallery was discarded while this was generating; throw the result away.
                _VISUAL_JOBS[job_id] = {"ok": False, "status": "error", "error": "Discarded.", "prompt": prompt, "ts": time.time()}
            elif not result.get("ok"):
                _VISUAL_JOBS[job_id] = {"ok": False, "status": "error",
                                        "error": result.get("error") or "Visual generation failed.",
                                        "prompt": prompt, "ts": time.time()}
            else:
                _VISUAL_JOBS[job_id] = result
        except Exception as exc:
            _VISUAL_JOBS[job_id] = {"ok": False, "status": "error", "error": str(exc), "prompt": prompt, "ts": time.time()}
        finally:
            _VISUAL_QUEUE.task_done()


def _ensure_visual_worker() -> None:
    global _VISUAL_QUEUE, _VISUAL_WORKER_STARTED
    if _VISUAL_QUEUE is None:
        _VISUAL_QUEUE = asyncio.Queue()
    if not _VISUAL_WORKER_STARTED:
        _VISUAL_WORKER_STARTED = True
        asyncio.create_task(_visual_worker())


@app.post("/api/visual")
async def visual(body: VisualIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """Generate/update a Three.js visual via OpenCode (async queued job)."""
    gated(token)
    prompt = (body.prompt or "").strip()
    if body.reset:
        # Discard: clear visuals folder/files and reset session state.
        global _VISUAL_EPOCH
        _VISUAL_EPOCH += 1
        items = _visual_load_manifest()
        for it in items:
            try:
                fp = config.VISUALS / (it.get("file") or "")
                if fp.exists() and fp.parent == config.VISUALS:
                    fp.unlink()
            except Exception:
                pass
        try:
            _visual_save_manifest([])
        except Exception:
            pass
        # also remove any stray html files in visuals dir
        try:
            for p in config.VISUALS.glob("*.html"):
                p.unlink()
        except Exception:
            pass
        # Drop queued jobs so nothing regenerates into the cleared gallery.
        if _VISUAL_QUEUE is not None:
            while not _VISUAL_QUEUE.empty():
                try:
                    pending = _VISUAL_QUEUE.get_nowait()
                    _VISUAL_JOBS[pending.get("job_id", "")] = {
                        "ok": False, "status": "error", "error": "Discarded.",
                        "prompt": pending.get("prompt", ""), "ts": time.time()}
                    _VISUAL_QUEUE.task_done()
                except Exception:
                    break
        _VISUAL_JOBS.clear()
        sid = agent.reset_visual_session()
        db.log_event("visual.reset", {"session_id": sid})
        return {"ok": True, "reset": True, "session_id": sid, "html": "", "prompt": prompt, "items": []}
    if not prompt:
        raise HTTPException(400, "Describe what to visualise.")
    _cleanup_visual_jobs()
    _ensure_visual_worker()
    job_id = (body.job_id or "").strip() or uuid.uuid4().hex[:12]
    selected_id = (body.visual_id or "").strip()
    _VISUAL_JOBS[job_id] = {"ok": True, "status": "queued", "prompt": prompt, "visual_id": selected_id, "ts": time.time()}
    assert _VISUAL_QUEUE is not None
    await _VISUAL_QUEUE.put({"job_id": job_id, "prompt": prompt, "selected_id": selected_id, "epoch": str(_VISUAL_EPOCH)})
    qpos = max(0, _VISUAL_QUEUE.qsize())
    return {"ok": True, "status": "queued", "job_id": job_id, "prompt": prompt, "queue_position": qpos}


@app.get("/api/visual/status")
async def visual_status(job_id: str, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    job = _VISUAL_JOBS.get((job_id or "").strip())
    if not job:
        raise HTTPException(404, "Visual job not found.")
    return job


@app.get("/api/visual/list")
async def visual_list(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    items = _visual_load_manifest()
    out = []
    for it in items:
        item = dict(it)
        fp = config.VISUALS / (it.get("file") or "")
        if fp.exists():
            try:
                item["html"] = fp.read_text(encoding="utf-8", errors="replace")
            except Exception:
                item["html"] = ""
        else:
            item["html"] = ""
        out.append(item)
    return {"ok": True, "items": out}


@app.get("/api/awareness")
def awareness(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """Compact ambient state for the awareness toggle."""
    gated(token)
    info: dict[str, Any] = {
        "ok": True,
        "time": time.strftime("%H:%M"),
        "date": time.strftime("%a %d %b"),
        "os": platform.system(),
        "machine": platform.machine(),
        "cwd": os.getcwd(),
        "opencode": bool(shutil.which("opencode")),
    }
    try:
        total, used, free = shutil.disk_usage(str(Path.home()))
        info["disk_free_gb"] = round(free / 1e9, 1)
    except Exception:
        pass
    try:
        import psutil  # optional

        info["cpu"] = psutil.cpu_percent(interval=0.05)
        info["memory"] = psutil.virtual_memory().percent
    except Exception:
        pass
    return info


@app.get("/api/greeting/startup")
async def greeting_startup(
    name: str = "",
    weather_temp: float | None = None,
    weather_code: int | None = None,
    token: str = Header("", alias="X-Pixi-Token"),
) -> dict[str, Any]:
    """Fast startup briefing for the manager voice (local workers, no LLM)."""
    gated(token)
    manager_id = agent.manager_persona_id()
    with db.connect() as conn:
        row = conn.execute("select * from personas where id=?", (manager_id,)).fetchone()
    persona = dict(row) if row else {}
    snap = _SYSTEM_CACHE.get("data")
    age_raw = time.time() - float(_SYSTEM_CACHE.get("ts") or 0)
    if not snap or age_raw > _SYSTEM_REFRESH_SECONDS * 3:
        try:
            snap = await asyncio.to_thread(_refresh_system_cache)
        except Exception:
            snap = snap or {}
    greet_name = (name or "").strip() or db.get_setting("user_name", "")
    brief = await startup_brief.build_briefing(
        persona=persona,
        greet_name=greet_name,
        weather_temp=weather_temp,
        weather_code=weather_code,
        snapshot=snap,
    )
    log.info(
        "startup greeting: manager=%s voice=%s style=%s chars=%d",
        brief.get("manager_id"), brief.get("voice_id"), brief.get("style"), len(brief.get("text") or ""),
    )
    return brief


# --------------------------------------------------------------------------- #
# voice identity
# --------------------------------------------------------------------------- #
@app.post("/api/voice/verify")
async def voice_verify(audio: UploadFile = File(...), token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    raw = await audio.read()
    import asyncio

    if verification.voice_replay_suspected(raw):
        return {"ok": False, "reason": "replay_suspected",
                "detail": "This recording was already used. Speak a fresh phrase to unlock.",
                "speaker": None, "score": None, "scores": [],
                "needs_setup": not voice.any_voice()}
    # Validate/normalize the upload before speaker scoring; silence rejection
    # is disabled here so the existing voiceprint check semantics are kept.
    prepared = await asyncio.to_thread(audio_mod.process_audio, raw, trim=False,
                                       require_speech=False)
    if not prepared.get("ok"):
        return {"ok": False, "reason": prepared.get("error") or "bad_audio",
                "speaker": None, "score": None, "scores": [],
                "needs_setup": not voice.any_voice()}
    result = await asyncio.to_thread(voice.verify, prepared.get("normalized_wav") or raw)
    result["needs_setup"] = not voice.any_voice()
    if result.get("ok"):
        verification.note_voice_sample(raw)
        stage = "full"
        result["token"] = issue_token(result.get("speaker") or "owner", stage)
        result["stage"] = stage
        result["strong_confirmation_required_for_high_risk"] = True
    return result


@app.post("/api/voice/calibrate")
async def voice_calibrate(audio: UploadFile = File(...)) -> dict[str, Any]:
    raw = await audio.read()
    return await __import__("asyncio").to_thread(voice.calibrate, raw)


@app.post("/api/voice/import")
def voice_import(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    # Reading a local folder is harmless and is needed from the lock screen to
    # discover a package dropped in after first run.
    imported = voice.import_packages()
    db.log_event("voice.import", imported)
    return {"ok": True, "imported": imported, "voices": [v["name"] for v in voice.enrolled()]}


@app.post("/api/voice/open-folder")
def voice_open_folder(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """Open the exact folder where the speaker package must be pasted."""
    gated(token)
    target = Path(config.VOICE_DIR)
    target.mkdir(parents=True, exist_ok=True)
    try:
        if platform.system() == "Windows":
            os.startfile(str(target))  # type: ignore[attr-defined]
        else:
            import subprocess
            subprocess.Popen(["open" if platform.system() == "Darwin" else "xdg-open", str(target)])
    except Exception as exc:
        raise HTTPException(400, f"Could not open the folder: {exc}")
    return {"ok": True, "path": str(target)}


@app.post("/api/voice/enroll")
async def voice_enroll(
    name: str = Form(...),
    files: list[UploadFile] = File(...),
    profile_id: str = Form(""),
    token: str = Header("", alias="X-Pixi-Token"),
) -> dict[str, Any]:
    # During the one-time "Confirm it's you" step the owner has no token yet.
    # Allow replacing an existing thin profile by its own name, nothing else.
    boost_ok = voice.needs_boost() and any(
        v["name"] == voice.slug_name(name) for v in voice.enrolled()
    )
    if not boost_ok:
        gated(token)
    raw = [await f.read() for f in files]
    if len(raw) < 2:
        raise HTTPException(400, "Record at least 2 samples (3â€“5 is best).")
    try:
        result = await __import__("asyncio").to_thread(
            voice.enroll, name, raw, 16, profile_id or None
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, **result}


@app.delete("/api/voice/{profile_id}")
def voice_delete(profile_id: str, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    model_path = ""
    with db.connect() as conn:
        row = conn.execute("select path from voice_models where profile_id=? limit 1", (profile_id,)).fetchone()
        if row:
            model_path = row["path"] or ""
        conn.execute("delete from voice_models where profile_id=?", (profile_id,))
        cur = conn.execute("delete from profiles where id=? and kind='voice'", (profile_id,))
        if cur.rowcount == 0:
            raise HTTPException(404, "Voice profile not found.")
    if model_path:
        try:
            p = Path(model_path).resolve()
            root = config.VOICE_DIR.resolve()
            if root in p.parents:
                if p.is_file():
                    p.unlink()
                mdir = p.parent
                meta = mdir.parent / "model_meta.json"
                if meta.is_file():
                    meta.unlink()
                samples = mdir.parent / "samples"
                if samples.is_dir():
                    __import__("shutil").rmtree(samples, ignore_errors=True)
                for d in (mdir, mdir.parent):
                    try:
                        if d != root and d.is_dir() and not any(d.iterdir()):
                            d.rmdir()
                    except OSError:
                        pass
        except OSError:
            pass
    db.log_event("voice.delete", {"profile_id": profile_id})
    return {"ok": True}


class RenameIn(BaseModel):
    name: str = ""


@app.post("/api/voice/{profile_id}/rename")
def voice_rename(profile_id: str, body: RenameIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "Name is required.")
    with db.connect() as conn:
        cur = conn.execute("update profiles set name=? where id=? and kind='voice'", (name, profile_id))
        if cur.rowcount == 0:
            raise HTTPException(404, "Voice profile not found.")
    db.log_event("voice.rename", {"profile_id": profile_id, "name": name})
    return {"ok": True, "name": name}


# --------------------------------------------------------------------------- #
# face identity
# --------------------------------------------------------------------------- #
@app.post("/api/face/models")
def face_models() -> dict[str, Any]:
    try:
        return {"ok": True, **face.ensure_models()}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "ready": False}


@app.post("/api/face/enroll")
async def face_enroll(
    name: str = Form(...),
    files: list[UploadFile] = File(...),
    profile_id: str = Form(""),
    token: str = Header("", alias="X-Pixi-Token"),
) -> dict[str, Any]:
    gated(token)
    raw = [await f.read() for f in files]
    try:
        result = await __import__("asyncio").to_thread(
            face.enroll, name, raw, profile_id or None
        )
    except Exception as exc:
        raise HTTPException(400, str(exc))
    return result


@app.delete("/api/face/{profile_id}")
def face_delete(profile_id: str, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    with db.connect() as conn:
        conn.execute("delete from face_templates where profile_id=?", (profile_id,))
        cur = conn.execute("delete from profiles where id=? and kind='face'", (profile_id,))
        if cur.rowcount == 0:
            raise HTTPException(404, "Face profile not found.")
    db.log_event("face.delete", {"profile_id": profile_id})
    return {"ok": True}


@app.post("/api/face/{profile_id}/rename")
def face_rename(profile_id: str, body: RenameIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, "Name is required.")
    with db.connect() as conn:
        cur = conn.execute("update profiles set name=? where id=? and kind='face'", (name, profile_id))
        if cur.rowcount == 0:
            raise HTTPException(404, "Face profile not found.")
    db.log_event("face.rename", {"profile_id": profile_id, "name": name})
    return {"ok": True, "name": name}


@app.post("/api/profile/face")
async def profile_face(
    files: list[UploadFile] = File(...),
    token: str = Header("", alias="X-Pixi-Token"),
) -> dict[str, Any]:
    """Capture reference photos now; enroll now if face models are present.

    This is deliberately non-blocking for onboarding: the photos are saved under
    data/uploads/face so face recognition can be enrolled later from Settings
    even if the ONNX models have not been downloaded yet.
    """
    gated(token)
    raw = [await f.read() for f in files if f.filename]
    if not raw:
        raise HTTPException(400, "No photos received.")
    dest = Path(config.UPLOADS) / "face"
    dest.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for i, blob in enumerate(raw[:6]):
        (dest / f"{stamp}-{i}.jpg").write_bytes(blob)
    name = db.get_setting("user_name", "").strip() or "owner"
    enrolled = False
    detail = None
    if face.models_ready() and len(raw) >= 2:
        try:
            face.enroll(name, raw[:3])
            enrolled = True
        except Exception as exc:
            detail = str(exc)
    db.log_event("profile.face", {"photos": len(raw), "enrolled": enrolled})
    return {"ok": True, "saved": len(raw), "enrolled": enrolled,
            "models_ready": face.models_ready(), "detail": detail, "folder": str(dest)}


@app.post("/api/face/verify")
async def face_verify(image: UploadFile = File(...), token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    raw = await image.read()
    result = await __import__("asyncio").to_thread(face.verify, raw)
    if result.get("ok"):
        result["token"] = issue_token(result.get("name") or "owner")
        result["stage"] = "full"
    return result


@app.get("/api/avatars")
def list_avatars() -> dict[str, Any]:
    """Avatar gallery: only characters that actually exist as personas."""
    with db.connect() as conn:
        persona_ids = {r["id"] for r in conn.execute("select id from personas").fetchall()}
    items = []
    if config.AVATARS.exists():
        for d in sorted(config.AVATARS.iterdir()):
            if not d.is_dir() or d.name not in persona_ids:
                continue
            face = d / "images" / "face.webp"
            avatar = d / "images" / "avatar.webp"
            img = face if face.exists() else avatar
            if img.exists():
                items.append({"id": d.name, "name": d.name.replace('-', ' ').title(), "url": f"/api/characters/{d.name}/images/{img.name}"})
    return {"ok": True, "avatars": items}


@app.post("/api/avatar/stylize")
async def stylize_avatar(image: UploadFile = File(...), token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """Turn an uploaded photo into a cute 2D game-style avatar (WEBP)."""
    gated(token)
    raw = await image.read()
    if not raw:
        raise HTTPException(400, "No image received.")
    try:
        out_name = await __import__("asyncio").to_thread(_stylize_avatar_bytes, raw)
    except Exception as exc:
        raise HTTPException(400, f"Could not stylize image: {exc}")
    return {"ok": True, "url": f"/static/avatars/custom/{out_name}", "avatar_img": f"/static/avatars/custom/{out_name}"}


def _stylize_avatar_bytes(raw: bytes) -> str:
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps
    import io

    img = Image.open(io.BytesIO(raw)).convert("RGBA")
    # center crop square
    w, h = img.size
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 4
    img = img.crop((left, top, left + side, top + side)).resize((256, 256), Image.Resampling.LANCZOS)

    # soft face-friendly preprocessing
    img = ImageEnhance.Color(img).enhance(1.15)
    img = ImageEnhance.Contrast(img).enhance(1.1)
    img = img.filter(ImageFilter.SMOOTH)

    # pixelate
    small = img.resize((32, 32), Image.Resampling.BILINEAR)
    # posterize / limited palette feel
    small = ImageEnhance.Contrast(small).enhance(1.25)
    small = small.convert("P", palette=Image.Palette.ADAPTIVE, colors=32).convert("RGBA")

    # upscale crisp
    pix = small.resize((256, 256), Image.Resampling.NEAREST)

    # circular mask + background
    mask = Image.new("L", (256, 256), 0)
    md = ImageDraw.Draw(mask)
    md.ellipse((8, 8, 247, 247), fill=255)
    bg = Image.new("RGBA", (256, 256), (10, 26, 38, 255))
    gd = ImageDraw.Draw(bg)
    gd.ellipse((8, 8, 247, 247), fill=(18, 52, 72, 255))
    gd.ellipse((18, 18, 238, 210), fill=(30, 78, 102, 255))
    bg.paste(pix, (0, 0), mask)

    # outline
    ring = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    rd = ImageDraw.Draw(ring)
    rd.ellipse((8, 8, 247, 247), outline=(90, 230, 255, 220), width=4)
    rd.ellipse((14, 14, 241, 241), outline=(34, 211, 238, 90), width=2)
    out = Image.alpha_composite(bg, ring)

    out_dir = Path(config.ROOT) / "static" / "avatars" / "custom"
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"avatar-{int(time.time() * 1000)}.webp"
    out.save(out_dir / name, "WEBP", quality=90, method=6)
    return name


# --------------------------------------------------------------------------- #
# personas
# --------------------------------------------------------------------------- #
class PersonaIn(BaseModel):
    name: str = ""
    role: str = ""
    tagline: str = ""
    system_prompt: str = ""
    voice: str = ""
    voice_id: str = ""
    voice_tone: str = ""
    voice_pitch: float | None = None
    gender: str = ""
    language: str = "auto"
    avatar: str = ""
    avatar_img: str = ""
    color: str = "#7dd3fc"
    skillset: str = ""
    monitor_enabled: bool = False
    monitor_interval_min: int = 30
    monitor_prompt: str = ""


def _clean_voice_tone(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    from . import voice_dsp
    return voice_dsp.normalize_tone(raw)


def _clean_voice_pitch(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    raw = str(value).strip()
    if raw == "":
        return None
    try:
        number = float(raw)
    except ValueError:
        return None
    from . import voice_dsp
    return max(voice_dsp.PITCH_MIN_HZ, min(voice_dsp.PITCH_MAX_HZ, number))


def _materialize_voice_shaping(voice_id: Any, tone: Any,
                               pitch: Any) -> tuple[str, float]:
    """Resolve blank tone/null pitch to the selected voice's defaults."""
    from . import voice_dsp
    return voice_dsp.materialize_shaping(
        voice_id,
        _clean_voice_tone(tone),
        _clean_voice_pitch(pitch),
    )


def _with_manager_flag(row: dict[str, Any]) -> dict[str, Any]:
    row["is_manager"] = bool(str(row.get("id") or "") == agent.manager_persona_id())
    return row


@app.get("/api/personas")
def list_personas() -> list[dict[str, Any]]:
    with db.connect() as conn:
        rows = conn.execute("select * from personas order by is_active desc, created_at").fetchall()
    return [_with_manager_flag(dict(r)) for r in rows]


@app.get("/api/personas/{persona_id}")
def get_persona(persona_id: str) -> dict[str, Any]:
    with db.connect() as conn:
        row = conn.execute("select * from personas where id=?", (persona_id,)).fetchone()
    if not row:
        raise HTTPException(404, "No such persona.")
    return _with_manager_flag(dict(row))


@app.post("/api/personas")
def create_persona(body: PersonaIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    pid = db.uid()
    ts = db.now()
    monitor_enabled = 1 if body.monitor_enabled else 0
    monitor_interval = max(1, min(24 * 60, int(body.monitor_interval_min or 30)))
    monitor_prompt = (body.monitor_prompt or "").strip()
    voice_tone, voice_pitch = _materialize_voice_shaping(
        body.voice_id, body.voice_tone, body.voice_pitch
    )
    name = (body.name or "New character").strip()
    role = (body.role or "").strip()
    tagline = (body.tagline or "").strip()
    if monitor_enabled:
        name = "System Monitor"
        role = role or "System monitor"
        tagline = tagline or "Watches for critical issues and alerts the manager."
    with db.connect() as conn:
        conn.execute(
            """insert into personas(id,name,role,tagline,system_prompt,voice,voice_id,voice_tone,voice_pitch,gender,language,avatar,avatar_img,color,skillset,monitor_enabled,monitor_interval_min,monitor_prompt,monitor_last_run,is_active,created_at,updated_at)
               values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (pid, name, role, tagline, body.system_prompt,
             body.voice, body.voice_id, voice_tone, voice_pitch,
             (body.gender or "").strip().lower(), body.language,
             (body.avatar or (name or "A")[:1]).upper(),
             body.avatar_img, body.color, body.skillset, monitor_enabled, monitor_interval, monitor_prompt, 0, 0, ts, ts),
        )
    agent.sync_persona_session_files(pid, clear_session=False, stop_running=False)
    created = get_persona(pid)
    try:
        from . import personaplex
        personaplex.sync_persona(created)
    except Exception:
        pass
    return created


@app.put("/api/personas/{persona_id}")
def update_persona(persona_id: str, body: PersonaIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    monitor_enabled = 1 if body.monitor_enabled else 0
    monitor_interval = max(1, min(24 * 60, int(body.monitor_interval_min or 30)))
    monitor_prompt = (body.monitor_prompt or "").strip()
    voice_tone, voice_pitch = _materialize_voice_shaping(
        body.voice_id, body.voice_tone, body.voice_pitch
    )
    name = (body.name or "").strip()
    role = (body.role or "").strip()
    tagline = (body.tagline or "").strip()
    if monitor_enabled:
        name = "System Monitor"
        role = role or "System monitor"
        tagline = tagline or "Watches for critical issues and alerts the manager."
    with db.connect() as conn:
        conn.execute(
            """update personas set name=?, role=?, tagline=?, system_prompt=?, voice=?, voice_id=?, voice_tone=?, voice_pitch=?, gender=?,
               language=?, avatar=?, avatar_img=?, color=?, skillset=?, monitor_enabled=?, monitor_interval_min=?, monitor_prompt=?, updated_at=? where id=?""",
            (name, role, tagline, body.system_prompt, body.voice, body.voice_id,
             voice_tone, voice_pitch,
             (body.gender or "").strip().lower(),
             body.language, (body.avatar or (name or "A")[:1]).upper(), body.avatar_img, body.color, body.skillset,
             monitor_enabled, monitor_interval, monitor_prompt, db.now(), persona_id),
        )
    # Update rules/context files and reset stored session IDs so next run uses fresh session + new rules.
    agent.sync_persona_session_files(persona_id, clear_session=True, stop_running=False)
    updated = get_persona(persona_id)
    try:
        from . import personaplex
        personaplex.sync_persona(updated)
    except Exception:
        pass
    return updated


@app.delete("/api/personas/{persona_id}")
def delete_persona(persona_id: str, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    runtime = agent.clear_character_runtime(persona_id)
    with db.connect() as conn:
        conn.execute("delete from personas where id=? and is_active=0", (persona_id,))
        if (db.get_setting("manager_persona_id", "") or "") == persona_id:
            db.set_setting(conn, "manager_persona_id", "")
        conn.commit()
    try:
        from . import personaplex
        personaplex.delete_persona_profile(persona_id)
    except Exception:
        pass
    return {"ok": True, "runtime": runtime}


@app.post("/api/personas/{persona_id}/activate")
def activate_persona(persona_id: str, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    with db.connect() as conn:
        conn.execute("update personas set is_active=0")
        conn.execute("update personas set is_active=1 where id=?", (persona_id,))
    return {"ok": True, "active": persona_id}


@app.post("/api/personas/{persona_id}/manager")
def set_manager_persona(persona_id: str, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """Choose which character is the manager that directs tasks to everyone else."""
    gated(token)
    with db.connect() as conn:
        row = conn.execute("select id, name from personas where id=?", (persona_id,)).fetchone()
        if not row:
            raise HTTPException(404, "No such persona.")
        db.set_setting(conn, "manager_persona_id", persona_id)
        conn.commit()
    db.log_event("character.manager", {"persona_id": persona_id, "name": row["name"]})
    return {"ok": True, "manager_persona_id": persona_id}


@app.get("/api/tasks")
def get_tasks(persona_id: str | None = None, active_only: bool = False, limit: int = 80,
              token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return {"ok": True, "tasks": agent.list_tasks(persona_id, active_only, limit),
            "busy": {pid: agent.is_character_busy(pid) for pid in
                     [str(p.get("id")) for p in agent.all_personas()]}}


class FollowupIn(BaseModel):
    persona_id: str
    text: str
    requested_by: str = "User"


@app.post("/api/tasks/followup")
async def task_followup(body: FollowupIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return await agent.add_task_followup(body.persona_id, body.text, body.requested_by or "User")


# --------------------------------------------------------------------------- #
# chat
# --------------------------------------------------------------------------- #
class ChatIn(BaseModel):
    text: str = ""
    persona_id: str | None = None
    lang: str = "auto"
    allow_tools: bool = True
    voice_mood: dict[str, Any] | None = None
    route: str = ""
    attachments: list[dict[str, Any]] = []

class RouteIn(BaseModel):
    text: str
    allow_tools: bool = True
    voice_mood: dict[str, Any] | None = None


@app.post("/api/route")
async def route_message(body: RouteIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    text = (body.text or "").strip()
    if not text:
        return {"ok": True, "route": "chat"}
    route = await agent.decide_route(text)
    classification = orchestrator.classify_request(text)
    return {
        "ok": True,
        "route": route,
        "category": orchestrator.ROUTE_TO_CATEGORY.get(route, classification.get("category", "conversation")),
        "confidence": classification.get("confidence", 0.0),
        "reasoning_tier": orchestrator.select_reasoning(
            text, classification.get("category", "conversation"),
            needs_clarification=bool(classification.get("needs_clarification")),
        ).get("tier", "light"),
        "needs_clarification": bool(classification.get("needs_clarification")),
    }


class OrchestratorCancelIn(BaseModel):
    task_id: str
    reason: str = "Cancelled by user."


@app.get("/api/orchestrator/tasks")
async def orchestrator_tasks(limit: int = 50, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return {"ok": True, "tasks": orchestrator.list_tasks(limit)}


@app.post("/api/orchestrator/cancel")
async def orchestrator_cancel(body: OrchestratorCancelIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return orchestrator.cancel_task(body.task_id, body.reason)


@app.post("/api/chat/attach")
async def chat_attach(file: UploadFile = File(...), token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """Upload an image or document (PNG/JPG/JPEG/WEBP/GIF/BMP/TIFF, PDF, DOCX, DOC,
    XLSX, PPTX, RTF, TXT, CSV, JSON, code, etc.) for multimodal VLM chat."""
    gated(token)
    import base64
    import io
    import xml.etree.ElementTree as ET
    import zipfile

    raw = await file.read()
    if not raw:
        raise HTTPException(400, "Empty file.")
    if len(raw) > 25 * 1024 * 1024:
        raise HTTPException(400, "File exceeds 25 MB limit.")
    orig_name = Path(file.filename or "attachment").name
    ext = Path(orig_name).suffix.lower()
    ctype = (file.content_type or "").lower()
    aid = uuid.uuid4().hex[:12]
    safe_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", orig_name).strip("_") or f"file{ext}"
    config.UPLOADS.mkdir(parents=True, exist_ok=True)
    saved_path = config.UPLOADS / f"{aid}_{safe_name}"
    saved_path.write_bytes(raw)

    image_exts = {".png", ".jpg", ".jpeg", ".jfif", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".ico", ".avif", ".heic"}
    is_image = (ctype.startswith("image/") and ext != ".svg") or ext in image_exts
    if is_image:
        data_url = ""
        out_mime = "image/jpeg"
        try:
            from PIL import Image
            img = Image.open(io.BytesIO(raw))
            if img.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", img.size, (255, 255, 255))
                if img.mode == "P":
                    img = img.convert("RGBA")
                bg.paste(img, mask=img.split()[-1] if "A" in img.mode else None)
                img = bg
            else:
                img = img.convert("RGB")
            img.thumbnail((1280, 1280))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=84, optimize=True)
            data_url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception:
            out_mime = ctype if ctype.startswith("image/") else (f"image/{ext.lstrip('.')}" if ext else "image/png")
            data_url = f"data:{out_mime};base64," + base64.b64encode(raw).decode("ascii")
        return {
            "ok": True,
            "attachment": {
                "id": aid,
                "name": orig_name,
                "kind": "image",
                "mime": out_mime,
                "size": len(raw),
                "path": str(saved_path),
                "data_url": data_url,
            },
        }

    # Document text extraction (PDF, DOCX, DOC, XLSX, PPTX, RTF, SVG, plain text / code)
    text_excerpt = ""
    page_images: list[str] = []
    if ext == ".pdf":
        try:
            import fitz  # PyMuPDF
            doc = fitz.open(stream=raw, filetype="pdf")
            chunks = [page.get_text("text") for page in doc[:12]]
            text_excerpt = "\n\n".join(c.strip() for c in chunks if c.strip())
            if not text_excerpt:
                for page in doc[:2]:
                    pix = page.get_pixmap(dpi=130)
                    page_images.append("data:image/png;base64," + base64.b64encode(pix.tobytes("png")).decode("ascii"))
        except Exception:
            try:
                from pypdf import PdfReader
                reader = PdfReader(io.BytesIO(raw))
                chunks = [(p.extract_text() or "").strip() for p in reader.pages[:12]]
                text_excerpt = "\n\n".join(c for c in chunks if c)
            except Exception:
                text_excerpt = "(PDF uploaded; install pypdf or pymupdf for full text extraction.)"
    elif ext == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                xml_bytes = zf.read("word/document.xml")
            root = ET.fromstring(xml_bytes)
            paras = ["".join(p.itertext()).strip() for p in root.iter() if p.tag.split("}")[-1] == "p"]
            text_excerpt = "\n".join(p for p in paras if p)
        except Exception as exc:
            text_excerpt = f"(Could not extract DOCX text: {exc})"
    elif ext == ".doc":
        # Legacy binary .doc: extract readable Unicode / ASCII text runs cleanly
        try:
            u16 = raw.decode("utf-16-le", errors="ignore")
            runs_u16 = [m.group(0).strip() for m in re.finditer(r"[\x20-\x7E\r\n\t]{12,}", u16)]
            asc = raw.decode("latin-1", errors="ignore")
            runs_asc = [m.group(0).strip() for m in re.finditer(r"[\x20-\x7E\r\n\t]{12,}", asc)]
            best = runs_u16 if sum(len(x) for x in runs_u16) >= sum(len(x) for x in runs_asc) else runs_asc
            text_excerpt = "\n".join(best)[:16000]
        except Exception as exc:
            text_excerpt = f"(Could not extract DOC text: {exc})"
    elif ext in (".xlsx", ".xlsm"):
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                shared: list[str] = []
                if "xl/sharedStrings.xml" in zf.namelist():
                    sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    shared = ["".join(si.itertext()) for si in sroot.iter() if si.tag.split("}")[-1] == "si"]
                lines: list[str] = []
                sheets = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
                for sname in sheets[:4]:
                    sh = ET.fromstring(zf.read(sname))
                    lines.append(f"[{Path(sname).stem}]")
                    for row in sh.iter():
                        if row.tag.split("}")[-1] != "row":
                            continue
                        vals = []
                        for c in row:
                            if c.tag.split("}")[-1] != "c":
                                continue
                            t = c.attrib.get("t", "")
                            v_el = next((ch for ch in c if ch.tag.split("}")[-1] == "v"), None)
                            if v_el is None or v_el.text is None:
                                vals.append("")
                            elif t == "s" and v_el.text.isdigit() and int(v_el.text) < len(shared):
                                vals.append(shared[int(v_el.text)])
                            else:
                                vals.append(v_el.text)
                        if any(vals):
                            lines.append(" | ".join(vals))
                text_excerpt = "\n".join(lines)[:16000]
        except Exception as exc:
            text_excerpt = f"(Could not extract XLSX text: {exc})"
    elif ext == ".pptx":
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                slides = sorted(n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml"))
                out_slides: list[str] = []
                for idx, sname in enumerate(slides[:20], 1):
                    sroot = ET.fromstring(zf.read(sname))
                    texts = [el.text.strip() for el in sroot.iter() if el.tag.split("}")[-1] == "t" and el.text and el.text.strip()]
                    if texts:
                        out_slides.append(f"Slide {idx}: " + " ".join(texts))
                text_excerpt = "\n\n".join(out_slides)[:16000]
        except Exception as exc:
            text_excerpt = f"(Could not extract PPTX text: {exc})"
    elif ext == ".rtf":
        try:
            txt = raw.decode("latin-1", errors="ignore")
            txt = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", txt)
            txt = re.sub(r"[{}]", "", txt)
            text_excerpt = re.sub(r"\s+", " ", txt).strip()[:16000]
        except Exception:
            text_excerpt = raw.decode("utf-8", errors="replace")[:16000]
    else:
        try:
            text_excerpt = raw.decode("utf-8", errors="replace")
        except Exception:
            text_excerpt = ""

    return {
        "ok": True,
        "attachment": {
            "id": aid,
            "name": orig_name,
            "kind": "doc",
            "mime": ctype or "text/plain",
            "size": len(raw),
            "path": str(saved_path),
            "text_excerpt": text_excerpt[:16000],
            "page_images": page_images[:2],
        },
    }


@app.post("/api/chat")
async def chat(body: ChatIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    msg_text = (body.text or "").strip()
    if not msg_text and not body.attachments:
        raise HTTPException(400, "Empty message.")
    if not msg_text:
        msg_text = "Please analyze the attached file(s)."
    text_mood = mood.analyze_text(msg_text)
    voice_mood = body.voice_mood or mood.get_last_voice()
    current = mood.fuse(text_mood, voice_mood)
    try:
        result = await agent.respond(msg_text, body.persona_id, body.lang,
                                     body.allow_tools, current, route=body.route,
                                     attachments=body.attachments)
    except Exception as e:
        import traceback
        traceback.print_exc()
        return {"ok": False, "error": str(e), "mood": current}
    mood.set_last(current)
    payload: dict[str, Any] = {"ok": True, "mood": current, **result}
    try:
        reply_text = str(result.get("reply") or "")
        if reply_text.strip():
            planned = speech.plan_speech(
                reply_text,
                voice_id=(result.get("persona") or {}).get("voice_id"),
                persona=result.get("persona"),
                lang=body.lang or "auto",
                mood=current,
                style="",
            )
            payload["speech"] = {
                "meta": planned["meta"],
                "chunks": planned["chunk_meta"],
            }
    except Exception:
        log.debug("speech plan metadata failed", exc_info=True)
    return payload


class MoodIn(BaseModel):
    text: str = ""


@app.post("/api/mood")
async def analyze_mood(body: MoodIn) -> dict[str, Any]:
    """Local text mood check - useful for UI and for debugging the detector."""
    text_mood = mood.analyze_text(body.text)
    current = mood.fuse(text_mood, mood.get_last_voice())
    return {"ok": True, "mood": current}


class VoiceChatIn(BaseModel):
    persona_id: str | None = None
    lang: str = "auto"


@app.post("/api/chat/voice")
async def chat_voice(
    audio: UploadFile = File(...),
    persona_id: str = Form(""),
    lang: str = Form("auto"),
    browser_text: str = Form(""),
    browser_confidence: str = Form(""),
    token: str = Header("", alias="X-Pixi-Token"),
) -> dict[str, Any]:
    """Verify the speaker, then return a transcript for the verified clip.

    Order is fixed: receive audio -> validate/normalize + VAD -> verify speaker
    -> analyze mood -> transcribe.  A voice clip alone can never reach the
    agent without passing the voiceprint gate, and uncertain transcripts of
    potentially dangerous commands are flagged for confirmation/repeat.
    """
    raw = await audio.read()
    import asyncio

    if verification.voice_replay_suspected(raw):
        return {"ok": False, "reason": "replay_suspected",
                "detail": "This recording was already used. Speak a fresh phrase.",
                "speaker": None, "scores": [],
                "audio": audio_mod.audio_metadata({})}
    prepared = await asyncio.to_thread(audio_mod.process_audio, raw)
    if not prepared.get("ok"):
        return {"ok": False, "reason": prepared.get("error") or "bad_audio",
                "speaker": None, "scores": [],
                "detail": prepared.get("message", ""),
                "audio": audio_mod.audio_metadata(prepared)}
    verify_wav = prepared.get("normalized_wav") or raw
    check = await asyncio.to_thread(voice.verify, verify_wav)
    if not check.get("ok"):
        return {"ok": False, "reason": "not_recognised", "speaker": None,
                "scores": check.get("scores", []),
                "audio": audio_mod.audio_metadata(prepared)}
    tone_wav = prepared.get("wav") or verify_wav
    tone = await asyncio.to_thread(mood.analyze_audio, tone_wav)
    mood.set_last_voice(tone)
    text_mood = mood.fuse({}, tone)
    transcription = await _transcribe_voice_detailed(
        verify_wav, lang, prepared=prepared, browser_text=browser_text,
        browser_confidence=_parse_confidence(browser_confidence),
        vocabulary=_transcription_vocabulary(),
    )
    text = str(transcription.get("text") or "").strip()
    stt_error = str(transcription.get("error") or "")
    guard = _voice_command_guard(text, transcription, prepared)
    response: dict[str, Any] = {
        "ok": True,
        "speaker": check.get("speaker"),
        "score": check.get("score"),
        "mood": text_mood,
        "voice_tone": tone,
        "text": text,
        "stt_error": stt_error,
        "transcription": transcription,
        "audio": audio_mod.audio_metadata(prepared),
        "needs_confirmation": bool(guard.get("required")),
    }
    if guard.get("required"):
        response["confirm_prompt"] = guard.get("prompt", "")
        response["confirmation"] = guard
    return response


def _parse_confidence(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        conf = float(value)
    except (TypeError, ValueError):
        return None
    if not (0.0 <= conf <= 1.0):
        return None
    return round(conf, 4)


_DEFAULT_CONTEXT_TERMS = (
    "PIXI", "OpenCode", "Chrome", "Edge", "Firefox", "Spotify", "WhatsApp",
    "Telegram", "Discord", "YouTube", "Gmail", "Google Calendar", "VS Code",
    "PowerShell", "Python", "JavaScript", "TypeScript", "FastAPI", "SQLite",
    "Electron", "Freefall", "Silero", "Groq", "Whisper",
)


def _transcription_vocabulary() -> list[str]:
    """Optional contextual vocabulary: PIXI, personas, apps, tech, user terms."""
    terms: list[str] = list(stt.DEFAULT_VOCABULARY)
    terms.extend(_DEFAULT_CONTEXT_TERMS)
    terms.extend(getattr(config, "STT_VOCABULARY", []) or [])
    try:
        raw = db.get_setting("stt_vocabulary", "") or ""
        terms.extend([t.strip() for t in str(raw).split(",") if t.strip()])
    except Exception:
        pass
    try:
        with db.connect() as conn:
            rows = conn.execute("select name from personas").fetchall()
        terms.extend([str(r["name"]).strip() for r in rows if str(r["name"] or "").strip()])
    except Exception:
        pass
    out: list[str] = []
    seen: set[str] = set()
    for term in terms:
        key = str(term).strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append(str(term).strip())
    return out


_DANGEROUS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("destructive file/system", re.compile(
        r"\b(?:delete|remove|erase|wipe|destroy|overwrite|format|uninstall|"
        r"clear|empty|drop|truncate|rmdir|rm\s+-rf|del|rd|remove-item|"
        r"shutdown|shut\s+down|restart|reboot|kill|terminate)\b|"
        r"rm\s+-rf|remove-item|format\s+[a-z]:",
        re.IGNORECASE | re.UNICODE,
    )),
    ("send/external action", re.compile(
        r"\b(?:send|post|publish|tweet|email|forward|share)\b",
        re.IGNORECASE | re.UNICODE,
    )),
    ("payment/purchase", re.compile(
        r"\b(?:pay|payment|purchase|buy|order|transfer|checkout)\b",
        re.IGNORECASE | re.UNICODE,
    )),
)

_DANGEROUS_MULTILINGUAL = (
    "delete karo", "remove karo", "uninstall karo", "format karo",
    "hata do", "hatao", "mita do", "mitao", "delete kar do", "remove kar do",
    "band karo", "bhej do", "bhejo", "kharid", "payment karo",
    "Ø­Ø°Ù", "ÚˆÛŒÙ„ÛŒÙ¹", "Ù…Ù¹Ø§", "Ø¨Ú¾ÛŒØ¬", "à¤–à¤¤à¥à¤®", "à¤¹à¤Ÿà¤¾", "à¤®à¤¿à¤Ÿà¤¾", "à¤­à¥‡à¤œ",
)


def _detect_dangerous_command(text: str) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    for category, pattern in _DANGEROUS_PATTERNS:
        if pattern.search(raw):
            return category
    low = raw.lower()
    for phrase in _DANGEROUS_MULTILINGUAL:
        if phrase in low:
            return "potentially dangerous"
    return ""


def _uncertainty_reasons(text: str, transcription: dict[str, Any],
                         audio_result: dict[str, Any] | None = None) -> list[str]:
    reasons: list[str] = []
    conf = transcription.get("confidence")
    threshold = float(getattr(config, "STT_CONFIDENCE_THRESHOLD", 0.6) or 0.6)
    if conf is not None:
        try:
            if float(conf) < threshold:
                reasons.append("low_confidence")
        except (TypeError, ValueError):
            pass
    stripped = str(text or "").strip()
    if not stripped:
        reasons.append("empty_transcript")
    elif not re.search(r"[A-Za-z0-9\u0600-\u06FF\u0900-\u097F]", stripped):
        reasons.append("unclear_transcript")
    tokens = re.findall(r"[\w']+", stripped, flags=re.UNICODE)
    if len(tokens) >= 4:
        unique = len({t.lower() for t in tokens})
        if unique / len(tokens) < 0.35:
            reasons.append("repetitive_transcript")
    if audio_result:
        vad = audio_result.get("vad") or {}
        ratio = vad.get("speech_ratio")
        if isinstance(ratio, (int, float)) and ratio < 0.02:
            reasons.append("low_speech_activity")
    return reasons


def _voice_command_guard(text: str, transcription: dict[str, Any],
                         audio_result: dict[str, Any] | None = None) -> dict[str, Any]:
    """Require confirmation/repeat only for uncertain dangerous commands."""
    category = _detect_dangerous_command(text)
    if not category:
        return {"required": False, "dangerous": False, "reasons": []}
    reasons = _uncertainty_reasons(text, transcription, audio_result)
    # The existing Google Web Speech backend exposes no confidence value.  Do
    # not invent one: treat an unconfirmed dangerous command as uncertain and
    # ask the user to repeat/confirm instead of silently executing it.
    if transcription.get("confidence") is None:
        reasons.append("confidence_unavailable")
    reasons = list(dict.fromkeys(reasons))
    if not reasons:
        return {"required": False, "dangerous": True, "category": category, "reasons": []}
    heard = str(text or "").strip()
    prompt = (
        f'I heard "{heard}", which sounds like a {category} command, but I am not '
        "fully sure the transcription is accurate. Please repeat it or confirm the "
        "exact target before I do anything."
    )
    return {
        "required": True,
        "dangerous": True,
        "category": category,
        "reasons": reasons,
        "prompt": prompt,
    }


async def _transcribe_voice_detailed(raw: bytes, lang: str = "auto", *,
                                     prepared: dict[str, Any] | None = None,
                                     browser_text: str = "",
                                     browser_confidence: float | None = None,
                                     vocabulary: list[str] | None = None) -> dict[str, Any]:
    """Transcribe a verified clip and return text plus provenance metadata."""
    import asyncio

    started = time.perf_counter()
    requested = str(lang or "auto").strip().lower().replace("_", "-") or "auto"
    vocab = vocabulary if vocabulary is not None else _transcription_vocabulary()
    meta: dict[str, Any] = {
        "text": "",
        "requested_language": requested,
        "detected_language": None if requested == "auto" else requested,
        "language": None if requested == "auto" else requested,
        "locale": None,
        "provider": str(getattr(config, "STT_PROVIDER", "google_web_speech") or "google_web_speech"),
        "model": str(getattr(config, "STT_MODEL", "google-web-speech") or "google-web-speech"),
        "processing_ms": 0.0,
        "confidence": None,
        "error": "",
    }

    def done(error: str = "") -> dict[str, Any]:
        meta["error"] = error
        meta["processing_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
        return meta

    if prepared is None and raw:
        prepared = await asyncio.to_thread(audio_mod.process_audio, raw)
    if prepared is not None and not prepared.get("ok"):
        return done(str(prepared.get("error") or "bad_audio"))

    btext = str(browser_text or "").strip()
    if btext:
        meta.update({
            "text": stt.normalize_with_vocabulary(btext, vocab),
            "provider": "browser_web_speech",
            "model": "browser-speech-recognition",
            "confidence": browser_confidence,
        })
        return done("")

    wav = (prepared or {}).get("wav") or (prepared or {}).get("normalized_wav") or raw
    if not wav:
        return done("empty_audio")
    result = await asyncio.to_thread(stt.transcribe_google_detailed, wav, lang, vocab)
    return result


async def _transcribe_voice(raw: bytes, lang: str = "auto") -> tuple[str, str]:
    """Transcribe a voice clip with Google Web Speech.

    Returns ``(text, error)``.  An empty error means success.  Audio is
    validated/normalized and trimmed before transcription.
    """
    import asyncio

    if not raw:
        return "", "empty_audio"
    prepared = await asyncio.to_thread(audio_mod.process_audio, raw)
    if not prepared.get("ok"):
        return "", str(prepared.get("error") or "bad_audio")
    wav = prepared.get("wav") or prepared.get("normalized_wav") or raw
    text, error = await asyncio.to_thread(stt.transcribe_google, wav, lang)
    if text:
        text = stt.normalize_with_vocabulary(text, _transcription_vocabulary())
    return text, error


# --------------------------------------------------------------------------- #
# neural character voices (Edge TTS; falls back to browser TTS in the UI)
# --------------------------------------------------------------------------- #
# TTS orchestration (providers, per-persona profiles, mood, caching, streaming)
# lives in speech.py.  These names remain as compatibility delegations.
TTS_PROFILES = speech.VOICE_PROFILES


def _speech_text(text: str) -> str:
    """Normalize names/terms for clearer TTS pronunciation without changing UI text."""
    return speech.normalize_pronunciation(text)


def _run_powershell_encoded(script: str, timeout: float = 25.0) -> str:
    return speech._run_powershell_encoded(script, timeout=timeout)


def _list_laptop_voices() -> list[dict[str, Any]]:
    return speech.list_laptop_voices()


def _laptop_voices(force: bool = False) -> list[dict[str, Any]]:
    return speech.laptop_voices(force=force)


def _render_sapi_wav(text: str, voice_name: str, out: Path, rate: str = "+0%",
                     pitch: str = "+0Hz", tone: str = "natural") -> None:
    return speech.render_sapi_wav(text, voice_name, out, rate=rate, pitch=pitch, tone=tone)


def _speech_persona(persona_id: str | None) -> dict[str, Any] | None:
    pid = (persona_id or "").strip()
    if not pid:
        return None
    try:
        with db.connect() as conn:
            row = conn.execute("select * from personas where id = ? limit 1", (pid,)).fetchone()
        if row:
            return dict(row)
    except Exception:
        log.debug("speech persona lookup failed", exc_info=True)
    return None


@app.get("/api/voices")
def list_voices(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """All speech voices installed on this laptop."""
    voices = _laptop_voices()
    return {"ok": True, "voices": voices, "count": len(voices)}


@app.get("/api/speech/profiles")
def speech_profiles() -> dict[str, Any]:
    """Available persona voice profiles and TTS provider status (no secrets)."""
    from . import voice_dsp
    profiles = {
        key: speech.public_profile(speech.voice_profile(key))
        for key in speech.VOICE_PROFILES
    }
    return {
        "ok": True,
        "default_language": getattr(config, "TTS_DEFAULT_LANGUAGE", "en"),
        "providers": speech.provider_status(),
        "profiles": profiles,
        "tones": voice_dsp.TONE_OPTIONS,
        "presets": voice_dsp.VOICE_PRESETS,
        "pitch_range": {
            "min": voice_dsp.PITCH_MIN_HZ,
            "max": voice_dsp.PITCH_MAX_HZ,
            "default": 0,
            "unit": "Hz",
        },
    }


class TTSIn(BaseModel):
    text: str
    voice_id: str = "pixi"
    lang: str = "auto"
    persona_id: str | None = None
    mood: str | dict[str, Any] | None = None
    style: str = ""
    tone: str = ""
    pitch: str = ""


class SpeechIn(BaseModel):
    text: str
    voice_id: str | None = None
    lang: str = "auto"
    persona_id: str | None = None
    mood: str | dict[str, Any] | None = None
    style: str = ""
    tone: str = ""
    pitch: str = ""
    max_chars: int | None = None
    beat_chars: int | None = None


@app.post("/api/tts")
async def tts(body: TTSIn) -> FileResponse:
    """Render one short reply with a character voice, cached on disk.

    Fast path: Edge neural TTS. Optional Fish Audio only when a key is set.
    Installed Windows SAPI voices are rendered locally.
    """
    if not (body.text or "").strip():
        raise HTTPException(400, "Empty text.")
    persona = _speech_persona(body.persona_id)
    voice_id = (body.voice_id or "").strip() or (persona or {}).get("voice_id") or "pixi"
    try:
        result = await speech.synthesize(
            body.text,
            voice_id=voice_id,
            persona=persona,
            lang=body.lang or "auto",
            mood=body.mood,
            style=body.style or "",
            tone=body.tone or "",
            pitch=body.pitch or "",
            max_chars=900,
        )
    except speech.SpeechError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    filename = "reply.wav" if str(result.get("mime", "")).endswith("wav") else "reply.mp3"
    return FileResponse(
        result["path"],
        media_type=result.get("mime") or "audio/mpeg",
        filename=filename,
        headers={
            "X-Pixi-TTS-Provider": str(result.get("provider") or ""),
            "X-Pixi-TTS-Cached": "1" if result.get("cached") else "0",
        },
    )


@app.post("/api/speech/plan")
async def speech_plan(body: SpeechIn) -> dict[str, Any]:
    """Return cleaned text, ordered sentence chunks and playback metadata."""
    if not (body.text or "").strip():
        raise HTTPException(400, "Empty text.")
    persona = _speech_persona(body.persona_id)
    voice_id = (body.voice_id or "").strip() or (persona or {}).get("voice_id") or None
    return speech.plan_speech(
        body.text,
        voice_id=voice_id,
        persona=persona,
        lang=body.lang or "auto",
        mood=body.mood,
        style=body.style or "",
        tone=body.tone or "",
        pitch=body.pitch or "",
        max_chars=body.max_chars,
        beat_chars=body.beat_chars,
    )


@app.post("/api/speech/stream")
async def speech_stream(body: SpeechIn, request: Request) -> Response:
    """Stream sentence-level audio chunks as NDJSON frames.

    The first audio chunk is emitted as soon as it is rendered; subsequent
    chunks are generated while earlier ones play.  When the client aborts
    (barge-in / new request), generation stops at the next chunk boundary.
    """
    if not (body.text or "").strip():
        raise HTTPException(400, "Empty text.")
    persona = _speech_persona(body.persona_id)
    voice_id = (body.voice_id or "").strip() or (persona or {}).get("voice_id") or None

    async def _frames():
        try:
            async for frame in speech.stream_speech(
                body.text,
                voice_id=voice_id,
                persona=persona,
                lang=body.lang or "auto",
                mood=body.mood,
                style=body.style or "",
                tone=body.tone or "",
                pitch=body.pitch or "",
                max_chars=body.max_chars,
                beat_chars=body.beat_chars,
                is_disconnected=request.is_disconnected,
            ):
                yield json.dumps(frame, ensure_ascii=False) + "\n"
        except speech.SpeechError as exc:
            yield json.dumps({
                "type": "error", "ok": False, "error": str(exc), "code": exc.code,
                "status": exc.status, "fallback": "browser",
            }, ensure_ascii=False) + "\n"
        except Exception as exc:  # never drop the connection without a frame
            log.warning("speech stream failed: %s", exc)
            yield json.dumps({
                "type": "error", "ok": False, "error": str(exc), "code": "tts_error",
                "status": 502, "fallback": "browser",
            }, ensure_ascii=False) + "\n"

    from fastapi.responses import StreamingResponse

    return StreamingResponse(
        _frames(),
        media_type="application/x-ndjson",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


# --------------------------------------------------------------------------- #
# memory
# --------------------------------------------------------------------------- #
@app.get("/api/history")
def get_history(persona_id: str | None = None, limit: int = 40,
                token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return {"ok": True, "messages": memory.history(persona_id, min(limit, 200))}


@app.get("/api/memory")
def get_memory(persona_id: str | None = None, q: str = "", limit: int = 100,
               include_archived: bool = False, include_superseded: bool = False,
               category: str | None = None, kind: str | None = None,
               include_other_personas: bool = False, explain: bool = True,
               token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return {
        "ok": True,
        "memories": memory.list_memories(
            persona_id, q, min(limit, 300),
            include_archived=include_archived,
            include_superseded=include_superseded,
            category=category, kind=kind,
            include_other_personas=include_other_personas,
            explain=explain,
        ),
        "stats": memory.stats(),
        "embeddings": memory.embeddings_info(),
        "growth": memory.growth(persona_id),
        "calendar": {
            **memory.calendar_meta(),
            "connected": bool(google.connected()),
        },
    }


class MemoryIn(BaseModel):
    text: str
    persona_id: str | None = None
    kind: str = "fact"
    importance: float = 0.7
    category: str | None = None
    provenance: str | None = None
    confidence: float | None = None
    summary: str = ""
    tags: list[str] | None = None
    expires_at: int | None = None


@app.post("/api/memory")
def add_memory(body: MemoryIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    item = memory.remember(
        body.persona_id, body.text, body.kind, body.importance, source="user",
        tags=body.tags, category=body.category, provenance=body.provenance,
        confidence=body.confidence, summary=body.summary, expires_at=body.expires_at,
    )
    return {"ok": bool(item), "memory": item}


@app.get("/api/memory/recall")
def recall_memory(query: str = "", persona_id: str | None = None, limit: int = 8,
                  include_other_personas: bool | None = None,
                  include_superseded: bool = False,
                  category: str | None = None, kind: str | None = None,
                  explain: bool = True, touch: bool = False,
                  token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    rows = memory.recall(
        query, persona_id, max(1, min(limit, 50)),
        include_other_personas=include_other_personas,
        include_superseded=include_superseded,
        kind=kind, category=category, explain=explain, touch=touch,
    )
    return {"ok": True, "memories": rows, "count": len(rows)}


@app.get("/api/memory/similar")
def similar_memories(q: str = "", persona_id: str | None = None, limit: int = 5,
                     threshold: float | None = None,
                     token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    th = None if threshold is None else max(0.0, min(1.0, float(threshold)))
    rows = memory.find_similar(persona_id, q, max(1, min(limit, 50)), th)
    return {"ok": True, "memories": rows, "count": len(rows)}


@app.get("/api/memory/embeddings/status")
def memory_embeddings_status(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return {"ok": True, **memory.embeddings_info()}


class MemoryReindexIn(BaseModel):
    persona_id: str | None = None
    force: bool = False
    limit: int = 500


@app.post("/api/memory/embeddings/reindex")
def memory_embeddings_reindex(body: MemoryReindexIn | None = None,
                              token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    body = body or MemoryReindexIn()
    return memory.reindex_embeddings(body.persona_id, force=bool(body.force),
                                     limit=max(1, min(body.limit, 2000)))


class IntentionIn(BaseModel):
    text: str
    persona_id: str | None = None
    due_at: int | None = None


class IntentionResolveIn(BaseModel):
    status: str = "done"


@app.get("/api/memory/intentions")
def get_intentions(persona_id: str | None = None, status: str = "open",
                   limit: int = 100,
                   token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return {"ok": True, "intentions": memory.list_intentions(persona_id, status, max(1, min(limit, 300)))}


@app.post("/api/memory/intentions")
def add_intention_endpoint(body: IntentionIn,
                           token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    item = memory.add_intention(body.persona_id, body.text, body.due_at)
    return {"ok": bool(item), "intention": item}


@app.post("/api/memory/intentions/{intention_id}/resolve")
def resolve_intention_endpoint(intention_id: int, body: IntentionResolveIn | None = None,
                               token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    item = memory.resolve_intention(intention_id, body.status if body else "done")
    if not item:
        raise HTTPException(404, "Intention not found")
    return {"ok": True, "intention": item}


@app.post("/api/memory/chunk")
async def chunk_memory(
    persona_id: str | None = None,
    keep_last: int = 40,
    refresh_sessions: bool = True,
    token: str = Header("", alias="X-Pixi-Token"),
) -> dict[str, Any]:
    gated(token)
    result = await memory.chunk(persona_id, keep_last)
    if refresh_sessions:
        # Build context/rules .md files from previous sessions, then start fresh opencode sessions.
        result["sessions"] = agent.refresh_opencode_sessions(clear_existing=True)
    return result


class MemoryCalendarSyncIn(BaseModel):
    persona_id: str | None = None
    days_ahead: int = 30


class MemoryReflectIn(BaseModel):
    persona_id: str | None = None
    use_llm: bool = True


@app.get("/api/memory/growth")
def memory_growth(persona_id: str | None = None,
                  token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return {"ok": True, "growth": memory.growth(persona_id),
            "calendar": {**memory.calendar_meta(), "connected": bool(google.connected())}}


@app.post("/api/memory/calendar/sync")
async def memory_calendar_sync(body: MemoryCalendarSyncIn | None = None,
                               token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    b = body or MemoryCalendarSyncIn()
    res = await memory.sync_calendar(
        b.persona_id, days_ahead=max(1, min(int(b.days_ahead or 30), 90))
    )
    return res


@app.post("/api/memory/reflect")
async def memory_reflect(body: MemoryReflectIn | None = None,
                         token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    b = body or MemoryReflectIn()
    return await memory.reflect(b.persona_id, use_llm=bool(b.use_llm))


class MemoryUpdateIn(BaseModel):
    text: str | None = None
    summary: str | None = None
    importance: float | None = None
    confidence: float | None = None
    category: str | None = None
    kind: str | None = None
    provenance: str | None = None
    expires_at: int | None = None
    archived: bool | None = None


class MemoryImportanceIn(BaseModel):
    delta: float | None = None
    value: float | None = None


class MemoryArchiveIn(BaseModel):
    reason: str = ""


@app.get("/api/memory/{mem_id}")
def get_memory_item(mem_id: int, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    item = memory.get_memory(mem_id)
    if not item:
        raise HTTPException(404, "Memory not found")
    return {"ok": True, "memory": item}


@app.patch("/api/memory/{mem_id}")
@app.put("/api/memory/{mem_id}")
def update_memory(mem_id: int, body: MemoryUpdateIn,
                  token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    updated = memory.update_memory(
        mem_id, text=body.text, summary=body.summary, importance=body.importance,
        confidence=body.confidence, category=body.category, kind=body.kind,
        provenance=body.provenance, expires_at=body.expires_at, archived=body.archived,
    )
    if not updated:
        raise HTTPException(404, "Memory not found")
    return {"ok": True, "memory": memory.get_memory(mem_id)}


@app.post("/api/memory/{mem_id}/archive")
def archive_memory(mem_id: int, body: MemoryArchiveIn | None = None,
                   token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    if not memory.archive_memory(mem_id, body.reason if body else ""):
        raise HTTPException(404, "Memory not found")
    return {"ok": True, "id": mem_id, "archived": True}


@app.post("/api/memory/{mem_id}/importance")
def adjust_memory_importance(mem_id: int, body: MemoryImportanceIn,
                             token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    if body.value is not None:
        current = memory.get_memory(mem_id)
        if not current:
            raise HTTPException(404, "Memory not found")
        delta = float(body.value) - float(current["importance"])
    elif body.delta is not None:
        delta = float(body.delta)
    else:
        raise HTTPException(400, "Provide 'delta' or 'value'.")
    new_importance = memory.adjust_importance(mem_id, delta)
    if new_importance is None:
        raise HTTPException(404, "Memory not found")
    return {"ok": True, "id": mem_id, "importance": new_importance}


@app.delete("/api/memory/{mem_id}")
def delete_memory(mem_id: int, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    with db.connect() as conn:
        conn.execute("delete from memories where id=?", (mem_id,))
    return {"ok": True}


@app.get("/api/tools/runs")
def tool_runs(limit: int = 40, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    with db.connect() as conn:
        rows = conn.execute(
            "select id, request_id, tool, args, decision, permission, risk, "
            "approval_id, approval_status, status, verification_status, output, "
            "error, created_at, started_at, finished_at "
            "from tool_runs order by id desc limit ?",
            (min(limit, 200),),
        ).fetchall()
    return {"ok": True, "runs": [dict(r) for r in rows]}


# --------------------------------------------------------------------------- #
# approvals
# --------------------------------------------------------------------------- #
class ApprovalIn(BaseModel):
    approved: bool
    confirmation: str = ""


@app.post("/api/approvals/{approval_id}")
async def decide_approval(approval_id: str, body: ApprovalIn,
                          token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    ok = tools.resolve_approval(approval_id, body.approved, confirmation=body.confirmation)
    if not ok and body.approved:
        with db.connect() as conn:
            row = conn.execute(
                "select risk, status, expires_at from approvals where id=?",
                (approval_id,),
            ).fetchone()
        if not row:
            return {"ok": False, "approved": False, "error": "Approval request not found or already resolved."}
        if row["status"] == "expired" or (row["expires_at"] and int(row["expires_at"]) < db.now()):
            return {"ok": False, "approved": False, "expired": True,
                    "error": "Approval request expired. Re-run the action to request a new approval."}
        if row["status"] == "pending" and verification.policy.is_high_risk(row["risk"]):
            return {"ok": False, "approved": False, "confirmation_required": True,
                    "error": verification.confirmation_hint(approval_id, row["risk"]) or
                             "Stronger confirmation is required for this high-risk action."}
        return {"ok": False, "approved": False, "error": "Approval request could not be resolved."}
    if ok:
        await events.broadcast({"type": "approval.resolved", "id": approval_id,
                                "approved": body.approved})
    return {"ok": ok, "approved": bool(body.approved) if ok else False}


# --------------------------------------------------------------------------- #
# settings
# --------------------------------------------------------------------------- #
class SettingsIn(BaseModel):
    user_name: str | None = None
    user_gender: str | None = None
    user_language: str | None = None
    groq_api_key: str | None = None
    groq_model: str | None = None
    xai_api_key: str | None = None
    xai_model: str | None = None
    voice_threshold: float | None = None
    face_threshold: float | None = None
    face_required: bool | None = None
    app_lock: bool | None = None
    pin: str | None = None
    monitor_enabled: bool | None = None
    monitor_interval_sec: int | None = None
    monitor_calendar_lookahead_min: int | None = None
    monitor_quiet_start: str | None = None
    monitor_quiet_end: str | None = None
    monitor_autonomy_level: int | None = None
    monitor_project_paths: str | list[str] | None = None
    monitor_approved_actions: str | list[str] | None = None
    monitor_git_fetch: bool | None = None
    monitor_git_fetch_interval_sec: int | None = None
    monitor_github_repos: str | list[str] | None = None
    github_token: str | None = None


@app.post("/api/settings")
def save_settings(body: SettingsIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    with db.connect() as conn:
        if body.user_name is not None:
            db.set_setting(conn, "user_name", body.user_name.strip())
        if body.user_gender is not None:
            db.set_setting(conn, "user_gender", body.user_gender.strip() or "prefer_not_to_say")
        if body.user_language is not None:
            db.set_setting(conn, "user_language", body.user_language.strip() or "auto")
        if body.groq_api_key is not None and body.groq_api_key.strip():
            db.set_setting(conn, "groq_api_key", body.groq_api_key.strip())
        if body.groq_model is not None:
            db.set_setting(conn, "groq_model", body.groq_model.strip())
        # backward compat
        if body.xai_api_key is not None and body.xai_api_key.strip():
            db.set_setting(conn, "xai_api_key", body.xai_api_key.strip())
        if body.xai_model is not None:
            db.set_setting(conn, "xai_model", body.xai_model.strip())
        if body.voice_threshold is not None:
            db.set_setting(conn, "voice_threshold", str(body.voice_threshold))
        if body.face_threshold is not None:
            db.set_setting(conn, "face_threshold", str(body.face_threshold))
        if body.face_required is not None:
            db.set_setting(conn, "face_required", "1" if body.face_required else "0")
        if body.app_lock is not None:
            db.set_setting(conn, "app_lock", "1" if body.app_lock else "0")
        if body.pin is not None and body.pin.strip():
            db.set_setting(conn, "pin_hash", pin_digest(body.pin.strip()))
        if body.monitor_enabled is not None:
            db.set_setting(conn, "monitor_enabled", "1" if body.monitor_enabled else "0")
        if body.monitor_interval_sec is not None:
            db.set_setting(conn, "monitor_interval_sec",
                           str(max(5, min(86400, int(body.monitor_interval_sec)))))
        if body.monitor_calendar_lookahead_min is not None:
            db.set_setting(conn, "monitor_calendar_lookahead_min",
                           str(max(1, min(1440, int(body.monitor_calendar_lookahead_min)))))
        if body.monitor_quiet_start is not None:
            value = body.monitor_quiet_start.strip()
            if value and not re.match(r"^\d{1,2}:\d{2}$", value):
                raise HTTPException(400, "Quiet start must look like HH:MM.")
            db.set_setting(conn, "monitor_quiet_start", value)
        if body.monitor_quiet_end is not None:
            value = body.monitor_quiet_end.strip()
            if value and not re.match(r"^\d{1,2}:\d{2}$", value):
                raise HTTPException(400, "Quiet end must look like HH:MM.")
            db.set_setting(conn, "monitor_quiet_end", value)
        if body.monitor_autonomy_level is not None:
            db.set_setting(conn, "monitor_autonomy_level",
                           str(max(1, min(3, int(body.monitor_autonomy_level)))))
        if body.monitor_project_paths is not None:
            paths = monitor._parse_path_list(body.monitor_project_paths)
            if any(len(p) > 500 for p in paths):
                raise HTTPException(400, "Project paths are too long.")
            db.set_setting(conn, "monitor_project_paths", json.dumps(paths, ensure_ascii=False))
        if body.monitor_approved_actions is not None:
            actions = monitor.parse_approved_actions(body.monitor_approved_actions)
            db.set_setting(conn, "monitor_approved_actions", json.dumps(actions))
        if body.monitor_git_fetch is not None:
            db.set_setting(conn, "monitor_git_fetch", "1" if body.monitor_git_fetch else "0")
        if body.monitor_git_fetch_interval_sec is not None:
            db.set_setting(conn, "monitor_git_fetch_interval_sec",
                           str(max(60, min(86400, int(body.monitor_git_fetch_interval_sec)))))
        if body.monitor_github_repos is not None:
            repos = monitor._parse_github_repos(body.monitor_github_repos)
            db.set_setting(conn, "monitor_github_repos", json.dumps(repos))
        if body.github_token is not None and body.github_token.strip():
            db.set_setting(conn, "github_token", body.github_token.strip())
    if any(v is not None for v in (body.monitor_enabled, body.monitor_interval_sec,
                                   body.monitor_quiet_start, body.monitor_quiet_end,
                                   body.monitor_calendar_lookahead_min, body.monitor_autonomy_level,
                                   body.monitor_project_paths, body.monitor_approved_actions,
                                   body.monitor_git_fetch, body.monitor_github_repos,
                                   body.github_token)):
        try:
            monitor.wake()
        except Exception:
            pass
    db.log_event("settings.save", {"keys": [k for k, v in body.model_dump().items() if v is not None and k not in ("xai_api_key", "groq_api_key", "github_token", "google_client_secret", "fish_api_key")]})
    return {"ok": True}


@app.post("/api/settings/test")
async def test_key(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """Check opencode CLI availability (Groq is not used)."""
    gated(token)
    exe = shutil.which("opencode")
    model = (db.get_setting("opencode_model", "") or getattr(config, "OPENCODE_MODEL", "") or "opencode default").strip()
    if not exe:
        return {"ok": False, "model": model, "source": "opencode", "error": "opencode CLI not found on PATH."}
    try:
        proc = await asyncio.to_thread(subprocess.run, [exe, "--version"], capture_output=True, timeout=15,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        if proc.returncode == 0:
            return {"ok": True, "model": model, "source": "opencode", "version": out or err}
        return {"ok": False, "model": model, "source": "opencode", "error": err or out or f"exit {proc.returncode}"}
    except Exception as exc:
        return {"ok": False, "model": model, "source": "opencode", "error": str(exc)}


# --------------------------------------------------------------------------- #
# google account (calendar / gmail)
# --------------------------------------------------------------------------- #
class GoogleConfigIn(BaseModel):
    client_id: str | None = None
    client_secret: str | None = None


@app.get("/api/google/status")
def google_status(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return {"ok": True, **google.status()}


@app.get("/api/google/setup/status")
def google_setup_status(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    state_path = Path(config.ROOT) / "data" / "google_setup_state.json"
    if not state_path.exists():
        return {"ok": True, "status": "idle", "stage": "start", "message": "Not started.", "needs_user_action": False}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return {"ok": True, **(data if isinstance(data, dict) else {})}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/google/setup/start")
def google_setup_start(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    script = Path(config.ROOT) / "scripts" / "google_auto_setup.py"
    if not script.exists():
        raise HTTPException(404, "Setup script not found.")
    py = Path(config.ROOT) / ".venv" / "Scripts" / "python.exe"
    py = str(py if py.exists() else sys.executable)
    # Launch in a visible terminal so user can confirm Google steps.
    cmd = f"Set-Location -LiteralPath '{config.ROOT}'; & '{py}' 'scripts\\google_auto_setup.py'"
    subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-NoExit", "-Command", cmd], cwd=str(config.ROOT))
    return {"ok": True, "started": True}


@app.post("/api/google/config")
def google_config(body: GoogleConfigIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    with db.connect() as conn:
        if body.client_id is not None:
            db.set_setting(conn, "google_client_id", body.client_id.strip())
        if body.client_secret is not None:
            db.set_setting(conn, "google_client_secret", body.client_secret.strip())
    return {"ok": True, **google.status()}


@app.get("/api/google/connect")
def google_connect(token: str = Header("", alias="X-Pixi-Token")):
    gated(token)
    redirect_uri = f"http://{config.HOST}:{config.PORT}/api/google/callback"
    try:
        url = google.auth_url(redirect_uri)
    except Exception as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "url": url}


@app.get("/api/google/callback")
async def google_callback(code: str = "", error: str = ""):
    redirect_uri = f"http://{config.HOST}:{config.PORT}/api/google/callback"
    if error:
        return HTMLResponse(f"<html><body style='font-family:sans-serif;padding:40px'><h2>Google connection failed</h2><p>{html.escape(error)}</p><p>You can close this window.</p></body></html>")
    if not code:
        return HTMLResponse("<html><body style='font-family:sans-serif;padding:40px'><h2>Missing code</h2><p>You can close this window.</p></body></html>")
    try:
        res = await google.exchange_code(code, redirect_uri)
        email = html.escape(res.get('email') or 'Google account')
        return HTMLResponse(f"<html><body style='font-family:sans-serif;padding:40px'><h2>Google connected</h2><p>{email} is now connected to PIXI.</p><p>You can close this window and return to PIXI.</p></body></html>")
    except Exception as exc:
        return HTMLResponse(f"<html><body style='font-family:sans-serif;padding:40px'><h2>Google connection failed</h2><pre>{html.escape(str(exc))}</pre><p>You can close this window.</p></body></html>")


@app.post("/api/google/disconnect")
def google_disconnect(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    google.disconnect()
    return {"ok": True, **google.status()}


class MonitorIgnoreIn(BaseModel):
    persona_id: str = ""
    signature: str = ""


@app.post("/api/monitor/ignore")
def monitor_ignore(body: MonitorIgnoreIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    sig = (body.signature or "").strip()
    if not sig:
        raise HTTPException(400, "signature required")
    _monitor_ignore(sig)
    return {"ok": True, "signature": sig}


@app.get("/api/monitor/status")
def monitor_status(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return monitor.status()


@app.get("/api/monitor/notifications")
def monitor_notifications(status: str = "pending", limit: int = 50, source: str = "",
                          token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    items = monitor.list_notifications(status=status, limit=limit, source=source)
    return {"ok": True, "notifications": items, "pending": monitor.pending_count()}


@app.post("/api/monitor/notifications/{notification_id}/ack")
async def monitor_notification_ack(notification_id: str,
                                   token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    record = monitor.acknowledge_notification(notification_id)
    if not record:
        raise HTTPException(404, "Notification not found.")
    try:
        await events.broadcast({"type": "monitor.notification.updated", "notification": record})
    except Exception:
        pass
    return {"ok": True, "notification": record}


@app.post("/api/monitor/notifications/{notification_id}/dismiss")
async def monitor_notification_dismiss(notification_id: str,
                                       token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    record = monitor.dismiss_notification(notification_id)
    if not record:
        raise HTTPException(404, "Notification not found.")
    try:
        await events.broadcast({"type": "monitor.notification.updated", "notification": record})
    except Exception:
        pass
    return {"ok": True, "notification": record}


@app.post("/api/monitor/run")
async def monitor_run(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return await monitor.run_once()


@app.get("/api/google/events")
async def google_events(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    try:
        items = await google.list_upcoming_events(8)
        return {"ok": True, "items": items}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "items": []}


@app.get("/api/google/emails")
async def google_emails(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    try:
        items = await google.list_recent_emails(8)
        return {"ok": True, "items": items}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "items": []}


@app.get("/api/google/contacts")
async def google_contacts(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    try:
        items = await google.list_contacts()
        return {"ok": True, "items": items, "count": len(items)}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "items": []}


# --------------------------------------------------------------------------- #
# media player (system media sessions + Spotify Web API)
# --------------------------------------------------------------------------- #
class MediaControlIn(BaseModel):
    action: str
    scope: str = "auto"


class SpotifyConfigIn(BaseModel):
    client_id: str | None = None
    client_secret: str | None = None


class SpotifyPlayIn(BaseModel):
    context_uri: str = ""
    uris: list[str] | None = None
    offset_uri: str = ""
    position_ms: int = 0


def _spotify_redirect_uri() -> str:
    return f"http://{config.HOST}:{config.PORT}/api/spotify/callback"


@app.get("/api/media/now")
async def media_now(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    snap = await media.snapshot()
    sp = spotify.status()
    session = snap.get("session")
    if sp.get("connected"):
        web_play = await spotify.playback_summary()
        # A live SMTC session wins, except when it is only a paused session
        # while Spotify is actively playing through another route (browser).
        if web_play and (not session or not session.get("playing")):
            session = web_play
    return {
        "ok": True,
        "available": snap.get("available", False),
        "session": session,
        "sessions": snap.get("sessions") or [],
        "spotify": sp,
    }


@app.post("/api/media/control")
async def media_control(body: MediaControlIn,
                        token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    action = (body.action or "").strip().lower()
    scope = (body.scope or "auto").strip().lower()
    if scope not in ("auto", "spotify", "local"):
        scope = "auto"
    res = await media.control(action, scope=scope)
    if res.get("handled"):
        return {"ok": True, **res}
    if spotify.connected() and scope in ("auto", "spotify"):
        try:
            await spotify.control(action)
            return {"ok": True, "handled": True, "source": "web", "action": action}
        except Exception as exc:
            return {"ok": False, "handled": False, "error": str(exc)}
    return res


@app.get("/api/spotify/status")
def spotify_status(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return {"ok": True, **spotify.status()}


@app.post("/api/spotify/config")
def spotify_config(body: SpotifyConfigIn,
                   token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return {"ok": True, **spotify.save_config(body.client_id, body.client_secret)}


@app.get("/api/spotify/connect")
def spotify_connect(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    try:
        url = spotify.auth_url(_spotify_redirect_uri())
    except Exception as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "url": url, "redirect_uri": _spotify_redirect_uri()}


@app.get("/api/spotify/callback")
async def spotify_callback(code: str = "", state: str = "", error: str = ""):
    def page(title: str, message: str, ok: bool) -> HTMLResponse:
        accent = "#ffb454" if ok else "#ff6b8b"
        body = f"""<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#07131a;color:#e6f6fb;font-family:system-ui,Segoe UI,sans-serif}}
.card{{max-width:460px;padding:30px 34px;border-radius:16px;border:1px solid {accent}55;background:linear-gradient(160deg,#0c1d27,#081018);box-shadow:0 20px 60px #0008}}
h2{{margin:0 0 10px;color:{accent};letter-spacing:.08em;text-transform:uppercase;font-size:16px}}p{{margin:0;color:#9fc3d2;line-height:1.6;font-size:14px}}
button{{margin-top:18px;background:{accent}22;color:{accent};border:1px solid {accent}66;border-radius:9px;padding:8px 14px;cursor:pointer;font:inherit}}</style></head>
<body><div class="card"><h2>{html.escape(title)}</h2><p>{html.escape(message)}</p>
<button onclick="window.close()">Close this tab</button></div>
<script>setTimeout(function(){{try{{window.close()}}catch(e){{}}}}, 2200);</script></body></html>"""
        return HTMLResponse(body)

    if error:
        return page("Spotify connection failed", error, False)
    if not code:
        return page("Missing authorization code", "Spotify did not return an authorization code.", False)
    if not spotify.check_state(state):
        return page("Spotify connection failed", "The OAuth state did not match. Try connecting again from PIXI.", False)
    try:
        res = await spotify.exchange_code(code, _spotify_redirect_uri())
        user = res.get("user") or "Spotify account"
        return page("Spotify connected", f"{user} is now connected to PIXI. You can close this window.", True)
    except Exception as exc:
        return page("Spotify connection failed", str(exc), False)


@app.post("/api/spotify/disconnect")
def spotify_disconnect(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    spotify.disconnect()
    return {"ok": True, **spotify.status()}


@app.get("/api/spotify/playlists")
async def spotify_playlists(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    try:
        items = await spotify.playlists()
        return {"ok": True, "items": items}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "items": []}


@app.get("/api/spotify/playlist/{playlist_id}/tracks")
async def spotify_playlist_tracks(playlist_id: str,
                                  token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    try:
        data = await spotify.playlist_tracks(playlist_id)
        return {"ok": True, **data}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "tracks": []}


@app.post("/api/spotify/play")
async def spotify_play(body: SpotifyPlayIn,
                       token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    try:
        res = await spotify.play(
            context_uri=(body.context_uri or "").strip(),
            uris=body.uris,
            offset_uri=(body.offset_uri or "").strip(),
            position_ms=body.position_ms or 0,
        )
        return {"ok": True, **res}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/spotify/control")
async def spotify_control(body: MediaControlIn,
                          token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    action = (body.action or "").strip().lower()
    # Prefer the desktop app session when present (instant, works for free accounts).
    res = await media.control(action, scope="spotify")
    if res.get("handled"):
        return {"ok": True, **res}
    try:
        out = await spotify.control(action)
        return {"ok": True, "handled": True, "source": "web", **out}
    except Exception as exc:
        return {"ok": False, "handled": False, "error": str(exc)}


# --------------------------------------------------------------------------- #
# screenshots + misc
# --------------------------------------------------------------------------- #
@app.get("/api/screenshot/{name}")
def screenshot(name: str, token: str = Header("", alias="X-Pixi-Token"),
               t: str = "") -> FileResponse:
    gated(token or t)
    if not re.fullmatch(r"shot-\d{8}-\d{6}\.png", name):
        raise HTTPException(404, "Not found")
    p = SCREENSHOTS / name
    if not p.exists():
        raise HTTPException(404, "Not found")
    return FileResponse(p)


@app.post("/api/screenshot")
async def take_screenshot(token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    return await tools.execute("screenshot", {}, persona_id="", auto_approve=True)


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "app": "PIXI", "version": "9.1.0",
            "voice": voice.any_voice(), "face": face.any_face(),
            "key": grok.has_key()}


@app.websocket("/ws")
async def websocket(ws: WebSocket) -> None:
    await events.connect(ws)
    try:
        while True:
            raw = await ws.receive_text()
            if raw == "ping":
                await ws.send_text(json.dumps({"type": "pong"}))
    except Exception:
        pass
    finally:
        await events.disconnect(ws)


# --------------------------------------------------------------------------- #
# characters / sprites
# --------------------------------------------------------------------------- #
class CharacterCreateIn(BaseModel):
    name: str = ""
    type: str = "companion"
    looks: str = ""
    persona: str = ""
    role: str = ""
    tagline: str = ""
    skillset: str = ""
    gender: str = ""
    voice_id: str = "pixi"
    voice_tone: str = ""
    voice_pitch: float | None = None
    color: str = "#7dd3fc"
    hair_style: str = ""
    outfit: str = ""
    accessory: str = ""
    asset_id: str = ""


@app.post("/api/characters/create")
async def create_character(body: CharacterCreateIn, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    gated(token)
    brief = body.model_dump()
    brief["voice_tone"], brief["voice_pitch"] = _materialize_voice_shaping(
        brief.get("voice_id") or "pixi", brief.get("voice_tone"), brief.get("voice_pitch")
    )
    manifest = await characters.create_from_brief(brief)
    return {"ok": True, "character": manifest}


@app.post("/api/characters/photo")
async def create_character_from_photo(
    image: UploadFile = File(...),
    name: str = Form(""),
    persona_id: str = Form(""),
    role: str = Form(""),
    tagline: str = Form(""),
    persona: str = Form(""),
    looks: str = Form(""),
    skillset: str = Form(""),
    gender: str = Form(""),
    voice_id: str = Form(""),
    voice_tone: str = Form(""),
    voice_pitch: str = Form(""),
    color: str = Form(""),
    token: str = Header("", alias="X-Pixi-Token"),
) -> dict[str, Any]:
    """Extract key features from an uploaded photo and create the full 13-pose
    pixel-art character folder (avatar, face, poses, sheet) in the same style as
    every other character. When persona_id is given, that character is updated
    in place and its avatar is replaced with the new sprite."""
    gated(token)
    raw = await image.read()
    if not raw:
        raise HTTPException(400, "No image received.")
    if len(raw) > 12 * 1024 * 1024:
        raise HTTPException(400, "Image is too large (max 12 MB).")
    photos_dir = config.UPLOADS / "photos"
    photos_dir.mkdir(parents=True, exist_ok=True)
    # Keep the uploaded/captured reference photo untouched (no downscaling or
    # recompression) so the character's key features stay clear.
    orig_name = Path(image.filename or "").name
    suffix = Path(orig_name).suffix.lower()
    if suffix not in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"):
        suffix = ".png"
    photo_path = photos_dir / f"photo-{int(time.time())}-{os.urandom(4).hex()}{suffix}"
    try:
        from PIL import Image as _PILImage
        import io as _io
        with _PILImage.open(_io.BytesIO(raw)) as _im:
            _im.verify()
        _PILImage.open(_io.BytesIO(raw)).load()
        photo_path.write_bytes(raw)
    except Exception as exc:
        raise HTTPException(400, f"Could not read image: {exc}")

    brief: dict[str, Any] = {}
    existing = None
    pid = (persona_id or "").strip()
    if pid:
        with db.connect() as conn:
            existing = conn.execute("select * from personas where id=?", (pid,)).fetchone()
        if existing:
            brief = {
                "name": existing["name"], "type": "companion", "role": existing["role"],
                "tagline": existing["tagline"], "persona": existing["system_prompt"],
                "skillset": existing["skillset"], "voice_id": existing["voice_id"],
                "voice_tone": existing["voice_tone"] if "voice_tone" in existing.keys() else "",
                "voice_pitch": existing["voice_pitch"] if "voice_pitch" in existing.keys() else None,
                "color": existing["color"], "gender": existing["gender"] if "gender" in existing.keys() else "",
            }
        else:
            pid = ""
    for key, value in {
        "name": name, "role": role, "tagline": tagline, "persona": persona,
        "looks": looks, "skillset": skillset, "gender": gender, "voice_id": voice_id,
        "voice_tone": voice_tone, "voice_pitch": voice_pitch, "color": color,
    }.items():
        if (value or "").strip():
            brief[key] = value.strip()
    if not (voice_pitch or "").strip() and "voice_tone" in brief:
        # Form sends empty strings for unchanged fields; keep existing pitch.
        pass
    elif (voice_pitch or "").strip():
        parsed_pitch = _clean_voice_pitch(voice_pitch)
        if parsed_pitch is not None:
            brief["voice_pitch"] = parsed_pitch
    brief["voice_tone"], brief["voice_pitch"] = _materialize_voice_shaping(
        brief.get("voice_id") or "pixi", brief.get("voice_tone"), brief.get("voice_pitch")
    )

    try:
        manifest = await characters.create_from_photo(photo_path, brief, char_id=pid)
    except Exception as exc:
        log.exception("character photo creation failed")
        raise HTTPException(400, f"Could not create character: {exc}")

    if existing:
        # Keep the edited character's avatar/visual identity in sync with the new sprite.
        spec = manifest.get("spec") or {}
        new_color = spec.get("color") or manifest.get("color") or existing["color"]
        avatar = (manifest.get("name") or existing["name"] or "C")[:1].upper()
        avatar_img = manifest.get("avatar_img") or ""
        manifest["skillset"] = brief.get("skillset") or existing["skillset"] or ""
        new_gender = (brief.get("gender") or spec.get("gender") or "").strip().lower()
        new_tone = brief.get("voice_tone", manifest.get("voice_tone"))
        new_pitch = brief.get("voice_pitch", manifest.get("voice_pitch"))
        new_tone, new_pitch = _materialize_voice_shaping(
            brief.get("voice_id") or existing["voice_id"] or pid, new_tone, new_pitch
        )
        with db.connect() as conn:
            conn.execute(
                "update personas set avatar=?, avatar_img=?, color=?, gender=?, voice_tone=?, voice_pitch=?, updated_at=? where id=?",
                (avatar, avatar_img, new_color,
                 new_gender or (existing["gender"] if "gender" in existing.keys() else ""),
                 new_tone, new_pitch, db.now(), pid),
            )
        manifest["persona_id"] = pid
        manifest["voice_tone"] = new_tone
        manifest["voice_pitch"] = new_pitch
        if isinstance(spec, dict):
            spec["voice_tone"] = new_tone
            spec["voice_pitch"] = new_pitch
    return {"ok": True, "character": manifest, "avatar_img": manifest.get("avatar_img", ""),
            "avatar_face": manifest.get("avatar_face", ""), "url": manifest.get("avatar_img", ""),
            "asset_id": manifest.get("id", ""), "spec": manifest.get("spec") or {}}


@app.get("/api/characters/{char_id}/manifest")
def character_manifest(char_id: str) -> dict[str, Any]:
    m = characters.load_manifest(char_id)
    if not m:
        raise HTTPException(404, "Character not found")
    return {"ok": True, "character": m}


@app.delete("/api/characters/{char_id}/photo")
def character_delete_photo(char_id: str, token: str = Header("", alias="X-Pixi-Token")) -> dict[str, Any]:
    """Delete the captured/uploaded source photo kept for a character."""
    gated(token)
    safe = re.sub(r"[^a-z0-9_-]", "", char_id.lower())
    if not safe or safe != char_id:
        raise HTTPException(400, "Invalid character id")
    removed = characters.delete_photo(safe)
    return {"ok": True, "removed": removed}


@app.get("/api/characters/{char_id}/greeting")
def character_greeting(char_id: str) -> dict[str, Any]:
    m = characters.load_manifest(char_id) or {}
    pool = (m.get("greetings") or []) + (m.get("thoughts") or [])
    line = random.choice(pool) if pool else "I'm here."
    pose = random.choice(["idle","happy","side","surprised"])
    return {"ok": True, "text": line, "pose": pose, "name": m.get("name", char_id)}


@app.get("/api/characters/{char_id}/pose")
def character_pose(char_id: str, mood: str = "idle") -> dict[str, Any]:
    pose = characters.mood_pose(mood)
    return {"ok": True, "pose": pose, "url": f"/api/characters/{char_id}/images/{pose}.webp"}


@app.get("/api/characters/{char_id}/poses/{name}")
def character_pose_file(char_id: str, name: str):
    safe = re.sub(r"[^a-z0-9_-]","", name.lower().replace('.webp',''))
    for base in (config.AVATARS / char_id / "images", config.CHARACTERS / char_id / "poses"):
        p = base / f"{safe}.webp"
        if p.exists():
            return FileResponse(p)
    raise HTTPException(404, "Not found")


@app.get("/api/characters/{char_id}/images/{name}")
def character_image_file(char_id: str, name: str):
    safe = re.sub(r"[^a-z0-9_.-]","", name.lower())
    if not safe.endswith('.webp'):
        safe = safe + '.webp'
    for base in (config.AVATARS / char_id / "images", config.CHARACTERS / char_id / "poses", config.CHARACTERS / char_id):
        p = base / safe
        if p.exists():
            return FileResponse(p)
    raise HTTPException(404, "Not found")


@app.get("/api/characters/{char_id}/sheet.webp")
def character_sheet(char_id: str):
    for p in (config.AVATARS / char_id / "images" / "sheet.webp", config.CHARACTERS / char_id / "sheet.webp"):
        if p.exists():
            return FileResponse(p)
    raise HTTPException(404, "Not found")


@app.get("/api/characters/{char_id}/profile.webp")
def character_profile(char_id: str):
    for p in (config.AVATARS / char_id / "images" / "profile.webp", config.CHARACTERS / char_id / "profile.webp"):
        if p.exists():
            return FileResponse(p)
    raise HTTPException(404, "Not found")


# --------------------------------------------------------------------------- #
# static UI
# --------------------------------------------------------------------------- #
app.include_router(ar.router)
app.include_router(vision.router)
app.include_router(visual_intelligence.router)
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.exception_handler(HTTPException)
async def http_error(_request: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse({"ok": False, "error": exc.detail}, status_code=exc.status_code)