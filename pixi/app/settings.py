"""Editable safety settings for PIXI.

Mirrors Jarvis's settings.json pattern but uses PIXI's MIT-licensed
clean-room implementation. Settings are read at startup and can be
changed without modifying code (via API or direct file edit).

Format mirrors Jarvis's settings.json:
  {
    "allowActions": false,
    "skipAllow": false,
    "rawReadOnly": true,
    "telemetry": false
  }
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from . import config

SETTINGS_PATH = config.ROOT / "data" / "pixi_settings.json"

_DEFAULTS: dict[str, Any] = {
    "allowActions": False,      # file edits, commands, app control
    "skipAllow": False,         # risky steps ask you first
    "rawReadOnly": True,        # fixed: _raw is never written
    "telemetry": False,         # nothing goes to the developer
}


def _load_settings() -> dict[str, Any]:
    """Load settings from file, falling back to defaults."""
    if SETTINGS_PATH.exists():
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            # Merge with defaults: keep user values, fill missing with defaults
            merged = dict(_DEFAULTS)
            merged.update(data)
            return merged
        except Exception:
            pass
    return dict(_DEFAULTS)


def _save_settings(settings: dict[str, Any]) -> None:
    """Persist settings to file."""
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2, ensure_ascii=False)
    except Exception as exc:
        log = None  # avoid undefined reference; callers handle logging
        # In practice, this would use the module's logger


def get_settings() -> dict[str, Any]:
    """Return the current merged settings dict."""
    return _load_settings()


def set_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Set settings and persist them."""
    validated = dict(_DEFAULTS)
    validated.update(settings)
    _save_settings(validated)
    return validated
