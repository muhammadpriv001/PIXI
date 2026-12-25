"""Screenshot grounding and action-loop guards for desktop automation.

Independent PIXI implementation of reliability ideas:
- convert model screenshot coordinates to physical screen coordinates safely;
- reject screenshots that do not match the window aspect ratio, are stale,
  or belong to an older turn;
- rematch UI Automation control ids after the page changes;
- stop repeated actions that do not change the screen;
- keep automation away from password/terminal/banking applications.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

# --------------------------------------------------------------------------- #
# desktop mode (Desktop / Whole Screen preview in the PIXI app box)
# --------------------------------------------------------------------------- #
_DESKTOP_MODE = False
_DESKTOP_MODE_UPDATED = 0.0
_DPI_AWARE_ATTEMPTED = False


def _ensure_dpi_aware() -> None:
    """Work in physical screen pixels so bounds match GDI/automation coords."""
    global _DPI_AWARE_ATTEMPTED
    if _DPI_AWARE_ATTEMPTED or sys.platform != "win32":
        return
    _DPI_AWARE_ATTEMPTED = True
    try:
        user32 = ctypes.windll.user32
        try:
            user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                try:
                    user32.SetProcessDPIAware()
                except Exception:
                    pass
    except Exception:
        pass


def set_desktop_mode(active: bool) -> bool:
    """Record whether the frontend currently has Desktop (Whole Screen) open."""
    global _DESKTOP_MODE, _DESKTOP_MODE_UPDATED
    _DESKTOP_MODE = bool(active)
    _DESKTOP_MODE_UPDATED = time.time()
    return _DESKTOP_MODE


def is_desktop_mode() -> bool:
    return bool(_DESKTOP_MODE)


def desktop_mode_state() -> dict[str, Any]:
    displays = desktop_displays()
    return {
        "desktop_mode": bool(_DESKTOP_MODE),
        "updated": _DESKTOP_MODE_UPDATED,
        "primary": primary_desktop_bounds(),
        "secondary": secondary_desktop_bounds(),
        "has_secondary": bool(displays.get("has_secondary")),
        "displays": displays.get("displays") or [],
    }


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", ctypes.c_uint),
        ("szDevice", ctypes.c_wchar * 32),
    ]


def desktop_displays() -> dict[str, Any]:
    """Enumerate all Windows displays, separating primary (PIXI) and secondary (NOCA)."""
    primary_bounds = primary_desktop_bounds()
    fallback_primary = {
        "index": 0,
        "device": r"\\.\DISPLAY1",
        "primary": True,
        "bounds": list(primary_bounds),
        "work": list(primary_bounds),
        "x": primary_bounds[0],
        "y": primary_bounds[1],
        "width": max(1, primary_bounds[2] - primary_bounds[0]),
        "height": max(1, primary_bounds[3] - primary_bounds[1]),
    }
    if sys.platform != "win32":
        return {
            "displays": [fallback_primary],
            "primary": fallback_primary,
            "secondary": None,
            "has_secondary": False,
            "automation_target": fallback_primary,
        }
    _ensure_dpi_aware()
    found: list[dict[str, Any]] = []
    try:
        user32 = ctypes.windll.user32
        MonitorEnumProc = ctypes.WINFUNCTYPE(
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(_RECT),
            ctypes.c_longlong,
        )

        def _cb(hmon, _hdc, _lprect, _lparam):
            info = _MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
            if user32.GetMonitorInfoW(ctypes.c_void_p(hmon), ctypes.byref(info)):
                m = info.rcMonitor
                w = info.rcWork
                is_prim = bool(info.dwFlags & 1)
                found.append({
                    "index": len(found),
                    "device": str(info.szDevice or ""),
                    "primary": is_prim,
                    "bounds": [int(m.left), int(m.top), int(m.right), int(m.bottom)],
                    "work": [int(w.left), int(w.top), int(w.right), int(w.bottom)],
                    "x": int(m.left),
                    "y": int(m.top),
                    "width": max(1, int(m.right - m.left)),
                    "height": max(1, int(m.bottom - m.top)),
                })
            return 1

        user32.EnumDisplayMonitors(None, None, MonitorEnumProc(_cb), 0)
    except Exception:
        found = []

    if not found:
        found = [fallback_primary]
    primary = next((d for d in found if d.get("primary")), found[0])
    secondary = next((d for d in found if not d.get("primary")), None)
    return {
        "displays": found,
        "primary": primary,
        "secondary": secondary,
        "has_secondary": secondary is not None,
        "automation_target": secondary if secondary is not None else primary,
    }


def has_secondary_display() -> bool:
    return bool(desktop_displays().get("has_secondary"))


def secondary_desktop_bounds() -> tuple[int, int, int, int]:
    """Physical-pixel bounds (left, top, right, bottom) of the secondary monitor (NOCA target).
    Falls back to the primary desktop when no second monitor is connected."""
    info = desktop_displays()
    target = info.get("secondary") or info.get("primary")
    if isinstance(target, dict) and isinstance(target.get("bounds"), list) and len(target["bounds"]) == 4:
        b = target["bounds"]
        return (int(b[0]), int(b[1]), int(b[2]), int(b[3]))
    return primary_desktop_bounds()


def secondary_desktop_work_area() -> tuple[int, int, int, int]:
    """Physical-pixel work area of the secondary monitor (or primary fallback)."""
    info = desktop_displays()
    target = info.get("secondary") or info.get("primary")
    if isinstance(target, dict) and isinstance(target.get("work"), list) and len(target["work"]) == 4:
        w = target["work"]
        return (int(w[0]), int(w[1]), int(w[2]), int(w[3]))
    return secondary_desktop_bounds()


def secondary_desktop_rect() -> dict[str, int]:
    l, t, r, b = secondary_desktop_bounds()
    return {"x": l, "y": t, "width": max(1, r - l), "height": max(1, b - t)}


def second_desktop_instruction(kind: str = "automation") -> str:
    """Prompt constraint keeping NOCA strictly on the second monitor while
    leaving PIXI's Electron window on the primary monitor untouched."""
    info = desktop_displays()
    prim = info.get("primary") or {}
    sec = info.get("secondary")
    pl, pt, pr, pb = (prim.get("bounds") or list(primary_desktop_bounds()))[:4]
    if sec:
        sl, st, sr, sb = sec["bounds"][:4]
        return (
            f"IMPORTANT MULTI-DISPLAY ISOLATION: PIXI's Electron UI lives on Monitor 1 "
            f"(primary: x={pl}..{pr}, y={pt}..{pb}) and must NEVER be clicked, focused, moved, or closed. "
            f"Perform ALL {kind} strictly on Monitor 2 (secondary automation desktop: "
            f"x={sl}..{sr}, y={st}..{sb}, {sr - sl}x{sb - st}). "
            f"Applications are opened full-window maximized on Monitor 2. "
            f"If you launch any new window, ensure it is placed and maximized on Monitor 2."
        )
    return (
        f"IMPORTANT: Only one monitor is currently detected (x={pl}..{pr}, y={pt}..{pb}). "
        f"Avoid closing or modifying PIXI's own window while performing {kind}."
    )


def primary_desktop_bounds() -> tuple[int, int, int, int]:
    """Physical-pixel bounds (left, top, right, bottom) of the primary desktop."""
    if sys.platform != "win32":
        return (0, 0, 1920, 1080)
    _ensure_dpi_aware()
    try:
        user32 = ctypes.windll.user32
        w = int(user32.GetSystemMetrics(0))
        h = int(user32.GetSystemMetrics(1))
        if w > 0 and h > 0:
            return (0, 0, w, h)
    except Exception:
        pass
    try:
        user32 = ctypes.windll.user32
        rect = (ctypes.c_long * 4)()
        if user32.SystemParametersInfoW(0x0030, 0, rect, 0) and rect[2] > rect[0] and rect[3] > rect[1]:
            return (0, 0, int(rect[2]), int(rect[3]))
    except Exception:
        pass
    return (0, 0, 1920, 1080)


def primary_desktop_rect() -> dict[str, int]:
    l, t, r, b = primary_desktop_bounds()
    return {"x": l, "y": t, "width": max(1, r - l), "height": max(1, b - t)}


def intersect_bounds(bounds: Iterable[float] | None,
                     area: tuple[float, float, float, float] | None = None) -> list[int] | None:
    """Intersect (left, top, right, bottom) bounds with the primary desktop."""
    if bounds is None:
        return list(primary_desktop_bounds()) if area is None else [int(v) for v in area]
    try:
        l, t, r, b = (int(round(float(v))) for v in list(bounds)[:4])
    except Exception:
        return None
    al, at, ar, ab = area if area is not None else primary_desktop_bounds()
    nl, nt, nr, nb = max(l, int(round(al))), max(t, int(round(at))), min(r, int(round(ar))), min(b, int(round(ab)))
    if nr <= nl or nb <= nt:
        return None
    return [nl, nt, nr, nb]


def primary_only_instruction(kind: str = "automation") -> str:
    """Prompt constraint added whenever the Desktop (Whole Screen) view is open."""
    if not is_desktop_mode():
        return ""
    l, t, r, b = primary_desktop_bounds()
    return (
        f"Desktop (Whole Screen) mode is active. Restrict ALL {kind} activity strictly to the "
        f"primary desktop area: x from {l} to {r}, y from {t} to {b} (primary monitor only). "
        "Never move, click, drag, scroll, type into, or capture anything on secondary monitors "
        "or outside the primary desktop bounds."
    )

# Executables we never automate: typing/clicking inside them can expose
# credentials or run arbitrary commands.  Users can still use them manually.
HANDS_OFF_APPS: dict[str, str] = {
    "cmd": "Command Prompt", "cmd.exe": "Command Prompt",
    "powershell": "PowerShell", "powershell.exe": "PowerShell",
    "pwsh": "PowerShell", "pwsh.exe": "PowerShell",
    "conhost": "Console Host", "conhost.exe": "Console Host",
    "wt": "Windows Terminal", "windowsterminal": "Windows Terminal",
    "windowsterminal.exe": "Windows Terminal", "mintty": "Terminal",
    "mintty.exe": "Terminal", "bash": "Bash", "wsl": "WSL",
    "keepass": "KeePass", "keepass.exe": "KeePass", "keepassxc": "KeePassXC",
    "keepassxc.exe": "KeePassXC", "1password": "1Password", "1password.exe": "1Password",
    "bitwarden": "Bitwarden", "bitwarden.exe": "Bitwarden",
    "lastpass": "LastPass", "dashlane": "Dashlane",
    "logincert": "Windows credential prompt", "credentialui": "Windows credential prompt",
    "consent": "Windows consent prompt",
    "metamask": "MetaMask wallet", "exodus": "Exodus wallet",
}


def hands_off(target: Any) -> str:
    """Return the friendly name of a sensitive app, or '' when safe."""
    if isinstance(target, dict):
        parts = [target.get(k) for k in ("exe", "targetExe", "path", "name", "appId", "title")]
        text = " ".join(str(p) for p in parts if p).lower()
    else:
        text = str(target or "").lower()
    if not text.strip():
        return ""
    for token in re.split(r"[\s/\\]+", text):
        token = token.strip()
        if token in HANDS_OFF_APPS:
            return HANDS_OFF_APPS[token]
    return ""


def is_hands_off(target: Any) -> bool:
    return bool(hands_off(target))


# --------------------------------------------------------------------------- #
# screenshot / control grounding
# --------------------------------------------------------------------------- #
@dataclass
class ShotMap:
    origin: tuple[float, float]
    screen_w: float
    screen_h: float
    grid_w: float
    grid_h: float
    scale: str = "pixels"
    img_w: int = 0
    img_h: int = 0
    bounds: tuple[float, float, float, float] = (0, 0, 0, 0)
    window_id: Any = None
    turn: int = 0
    used: bool = False
    unmapped: bool = False
    reason: str = ""

    @property
    def sx(self) -> float:
        return self.screen_w / self.grid_w if self.grid_w else 0.0

    @property
    def sy(self) -> float:
        return self.screen_h / self.grid_h if self.grid_h else 0.0


def shot_map(bounds: Iterable[float], img_w: int, img_h: int, scale: str = "pixels",
             *, window_id: Any = None, turn: int = 0) -> ShotMap:
    x, y, w, h = (float(v) for v in bounds)
    gw, gh = (1000.0, 1000.0) if scale == "norm1000" else (float(img_w), float(img_h))
    return ShotMap((x, y), w, h, gw, gh, scale, int(img_w), int(img_h), (x, y, w, h), window_id, turn)


def shot_units(img_w: int, img_h: int, scale: str = "pixels", use: str = "draw or click_at") -> str:
    if scale == "norm1000":
        return (f" ({img_w}x{img_h} px; for {use} give x, y on a 0-1000 grid over this image, "
                "not pixels: 0, 0 is its top left corner and 1000, 1000 its bottom right)")
    return f" ({img_w}x{img_h} px; for {use} give x, y in this image's pixels)"


def shot_fits(area: Iterable[float], img_w: int, img_h: int, tolerance: float = 0.02) -> bool:
    _x, _y, w, h = (float(v) for v in area)
    if w <= 0 or h <= 0 or img_w <= 0 or img_h <= 0:
        return False
    return abs((w / h) / (img_w / img_h) - 1) <= tolerance


def to_screen(shot: ShotMap, x: float, y: float) -> tuple[int, int]:
    gx, gy = float(x), float(y)
    if not (0 <= gx <= shot.grid_w and 0 <= gy <= shot.grid_h):
        raise ValueError("Point is outside the screenshot.")
    return (round(shot.origin[0] + gx * shot.sx),
            round(shot.origin[1] + gy * shot.sy))


def same_bounds(a: Iterable[float] | None, b: Iterable[float] | None, tol: float = 1.0) -> bool:
    if not a or not b:
        return False
    a, b = list(a), list(b)
    return len(a) == len(b) and all(abs(float(x) - float(y)) <= tol for x, y in zip(a, b))


def snap_rect(rect: Iterable[float], controls: Iterable[Iterable[float]]) -> list[float] | None:
    """Snap a loosely drawn rectangle to the UI control it overlaps most."""
    x, y, w, h = (float(v) for v in rect)
    area = w * h
    if area <= 0:
        return None
    best: list[float] | None = None
    best_fit = 0.35
    for c in controls or []:
        try:
            bx, by, bw, bh = (float(v) for v in c)
        except Exception:
            continue
        if bw <= 0 or bh <= 0:
            continue
        ratio = (bw * bh) / area
        if ratio < 0.4 or ratio > 2.5:
            continue
        ix = max(0.0, min(x + w, bx + bw) - max(x, bx))
        iy = max(0.0, min(y + h, by + bh) - max(y, by))
        fit = (ix * iy) / (area + bw * bh - ix * iy)
        if fit > best_fit:
            best_fit = fit
            best = [bx, by, bw, bh]
    return best


def _same_control(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return (str(a.get("role") or "") == str(b.get("role") or "")
            and str(a.get("label") or "").strip() == str(b.get("label") or "").strip())


def rematch_control(expected: dict[str, Any] | None, fresh: list[dict[str, Any]], control_id: int) -> dict[str, Any] | None:
    """Find the same control after a UI tree refresh, even if its list index moved."""
    if not expected:
        return None
    if 1 <= control_id <= len(fresh) and _same_control(expected, fresh[control_id - 1]):
        return fresh[control_id - 1]
    label = str(expected.get("label") or "").strip()
    if not label:
        return None
    ex, ey = (expected.get("bounds") or [0, 0])[:2]
    hits = [c for c in fresh if _same_control(expected, c)]
    hits.sort(key=lambda c: ((c.get("bounds") or [0, 0])[0] - ex) ** 2 + ((c.get("bounds") or [0, 0])[1] - ey) ** 2)
    return hits[0] if hits else None


OLD_LOOK = ("That screenshot is from before the user's latest message and may be stale. "
            "Take a fresh screenshot first.")


def shot_problem(shot: ShotMap | None, turn: int) -> str:
    if shot is None:
        return "Take a screenshot first, then give x, y in its pixels."
    if shot.unmapped:
        return shot.reason or "That screenshot doesn't line up with the window on screen; point using visible text instead."
    if shot.turn != turn:
        return OLD_LOOK
    if shot.used:
        return "Something was clicked or opened since that screenshot; take a new one first."
    return ""


def read_problem(read_turn: int | None, read_window_id: Any, window_id: Any, turn: int) -> str:
    if read_turn is None or read_window_id != window_id:
        return "Read the window again before using its control ids."
    if read_turn != turn:
        return "That control list is from an earlier turn. Read the window again."
    return ""


def coordinate_modality(shot: ShotMap | None, action: str = "draw") -> str:
    """Provide guidance on the next logical modality after a screen action.

    Args:
        shot: Current shot map, or None if no screenshot available.
        action: The last action taken ("draw", "click", "none").

    Returns:
        A human-readable guidance string suggesting the next step,
        or empty string if no guidance needed.
    """
    if action == "draw":
        if shot is None:
            return "You just performed a draw action. Would you like to click on any marked areas? Provide x, y coordinates in screenshot pixels."
        if shot.used:
            return "The previous action was already clicked. Take a fresh screenshot for new draws."
        if shot.turn != 0:  # simplified check - in practice compare with current turn
            return "A draw action was performed on an earlier turn. Take a fresh screenshot and provide new coordinates."
        return "Draw action complete. You may now provide click coordinates or another draw action."
    if action == "click":
        if shot is None:
            return "Click action performed. Would you like to draw attention to the clicked area? Provide a draw action with kind 'point' or 'target'."
        if shot.used:
            return "The click was executed. Take a new screenshot for further actions."
        return "Click complete. The target area has been interacted with."
    return ""


# --------------------------------------------------------------------------- #
# loop guard
# --------------------------------------------------------------------------- #
def _sorted(value: Any) -> Any:
    if isinstance(value, list):
        return [_sorted(v) for v in value]
    if isinstance(value, dict):
        return {k: _sorted(value[k]) for k in sorted(value)}
    return value


def action_key(name: str, args: dict[str, Any] | None = None) -> str:
    return f"{name}|{json.dumps(_sorted(args or {}), ensure_ascii=False, sort_keys=True, default=str)}"


def result_signal(result: Any) -> str:
    if isinstance(result, dict):
        raw = result.get("content", result)
    else:
        raw = result
    if isinstance(raw, str):
        text = raw
    else:
        text = json.dumps(raw, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()[:16]


class LoopDetected(RuntimeError):
    pass


@dataclass
class LoopGuard:
    """Stop the same action when the screen has stopped changing."""
    limit: int = 3
    looks: frozenset[str] = field(default_factory=lambda: frozenset({"screenshot", "take_screenshot", "read_window", "list_windows"}))
    _last_key: str = ""
    _last_sig: str = ""
    _same: int = 0
    _request: int = 0

    def reset(self, request: int | None = None) -> None:
        if request is not None:
            self._request = request
        self._last_key = ""
        self._last_sig = ""
        self._same = 0

    def observe(self, name: str, args: dict[str, Any] | None, result: Any, request: int | None = None) -> dict[str, Any]:
        if request is not None and request != self._request:
            self.reset(request)
        key = action_key(name, args)
        sig = result_signal(result)
        if key == self._last_key and sig == self._last_sig and name not in self.looks:
            self._same += 1
        else:
            self._last_key, self._last_sig, self._same = key, sig, 1
        if self._same >= self.limit and name not in self.looks:
            raise LoopDetected(
                f"Nothing changed after {self.limit} identical attempts. Stop, look at the screen again, "
                "and try a different step or ask the user."
            )
        return {"same": self._same, "key": key[:120], "changed": sig}


class PlanGuard:
    """Detect repeated identical low-level automation commands in a stream."""

    def __init__(self, limit: int = 3) -> None:
        self.limit = limit
        self._last = ""
        self._count = 0

    def observe(self, command: str) -> bool:
        c = " ".join(str(command or "").split()).lower()
        if not c:
            return True
        if c == self._last:
            self._count += 1
        else:
            self._last, self._count = c, 1
        return self._count < self.limit
