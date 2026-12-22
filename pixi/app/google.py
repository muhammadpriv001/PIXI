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

CONTACTS_SCOPE = "https://www.googleapis.com/auth/contacts.readonly"
SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/calendar.events.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/gmail.readonly",
    CONTACTS_SCOPE,
]
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
CAL_EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
GMAIL_LIST_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
GMAIL_MSG_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/{id}"
PEOPLE_CONNECTIONS_URL = "https://people.googleapis.com/v1/people/me/connections"


def _settings() -> dict[str, str]:
    return db.all_settings()


def configured() -> bool:
    s = _settings()
    return bool(s.get("google_client_id") and s.get("google_client_secret"))


def connected() -> bool:
    s = _settings()
    return bool(s.get("google_refresh_token"))


def _has_scope(s: dict[str, str], scope: str) -> bool:
    granted = (s.get("google_scopes") or "").split()
    return scope in granted


def status() -> dict[str, Any]:
    s = _settings()
    return {
        "configured": configured(),
        "connected": connected(),
        "email": s.get("google_email", ""),
        "has_client": bool(s.get("google_client_id")),
        "contacts_scope": _has_scope(s, CONTACTS_SCOPE),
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
        # Remember which scopes were actually granted so PIXI can tell the user
        # when a reconnect is needed after new scopes (e.g. Contacts) are added.
        granted = str(data.get("scope") or "").strip() or " ".join(SCOPES)
        db.set_setting(conn, "google_scopes", granted)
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


async def list_upcoming_events(
    max_items: int = 5,
    *,
    time_min: float | None = None,
    time_max: float | None = None,
) -> list[dict[str, Any]]:
    """List upcoming primary-calendar events.

    ``time_min``/``time_max`` are optional Unix timestamps used to request a
    bounded window (for example the monitor's look-ahead window) instead of
    only the next few events.
    """
    if not connected():
        return []
    token = await _access_token()
    params = {
        "maxResults": str(max(1, int(max_items))),
        "singleEvents": "true",
        "orderBy": "startTime",
        "timeMin": (
            time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(time_min)))
            if time_min is not None else
            time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        ),
    }
    if time_max is not None:
        params["timeMax"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(time_max)))
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get(CAL_EVENTS_URL, params=params, headers={"Authorization": f"Bearer {token}"})
        if r.status_code >= 400:
            raise RuntimeError(f"Calendar fetch failed: {r.text[:300]}")
        items = (r.json() or {}).get("items") or []
    out = []
    for it in items:
        start = (it.get("start") or {})
        attendees = it.get("attendees") or []
        if not isinstance(attendees, list):
            attendees = []
        out.append({
            "id": it.get("id"),
            "summary": it.get("summary") or "(no title)",
            "start": start.get("dateTime") or start.get("date") or "",
            "end": ((it.get("end") or {}).get("dateTime") or (it.get("end") or {}).get("date") or ""),
            "location": it.get("location") or "",
            "link": it.get("htmlLink") or "",
            "status": it.get("status") or "",
            "event_type": it.get("eventType") or "",
            "description": it.get("description") or "",
            "attendees": attendees,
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


async def list_contacts(max_items: int = 5000) -> list[dict[str, Any]]:
    """Fetch the connected Google account's contacts (People API connections).

    Returns a list of ``{id, name, phones, emails}`` dicts.  Raises
    ``RuntimeError`` when the account is not connected or was authorised before
    the Contacts scope was added (user must reconnect Google once).
    """
    if not connected():
        raise RuntimeError("Google account not connected.")
    token = await _access_token()
    headers = {"Authorization": f"Bearer {token}"}
    out: list[dict[str, Any]] = []
    page_token = ""
    async with httpx.AsyncClient(timeout=25) as client:
        for _page in range(10):
            params: dict[str, str] = {
                "personFields": "names,phoneNumbers,emailAddresses",
                "pageSize": "1000",
                "sortOrder": "LAST_MODIFIED_DESCENDING",
            }
            if page_token:
                params["pageToken"] = page_token
            r = await client.get(PEOPLE_CONNECTIONS_URL, params=params, headers=headers)
            if r.status_code >= 400:
                detail = r.text[:300]
                if r.status_code == 403 and ("insufficient" in detail.lower() or "scope" in detail.lower()):
                    raise RuntimeError(
                        "Google Contacts permission is missing. Reconnect Google in Settings to grant contacts access."
                    )
                raise RuntimeError(f"Google Contacts fetch failed: {detail}")
            data = r.json() or {}
            for person in data.get("connections") or []:
                names = person.get("names") or []
                name = ""
                for n in names:
                    if n.get("displayName"):
                        name = str(n["displayName"]).strip()
                        if n.get("metadata", {}).get("primary"):
                            break
                phones = []
                for p in person.get("phoneNumbers") or []:
                    val = str(p.get("value") or "").strip()
                    if val and val not in phones:
                        phones.append(val)
                emails = []
                for e in person.get("emailAddresses") or []:
                    val = str(e.get("value") or "").strip()
                    if val and val not in emails:
                        emails.append(val)
                if not name and not phones and not emails:
                    continue
                out.append({
                    "id": str(person.get("resourceName") or ""),
                    "name": name,
                    "phones": phones,
                    "emails": emails,
                })
                if len(out) >= max_items:
                    return out
            page_token = str(data.get("nextPageToken") or "")
            if not page_token:
                break
    return out


def disconnect() -> None:
    with db.connect() as conn:
        for k in ("google_refresh_token", "google_access_token", "google_token_expiry",
                  "google_email", "google_scopes"):
            conn.execute("delete from settings where key=?", (k,))
    db.log_event("google.disconnected", {})
