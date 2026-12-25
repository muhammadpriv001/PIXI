"""Agent S3 whole-PC control runner for PIXI.

Agent S3 (https://github.com/simular-ai/Agent-S, Apache-2.0, ``gui-agents``)
runs in its own virtualenv under ``pixi/agent_s_runtime/.venv``.  This module:

* starts / stops the Agent S3 runner subprocess (``agent_s_runner.py``) and
  streams its progress events into PIXI's task records and API state,
* exposes the current control state to the desktop overlay and the API,
* keeps the native Windows overlay process alive (see ``overlay.py``) and
  tells it whether it is excluded from screen capture (``WDA_EXCLUDEFROMCAPTURE``)
  or must hide while the agent takes screenshots,
* borrows the user's pointer during control and returns it afterwards,
* gives focus back to the PIXI desktop window (Electron) when control finishes.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from . import agent_provider, config

log = logging.getLogger("pixi.agent_s")

RUNTIME_DIR = config.AGENT_S_DIR
RUNS_DIR = config.DATA / "agent_s_runs"
RUNNER_SCRIPT = Path(__file__).resolve().parent / "agent_s_runner.py"
OVERLAY_SCRIPT = Path(__file__).resolve().parent / "overlay.py"
OVERLAY_MARKER = config.DATA / "overlay_instance.json"
EVENT_PREFIX = "PIXI_AS3_EVENT "

STATE: dict[str, Any] = {
    "active": False,
    "status": "idle",          # idle | running | done | failed | stopped
    "task": "",
    "message": "",
    "steps": [],
    "result": "",
    "error": "",
    "task_id": "",
    "engine": "agent_s3",
    "provider": "",
    "pid": 0,
    "started_at": 0.0,
    "finished_at": 0.0,
    "updated_at": 0.0,
    # While true, the desktop border/cursor overlay hides so screenshots are
    # captured from the real desktop with nothing covering it.  When the
    # overlay confirms WDA_EXCLUDEFROMCAPTURE this stays false and the user
    # keeps seeing the teal border/cursor in Agent S3 screenshots.
    "capture": False,
    "desktop_mode": False,
}

_PROC: asyncio.subprocess.Process | None = None
_OVERLAY: subprocess.Popen | None = None
_OVERLAY_STARTED_AT = 0.0


def _windows_subprocess_kwargs() -> dict[str, Any]:
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def runtime_python() -> Path:
    if sys.platform == "win32":
        return RUNTIME_DIR / ".venv" / "Scripts" / "python.exe"
    return RUNTIME_DIR / ".venv" / "bin" / "python"


def tesseract_path() -> str:
    configured = (os.environ.get("AGENT_S_TESSERACT") or getattr(config, "AGENT_S_TESSERACT", "") or "").strip()
    if configured and Path(configured).exists():
        return configured
    candidates = [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ]
    for cand in candidates:
        if Path(cand).exists():
            return cand
    for folder in (os.environ.get("PATH") or "").split(os.pathsep):
        try:
            exe = Path(folder) / ("tesseract.exe" if sys.platform == "win32" else "tesseract")
            if exe.exists():
                return str(exe)
        except Exception:
            pass
    return ""


def available() -> bool:
    """True when legacy Agent S3 fallback is explicitly enabled and its runtime exists."""
    if not getattr(config, "LEGACY_AUTOMATION_FALLBACK", False):
        return False
    if not runtime_python().exists() or not RUNNER_SCRIPT.exists():
        return False
    if not tesseract_path():
        return False
    return bool(agent_provider.available())


def is_active() -> bool:
    return bool(STATE.get("active"))


def get_state() -> dict[str, Any]:
    return {**STATE, "steps": list(STATE.get("steps") or [])}


def whatsapp_number() -> str:
    """The WhatsApp contact (with country code) that receives PIXI updates."""
    return config.WHATSAPP_NUMBER


# --------------------------------------------------------------------------- #
# overlay process
# --------------------------------------------------------------------------- #
def _overlay_file_version() -> str:
    try:
        return hashlib.sha256(OVERLAY_SCRIPT.read_bytes()).hexdigest()[:16]
    except Exception:
        return ""


def _read_overlay_marker() -> dict[str, Any]:
    try:
        data = json.loads(OVERLAY_MARKER.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except Exception:
            return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def _kill_pid_tree(pid: int) -> None:
    if not pid or pid <= 0:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                capture_output=True, timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            os.kill(pid, 9)
    except Exception:
        pass


def overlay_alive() -> bool:
    if _OVERLAY is not None and _OVERLAY.poll() is None:
        return True
    marker = _read_overlay_marker()
    return bool(
        marker.get("version") == _overlay_file_version()
        and _pid_alive(int(marker.get("pid") or 0))
    )


def overlay_capture_excluded() -> bool:
    """True when the running overlay confirms it is excluded from capture."""
    marker = _read_overlay_marker()
    if marker.get("version") != _overlay_file_version():
        return False
    if not _pid_alive(int(marker.get("pid") or 0)):
        return False
    return bool(marker.get("capture_excluded"))


def ensure_overlay(force: bool = False) -> bool:
    """Start the native overlay process if it is not already running."""
    global _OVERLAY, _OVERLAY_STARTED_AT
    if not OVERLAY_SCRIPT.exists():
        return False
    version = _overlay_file_version()
    marker = _read_overlay_marker()
    old_pid = int(marker.get("pid") or 0)
    if marker.get("version") == version and _pid_alive(old_pid):
        if _OVERLAY is None or _OVERLAY.poll() is not None:
            # Adopt the already-running overlay from a previous server process.
            return True
        return True
    # Stale overlay from older code: remove it so the single-instance mutex is
    # released and the new version (with capture exclusion) can start.
    if old_pid and _pid_alive(old_pid):
        _kill_pid_tree(old_pid)
        time.sleep(0.25)
    if _OVERLAY is not None and _OVERLAY.poll() is None:
        try:
            _OVERLAY.terminate()
        except Exception:
            pass
        _OVERLAY = None
    now = time.time()
    if not force and now - _OVERLAY_STARTED_AT < 3.0:
        return False
    _OVERLAY_STARTED_AT = now
    py = sys.executable or str(runtime_python())
    log_path = config.DATA / "overlay.log"
    try:
        log_file = open(log_path, "ab", buffering=0)
    except Exception:
        log_file = subprocess.DEVNULL  # type: ignore[assignment]
    try:
        _OVERLAY = subprocess.Popen(
            [py, str(OVERLAY_SCRIPT), "--port", str(config.PORT)],
            cwd=str(config.ROOT),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=log_file,
            close_fds=True,
            **_windows_subprocess_kwargs(),
        )
    except Exception:
        log.warning("failed to start overlay process", exc_info=True)
        return False
    finally:
        if log_file is not subprocess.DEVNULL:
            try:
                log_file.close()  # type: ignore[union-attr]
            except Exception:
                pass
    # Give the overlay a moment to create its windows and write the marker.
    deadline = time.time() + 3.0
    while time.time() < deadline:
        m = _read_overlay_marker()
        if m.get("version") == version and _pid_alive(int(m.get("pid") or 0)):
            return True
        time.sleep(0.08)
    return _OVERLAY is not None and _OVERLAY.poll() is None


def stop_overlay() -> None:
    global _OVERLAY
    proc = _OVERLAY
    _OVERLAY = None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except Exception:
            pass
        return
    marker = _read_overlay_marker()
    pid = int(marker.get("pid") or 0)
    if pid and _pid_alive(pid):
        _kill_pid_tree(pid)


# --------------------------------------------------------------------------- #
# Pointer borrowing
# --------------------------------------------------------------------------- #
def _get_cursor_pos() -> tuple[int, int] | None:
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        class _POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        pt = _POINT()
        if ctypes.WinDLL("user32", use_last_error=True).GetCursorPos(ctypes.byref(pt)):
            return int(pt.x), int(pt.y)
    except Exception:
        pass
    return None


def _set_cursor_pos(pos: tuple[int, int] | None) -> None:
    if sys.platform != "win32" or pos is None:
        return
    try:
        import ctypes

        ctypes.WinDLL("user32", use_last_error=True).SetCursorPos(int(pos[0]), int(pos[1]))
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Return focus to the PIXI app after whole-PC control finishes
# --------------------------------------------------------------------------- #
_PIXI_TITLE = "PIXI - Personal Interactive eXpression Interpreter"
_PIXI_WINDOW_FILE = config.DATA / "pixi_window.json"
_BROWSER_STEMS = {"chrome", "msedge", "firefox", "brave", "opera"}
# PIXI's desktop frontend is Electron (process stem ``electron`` in
# development, ``pixi`` when packaged).  Older browser-hosted windows are
# still recognised so upgrades keep working.
_DESKTOP_STEMS = _BROWSER_STEMS | {"electron", "pixi"}


def _window_process_stem(hwnd: int) -> str:
    """Lowercase executable stem (e.g. ``chrome``) owning ``hwnd``, or ''."""
    if sys.platform != "win32" or not hwnd:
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
        handle = kernel32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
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


def _window_title(hwnd: int) -> str:
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value.strip()
    except Exception:
        return ""


def _is_pixi_title(title: str, proc: str = "") -> bool:
    low = (title or "").strip().lower()
    if not low:
        return False
    # Never match VS Code ("index.html - PIXI - Visual Studio Code") or
    # File Explorer ("PIXI - File Explorer").  PIXI lives in its Electron
    # desktop window (or, on older installs, a browser window).
    if _PIXI_TITLE.lower() in low:
        if not proc or proc in _DESKTOP_STEMS:
            return True
        return False
    if low.startswith("pixi - ") and ("chrome" in low or "edge" in low or "firefox" in low
                                      or "brave" in low or "opera" in low):
        return (not proc) or proc in _BROWSER_STEMS
    return False


def is_browser_window(hwnd: int) -> bool:
    return bool(hwnd) and _window_process_stem(hwnd) in _BROWSER_STEMS


def is_pixi_window(hwnd: int) -> bool:
    """True when ``hwnd`` is PIXI's own desktop window (Electron or legacy browser)."""
    if not hwnd:
        return False
    proc = _window_process_stem(hwnd)
    if proc not in _DESKTOP_STEMS:
        return False
    return _is_pixi_title(_window_title(hwnd), proc)


def _remember_pixi_window(hwnd: int) -> None:
    if not hwnd:
        return
    try:
        _PIXI_WINDOW_FILE.parent.mkdir(parents=True, exist_ok=True)
        _PIXI_WINDOW_FILE.write_text(json.dumps({
            "hwnd": int(hwnd),
            "title": _window_title(hwnd),
            "proc": _window_process_stem(hwnd),
            "saved_at": time.time(),
        }), encoding="utf-8")
    except Exception:
        pass


def _load_remembered_pixi_window() -> int:
    try:
        data = json.loads(_PIXI_WINDOW_FILE.read_text(encoding="utf-8"))
        hwnd = int(data.get("hwnd") or 0)
    except Exception:
        return 0
    if not hwnd:
        return 0
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        if user32.IsWindow(hwnd) and is_pixi_window(hwnd):
            return hwnd
    except Exception:
        pass
    return 0


def foreground_window() -> int:
    """HWND of the current foreground window, or 0."""
    if sys.platform != "win32":
        return 0
    try:
        import ctypes

        return int(ctypes.WinDLL("user32", use_last_error=True).GetForegroundWindow() or 0)
    except Exception:
        return 0


def find_pixi_window(prefer_hwnd: int = 0) -> int:
    """HWND of PIXI's desktop window (the exact window we were started from)."""
    if sys.platform != "win32":
        return 0
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        matches: list[int] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _enum(hwnd: int, _lparam: int) -> bool:
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                h = int(hwnd)
                title = _window_title(h)
                if not title:
                    return True
                proc = _window_process_stem(h)
                if proc in _DESKTOP_STEMS and _is_pixi_title(title, proc):
                    matches.append(h)
            except Exception:
                pass
            return True

        user32.EnumWindows(_enum, 0)
        preferred = int(prefer_hwnd or 0)
        if preferred and user32.IsWindow(preferred):
            proc = _window_process_stem(preferred)
            if proc in _DESKTOP_STEMS:
                if preferred in matches or _is_pixi_title(_window_title(preferred), proc):
                    return preferred
        if matches:
            fg = foreground_window()
            if fg in matches:
                return fg
            return matches[0]
        return 0
    except Exception:
        log.debug("could not locate PIXI window", exc_info=True)
        return 0


def restore_pixi_window(hwnd: int = 0) -> bool:
    """Bring the exact PIXI desktop window we started from back to the foreground."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        target = int(hwnd or 0)
        if target and not user32.IsWindow(target):
            target = 0
        if not target:
            target = find_pixi_window()
        if not target:
            target = _load_remembered_pixi_window()
        if not target:
            log.debug("PIXI window not found while restoring focus")
            return False
        _remember_pixi_window(target)

        def _fg() -> int:
            return int(user32.GetForegroundWindow() or 0)

        def _activate(t: int) -> bool:
            if user32.IsIconic(t):
                user32.ShowWindow(t, 9)  # SW_RESTORE
            else:
                user32.ShowWindow(t, 5)  # SW_SHOW
            # Attach our input queue to the foreground/target threads so
            # SetForegroundWindow is granted even when another app has focus.
            cur_tid = int(kernel32.GetCurrentThreadId())
            fg = _fg()
            fg_tid = int(user32.GetWindowThreadProcessId(fg, None)) if fg else 0
            tgt_tid = int(user32.GetWindowThreadProcessId(t, None))
            attached: list[int] = []
            for tid in {fg_tid, tgt_tid}:
                if tid and tid != cur_tid:
                    try:
                        if user32.AttachThreadInput(cur_tid, tid, True):
                            attached.append(tid)
                    except Exception:
                        pass
            try:
                user32.BringWindowToTop(t)
                user32.SetForegroundWindow(t)
                user32.SetActiveWindow(t)
                user32.SetFocus(t)
            finally:
                for tid in attached:
                    try:
                        user32.AttachThreadInput(cur_tid, tid, False)
                    except Exception:
                        pass
            if _fg() == t:
                return True
            # Alt-key tap releases Windows' foreground lock on some builds.
            user32.keybd_event(0x12, 0, 0, 0)  # VK_MENU down
            user32.keybd_event(0x12, 0, 2, 0)  # VK_MENU up
            user32.SetForegroundWindow(t)
            if _fg() == t:
                return True
            # Last resort: minimize + restore the target window.
            user32.ShowWindow(t, 6)  # SW_MINIMIZE
            user32.ShowWindow(t, 9)  # SW_RESTORE
            user32.SetForegroundWindow(t)
            if _fg() == t:
                return True
            try:
                sw = getattr(user32, "SwitchToThisWindow", None)
                if sw:
                    sw(t, True)
            except Exception:
                pass
            return _fg() == t

        if _activate(target):
            return True
        fallback = find_pixi_window()
        if fallback and fallback != target:
            return _activate(fallback)
        return False
    except Exception:
        log.debug("could not restore PIXI window focus", exc_info=True)
        return False


# --------------------------------------------------------------------------- #
# Agent S3 control
# --------------------------------------------------------------------------- #
UpdateFn = Callable[[dict[str, Any]], Awaitable[None] | None]


async def _emit_update(on_update: UpdateFn | None, event: dict[str, Any]) -> None:
    if on_update is None:
        return
    try:
        res = on_update(event)
        if asyncio.iscoroutine(res):
            await res
    except Exception:
        log.debug("agent_s progress callback failed", exc_info=True)


async def _broadcast(event: str) -> None:
    try:
        from . import events

        await events.broadcast({"type": "agent_s.state", "event": event, "state": get_state()})
    except Exception:
        log.debug("agent_s broadcast failed", exc_info=True)


def _parse_event(raw: str) -> dict[str, Any] | None:
    line = raw.strip()
    if not line.startswith(EVENT_PREFIX):
        return None
    try:
        obj = json.loads(line[len(EVENT_PREFIX):])
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None


def _save_run_log(path: Path, meta: dict[str, Any], events: list[dict[str, Any]]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {**meta, "events": events}
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


async def run_task(task: str, *, task_id: str = "", provider: str | None = None,
                   max_turns: int | None = None, timeout: float | None = None,
                   approved: bool = False,
                   on_update: UpdateFn | None = None) -> dict[str, Any]:
    """Run one Agent S3 desktop task.  Blocks until it finishes or is stopped."""
    global _PROC
    task = (task or "").strip()
    if not task:
        return {"ok": False, "error": "No task text."}
    from . import automation, policy
    desktop_mode = automation.is_desktop_mode()
    off_limits = automation.hands_off(task)
    if off_limits:
        return {"ok": False, "blocked": True,
                "error": f"I won't automate {off_limits} because it handles commands, passwords or credentials."}
    task_decision = policy.classify_automation_task(task)
    if task_decision.level == policy.DENY:
        return {"ok": False, "blocked": True, "error": task_decision.reason}
    if task_decision.level == policy.ASK and not approved:
        from . import tools
        ok, status = await tools.request_approval(
            "pc_control", {"task": task}, task_decision.reason, timeout=120)
        if not ok:
            return {"ok": False, "cancelled": True,
                    "error": f"User {status} the risky desktop action."}
    # WhatsApp is handled exclusively through the connected WhatsApp bridge
    # (send/schedule/contacts and PIXI-group listening), never desktop control
    # or a browser WhatsApp Web tab.  Refuse any such task as a last resort.
    if re.search(r"\b(whatsapp|wa)\b", task.lower()):
        return {
            "ok": False,
            "error": "WhatsApp is handled through the connected WhatsApp bridge, not desktop control.",
        }
    if STATE.get("active"):
        return {"ok": False, "busy": True, "error": "Agent S3 is already controlling the computer."}
    py = runtime_python()
    if not py.exists():
        return {"ok": False, "error": f"Agent S3 runtime not found at {py}."}
    tesseract = tesseract_path()
    if not tesseract:
        return {"ok": False, "error": "Tesseract OCR is not installed for Agent S3."}
    if not agent_provider.available():
        return {"ok": False, "error": "No vision model provider is available for Agent S3."}

    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    run_base = RUNS_DIR / f"{stamp}-{(task_id or 'task')[:12]}"
    log_path = run_base.with_suffix(".log")
    json_path = run_base.with_suffix(".json")

    user_hand = _get_cursor_pos()
    # Remember the exact PIXI desktop window that the user is chatting from.
    # Even if its title changes during control, its HWND lets us return to that
    # exact window instead of another app or a newly opened window.
    original_foreground = foreground_window()
    original_pixi = find_pixi_window(prefer_hwnd=original_foreground)
    if not original_pixi and (is_browser_window(original_foreground) or is_pixi_window(original_foreground)):
        # Legacy browser host with a non-PIXI tab active, or PIXI window whose
        # title was momentarily changed: that foreground window is still the
        # one the user invoked PIXI from.
        original_pixi = original_foreground
    if not original_pixi:
        original_pixi = _load_remembered_pixi_window()
    if original_pixi:
        _remember_pixi_window(original_pixi)
    overlay_ok = await asyncio.to_thread(ensure_overlay, True)
    capture_excluded = bool(overlay_ok and overlay_capture_excluded())
    if not capture_excluded:
        log.info("Overlay capture exclusion unavailable; hiding overlay during Agent S3 capture")

    max_steps = int(max_turns or config.AGENT_S_MAX_STEPS or 15)
    limit = float(timeout or config.AGENT_S_TIMEOUT or 360)
    base_url = f"http://127.0.0.1:{config.PORT}/v1"
    cmd = [
        str(py), str(RUNNER_SCRIPT),
        "--task", task,
        "--log-file", str(log_path),
        "--base-url", base_url,
        "--model", str(config.AGENT_S_MODEL or "pixi-planner"),
        "--ground-model", str(config.AGENT_S_GROUND_MODEL or "pixi-grounding"),
        "--max-steps", str(max_steps),
        "--max-trajectory", str(int(config.AGENT_S_MAX_TRAJECTORY or 8)),
        "--tesseract", tesseract,
        "--pixi-hwnd", str(int(original_pixi or 0)),
    ]
    if desktop_mode:
        cmd.append("--primary-only")
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("AGENT_S_TESSERACT", tesseract)

    started = time.time()
    STATE.update({
        "active": True, "status": "running", "task": task,
        "message": "Starting Agent S3 desktop control...",
        "steps": [], "result": "", "error": "", "task_id": task_id,
        "engine": "agent_s3",
        "provider": provider or "pixi-gui (Copilot GPT-4.1 / Groq Qwen fallback)",
        "pid": 0, "started_at": started, "finished_at": 0.0, "updated_at": started,
        "capture": not capture_excluded, "foreground_hwnd": original_foreground,
        "pixi_hwnd": int(original_pixi or 0), "desktop_mode": desktop_mode,
    })
    await _broadcast("started")
    await _emit_update(on_update, {
        "kind": "status",
        "text": ("Agent S3 desktop control started (primary desktop only)." if desktop_mode
                 else "Agent S3 desktop control started."),
        "state": get_state(),
    })

    result_text = ""
    error_text = ""
    stopped = False
    timed_out = False
    events: list[dict[str, Any]] = []

    async def consume(proc: asyncio.subprocess.Process) -> None:
        nonlocal result_text, error_text
        assert proc.stdout is not None
        while True:
            try:
                raw = await proc.stdout.readline()
            except (ValueError, asyncio.LimitOverrunError):
                try:
                    await proc.stdout.read(65536)
                except Exception:
                    pass
                continue
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace")
            for piece in line.splitlines():
                ev = _parse_event(piece)
                if not ev:
                    continue
                events.append(ev)
                kind = str(ev.get("kind") or "")
                body = str(ev.get("text") or "").strip()
                if kind == "step" and body:
                    STATE["steps"].append(body[:400])
                    if len(STATE["steps"]) > 80:
                        del STATE["steps"][:-80]
                    msg = f"Agent S3: {body}"
                    STATE["message"] = msg[:300]
                    await _emit_update(on_update, {"kind": "step", "text": msg, "state": get_state()})
                    await _broadcast("step")
                elif kind == "status" and body:
                    STATE["message"] = body[:300]
                    await _emit_update(on_update, {"kind": "say", "text": body, "state": get_state()})
                    await _broadcast("progress")
                elif kind == "result" and body:
                    result_text = body
                    STATE["result"] = body
                    STATE["message"] = body
                    STATE["error"] = ""
                    await _broadcast("progress")
                elif kind == "error" and body:
                    error_text = body
                    STATE["error"] = body
                    await _emit_update(on_update, {"kind": "say", "text": body, "state": get_state()})
                    await _broadcast("progress")
                STATE["updated_at"] = time.time()

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(RUNTIME_DIR),
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=1024 * 1024,
            **_windows_subprocess_kwargs(),
        )
        _PROC = proc
        STATE["pid"] = proc.pid or 0
        STATE["updated_at"] = time.time()
        try:
            await asyncio.wait_for(asyncio.gather(consume(proc), proc.wait()), timeout=limit)
        except asyncio.TimeoutError:
            timed_out = True
            error_text = f"Agent S3 timed out after {int(limit)}s."
            await _kill_proc(proc)
        stopped = STATE.get("status") == "stopped"
        code = proc.returncode if proc.returncode is not None else -1
    except Exception as exc:
        error_text = str(exc)
        code = -1
        log.warning("Agent S3 run failed", exc_info=True)
    finally:
        _PROC = None

    # Pointer borrowing: return cursor to the user's hand position.
    _set_cursor_pos(user_hand)

    # Give the user their exact PIXI desktop window back once control has ended.
    restored = False
    try:
        restored = await asyncio.to_thread(restore_pixi_window, int(original_pixi or 0))
    except Exception:
        pass

    _save_run_log(json_path, {
        "task": task, "task_id": task_id, "started_at": started,
        "finished_at": time.time(), "returncode": code,
        "capture_excluded": capture_excluded, "result": result_text, "error": error_text,
        "pixi_hwnd": int(original_pixi or 0), "focus_restored": bool(restored),
    }, events)

    ok = (not error_text and not timed_out and code == 0 and not stopped
          and bool(result_text or STATE.get("steps")))
    if stopped:
        status = "stopped"
        error_text = error_text or "Stopped by user."
    elif ok:
        status = "done"
        error_text = ""
    else:
        status = "failed"
        if not error_text:
            if code not in (0, -1):
                error_text = f"Agent S3 exited with code {code}."
            else:
                error_text = "Agent S3 did not complete the task."
    now = time.time()
    STATE.update({
        "active": False, "status": status,
        "message": result_text if ok else (error_text or "Agent S3 failed."),
        "result": result_text, "error": "" if ok else error_text[:1000],
        "finished_at": now, "updated_at": now, "capture": False,
    })
    await _broadcast(status)
    out = get_state()
    out["ok"] = ok
    return out


async def _kill_proc(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        if sys.platform == "win32" and proc.pid:
            await asyncio.to_thread(
                subprocess.run,
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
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


async def stop() -> dict[str, Any]:
    """Stop the running Agent S3 task (kill process tree)."""
    global _PROC
    proc = _PROC
    STATE["status"] = "stopped"
    STATE["message"] = "Stopping Agent S3..."
    if proc is not None:
        await _kill_proc(proc)
    STATE["active"] = False
    STATE["capture"] = False
    STATE["finished_at"] = time.time()
    STATE["updated_at"] = time.time()
    await _broadcast("stopped")
    try:
        await asyncio.to_thread(restore_pixi_window, int(STATE.get("pixi_hwnd") or 0))
    except Exception:
        pass
    return get_state()


async def stop_all() -> None:
    """Server shutdown cleanup."""
    try:
        if STATE.get("active"):
            await stop()
    except Exception:
        pass
    try:
        await asyncio.to_thread(stop_overlay)
    except Exception:
        pass
