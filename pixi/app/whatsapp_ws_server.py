"""WhatsApp WebSocket bridge server.

Runs as a background task inside PIXI. Accepts WebSocket connections from the
Node.js WhatsApp bridge (pixi/app/whatsapp_bridge.js), forwards incoming
messages to PIXI's agent, and sends PIXI's replies back to WhatsApp.

No screenshots are used — messages flow directly between WhatsApp Web and PIXI
over WebSocket.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import websockets

from . import agent
from .config import DATA

log = logging.getLogger("pixi.whatsapp_ws")

WS_HOST = os.environ.get("WHATSAPP_WS_HOST", "0.0.0.0")
WS_PORT = int(os.environ.get("WHATSAPP_WS_PORT") or "8766")

SERVER: websockets.WebSocketServer | None = None
CLIENT_WS: websockets.WebSocketServerProtocol | None = None
CLIENT_LOCK = asyncio.Lock()


async def _handle_client(websocket, path):
    """Handle a connection from the Node.js WhatsApp bridge."""
    global CLIENT_WS
    async with CLIENT_LOCK:
        if CLIENT_WS is not None:
            try:
                await websocket.close()
            except Exception:
                pass
            return
        CLIENT_WS = websocket
    log.info("WhatsApp bridge connected from %s", websocket.remote_address)
    try:
        async for message in websocket:
            try:
                data = json.loads(message)
            except json.JSONDecodeError:
                continue

            if data.get("type") != "incoming_message":
                continue

            from_id = str(data.get("from", ""))
            text = str(data.get("text", "")).strip()
            group = str(data.get("group", ""))
            if not text:
                continue

            log.info("WhatsApp message from %s: %s", from_id, text[:120])

            # Route through PIXI's agent (PC tasks go to verified control,
            # chat goes to normal reply).
            try:
                reply = await agent.respond(
                    text,
                    persona_id="pixi",
                    lang="auto",
                    allow_tools=True,
                )
                reply_text = str(reply.get("reply") or "").strip()
            except Exception as exc:
                log.exception("agent reply failed")
                reply_text = f"I had trouble replying: {str(exc)[:200]}"

            # Send the reply back to WhatsApp via the bridge.
            if reply_text and CLIENT_WS is not None:
                try:
                    await CLIENT_WS.send(json.dumps({
                        "type": "send_message",
                        "to": from_id,
                        "text": reply_text,
                    }))
                except Exception:
                    log.exception("failed to send reply via WebSocket")
    except websockets.ConnectionClosed:
        pass
    finally:
        async with CLIENT_LOCK:
            if CLIENT_WS is websocket:
                CLIENT_WS = None
    log.info("WhatsApp bridge disconnected")


async def start() -> None:
    """Start the WebSocket server (idempotent)."""
    global SERVER
    if SERVER is not None:
        return
    SERVER = await websockets.serve(_handle_client, WS_HOST, WS_PORT)
    log.info("WhatsApp WebSocket server listening on %s:%d", WS_HOST, WS_PORT)


async def stop() -> None:
    """Stop the WebSocket server."""
    global SERVER, CLIENT_WS
    if SERVER is not None:
        SERVER.close()
        await SERVER.wait_closed()
        SERVER = None
    if CLIENT_WS is not None:
        try:
            await CLIENT_WS.close()
        except Exception:
            pass
        CLIENT_WS = None


def is_running() -> bool:
    return SERVER is not None
