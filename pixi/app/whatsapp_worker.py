"""WhatsApp background worker for the "PIXI" group.

Monitors the WhatsApp group named ``PIXI`` (configurable via
``WHATSAPP_GROUP``). Messages the user sends in that group are treated as
inputs for PIXI; PIXI's replies are sent back to the same group. Messages that
PIXI itself sent are never treated as inputs (tracked via last-seen state).

The worker drives WhatsApp Desktop through Freefall whole-PC control
(:mod:`pixi.app.freefall`), so no unofficial WhatsApp API is needed. It runs
as a background asyncio task started from the PIXI server startup.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from PIL import ImageGrab

from . import agent, config, db, events, freefall, freefall_verify
from .config import DATA

log = logging.getLogger("pixi.whatsapp")

GROUP = (os.environ.get("WHATSAPP_GROUP") or "PIXI").strip()
POLL_INTERVAL = float(os.environ.get("WHATSAPP_POLL_INTERVAL") or "20")
STATE_PATH = DATA / "whatsapp_state.json"

# How far back (seconds) a message must be to be considered "new" on first run.
FRESH_WINDOW = int(os.environ.get("WHATSAPP_FRESH_WINDOW") or "300")

_TASK: asyncio.Task | None = None
_RUNNING = False

# Keep WhatsApp Desktop open on the PIXI group between polls so we don't
# have to re-open it every cycle.
_WHATSAPP_OPEN = False


# --------------------------------------------------------------------------- #
# persistent state (last seen message, so we never process a message twice)
# --------------------------------------------------------------------------- #
def _load_state() -> dict[str, Any]:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"last_seen": "", "last_seen_hash": "", "last_checked": 0, "initialized": False}


def _save_state(st: dict[str, Any]) -> None:
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        log.debug("whatsapp state save failed", exc_info=True)


def _msg_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------- #
# Freefall-driven WhatsApp helpers
# --------------------------------------------------------------------------- #
async def _freefall_task(task: str, *, timeout: float | None = None) -> dict[str, Any]:
    """Run one Freefall live task against WhatsApp Desktop."""
    if not freefall.available():
        return {"ok": False, "error": "Freefall runtime unavailable."}
    if freefall.is_active():
        return {"ok": False, "busy": True, "error": "Freefall is busy."}
    return await freefall.run_task(
        task,
        task_id="whatsapp",
        provider=config.FREEFALL_PROVIDER,
        max_turns=14,
        timeout=timeout or config.FREEFALL_TIMEOUT,
    )


async def _open_whatsapp_on_group() -> dict[str, Any]:
    """Open WhatsApp Desktop and make sure the PIXI group chat is visible."""
    global _WHATSAPP_OPEN
    if _WHATSAPP_OPEN:
        return {"ok": True, "message": "WhatsApp already open on group."}

    task = (
        f"Open WhatsApp Desktop: press the Windows key, type 'whatsapp', press Enter. "
        f"Wait for WhatsApp Desktop to fully open and show your chat list. Then find "
        f"and open the group chat named exactly '{GROUP}' — use the search field if "
        f"needed, type '{GROUP}', press Enter, and click the group. Once the group "
        f"chat is open and visible, finish."
    )
    res = await _freefall_task(task)
    if res.get("ok"):
        _WHATSAPP_OPEN = True
    return res


async def _capture_chat(path: Path) -> bool:
    """Capture the current WhatsApp chat screen to ``path``."""
    try:
        img = await asyncio.to_thread(ImageGrab.grab)
        img.save(path)
        return True
    except Exception:
        log.debug("whatsapp screenshot failed", exc_info=True)
        return False


_READ_PROMPT = """This is a screenshot of a WhatsApp Desktop group chat named "{group}".

Read the visible chat messages. Identify messages sent by the logged-in user
(PIXI / "Me", typically shown on the right side) versus messages received from
other participants (left side).

Return ONLY JSON:
{"messages":[{"sender":"me"|"contact","text":"...","time":"..."}],"latest_sender":"me"|"contact","latest_text":"..."}

Only include messages you can clearly read. If you cannot read the chat or
WhatsApp is not on the "{group}" group, return {"messages":[]}.
"""


async def _read_latest_message(image_path: Path) -> dict[str, Any]:
    """Use vision to extract the latest message from the WhatsApp chat screenshot."""
    try:
        prompt = _READ_PROMPT.format(group=GROUP)
        out = await agent.vision_json(str(image_path), prompt, timeout=150)
        if isinstance(out, dict) and out.get("messages"):
            return out
    except Exception:
        log.debug("whatsapp vision read failed", exc_info=True)
    return {"messages": []}


# --------------------------------------------------------------------------- #
# sending an update back to the WhatsApp group
# --------------------------------------------------------------------------- #
async def _send_to_group(text: str) -> dict[str, Any]:
    """Send ``text`` as a message in the PIXI WhatsApp group via Freefall."""
    safe = text.replace('"', '\\"')
    task = (
        f"WhatsApp Desktop is open on the '{GROUP}' group chat. Click the message "
        f"input box at the bottom, type exactly: {safe}. Press Enter to send the "
        f"message. Then finish."
    )
    return await _freefall_task(task)


# --------------------------------------------------------------------------- #
# core poll: detect new user message, route through PIXI, reply to group
# --------------------------------------------------------------------------- #
async def poll_once() -> dict[str, Any]:
    """One poll cycle. Returns a summary dict."""
    state = _load_state()
    result: dict[str, Any] = {"ok": True, "new": False, "message": "", "reply": ""}

    # First time: make sure WhatsApp is on the PIXI group.
    if not state.get("initialized"):
        res = await _open_whatsapp_on_group()
        if not res.get("ok"):
            result["ok"] = False
            result["message"] = f"could not open WhatsApp: {res.get('error')}"
            _save_state(state)
            return result
        state["initialized"] = True
        state["last_checked"] = time.time()
        _save_state(state)

    # Capture the current chat.
    snap = DATA / "whatsapp_snapshot.png"
    if not await _capture_chat(snap):
        result["ok"] = False
        result["message"] = "failed to capture WhatsApp screen."
        return result

    # Read messages via vision.
    read = await _read_latest_message(snap)
    messages = read.get("messages") or []
    latest_sender = str(read.get("latest_sender") or "").strip().lower()
    latest_text = str(read.get("latest_text") or "").strip()

    if not latest_text:
        state["last_checked"] = time.time()
        _save_state(state)
        return {"ok": True, "new": False, "message": "no new message read."}

    # Ignore PIXI's own messages and anything already processed.
    is_mine = latest_sender == "me" or latest_text == state.get("last_seen", "")
    latest_hash = _msg_hash(latest_text)
    already_seen = latest_hash == state.get("last_seen_hash", "")

    if is_mine or already_seen:
        state["last_checked"] = time.time()
        _save_state(state)
        return {
            "ok": True,
            "new": False,
            "message": f"ignored (mine={is_mine}, already_seen={already_seen}).",
        }

    # New user message from the PIXI group -> feed into PIXI.
    user_msg = latest_text
    result["new"] = True
    result["message"] = user_msg
    log.info("whatsapp new user message in %s: %s", GROUP, user_msg[:120])

    # Route through PIXI's agent (this routes PC tasks to verified control,
    # chat to normal reply, etc.)
    try:
        reply = await agent.respond(
            user_msg,
            persona_id="pixi",
            lang="auto",
            allow_tools=True,
        )
        reply_text = str(reply.get("reply") or "").strip()
    except Exception as exc:
        log.warning("whatsapp agent reply failed", exc_info=True)
        reply_text = f"I had trouble replying on WhatsApp: {str(exc)[:200]}"

    result["reply"] = reply_text

    # Send the reply back to the WhatsApp group.
    if reply_text:
        send_res = await _send_to_group(reply_text)
        result["sent"] = bool(send_res.get("ok"))
        if not send_res.get("ok"):
            result["send_error"] = send_res.get("error")

    # Remember this message so we never process it again.
    state["last_seen"] = user_msg
    state["last_seen_hash"] = latest_hash
    state["last_checked"] = time.time()
    _save_state(state)

    # Broadcast so the PIXI GUI shows the WhatsApp interaction.
    try:
        await events.broadcast({
            "type": "whatsapp.message",
            "group": GROUP,
            "message": user_msg,
            "reply": reply_text,
            "sent": result.get("sent", False),
        })
    except Exception:
        pass

    return result


async def _loop() -> None:
    global _RUNNING
    _RUNNING = True
    log.info("whatsapp worker started, monitoring group %r every %.0fs", GROUP, POLL_INTERVAL)
    while _RUNNING:
        try:
            await poll_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("whatsapp poll cycle failed")
        await asyncio.sleep(POLL_INTERVAL)


async def start() -> None:
    """Start the background worker (idempotent)."""
    global _TASK
    if _TASK is None or _TASK.done():
        _TASK = asyncio.create_task(_loop())


async def stop() -> None:
    global _RUNNING, _TASK
    _RUNNING = False
    if _TASK is not None and not _TASK.done():
        _TASK.cancel()
        try:
            await _TASK
        except asyncio.CancelledError:
            pass


def status() -> dict[str, Any]:
    state = _load_state()
    return {
        "ok": True,
        "group": GROUP,
        "running": _RUNNING,
        "poll_interval": POLL_INTERVAL,
        "initialized": bool(state.get("initialized")),
        "last_seen": state.get("last_seen", "")[:120],
        "last_checked": state.get("last_checked", 0),
        "freefall_available": freefall.available(),
        "freefall_active": freefall.is_active(),
    }
