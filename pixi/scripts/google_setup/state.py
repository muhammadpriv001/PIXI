from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
STATE_PATH = DATA / "google_setup_state.json"


def _default() -> dict[str, Any]:
    return {
        "status": "idle",  # idle|running|paused|error|done
        "stage": "start",
        "message": "",
        "needs_user_action": False,
        "action": "",
        "error": "",
        "project_id": "",
        "client_id": "",
        "updated_at": int(time.time()),
        "history": [],
    }


def load() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return _default()
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        base = _default()
        base.update(data if isinstance(data, dict) else {})
        return base
    except Exception:
        return _default()


def save(data: dict[str, Any]) -> dict[str, Any]:
    DATA.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = int(time.time())
    STATE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def set_stage(stage: str, message: str = "", *, status: str | None = None,
              needs_user_action: bool = False, action: str = "", error: str = "", **extra: Any) -> dict[str, Any]:
    data = load()
    data["stage"] = stage
    data["message"] = message
    if status is not None:
        data["status"] = status
    data["needs_user_action"] = needs_user_action
    data["action"] = action
    data["error"] = error
    data.update(extra)
    hist = data.get("history") or []
    hist.append({"ts": int(time.time()), "stage": stage, "status": data.get("status"), "message": message, "error": error})
    data["history"] = hist[-100:]
    return save(data)
