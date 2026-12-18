"""Freefall whole-PC control runner for PIXI.

Freefall (https://freefall.site, MIT, v0.3.0) is vendored under
``pixi/freefall_runtime`` with its own Python 3.12 virtualenv.  Its CLI
``freefall run --live`` captures the real screen (mss) and injects real mouse /
keyboard input on Windows via SendInput.  This module:

* starts / stops the live Freefall subprocess and streams its progress,
* exposes the current control state to the desktop overlay and the API,
* keeps the native Windows overlay process alive (see ``overlay.py``).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from . import config, db, freefall_provider
from .overlay import Overlay  # noqa: F401  (ensures overlay module is importable)

log = logging.getLogger("pixi.freefall")

RUNTIME_DIR = config.FREEFALL_DIR
RUNS_DIR = config.DATA / "freefall_runs"
OVERLAY_SCRIPT = Path(__file__).resolve().parent / "overlay.py"
AUTH_JSON = Path.home() / ".local" / "share" / "opencode" / "auth.json"

_LINE_RE = re.compile(r"^\[\s*[\d.]+\]\s?(.*)$")
_CMD_RE = re.compile(r"^cmd\s+\d+\.\d+\s+(.*)$")
_SAY_RE = re.compile(r"^say:\s*(.*)$")
_RESULT_RE = re.compile(r"^result:\s*(.*)$")

STATE: dict[str, Any] = {
    "active": False,
    "status": "idle",          # idle | running | done | failed | stopped
    "task": "",
    "message": "",
    "steps": [],
    "result": "",
    "error": "",
    "task_id": "",
    "provider": "",
    "pid": 0,
    "started_at": 0.0,
    "finished_at": 0.0,
    "updated_at": 0.0,
    # While true, the desktop border/cursor overlay hides so screenshots are
    # captured from the real desktop with nothing covering it.
    "capture": False,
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


def runtime_exe() -> Path:
    if sys.platform == "win32":
        return RUNTIME_DIR / ".venv" / "Scripts" / "freefall.exe"
    return RUNTIME_DIR / ".venv" / "bin" / "freefall"


def openrouter_key() -> str:
    key = (os.environ.get("OPENROUTER_API_KEY") or "").strip()
    if key:
        return key
    try:
        data = json.loads(AUTH_JSON.read_text(encoding="utf-8"))
        item = data.get("openrouter") or {}
        key = str(item.get("key") or "").strip()
    except Exception:
        key = ""
    if key:
        os.environ.setdefault("OPENROUTER_API_KEY", key)
    return key


def whatsapp_number() -> str:
    """The WhatsApp contact (with country code) that receives PIXI updates."""
    return config.WHATSAPP_NUMBER


def available() -> bool:
    """True when the exact upstream Freefall runtime and its provider exist."""
    if not runtime_exe().exists():
        return False
    provider = (config.FREEFALL_PROVIDER or "").strip()
    if provider.startswith("openrouter:") and not openrouter_key():
        return False
    if provider.startswith("openai-compatible:"):
        host = (os.environ.get("FREEFALL_OPENAI_COMPATIBLE_BASE_URL") or "").strip()
        if not host or host.startswith((f"http://127.0.0.1:{config.PORT}", f"http://localhost:{config.PORT}")):
            if not freefall_provider.available():
                return False
    return True


def is_active() -> bool:
    return bool(STATE.get("active"))


def get_state() -> dict[str, Any]:
    return {**STATE, "steps": list(STATE.get("steps") or [])}


def _sync_dead_process() -> None:
    """If the tracked subprocess already exited, do not keep reporting active."""
    global _PROC
    proc = _PROC
    if proc is not None and proc.returncode is not None and STATE.get("active"):
        STATE["active"] = False
        if STATE.get("status") == "running":
            STATE["status"] = "failed"
            STATE["error"] = STATE.get("error") or "Freefall process exited unexpectedly."
        STATE["finished_at"] = STATE.get("finished_at") or time.time()
        STATE["updated_at"] = time.time()


# --------------------------------------------------------------------------- #
# overlay process
# --------------------------------------------------------------------------- #
def overlay_alive() -> bool:
    return bool(_OVERLAY is not None and _OVERLAY.poll() is None)


def ensure_overlay(force: bool = False) -> bool:
    """Start the native overlay process if it is not already running."""
    global _OVERLAY, _OVERLAY_STARTED_AT
    if not OVERLAY_SCRIPT.exists():
        return False
    if overlay_alive():
        return True
    # The overlay itself enforces a single instance via a Windows mutex, so a
    # duplicate spawned after a PIXI restart exits harmlessly.  Still avoid
    # respawning faster than once every few seconds.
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
        return True
    except Exception:
        log.warning("failed to start overlay process", exc_info=True)
        return False
    finally:
        if log_file is not subprocess.DEVNULL:
            try:
                log_file.close()  # type: ignore[union-attr]
            except Exception:
                pass


def stop_overlay() -> None:
    global _OVERLAY
    proc = _OVERLAY
    _OVERLAY = None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# Return focus to the PIXI app after whole-PC control finishes
# --------------------------------------------------------------------------- #
_PIXI_TITLE = "PIXI - Personal Interactive eXpression Interpreter"


def find_pixi_window() -> int:
    """HWND of the visible PIXI browser window, or 0 when it is not open."""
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
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value.strip()
                low = title.lower()
                if _PIXI_TITLE.lower() in low or low.startswith("pixi - "):
                    matches.append(int(hwnd))
            except Exception:
                pass
            return True

        user32.EnumWindows(_enum, 0)
        return matches[0] if matches else 0
    except Exception:
        log.debug("could not locate PIXI window", exc_info=True)
        return 0


def restore_pixi_window(hwnd: int = 0) -> bool:
    """Bring the PIXI browser window/tab back to the foreground."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        target = int(hwnd or 0)
        if not target or not user32.IsWindow(target):
            target = find_pixi_window()
        if not target:
            log.debug("PIXI window not found while restoring focus")
            return False
        # Restore minimized windows before activating.
        if user32.IsIconic(target):
            user32.ShowWindow(target, 9)  # SW_RESTORE
        else:
            user32.ShowWindow(target, 5)  # SW_SHOW
        # Tapping Alt releases Windows' foreground lock, then activate PIXI.
        user32.keybd_event(0x12, 0, 0, 0)  # VK_MENU down
        user32.keybd_event(0x12, 0, 2, 0)  # VK_MENU up
        user32.BringWindowToTop(target)
        user32.SetForegroundWindow(target)
        user32.SetFocus(target)
        return int(user32.GetForegroundWindow()) == target
    except Exception:
        log.debug("could not restore PIXI window focus", exc_info=True)
        return False


# --------------------------------------------------------------------------- #
# Freefall live control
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
        log.debug("freefall progress callback failed", exc_info=True)


async def _broadcast(event: str) -> None:
    try:
        from . import events

        await events.broadcast({"type": "freefall.state", "event": event, "state": get_state()})
    except Exception:
        log.debug("freefall broadcast failed", exc_info=True)


def _parse_line(raw: str) -> dict[str, Any] | None:
    """Turn one Freefall CLI output line into a progress event, or None."""
    line = raw.rstrip("\r\n")
    if not line.strip():
        return None
    m = _LINE_RE.match(line)
    body = m.group(1).strip() if m else line.strip()
    if not body:
        return None

    cmd = _CMD_RE.match(body)
    if cmd:
        action = cmd.group(1).strip()
        return {"kind": "cmd", "text": action[:400], "raw": body}

    say = _SAY_RE.match(body)
    if say:
        text = say.group(1).strip()
        if text.startswith('"') and text.endswith('"'):
            text = text[1:-1]
        return {"kind": "say", "text": text[:600], "raw": body}

    result = _RESULT_RE.match(body)
    if result:
        return {"kind": "result", "text": result.group(1).strip()[:1200], "raw": body}

    if body.startswith(("freefall ", "provider=", "capture:", "task:", "turn ", "input tap",
                        "note:", "step_done", "log:", "Per-action", "capture:")):
        return None
    low = body.lower()
    if low.startswith(("error", "aborted", "failed", "refused")) or "error:" in low:
        return {"kind": "error", "text": body[:600], "raw": body}
    return {"kind": "log", "text": body[:400], "raw": body}





async def run_task(task: str, *, task_id: str = "", provider: str | None = None,
                   max_turns: int | None = None, timeout: float | None = None,
                   on_update: UpdateFn | None = None) -> dict[str, Any]:
    """Run one Freefall live task.  Blocks until it finishes or is stopped.

    Combines Freefall (live screen control via SendInput/mss) with opensky
    ideas:
      * Pointer borrowing – remember where the user's hand is before acting,
        return the cursor there when done.
      * Unseen capture – hide the overlay while Freefall runs so it never
        appears in captured frames.
    """
    global _PROC
    task = (task or "").strip()
    if not task:
        return {"ok": False, "error": "No task text."}
    if not runtime_exe().exists():
        return {"ok": False, "error": f"Freefall runtime not found at {runtime_exe()}."}
    if STATE.get("active"):
        return {"ok": False, "busy": True, "error": "Freefall is already controlling the computer."}

    provider = (provider or config.FREEFALL_PROVIDER or "openai-compatible:gpt-4.1").strip()
    env = os.environ.copy()
    if provider.startswith("openrouter:"):
        key = openrouter_key()
        if not key:
            return {"ok": False, "error": "No OpenRouter API key available for Freefall."}
        env["OPENROUTER_API_KEY"] = key
    elif provider.startswith("openai-compatible:"):
        # Upstream Freefall's standard openai-compatible provider talks to
        # PIXI's loopback bridge, which attaches the Copilot/Groq credentials.
        env.setdefault("OPENAI_COMPATIBLE_API_KEY", "pixi-local")
        env.setdefault(
            "FREEFALL_OPENAI_COMPATIBLE_BASE_URL",
            f"http://127.0.0.1:{config.PORT}/v1",
        )
    # Keep upstream's persistent task list/notes isolated to PIXI so unrelated
    # old Freefall runs never leak into the planner context.
    ff_data = config.DATA / "freefall_data"
    ff_data.mkdir(parents=True, exist_ok=True)
    env.setdefault("FREEFALL_DATA_DIR", str(ff_data))
    RUNS_DIR.mkdir(parents=True, exist_ok=True)

    # Pointer borrowing: record where the user's hand is now.
    try:
        from . import overlay as _overlay_mod
        ov = _overlay_mod.Overlay.__new__(_overlay_mod.Overlay)
        user_hand = ov.note_user_hand()
    except Exception:
        user_hand = None

    ensure_overlay(force=True)

    turns = int(max_turns or config.FREEFALL_MAX_TURNS or 10)
    limit = float(timeout or config.FREEFALL_TIMEOUT or 360)
    exe = str(runtime_exe())
    cmd = [
        exe, "run", "--live", "--yes-live", "--no-confirm",
        "--quiet", "--max-turns", str(turns),
        "--runs-dir", str(RUNS_DIR),
        "--provider", provider, "--decider", "local",
        "--text", task,
    ]
    started = time.time()
    STATE.update({
        "active": True, "status": "running", "task": task, "message": "Starting Freefall live control...",
        "steps": [], "result": "", "error": "", "task_id": task_id, "provider": provider,
        "pid": 0, "started_at": started, "finished_at": 0.0, "updated_at": started,
        # Upstream captures continuously; hide the PIXI overlay so its border
        # and cursor sprites never appear in Freefall's screen frames.
        "capture": True,
    })
    await _broadcast("started")
    await _emit_update(on_update, {"kind": "status", "text": "Freefall live control started.", "state": get_state()})

    result_text = ""
    error_text = ""
    stopped = False
    timed_out = False
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(RUNTIME_DIR),
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            limit=1024 * 1024,
            **_windows_subprocess_kwargs(),
        )
        _PROC = proc
        STATE["pid"] = proc.pid or 0
        STATE["updated_at"] = time.time()

        async def consume() -> None:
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
                text = raw.decode("utf-8", errors="replace")
                for piece in text.splitlines():
                    ev = _parse_line(piece)
                    if not ev:
                        continue
                    kind = ev["kind"]
                    body = ev["text"]
                    if kind == "cmd":
                        STATE["steps"].append(body)
                        if len(STATE["steps"]) > 80:
                            del STATE["steps"][:-80]
                        msg = f"Freefall: {body}"
                        STATE["message"] = msg[:300]
                        await _emit_update(on_update, {"kind": "step", "text": msg, "state": get_state()})
                        await _broadcast("step")
                    elif kind == "say":
                        STATE["message"] = body or STATE["message"]
                        await _emit_update(on_update, {"kind": "say", "text": body, "state": get_state()})
                        await _broadcast("progress")
                    elif kind == "result":
                        result_text = body
                        STATE["result"] = body
                        STATE["message"] = body
                        # A transient provider error that upstream recovered
                        # from must not fail an otherwise successful run.
                        if body.lower().startswith("done"):
                            error_text = ""
                            STATE["error"] = ""
                    elif kind == "error":
                        error_text = body
                        STATE["error"] = body
                        await _broadcast("progress")
                    STATE["updated_at"] = time.time()

        try:
            await asyncio.wait_for(asyncio.gather(consume(), proc.wait()), timeout=limit)
        except asyncio.TimeoutError:
            timed_out = True
            error_text = f"Freefall timed out after {int(limit)}s."
            await _kill_proc(proc)
        if STATE.get("status") == "stopped" or (proc.returncode not in (0, None) and not error_text):
            stopped = STATE.get("status") == "stopped"
        code = proc.returncode if proc.returncode is not None else -1
    except Exception as exc:
        error_text = str(exc)
        code = -1
        log.warning("Freefall run failed", exc_info=True)
    finally:
        _PROC = None

    # Pointer borrowing: return cursor to the user's hand position.
    if user_hand is not None:
        try:
            import ctypes
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            # Get virtual screen origin for absolute coordinates.
            x_virt = user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
            y_virt = user32.GetSystemMetrics(77)  # SM_YVIRTUALSCREEN
            user32.SetCursorPos(x_virt + user_hand[0], y_virt + user_hand[1])
        except Exception:
            pass

    # Unseen capture: show the overlay again now that Freefall is done.
    # (Overlay process toggles visibility based on /api/control/state.)

    # Give the user their PIXI tab/window back once control has ended.
    try:
        restore_pixi_window()
    except Exception:
        pass

    low_result = result_text.lower()
    failed_result = low_result.startswith(("failed", "error", "asked", "max_turns"))
    ok = (not error_text and not timed_out and code == 0 and not failed_result and bool(result_text or STATE.get("steps")))
    if stopped:
        status = "stopped"
        error_text = error_text or "Stopped by user."
    elif ok:
        status = "done"
        error_text = ""
    else:
        status = "failed"
        if not error_text:
            if failed_result:
                error_text = result_text
            elif code not in (0, -1):
                error_text = f"Freefall exited with code {code}."
            else:
                error_text = "Freefall did not complete the task."
    now = time.time()
    STATE.update({
        "active": False, "status": status,
        "message": result_text if ok else (error_text or "Freefall failed."),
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
    """Stop the running Freefall live task (kill process tree)."""
    global _PROC
    proc = _PROC
    STATE["status"] = "stopped"
    STATE["message"] = "Stopping Freefall..."
    if proc is not None:
        await _kill_proc(proc)
    STATE["active"] = False
    STATE["capture"] = False
    STATE["finished_at"] = time.time()
    STATE["updated_at"] = time.time()
    await _broadcast("stopped")
    try:
        restore_pixi_window()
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
    stop_overlay()
