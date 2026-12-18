"""Spotify Web API wiring (OAuth + playlists + playback control).

Stores the refresh token in local settings. Requires a Spotify app with
redirect URI ``http://127.0.0.1:8765/api/spotify/callback`` (or the configured
PIXI host/port) registered in the Spotify developer dashboard.
"""
from __future__ import annotations

import asyncio
import secrets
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


async def _ensure_device() -> str:
    devs = await devices()
    if not devs:
        raise RuntimeError("No Spotify device is open. Open the Spotify app on this PC first.")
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
