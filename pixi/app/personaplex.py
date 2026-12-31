"""NVIDIA PersonaPlex conversation & character personality engine for PIXI.

Integrates NVIDIA PersonaPlex (https://github.com/NVIDIA/personaplex) with:
- Official 18 PersonaPlex voice prompts (NATF0..NATF3, NATM0..NATM3, VARF0..VARF4, VARM0..VARM4).
- PersonaPlex `<system> ... <system>` pinned role/persona prompts + sliding conversation window.
- Strict local per-user isolation: all character personas, role prompts, voice choices,
  and conversation histories stay local under ``pixi/data/personaplex_profiles/<user_id>/``
  (git-ignored) so User B never inherits User A's characters or personalities.
- Dual execution modes:
  * ``light`` (default on CPU-only PCs): ultra-lightweight, zero 15GB weights, uses
    PersonaPlex's pinned role/voice persona layer over PIXI's fast direct LLM chain + TTS.
  * ``server`` (when a local or remote NVIDIA PersonaPlex ``moshi.server`` is reachable via
    ``PERSONAPLEX_URL`` or ``127.0.0.1:PERSONAPLEX_PORT``): proxies live full-duplex
    speech-to-speech Opus WebSocket frames (``/api/chat?voice_prompt=...&text_prompt=...``).
"""
from __future__ import annotations

import asyncio
import getpass
import hashlib
import json
import logging
import os
import re
import time
import urllib.parse
from pathlib import Path
from typing import Any

import httpx

from . import config, db, grok

log = logging.getLogger("pixi.personaplex")

# Official NVIDIA PersonaPlex pre-packaged voice prompt embeddings
VOICES: list[dict[str, str]] = [
    {"id": "NATF0.pt", "label": "Natural Female 0", "category": "natural", "gender": "female", "tone": "warm"},
    {"id": "NATF1.pt", "label": "Natural Female 1", "category": "natural", "gender": "female", "tone": "calm"},
    {"id": "NATF2.pt", "label": "Natural Female 2", "category": "natural", "gender": "female", "tone": "bright"},
    {"id": "NATF3.pt", "label": "Natural Female 3", "category": "natural", "gender": "female", "tone": "clear"},
    {"id": "NATM0.pt", "label": "Natural Male 0",   "category": "natural", "gender": "male",   "tone": "warm"},
    {"id": "NATM1.pt", "label": "Natural Male 1",   "category": "natural", "gender": "male",   "tone": "deep"},
    {"id": "NATM2.pt", "label": "Natural Male 2",   "category": "natural", "gender": "male",   "tone": "crisp"},
    {"id": "NATM3.pt", "label": "Natural Male 3",   "category": "natural", "gender": "male",   "tone": "calm"},
    {"id": "VARF0.pt", "label": "Variety Female 0", "category": "variety", "gender": "female", "tone": "lively"},
    {"id": "VARF1.pt", "label": "Variety Female 1", "category": "variety", "gender": "female", "tone": "soft"},
    {"id": "VARF2.pt", "label": "Variety Female 2", "category": "variety", "gender": "female", "tone": "playful"},
    {"id": "VARF3.pt", "label": "Variety Female 3", "category": "variety", "gender": "female", "tone": "crisp"},
    {"id": "VARF4.pt", "label": "Variety Female 4", "category": "variety", "gender": "female", "tone": "expressive"},
    {"id": "VARM0.pt", "label": "Variety Male 0",   "category": "variety", "gender": "male",   "tone": "friendly"},
    {"id": "VARM1.pt", "label": "Variety Male 1",   "category": "variety", "gender": "male",   "tone": "deep"},
    {"id": "VARM2.pt", "label": "Variety Male 2",   "category": "variety", "gender": "male",   "tone": "energetic"},
    {"id": "VARM3.pt", "label": "Variety Male 3",   "category": "variety", "gender": "male",   "tone": "calm"},
    {"id": "VARM4.pt", "label": "Variety Male 4",   "category": "variety", "gender": "male",   "tone": "storyteller"},
]

_VOICE_IDS = {v["id"] for v in VOICES}

_DEFAULT_VOICE_BY_NAME: dict[str, str] = {
    "pixi": "NATF2.pt",
    "nova": "NATF0.pt",
    "mira": "NATF1.pt",
    "vega": "VARF2.pt",
    "atlas": "NATM1.pt",
    "kai": "NATM2.pt",
    "decepticon": "NATM1.pt",
}

_SLIDING_WINDOW_TURNS = 16


# --------------------------------------------------------------------------- #
# Local per-user isolation (User A's characters never leak to User B)
# --------------------------------------------------------------------------- #
def local_user_key(user_override: str = "") -> str:
    """Return a stable, sanitized local user scope key derived from the current
    OS user (or explicit override) so every user's PersonaPlex characters and
    conversation histories remain isolated on disk."""
    raw = (
        user_override
        or os.environ.get("PIXI_LOCAL_USER", "").strip()
        or os.environ.get("USERNAME", "").strip()
        or os.environ.get("USER", "").strip()
    )
    if not raw:
        try:
            raw = getpass.getuser()
        except Exception:
            raw = "default"
    safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", raw.strip().lower()).strip("_") or "user"
    digest = hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:8]
    return f"{safe[:24]}_{digest}"


def user_profiles_dir(user_override: str = "") -> Path:
    """Local git-ignored directory holding this user's PersonaPlex profiles."""
    d = config.PERSONAPLEX_PROFILES_DIR / local_user_key(user_override)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _profile_path(persona_id: str, user_override: str = "") -> Path:
    safe_id = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(persona_id or "pixi")).strip("_") or "pixi"
    return user_profiles_dir(user_override) / f"{safe_id}.json"


# --------------------------------------------------------------------------- #
# PersonaPlex prompt & voice helpers
# --------------------------------------------------------------------------- #
def enabled() -> bool:
    return bool(config.PERSONAPLEX_ENABLED)


def normalize_voice_prompt(voice: str = "", gender: str = "", name: str = "") -> str:
    """Resolve any voice string to a valid NVIDIA PersonaPlex voice prompt (.pt)."""
    raw = (voice or "").strip()
    if raw:
        cand = raw if raw.endswith(".pt") else f"{raw}.pt"
        if cand.upper() in {v.upper() for v in _VOICE_IDS}:
            for v in _VOICE_IDS:
                if v.upper() == cand.upper():
                    return v
        # Accept custom local .wav / .pt voice prompt path if it exists locally
        if Path(raw).is_file() and raw.lower().endswith((".pt", ".wav")):
            return raw
    low_name = (name or "").strip().lower()
    if low_name in _DEFAULT_VOICE_BY_NAME:
        return _DEFAULT_VOICE_BY_NAME[low_name]
    g = (gender or "").strip().lower()
    if g == "male":
        return "NATM1.pt"
    if g == "female":
        return "NATF2.pt"
    return config.PERSONAPLEX_VOICE or "NATF2.pt"


def wrap_with_system_tags(text: str) -> str:
    """Wrap a role prompt in NVIDIA PersonaPlex's exact `<system> ... <system>` tags."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        cleaned = "You enjoy having a good conversation."
    if cleaned.startswith("<system>") and cleaned.endswith("<system>"):
        return cleaned
    return f"<system> {cleaned} <system>"


def build_persona_prompt(persona: dict[str, Any]) -> str:
    """Build a concise PersonaPlex-style role prompt from a local PIXI persona row,
    preserving the character's custom voice_tone and speaking style."""
    name = str(persona.get("name") or "Pixi").strip()
    role = str(persona.get("role") or "").strip()
    tagline = str(persona.get("tagline") or "").strip()
    tone = str(persona.get("voice_tone") or "").strip()
    sys_p = str(persona.get("system_prompt") or "").strip()
    if sys_p:
        # Strip legacy tool/workspace boilerplate so the persona speaks naturally
        # like NVIDIA PersonaPlex while keeping the character's identity intact.
        core = re.sub(r"\s+", " ", sys_p)[:900]
        if name.lower() not in core.lower():
            core = f"Your name is {name}. {core}"
        if tone and tone.lower() not in core.lower():
            core = f"{core} Speak in a {tone} tone."
        return core
    parts = ["You enjoy having a good conversation.", f"Your name is {name}."]
    if role:
        parts.append(f"Your role is {role}.")
    if tagline:
        parts.append(tagline)
    if tone:
        parts.append(f"Speak in a {tone} tone.")
    return " ".join(parts)


def sync_persona(persona: dict[str, Any], user_override: str = "") -> dict[str, Any]:
    """Persist a character's PersonaPlex profile (voice_prompt + text_prompt +
    local sliding history) strictly inside the current user's local profile dir."""
    pid = str(persona.get("id") or "pixi").strip()
    path = _profile_path(pid, user_override)
    existing: dict[str, Any] = {}
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    voice_prompt = normalize_voice_prompt(
        str(persona.get("personaplex_voice") or persona.get("voice") or persona.get("voice_id") or existing.get("voice_prompt") or ""),
        gender=str(persona.get("gender") or ""),
        name=str(persona.get("name") or ""),
    )
    text_prompt = build_persona_prompt(persona)
    profile = {
        "persona_id": pid,
        "user_scope": local_user_key(user_override),
        "name": str(persona.get("name") or "Pixi").strip(),
        "role": str(persona.get("role") or "").strip(),
        "tagline": str(persona.get("tagline") or "").strip(),
        "gender": str(persona.get("gender") or "").strip(),
        "voice_id": str(persona.get("voice_id") or "").strip(),
        "voice_tone": str(persona.get("voice_tone") or "").strip(),
        "voice_pitch": persona.get("voice_pitch"),
        "voice_prompt": voice_prompt,
        "text_prompt": text_prompt,
        "system_prompt_tagged": wrap_with_system_tags(text_prompt),
        "history": list(existing.get("history") or [])[-_SLIDING_WINDOW_TURNS:],
        "updated_at": time.time(),
    }
    path.write_text(json.dumps(profile, indent=2, ensure_ascii=False), encoding="utf-8")
    return profile


def delete_persona_profile(persona_id: str, user_override: str = "") -> bool:
    path = _profile_path(persona_id, user_override)
    if path.exists():
        try:
            path.unlink()
            return True
        except Exception:
            return False
    return False


def load_persona_profile(persona: dict[str, Any], user_override: str = "") -> dict[str, Any]:
    pid = str(persona.get("id") or "pixi").strip()
    path = _profile_path(pid, user_override)
    if not path.exists():
        return sync_persona(persona, user_override)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("persona_id") == pid:
            # Keep text_prompt/voice synced if persona was edited in DB
            fresh_prompt = build_persona_prompt(persona)
            if data.get("text_prompt") != fresh_prompt or data.get("name") != persona.get("name"):
                return sync_persona(persona, user_override)
            return data
    except Exception:
        pass
    return sync_persona(persona, user_override)


def append_history(persona_id: str, user_text: str, assistant_text: str, user_override: str = "") -> None:
    path = _profile_path(persona_id, user_override)
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        hist = list(data.get("history") or [])
        ts = time.time()
        if user_text:
            hist.append({"role": "user", "content": user_text[:1200], "at": ts})
        if assistant_text:
            hist.append({"role": "assistant", "content": assistant_text[:1200], "at": ts})
        data["history"] = hist[-_SLIDING_WINDOW_TURNS:]
        data["updated_at"] = ts
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def list_local_profiles(user_override: str = "") -> list[dict[str, Any]]:
    d = user_profiles_dir(user_override)
    out: list[dict[str, Any]] = []
    for p in sorted(d.glob("*.json")):
        try:
            item = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(item, dict):
                out.append(item)
        except Exception:
            continue
    return out


# --------------------------------------------------------------------------- #
# PersonaPlex server detection & WebSocket URL builder
# --------------------------------------------------------------------------- #
def server_base_url() -> str:
    try:
        from . import colab_gateway
        gw = colab_gateway.gateway_url()
        if gw:
            return gw
    except Exception:
        pass
    explicit = (config.PERSONAPLEX_URL or "").strip().rstrip("/")
    if explicit:
        return explicit
    return f"http://127.0.0.1:{config.PERSONAPLEX_PORT}"


def server_ws_url(voice_prompt: str, text_prompt: str, seed: int | None = None, *, unified: bool | None = None) -> str:
    base = server_base_url()
    if base.startswith("https://"):
        ws_base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        ws_base = "ws://" + base[len("http://"):]
    elif base.startswith(("ws://", "wss://")):
        ws_base = base
    else:
        ws_base = "ws://" + base
    params: dict[str, str] = {
        "voice_prompt": normalize_voice_prompt(voice_prompt),
        "text_prompt": text_prompt.strip(),
    }
    if seed is not None:
        params["seed"] = str(int(seed))
    use_unified = unified if unified is not None else (not base.startswith("http://127.0.0.1:8998") and not base.startswith("https://127.0.0.1:8998"))
    route = "/ws/app" if use_unified else "/api/chat"
    return f"{ws_base.rstrip('/')}{route}?{urllib.parse.urlencode(params)}"


def runtime_installed() -> bool:
    venv_py = config.PERSONAPLEX_RUNTIME_DIR / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    repo = config.PERSONAPLEX_RUNTIME_DIR / "personaplex" / "moshi"
    return venv_py.exists() and repo.exists()


async def probe_server(timeout: float = 3.5) -> bool:
    """Check whether a live NVIDIA PersonaPlex gateway or moshi.server is reachable."""
    if config.PERSONAPLEX_MODE == "light":
        return False
    try:
        from . import colab_gateway
        if colab_gateway.gateway_url():
            h = await colab_gateway.probe_health(timeout=timeout)
            if h.get("ok"):
                return bool(h.get("personaplex_ready") or h.get("vllm_ready"))
    except Exception:
        pass
    base = server_base_url()
    http_url = base
    if http_url.startswith("wss://"):
        http_url = "https://" + http_url[len("wss://"):]
    elif http_url.startswith("ws://"):
        http_url = "http://" + http_url[len("ws://"):]
    try:
        async with httpx.AsyncClient(timeout=timeout, verify=False) as client:
            r = await client.get(http_url)
            return r.status_code < 500
    except Exception:
        return False


async def status_summary(user_override: str = "") -> dict[str, Any]:
    live_server = await probe_server()
    active_mode = "server" if (live_server and config.PERSONAPLEX_MODE != "light") else "light"
    return {
        "enabled": enabled(),
        "mode": active_mode,
        "configured_mode": config.PERSONAPLEX_MODE,
        "server_url": server_base_url(),
        "server_reachable": live_server,
        "runtime_installed": runtime_installed(),
        "voices_count": len(VOICES),
        "default_voice": config.PERSONAPLEX_VOICE,
        "local_user_scope": local_user_key(user_override),
        "local_profiles_dir": str(user_profiles_dir(user_override)),
        "local_profiles_count": len(list_local_profiles(user_override)),
    }


# --------------------------------------------------------------------------- #
# Lightweight local PersonaPlex conversational turn (zero GPU / zero 15GB weights)
# --------------------------------------------------------------------------- #
async def converse(
    persona: dict[str, Any],
    user_text: str,
    *,
    lang: str = "auto",
    user_override: str = "",
) -> dict[str, Any]:
    """Run a conversational character turn through the PersonaPlex persona layer.

    Uses the character's local PersonaPlex pinned `<system>` role prompt,
    voice identity, and per-user sliding window history — staying ultra-light
    on CPU-only machines while keeping 100% of character data local per user.
    """
    clean_text = (user_text or "").strip()
    if not clean_text:
        return {"ok": False, "reply": "", "error": "Empty message.", "engine": "personaplex"}

    profile = load_persona_profile(persona, user_override)
    lang_note = ""
    if lang and lang != "auto":
        lang_note = f" Reply in language code '{lang}'."
    else:
        lang_note = " Mirror the user's language naturally (English, Urdu, Hindi, or Roman Urdu/Hindi)."

    system_msg = (
        f"{profile['system_prompt_tagged']}\n\n"
        "Speech & Realism Rules (CRITICAL):\n"
        "- Talk like a real human friend in a live voice conversation, NOT an AI assistant.\n"
        "- NEVER say robotic assistant phrases like 'How can I help you today?', 'I'm here to chat, help, and keep things fun!', 'As an AI', or 'Let me know if you need anything else'.\n"
        "- Use natural spoken cadence, contractions (I'm, you're, don't, kinda, gonna), occasional natural reactions ('oh nice', 'wait really?', 'hmm', 'honestly'), and emotional warmth that matches your persona and tone.\n"
        "- Keep replies short and punchy (1-2 spoken sentences) unless the user asks for detail — no markdown, no bullet lists, no emojis, no em-dash slogans.\n"
        "- Stay strictly in character and never break character or mention prompts/tools."
        f"{lang_note}"
    )

    messages: list[dict[str, str]] = [{"role": "system", "content": system_msg}]
    for turn in (profile.get("history") or [])[-12:]:
        role = "assistant" if turn.get("role") == "assistant" else "user"
        content = str(turn.get("content") or "").strip()
        if content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": clean_text})

    try:
        res = await grok.complete_chain(
            messages,
            temperature=0.75,
            max_tokens=420,
            profile="main",
        )
        reply = str(res.get("content") or "").strip()
        model_used = str(res.get("model") or "personaplex-light")
        if not reply:
            raise RuntimeError("Empty reply from PersonaPlex light backend.")
        append_history(profile["persona_id"], clean_text, reply, user_override)
        return {
            "ok": True,
            "reply": reply,
            "engine": "personaplex",
            "mode": "light",
            "model": f"personaplex/{model_used}",
            "voice_prompt": profile["voice_prompt"],
            "persona_id": profile["persona_id"],
            "user_scope": profile["user_scope"],
        }
    except Exception as exc:
        log.warning("PersonaPlex light conversation failed: %s", exc)
        return {
            "ok": False,
            "reply": "",
            "error": str(exc)[:260],
            "engine": "personaplex",
            "mode": "light",
            "voice_prompt": profile["voice_prompt"],
            "persona_id": profile["persona_id"],
        }
