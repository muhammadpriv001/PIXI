"""Spotify Web API wiring (OAuth + playlists + playback control).

Stores the refresh token in local settings. Requires a Spotify app with
redirect URI ``http://127.0.0.1:8765/api/spotify/callback`` (or the configured
PIXI host/port) registered in the Spotify developer dashboard.
"""
from __future__ import annotations

import asyncio
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.parse
from typing import Any

import httpx

from . import config, db

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"

SCOPES = [
    "playlist-read-private",
    "playlist-read-collaborative",
    "user-read-private",
    "user-read-playback-state",
    "user-modify-playback-state",
    "user-read-currently-playing",
]


def _settings() -> dict[str, str]:
    return db.all_settings()


def configured() -> bool:
    s = _settings()
    return bool((s.get("spotify_client_id") or "").strip() and (s.get("spotify_client_secret") or "").strip())


def connected() -> bool:
    s = _settings()
    return bool((s.get("spotify_refresh_token") or "").strip())


def status() -> dict[str, Any]:
    s = _settings()
    return {
        "configured": configured(),
        "connected": connected(),
        "user": s.get("spotify_user", "") or "",
        "has_client": bool((s.get("spotify_client_id") or "").strip()),
        "redirect_uri": f"http://{config.HOST}:{config.PORT}/api/spotify/callback",
    }


def save_config(client_id: str | None, client_secret: str | None) -> dict[str, Any]:
    with db.connect() as conn:
        if client_id is not None and client_id.strip():
            db.set_setting(conn, "spotify_client_id", client_id.strip())
        if client_secret is not None and client_secret.strip():
            db.set_setting(conn, "spotify_client_secret", client_secret.strip())
    return status()


def disconnect() -> None:
    with db.connect() as conn:
        for k in (
            "spotify_refresh_token",
            "spotify_access_token",
            "spotify_token_expiry",
            "spotify_user",
            "spotify_oauth_state",
        ):
            conn.execute("delete from settings where key=?", (k,))
    db.log_event("spotify.disconnected", {})


def auth_url(redirect_uri: str) -> str:
    s = _settings()
    client_id = (s.get("spotify_client_id") or "").strip()
    if not client_id:
        raise RuntimeError("Spotify client ID is not configured.")
    state = secrets.token_urlsafe(24)
    with db.connect() as conn:
        db.set_setting(conn, "spotify_oauth_state", state)
    params = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": " ".join(SCOPES),
        "state": state,
        "show_dialog": "true",
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(params)


def check_state(state: str) -> bool:
    saved = (_settings().get("spotify_oauth_state") or "").strip()
    if not saved:
        return True
    return bool(state) and secrets.compare_digest(saved, state)


async def exchange_code(code: str, redirect_uri: str) -> dict[str, Any]:
    s = _settings()
    payload = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": (s.get("spotify_client_id") or "").strip(),
        "client_secret": (s.get("spotify_client_secret") or "").strip(),
    }
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(TOKEN_URL, data=payload)
        if r.status_code >= 400:
            raise RuntimeError(f"Spotify token exchange failed: {r.text[:400]}")
        data = r.json()
    access = data.get("access_token", "")
    refresh = data.get("refresh_token", "")
    user = ""
    if access:
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                ur = await client.get(
                    f"{API}/me", headers={"Authorization": f"Bearer {access}"}
                )
                if ur.status_code < 400:
                    me = ur.json() or {}
                    user = me.get("display_name") or me.get("id") or ""
        except Exception:
            pass
    with db.connect() as conn:
        if refresh:
            db.set_setting(conn, "spotify_refresh_token", refresh)
        if access:
            db.set_setting(conn, "spotify_access_token", access)
            db.set_setting(
                conn,
                "spotify_token_expiry",
                str(int(time.time()) + int(data.get("expires_in", 3600)) - 60),
            )
        if user:
            db.set_setting(conn, "spotify_user", user)
    db.log_event("spotify.connected", {"user": user, "has_refresh": bool(refresh)})
    return {"ok": True, "user": user, "connected": True}


async def _access_token() -> str:
    s = _settings()
    refresh = (s.get("spotify_refresh_token") or "").strip()
    if not refresh:
        raise RuntimeError("Spotify account not connected.")
    expiry = int(s.get("spotify_token_expiry") or "0")
    access = (s.get("spotify_access_token") or "").strip()
    if access and time.time() < expiry:
        return access
    payload = {
        "grant_type": "refresh_token",
        "refresh_token": refresh,
        "client_id": (s.get("spotify_client_id") or "").strip(),
        "client_secret": (s.get("spotify_client_secret") or "").strip(),
    }
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(TOKEN_URL, data=payload)
        if r.status_code >= 400:
            raise RuntimeError(f"Spotify token refresh failed: {r.text[:400]}")
        data = r.json()
    access = data.get("access_token", "")
    if not access:
        raise RuntimeError("No access token returned.")
    with db.connect() as conn:
        db.set_setting(conn, "spotify_access_token", access)
        db.set_setting(
            conn,
            "spotify_token_expiry",
            str(int(time.time()) + int(data.get("expires_in", 3600)) - 60),
        )
        new_refresh = data.get("refresh_token")
        if new_refresh:
            db.set_setting(conn, "spotify_refresh_token", new_refresh)
    return access


async def _request(method: str, path: str, *, params: dict[str, Any] | None = None,
                   json_body: Any = None, ok_empty: bool = False) -> Any:
    token = await _access_token()
    url = path if path.startswith("http") else f"{API}{path}"
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(timeout=25) as client:
        r = await client.request(method, url, params=params, json=json_body, headers=headers)
    if r.status_code == 204:
        return None if ok_empty else {}
    if r.status_code == 401:
        raise RuntimeError("Spotify authorization expired. Reconnect Spotify in Settings.")
    if r.status_code == 403:
        detail = ""
        try:
            err = r.json()
            detail = ((err.get("error") or {}).get("message") or "")
        except Exception:
            detail = r.text[:200]
        raise RuntimeError(
            "Spotify rejected the request"
            + (f": {detail}" if detail else "")
            + ". Playback control needs Spotify Premium and a Spotify app open on this PC."
        )
    if r.status_code == 404:
        detail = ""
        try:
            err = r.json()
            detail = ((err.get("error") or {}).get("message") or "")
        except Exception:
            detail = r.text[:200]
        raise RuntimeError(detail or "Spotify resource not found (is a Spotify app open?).")
    if r.status_code == 429:
        raise RuntimeError("Spotify rate limit reached. Try again in a moment.")
    if r.status_code >= 400:
        raise RuntimeError(f"Spotify request failed ({r.status_code}): {r.text[:300]}")
    if not r.content:
        return {}
    try:
        return r.json()
    except Exception:
        return {}


def _images(images: Any) -> str:
    if isinstance(images, list) and images:
        for img in images:
            if isinstance(img, dict) and img.get("url"):
                return img["url"]
    return ""


async def playlists() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    offset = 0
    for _ in range(4):
        data = await _request(
            "GET",
            "/me/playlists",
            params={"limit": 50, "offset": offset},
        )
        items = (data or {}).get("items") or []
        for p in items:
            if not isinstance(p, dict):
                continue
            tracks = (p.get("tracks") or {}).get("total")
            out.append({
                "id": p.get("id") or "",
                "name": p.get("name") or "Untitled playlist",
                "tracks": int(tracks) if isinstance(tracks, (int, float)) else 0,
                "image": _images(p.get("images")),
                "owner": (p.get("owner") or {}).get("display_name") or "",
                "uri": p.get("uri") or "",
                "public": bool(p.get("public")),
            })
        if len(items) < 50:
            break
        offset += 50
    return out


async def playlist_tracks(playlist_id: str) -> dict[str, Any]:
    if not playlist_id or "/" in playlist_id:
        raise RuntimeError("Invalid playlist id.")
    info = await _request("GET", f"/playlists/{playlist_id}")
    name = (info or {}).get("name") or "Playlist"
    out: list[dict[str, Any]] = []
    offset = 0
    for _ in range(6):
        data = await _request(
            "GET",
            f"/playlists/{playlist_id}/tracks",
            params={
                "limit": 100,
                "offset": offset,
                "fields": "items(track(id,name,uri,duration_ms,artists(name),album(name,images),is_local)),next",
            },
        )
        items = (data or {}).get("items") or []
        for entry in items:
            t = (entry or {}).get("track") or (entry or {}).get("item") or {}
            if not isinstance(t, dict):
                continue
            if t.get("is_local") or not t.get("uri"):
                continue
            artists = [a.get("name", "") for a in (t.get("artists") or []) if isinstance(a, dict)]
            album = t.get("album") or {}
            out.append({
                "id": t.get("id") or "",
                "name": t.get("name") or "Unknown track",
                "uri": t.get("uri") or "",
                "duration_ms": int(t.get("duration_ms") or 0),
                "artist": ", ".join([a for a in artists if a]),
                "album": album.get("name") or "",
                "image": _images(album.get("images")),
            })
        if len(items) < 100:
            break
        offset += 100
    return {
        "id": playlist_id,
        "name": name,
        "image": _images((info or {}).get("images")),
        "tracks": out,
    }


async def devices() -> list[dict[str, Any]]:
    data = await _request("GET", "/me/player/devices")
    devs = (data or {}).get("devices") or []
    return [
        {
            "id": d.get("id") or "",
            "name": d.get("name") or "Device",
            "type": d.get("type") or "",
            "active": bool(d.get("is_active")),
            "restricted": bool(d.get("is_restricted")),
            "volume": d.get("volume_percent"),
        }
        for d in devs
        if isinstance(d, dict)
    ]


def _launch_spotify_desktop() -> bool:
    """Best-effort launch of the Spotify desktop app on Windows."""
    try:
        if sys.platform == "win32":
            try:
                os.startfile("spotify:")  # noqa: S606 - intentional app launch
                return True
            except Exception:
                pass
        exe = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WindowsApps\Spotify.exe")
        if sys.platform == "win32" and os.path.exists(exe):
            subprocess.Popen([exe], close_fds=True)
            return True
        subprocess.Popen(["cmd", "/c", "start", "", "spotify:"], close_fds=True)
        return True
    except Exception:
        return False


async def _ensure_device() -> str:
    devs = await devices()
    if not devs:
        # Spotify has no Connect device until the desktop app is running.
        _launch_spotify_desktop()
        deadline = time.time() + 15.0
        while time.time() < deadline and not devs:
            await asyncio.sleep(1.0)
            try:
                devs = await devices()
            except Exception:
                devs = []
    if not devs:
        raise RuntimeError(
            "No Spotify device is open. Open the Spotify app on this PC and try again."
        )
    for d in devs:
        if d["active"] and not d["restricted"]:
            return d["id"]
    usable = [d for d in devs if not d["restricted"]]
    if not usable:
        raise RuntimeError("No controllable Spotify device found.")
    dev_id = usable[0]["id"]
    await _request("PUT", "/me/player", json_body={"device_ids": [dev_id], "play": False})
    await asyncio.sleep(0.45)
    return dev_id


async def play(context_uri: str = "", uris: list[str] | None = None,
               offset_uri: str = "", position_ms: int = 0) -> dict[str, Any]:
    if not context_uri and not uris:
        raise RuntimeError("Nothing selected to play.")
    body: dict[str, Any] = {}
    if context_uri:
        body["context_uri"] = context_uri
    if uris:
        body["uris"] = uris
    if offset_uri:
        body["offset"] = {"uri": offset_uri}
    if position_ms:
        body["position_ms"] = int(position_ms)
    dev_id = await _ensure_device()
    await _request("PUT", "/me/player/play", params={"device_id": dev_id}, json_body=body)
    return {"ok": True, "device": dev_id}


async def set_repeat(state: str, device_id: str = "") -> dict[str, Any]:
    state = (state or "").strip().lower()
    if state not in ("context", "track", "off"):
        raise RuntimeError(f"Unknown repeat state: {state}")
    dev_id = (device_id or "").strip() or await _ensure_device()
    params: dict[str, Any] = {"state": state}
    if dev_id:
        params["device_id"] = dev_id
    await _request("PUT", "/me/player/repeat", params=params, ok_empty=True)
    return {"ok": True, "repeat": state}


async def set_shuffle(state: bool, device_id: str = "") -> dict[str, Any]:
    dev_id = (device_id or "").strip() or await _ensure_device()
    params: dict[str, Any] = {"state": "true" if state else "false"}
    if dev_id:
        params["device_id"] = dev_id
    await _request("PUT", "/me/player/shuffle", params=params, ok_empty=True)
    return {"ok": True, "shuffle": bool(state)}


async def search_track(query: str) -> dict[str, Any] | None:
    query = (query or "").strip()
    if not query:
        return None
    data = await _request(
        "GET", "/search",
        params={"q": query, "type": "track", "limit": 1},
    )
    items = (((data or {}).get("tracks") or {}).get("items") or [])
    if not items or not isinstance(items[0], dict):
        return None
    t = items[0]
    artists = [a.get("name", "") for a in (t.get("artists") or []) if isinstance(a, dict)]
    return {
        "name": t.get("name") or query,
        "uri": t.get("uri") or "",
        "artist": ", ".join([a for a in artists if a]),
    }


async def control(action: str) -> dict[str, Any]:
    action = (action or "").strip().lower()
    if action == "next":
        await _request("POST", "/me/player/next", ok_empty=True)
    elif action == "previous":
        await _request("POST", "/me/player/previous", ok_empty=True)
    elif action in ("pause", "toggle"):
        await _request("PUT", "/me/player/pause", ok_empty=True)
    elif action == "play":
        dev_id = await _ensure_device()
        await _request("PUT", "/me/player/play", params={"device_id": dev_id}, ok_empty=True)
    elif action == "stop":
        await _request("PUT", "/me/player/pause", ok_empty=True)
    else:
        raise RuntimeError(f"Unknown Spotify action: {action}")
    return {"ok": True, "action": action}


def _fmt_artist(artists: Any) -> str:
    if isinstance(artists, list):
        return ", ".join([a.get("name", "") for a in artists if isinstance(a, dict) and a.get("name")])
    return ""


async def playback_summary() -> dict[str, Any] | None:
    """Current Spotify Web API playback shaped like an SMTC session."""
    if not connected():
        return None
    try:
        data = await _request("GET", "/me/player")
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    item = data.get("item")
    if not isinstance(item, dict) or not item.get("name"):
        return None
    is_playing = bool(data.get("is_playing"))
    if not is_playing:
        # Let the desktop app's own SMTC session represent paused playback.
        return None
    album = item.get("album") or {}
    images = album.get("images") or item.get("images") or []
    thumb = ""
    if isinstance(images, list):
        for img in images:
            if isinstance(img, dict) and img.get("url"):
                thumb = img["url"]
                break
    progress = int(data.get("progress_ms") or 0)
    duration = int(item.get("duration_ms") or 0)
    dev = data.get("device") or {}
    return {
        "app": "Spotify.exe",
        "app_label": "Spotify",
        "is_spotify": True,
        "title": item.get("name") or "",
        "artist": _fmt_artist(item.get("artists")),
        "album": album.get("name") or "",
        "status": "playing",
        "playing": True,
        "position": round(progress / 1000.0, 2),
        "duration": round(duration / 1000.0, 2),
        "thumbnail": thumb,
        "source": "web",
        "device": dev.get("name") or "",
        "can_next": True,
        "can_prev": True,
        "can_toggle": True,
    }


# --------------------------------------------------------------------------- #
# Direct command handling (chat -> Spotify Web API, never screen control)
# --------------------------------------------------------------------------- #
def looks_like_command(text: str) -> bool:
    """True when the message is a Spotify playback/playlist/loop command."""
    low = " ".join((text or "").lower().split())
    if not low:
        return False
    if "spotify" in low:
        return bool(re.search(
            r"\b(play|start|put on|listen|loop|repeat|shuffle|pause|resume|unpause|"
            r"next|skip|previous|prev|stop|music|song|track|playlist)\b", low
        ))
    if re.search(r"\bplaylists?\b", low):
        return bool(re.search(
            r"\b(play|start|put on|listen|loop|repeat|shuffle|pause|resume|"
            r"next|previous|prev|skip|stop)\b", low
        ))
    if re.search(r"\b(loop(?:ing)?|repeat(?:ing)?)\b", low) and re.search(
        r"\b(play|playing|music|song|track|playlist|it|this|stop|turn off|disable|off|no|don'?t)\b", low
    ):
        return True
    if re.search(r"\bshuffle\b", low) and re.search(
        r"\b(play|playing|music|song|track|playlist|on|off)\b", low
    ):
        return True
    if re.search(r"\b(play|put on|listen to|start)\b", low) and re.search(
        r"\b(music|song|songs|track|tracks|album|artist)\b", low
    ):
        return True
    if re.search(r"\b(pause|resume|unpause|next|skip|previous|prev)\b", low) and re.search(
        r"\b(music|song|track|playing|playback)\b", low
    ):
        return True
    return False


_GENERIC_NAMES = {
    "", "music", "some", "any", "some music", "my music", "songs", "song", "tracks",
    "track", "spotify", "playlist", "the playlist", "it", "this", "something",
    "anything", "the music", "that", "a", "the",
}


def _clean_name(value: str) -> str:
    s = (value or "").strip(" \t\r\n\"'“”‘’.,!?")
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"^(?:my|the)\s+", "", s, flags=re.I)
    s = re.sub(r"\s+(?:playlist|music|songs?)$", "", s, flags=re.I)
    return s.strip()


def _extract_playlist_name(text: str, low: str) -> str:
    # Quoted name: play "Zd" playlist / play playlist "Zd"
    m = re.search(r"[\"“']([^\"”']{1,80})[\"”']", text)
    if m and re.search(r"\b(play|start|loop|repeat|shuffle|playlist)\b", low):
        return _clean_name(m.group(1))
    # play [the] playlist <name> ...
    m = re.search(
        r"\b(?:play|start|put on|listen to|loop|repeat|shuffle)\s+(?:the\s+)?playlist\s+"
        r"(?:named\s+|called\s+)?(.+?)(?=\s+(?:on|in|at|with|for|and|please|now)\b|[.!?,]|$)",
        text, re.I,
    )
    if m:
        name = _clean_name(m.group(1))
        if name.lower() not in _GENERIC_NAMES:
            return name
    # play [the] <name> playlist
    m = re.search(
        r"\b(?:play|start|put on|listen to|loop|repeat|shuffle)\s+(?:the\s+)?(.+?)\s+playlist\b",
        text, re.I,
    )
    if m:
        name = _clean_name(m.group(1))
        if name.lower() not in _GENERIC_NAMES:
            return name
    # Fallback: play <name> [on spotify] [on loop] ...
    m = re.search(r"\b(?:play|start|put on|listen to)\s+(?:the\s+)?(.+)$", text, re.I)
    if m:
        cand = re.sub(
            r"\b(?:on|in)\s+(?:spotify|loop|repeat|the background|background|a loop|shuffle)\b",
            " ", m.group(1), flags=re.I,
        )
        cand = re.sub(
            r"\b(?:please|now|for me|immediately|right now|with shuffle|shuffle)\b",
            " ", cand, flags=re.I,
        )
        name = _clean_name(cand)
        if name.lower() not in _GENERIC_NAMES:
            return name
    return ""


def _resolve_playlist(playlists_list: list[dict[str, Any]], name: str) -> tuple[dict[str, Any] | None, str]:
    wanted = name.strip().casefold()
    exact = [p for p in playlists_list if str(p.get("name") or "").strip().casefold() == wanted]
    if len(exact) == 1:
        return exact[0], ""
    partial = [p for p in playlists_list if wanted and wanted in str(p.get("name") or "").strip().casefold()]
    if len(partial) == 1:
        return partial[0], ""
    names = ", ".join(f"“{str(p.get('name') or '').strip()}”" for p in playlists_list if p.get("name"))
    if len(partial) > 1:
        opts = ", ".join(f"“{str(p.get('name') or '').strip()}”" for p in partial)
        return None, f"Which playlist did you mean: {opts}? Please say the full name."
    return None, (
        f"I couldn't find a Spotify playlist called “{name}”. "
        + (f"Your playlists are: {names}." if names else "You have no playlists on Spotify.")
    )


async def maybe_handle(text: str, context_key: str = "", force: bool = False) -> dict[str, Any] | None:
    """Handle a Spotify playback/playlist/loop command directly via the Web API."""
    raw = (text or "").strip()
    if not force and not looks_like_command(raw):
        return None
    if not connected():
        return {
            "ok": False,
            "action": "not_connected",
            "reply": "Spotify isn't connected yet. Open Settings → Spotify to connect your account.",
            "error": "Spotify account not connected.",
        }
    low = " ".join(raw.lower().split())

    # Repeat / loop intent
    repeat_state: str | None = None
    if re.search(r"\b(loop(?:ing)?|repeat(?:ing)?)\b", low):
        if (
            re.search(r"\b(?:no|off|stop|disable|without|don'?t)\b.{0,25}\b(?:loop(?:ing)?|repeat(?:ing)?)\b", low)
            or re.search(r"\b(?:loop(?:ing)?|repeat(?:ing)?)\b.{0,15}\b(?:off|disabled?|no more)\b", low)
        ):
            repeat_state = "off"
        elif re.search(
            r"\b(?:repeat|loop)\s+(?:this\s+|the\s+|one\s+|single\s+)?(?:track|song)\b"
            r"|\b(?:track|song)\s+(?:on\s+)?(?:loop|repeat)\b|\brepeat one\b",
            low,
        ):
            repeat_state = "track"
        else:
            repeat_state = "context"

    # Shuffle intent
    shuffle_present = bool(re.search(r"\bshuffle\b", low))
    shuffle_on = not bool(re.search(
        r"\bshuffle\s+(?:off|no)\b|\b(?:off|disable|no|without|don'?t)\s+(?:the\s+)?shuffle\b|\bno\s+shuffle\b",
        low,
    ))

    play_m = re.search(r"\b(?:play|start|put on|listen to)\b", low)
    pause_m = re.search(r"\bpause\b", low)
    resume_m = re.search(r"\b(?:resume|unpause|continue(?: playing)?)\b", low)
    next_m = re.search(r"\b(?:next|skip)\b", low)
    prev_m = re.search(r"\b(?:previous|prev|go back)\b", low)
    stop_m = re.search(
        r"\b(?:stop|turn off)\b.{0,20}\b(?:music|playback|spotify|song)\b"
        r"|\b(?:pause|stop)\s+(?:the\s+)?(?:music|song|playback)\b",
        low,
    )
    loop_off_only = bool(
        re.search(r"\bstop\b.{0,15}\b(?:loop(?:ing)?|repeat(?:ing)?)\b|\bturn off\b.{0,15}\b(?:loop(?:ing)?|repeat(?:ing)?)\b", low)
        and not play_m
    )

    replies: list[str] = []
    info: dict[str, Any] = {"action": "", "playlist": "", "repeat": repeat_state or "", "shuffle": ""}
    try:
        if play_m:
            name = _extract_playlist_name(raw, low)
            track_query = ""
            if name:
                m_track = re.match(r"^(?:song|track)\s+(.+)$", name, re.I)
                if m_track:
                    track_query = m_track.group(1).strip()
                elif re.search(r"\b(?:song|track)\b", low) and "playlist" not in low:
                    track_query = name
            chosen: dict[str, Any] | None = None
            if name and not track_query:
                ps = await playlists()
                chosen, err_reply = _resolve_playlist(ps, name)
                if chosen is None:
                    return {"ok": False, "action": "play", "reply": err_reply, "error": "playlist not found"}
                res = await play(context_uri=str(chosen.get("uri") or ""))
                dev_id = str(res.get("device") or "")
                shown = str(chosen.get("name") or name).strip()
                info.update({"action": "play", "playlist": shown})
                replies.append(f"Playing playlist “{shown}” on Spotify")
            elif track_query or name:
                term = track_query or name
                track = await search_track(term)
                if track is None:
                    ps = await playlists()
                    chosen, err_reply = _resolve_playlist(ps, term)
                    if chosen is None:
                        return {"ok": False, "action": "play", "reply": err_reply, "error": "nothing found"}
                    res = await play(context_uri=str(chosen.get("uri") or ""))
                    dev_id = str(res.get("device") or "")
                    shown = str(chosen.get("name") or term).strip()
                    info.update({"action": "play", "playlist": shown})
                    replies.append(f"Playing playlist “{shown}” on Spotify")
                else:
                    res = await play(uris=[str(track.get("uri") or "")])
                    dev_id = str(res.get("device") or "")
                    title = str(track.get("name") or term)
                    artist = str(track.get("artist") or "")
                    info.update({"action": "play_track", "track": title, "artist": artist})
                    replies.append(
                        f"Playing “{title}”" + (f" by {artist}" if artist else "") + " on Spotify"
                    )
            else:
                # No specific playlist/track: resume playback.
                await control("play")
                devs = await devices()
                dev_id = next((d["id"] for d in devs if d.get("active")), "")
                info["action"] = "resume"
                replies.append("Resumed Spotify playback")

            if repeat_state:
                await set_repeat(repeat_state, dev_id)
                info["repeat"] = repeat_state
                replies.append({
                    "context": "on loop",
                    "track": "on repeat (current track)",
                    "off": "with repeat off",
                }[repeat_state])
            if shuffle_present:
                await set_shuffle(shuffle_on, dev_id)
                info["shuffle"] = "on" if shuffle_on else "off"
                replies.append("with shuffle on" if shuffle_on else "with shuffle off")
        else:
            dev_id = ""
            if resume_m and not loop_off_only:
                await control("play")
                devs = await devices()
                dev_id = next((d["id"] for d in devs if d.get("active")), "")
                info["action"] = "resume"
                replies.append("Resumed Spotify playback")
            if repeat_state is not None and not loop_off_only:
                await set_repeat(repeat_state, dev_id)
                info["repeat"] = repeat_state
                dev_id = dev_id or next((d["id"] for d in await devices() if d.get("active")), "")
                replies.append({
                    "context": "Loop is on for the current playlist/album",
                    "track": "Repeat is on for the current track",
                    "off": "Repeat is off",
                }[repeat_state])
            elif loop_off_only:
                await set_repeat("off")
                info["repeat"] = "off"
                info["action"] = "repeat"
                replies.append("Repeat is off")
            if shuffle_present:
                await set_shuffle(shuffle_on, dev_id)
                info["shuffle"] = "on" if shuffle_on else "off"
                replies.append("Shuffle is on" if shuffle_on else "Shuffle is off")
            if pause_m or stop_m:
                await control("pause")
                info["action"] = "pause"
                replies.append("Paused Spotify playback")
            elif next_m:
                await control("next")
                info["action"] = "next"
                replies.append("Skipped to the next track")
            elif prev_m:
                await control("previous")
                info["action"] = "previous"
                replies.append("Went back to the previous track")
    except Exception as exc:
        detail = str(exc) or exc.__class__.__name__
        return {
            "ok": False,
            "action": info.get("action") or "error",
            "reply": f"I couldn't complete that Spotify command: {detail[:300]}",
            "error": detail[:400],
        }

    if not replies:
        return {
            "ok": False,
            "action": "unknown",
            "reply": "I couldn't tell which Spotify action you wanted. Try “play the Zd playlist on loop” or “pause Spotify”.",
            "error": "unrecognized spotify command",
        }
    reply = ", ".join(replies) + "."
    return {"ok": True, "reply": reply, **info}
