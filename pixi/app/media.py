"""Windows system media sessions (SMTC) via winsdk.

Detects whatever is currently producing audio / media on this PC (Spotify,
browsers, WhatsApp voice messages, VLC, Media Player, ...) and exposes basic
transport controls (play/pause, next, previous) without touching the keyboard.
"""
from __future__ import annotations

import base64
from typing import Any

PLAYING = 4
PAUSED = 5
STOPPED = 3
CLOSED = 0

_thumb_cache: dict[str, str] = {}
_thumb_order: list[str] = []


def is_spotify(app: str) -> bool:
    return "spotify" in (app or "").lower()


def app_label(app: str) -> str:
    a = (app or "").strip()
    if not a:
        return "Media"
    low = a.lower()
    known = (
        ("spotify", "Spotify"),
        ("chrome", "Google Chrome"),
        ("msedge", "Microsoft Edge"),
        ("firefox", "Firefox"),
        ("opera", "Opera"),
        ("brave", "Brave"),
        ("zune", "Media Player"),
        ("mediaplayer", "Media Player"),
        ("vlc", "VLC"),
        ("whatsapp", "WhatsApp"),
        ("telegram", "Telegram"),
        ("discord", "Discord"),
        ("foobar", "foobar2000"),
    )
    for key, label in known:
        if key in low:
            return label
    name = a.replace("\\", "/").split("/")[-1]
    if "!" in name:
        name = name.split("!")[-1]
    if name.lower().endswith(".exe"):
        name = name[:-4]
    name = name.strip(" ._-")
    return (name[:1].upper() + name[1:]) if name else "Media"


def _seconds(value: Any) -> float:
    if value is None:
        return 0.0
    try:
        return max(0.0, float(value.total_seconds()))
    except Exception:
        try:
            return max(0.0, float(value) / 10_000_000.0)
        except Exception:
            return 0.0


def _data_url(raw: bytes) -> str:
    if not raw:
        return ""
    if raw.startswith(b"\x89PNG"):
        mime = "image/png"
    elif raw.startswith(b"\xff\xd8"):
        mime = "image/jpeg"
    elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        mime = "image/webp"
    elif raw[:3] == b"GIF":
        mime = "image/gif"
    else:
        mime = "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")


def _cache_thumb(key: str, url: str) -> str:
    if not key or not url:
        return url
    if key not in _thumb_cache:
        if len(_thumb_order) >= 48:
            old = _thumb_order.pop(0)
            _thumb_cache.pop(old, None)
        _thumb_order.append(key)
    _thumb_cache[key] = url
    return url


async def _thumbnail(props: Any, app: str, title: str, artist: str, album: str) -> str:
    key = f"{app}|{title}|{artist}|{album}"
    if key in _thumb_cache:
        return _thumb_cache[key]
    try:
        thumb = getattr(props, "thumbnail", None)
        if thumb is None:
            return ""
        stream = await thumb.open_read_async()
        if stream is None:
            return ""
        size = int(stream.size or 0)
        if size <= 0 or size > 8_000_000:
            return ""
        from winsdk.windows.storage.streams import DataReader

        reader = DataReader(stream.get_input_stream_at(0))
        await reader.load_async(size)
        buf = reader.read_buffer(size)
        raw = bytes(buf)
        url = _data_url(raw[:size])
        return _cache_thumb(key, url)
    except Exception:
        return ""


def _controls_info(pi: Any) -> dict[str, bool]:
    c = getattr(pi, "controls", None) if pi is not None else None
    if c is None:
        return {"can_next": True, "can_prev": True, "can_toggle": True}
    try:
        return {
            "can_next": bool(c.is_next_enabled),
            "can_prev": bool(c.is_previous_enabled),
            "can_toggle": bool(c.is_play_pause_toggle_enabled or c.is_play_enabled or c.is_pause_enabled),
        }
    except Exception:
        return {"can_next": True, "can_prev": True, "can_toggle": True}


async def _describe(session: Any) -> dict[str, Any] | None:
    app = (session.source_app_user_model_id or "").strip()
    try:
        pi = session.get_playback_info()
        status_int = int(pi.playback_status) if pi is not None else CLOSED
    except Exception:
        pi = None
        status_int = CLOSED
    if status_int in (CLOSED, STOPPED):
        return None
    try:
        props = await session.try_get_media_properties_async()
    except Exception:
        props = None
    if props is None:
        return None
    title = (props.title or "").strip()
    artist = (props.artist or "").strip() or (props.album_artist or "").strip()
    album = (props.album_title or "").strip()
    subtitle = (getattr(props, "subtitle", "") or "").strip()
    if not title and not artist:
        return None
    position = duration = 0.0
    try:
        tl = session.get_timeline_properties()
        position = _seconds(tl.position)
        duration = _seconds(tl.end_time) or _seconds(tl.max_seek_time)
    except Exception:
        pass
    thumbnail = await _thumbnail(props, app, title, artist, album)
    status = "playing" if status_int == PLAYING else "paused"
    return {
        "app": app,
        "app_label": app_label(app),
        "is_spotify": is_spotify(app),
        "title": title or subtitle or "Unknown media",
        "artist": artist or subtitle or "",
        "album": album,
        "status": status,
        "playing": status == "playing",
        "position": round(position, 2),
        "duration": round(duration, 2),
        "thumbnail": thumbnail,
        "source": "smtc",
        **_controls_info(pi),
    }


def _pick(items: list[dict[str, Any]], scope: str = "auto") -> dict[str, Any] | None:
    if scope == "spotify":
        pool = [x for x in items if x.get("is_spotify")]
    elif scope == "local":
        pool = [x for x in items if not x.get("is_spotify")]
    else:
        pool = items
    if not pool:
        return None
    playing = [x for x in pool if x.get("playing")]
    if playing:
        # If the user is playing something else (YouTube, voice message, ...)
        # while Spotify is open, that other session is what they hear.
        playing.sort(key=lambda x: (1 if x.get("is_spotify") else 0))
        return playing[0]
    paused = [x for x in pool if not x.get("playing")]
    # While paused, prefer Spotify so its playlists/player stay in focus.
    paused.sort(key=lambda x: (0 if x.get("is_spotify") else 1))
    return paused[0] if paused else None


async def snapshot() -> dict[str, Any]:
    try:
        from winsdk.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as Manager,
        )
    except Exception:
        return {"session": None, "sessions": [], "available": False}
    try:
        manager = await Manager.request_async()
        sessions = list(manager.get_sessions() or [])
    except Exception:
        return {"session": None, "sessions": [], "available": False}
    items: list[dict[str, Any]] = []
    for s in sessions:
        try:
            info = await _describe(s)
        except Exception:
            info = None
        if info:
            items.append(info)
    chosen = _pick(items)
    compact = [
        {
            "app": x["app"],
            "app_label": x["app_label"],
            "is_spotify": x["is_spotify"],
            "title": x["title"],
            "artist": x["artist"],
            "playing": x["playing"],
        }
        for x in items
    ]
    return {"session": chosen, "sessions": compact, "available": True}


async def control(action: str, scope: str = "auto") -> dict[str, Any]:
    action = (action or "").strip().lower()
    if action not in ("play", "pause", "toggle", "next", "previous", "stop"):
        return {"ok": False, "handled": False, "error": f"Unknown media action: {action}"}
    try:
        from winsdk.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as Manager,
        )
    except Exception as exc:
        return {"ok": False, "handled": False, "error": str(exc)}
    try:
        manager = await Manager.request_async()
        sessions = list(manager.get_sessions() or [])
    except Exception as exc:
        return {"ok": False, "handled": False, "error": str(exc)}
    described: list[tuple[dict[str, Any], Any]] = []
    for s in sessions:
        try:
            info = await _describe(s)
        except Exception:
            info = None
        if info:
            described.append((info, s))
    chosen = _pick([x[0] for x in described], scope=scope)
    if not chosen:
        return {"ok": False, "handled": False, "error": "No active media session."}
    target = None
    for info, s in described:
        if info is chosen:
            target = s
            break
    if target is None:
        return {"ok": False, "handled": False, "error": "No active media session."}
    try:
        if action == "play":
            res = await target.try_play_async()
        elif action == "pause":
            res = await target.try_pause_async()
        elif action == "toggle":
            res = await target.try_toggle_play_pause_async()
        elif action == "next":
            res = await target.try_skip_next_async()
        elif action == "previous":
            res = await target.try_skip_previous_async()
        else:
            res = await target.try_stop_async()
    except Exception as exc:
        return {"ok": False, "handled": False, "error": str(exc)}
    return {"ok": bool(res), "handled": bool(res), "app": chosen.get("app"), "is_spotify": chosen.get("is_spotify")}


# --------------------------------------------------------------------------- #
# TTS provider compatibility (providers now live in speech.py)
# --------------------------------------------------------------------------- #
def tts_provider_status() -> dict[str, Any]:
    """Reuse the existing speech.py TTS providers without duplicating logic."""
    from . import speech
    return speech.provider_status()
