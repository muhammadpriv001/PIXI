"""WhatsApp WebSocket bridge server.

Two kinds of clients connect to this server on the same port:

* the Node.js bridge (``whatsapp_bridge.js``) at ``/?role=bridge`` (default),
* the PIXI browser UI at ``/?role=ui``.

The server relays QR/ready events and incoming messages from the bridge to the
UI, and relays ``get_qr`` / ``send_message`` requests from the UI to the bridge.
Incoming messages are also routed through PIXI's agent and the reply is sent
back to WhatsApp through the bridge.  No screenshots are used.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import uuid
from typing import Any

import websockets
from websockets.exceptions import ConnectionClosed

from . import agent, db, mood, stt, voice

log = logging.getLogger("pixi.whatsapp_ws")

WS_HOST = os.environ.get("WHATSAPP_WS_HOST", "0.0.0.0")
WS_PORT = int(os.environ.get("WHATSAPP_WS_PORT") or "8766")

SERVER: "websockets.WebSocketServer | None" = None
BRIDGE_WS = None
BRIDGE_READY = False
LAST_QR: str | None = None
UI_CLIENTS: set = set()
CLIENT_LOCK = asyncio.Lock()
# request_id -> future waiting for a bridge reply (send_result / contacts_result)
PENDING: dict[str, asyncio.Future] = {}


async def _broadcast_ui(payload: dict) -> None:
    """Send a JSON payload to every connected browser UI client."""
    if not UI_CLIENTS:
        return
    message = json.dumps(payload)
    dead = []
    for ws in list(UI_CLIENTS):
        try:
            await ws.send(message)
        except Exception:
            dead.append(ws)
    for ws in dead:
        UI_CLIENTS.discard(ws)


async def _forward_to_bridge(payload: dict) -> None:
    if BRIDGE_WS is None:
        return
    try:
        await BRIDGE_WS.send(json.dumps(payload))
    except Exception:
        log.exception("failed to forward message to WhatsApp bridge")


def is_bridge_ready() -> bool:
    """True when the Node bridge is connected AND WhatsApp client is ready."""
    return BRIDGE_WS is not None and BRIDGE_READY


async def bridge_request(payload: dict[str, Any], timeout: float = 30.0) -> dict[str, Any]:
    """Send a request to the bridge and await its correlated reply.

    Raises ``RuntimeError`` when the bridge is disconnected or does not reply
    in time.  The returned dict is the full reply object (``ok``/``error``...).
    """
    ws = BRIDGE_WS
    if ws is None:
        raise RuntimeError("WhatsApp bridge is not connected. Open PIXI and click Connect Mobile Device if it is not linked.")
    request_id = uuid.uuid4().hex
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()
    PENDING[request_id] = fut
    msg = dict(payload)
    msg["request_id"] = request_id
    try:
        await ws.send(json.dumps(msg))
    except Exception as exc:
        PENDING.pop(request_id, None)
        raise RuntimeError(f"Could not reach the WhatsApp bridge: {exc}") from exc
    try:
        return await asyncio.wait_for(fut, timeout)
    except asyncio.TimeoutError as exc:
        raise RuntimeError("The WhatsApp bridge did not respond in time.") from exc
    finally:
        PENDING.pop(request_id, None)


async def _handle_ui(websocket) -> None:
    """Browser UI connection: only relays requests to the Node bridge."""
    UI_CLIENTS.add(websocket)
    log.info("PIXI UI connected for WhatsApp (%d client/s)", len(UI_CLIENTS))
    try:
        if BRIDGE_READY:
            await websocket.send(json.dumps({"type": "ready"}))
        async for message in websocket:
            try:
                data = json.loads(message)
            except json.JSONDecodeError:
                continue
            kind = data.get("type")
            if kind == "get_qr":
                if BRIDGE_READY:
                    await websocket.send(json.dumps({"type": "ready"}))
                elif LAST_QR:
                    await websocket.send(json.dumps({"type": "qr", "qr": LAST_QR}))
                elif BRIDGE_WS is None:
                    await websocket.send(json.dumps({
                        "type": "status",
                        "message": "Starting WhatsApp bridge… (takes ~15–30 seconds)",
                    }))
                await _forward_to_bridge({"type": "get_qr"})
            elif kind == "send_message":
                await _forward_to_bridge(data)
            elif kind == "send_media":
                await _forward_to_bridge(data)
            elif kind == "set_group_icon":
                await _forward_to_bridge(data)
    except ConnectionClosed:
        pass
    finally:
        UI_CLIENTS.discard(websocket)
        log.info("PIXI UI disconnected from WhatsApp relay")


async def _process_incoming_message(data: dict[str, Any]) -> None:
    """Route one incoming PIXI-group message through the agent and reply via bridge."""
    from_id = str(data.get("from", ""))
    text = str(data.get("text", "")).strip()
    group = str(data.get("group", ""))
    is_voice = bool(data.get("voice"))
    message_id = str(data.get("message_id", "") or "")
    author = str(data.get("author", "") or "")
    speaker = str(data.get("speaker", "") or "")
    if not text:
        return
    try:
        log.info("WhatsApp %smessage from %s in %s: %s",
                 "voice " if is_voice else "", from_id, group or "PIXI", text[:120])

        # In AR mode, treat WhatsApp inputs exactly like AR chatbox input:
        # send them through the same AR command brain/pipeline (no AR-vs-chat split).
        # The input is shown in the AR chatbox (via the ar.external_command
        # payload below), not in the main application chat panel.
        try:
            from . import ar as ar_mod, events
            if ar_mod.ar_mode_active():
                ar_result = await ar_mod.execute_command(
                    text,
                    persona_id="pixi",
                    lang="auto",
                    session_id=f"whatsapp:{from_id}",
                )
                reply_text = str(ar_result.get("reply") or "").strip() or "Done."
                payload = {
                    "type": "ar.external_command",
                    "source": "whatsapp",
                    "text": text,
                    "result": ar_result,
                }
                await _broadcast_ui(payload)
                try:
                    await events.broadcast(payload)
                except Exception:
                    pass
                await _forward_to_bridge({
                    "type": "send_message",
                    "to": from_id,
                    "text": reply_text,
                })
                return
        except Exception:
            log.debug("AR-mode WhatsApp routing failed; falling back to normal flow", exc_info=True)

        # Mirror the incoming message in the browser UI.
        await _broadcast_ui({
            "type": "incoming_message",
            "from": from_id,
            "author": author,
            "fromMe": bool(data.get("fromMe")),
            "text": text,
            "group": group or "PIXI",
            "voice": is_voice,
            "transcript": str(data.get("transcript") or ""),
            "speaker": speaker,
            "message_id": message_id,
            "timestamp": data.get("timestamp"),
        })

        # Ask the routing decider (the brain) to classify the message first,
        # then run the normal respond pipeline with that route hint.  The PIXI
        # group is just another input channel - a message from WhatsApp can be
        # a WhatsApp send, a Spotify command, a PC control request, or plain
        # chat, and the decider decides which.
        route_hint = ""
        async def _decide_and_respond() -> dict[str, Any]:
            nonlocal route_hint
            try:
                route_hint = await agent.decide_route(text)
            except Exception:
                route_hint = ""
            return await agent.respond(
                text,
                persona_id="pixi",
                lang="auto",
                allow_tools=True,
                context_key=f"whatsapp:{from_id}",
                route=route_hint,
                mood_info=data.get("voice_mood") or None,
                notify={"channel": "whatsapp", "to": from_id, "group": group or "PIXI"},
            )

        task = asyncio.create_task(_decide_and_respond())
        # Bare numbers (contact disambiguation picks) reply instantly with
        # the final result; no need for a separate "working on it" ack.
        bare_pick = bool(re.fullmatch(r"\s*\d{1,2}\s*[\.\)]?\s*", text or ""))
        ack = ""
        if not bare_pick:
            try:
                ack = await agent.quick_ack(text)
            except Exception:
                ack = ""
        if not ack:
            ack = "Got it — I'm working on this now."
        await _forward_to_bridge({
            "type": "send_message",
            "to": from_id,
            "text": ack,
        })

        # Wait for the task to finish and send the final structured reply.
        try:
            reply = await task
            reply_text = str(reply.get("reply") or "").strip()
        except Exception as exc:
            log.exception("agent reply failed")
            reply_text = f"I had trouble replying: {str(exc)[:200]}"

        if reply_text:
            await _forward_to_bridge({
                "type": "send_message",
                "to": from_id,
                "text": reply_text,
            })
        else:
            # Always send something back so the user knows PIXI finished.
            await _forward_to_bridge({
                "type": "send_message",
                "to": from_id,
                "text": "Done.",
            })
    except Exception:
        log.exception("failed to process incoming WhatsApp message")


def _voice_language() -> str:
    try:
        return str(db.get_setting("user_language", "auto") or "auto")
    except Exception:
        return "auto"


async def _process_incoming_voice(data: dict[str, Any]) -> None:
    """Voice note pipeline: audio -> Google transcript -> voiceprint -> agent.

    The transcript is only forwarded to the normal message pipeline when the
    speaker passes the same enrolled-voiceprint check used by microphone input.
    """
    from_id = str(data.get("from", ""))
    group = str(data.get("group", "") or "PIXI")
    author = str(data.get("author", "") or from_id)
    message_id = str(data.get("message_id", "") or "")
    b64 = str(data.get("data", "") or "")
    mimetype = str(data.get("mimetype", "") or "audio/ogg")
    base = {
        "from": from_id,
        "author": author,
        "group": group,
        "message_id": message_id,
        "timestamp": data.get("timestamp"),
        "duration": data.get("duration") or 0,
        "mimetype": mimetype,
    }

    async def emit(stage: str, **extra: Any) -> None:
        await _broadcast_ui({
            "type": "incoming_voice",
            "stage": stage,
            **base,
            **extra,
        })

    try:
        log.info("WhatsApp voice message from %s in %s (%d base64 chars)", author, group, len(b64))
        await emit("received", ok=True, status="Voice message received — transcribing…")
        bridge_error = str(data.get("error") or "")
        if bridge_error:
            await emit("error", ok=False, error=bridge_error,
                       status="Could not download the voice message audio.")
            return
        if not b64:
            await emit("error", ok=False, error="empty_audio",
                       status="Voice message had no audio data.")
            return
        if len(b64) > 32 * 1024 * 1024:
            await emit("error", ok=False, error="too_large",
                       status="Voice message is too large to process.")
            return
        try:
            raw = base64.b64decode(b64, validate=False)
        except Exception as exc:
            log.warning("could not decode WhatsApp voice message: %s", exc)
            await emit("error", ok=False, error="bad_audio",
                       status="Could not decode the voice message.")
            return
        if not raw:
            await emit("error", ok=False, error="empty_audio",
                       status="Voice message had no audio data.")
            return

        await emit("transcribing", ok=True, status="Transcribing voice message…")

        def _convert_and_transcribe() -> tuple[bytes, str, str]:
            wav = stt.to_wav16k(raw)
            text, err = stt.transcribe_google(wav, _voice_language())
            return wav, text, err

        try:
            wav, text, stt_error = await asyncio.to_thread(_convert_and_transcribe)
        except Exception as exc:
            log.warning("WhatsApp voice message conversion failed: %s", exc)
            await emit("error", ok=False, error="bad_audio",
                       status="Could not decode the voice message audio.")
            return

        if stt_error or not text:
            log.warning("WhatsApp voice transcription failed: %s", stt_error or "empty")
            friendly = {
                "silent": "I couldn't hear any speech in that voice message.",
                "too_short": "That voice message was too short to understand.",
                "unintelligible": "I couldn't understand that voice message. Please try again.",
                "network": "Google Web Speech is unreachable right now. Please try again.",
                "bad_audio": "I couldn't decode that voice message audio.",
            }.get(stt_error, "I couldn't transcribe that voice message.")
            await emit("error", ok=False, error=stt_error or "empty_text",
                       status=f"Transcription failed ({stt_error or 'empty'}).")
            await _forward_to_bridge({"type": "send_message", "to": from_id, "text": friendly})
            return

        await emit("verifying", ok=True,
                   status="Transcript ready — checking speaker voiceprint…")

        try:
            check = await asyncio.to_thread(voice.verify, wav)
        except Exception as exc:
            log.exception("WhatsApp voice verification failed: %s", exc)
            await emit("error", ok=False, error="verify_failed",
                       status="Voiceprint verification failed.")
            return

        if not check.get("ok"):
            reason = str(check.get("reason") or "not_recognised")
            log.warning("WhatsApp voice message rejected for %s: %s", author, reason)
            status = ("No voiceprint is enrolled yet — voice input is ignored."
                      if reason == "no_models" else
                      "Voice not recognised — ignored (speaker not authorised).")
            await emit("denied", ok=False, reason=reason, speaker=None,
                       score=check.get("score"), scores=check.get("scores", []),
                       status=status)
            if reason == "no_models":
                await _forward_to_bridge({
                    "type": "send_message",
                    "to": from_id,
                    "text": "I received your voice message, but no voiceprint is enrolled yet. "
                            "Enroll your voice in PIXI Settings, then try again.",
                })
            return

        speaker = str(check.get("speaker") or "owner")
        log.info("WhatsApp voice message verified for %s (score %.2f): %s",
                 speaker, float(check.get("score") or 0.0), text[:120])

        # Match the normal microphone pipeline: voice tone feeds PIXI's mood.
        voice_mood: dict[str, Any] | None = None
        try:
            tone = await asyncio.to_thread(mood.analyze_audio, wav)
            mood.set_last_voice(tone)
            voice_mood = mood.fuse({}, tone)
        except Exception:
            voice_mood = None

        await emit("verified", ok=True, speaker=speaker, score=check.get("score"),
                   text=text, transcript=text,
                   mood=voice_mood,
                   status=f"Voice verified ({speaker}) — {text}")

        # Hand the verified transcript to the exact same pipeline as a normal
        # WhatsApp text message / microphone voice input.
        await _process_incoming_message({
            **data,
            "text": text,
            "voice": True,
            "transcript": text,
            "speaker": speaker,
            "voice_mood": voice_mood,
        })
    except Exception:
        log.exception("failed to process incoming WhatsApp voice message")
        try:
            await emit("error", ok=False, error="internal",
                       status="Failed to process the voice message.")
        except Exception:
            pass


async def _handle_bridge(websocket) -> None:
    """Node.js bridge connection: QR/ready events and incoming messages."""
    global BRIDGE_WS, BRIDGE_READY, LAST_QR

    async with CLIENT_LOCK:
        old = BRIDGE_WS
        BRIDGE_WS = websocket
        BRIDGE_READY = False
        LAST_QR = None
    if old is not None and old is not websocket:
        try:
            await old.close()
        except Exception:
            pass

    log.info("WhatsApp bridge connected from %s", websocket.remote_address)
    try:
        async for message in websocket:
            try:
                data = json.loads(message)
            except json.JSONDecodeError:
                continue

            kind = data.get("type")

            # Correlated RPC replies from the bridge.
            if kind in ("send_result", "contacts_result", "icon_result"):
                rid = str(data.get("request_id") or "")
                fut = PENDING.get(rid) if rid else None
                if fut is not None and not fut.done():
                    fut.set_result(data)
                continue

            if kind == "ready":
                BRIDGE_READY = True
                LAST_QR = None
                await _broadcast_ui(data)
                continue

            if kind == "status":
                await _broadcast_ui(data)
                continue

            # QR events are pure UI notifications.
            if kind == "qr":
                LAST_QR = str(data.get("qr") or "") or None
                await _broadcast_ui(data)
                continue

            if kind == "incoming_voice":
                asyncio.create_task(_process_incoming_voice(data))
                continue

            if kind != "incoming_message":
                continue

            # Process each incoming message in its own task.  The bridge read
            # loop must stay free to receive correlated RPC replies
            # (send_result / contacts_result) while an agent response is being
            # produced; awaiting the agent here would deadlock bridge_request().
            asyncio.create_task(_process_incoming_message(data))
    except ConnectionClosed:
        pass
    finally:
        async with CLIENT_LOCK:
            if BRIDGE_WS is websocket:
                BRIDGE_WS = None
                BRIDGE_READY = False
                LAST_QR = None
        # Fail any in-flight RPCs so callers don't hang until timeout.
        for rid, fut in list(PENDING.items()):
            if not fut.done():
                fut.set_exception(RuntimeError("WhatsApp bridge disconnected."))
            PENDING.pop(rid, None)
    log.info("WhatsApp bridge disconnected")


def _request_path(websocket) -> str:
    """Return the request path+query across websockets library versions."""
    request = getattr(websocket, "request", None)
    path = getattr(request, "path", None)
    if path is None:
        path = getattr(websocket, "path", "")
    return path or ""


async def _handle_client(websocket):
    """Dispatch a connection based on its ``?role=`` query parameter.

    Only an explicit ``role=bridge`` connection (the Node.js bridge) may act
    as the bridge; every other client (including stale browser tabs) is
    treated as a read-only UI listener.
    """
    path = _request_path(websocket)
    if "role=bridge" in path:
        await _handle_bridge(websocket)
    else:
        await _handle_ui(websocket)


async def start() -> None:
    """Start the WebSocket server (idempotent)."""
    global SERVER
    if SERVER is not None:
        return
    SERVER = await websockets.serve(
        _handle_client,
        WS_HOST,
        WS_PORT,
        max_size=32 * 1024 * 1024,
    )
    log.info("WhatsApp WebSocket server listening on %s:%d", WS_HOST, WS_PORT)


async def stop() -> None:
    """Stop the WebSocket server."""
    global SERVER, BRIDGE_WS, BRIDGE_READY
    if SERVER is not None:
        SERVER.close()
        await SERVER.wait_closed()
        SERVER = None
    for ws in list(UI_CLIENTS):
        try:
            await ws.close()
        except Exception:
            pass
    UI_CLIENTS.clear()
    for rid, fut in list(PENDING.items()):
        if not fut.done():
            fut.set_exception(RuntimeError("WhatsApp WS server stopped."))
        PENDING.pop(rid, None)
    if BRIDGE_WS is not None:
        try:
            await BRIDGE_WS.close()
        except Exception:
            pass
        BRIDGE_WS = None
    BRIDGE_READY = False


def is_running() -> bool:
    return SERVER is not None


def has_bridge() -> bool:
    """True when the Node.js WhatsApp bridge is connected."""
    return BRIDGE_WS is not None
