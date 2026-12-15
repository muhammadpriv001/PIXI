"""Google account wiring (OAuth + Calendar + Gmail).

Stores refresh token locally in settings. Requires a Google OAuth client
(Desktop app) with client_id/client_secret configured in Settings.
"""
from __future__ import annotations

import asyncio
import json
import time
import urllib.parse
from typing import Any

import httpx

from . import db

SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/calendar.events.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/gmail.readonly",
]
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
CAL_EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
GMAIL_LIST_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
GMAIL_MSG_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/{id}"


def _settings() -> dict[str, str]:
    return db.all_settings()


def configured() -> bool:
    s = _settings()
    return bool(s.get("google_client_id") and s.get("google_client_secret"))


def connected() -> bool:
    s = _settings()
    return bool(s.get("google_refresh_token"))


def status() -> dict[str, Any]:
    s = _settings()
    return {
        "configured": configured(),
        "connected": connected(),
        "email": s.get("google_email", ""),
        "has_client": bool(s.get("google_client_id")),
    }


def auth_url(redirect_uri: str) -> str:
    s = _settings()
    client_id = (s.get("google_client_id") or "").strip()
    if not client_id:
        raise RuntimeError("Google client ID is not configured.")
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(params)


async def exchange_code(code: str, redirect_uri: str) -> dict[str, Any]:
    s = _settings()
    payload = {
        "code": code,
        "client_id": (s.get("google_client_id") or "").strip(),
        "client_secret": (s.get("google_client_secret") or "").strip(),
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(TOKEN_URL, data=payload)
        if r.status_code >= 400:
            raise RuntimeError(f"Google token exchange failed: {r.text[:400]}")
        data = r.json()
    access = data.get("access_token", "")
    refresh = data.get("refresh_token", "")
    email = ""
    if access:
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                ur = await client.get(USERINFO_URL, headers={"Authorization": f"Bearer {access}"})
                if ur.status_code < 400:
                    email = (ur.json() or {}).get("email", "")
        except Exception:
            pass
    with db.connect() as conn:
        if refresh:
            db.set_setting(conn, "google_refresh_token", refresh)
        if access:
            db.set_setting(conn, "google_access_token", access)
            db.set_setting(conn, "google_token_expiry", str(int(time.time()) + int(data.get("expires_in", 3600)) - 60))
        if email:
            db.set_setting(conn, "google_email", email)
    db.log_event("google.connected", {"email": email, "has_refresh": bool(refresh)})
    return {"ok": True, "email": email, "connected": True}


async def _access_token() -> str:
    s = _settings()
    refresh = (s.get("google_refresh_token") or "").strip()
    if not refresh:
        raise RuntimeError("Google account not connected.")
    expiry = int(s.get("google_token_expiry") or "0")
    access = (s.get("google_access_token") or "").strip()
    if access and time.time() < expiry:
        return access
    payload = {
        "client_id": (s.get("google_client_id") or "").strip(),
        "client_secret": (s.get("google_client_secret") or "").strip(),
        "refresh_token": refresh,
        "grant_type": "refresh_token",
    }
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(TOKEN_URL, data=payload)
        if r.status_code >= 400:
            raise RuntimeError(f"Google token refresh failed: {r.text[:400]}")
        data = r.json()
    access = data.get("access_token", "")
    if not access:
        raise RuntimeError("No access token returned.")
    with db.connect() as conn:
        db.set_setting(conn, "google_access_token", access)
        db.set_setting(conn, "google_token_expiry", str(int(time.time()) + int(data.get("expires_in", 3600)) - 60))
    return access


async def list_upcoming_events(max_items: int = 5) -> list[dict[str, Any]]:
    if not connected():
        return []
    token = await _access_token()
    params = {
        "maxResults": str(max_items),
        "singleEvents": "true",
        "orderBy": "startTime",
        "timeMin": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get(CAL_EVENTS_URL, params=params, headers={"Authorization": f"Bearer {token}"})
        if r.status_code >= 400:
            raise RuntimeError(f"Calendar fetch failed: {r.text[:300]}")
        items = (r.json() or {}).get("items") or []
    out = []
    for it in items:
        start = (it.get("start") or {})
        out.append({
            "id": it.get("id"),
            "summary": it.get("summary") or "(no title)",
            "start": start.get("dateTime") or start.get("date") or "",
            "end": ((it.get("end") or {}).get("dateTime") or (it.get("end") or {}).get("date") or ""),
            "location": it.get("location") or "",
            "link": it.get("htmlLink") or "",
        })
    return out


async def list_recent_emails(max_items: int = 5) -> list[dict[str, Any]]:
    if not connected():
        return []
    token = await _access_token()
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get(GMAIL_LIST_URL, params={"maxResults": str(max_items), "labelIds": "INBOX"}, headers=headers)
        if r.status_code >= 400:
            raise RuntimeError(f"Gmail fetch failed: {r.text[:300]}")
        msgs = ((r.json() or {}).get("messages") or [])[:max_items]

        async def fetch_meta(m: dict[str, Any]) -> dict[str, Any] | None:
            try:
                mr = await client.get(
                    GMAIL_MSG_URL.format(id=m["id"]),
                    params={"format": "metadata", "metadataHeaders": ["Subject", "From", "Date"]},
                    headers=headers,
                )
                if mr.status_code >= 400:
                    return None
                payload = mr.json() or {}
                headers_list = ((payload.get("payload") or {}).get("headers") or [])
                h = {x.get("name", ""): x.get("value", "") for x in headers_list}
                return {
                    "id": payload.get("id"),
                    "threadId": payload.get("threadId"),
                    "from": h.get("From", ""),
                    "subject": h.get("Subject", "(no subject)"),
                    "date": h.get("Date", ""),
                    "snippet": payload.get("snippet", ""),
                }
            except Exception:
                return None

        results = await asyncio.gather(*(fetch_meta(m) for m in msgs))
        out = [x for x in results if x]
    return out


def disconnect() -> None:
    with db.connect() as conn:
        for k in ("google_refresh_token", "google_access_token", "google_token_expiry", "google_email"):
            conn.execute("delete from settings where key=?", (k,))
    db.log_event("google.disconnected", {})
