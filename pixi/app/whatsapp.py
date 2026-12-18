"""Bridge-based WhatsApp messaging, scheduling, contacts and disambiguation.

All WhatsApp sends go through the Node bridge over the local WebSocket relay
(``whatsapp_ws_server.bridge_request``); no screen control / Agent S3 is ever
used to send WhatsApp messages.

Contacts come from two sources and are merged into one directory:

* the linked WhatsApp account's contacts and groups (via the bridge), and
* the connected Google account's contacts (People API), when authorised.

When a contact/group name is ambiguous, PIXI replies with a numbered list and
stores a pending choice keyed by the conversation; the user can then reply
with just the number (e.g. ``2``) to pick the exact target.
"""
from __future__ import annotations

import asyncio
import difflib
import json
import logging
import re
import time
import unicodedata
from datetime import datetime, timedelta
from typing import Any

from . import config, db, events, grok

log = logging.getLogger("pixi.whatsapp")

DIR_CACHE_TTL = 180.0          # seconds
_PENDING_TTL = 900.0           # disambiguation choices expire after 15 min
_pending: dict[str, dict[str, Any]] = {}
_dir_cache: dict[str, Any] = {"ts": 0.0, "items": [], "warnings": []}
_sched_task: asyncio.Task | None = None
_sched_running = False


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _normalize_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def _digits(s: str) -> str:
    return re.sub(r"\D+", "", str(s or ""))


def _phone_key(raw: str) -> str:
    d = _digits(raw)
    return d[-10:] if len(d) > 10 else d


def _display_phone(raw: str) -> str:
    d = _digits(raw)
    return f"+{d}" if d else ""


def _source_label(item: dict[str, Any]) -> str:
    src = item.get("source") or []
    if isinstance(src, str):
        src = [src]
    labels = []
    if "whatsapp" in src:
        labels.append("WhatsApp")
    if "google" in src:
        labels.append("Google Contacts")
    return ", ".join(labels)


def _target_details(item: dict[str, Any]) -> str:
    bits = []
    if item.get("kind") == "group":
        bits.append("WhatsApp group")
    elif item.get("number"):
        bits.append(_display_phone(str(item.get("number"))))
    elif item.get("email"):
        bits.append(str(item.get("email")))
    label = _source_label(item)
    if label:
        bits.append(label)
    return " — ".join([str(item.get("name") or "Unnamed")] + [f"({', '.join(bits)})" if bits else ""]).replace(" ()", "")


def _candidate_line(idx: int, item: dict[str, Any]) -> str:
    name = str(item.get("name") or "Unnamed")
    bits = []
    if item.get("kind") == "group":
        bits.append("WhatsApp group")
    elif item.get("number"):
        bits.append(_display_phone(str(item.get("number"))))
    elif item.get("email"):
        bits.append(str(item.get("email")))
    label = _source_label(item)
    if label and item.get("kind") != "group":
        bits.append(label)
    suffix = f" — {' · '.join(bits)}" if bits else ""
    return f"{idx}. {name}{suffix}"


def _clean_text(s: str) -> str:
    s = str(s or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'", "“", "”"):
        s = s[1:-1].strip()
    return s


# --------------------------------------------------------------------------- #
# directory (WhatsApp contacts/groups + Google Contacts)
# --------------------------------------------------------------------------- #
async def _fetch_whatsapp_directory() -> tuple[list[dict[str, Any]], list[str]]:
    warnings: list[str] = []
    from . import whatsapp_ws_server

    if not whatsapp_ws_server.is_bridge_ready():
        return [], ["WhatsApp is not connected right now."]
    try:
        data = await whatsapp_ws_server.bridge_request({"type": "get_contacts"}, timeout=40.0)
    except Exception as exc:
        return [], [f"WhatsApp contacts unavailable: {exc}"]
    if not data.get("ok"):
        return [], [str(data.get("error") or "WhatsApp contacts unavailable.")]

    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for c in data.get("contacts") or []:
        cid = str(c.get("id") or "").strip()
        if not cid or cid in seen_ids:
            continue
        seen_ids.add(cid)
        name = (c.get("name") or c.get("pushname") or c.get("shortName") or "").strip()
        number = str(c.get("number") or "").strip()
        if not number:
            # @c.us JIDs carry the number in the user part; @lid IDs do not.
            if cid.endswith("@c.us"):
                number = cid.split("@")[0]
        if not name:
            name = _display_phone(number) or cid
        aliases = []
        for a in (c.get("name"), c.get("pushname"), c.get("shortName")):
            a = str(a or "").strip()
            if a and a != name and a not in aliases:
                aliases.append(a)
        items.append({
            "target": cid,
            "name": name,
            "kind": "contact",
            "source": ["whatsapp"],
            "number": number,
            "email": "",
            "aliases": aliases,
        })
    for g in data.get("groups") or []:
        gid = str(g.get("id") or "").strip()
        if not gid or gid in seen_ids:
            continue
        seen_ids.add(gid)
        items.append({
            "target": gid,
            "name": str(g.get("name") or "Unnamed group").strip(),
            "kind": "group",
            "source": ["whatsapp"],
            "number": "",
            "email": "",
            "participants": int(g.get("participants") or 0),
            "aliases": [],
        })
    return items, warnings


async def _fetch_google_directory() -> tuple[list[dict[str, Any]], list[str]]:
    warnings: list[str] = []
    from . import google

    if not google.connected():
        return [], []
    try:
        raw = await google.list_contacts()
    except Exception as exc:
        warnings.append(str(exc))
        return [], warnings
    items: list[dict[str, Any]] = []
    for c in raw:
        name = str(c.get("name") or "").strip()
        phones = [str(p).strip() for p in (c.get("phones") or []) if str(p).strip()]
        emails = [str(e).strip() for e in (c.get("emails") or []) if str(e).strip()]
        if not name:
            name = _display_phone(phones[0]) if phones else (emails[0] if emails else "")
        if not name:
            continue
        items.append({
            "target": _digits(phones[0]) if phones else "",
            "name": name,
            "kind": "contact",
            "source": ["google"],
            "number": phones[0] if phones else "",
            "emails": emails,
            "email": emails[0] if emails else "",
            "aliases": [],
            "google_id": str(c.get("id") or ""),
        })
    return items, warnings


def _merge_directory(wa_items: list[dict[str, Any]],
                     google_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = [dict(x) for x in wa_items]
    by_phone: dict[str, dict[str, Any]] = {}
    for item in merged:
        if item.get("kind") != "contact":
            continue
        for cand in [item.get("number")] + list(item.get("emails") or []):
            d = _digits(str(cand or ""))
            if len(d) >= 7:
                by_phone[d] = item
                by_phone[d[-10:]] = item
    used_ids: set[int] = set()
    for g in google_items:
        phone = _digits(str(g.get("number") or ""))
        match = None
        if len(phone) >= 7:
            match = by_phone.get(phone) or by_phone.get(phone[-10:])
        if match is not None:
            if "google" not in match["source"]:
                match["source"].append("google")
            if not match.get("email") and g.get("email"):
                match["email"] = g["email"]
            if not match.get("number") and g.get("number"):
                match["number"] = g["number"]
            gname = str(g.get("name") or "").strip()
            if gname and gname != match.get("name") and gname not in match.setdefault("aliases", []):
                match["aliases"].append(gname)
            # If WhatsApp had only a phone number as its display name, prefer
            # the Google contact name for clarity (keeping the number).
            if gname and _normalize_name(match.get("name", "")) == _normalize_name(_display_phone(match.get("number", ""))):
                match["name"] = gname
            continue
        # Google-only contact: can still be messaged by phone number if it is
        # registered on WhatsApp (the bridge resolves digits via getNumberId).
        item = dict(g)
        item["source"] = ["google"]
        item["target"] = _digits(str(g.get("number") or ""))
        if not item["target"]:
            # No phone number -> cannot send a WhatsApp message to it.
            continue
        item["aliases"] = []
        merged.append(item)
    return merged


async def get_directory(force: bool = False) -> tuple[list[dict[str, Any]], list[str]]:
    now = time.time()
    if not force and _dir_cache.get("items") and now - float(_dir_cache.get("ts") or 0) < DIR_CACHE_TTL:
        return list(_dir_cache["items"]), list(_dir_cache.get("warnings") or [])
    wa_items, wa_warn = await _fetch_whatsapp_directory()
    google_items, g_warn = await _fetch_google_directory()
    items = _merge_directory(wa_items, google_items)
    warnings = wa_warn + g_warn
    if items:
        _dir_cache.update({"ts": now, "items": items, "warnings": warnings})
    return items, warnings


def resolve_candidates(query: str, items: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Resolve a fuzzy contact/group name.

    Returns ``(unique_item, [])`` when one target matches, or
    ``(None, candidates)`` when several conflict (or nothing matches).
    """
    raw_q = str(query or "").strip()
    q = _normalize_name(raw_q)
    qd = _digits(raw_q)
    if not q and len(qd) < 4:
        return None, []
    scored: list[tuple[int, dict[str, Any]]] = []
    for item in items:
        score = 0
        if qd and len(qd) >= 5:
            num_d = _digits(str(item.get("number") or ""))
            tgt_d = _digits(str(item.get("target") or ""))
            for d in {num_d, tgt_d}:
                if not d or len(d) < 5:
                    continue
                if d == qd:
                    score = max(score, 100)
                elif len(qd) >= 7 and len(d) >= 7 and (d.endswith(qd) or qd.endswith(d)):
                    score = max(score, 92)
        names = [str(item.get("name") or "")] + [str(a) for a in (item.get("aliases") or [])]
        if q:
            q_tokens = set(q.split())
            for nm_idx, nm in enumerate(names):
                n = _normalize_name(nm)
                if not n:
                    continue
                if n == q:
                    # Only the primary display name is an exact match (100);
                    # matching an alias still competes with other contacts
                    # whose names begin with the same token (e.g. "Ali" vs
                    # "Ali Khan" and "Ali Raza").
                    score = max(score, 100 if nm_idx == 0 else 95)
                    continue
                n_tokens = set(n.split())
                if len(q) >= 3 and (q_tokens <= n_tokens):
                    score = max(score, 88)
                elif len(q) >= 3 and (n_tokens <= q_tokens):
                    score = max(score, 86)
                elif len(q) >= 3 and (n.startswith(q) or q.startswith(n)):
                    score = max(score, 84)
                elif len(q) >= 3 and q in n:
                    score = max(score, 70)
                elif len(q) >= 4 and len(n) >= 3:
                    ratio = difflib.SequenceMatcher(None, q, n).ratio()
                    if len(n_tokens) > 1:
                        ratio = max(ratio, max(difflib.SequenceMatcher(None, q, t).ratio() for t in n_tokens))
                    if ratio >= 0.74:
                        score = max(score, int(60 + (ratio - 0.74) * 60))
        if score >= 60:
            scored.append((score, item))

    if not scored:
        return None, []
    scored.sort(key=lambda x: (-x[0], str(x[1].get("name") or "")))
    exact = [it for sc, it in scored if sc >= 100]
    if len(exact) == 1:
        return exact[0], []
    top_score = scored[0][0]
    kept: list[dict[str, Any]] = []
    top_keys: set[str] = set()
    for sc, it in scored:
        if score_below(sc, top_score):
            continue
        k = str(it.get("target") or it.get("name") or "")
        if k in top_keys:
            continue
        top_keys.add(k)
        kept.append(it)
        if len(kept) >= 8:
            break
    if len(kept) == 1 and top_score >= 70:
        return kept[0], []
    return None, kept


def score_below(score: int, top: int) -> bool:
    return score < max(65, top - 12)


def ambiguity_reply(query: str, candidates: list[dict[str, Any]]) -> str:
    lines = [f'I found more than one match for "{query}":']
    for i, item in enumerate(candidates, 1):
        lines.append(_candidate_line(i, item))
    lines.append(f"Reply with the number (1-{len(candidates)}) and I'll continue.")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# pending disambiguation
# --------------------------------------------------------------------------- #
def _purge_pending() -> None:
    now = time.time()
    for k, v in list(_pending.items()):
        if now - float(v.get("ts") or 0) > _PENDING_TTL:
            _pending.pop(k, None)


_WORD_PICKS = {
    "first": 1, "1st": 1, "one": 1, "pehla": 1, "pehli": 1,
    "second": 2, "2nd": 2, "two": 2, "doosra": 2, "dusra": 2, "dusri": 2,
    "third": 3, "3rd": 3, "three": 3, "teesra": 3, "tisra": 3,
    "fourth": 4, "4th": 4, "four": 4, "chautha": 4,
    "fifth": 5, "5th": 5, "five": 5,
    "sixth": 6, "6th": 6, "six": 6,
    "seventh": 7, "7th": 7, "seven": 7,
    "eighth": 8, "8th": 8, "eight": 8,
}


def parse_selection(text: str) -> int | str | None:
    t = str(text or "").strip().lower()
    if not t:
        return None
    if t in ("cancel", "cancel it", "never mind", "nevermind", "forget it", "no", "nahi", "nahin"):
        return "cancel"
    m = re.fullmatch(r"(?:#|no\.?\s*|number\s+|option\s+|pick\s+)?(\d{1,2})\s*[\.\)\]\-:]?", t)
    if m:
        n = int(m.group(1))
        if 1 <= n <= 20:
            return n
    cleaned = re.sub(r"^(?:no\.?\s*|number\s+|option\s+|pick\s+|the\s+)", "", t).strip(" .!।")
    if cleaned in _WORD_PICKS:
        return _WORD_PICKS[cleaned]
    m = re.fullmatch(r"(?:the\s+)?(?:number\s+|option\s+)?(\d{1,2})(?:st|nd|rd|th)(?:\s+one)?", t)
    if m:
        n = int(m.group(1))
        if 1 <= n <= 20:
            return n
    return None


def _pending_get(key: str) -> dict[str, Any] | None:
    _purge_pending()
    return _pending.get(key)


# --------------------------------------------------------------------------- #
# send / schedule primitives
# --------------------------------------------------------------------------- #
async def send_message(target: str, text: str, timeout: float = 40.0) -> dict[str, Any]:
    """Send a WhatsApp message through the Node bridge (never screen control)."""
    target = str(target or "").strip()
    text = str(text or "").strip()
    if not target:
        return {"ok": False, "error": "No WhatsApp target."}
    if not text:
        return {"ok": False, "error": "The message is empty."}
    from . import whatsapp_ws_server

    if not whatsapp_ws_server.is_bridge_ready():
        return {
            "ok": False,
            "error": "WhatsApp is not connected right now. Link your phone from Connect Mobile Device, then try again.",
        }
    try:
        res = await whatsapp_ws_server.bridge_request(
            {"type": "send_message", "to": target, "text": text}, timeout=timeout
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    if not res.get("ok"):
        return {"ok": False, "error": str(res.get("error") or "WhatsApp send failed.")}
    return {"ok": True, "to": res.get("target") or target, "message_id": res.get("message_id") or ""}


def _format_local(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().strftime("%a %d %b %Y, %I:%M %p").replace(" 0", " ")


def schedule_message_row(target: str, target_name: str, body: str, due_at: int,
                         source_key: str = "") -> dict[str, Any]:
    with db.connect() as conn:
        cur = conn.execute(
            "insert into scheduled_messages(channel,target_jid,target_name,body,due_at,status,source_key,created_at) "
            "values('whatsapp',?,?,?,?,'pending',?,?)",
            (target, target_name, body, int(due_at), source_key, db.now()),
        )
        sid = int(cur.lastrowid)
    db.log_event("whatsapp.scheduled", {"id": sid, "target": target_name or target, "due_at": int(due_at)})
    return {"id": sid, "target": target, "target_name": target_name, "body": body, "due_at": int(due_at)}


def _execute_resolved(action: str, item: dict[str, Any], text: str,
                      when_ts: float, context_key: str) -> dict[str, Any]:
    name = str(item.get("name") or item.get("target") or "contact")
    target = str(item.get("target") or "")
    kind_label = "group" if item.get("kind") == "group" else "contact"
    if action == "schedule":
        if not when_ts or when_ts <= time.time() + 1:
            return {"ok": False, "reply": "I couldn't tell when to send it — please give a future date and time."}
        row = schedule_message_row(target, name, text, int(when_ts), source_key=context_key)
        return {
            "ok": True,
            "scheduled": row,
            "reply": f'Scheduled the WhatsApp message to {name} ({kind_label}) for {_format_local(when_ts)}:\n"{text}"',
        }
    return {"ok": True, "target": item, "reply": f"Sent to {name} on WhatsApp."}


async def _send_or_schedule(action: str, query: str, text: str, when_ts: float,
                            context_key: str, force: bool = False) -> dict[str, Any]:
    items, warnings = await get_directory(force=force)
    if not items:
        detail = f" ({warnings[0]})" if warnings else ""
        return {
            "ok": False,
            "reply": f"I couldn't load any WhatsApp contacts or groups right now{detail}. "
                     "Make sure WhatsApp is connected and try again.",
        }
    target, candidates = resolve_candidates(query, items)
    if target is None and not candidates:
        return {
            "ok": False,
            "reply": f'I couldn\'t find any WhatsApp contact or group matching "{query}".',
        }
    if target is None:
        _pending[context_key] = {
            "action": action,
            "text": text,
            "when_ts": float(when_ts or 0),
            "query": query,
            "candidates": candidates,
            "ts": time.time(),
        }
        return {
            "ok": False,
            "needs_disambiguation": True,
            "candidates": [
                {k: c.get(k) for k in ("target", "name", "kind", "number", "source", "email")}
                for c in candidates
            ],
            "reply": ambiguity_reply(query, candidates),
        }
    res = _execute_resolved(action, target, text, when_ts, context_key)
    if action == "send":
        sent = await send_message(str(target.get("target") or ""), text)
        if not sent.get("ok"):
            return {"ok": False, "reply": f"I couldn't send the WhatsApp message to {target.get('name')}: {sent.get('error')}"}
        return {"ok": True, "target": target, "sent": sent, "reply": res["reply"]}
    return res


# --------------------------------------------------------------------------- #
# intent parsing
# --------------------------------------------------------------------------- #
def _prefilter(text: str) -> bool:
    low = str(text or "").strip().lower()
    if not low:
        return False
    if re.search(r"\bwhatsapp\b", low):
        return True
    if re.search(r"\b(schedule|scheduled|delayed|deliver later)\b", low) and re.search(
        r"\b(message|messages|text|send|whatsapp|msg)\b", low
    ):
        return True
    if re.match(
        r"^(?:please\s+|pls\s+|hey\s+pixi[,\s]+|pixi[,\s]+)?(?:can you\s+|could you\s+|would you\s+)?"
        r"(?:send|text|message|msg|dm|whatsapp)\b",
        low,
    ):
        return True
    if re.search(r"\b(contact|contacts|groups?)\b", low) and re.search(
        r"\b(list|show|what|which|find|search|lookup|look up|saved|do i have)\b", low
    ):
        return True
    if re.search(r"\b(scheduled|pending)\b", low) and re.search(r"\b(message|messages|whatsapp)\b", low):
        return True
    return False


_INTENT_SYSTEM = """You turn a user's request into ONE JSON object for PIXI's WhatsApp tools.
Return ONLY JSON, no markdown, with exactly these keys:
{"is_whatsapp": bool, "action": "send"|"schedule"|"list_contacts"|"list_groups"|"list_scheduled"|"cancel_scheduled"|"none", "target": string, "message": string, "when": string, "delay_seconds": number|null}

Rules:
- is_whatsapp is true only when the user asks to send/schedule a WhatsApp message to a contact or group, manage scheduled WhatsApp messages, or list WhatsApp contacts/groups. General chat or other tasks -> is_whatsapp false, action "none".
- action "send": send a WhatsApp message now.
- action "schedule": send a WhatsApp message later at a date/time. Extract the send time into BOTH "when" (local ISO datetime YYYY-MM-DDTHH:MM:SS, no timezone offset, computed from the current local time given below) and "delay_seconds" (seconds from now, if the user gave a relative delay such as "in 10 minutes"; otherwise null).
- action "list_contacts": show saved contacts. action "list_groups": show WhatsApp groups.
- action "list_scheduled": show pending scheduled messages. action "cancel_scheduled": cancel a scheduled message (target = message id or contact name, or "all").
- "target": the contact or group name/number exactly as the user referred to it (remove filler like "on whatsapp", "a message", "saying"). For a phone number keep the number.
- "message": the exact message body the user wants sent, without surrounding quotes and without instruction words. If the user did not give a message body, leave it empty.
- Never invent a target or a message. If unsure, use action "none".
- Requests like "message Ali hello", "text Mom I reached home", "send a WhatsApp to the family group that dinner is at 8" are WhatsApp sends even without the word WhatsApp.
- If the user says "message Ali hi on WhatsApp" -> target "Ali", message "hi".
- If the user says "send Ali a WhatsApp saying I'll be late" -> target "Ali", message "I'll be late".
- If the user says "tell Ali on WhatsApp that I will be late" -> action "send", target "Ali", message "I will be late".
- If the user says "whatsapp Ali that I reached home" -> action "send", target "Ali", message "I reached home".
- If the user says "tell Ali I will be late" or "message Mom I reached home" (even without the word WhatsApp) -> action "send" to that contact with that message.
- If the user says "ask Ali if he is coming" -> action "send", target "Ali", message "if he is coming" (or a polite equivalent).
- If the user says "open WhatsApp and send ..." still use action "send" through the bridge, never a browser or desktop action.
- If the user says "open WhatsApp and send message to Ali hi" -> still action "send", target "Ali", message "hi" (never a browser/desktop action).
- If the user says "schedule a WhatsApp message to Ali tomorrow at 9am saying good morning" -> action "schedule", target "Ali", message "good morning", when is tomorrow 09:00."""


def _extract_json(text: str) -> dict[str, Any] | None:
    t = str(text or "").strip()
    if t.startswith("```"):
        parts = t.split("```")
        if len(parts) >= 2:
            t = parts[1]
            if t.lstrip().startswith("json"):
                t = t.lstrip()[4:]
    start = t.find("{")
    end = t.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(t[start:end + 1])
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


async def _parse_intent_llm(text: str) -> dict[str, Any] | None:
    now = datetime.now().astimezone()
    tz = now.strftime("%z")
    tz_disp = f"UTC{tz[:3]}:{tz[3:]}" if len(tz) == 5 else tz
    user = (
        f"Current local date/time: {now.strftime('%Y-%m-%dT%H:%M:%S')} "
        f"({now.strftime('%A')}, {tz_disp})\n"
        f"User message:\n{text}\n\nJSON:"
    )
    try:
        out = await grok.complete_text(
            _INTENT_SYSTEM,
            user,
            temperature=0.0,
            max_tokens=500,
            reasoning_effort="low",
        )
    except Exception as exc:
        log.debug("whatsapp intent LLM failed: %s", exc)
        return None
    return _extract_json(out)


def _fallback_time(when_text: str, now: datetime) -> float:
    s = str(when_text or "").strip().lower()
    m = re.search(r"\bin\s+(\d+(?:\.\d+)?)\s*(sec|secs|second|seconds|min|mins|minute|minutes|hr|hrs|hour|hours)\b", s)
    if m:
        n = float(m.group(1))
        unit = m.group(2)
        mult = 1 if unit.startswith("sec") else (60 if unit.startswith("min") else 3600)
        return time.time() + n * mult
    m = re.search(r"\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", s)
    if m:
        hour = int(m.group(1)) % 12
        minute = int(m.group(2) or 0)
        if m.group(3) == "pm":
            hour += 12
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if "tomorrow" in s or target <= now:
            target = target + timedelta(days=1)
        return target.timestamp()
    m = re.search(r"\b(?:at\s+)?(\d{1,2}):(\d{2})\b", s)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if "tomorrow" in s or target <= now:
            target = target + timedelta(days=1)
        return target.timestamp()
    return 0.0


_WHATSAPP_HELP = (
    "WhatsApp messages go through the connected WhatsApp bridge (never a browser tab). "
    'Tell me who to message and what to say — for example: '
    '"send a WhatsApp message to Ali saying I will be late", '
    '"tell Ali on WhatsApp that I will be late", or '
    '"schedule a WhatsApp message to Ali tomorrow at 9am saying good morning".'
)

_TIME_TOKEN = (
    r"(?:in\s+\d+(?:\.\d+)?\s*(?:seconds?|secs?|sec|minutes?|mins?|min|hours?|hrs?|hr)\b"
    r"|(?:tomorrow|today|tonight)\b"
    r"|(?:next\s+)?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b"
    r"|(?:at\s+)?\d{1,2}(?::\d{2})?\s*(?:am|pm)\b"
    r"|at\s+\d{1,2}:\d{2}\b)"
)
_TIME_PHRASE = rf"{_TIME_TOKEN}(?:\s+{_TIME_TOKEN})*"


def _parse_intent_fallback(text: str, force: bool = False) -> dict[str, Any] | None:
    raw = str(text or "").strip()
    low = raw.lower()
    if not raw:
        return None
    list_verb = bool(
        re.search(r"\b(list|show|find|search|lookup|look up|saved|have)\b", low)
        or re.match(r"^(?:what|which)\b", low)
    )
    if re.search(r"\bcontacts?\b", low) and list_verb:
        return {"is_whatsapp": True, "action": "list_contacts", "target": "", "message": "", "when": "", "delay_seconds": None}
    if re.search(r"\bgroups?\b", low) and list_verb:
        return {"is_whatsapp": True, "action": "list_groups", "target": "", "message": "", "when": "", "delay_seconds": None}
    if re.search(r"\b(scheduled|pending)\b", low) and re.search(r"\b(message|messages|whatsapp)\b", low):
        return {"is_whatsapp": True, "action": "list_scheduled", "target": "", "message": "", "when": "", "delay_seconds": None}

    sched = bool(re.search(r"\b(schedule|scheduled|delayed|deliver later)\b", low))

    # Normalize the phrasing before matching:
    #  - drop leading filler / wake words
    #  - "open WhatsApp and send ..." is still a bridge send, not a browser open
    #  - remove "on/via/through WhatsApp" qualifiers
    #  - collapse "a WhatsApp message" / "a WhatsApp" into message wording
    work = raw
    work = re.sub(
        r"^(?:please\s+|pls\s+)?(?:hey\s+pixi[,\s]+|pixi[,\s]+)?"
        r"(?:can you\s+|could you\s+|would you\s+|will you\s+)?",
        "", work, flags=re.I,
    ).strip()
    work = re.sub(
        r"^(?:open|launch|start|go\s+to|switch\s+to)\s+(?:the\s+)?whatsapp(?:\s+web)?"
        r"(?:\s+(?:and|then))?\s*",
        "", work, flags=re.I,
    ).strip()
    work = re.sub(r"\s+(?:on|via|through|using|over)\s+whatsapp(?:\s+web)?\b", "", work, flags=re.I).strip()
    work = re.sub(r"\bwhatsapp\s+message\b", "message", work, flags=re.I)
    work = re.sub(r"\b(?:a|an)\s+whatsapp\b", "a message", work, flags=re.I).strip()
    if not work:
        return {"is_whatsapp": True, "action": "help", "target": "", "message": "", "when": "", "delay_seconds": None}

    verbs = r"(?:send|text|message|msg|dm|whatsapp|tell|say|ask|schedule)"
    delim = r"(?:saying|that\s+says|with(?:\s+the)?\s+text|telling\s+(?:him|her|them)|that|:)"
    delimited_pats = [
        # send [a] [message] to TARGET <delimiter> MESSAGE
        rf"^(?:send|text|message|msg|dm|whatsapp|tell|say|ask)\s+(?:a\s+)?(?:message\s+|msg\s+)?to\s+(?P<target>.+?)\s+{delim}\s*(?P<message>.+)$",
        # schedule [a] [message] [to] TARGET <delimiter> MESSAGE
        rf"^schedule\s+(?:a\s+)?(?:message\s+|msg\s+)?(?:to\s+)?(?P<target>.+?)\s+{delim}\s*(?P<message>.+)$",
        # VERB TARGET [a] [message] <delimiter> MESSAGE
        rf"^{verbs}\s+(?P<target>[A-Za-z0-9+][A-Za-z0-9+ ._@-]{{0,40}}?)\s+(?:a\s+)?(?:message\s+)?{delim}\s*(?P<message>.+)$",
    ]
    no_message_pats = [
        rf"^{verbs}\s+(?:a\s+)?(?:message\s+|msg\s+)?to\s+(?P<target>.+?)\s*$",
        rf"^{verbs}\s+(?P<target>[A-Za-z0-9+][A-Za-z0-9+ ._@-]{{0,40}}?)\s+(?:a\s+)?message\s*$",
    ]
    generic_pats = [
        rf"^{verbs}\s+(?:a\s+)?(?:message\s+|msg\s+)to\s+(?P<target>[A-Za-z0-9+][A-Za-z0-9+ ._@-]{{0,40}}?)\s+(?P<message>[^\s].{{0,500}})$",
        rf"^{verbs}\s+(?:a\s+)?(?:message\s+|msg\s+)(?P<target>[A-Za-z0-9+][A-Za-z0-9+ ._@-]{{0,40}}?)\s+(?P<message>[^\s].{{0,500}})$",
        rf"^{verbs}\s+(?:to\s+)?(?P<target>[A-Za-z0-9+][A-Za-z0-9+ ._@-]{{0,40}}?)\s+(?P<message>[^\s].{{0,500}})$",
    ]

    target = ""
    message = ""
    matched = False
    for p in delimited_pats:
        m = re.match(p, work, re.I)
        if m:
            target = m.group("target").strip()
            message = m.group("message").strip()
            matched = True
            break
    if not matched:
        # "send good morning to Ali" (message before target)
        m = re.match(
            r"^(?:send|text|message|msg|dm|whatsapp)\s+(?P<message>.+?)\s+to\s+"
            r"(?P<target>[A-Za-z0-9+][A-Za-z0-9+ ._@-]{0,40}?)\s*$",
            work, re.I,
        )
        if m and m.group("message").strip().lower() not in ("a message", "message", "msg"):
            target = m.group("target").strip()
            message = m.group("message").strip()
            matched = True
    if not matched:
        for p in generic_pats:
            m = re.match(p, work, re.I)
            if (
                m
                and m.group("target").strip().lower() not in (
                    "a", "an", "to", "for", "message", "messages", "msg", "whatsapp",
                )
                and m.group("message").strip().lower() not in ("a message", "message", "msg")
            ):
                target = m.group("target").strip()
                message = m.group("message").strip()
                matched = True
                break
    if not matched:
        for p in no_message_pats:
            m = re.match(p, work, re.I)
            if m:
                target = m.group("target").strip()
                message = ""
                matched = True
                break
    if not matched:
        return None

    target = re.sub(r"^(?:to|for)\s+", "", target, flags=re.I).strip().strip(" ,.-:")
    message = _clean_text(message.strip().strip(" ,"))
    message = re.sub(r"^(?:that|:)\s+", "", message, flags=re.I).strip()
    if target.lower() in ("me", "a message", "message", "msg"):
        return None

    when_ts = 0.0
    delay = None
    when_text = ""
    if sched:
        tm = re.search(rf"\b({_TIME_PHRASE})\b", target, re.I)
        if tm:
            when_text = tm.group(1).strip()
            target = (target[:tm.start()] + " " + target[tm.end():]).strip(" ,.-:")
        if not when_text and message:
            tm = re.search(rf"\b({_TIME_PHRASE})\b", message, re.I)
            if tm:
                when_text = tm.group(1).strip()
                message = (message[:tm.start()] + " " + message[tm.end():]).strip(" ,.-")
        if when_text:
            dm = re.search(
                r"\bin\s+(\d+(?:\.\d+)?)\s*(seconds?|secs?|sec|minutes?|mins?|min|hours?|hrs?|hr)\b",
                when_text, re.I,
            )
            if dm:
                mult = 1 if dm.group(2).startswith("sec") else (60 if dm.group(2).startswith("min") else 3600)
                delay = float(dm.group(1)) * mult
            else:
                when_ts = _fallback_time(when_text, datetime.now().astimezone())

    return {
        "is_whatsapp": True,
        "action": "schedule" if sched else "send",
        "target": target,
        "message": message,
        "when": "",
        "when_text": when_text,
        "delay_seconds": delay,
        "_when_ts": when_ts,
    }


def _resolve_when(intent: dict[str, Any]) -> float:
    now = datetime.now().astimezone()
    preset = intent.get("_when_ts")
    if isinstance(preset, (int, float)) and preset > 0:
        return float(preset)
    delay = intent.get("delay_seconds")
    if isinstance(delay, (int, float)) and delay > 0:
        return time.time() + float(delay)
    when = str(intent.get("when") or "").strip()
    if when:
        try:
            w = when.replace("Z", "+00:00")
            dt = datetime.fromisoformat(w)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=now.tzinfo)
            ts = dt.timestamp()
            if ts > time.time() + 1:
                return ts
        except Exception:
            pass
    return _fallback_time(when or str(intent.get("when_text") or ""), now)


# --------------------------------------------------------------------------- #
# list actions
# --------------------------------------------------------------------------- #
async def list_contacts_reply(query: str = "") -> dict[str, Any]:
    items, warnings = await get_directory(force=True)
    contacts = [x for x in items if x.get("kind") == "contact"]
    if query:
        match, cands = resolve_candidates(query, contacts)
        if match:
            return {"ok": True, "reply": "Found: " + _candidate_line(1, match).split(". ", 1)[1], "items": [match]}
        if cands:
            return {"ok": True, "reply": ambiguity_reply(query, cands), "candidates": cands}
        return {"ok": True, "reply": f'No saved contact matches "{query}".', "items": []}
    if not contacts:
        detail = f" ({warnings[0]})" if warnings else ""
        return {"ok": True, "reply": f"No contacts are available right now{detail}.", "items": []}
    contacts.sort(key=lambda x: str(x.get("name") or "").lower())
    shown = contacts[:40]
    lines = [f"Saved contacts ({len(contacts)}):"]
    for i, item in enumerate(shown, 1):
        lines.append(_candidate_line(i, item))
    if len(contacts) > len(shown):
        lines.append(f"…and {len(contacts) - len(shown)} more. Ask me to search a specific name.")
    return {"ok": True, "reply": "\n".join(lines), "items": contacts}


async def list_groups_reply(query: str = "") -> dict[str, Any]:
    items, warnings = await get_directory(force=True)
    groups = [x for x in items if x.get("kind") == "group"]
    if query:
        match, cands = resolve_candidates(query, groups)
        if match:
            return {"ok": True, "reply": "Found: " + _candidate_line(1, match).split(". ", 1)[1], "items": [match]}
        if cands:
            return {"ok": True, "reply": ambiguity_reply(query, cands), "candidates": cands}
        return {"ok": True, "reply": f'No WhatsApp group matches "{query}".', "items": []}
    if not groups:
        detail = f" ({warnings[0]})" if warnings else ""
        return {"ok": True, "reply": f"No WhatsApp groups are available right now{detail}.", "items": []}
    groups.sort(key=lambda x: str(x.get("name") or "").lower())
    lines = [f"WhatsApp groups ({len(groups)}):"]
    for i, item in enumerate(groups, 1):
        n = int(item.get("participants") or 0)
        extra = f" — {n} participants" if n else ""
        lines.append(f"{i}. {item.get('name')}{extra}")
    return {"ok": True, "reply": "\n".join(lines), "items": groups}


def list_scheduled_messages(include_done: bool = False) -> list[dict[str, Any]]:
    with db.connect() as conn:
        if include_done:
            rows = conn.execute(
                "select * from scheduled_messages where channel='whatsapp' order by due_at desc limit 100"
            ).fetchall()
        else:
            rows = conn.execute(
                "select * from scheduled_messages where channel='whatsapp' and status='pending' order by due_at limit 100"
            ).fetchall()
    return [dict(r) for r in rows]


def list_scheduled_reply() -> dict[str, Any]:
    rows = list_scheduled_messages()
    if not rows:
        return {"ok": True, "reply": "You have no pending scheduled WhatsApp messages.", "items": []}
    lines = ["Pending scheduled WhatsApp messages:"]
    for r in rows:
        snippet = str(r.get("body") or "").replace("\n", " ")
        if len(snippet) > 80:
            snippet = snippet[:77] + "..."
        lines.append(
            f"#{r['id']} — to {r.get('target_name') or r.get('target_jid')} at "
            f"{_format_local(float(r.get('due_at') or 0))}: \"{snippet}\""
        )
    return {"ok": True, "reply": "\n".join(lines), "items": rows}


def cancel_scheduled_reply(which: str) -> dict[str, Any]:
    which = str(which or "").strip()
    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "select * from scheduled_messages where channel='whatsapp' and status='pending' order by due_at"
        ).fetchall()]
        if not rows:
            return {"ok": True, "reply": "There are no pending scheduled messages to cancel.", "items": []}
        targets: list[Any] = []
        if not which or which.lower() in ("all", "everything", "all of them"):
            targets = list(rows)
        else:
            m = re.search(r"(\d+)", which)
            if m:
                rid = int(m.group(1))
                targets = [r for r in rows if int(r["id"]) == rid]
            if not targets:
                q = _normalize_name(which)
                targets = [
                    r for r in rows
                    if q and (q in _normalize_name(str(r["target_name"] or "")) or
                              _normalize_name(str(r["target_name"] or "")) in q)
                ]
        if not targets:
            return {"ok": False, "reply": f'I couldn\'t find a pending scheduled message matching "{which}".'}
        ids = [int(r["id"]) for r in targets]
        qmarks = ",".join("?" for _ in ids)
        conn.execute(f"update scheduled_messages set status='cancelled' where id in ({qmarks})", ids)
    names = ", ".join(f"#{r['id']} to {r.get('target_name') or r.get('target_jid')}" for r in targets)
    return {"ok": True, "reply": f"Cancelled {len(targets)} scheduled message(s): {names}."}


# --------------------------------------------------------------------------- #
# main entry points
# --------------------------------------------------------------------------- #
async def _handle_intent_dict(intent: dict[str, Any], text: str, context_key: str) -> dict[str, Any] | None:
    if not intent.get("is_whatsapp"):
        return None
    action = str(intent.get("action") or "none").lower().strip()
    if action == "help":
        return {"ok": False, "reply": _WHATSAPP_HELP}
    if action in ("none", ""):
        return None
    query = str(intent.get("target") or "").strip()
    message = _clean_text(intent.get("message") or "")
    if action == "send":
        if not query:
            return {"ok": False, "reply": "Who should I send the WhatsApp message to?"}
        if not message:
            return {"ok": False, "reply": f"What should I say to {query} on WhatsApp?"}
        return await _send_or_schedule("send", query, message, 0.0, context_key)
    if action == "schedule":
        if not query:
            return {"ok": False, "reply": "Who should I schedule the WhatsApp message for?"}
        if not message:
            return {"ok": False, "reply": f"What should the scheduled message to {query} say?"}
        when_ts = _resolve_when(intent)
        if not when_ts or when_ts <= time.time() + 1:
            return {"ok": False, "reply": "When should I send it? Please give a date/time (e.g. 'tomorrow at 9am' or 'in 20 minutes')."}
        return await _send_or_schedule("schedule", query, message, when_ts, context_key)
    if action == "list_contacts":
        return await list_contacts_reply(query)
    if action == "list_groups":
        return await list_groups_reply(query)
    if action == "list_scheduled":
        return list_scheduled_reply()
    if action == "cancel_scheduled":
        return cancel_scheduled_reply(query)
    return None


async def handle_intent(text: str, context_key: str = "", force: bool = False) -> dict[str, Any] | None:
    """Handle pending disambiguation picks and WhatsApp intents.

    Returns ``None`` when the message is not a WhatsApp request (so the normal
    agent pipeline can handle it).  ``force=True`` is used when the routing
    decider has already classified the message as a WhatsApp request even
    though it does not contain the word "WhatsApp" (e.g. "tell Ali I'll be late").
    """
    key = context_key or "local"
    pending = _pending_get(key)
    if pending:
        pick = parse_selection(text)
        if pick == "cancel":
            _pending.pop(key, None)
            return {"ok": True, "reply": "Okay, cancelled — nothing was sent."}
        if isinstance(pick, int):
            cands = pending.get("candidates") or []
            if 1 <= pick <= len(cands):
                _pending.pop(key, None)
                item = cands[pick - 1]
                action = str(pending.get("action") or "send")
                ptext = str(pending.get("text") or "")
                when_ts = float(pending.get("when_ts") or 0)
                if action == "send":
                    sent = await send_message(str(item.get("target") or ""), ptext)
                    if not sent.get("ok"):
                        return {"ok": False, "reply": f"I couldn't send the WhatsApp message to {item.get('name')}: {sent.get('error')}"}
                    return {"ok": True, "target": item, "sent": sent, "reply": f"Sent to {item.get('name')} on WhatsApp."}
                return _execute_resolved(action, item, ptext, when_ts, key)
            return {"ok": False, "reply": f"Please reply with a number between 1 and {len(cands)} (or say cancel)."}
        # Any other message abandons the old pending choice.
        _pending.pop(key, None)

    if not force:
        # Cheap regex pre-check to avoid LLM calls for obvious non-WhatsApp
        # messages. Not a hotword — the fallback patterns match specific
        # WhatsApp send/schedule/list action patterns, not the word "WhatsApp".
        fb = _parse_intent_fallback(text, force=False)
        if fb is None or not fb.get("is_whatsapp"):
            return None
    intent = await _parse_intent_llm(text)
    llm_ok = bool(
        intent and intent.get("is_whatsapp")
        and str(intent.get("action") or "none").lower().strip() not in ("", "none")
    )
    if not llm_ok:
        fb = _parse_intent_fallback(text, force=force)
        if fb is not None:
            intent = fb
    if not intent or not intent.get("is_whatsapp") or str(intent.get("action") or "none").lower().strip() in ("", "none"):
        # Never let a WhatsApp request fall through to PC control / opencode /
        # a browser tab: answer with bridge guidance instead.
        return {"ok": False, "reply": _WHATSAPP_HELP}
    handled = await _handle_intent_dict(intent, text, key)
    return handled if handled is not None else {"ok": False, "reply": _WHATSAPP_HELP}


async def maybe_handle(text: str, context_key: str = "", force: bool = False) -> dict[str, Any] | None:
    """Non-throwing wrapper used by the agent."""
    try:
        return await handle_intent(text, context_key, force=force)
    except Exception as exc:
        log.exception("whatsapp intent handling failed")
        return {"ok": False, "reply": f"I hit an error handling the WhatsApp request: {str(exc)[:300]}"}


# --------------------------------------------------------------------------- #
# tools API (used by tools.py)
# --------------------------------------------------------------------------- #
async def tool_send(to: str, message: str) -> dict[str, Any]:
    res = await _send_or_schedule("send", str(to or "").strip(), str(message or "").strip(), 0.0, "tool:send")
    return res


async def tool_schedule(to: str, message: str, when_ts: float) -> dict[str, Any]:
    if not when_ts or when_ts <= time.time() + 1:
        return {"ok": False, "reply": "Schedule time must be in the future."}
    return await _send_or_schedule("schedule", str(to or "").strip(), str(message or "").strip(), when_ts, "tool:schedule")


async def tool_list_contacts(query: str = "") -> dict[str, Any]:
    return await list_contacts_reply(str(query or "").strip())


async def tool_resolve_contact(query: str) -> dict[str, Any]:
    items, warnings = await get_directory()
    target, cands = resolve_candidates(query, items)
    if target:
        return {"ok": True, "target": target, "candidates": []}
    return {"ok": False, "target": None, "candidates": cands, "reply": ambiguity_reply(query, cands) if cands else f'No match for "{query}".'}


# --------------------------------------------------------------------------- #
# background scheduler (sends due messages via the bridge)
# --------------------------------------------------------------------------- #
async def _process_due_messages() -> None:
    now = int(time.time())
    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "select * from scheduled_messages where channel='whatsapp' and status='pending' and due_at <= ? "
            "order by due_at limit 20",
            (now,),
        ).fetchall()]
    if not rows:
        return
    from . import whatsapp_ws_server

    if not whatsapp_ws_server.is_bridge_ready():
        return
    for r in rows:
        rid = int(r["id"])
        target = str(r["target_jid"] or "")
        body = str(r["body"] or "")
        res = await send_message(target, body)
        if res.get("ok"):
            with db.connect() as conn:
                conn.execute(
                    "update scheduled_messages set status='sent', sent_at=?, last_error='', target_jid=? where id=?",
                    (db.now(), str(res.get("to") or target), rid),
                )
            db.log_event("whatsapp.scheduled.sent", {"id": rid, "target": r["target_name"] or target})
            log.info("scheduled WhatsApp message #%s sent to %s", rid, r["target_name"] or target)
            try:
                await events.broadcast({
                    "type": "whatsapp.scheduled.sent",
                    "id": rid,
                    "target": r["target_name"] or target,
                })
            except Exception:
                pass
        else:
            attempts = int(r["attempts"] or 0) + 1
            err = str(res.get("error") or "send failed")[:400]
            if attempts >= 5:
                with db.connect() as conn:
                    conn.execute(
                        "update scheduled_messages set status='failed', attempts=?, last_error=? where id=?",
                        (attempts, err, rid),
                    )
                db.log_event("whatsapp.scheduled.failed", {"id": rid, "error": err})
            else:
                with db.connect() as conn:
                    conn.execute(
                        "update scheduled_messages set attempts=?, last_error=?, due_at=? where id=?",
                        (attempts, err, int(time.time()) + 30, rid),
                    )


async def _scheduler_loop() -> None:
    global _sched_running
    _sched_running = True
    log.info("WhatsApp scheduled-message loop started")
    try:
        while _sched_running:
            try:
                await _process_due_messages()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("scheduled WhatsApp loop error")
            await asyncio.sleep(3.0)
    finally:
        _sched_running = False


def start_scheduler() -> None:
    global _sched_task
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _sched_task is None or _sched_task.done():
        _sched_task = loop.create_task(_scheduler_loop())


async def stop_scheduler() -> None:
    global _sched_task, _sched_running
    _sched_running = False
    task, _sched_task = _sched_task, None
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass


def status() -> dict[str, Any]:
    return {
        "scheduler_running": bool(_sched_running),
        "scheduled_pending": len(list_scheduled_messages()),
        "pending_disambiguations": len(_pending),
    }
