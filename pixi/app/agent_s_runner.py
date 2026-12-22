"""Agent S3 desktop-control runner executed inside PIXI's Agent S3 runtime venv.

This script is launched by :mod:`pixi.app.agent_s` with the Agent S3 virtualenv
interpreter (``pixi/agent_s_runtime/.venv``).  It keeps all heavy GUI-agent
dependencies out of PIXI's main environment while still using the unmodified
upstream ``gui-agents`` package for planning, reflection and grounding.

The runner adds only Windows/PIXI-specific glue:

* per-monitor DPI awareness so screenshots, grounding coordinates and clicks
  all use the same physical pixel space (PIXI's display is 1920x1080 at 125%),
* the Tesseract executable path on Windows,
* a small ``OSWorldACI`` subclass with deterministic app launching, reliable
  window switching, OCR-first grounding for quoted on-screen text, and a
  grounding prompt that states the screenshot's pixel dimensions,
* line-delimited JSON progress events on stdout (prefixed ``PIXI_AS3_EVENT``)
  consumed by the parent server process; upstream chatter goes to a log file.
"""
from __future__ import annotations

import argparse
import ast
import ctypes
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any

EVENT_PREFIX = "PIXI_AS3_EVENT "

# Keep a private handle to the real stdout for events; upstream prints and
# logging are redirected to the run log file.
_EVENT_STREAM = sys.stdout
_RUN_LOG = None
# HWND of the PIXI desktop window (Electron, or a legacy browser window)
# hosting the app (passed in by the parent).  App "open" and "switch" requests
# reuse this window instead of spawning a new browser window/profile picker.
_PIXI_HWND = 0
_PRIMARY_ONLY = False
_PRIMARY_BOUNDS = (0, 0, 1920, 1080)
_BROWSER_ALIASES = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "firefox": "firefox",
    "mozilla firefox": "firefox",
    "brave": "brave",
    "opera": "opera",
}
_BROWSER_STEMS = {"chrome", "msedge", "firefox", "brave", "opera"}


def emit(kind: str, text: str = "", **extra: Any) -> None:
    ev: dict[str, Any] = {"kind": kind, "text": text, **extra}
    try:
        _EVENT_STREAM.write(EVENT_PREFIX + json.dumps(ev, ensure_ascii=False) + "\n")
        _EVENT_STREAM.flush()
    except Exception:
        pass


def _ensure_dpi_aware() -> None:
    if sys.platform != "win32":
        return
    try:
        # PROCESS_PER_MONITOR_DPI_AWARE = 2
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.WinDLL("user32").SetProcessDPIAware()
    except Exception:
        pass


def _primary_bounds() -> tuple[int, int, int, int]:
    """Physical-pixel bounds (left, top, right, bottom) of the primary monitor."""
    if sys.platform == "win32":
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            w = int(user32.GetSystemMetrics(0))
            h = int(user32.GetSystemMetrics(1))
            if w > 0 and h > 0:
                return 0, 0, w, h
        except Exception:
            pass
    return _PRIMARY_BOUNDS


def _rect_intersects_primary(hwnd: int) -> bool:
    if not _PRIMARY_ONLY:
        return True
    if sys.platform != "win32":
        return False
    try:
        class _RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        r = _RECT()
        if not user32.GetWindowRect(int(hwnd), ctypes.byref(r)):
            return False
        left, top, right, bottom = _primary_bounds()
        ix = min(int(r.right), right) - max(int(r.left), left)
        iy = min(int(r.bottom), bottom) - max(int(r.top), top)
        return ix > 0 and iy > 0
    except Exception:
        return False


def _install_primary_pyautogui_guard(pyautogui: Any) -> None:
    """Clamp every PyAutoGUI capture/action to the primary desktop area."""
    global _PRIMARY_BOUNDS
    left, top, right, bottom = _primary_bounds()
    _PRIMARY_BOUNDS = (left, top, right, bottom)
    min_x, min_y = float(left), float(top)
    max_x, max_y = float(max(left, right - 1)), float(max(top, bottom - 1))
    width, height = max(1, right - left), max(1, bottom - top)

    orig_position = pyautogui.position
    orig_move_to = pyautogui.moveTo

    def _cur() -> tuple[float, float]:
        try:
            p = orig_position()
            return float(p[0]), float(p[1])
        except Exception:
            return (min_x + max_x) / 2.0, (min_y + max_y) / 2.0

    def _clamp(x: Any, y: Any) -> tuple[float, float]:
        cx = min(max(float(x), min_x), max_x)
        cy = min(max(float(y), min_y), max_y)
        return cx, cy

    def _unpack(x: Any, y: Any) -> tuple[Any, Any]:
        if y is None and isinstance(x, (tuple, list)) and len(x) >= 2:
            return x[0], x[1]
        return x, y

    def _fix_cursor() -> None:
        cx, cy = _cur()
        nx, ny = _clamp(cx, cy)
        if abs(nx - cx) > 0.5 or abs(ny - cy) > 0.5:
            try:
                orig_move_to(nx, ny)
            except Exception:
                pass

    def _resolve(x: Any, y: Any) -> tuple[float, float]:
        x, y = _unpack(x, y)
        if x is None or y is None:
            _fix_cursor()
            cx, cy = _cur()
            if x is None:
                x = cx
            if y is None:
                y = cy
        return _clamp(x, y)

    def _wrap_xy(name: str) -> None:
        orig = getattr(pyautogui, name, None)
        if orig is None:
            return

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            a = list(args)
            if len(a) >= 1:
                x = a[0]
            else:
                x = kwargs.pop("x", None)
            if len(a) >= 2:
                y = a[1]
            else:
                y = kwargs.pop("y", None)
            # Image-filename clicks are handled by PyAutoGUI itself against the
            # (already primary-only) screenshot.
            if isinstance(x, str):
                if len(a) >= 2:
                    a[0], a[1] = x, y
                    return orig(*a, **kwargs)
                if len(a) == 1:
                    a[0] = x
                    if y is None:
                        return orig(*a, **kwargs)
                    a.append(y)
                    return orig(*a, **kwargs)
                if y is None:
                    return orig(x, **kwargs)
                return orig(x, y, **kwargs)
            nx, ny = _resolve(x, y)
            if len(a) >= 2:
                a[0], a[1] = nx, ny
                return orig(*a, **kwargs)
            if len(a) == 1:
                a[0] = nx
                a.append(ny)
                return orig(*a, **kwargs)
            return orig(nx, ny, **kwargs)

        wrapper.__name__ = name
        wrapper.__doc__ = getattr(orig, "__doc__", "")
        setattr(pyautogui, name, wrapper)

    def _wrap_scroll(name: str) -> None:
        orig = getattr(pyautogui, name, None)
        if orig is None:
            return

        def wrapper(clicks: Any, x: Any = None, y: Any = None, *args: Any, **kwargs: Any) -> Any:
            nx, ny = _resolve(x, y)
            return orig(clicks, nx, ny, *args, **kwargs)

        wrapper.__name__ = name
        wrapper.__doc__ = getattr(orig, "__doc__", "")
        setattr(pyautogui, name, wrapper)

    def _wrap_rel(name: str) -> None:
        orig = getattr(pyautogui, name, None)
        if orig is None:
            return

        def wrapper(xOffset: Any = None, yOffset: Any = None, *args: Any, **kwargs: Any) -> Any:
            xOffset, yOffset = _unpack(xOffset, yOffset)
            cx, cy = _cur()
            if xOffset is None:
                xOffset = 0
            if yOffset is None:
                yOffset = 0
            tx, ty = _clamp(cx + float(xOffset), cy + float(yOffset))
            return orig(tx - cx, ty - cy, *args, **kwargs)

        wrapper.__name__ = name
        wrapper.__doc__ = getattr(orig, "__doc__", "")
        setattr(pyautogui, name, wrapper)

    for _name in ("moveTo", "dragTo", "click", "leftClick", "rightClick", "middleClick",
                  "doubleClick", "tripleClick", "mouseDown", "mouseUp"):
        _wrap_xy(_name)
    for _name in ("scroll", "hscroll", "vscroll"):
        _wrap_scroll(_name)
    for _name in ("moveRel", "move", "dragRel", "drag"):
        _wrap_rel(_name)

    def _guarded_size() -> tuple[int, int]:
        l, t, r, b = _primary_bounds()
        return max(1, r - l), max(1, b - t)

    def _guarded_on_screen(x: Any, y: Any = None) -> bool:
        try:
            x, y = _unpack(x, y)
            if y is None:
                return False
            return left <= float(x) <= max_x and top <= float(y) <= max_y
        except Exception:
            return False

    orig_screenshot = pyautogui.screenshot

    def _guarded_screenshot(*args: Any, **kwargs: Any) -> Any:
        region = kwargs.get("region")
        if region is None and len(args) >= 2:
            region = args[1]
        if region is not None:
            try:
                rx, ry, rw, rh = (int(v) for v in list(region)[:4])
                x1 = max(left, rx)
                y1 = max(top, ry)
                x2 = min(right, rx + rw)
                y2 = min(bottom, ry + rh)
                if x2 <= x1:
                    x1 = min(max(left, rx), max(left, right - 1))
                    x2 = min(right, x1 + 1)
                if y2 <= y1:
                    y1 = min(max(top, ry), max(top, bottom - 1))
                    y2 = min(bottom, y1 + 1)
                region = (x1, y1, x2 - x1, y2 - y1)
            except Exception:
                region = (left, top, width, height)
        else:
            region = (left, top, width, height)
        if len(args) >= 2:
            args = (args[0], region) + tuple(args[2:])
        else:
            kwargs["region"] = region
        return orig_screenshot(*args, **kwargs)

    pyautogui.size = _guarded_size
    pyautogui.onScreen = _guarded_on_screen
    pyautogui.screenshot = _guarded_screenshot


def _focus_window(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        target = int(hwnd)
        if not user32.IsWindow(target):
            return False
        if _PRIMARY_ONLY and not _rect_intersects_primary(target):
            print(f"[agent_s_runner] refusing to focus off-primary window {target}")
            return False
        if user32.IsIconic(target):
            user32.ShowWindow(target, 9)  # SW_RESTORE
        else:
            user32.ShowWindow(target, 5)  # SW_SHOW
        cur_tid = int(kernel32.GetCurrentThreadId())
        fg = int(user32.GetForegroundWindow() or 0)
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
            user32.BringWindowToTop(target)
            user32.SetForegroundWindow(target)
            user32.SetActiveWindow(target)
            user32.SetFocus(target)
        finally:
            for tid in attached:
                try:
                    user32.AttachThreadInput(cur_tid, tid, False)
                except Exception:
                    pass
        if int(user32.GetForegroundWindow()) == target:
            return True
        # Tapping Alt releases Windows' foreground lock before activation.
        user32.keybd_event(0x12, 0, 0, 0)
        user32.keybd_event(0x12, 0, 2, 0)
        user32.BringWindowToTop(target)
        user32.SetForegroundWindow(target)
        user32.SetFocus(target)
        if int(user32.GetForegroundWindow()) == target:
            return True
        user32.ShowWindow(target, 6)  # SW_MINIMIZE
        user32.ShowWindow(target, 9)  # SW_RESTORE
        user32.SetForegroundWindow(target)
        return int(user32.GetForegroundWindow()) == target
    except Exception:
        return False


def _window_process_stem(hwnd: int) -> str:
    """Executable stem (e.g. ``notepad``) owning a window, or ''."""
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return Path(buf.value).stem.lower()
            return ""
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return ""


def _visible_windows() -> list[tuple[int, str, str]]:
    if sys.platform != "win32":
        return []
    try:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        out: list[tuple[int, str, str]] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd: int, _lp: int) -> bool:
            try:
                if user32.IsWindowVisible(hwnd):
                    n = user32.GetWindowTextLengthW(hwnd)
                    if n > 0:
                        buf = ctypes.create_unicode_buffer(n + 1)
                        user32.GetWindowTextW(hwnd, buf, n + 1)
                        title = buf.value.strip()
                        if title:
                            out.append((int(hwnd), title, _window_process_stem(int(hwnd))))
            except Exception:
                pass
            return True

        user32.EnumWindows(_cb, 0)
        return out
    except Exception:
        return []


def _activate_window_matching(query: str) -> bool:
    q = (query or "").strip().strip('"').strip("'").lower()
    if not q:
        return False
    # Normalize executable/path forms: "notepad.exe" -> "notepad".
    qstem = Path(q.replace("\\", "/")).stem.lower().strip()
    titles = _visible_windows()
    # A browser switch always prefers the exact browser window hosting the
    # PIXI app (the user's Chrome profile window), never another profile window.
    browser_proc = _BROWSER_ALIASES.get(q) or _BROWSER_ALIASES.get(qstem)
    if browser_proc and _PIXI_HWND:
        for hwnd, _title, proc in titles:
            if hwnd == _PIXI_HWND and proc == browser_proc and _focus_window(hwnd):
                return True
    # Prefer a window owned by the matching process (so "notepad.exe" does not
    # match a browser tab titled "notepad.exe - Google Chrome"), then title.
    ranked: list[tuple[int, int]] = []
    for hwnd, title, proc in titles:
        low = title.lower()
        if proc and qstem and (proc == qstem or ("." not in q and (qstem in proc or proc in qstem))):
            ranked.append((0 if hwnd == _PIXI_HWND else 1, hwnd))
        elif low == q or low == qstem:
            ranked.append((2, hwnd))
        elif low.startswith(qstem + " ") or low.startswith(qstem + " -") or low.startswith(qstem + ":") or low.startswith(qstem + ","):
            ranked.append((3, hwnd))
        elif qstem and qstem in low and not proc.startswith(("chrome", "msedge", "firefox", "brave", "electron")):
            ranked.append((4, hwnd))
    for _, hwnd in sorted(ranked):
        if _focus_window(hwnd):
            return True
    return False


def _launch_target(target: str) -> bool:
    """Launch an app/file/URL without clicking the taskbar or Start menu."""
    if sys.platform != "win32":
        return False
    raw = (target or "").strip().strip('"').strip("'")
    if not raw:
        return False
    low = raw.lower()
    aliases = {
        "spotify": "spotify:",
        "notepad": "notepad.exe",
        "calculator": "calc.exe",
        "calc": "calc.exe",
        "paint": "mspaint.exe",
        "settings": "ms-settings:",
        "whatsapp": "whatsapp:",
        "whatsapp desktop": "whatsapp:",
        "chrome": "chrome.exe",
        "google chrome": "chrome.exe",
        "edge": "msedge.exe",
        "microsoft edge": "msedge.exe",
        "explorer": "explorer.exe",
        "file explorer": "explorer.exe",
        "cmd": "cmd.exe",
        "command prompt": "cmd.exe",
        "powershell": "powershell.exe",
        "vs code": "code",
        "visual studio code": "code",
    }
    run = aliases.get(low, raw)
    browser_proc = _BROWSER_ALIASES.get(low)
    if browser_proc:
        # Chrome/Edge/etc. is already running (it hosts the PIXI web app).
        # Launching chrome.exe would open a new window or profile picker, so
        # reuse the existing browser window instead — preferring the exact
        # PIXI/Chrome profile window we started from.
        titles = _visible_windows()
        if _PIXI_HWND:
            for hwnd, _title, proc in titles:
                if hwnd == _PIXI_HWND and proc == browser_proc and _focus_window(hwnd):
                    print(f"[agent_s_runner] open({target!r}) reused existing PIXI browser window {hwnd}")
                    return True
        for hwnd, _title, proc in titles:
            if proc == browser_proc and _focus_window(hwnd):
                print(f"[agent_s_runner] open({target!r}) reused existing browser window {hwnd}")
                return True
    try:
        # Protocols (spotify:, ms-settings:, whatsapp:, https:) and existing
        # files open through the Windows shell.
        if re.match(r"^[a-z][a-z0-9+.-]*:", run, re.I) or Path(run).exists():
            os.startfile(run)  # noqa: S606 - intentional desktop automation
            return True
        # Executables on PATH launch directly (never treat "notepad.exe" as a URL).
        exe = shutil.which(run)
        if exe:
            subprocess.Popen([exe], close_fds=True)
            return True
        # A bare domain/path without a scheme should open in the default browser,
        # but executable/script extensions are not URLs.
        if (
            re.match(r"^(www\.|[\w-]+\.[a-z]{2,})(/|$)", run, re.I)
            and " " not in run
            and not re.search(r"\.(exe|bat|cmd|com|msc|lnk|cpl|scr|msi|ps1|vbs)$", run, re.I)
        ):
            os.startfile("https://" + run)  # noqa: S606 - intentional desktop automation
            return True
        # Otherwise let the Windows shell resolve built-in apps (calc, paint,
        # chrome, msedge, ...) which may not be on PATH.
        subprocess.Popen(["cmd", "/c", "start", "", run], shell=False)
        return True
    except Exception as exc:
        print(f"[agent_s_runner] launch failed for {target!r}: {exc}", file=_RUN_LOG or sys.stderr)
        return False


def main() -> int:
    global _RUN_LOG, _PIXI_HWND, _PRIMARY_ONLY
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True)
    ap.add_argument("--log-file", default="")
    ap.add_argument("--base-url", default="http://127.0.0.1:8765/v1")
    ap.add_argument("--model", default="pixi-planner")
    ap.add_argument("--ground-model", default="pixi-grounding")
    ap.add_argument("--max-steps", type=int, default=15)
    ap.add_argument("--max-trajectory", type=int, default=8)
    ap.add_argument("--tesseract", default="")
    ap.add_argument("--pixi-hwnd", type=int, default=0)
    ap.add_argument("--primary-only", action="store_true",
                    help="Restrict capture, cursor, focus and input to the primary monitor.")
    args = ap.parse_args()
    _PIXI_HWND = int(args.pixi_hwnd or 0)
    _PRIMARY_ONLY = bool(args.primary_only)

    if args.log_file:
        try:
            Path(args.log_file).parent.mkdir(parents=True, exist_ok=True)
            _RUN_LOG = open(args.log_file, "a", encoding="utf-8", buffering=1)
        except Exception:
            _RUN_LOG = None
    if _RUN_LOG is not None:
        # Upstream Agent S3 prints a lot of diagnostic text.  Keep stdout clean
        # for event lines by routing all prints/tracebacks to the run log.
        sys.stdout = _RUN_LOG
        sys.stderr = _RUN_LOG

    _ensure_dpi_aware()

    try:
        import logging

        logging.basicConfig(
            level=logging.INFO,
            stream=_RUN_LOG or sys.stderr,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("openai").setLevel(logging.WARNING)
        logging.getLogger("urllib3").setLevel(logging.WARNING)
    except Exception:
        pass

    try:
        import pyautogui
        import pytesseract
        from PIL import Image
        from pytesseract import Output

        from gui_agents.s3.agents.agent_s import AgentS3
        from gui_agents.s3.agents.grounding import OSWorldACI, agent_action
        from gui_agents.s3.utils.common_utils import call_llm_safe, parse_code_from_string
        import gui_agents.s3.agents.worker as _worker_mod
    except Exception as exc:
        emit("error", f"Agent S3 runtime failed to import: {exc}")
        traceback.print_exc()
        return 2

    # Upstream's CODE_VALID_FORMATTER calls create_pyautogui_code() to check a
    # plan, which *executes* the grounded action (launching apps, clicking,
    # calling the grounding model) once during validation and again when the
    # action is actually executed.  Replace it with a side-effect-free AST
    # check so every action runs exactly once.
    def _safe_code_valid(agent_aci: Any, obs: dict[str, Any], response: str) -> tuple[bool, str]:
        msg = "Incorrect code: the agent action must be a valid function with valid parameters from the docstring list."
        code = parse_code_from_string(response)
        if not (code or "").strip():
            return False, msg
        try:
            tree = ast.parse(code)
        except Exception:
            return False, msg
        methods: list[str] = []
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "agent"
            ):
                methods.append(node.func.attr)
        if not methods:
            return False, msg
        allowed = {name for name in dir(agent_aci) if not name.startswith("_")}
        if any(name not in allowed for name in methods):
            return False, msg
        return True, ""

    _worker_mod.CODE_VALID_FORMATTER = _safe_code_valid

    pyautogui.FAILSAFE = False
    pyautogui.PAUSE = 0.05
    if _PRIMARY_ONLY:
        _install_primary_pyautogui_guard(pyautogui)
        _pl, _pt, _pr, _pb = _primary_bounds()
        print(f"[agent_s_runner] primary-only guard active: {_pr - _pl}x{_pb - _pt}")

    tesseract = (args.tesseract or "").strip()
    if not tesseract:
        candidates = [
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
            shutil.which("tesseract") or "",
        ]
        tesseract = next((c for c in candidates if c and Path(c).exists()), "")
    if tesseract:
        pytesseract.pytesseract.tesseract_cmd = tesseract
        os.environ.setdefault("TESSERACT_CMD", tesseract)
    else:
        emit("error", "Tesseract OCR is not installed. Install it or set AGENT_S_TESSERACT.")
        return 2

    def _norm_token(value: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", (value or "").lower())

    class PixiWindowsACI(OSWorldACI):
        """Agent S3 ACI with Windows/PIXI-specific reliability glue."""

        def _ocr_phrase_coords(self, phrase: str, obs: dict[str, Any]) -> list[int] | None:
            """Return the center of an on-screen text phrase via Tesseract OCR."""
            wanted = [_norm_token(t) for t in re.split(r"\s+", (phrase or "").strip()) if _norm_token(t)]
            if not wanted:
                return None
            try:
                img = Image.open(io.BytesIO(obs["screenshot"]))
            except Exception:
                return None
            all_matches: list[tuple[int, int, int, int, int, int]] = []
            for psm in (3, 11):
                try:
                    data = pytesseract.image_to_data(
                        img, output_type=Output.DICT, config=f"--psm {psm}"
                    )
                except Exception:
                    continue
                words: list[dict[str, Any]] = []
                for i, raw_text in enumerate(data.get("text") or []):
                    token = _norm_token(raw_text)
                    if not token:
                        continue
                    try:
                        if float(data["conf"][i]) < 20:
                            continue
                    except Exception:
                        pass
                    words.append({
                        "token": token,
                        "line": (
                            int(data["block_num"][i]),
                            int(data["par_num"][i]),
                            int(data["line_num"][i]),
                        ),
                        "left": int(data["left"][i]),
                        "top": int(data["top"][i]),
                        "width": int(data["width"][i]),
                        "height": int(data["height"][i]),
                    })
                n = len(wanted)
                for start in range(0, max(0, len(words) - n + 1)):
                    chunk = words[start:start + n]
                    if len({w["line"] for w in chunk}) != 1:
                        continue
                    if [w["token"] for w in chunk] != wanted:
                        continue
                    left = min(w["left"] for w in chunk)
                    top = min(w["top"] for w in chunk)
                    right = max(w["left"] + w["width"] for w in chunk)
                    bottom = max(w["top"] + w["height"] for w in chunk)
                    all_matches.append((left, top, right, bottom, n, psm))
                if all_matches:
                    break
            if not all_matches:
                return None
            # Short tokens (e.g. "Zd", "OK") can occur in several places; only
            # trust OCR when the match is unique.  Longer phrases are safe.
            unique = {(m[0], m[1], m[2], m[3]) for m in all_matches}
            if len(wanted) == 1 and len(wanted[0]) <= 3 and len(unique) > 1:
                return None
            left, top, right, bottom = all_matches[0][:4]
            return [(left + right) // 2, (top + bottom) // 2]

        def generate_coords(self, ref_expr: str, obs: dict[str, Any]) -> list[int]:
            # 1) Quoted on-screen text is grounded with OCR first: exact,
            #    deterministic and immune to VLM coordinate guessing.
            quoted = re.findall(r"[\"'“‘]([^\"'”’]{1,100})[\"'”’]", ref_expr or "")
            for phrase in quoted:
                coords = self._ocr_phrase_coords(phrase, obs)
                if coords is not None:
                    print(f"[agent_s_runner] OCR grounding {phrase!r} -> {coords}")
                    return coords

            # 2) Visual grounding VLM with explicit pixel dimensions.
            self.grounding_model.reset()
            gw = int(self.engine_params_for_grounding.get("grounding_width") or self.width)
            gh = int(self.engine_params_for_grounding.get("grounding_height") or self.height)
            prompt = (
                f"You are a precise GUI grounding model. The screenshot is {gw} x {gh} pixels "
                f"(x from 0 to {gw - 1}, y from 0 to {gh - 1}). "
                "Locate the UI element described by the query and return exactly one point "
                "inside it as two integers: x y (absolute pixel coordinates in this screenshot). "
                "Return only the two numbers, nothing else.\n"
                f"Query: {ref_expr}\nAnswer:"
            )
            self.grounding_model.add_message(
                text_content=prompt, image_content=obs["screenshot"], put_text_last=True
            )
            response = call_llm_safe(self.grounding_model) or ""
            print(f"[agent_s_runner] VLM grounding {ref_expr!r} -> {response!r}")
            nums = re.findall(r"-?\d+(?:\.\d+)?", response)
            if len(nums) < 2:
                raise ValueError(f"Grounding model returned no coordinates: {response[:160]!r}")
            x = int(round(float(nums[0])))
            y = int(round(float(nums[1])))
            return [max(0, min(gw - 1, x)), max(0, min(gh - 1, y))]

        @agent_action
        def open(self, app_or_filename: str):
            """Open any application or file with name app_or_filename. Use this action to open applications or files on the desktop, do not open manually.
            Args:
                app_or_filename:str, the name of the application or filename to open
            """
            launched = _launch_target(app_or_filename)
            print(f"[agent_s_runner] open({app_or_filename!r}) launched={launched}")
            return "import time; time.sleep(4.0)" if launched else "import time; time.sleep(1.0)"

        @agent_action
        def switch_applications(self, app_code):
            """Switch to a different application that is already open
            Args:
                app_code:str the code name of the application to switch to from the provided list of open applications
            """
            ok = _activate_window_matching(str(app_code))
            print(f"[agent_s_runner] switch_applications({app_code!r}) ok={ok}")
            return "import time; time.sleep(1.0)"

    screen_width, screen_height = pyautogui.size()
    max_dim = 2400

    def _scale(w: int, h: int, limit: int) -> tuple[int, int]:
        factor = min(limit / max(1, w), limit / max(1, h), 1.0)
        return max(1, int(w * factor)), max(1, int(h * factor))

    scaled_width, scaled_height = _scale(screen_width, screen_height, max_dim)

    engine_params = {
        "engine_type": "openai",
        "model": args.model,
        "base_url": args.base_url.rstrip("/"),
        "api_key": "pixi-local",
        "temperature": 0.0,
    }
    engine_params_for_grounding = {
        "engine_type": "openai",
        "model": args.ground_model,
        "base_url": args.base_url.rstrip("/"),
        "api_key": "pixi-local",
        "grounding_width": scaled_width,
        "grounding_height": scaled_height,
    }

    emit("status", (
        f"Agent S3 starting on the primary {screen_width}x{screen_height} desktop (primary desktop only)..."
        if _PRIMARY_ONLY else
        f"Agent S3 starting on a {screen_width}x{screen_height} desktop..."
    ))

    try:
        grounding_agent = PixiWindowsACI(
            env=None,
            platform="windows",
            engine_params_for_generation=engine_params,
            engine_params_for_grounding=engine_params_for_grounding,
            width=screen_width,
            height=screen_height,
        )
        agent = AgentS3(
            engine_params,
            grounding_agent,
            platform="windows",
            max_trajectory_length=args.max_trajectory,
            enable_reflection=True,
        )
        agent.reset()
    except Exception as exc:
        emit("error", f"Agent S3 failed to initialise: {exc}")
        traceback.print_exc()
        return 2

    primary_rule = ""
    if _PRIMARY_ONLY:
        _pl, _pt, _pr, _pb = _primary_bounds()
        primary_rule = (
            f"- Desktop (Whole Screen) mode is active. ALL automation must stay strictly inside the primary "
            f"desktop area: x={_pl}..{_pr - 1}, y={_pt}..{_pb - 1}. Never click, drag, scroll, move the cursor, "
            "focus or capture windows outside the primary desktop; ignore any secondary monitors.\n"
        )
    guidance = (
        "\n\nPIXI desktop-control rules:\n"
        "- You are already controlling the real Windows desktop. PIXI's own desktop window is currently in the foreground.\n"
        + primary_rule +
        "- Do NOT click inside the PIXI window or repeat clicks on it. Use agent.open('AppName') to launch applications (for example agent.open('Spotify') or agent.open('Notepad')).\n"
        "- Treat PIXI's window as the user's control panel: leave it running, never navigate it away from the PIXI app, and work in other windows.\n"
        "- Use agent.hotkey([...]) for shortcuts, agent.type(...) to enter text, and agent.done() only after verifying the result on screen.\n"
        "- If an action does not change the screen, do not repeat it; try a different approach.\n"
    )
    instruction = (args.task or "").strip() + guidance

    steps = max(1, int(args.max_steps))
    done = False
    result_text = ""
    error_text = ""
    for step in range(1, steps + 1):
        try:
            emit("status", f"Agent S3 is looking at the screen (step {step}/{steps})...", step=step)
            screenshot = pyautogui.screenshot()
            if screenshot.size != (scaled_width, scaled_height):
                screenshot = screenshot.resize((scaled_width, scaled_height), Image.LANCZOS)
            buffered = io.BytesIO()
            screenshot.save(buffered, format="PNG")
            observation = {"screenshot": buffered.getvalue()}

            info, actions = agent.predict(instruction=instruction, observation=observation)
            code = str((actions or [""])[0]).strip()
            plan_code = " ".join(str((info or {}).get("plan_code") or "").split())
            print(f"[agent_s_runner] step {step} plan_code={plan_code!r} exec_code={code[:500]!r}")

            if code.upper() == "DONE" or "DONE" == plan_code.upper():
                done = True
                result_text = "Done - Agent S3 completed the task."
                emit("result", result_text, step=step)
                break
            if code.upper() == "FAIL":
                error_text = "Agent S3 reported that the task could not be completed."
                emit("error", error_text, step=step)
                break
            if code.upper() == "WAIT":
                emit("step", "Saved a note and is continuing.", step=step)
                time.sleep(1.0)
                continue

            label = plan_code or code
            if not plan_code and ("time.sleep" in code or not code):
                label = "Waiting briefly before retrying"
            label = label[:240]
            emit("step", label, step=step, code=code[:600])

            if not code:
                time.sleep(1.0)
                continue
            try:
                exec(code, {"__builtins__": __builtins__})  # noqa: S102 - upstream ACI-generated code
            except Exception as exc:
                print(f"[agent_s_runner] action execution failed: {exc}")
                emit("status", f"Action failed ({str(exc)[:120]}); Agent S3 is retrying...", step=step)
            time.sleep(0.8)
        except Exception as exc:
            error_text = f"Agent S3 step {step} failed: {exc}"
            emit("error", error_text, step=step)
            traceback.print_exc()
            break
    else:
        error_text = f"Agent S3 reached the {steps}-step limit before finishing the task."
        emit("error", error_text)

    if done:
        return 0
    if not error_text:
        error_text = "Agent S3 did not complete the task."
        emit("error", error_text)
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001 - report crashes to the parent
        emit("error", f"Agent S3 runner crashed: {exc}")
        try:
            traceback.print_exc()
        except Exception:
            pass
        raise SystemExit(2)
