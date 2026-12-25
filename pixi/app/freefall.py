"""Freefall desktop-interaction runtime for PIXI.

Freefall (https://github.com/walidboulanouar/freefall, MIT) runs in its own
virtualenv under ``pixi/freefall_runtime/.venv`` and talks to PIXI's loopback
OpenAI-compatible planner bridge.  PIXI opens the target application from the
application ribbon catalogue first (embedded in the UI app box when Electron
allows it), then runs Freefall with every mouse coordinate clamped to that
opened application window above the taskbar.
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from . import agent_provider, config, events

log = logging.getLogger("pixi.freefall")

RUNTIME_DIR = config.FREEFALL_DIR
RUNNER_SCRIPT = Path(__file__).resolve().parent / "freefall_runner.py"
ELECTRON_DIR = config.ROOT / "electron"
EVENT_PREFIX = "PIXI_FF_EVENT "
CATALOG_PATH = config.DATA / "app_catalog.json"

_STATE: dict[str, Any] = {
    "active": False, "status": "idle", "task": "", "app": {},
    "bounds": {}, "message": "", "pid": 0,
}
_PROC: asyncio.subprocess.Process | None = None
_PENDING: dict[str, asyncio.Future] = {}
_LAST_READY: dict[str, Any] = {}


def runtime_python() -> Path:
    if sys.platform == "win32":
        return RUNTIME_DIR / ".venv" / "Scripts" / "python.exe"
    return RUNTIME_DIR / ".venv" / "bin" / "python"


def available() -> bool:
    """True when legacy Freefall fallback is explicitly enabled and its runtime exists."""
    if not getattr(config, "LEGACY_AUTOMATION_FALLBACK", False):
        return False
    if not runtime_python().exists() or not RUNNER_SCRIPT.exists():
        return False
    return bool(agent_provider.available())


def is_active() -> bool:
    return bool(_STATE.get("active"))


def get_state() -> dict[str, Any]:
    return dict(_STATE)


def _win_subprocess_kwargs() -> dict[str, Any]:
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


# --------------------------------------------------------------------------- #
# Ribbon app catalogue
# --------------------------------------------------------------------------- #
def _clean_catalog(items: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    if not isinstance(items, list):
        return out
    for it in items:
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or "").strip()
        app_id = str(it.get("appId") or "").strip()
        kind = str(it.get("kind") or "").strip()
        launch = str(it.get("launch") or "shell").strip()
        exe = str(it.get("exe") or "").strip()
        target_exe = str(it.get("targetExe") or "").strip()
        if not name or not app_id:
            continue
        if launch not in ("exe", "shell"):
            launch = "shell"
        key = (app_id or name).lower() + "|" + name.lower()
        if key in seen:
            continue
        seen.add(key)
        if not target_exe:
            if kind == "exe" and exe:
                target_exe = exe
            else:
                target_exe = ""
        out.append({
            "id": str(it.get("id") or f"app_{len(out)}").strip(),
            "name": name, "appId": app_id, "kind": kind,
            "launch": launch, "exe": exe, "targetExe": target_exe,
        })
    return out


def store_catalog(items: Any) -> int:
    apps = _clean_catalog(items)
    if not apps:
        return 0
    try:
        CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CATALOG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(apps, ensure_ascii=False), encoding="utf-8")
        tmp.replace(CATALOG_PATH)
    except Exception:
        log.debug("could not save app catalog", exc_info=True)
    return len(apps)


def load_catalog() -> list[dict[str, Any]]:
    try:
        if CATALOG_PATH.exists():
            apps = _clean_catalog(json.loads(CATALOG_PATH.read_text(encoding="utf-8")))
            if apps:
                return apps
    except Exception:
        pass
    # Backend fallback: read the same PowerShell list the Electron ribbon uses.
    try:
        script = ELECTRON_DIR / "list_apps.ps1"
        if script.exists():
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", str(script)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=35, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            raw = (proc.stdout or "").lstrip("\ufeff").strip()
            if raw:
                apps = _clean_catalog(json.loads(raw))
                if apps:
                    store_catalog(apps)
                    return apps
    except Exception:
        log.debug("PowerShell app catalog read failed", exc_info=True)
    return []


_APP_ALIASES: dict[str, tuple[str, ...]] = {
    "browser": ("google chrome", "chrome", "microsoft edge", "edge", "firefox"),
    "calc": ("calculator",),
    "calculator": ("calculator",),
    "explorer": ("file explorer", "explorer"),
    "file explorer": ("file explorer",),
    "file manager": ("file explorer",),
    "vscode": ("visual studio code",),
    "vs code": ("visual studio code",),
    "code": ("visual studio code", "visual studio code - insiders"),
    "word": ("word", "microsoft word"),
    "excel": ("excel", "microsoft excel"),
    "powerpoint": ("powerpoint", "microsoft powerpoint"),
    "ppt": ("powerpoint", "microsoft powerpoint"),
    "outlook": ("outlook", "new outlook"),
    "settings": ("settings",),
    "paint": ("paint", "ms paint"),
    "ms paint": ("paint", "ms paint"),
    "notepad": ("notepad",),
    "note pad": ("notepad",),
    "whatsapp": ("whatsapp",),
    "spotify": ("spotify",),
    "telegram": ("telegram",),
    "discord": ("discord",),
    "steam": ("steam",),
    "terminal": ("windows terminal", "terminal"),
    "cmd": ("command prompt", "terminal"),
    "powershell": ("windows powershell", "powershell"),
    "photos": ("photos",),
    "media player": ("media player", "windows media player", "vlc"),
    "vlc": ("vlc",),
    "snipping tool": ("snipping tool", "snip & sketch"),
    "clock": ("clock",),
    "camera": ("camera",),
    "store": ("microsoft store", "store"),
}


def choose_app_sync(task: str, apps: list[dict[str, Any]]) -> dict[str, Any] | None:
    text = " " + re.sub(r"[^a-z0-9]+", " ", str(task or "").lower()) + " "
    if not apps:
        return None
    # Prefer apps whose full name or a significant alias is explicitly named.
    for alias, names in _APP_ALIASES.items():
        if f" {alias} " in text:
            for target in names:
                for app in apps:
                    if str(app.get("name") or "").lower() == target:
                        return app
            for target in names:
                for app in apps:
                    if target in str(app.get("name") or "").lower():
                        return app
    best: dict[str, Any] | None = None
    best_score = 0.0
    for app in apps:
        name = str(app.get("name") or "").strip()
        low = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
        if not low:
            continue
        score = 0.0
        if f" {low} " in text:
            score = 100.0 + len(low)
        else:
            words = [w for w in low.split() if len(w) >= 3 and w not in {
                "the", "and", "for", "app", "new", "microsoft", "windows", "google",
            }]
            for w in words:
                if f" {w} " in text:
                    score += 8.0 + min(len(w), 8)
        if score > best_score:
            best_score = score
            best = app
    if best is not None and best_score >= 8.0:
        return best
    return None


async def pick_app(task: str) -> dict[str, Any] | None:
    apps = load_catalog()
    if not apps:
        return None
    picked = choose_app_sync(task, apps)
    if picked is not None:
        return picked
    # Ambiguous wording: let the fast text model pick from the ribbon list.
    try:
        from . import grok

        if grok.has_key():
            listing = "\n".join(f"- id={a.get('id')} name={a.get('name')}" for a in apps[:160])
            data = await grok.json_task(
                "Choose which installed application from the list the user wants to interact with. "
                "Return ONLY JSON: {\"id\":\"...\",\"name\":\"...\"} or {\"id\":\"\"} if none fits.",
                f"Task: {task}\nInstalled applications:\n{listing}",
                max_tokens=160,
            )
            if isinstance(data, dict) and data.get("id"):
                want = str(data.get("id"))
                for a in apps:
                    if str(a.get("id")) == want:
                        return a
    except Exception:
        log.debug("LLM app pick failed", exc_info=True)
    return None


# --------------------------------------------------------------------------- #
# UI application-box open handshake
# --------------------------------------------------------------------------- #
async def request_ui_open(app: dict[str, Any], task_id: str = "") -> dict[str, Any] | None:
    """Ask the Electron UI to open/embed the app in the app box and report bounds."""
    if not events.count():
        return None
    rid = uuid.uuid4().hex[:12]
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()
    _PENDING[rid] = fut
    try:
        await events.broadcast({
            "type": "automation.app.open", "request_id": rid,
            "task_id": task_id, "app": app,
        })
        try:
            return await asyncio.wait_for(fut, timeout=38.0)
        except asyncio.TimeoutError:
            log.warning("UI did not report opened automation app in time")
            return None
    finally:
        _PENDING.pop(rid, None)


def resolve_app_ready(payload: dict[str, Any]) -> bool:
    rid = str(payload.get("request_id") or "")
    global _LAST_READY
    _LAST_READY = dict(payload)
    fut = _PENDING.get(rid)
    if fut is not None and not fut.done():
        fut.set_result(dict(payload))
        return True
    return False


# --------------------------------------------------------------------------- #
# Windows window discovery (fallback when no Electron UI is connected)
# --------------------------------------------------------------------------- #
_DPI_AWARE = False


def _enable_dpi_awareness() -> None:
    """Put this process in per-monitor physical-pixel mode before reading rects."""
    global _DPI_AWARE
    if _DPI_AWARE or sys.platform != "win32":
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        set_context = getattr(user32, "SetProcessDpiAwarenessContext", None)
        if set_context is not None:
            set_context.argtypes = [ctypes.c_void_p]
            set_context.restype = ctypes.c_int
            if set_context(ctypes.c_void_p(-4)):
                _DPI_AWARE = True
                return
    except Exception:
        pass
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_int
        if shcore.SetProcessDpiAwareness(2) == 0:
            _DPI_AWARE = True
            return
    except Exception:
        pass
    try:
        ctypes.WinDLL("user32", use_last_error=True).SetProcessDPIAware()
    except Exception:
        pass
    _DPI_AWARE = True


def _win_helpers():
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                    ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    return user32, kernel32, wintypes, RECT


def _proc_path(pid: int) -> str:
    try:
        user32, kernel32, wintypes, _RECT = _win_helpers()
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return str(buf.value)
            return ""
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        return ""


def _top_windows() -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {}
    if sys.platform != "win32":
        return out
    try:
        _enable_dpi_awareness()
        user32, _kernel32, _wintypes, RECT = _win_helpers()

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _cb(h, _l):
            if not user32.IsWindowVisible(h):
                return True
            n = user32.GetWindowTextLengthW(h)
            if n <= 0:
                return True
            title_buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(h, title_buf, n + 1)
            title = str(title_buf.value or "")
            if not title:
                return True
            r = RECT()
            if not user32.GetWindowRect(h, ctypes.byref(r)):
                return True
            if (r.right - r.left) < 80 or (r.bottom - r.top) < 60:
                return True
            cls_buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(h, cls_buf, 256)
            cls = str(cls_buf.value or "")
            if cls in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW",
                       "Windows.UI.Core.CoreWindow"):
                return True
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            out[int(h)] = {
                "hwnd": int(h), "title": title, "cls": cls,
                "pid": int(pid.value),
                "rect": (int(r.left), int(r.top), int(r.right), int(r.bottom)),
                "path": _proc_path(int(pid.value)),
            }
            return True

        user32.EnumWindows(_cb, 0)
    except Exception:
        log.debug("window enumeration failed", exc_info=True)
    return out


def _work_area() -> tuple[int, int, int, int]:
    try:
        _enable_dpi_awareness()
        user32, _kernel32, _wintypes, RECT = _win_helpers()
        r = RECT()
        if user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):
            return int(r.left), int(r.top), int(r.right), int(r.bottom)
    except Exception:
        pass
    return 0, 0, 4096, 4096


def _safe_rect(rect: tuple[int, int, int, int]) -> dict[str, int]:
    wl, wt, wr, wb = _work_area()
    l, t = max(rect[0], wl), max(rect[1], wt)
    r, b = min(rect[2], wr), min(rect[3], wb)
    if r <= l or b <= t:
        l, t, r, b = rect
    return {"x": int(l), "y": int(t), "width": max(1, int(r - l)), "height": max(1, int(b - t))}


def _launch_app_process(app: dict[str, Any]) -> subprocess.Popen | None:
    launch = str(app.get("launch") or "shell")
    app_id = str(app.get("appId") or "").strip()
    exe = str(app.get("exe") or "").strip()
    flags = 0
    if sys.platform == "win32":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    try:
        if launch == "exe":
            if not exe or not Path(exe).exists():
                return None
            return subprocess.Popen([exe], cwd=str(Path(exe).parent), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    close_fds=True, creationflags=flags)
        if not app_id:
            return None
        return subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, close_fds=True)
    except Exception:
        log.warning("failed to launch app %s", app.get("name"), exc_info=True)
        return None


def _find_app_window(app: dict[str, Any], before: dict[int, Any], launched_pid: int,
                     timeout: float = 22.0) -> dict[str, Any] | None:
    name_low = str(app.get("name") or "").lower()
    target = str(app.get("targetExe") or app.get("exe") or "").lower()
    target_stem = Path(target).stem.lower() if target else ""
    deadline = time.time() + timeout
    started = time.time()
    best: tuple[float, dict[str, Any]] | None = None
    while time.time() < deadline:
        wins = _top_windows()
        scored: list[tuple[float, dict[str, Any]]] = []
        for w in wins.values():
            p = str(w.get("path") or "").lower()
            stem = Path(p).stem.lower() if p else ""
            title_low = str(w.get("title") or "").lower()
            score = 0.0
            if p and target and p == target:
                score += 100
            if stem and target_stem and stem == target_stem:
                score += 80
            if launched_pid and int(w.get("pid") or 0) == launched_pid:
                score += 70
            if name_low and (title_low == name_low or name_low in title_low):
                score += 50
            if int(w.get("hwnd") or 0) in before:
                score -= 35  # prefer a newly opened window
            if str(w.get("cls") or "") == "#32770":
                score -= 20
            if score > 0:
                scored.append((score, w))
        if scored:
            scored.sort(key=lambda x: x[0], reverse=True)
            best = scored[0]
            # An already-running instance is fine once the launch had a moment
            # to bring it to the front (the launcher shell can reuse it).
            fresh = int(best[1].get("hwnd") or 0) not in before
            if best[0] >= 50 or (not fresh and time.time() - started >= 2.5) or time.time() + 1.5 >= deadline:
                return best[1]
        time.sleep(0.35)
    return best[1] if best else None


def open_app_backend(app: dict[str, Any]) -> dict[str, Any]:
    """Open the app without Electron and return its standalone window bounds."""
    before = set(_top_windows().keys())
    proc = _launch_app_process(app)
    if proc is None:
        return {"ok": False, "error": f"Could not launch {app.get('name') or 'application'}."}
    w = _find_app_window(app, before, int(proc.pid or 0))
    if not w:
        return {"ok": False, "error": f"Could not find the {app.get('name') or 'application'} window."}
    # Give the window a moment to finish drawing.
    time.sleep(0.35)
    wins = _top_windows()
    cur = wins.get(int(w["hwnd"])) or w
    return {
        "ok": True, "embedded": False, "fallback": True,
        "bounds": _safe_rect(tuple(cur["rect"])),
        "hwnd": int(cur["hwnd"]), "pid": int(cur["pid"]),
        "app": app,
    }


# --------------------------------------------------------------------------- #
# Freefall process run
# --------------------------------------------------------------------------- #
async def _emit(on_update: Callable[..., Any] | None, event: dict[str, Any]) -> None:
    if on_update is None:
        return
    try:
        res = on_update(event)
        if asyncio.iscoroutine(res):
            await res
    except Exception:
        log.debug("freefall update callback failed", exc_info=True)


def _parse_event(line: str) -> dict[str, Any] | None:
    text = line.strip()
    if not text.startswith(EVENT_PREFIX):
        return None
    try:
        obj = json.loads(text[len(EVENT_PREFIX):])
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


async def _kill_proc(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        if sys.platform == "win32" and proc.pid:
            await asyncio.to_thread(
                subprocess.run, ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True, timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
    except Exception:
        pass


async def run_task(task: str, *, task_id: str = "", app: dict[str, Any] | None = None,
                   timeout: float | None = None, approved: bool = False,
                   on_update: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Open the target ribbon app in PIXI's app box, then run Freefall inside it."""
    global _PROC
    task = str(task or "").strip()
    if not task:
        return {"ok": False, "error": "No task text."}
    if _STATE.get("active"):
        return {"ok": False, "busy": True, "error": "Freefall is already interacting with the computer."}
    if not available():
        return {"ok": False, "error": "Freefall runtime is not installed."}

    from . import automation, policy

    desktop_mode = automation.is_desktop_mode()
    target_app = app if isinstance(app, dict) and app.get("appId") else await pick_app(task)
    if not target_app and desktop_mode:
        target_app = {"id": "desktop", "name": "Desktop", "appId": "", "kind": "desktop", "launch": "desktop"}
    if not target_app:
        return {
            "ok": False,
            "error": "I could not match this task to an application in the application ribbon, "
                     "so I did not click anywhere outside an opened app window.",
        }
    if not target_app.get("targetExe") and target_app.get("kind") == "exe":
        target_app = {**target_app, "targetExe": target_app.get("exe", "")}
    off_limits = automation.hands_off(target_app)
    if off_limits:
        return {
            "ok": False, "blocked": True,
            "error": f"I won't automate {off_limits} because it handles commands, passwords or credentials.",
        }
    task_decision = policy.classify_automation_task(task)
    if task_decision.level == policy.DENY:
        return {"ok": False, "blocked": True, "error": task_decision.reason}
    if task_decision.level == policy.ASK and not approved:
        from . import tools
        ok, status = await tools.request_approval(
            "pc_control", {"task": task, "app": target_app.get("name", "")},
            task_decision.reason, timeout=120,
        )
        if not ok:
            return {"ok": False, "cancelled": True,
                    "error": f"User {status} the risky desktop action."}

    _STATE.update({
        "active": True, "status": "running", "task": task, "app": target_app,
        "bounds": {}, "message": (
            "Freefall is working on the primary desktop..." if desktop_mode
            else f"Opening {target_app.get('name', 'application')}..."
        ), "pid": 0,
    })
    if desktop_mode:
        await _emit(on_update, {
            "kind": "status",
            "text": "Desktop (Whole Screen) mode is active; Freefall stays inside the primary desktop.",
        })
    else:
        await _emit(on_update, {"kind": "status", "text": f"Opening {target_app.get('name', 'application')} in the app box..."})

    if desktop_mode:
        # Whole-desktop mode: keep the desktop preview open and restrict all
        # Freefall activity to the primary desktop area.
        bounds = automation.primary_desktop_rect()
        hwnd = 0
        pid = 0
        embedded = False
    else:
        try:
            ready = await request_ui_open(target_app, task_id=task_id)
        except asyncio.CancelledError:
            _STATE.update({"active": False, "status": "stopped", "message": "Stopped."})
            raise
        if ready and (ready.get("ok") or ready.get("bounds")):
            if ready.get("bounds"):
                bounds = ready["bounds"]
            else:
                ready = None
        if not ready:
            # No UI (or UI could not open it): launch via the same ribbon appId and
            # constrain to the resulting standalone window.
            try:
                ready = await asyncio.to_thread(open_app_backend, target_app)
            except asyncio.CancelledError:
                _STATE.update({"active": False, "status": "stopped", "message": "Stopped."})
                raise
            except Exception as exc:
                log.warning("app launch fallback failed", exc_info=True)
                ready = {"ok": False, "error": f"Could not open {target_app.get('name', 'application')}: {exc}"}
        if not ready or not ready.get("ok") or not ready.get("bounds"):
            err = (ready or {}).get("error") or f"Could not open {target_app.get('name', 'application')}."
            _STATE.update({"active": False, "status": "failed", "message": err})
            return {"ok": False, "error": err, "engine": "freefall", "model": "freefall-pixi"}

        bounds = ready["bounds"]
        hwnd = int(ready.get("hwnd") or 0)
        pid = int(ready.get("pid") or 0)
        embedded = bool(ready.get("embedded"))
        # Never let automation escape the primary desktop even if bounds are wrong.
        intersected = automation.intersect_bounds(
            [bounds.get("x", 0), bounds.get("y", 0),
             bounds.get("x", 0) + bounds.get("width", 0),
             bounds.get("y", 0) + bounds.get("height", 0)]
        )
        if intersected:
            bounds = {"x": intersected[0], "y": intersected[1],
                      "width": max(1, intersected[2] - intersected[0]),
                      "height": max(1, intersected[3] - intersected[1])}
    _STATE.update({
        "bounds": bounds, "pid": pid, "embedded": embedded,
        "message": (
            "Freefall is working on the primary desktop..." if desktop_mode
            else f"Freefall is working inside {target_app.get('name', 'application')}..."
        ),
    })
    await _emit(on_update, {
        "kind": "step",
        "text": (
            f"Primary desktop bounds {bounds.get('width')}x{bounds.get('height')}; "
            "Freefall clicks and screenshots are limited to the primary desktop."
            if desktop_mode else
            f"{target_app.get('name', 'application')} opened "
            f"({'embedded in app box' if embedded else 'standalone window'}); "
            f"Freefall clicks are limited to its window."
        ),
    })

    env = os.environ.copy()
    env.update({
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "FREEFALL_PROVIDER": f"openai-compatible:{config.FREEFALL_MODEL or 'pixi-planner'}",
        "FREEFALL_DECIDER": "local",
        "FREEFALL_OPENAI_COMPATIBLE_BASE_URL": f"http://127.0.0.1:{config.PORT}/v1",
        "FREEFALL_COORDINATE_SPACE": "pixels",
        # 1280px long edge keeps the model's screenshot within standard vision
        # tiling (no provider-side resize) and Freefall maps its clicks back to
        # physical screen pixels itself.
        "FREEFALL_MAX_EDGE": "1280",
        "FREEFALL_FPS": "3",
        "FREEFALL_MAX_SECONDS": str(min(180, int(timeout or config.FREEFALL_TIMEOUT or 240))),
        "FREEFALL_DATA_DIR": str(config.DATA / "freefall"),
        "FREEFALL_RUNS_DIR": str(config.DATA / "freefall_runs"),
        "FREEFALL_ALLOW_CLEARTEXT_BASE_URL": "1",
    })
    cmd = [
        str(runtime_python()), str(RUNNER_SCRIPT),
        "--task", task,
        "--bounds", f"{int(bounds['x'])},{int(bounds['y'])},{int(bounds['width'])},{int(bounds['height'])}",
        "--app-name", str(target_app.get("name") or "application"),
        "--hwnd", str(hwnd), "--pid", str(pid),
        "--model", str(config.FREEFALL_MODEL or "pixi-planner"),
        "--max-turns", str(int(config.FREEFALL_MAX_TURNS or 12)),
    ]
    if desktop_mode:
        cmd.append("--primary-only")

    limit = float(timeout or config.FREEFALL_TIMEOUT or 240)
    steps: list[str] = []
    result_text = ""
    error_text = ""
    timed_out = False
    code = -1

    async def consume(proc: asyncio.subprocess.Process) -> None:
        nonlocal result_text, error_text
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if not line:
                continue
            ev = _parse_event(line)
            if ev:
                kind = str(ev.get("kind") or "")
                text = str(ev.get("text") or "").strip()
                if not text:
                    continue
                if kind == "result":
                    result_text = text
                    _STATE["message"] = text[:300]
                    await _emit(on_update, {"kind": "say", "text": text})
                elif kind == "error":
                    error_text = text
                    _STATE["message"] = text[:300]
                    await _emit(on_update, {"kind": "say", "text": text})
                elif kind == "say":
                    clean = text[4:].strip() if text.lower().startswith("say:") else text
                    clean = clean.strip().strip('"')
                    if clean:
                        steps.append(f"say: {clean[:200]}")
                        _STATE["message"] = clean[:300]
                        await _emit(on_update, {"kind": "say", "text": clean})
                elif kind == "warning":
                    steps.append(text[:240])
                    await _emit(on_update, {"kind": "step", "text": text[:240]})
                else:
                    if text.startswith("cmd "):
                        # "cmd 1.2  click 100 200"
                        parts = text.split(None, 2)
                        text = parts[2] if len(parts) >= 3 else text
                    steps.append(text[:240])
                    _STATE["message"] = text[:300]
                    await _emit(on_update, {"kind": "step", "text": text[:240]})
                _STATE["message"] = str(_STATE.get("message") or "")[:300]
            else:
                low = line.lower()
                if "provider error" in low or "traceback" in low or "error:" in low:
                    error_text = error_text or line[:500]
                    log.warning("freefall output: %s", line[:400])

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=str(RUNTIME_DIR), env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=1024 * 1024,
            **_win_subprocess_kwargs(),
        )
        _PROC = proc
        _STATE["pid"] = proc.pid or 0

        async def drain_err() -> str:
            assert proc.stderr is not None
            chunks: list[str] = []
            while True:
                raw = await proc.stderr.readline()
                if not raw:
                    break
                chunks.append(raw.decode("utf-8", errors="replace"))
                if len(chunks) > 80:
                    del chunks[:40]
            return "".join(chunks)

        try:
            await asyncio.wait_for(asyncio.gather(consume(proc), proc.wait(), drain_err()), timeout=limit)
        except asyncio.TimeoutError:
            timed_out = True
            error_text = error_text or f"Freefall timed out after {int(limit)}s."
            await _kill_proc(proc)
        code = proc.returncode if proc.returncode is not None else -1
    except asyncio.CancelledError:
        _STATE.update({"active": False, "status": "stopped", "message": "Stopped."})
        if _PROC is not None:
            await _kill_proc(_PROC)
        raise
    except Exception as exc:
        error_text = str(exc)
        log.warning("freefall run failed", exc_info=True)
    finally:
        _PROC = None

    result_clean = result_text
    summary = ""
    status_word = ""
    if result_clean:
        detail = result_clean[7:].strip() if result_clean.lower().startswith("result:") else result_clean
        # "done after N turn(s), M command(s): summary"
        if ": " in detail:
            head, summary = detail.split(": ", 1)
        else:
            head, summary = detail, ""
        status_word = head.split()[0].lower() if head else ""
    ok = (not timed_out and code == 0 and not error_text and status_word == "done")
    if not ok and not error_text:
        if timed_out:
            error_text = f"Freefall timed out after {int(limit)}s."
        elif status_word == "max_turns":
            error_text = "Freefall used all of its turns without confirming the task was done."
            if result_clean:
                error_text += f" ({result_clean[:240]})"
        elif status_word:
            error_text = f"Freefall ended with status '{status_word}': {detail[:400]}"
        else:
            error_text = "Freefall did not report completion."
    if ok:
        reply = summary or "Done - I completed the task inside the opened application."
        if not reply.lower().startswith("done"):
            reply = f"Done in {target_app.get('name', 'the app')}: {reply}"
    else:
        detail = error_text or result_clean or "Freefall did not complete the task."
        reply = f"I couldn't finish the task in {target_app.get('name', 'the application')}: {detail[:500]}"
    _STATE.update({
        "active": False, "status": "done" if ok else "failed",
        "message": (result_text or error_text or reply)[:300],
    })
    return {
        "ok": ok, "engine": "freefall", "model": "freefall (pixi-planner vision)",
        "reply": reply, "result": result_text, "error": "" if ok else (error_text or result_text)[:600],
        "steps": steps, "app": target_app, "bounds": bounds, "embedded": embedded,
    }


async def stop() -> dict[str, Any]:
    proc = _PROC
    _STATE["status"] = "stopped"
    if proc is not None:
        await _kill_proc(proc)
    _STATE["active"] = False
    return get_state()
