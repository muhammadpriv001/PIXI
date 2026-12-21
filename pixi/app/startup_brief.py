"""Fast startup greeting composed from local data (no LLM / opencode).

Three small deterministic workers run concurrently:

* hardware worker - summarizes the cached system snapshot (CPU / RAM / disk / battery)
* connections worker - summarizes Google, Spotify and the WhatsApp bridge state
* time + weather worker - formats the local clock and current weather

The phrases are then assembled with a light tone preset derived from the
manager persona so the text matches the character whose voice speaks it.
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from . import config, google, spotify, whatsapp, whatsapp_bridge, whatsapp_ws_server

_WEATHER_CACHE = config.DATA / "weather_cache.json"
_WEATHER_TTL = 30 * 60

_WMO_WEATHER = {
    0: "clear skies", 1: "mostly clear", 2: "partly cloudy", 3: "overcast",
    45: "fog", 48: "freezing fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    56: "freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain",
    66: "freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light rain showers", 81: "rain showers", 82: "heavy rain showers",
    85: "snow showers", 86: "heavy snow showers",
    95: "thunderstorms", 96: "thunderstorms with hail", 99: "thunderstorms with hail",
}


def _style_for(persona: dict[str, Any]) -> str:
    blob = " ".join(str(persona.get(k) or "") for k in (
        "id", "name", "role", "tagline", "system_prompt", "skillset",
    )).lower()
    if any(k in blob for k in ("mission control", "butler", "precise", "composed", "systems/operator", "operator", "jarvis")):
        return "precise"
    if any(k in blob for k in ("gentle", "nurturing", "soft", "empathetic", "emotionally aware", "steady voice")):
        return "gentle"
    if any(k in blob for k in ("bright", "energetic", "creative", "upbeat")):
        return "bright"
    return "warm"


def _spoken_time(now: datetime) -> str:
    h = now.hour % 12 or 12
    suffix = "AM" if now.hour < 12 else "PM"
    return f"{h}:{now.minute:02d} {suffix}"


def _read_weather_cache() -> dict[str, Any] | None:
    try:
        data = json.loads(_WEATHER_CACHE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        if time.time() - float(data.get("ts") or 0) > _WEATHER_TTL:
            return None
        temp = data.get("temp")
        code = data.get("code")
        if temp is None:
            return None
        return {"temp": int(round(float(temp))), "code": int(code) if code is not None else None}
    except Exception:
        return None


def _write_weather_cache(temp: Any, code: Any) -> None:
    try:
        if temp is None:
            return
        config.DATA.mkdir(parents=True, exist_ok=True)
        _WEATHER_CACHE.write_text(
            json.dumps({
                "temp": int(round(float(temp))),
                "code": int(code) if code is not None else None,
                "ts": time.time(),
            }),
            encoding="utf-8",
        )
    except Exception:
        pass


async def _fetch_weather_online() -> dict[str, Any] | None:
    """Best-effort coarse-location weather using the same open-meteo API as the UI."""
    try:
        async with httpx.AsyncClient(timeout=1.2, follow_redirects=True) as client:
            loc = await client.get("https://ipapi.co/json/")
            ij = loc.json() if loc.status_code == 200 else {}
            lat, lon = ij.get("latitude"), ij.get("longitude")
            if lat is None or lon is None:
                return None
            r = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "current_weather": "true",
                    "timezone": "auto",
                },
            )
            if r.status_code != 200:
                return None
            cw = (r.json() or {}).get("current_weather") or {}
            temp = cw.get("temperature")
            if temp is None:
                return None
            code = cw.get("weathercode", cw.get("weather_code"))
            out = {"temp": int(round(float(temp))), "code": int(code) if code is not None else None}
            _write_weather_cache(out["temp"], out["code"])
            return out
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# Workers
# --------------------------------------------------------------------------- #
def hardware_worker(snapshot: dict[str, Any] | None) -> dict[str, Any]:
    snap = snapshot or {}
    cpu = snap.get("cpu")
    memory = snap.get("memory")
    disk_free = snap.get("disk_free_gb")
    battery = snap.get("battery")
    plugged = snap.get("plugged")
    bits: list[str] = []
    if cpu is not None:
        bits.append(f"CPU at {int(round(float(cpu)))} percent")
    if memory is not None:
        bits.append(f"memory at {int(round(float(memory)))} percent")
    if disk_free is not None:
        bits.append(f"{int(round(float(disk_free)))} gigabytes of disk free")
    if battery is not None:
        bits.append(f"battery at {int(round(float(battery)))} percent" + (", plugged in" if plugged else ""))
    if not bits:
        return {"ok": False, "text": "", "data": snap}
    heavy = (cpu is not None and float(cpu) > 85) or (memory is not None and float(memory) > 90)
    lead = "Hardware is under a little load" if heavy else "Hardware is looking healthy"
    text = f"{lead}: {', '.join(bits)}."
    return {"ok": True, "text": text, "data": snap}


def connections_worker() -> dict[str, Any]:
    try:
        g = google.status()
    except Exception:
        g = {}
    try:
        sp = spotify.status()
    except Exception:
        sp = {}
    try:
        wa = {
            "bridge_running": whatsapp_bridge.is_running(),
            "bridge_connected": whatsapp_ws_server.has_bridge(),
            "bridge_ready": whatsapp_ws_server.is_bridge_ready(),
        }
    except Exception:
        wa = {}
    try:
        extra = whatsapp.status()
    except Exception:
        extra = {}

    clauses: list[str] = []
    g_ok = bool(g.get("connected"))
    sp_ok = bool(sp.get("connected"))
    if g_ok and sp_ok:
        clauses.append("Google and Spotify are connected")
    elif g_ok:
        clauses.append("Google is connected")
        clauses.append("Spotify isn't connected")
    elif sp_ok:
        clauses.append("Google isn't connected")
        clauses.append("Spotify is connected")
    else:
        clauses.append("Neither Google nor Spotify is connected")
    if wa.get("bridge_ready"):
        clauses.append("WhatsApp is online")
    elif wa.get("bridge_connected") or wa.get("bridge_running"):
        clauses.append("the WhatsApp bridge is starting up")
    else:
        clauses.append("the WhatsApp bridge is offline")
    if len(clauses) == 2:
        text = f"{clauses[0]}, and {clauses[1]}."
    else:
        text = ", ".join(clauses) + "."
    return {
        "ok": True,
        "text": text,
        "data": {
            "google": bool(g_ok),
            "spotify": bool(sp_ok),
            "whatsapp": "online" if wa.get("bridge_ready") else "starting" if (wa.get("bridge_connected") or wa.get("bridge_running")) else "offline",
            "whatsapp_status": extra,
        },
    }


async def time_weather_worker(
    weather_temp: int | float | None = None,
    weather_code: int | None = None,
) -> dict[str, Any]:
    now = datetime.now()
    weather: dict[str, Any] | None = None
    if weather_temp is not None:
        weather = {"temp": int(round(float(weather_temp))), "code": int(weather_code) if weather_code is not None else None}
        _write_weather_cache(weather["temp"], weather["code"])
    else:
        weather = _read_weather_cache()
        if weather is None:
            try:
                weather = await asyncio.wait_for(_fetch_weather_online(), timeout=1.6)
            except Exception:
                weather = None
    time_part = f"It's {_spoken_time(now)} on {now.strftime('%A')}"
    if weather and weather.get("temp") is not None:
        cond = _WMO_WEATHER.get(int(weather.get("code"))) if weather.get("code") is not None else ""
        time_part += f", and {weather['temp']} degrees Celsius" + (f" with {cond} outside" if cond else " outside")
    text = time_part + "."
    return {"ok": True, "text": text, "data": {"time": now.strftime("%H:%M"), "weather": weather}}


def proactive_worker(notifications: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Summarize pending proactive notifications deterministically (no LLM)."""
    try:
        if notifications is None:
            from . import monitor
            notifications = monitor.list_notifications(status="pending", limit=5)
        items = [n for n in (notifications or []) if isinstance(n, dict)]
        if not items:
            return {"ok": True, "text": "", "data": {"notifications": []}}
        first = str(items[0].get("message") or items[0].get("reason") or "").strip()
        if not first:
            return {"ok": True, "text": "", "data": {"notifications": items}}
        if len(items) == 1:
            text = f"One proactive notice: {first}"
        else:
            text = f"{len(items)} proactive notices, starting with: {first}"
        if not text.endswith("."):
            text += "."
        return {"ok": True, "text": text, "data": {"notifications": items}}
    except Exception:
        return {"ok": False, "text": "", "data": {"notifications": []}}


async def build_briefing(
    *,
    persona: dict[str, Any] | None = None,
    greet_name: str = "",
    weather_temp: int | float | None = None,
    weather_code: int | None = None,
    snapshot: dict[str, Any] | None = None,
    notifications: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    persona = persona or {}

    async def _hw() -> dict[str, Any]:
        return await asyncio.to_thread(hardware_worker, snapshot)

    async def _conn() -> dict[str, Any]:
        return await asyncio.to_thread(connections_worker)

    async def _proactive() -> dict[str, Any]:
        return await asyncio.to_thread(proactive_worker, notifications)

    hw_res, conn_res, tw_res, pro_res = await asyncio.gather(
        _hw(), _conn(), time_weather_worker(weather_temp, weather_code), _proactive(),
        return_exceptions=True,
    )
    hw = hw_res if isinstance(hw_res, dict) else {"ok": False, "text": ""}
    conn = conn_res if isinstance(conn_res, dict) else {"ok": False, "text": ""}
    tw = tw_res if isinstance(tw_res, dict) else {"ok": False, "text": ""}
    pro = pro_res if isinstance(pro_res, dict) else {"ok": False, "text": ""}

    style = _style_for(persona)
    name = str(persona.get("name") or "PIXI").strip() or "PIXI"
    who = str(greet_name or "").strip()
    if style == "precise":
        opener = f"{name} online. Welcome back{', ' + who if who else ''}."
        signoff = "Standing by."
    elif style == "gentle":
        opener = f"Welcome back{', ' + who if who else ''}. {name} here."
        signoff = "I'm right here with you."
    elif style == "bright":
        opener = f"Hey{', ' + who if who else ''}, {name} here!"
        signoff = "Let's make today a good one."
    else:
        opener = f"{name} here. Welcome back{', ' + who if who else ''}."
        signoff = "I'm ready when you are."

    parts = [opener]
    if tw.get("text"):
        parts.append(tw["text"])
    if pro.get("text"):
        parts.append(pro["text"])
    if conn.get("text"):
        parts.append(conn["text"])
    if hw.get("text"):
        parts.append(hw["text"])
    parts.append(signoff)
    return {
        "ok": True,
        "text": " ".join(parts),
        "style": style,
        "manager_id": str(persona.get("id") or ""),
        "manager_name": name,
        "voice_id": str(persona.get("voice_id") or ""),
        "sections": {
            "connections": conn.get("text", ""),
            "hardware": hw.get("text", ""),
            "time_weather": tw.get("text", ""),
            "proactive": pro.get("text", ""),
        },
        "data": {
            "connections": conn.get("data"),
            "hardware": hw.get("data"),
            "time_weather": tw.get("data"),
            "proactive": pro.get("data"),
        },
    }
