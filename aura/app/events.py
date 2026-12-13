"""Tiny WebSocket hub for live events (tool runs, approvals, status)."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import WebSocket

CLIENTS: set[WebSocket] = set()
_lock = asyncio.Lock()


async def connect(ws: WebSocket) -> None:
    await ws.accept()
    async with _lock:
        CLIENTS.add(ws)


async def disconnect(ws: WebSocket) -> None:
    async with _lock:
        CLIENTS.discard(ws)


async def broadcast(payload: dict[str, Any]) -> None:
    dead: list[WebSocket] = []
    for ws in list(CLIENTS):
        try:
            await ws.send_text(json.dumps(payload, ensure_ascii=False, default=str))
        except Exception:
            dead.append(ws)
    for ws in dead:
        await disconnect(ws)


def count() -> int:
    return len(CLIENTS)
