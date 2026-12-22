"""Freefall runner executed inside PIXI's Freefall virtualenv.

Launches the upstream Freefall CLI in live mode, emits PIXI progress events on
stdout, and patches its Windows input backend so every mouse coordinate is
clamped to the opened application window (minus the taskbar).  The app itself
is launched by PIXI before this runner starts; Freefall only interacts inside
that window.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time
from pathlib import Path

# The script lives in pixi/app next to PIXI's own ``freefall.py`` module.
# Remove that directory from sys.path so ``import freefall`` resolves to the
# installed Freefall package in this runtime virtualenv instead.
_HERE = str(Path(__file__).resolve().parent)
sys.path[:] = [p for p in sys.path if not p or Path(p).resolve() != Path(_HERE)]

EVENT_PREFIX = "PIXI_FF_EVENT "
DEFAULT_ARGV: list[str] = []


def emit(kind: str, text: str) -> None:
    print(EVENT_PREFIX + json.dumps({"kind": kind, "text": text}, ensure_ascii=False), flush=True)


def enable_dpi_awareness() -> None:
    """Use physical screen pixels everywhere (Freefall's Windows convention)."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        set_context = getattr(user32, "SetProcessDpiAwarenessContext", None)
        if set_context is not None:
            set_context.argtypes = [ctypes.c_void_p]
            set_context.restype = ctypes.c_int
            if set_context(ctypes.c_void_p(-4)):
                return
    except Exception:
        pass
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_int
        if shcore.SetProcessDpiAwareness(2) == 0:
            return
    except Exception:
        pass
    try:
        ctypes.WinDLL("user32", use_last_error=True).SetProcessDPIAware()
    except Exception:
        pass


def parse_bounds(raw: str) -> tuple[int, int, int, int] | None:
    try:
        parts = [int(float(x)) for x in str(raw or "").replace("x", ",").split(",")]
    except Exception:
        return None
    if len(parts) != 4:
        return None
    x, y, w, h = parts
    if w <= 0 or h <= 0:
        return None
    return x, y, x + w, y + h


def primary_monitor() -> tuple[int, int, int, int] | None:
    """Physical-pixel bounds (left, top, right, bottom) of the primary monitor."""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        w = int(user32.GetSystemMetrics(0))
        h = int(user32.GetSystemMetrics(1))
        if w > 0 and h > 0:
            return 0, 0, w, h
    except Exception:
        pass
    return None


def work_area() -> tuple[int, int, int, int] | None:
    if sys.platform != "win32":
        return None
    try:
        from ctypes import wintypes

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        r = RECT()
        if user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):
            return int(r.left), int(r.top), int(r.right), int(r.bottom)
    except Exception:
        pass
    return None


def intersect(a: tuple[int, int, int, int], b: tuple[int, int, int, int] | None) -> tuple[int, int, int, int]:
    if not b:
        return a
    left, top = max(a[0], b[0]), max(a[1], b[1])
    right, bottom = min(a[2], b[2]), min(a[3], b[3])
    if right <= left or bottom <= top:
        return a
    return left, top, right, bottom


def focus_window(hwnd: int, pid: int) -> None:
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        target = int(hwnd or 0)
        if not target or not user32.IsWindow(target):
            target = 0
            if pid:
                found: list[int] = []

                @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
                def _cb(h, _l):
                    wpid = ctypes.c_ulong()
                    user32.GetWindowThreadProcessId(h, ctypes.byref(wpid))
                    if int(wpid.value) == int(pid) and user32.IsWindowVisible(h):
                        n = user32.GetWindowTextLengthW(h)
                        if n > 0:
                            found.append(int(h))
                    return True

                user32.EnumWindows(_cb, 0)
                target = found[0] if found else 0
        if not target:
            return
        # Root ancestor is used for the foreground handshake.  If target is an
        # embedded child (SetParent to PIXI), keyboard focus still goes to it.
        GA_ROOT = 2
        root = int(user32.GetAncestor(target, GA_ROOT) or target)
        if user32.IsIconic(root):
            user32.ShowWindow(root, 9)
        user32.ShowWindow(root, 5)
        fg = int(user32.GetForegroundWindow() or 0)
        cur_tid = int(kernel32.GetCurrentThreadId())
        fg_tid = int(user32.GetWindowThreadProcessId(fg, None)) if fg else 0
        tgt_tid = int(user32.GetWindowThreadProcessId(target, None))
        attached: list[int] = []
        for tid in {fg_tid, tgt_tid}:
            if tid and tid != cur_tid:
                try:
                    if user32.AttachThreadInput(cur_tid, tid, True):
                        attached.append(tid)
                except Exception:
                    pass
        try:
            user32.BringWindowToTop(root)
            user32.SetForegroundWindow(root)
            user32.SetActiveWindow(target)
            user32.SetFocus(target)
        except Exception:
            pass
        finally:
            for tid in attached:
                try:
                    user32.AttachThreadInput(cur_tid, tid, False)
                except Exception:
                    pass
    except Exception:
        pass


def move_cursor_inside(bounds: tuple[int, int, int, int]) -> None:
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        cx = int((bounds[0] + bounds[2]) / 2)
        cy = int((bounds[1] + bounds[3]) / 2)
        user32.SetCursorPos(cx, cy)
    except Exception:
        pass


def patch_input(bounds: tuple[int, int, int, int]) -> None:
    from freefall.act.windows import WindowsBackend

    left, top, right, bottom = bounds
    min_x, min_y = left, top
    max_x, max_y = max(left, right - 1), max(top, bottom - 1)
    orig_move = WindowsBackend._move_inputs
    orig_dispatch = WindowsBackend._dispatch
    guard_user32 = ctypes.WinDLL("user32", use_last_error=True)

    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    def _clamp(x: float, y: float) -> tuple[float, float]:
        cx = min(max(float(x), float(min_x)), float(max_x))
        cy = min(max(float(y), float(min_y)), float(max_y))
        return cx, cy

    def bounded_move(self, x: float, y: float):
        cx, cy = _clamp(x, y)
        return orig_move(self, cx, cy)

    def bounded_dispatch(self, inputs):
        # Events without explicit coordinates (hold/release mouse) act at the
        # cursor.  If the physical cursor left the app window, pull it back
        # inside before dispatching anything.
        try:
            pt = _POINT()
            if guard_user32.GetCursorPos(ctypes.byref(pt)):
                if not (min_x <= pt.x <= max_x and min_y <= pt.y <= max_y):
                    cx, cy = _clamp(pt.x, pt.y)
                    guard_user32.SetCursorPos(int(cx), int(cy))
        except Exception:
            pass
        return orig_dispatch(self, inputs)

    WindowsBackend._move_inputs = bounded_move
    WindowsBackend._dispatch = bounded_dispatch


def patch_printer() -> None:
    try:
        from freefall.brain import Printer
    except Exception:
        try:
            from freefall.brain.loop import Printer  # type: ignore
        except Exception:
            return

    def emit_only(self, msg: str) -> None:
        text = str(msg or "").strip()
        if not text:
            return
        low = text.lower()
        if low.startswith("say:"):
            emit("say", text)
        elif low.startswith("result:"):
            emit("result", text)
        elif "refused" in low or "denied" in low or "error" in low or "stopped" in low:
            emit("warning", text)
        else:
            emit("step", text)

    Printer.__call__ = emit_only  # type: ignore[assignment]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--task", required=True)
    parser.add_argument("--bounds", required=True)
    parser.add_argument("--app-name", default="application")
    parser.add_argument("--hwnd", type=int, default=0)
    parser.add_argument("--pid", type=int, default=0)
    parser.add_argument("--model", default="pixi-planner")
    parser.add_argument("--max-turns", type=int, default=12)
    parser.add_argument("--primary-only", action="store_true",
                        help="Restrict capture, cursor and input to the primary monitor.")
    args = parser.parse_args(argv)
    enable_dpi_awareness()

    b = parse_bounds(args.bounds)
    if not b:
        emit("error", "Invalid application bounds for Freefall.")
        return 2
    if args.primary_only:
        primary = primary_monitor()
        if primary:
            b = intersect(b, primary)
        if b[2] <= b[0] or b[3] <= b[1]:
            emit("error", "Requested automation bounds are outside the primary desktop area.")
            return 2
    b = intersect(b, work_area())
    if b[2] <= b[0] or b[3] <= b[1]:
        emit("error", "Application window is outside the usable desktop area.")
        return 2
    width, height = b[2] - b[0], b[3] - b[1]
    if args.primary_only:
        emit("step", f"Desktop mode: constraining Freefall input and captures to the primary desktop "
                     f"({b[0]},{b[1]}) {width}x{height}.")
    else:
        emit("step", f"Constraining Freefall input to the {args.app_name} window "
                     f"({b[0]},{b[1]}) {width}x{height} above the taskbar.")

    focus_window(args.hwnd, args.pid)
    move_cursor_inside(b)
    time.sleep(0.25)

    try:
        patch_input(b)
        patch_printer()
    except Exception as exc:
        emit("error", f"Could not initialise Freefall Windows input guard: {exc}")
        return 3

    x0, y0, x1, y1 = b
    # Freefall captures the display capped at 1280 px on the long edge and maps
    # model click pixels back to physical screen pixels.  Describe the allowed
    # window in that screenshot's pixel space so the planner's coordinates are
    # directly comparable to what it sees.
    sw, sh = 1920, 1080
    try:
        if sys.platform == "win32":
            u = ctypes.WinDLL("user32", use_last_error=True)
            sw = max(1, int(u.GetSystemMetrics(0)))
            sh = max(1, int(u.GetSystemMetrics(1)))
    except Exception:
        pass
    scale = min(1.0, 1280.0 / max(sw, sh))
    shot_w, shot_h = max(1, round(sw * scale)), max(1, round(sh * scale))
    sx0 = max(0, min(shot_w - 1, round(x0 * scale)))
    sy0 = max(0, min(shot_h - 1, round(y0 * scale)))
    sx1 = max(sx0 + 1, min(shot_w, round(x1 * scale)))
    sy1 = max(sy0 + 1, min(shot_h, round(y1 * scale)))
    if args.primary_only:
        prompt = (
            "You are controlling the primary Windows desktop of this PC in Desktop (Whole Screen) mode. "
            "Work ONLY inside the primary desktop area and never use secondary monitors. "
            f"In the screenshots you receive ({shot_w}x{shot_h} pixels) the allowed primary desktop area is "
            f"x={sx0}..{sx1 - 1}, y={sy0}..{sy1 - 1}. Use screenshot pixel coordinates for every click/drag; "
            "never click, drag, scroll, move or type outside that rectangle (outside coordinates are clamped "
            "to the primary desktop). "
            f"Complete this task inside the primary desktop area: {args.task}"
        )
    else:
        prompt = (
            f"You are controlling the '{args.app_name}' application that is ALREADY OPEN and focused on this Windows PC. "
            "Work only inside this application window. Do NOT open, launch, close or switch to another application. "
            f"In the screenshots you receive ({shot_w}x{shot_h} pixels) the application window is exactly "
            f"x={sx0}..{sx1 - 1}, y={sy0}..{sy1 - 1}. Use screenshot pixel coordinates for every click/drag; "
            "never click or drag outside that rectangle (outside coordinates are clamped to the physical window). "
            f"Complete this task inside {args.app_name}: {args.task}"
        )
    cli_argv = [
        "run",
        "--live",
        "--yes-live",
        "--no-confirm",
        "--quiet",
        "--capture-backend", "mss",
        "--provider", f"openai-compatible:{args.model}",
        "--decider", "local",
        "--max-turns", str(max(1, int(args.max_turns or 12))),
        "--text", prompt,
    ]
    if args.primary_only:
        # Displays are sorted main-first, so index 1 is the primary monitor.
        cli_argv.extend(["--display", "1"])

    from freefall import cli

    try:
        return int(cli.main(cli_argv))
    except SystemExit as exc:
        try:
            return int(exc.code or 0)
        except Exception:
            return 1
    except Exception as exc:
        emit("error", f"Freefall runner error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
