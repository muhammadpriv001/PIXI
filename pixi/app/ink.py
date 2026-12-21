"""Constrained ink / walkthrough overlay payloads.

The model can ask PIXI to annotate the screen or guide the user through steps.
It cannot inject HTML, scripts or arbitrary elements: every mark is one of a
small set of drawing primitives with bounded text and normalised 0..1
coordinates, validated by :mod:`policy`.  The browser overlay (``ink.js``)
renders these primitives on an SVG/HTML layer that never blocks clicks
except for walkthrough navigation buttons.
"""
from __future__ import annotations

from typing import Any

from . import policy

MAX_ACTIONS = 60
MAX_STEPS = 24
MAX_TEXT = 800
MAX_ITEMS = 30
MAX_ROWS = 40

POSITION_KINDS = {
    "point", "target", "ring", "frame", "underline", "strike", "check", "cross",
    "connect", "arrow", "line", "circle", "rect", "spotlight", "highlight",
}
TEXT_KINDS = {"label", "write", "note"}
PANEL_KINDS = {"card", "note", "list", "timeline", "table", "flow"}
_COLORS = {
    "teal": "#2dd4bf", "cyan": "#22d3ee", "amber": "#f59e0b", "red": "#ef4444",
    "green": "#22c55e", "violet": "#a78bfa", "white": "#f8fafc", "blue": "#60a5fa",
}

_LAST: dict[str, Any] = {}


def _num(value: Any) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if f != f:  # NaN
        return None
    return f


def _unit(value: Any, default: float = 0.5) -> float:
    f = _num(value)
    if f is None:
        return default
    # Accept a 0..100 or 0..1000 grid and normalise it only when clearly larger.
    if 1.0 < f <= 1000.0:
        # If any coordinate pair is in 0..1 we never get here; otherwise models
        # often send percentages or pixels.  Clamp to the edge rather than
        # guessing a scale wrong.
        f = min(1.0, f / 1000.0) if f > 100.0 else min(1.0, f / 100.0)
    return max(0.0, min(1.0, f))


def _text(value: Any, limit: int = MAX_TEXT) -> str:
    s = str(value or "").replace("\x00", "").strip()
    return s[:limit]


def _clean_items(value: Any, limit: int = MAX_ITEMS) -> list[str]:
    if not isinstance(value, list):
        return []
    return [_text(v, 240) for v in value if str(v or "").strip()][:limit]


def _clean_rows(value: Any) -> list[list[str]]:
    if not isinstance(value, list):
        return []
    rows: list[list[str]] = []
    for row in value[:MAX_ROWS]:
        if isinstance(row, (list, tuple)):
            rows.append([_text(c, 160) for c in list(row)[:8]])
        elif isinstance(row, dict):
            rows.append([_text(v, 160) for v in list(row.values())[:8]])
    return rows


def _point(action: dict[str, Any], key: str = "at") -> list[float] | None:
    at = action.get(key)
    if isinstance(at, (list, tuple)) and len(at) >= 2:
        return [_unit(at[0]), _unit(at[1])]
    if key == "at" and ("x" in action or "y" in action):
        return [_unit(action.get("x")), _unit(action.get("y"))]
    return None


def _rect(action: dict[str, Any]) -> list[float] | None:
    rect = action.get("rect")
    if isinstance(rect, (list, tuple)) and len(rect) >= 4:
        x, y = _unit(rect[0]), _unit(rect[1])
        w, h = _unit(rect[2], 0.2), _unit(rect[3], 0.1)
        return [x, y, max(0.001, w), max(0.001, h)]
    if all(k in action for k in ("x", "y", "w", "h")):
        return [_unit(action.get("x")), _unit(action.get("y")),
                max(0.001, _unit(action.get("w"), 0.2)), max(0.001, _unit(action.get("h"), 0.1))]
    return None


def _color(value: Any, default: str = "teal") -> str:
    s = str(value or "").strip().lower()
    if s in _COLORS:
        return s
    if s.startswith("#") and len(s) in (4, 7) and all(c in "0123456789abcdef" for c in s[1:]):
        return s
    return default


def normalize_action(raw: Any, index: int = 0) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(raw, dict):
        return None, "Each draw action must be an object."
    kind = str(raw.get("kind") or "").strip().lower()
    if not kind:
        return None, "Draw action is missing a kind."
    decision = policy.check_draw_action(raw)
    if decision.level == policy.DENY:
        return None, decision.reason
    out: dict[str, Any] = {"kind": kind, "id": int(raw.get("id") or index + 1)}
    point = _point(raw, "at")
    if point is None and "x" not in raw and "y" not in raw and kind not in PANEL_KINDS:
        point = _point(raw, "to")
    if point:
        out["x"], out["y"] = point[0], point[1]
    rect = _rect(raw)
    if rect:
        out["x"], out["y"], out["w"], out["h"] = rect
    if kind in ("arrow", "line", "connect", "flow"):
        to = _point(raw, "to")
        if to:
            out["x2"], out["y2"] = to[0], to[1]
        elif "x2" in raw and "y2" in raw:
            out["x2"], out["y2"] = _unit(raw.get("x2")), _unit(raw.get("y2"))
    text = _text(raw.get("text") or raw.get("label"))
    if text:
        out["text"] = text
    items = _clean_items(raw.get("items"))
    if items:
        out["items"] = items
    rows = _clean_rows(raw.get("rows"))
    if rows:
        out["rows"] = rows
    if raw.get("title"):
        out["title"] = _text(raw.get("title"), 160)
    if raw.get("color") or raw.get("colour"):
        out["color"] = _color(raw.get("color") or raw.get("colour"))
    for key in ("duration", "delay", "pulse"):
        if key in raw:
            v = _num(raw.get(key))
            if v is not None:
                out[key] = max(0.0, min(120.0, v))
    if raw.get("step") is not None:
        v = _num(raw.get("step"))
        if v is not None:
            out["step"] = max(0, min(MAX_STEPS, int(v)))
    return out, ""


def normalize_steps(raw: Any) -> tuple[list[dict[str, Any]], str]:
    if not isinstance(raw, list) or not raw:
        return [], "A walkthrough needs at least one step."
    if len(raw) > MAX_STEPS:
        return [], f"A walkthrough can have at most {MAX_STEPS} steps."
    steps: list[dict[str, Any]] = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            return [], "Each walkthrough step must be an object."
        title = _text(item.get("title") or f"Step {i + 1}", 160)
        body = _text(item.get("body") or item.get("text") or "")
        if not title and not body:
            return [], "Walkthrough steps need a title or body."
        step: dict[str, Any] = {"title": title, "body": body}
        rect = _rect(item.get("target") or item.get("rect") or {})
        if rect:
            step["target"] = rect
        elif isinstance(item.get("target"), (list, tuple)) and len(item["target"]) >= 2:
            pt = _point(item, "target") or [0.5, 0.5]
            step["target"] = [pt[0], pt[1], 0.001, 0.001]
        if item.get("action"):
            act, err = normalize_action(item.get("action"), i)
            if err:
                return [], err
            if act:
                step["action"] = act
        steps.append(step)
    return steps, ""


def build(actions: Any = None, *, mode: str = "draw", title: str = "",
          steps: Any = None, ttl: float | None = None,
          walkthrough: bool = False) -> dict[str, Any]:
    """Validate and normalise an overlay payload for the browser."""
    is_walk = bool(walkthrough) or str(mode).lower() == "walkthrough" or steps is not None
    payload: dict[str, Any] = {
        "type": "ink", "mode": "walkthrough" if is_walk else "draw",
        "title": _text(title, 120),
    }
    if is_walk:
        clean_steps, err = normalize_steps(steps if steps is not None else actions)
        if err:
            return {"ok": False, "error": err}
        payload["steps"] = clean_steps
    else:
        if not isinstance(actions, list) or not actions:
            return {"ok": False, "error": "Give at least one draw action."}
        if len(actions) > MAX_ACTIONS:
            return {"ok": False, "error": f"At most {MAX_ACTIONS} draw actions per overlay."}
        out: list[dict[str, Any]] = []
        for i, raw in enumerate(actions):
            act, err = normalize_action(raw, i)
            if err:
                return {"ok": False, "error": err}
            if act:
                out.append(act)
        payload["actions"] = out
    if ttl is not None:
        try:
            payload["ttl"] = max(1.0, min(600.0, float(ttl)))
        except Exception:
            pass
    else:
        payload["ttl"] = 0  # stays until cleared
    return {"ok": True, "payload": payload}


def remember(payload: dict[str, Any]) -> dict[str, Any]:
    _LAST.clear()
    _LAST.update(payload)
    return dict(_LAST)


def state() -> dict[str, Any]:
    return dict(_LAST)


def clear() -> None:
    _LAST.clear()
