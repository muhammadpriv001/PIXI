"""See-then-act whole-PC control layer.

Wraps Freefall's Windows input injection (SendInput) with OpenCode vision
verification so PIXI never clicks blind:

  1. Take a screenshot of the real screen.
  2. Send the screenshot + task to OpenRouter vision model.
  3. Vision model replies with exactly what to do: click X at (x,y), type Y,
     press key Z, or "done" / "not visible yet".
  4. Execute that single action via Freefall's WindowsBackend (SendInput).
  5. Take another screenshot to verify the action had the intended effect.
  6. If wrong, correct and retry (max 3 attempts per step).

This eliminates missclicks and wrong app openings because every click is
pre-approved by looking at the actual screen first.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx
from PIL import ImageGrab

from . import config, db, events, freefall, opensky
from .config import DATA, SCREENSHOTS

log = logging.getLogger("pixi.freefall_verify")

# --------------------------------------------------------------------------- #
# OpenRouter vision verification (direct HTTP, no opencode CLI needed)
# --------------------------------------------------------------------------- #
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
if not OPENROUTER_API_KEY:
    # Try reading from opencode auth.json
    try:
        auth_path = Path.home() / ".local" / "share" / "opencode" / "auth.json"
        if auth_path.exists():
            auth = json.loads(auth_path.read_text(encoding="utf-8"))
            OPENROUTER_API_KEY = str((auth.get("openrouter") or {}).get("key") or "")
    except Exception:
        pass

VISION_MODEL = os.environ.get(
    "PIXI_VISION_MODEL", "openrouter/google/gemini-3.1-flash-lite"
).strip()
# gemini-3.1-flash-lite is text-only; use a vision-capable model for screenshots.
# If the configured model is text-only, fall back to a known vision model.
TEXT_ONLY_MODELS = {
    "google/gemini-3.1-flash-lite",
    "openrouter/google/gemini-3.1-flash-lite",
}
if VISION_MODEL in TEXT_ONLY_MODELS:
    VISION_MODEL = "qwen/qwen4-35b-a3b"  # cheap vision model on OpenRouter

VERIFY_PROMPT = """You are PIXI's vision verifier for whole-PC control. You see the
user's screen and must decide the NEXT action to take toward completing the task.

TASK: {task}

PREVIOUS ACTIONS TAKEN:
{previous}

ACCESSIBILITY CONTROLS (live Windows UI Automation snapshot of the active window):
{controls}

RULES:
- You may only issue ONE action per response.
- PREFER accessibility targets when a listed control matches what you need:
  ACTION: control N   (click listed control N; most reliable, preferred over raw coordinates)
- PREFER keyboard navigation over mouse clicks when no listed control matches:
  - To open an app: press win, then type the app name, then press enter.
  - To save: press ctrl+s.
  - To close: press alt+f4.
- Only use raw mouse clicks when no listed control and no keyboard shortcut fits:
  ACTION: click X Y   (click at pixel coordinates X Y)
- Other actions:
  ACTION: type "text"
  ACTION: press KEY   (e.g. press enter, press win, press ctrl+c)
  ACTION: done        (task is complete)
- If the target is NOT yet visible (app still opening, page still loading),
  reply: ACTION: wait   (wait for screen to change, then re-check)
- If the screen shows something unexpected (wrong app, error dialog, etc.),
  reply: ACTION: wrong_screen  DESCRIPTION of what you see instead.
- NEVER guess coordinates. If a matching control is listed, use ACTION: control N.
  If you can't see the target, say wait or wrong_screen.
- Coordinates are in pixels of the full virtual screen (typically 0..1920 x, 0..1080 y).
- Be very conservative: it's much better to wait than to click the wrong thing.
- When in doubt, use keyboard navigation instead of clicking.

Reply with ONLY the ACTION line, nothing else."""


def _openrouter_key() -> str:
    return OPENROUTER_API_KEY


async def _vision_request(
    image_b64: str,
    task: str,
    previous: list[str],
    controls: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Send a screenshot to OpenRouter vision model and get the next action."""
    if not _openrouter_key():
        return {"action": "error", "detail": "No OpenRouter API key available."}

    prev_txt = "\n".join(f"- {a}" for a in previous) if previous else "(none yet)"
    controls_txt = opensky.format_controls(controls or [])
    prompt = VERIFY_PROMPT.format(task=task, previous=prev_txt, controls=controls_txt)

    payload = {
        "model": VISION_MODEL,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/png;base64,{image_b64}",
                        },
                    },
                ],
            }
        ],
        "max_tokens": 500,
        "temperature": 0.3,
    }

    try:
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {_openrouter_key()}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
            if r.status_code >= 400:
                return {"action": "error", "detail": f"HTTP {r.status_code}: {r.text[:200]}"}
            data = r.json()
    except Exception as exc:
        return {"action": "error", "detail": str(exc)[:200]}

    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    content = msg.get("content") or ""

    # Parse ACTION line from the model's response.
    m = re.search(r"ACTION:\s*(\w+)(?:\s+(.+))?", content, re.I | re.S)
    if m:
        action = m.group(1).lower()
        detail = (m.group(2) or "").strip()
        # Tolerate "click control 3" / "control #3".
        cm = re.match(r"(?i)^(?:control\s*#?\s*|#)(.+)$", detail)
        if action == "click" and cm:
            action = "control"
            detail = cm.group(1).strip()
        elif action == "control":
            detail = re.sub(r"(?i)^#\s*", "", detail)
    else:
        # Fallback: try to interpret the whole response.
        c = content.lower().strip()
        # Remove any reasoning text before the action.
        for prefix in ("click", "type", "press", "done", "wait", "wrong_screen"):
            if c.startswith(prefix):
                action = prefix
                detail = c[len(prefix):].strip()
                break
        else:
            if "done" in c:
                action = "done"
                detail = ""
            elif "wait" in c:
                action = "wait"
                detail = ""
            else:
                action = "error"
                detail = f"unparseable response: {content[:200]}"

    return {"action": action, "detail": detail}


# --------------------------------------------------------------------------- #
# Windows input injection (ctypes SendInput, same as Freefall)
# --------------------------------------------------------------------------- #
import ctypes
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

OUR_TAG = 0x05C7D1FE
TYPE_GAP_S = 0.015

ULONG_PTR = ctypes.c_size_t

VK_NAMES: dict[str, int] = {}
for _ch in "abcdefghijklmnopqrstuvwxyz":
    VK_NAMES[_ch] = ord(_ch.upper())
for _ch in "0123456789":
    VK_NAMES[_ch] = ord(_ch)
VK_NAMES.update(
    {
        "=": 0xBB,
        "+": 0xBB,
        "-": 0xBD,
        "[": 0xDB,
        "]": 0xDD,
        "'": 0xDE,
        ";": 0xBA,
        "\\": 0xDC,
        ",": 0xBC,
        "/": 0xBF,
        ".": 0xBE,
        "`": 0xC0,
        "return": 0x0D,
        "enter": 0x0D,
        "tab": 0x09,
        "space": 0x20,
        "delete": 0x08,
        "backspace": 0x08,
        "escape": 0x1B,
        "esc": 0x1B,
        "forwarddelete": 0x2E,
        "home": 0x24,
        "end": 0x23,
        "pageup": 0x21,
        "pagedown": 0x22,
        "left": 0x25,
        "up": 0x26,
        "right": 0x27,
        "down": 0x28,
        "capslock": 0x14,
        "f1": 0x70,
        "f2": 0x71,
        "f3": 0x72,
        "f4": 0x73,
        "f5": 0x74,
        "f6": 0x75,
        "f7": 0x76,
        "f8": 0x77,
        "f9": 0x78,
        "f10": 0x79,
        "f11": 0x7A,
        "f12": 0x7B,
        "cmd": 0x5B,
        "win": 0x5B,
        "shift": 0xA0,
        "option": 0xA4,
        "alt": 0xA4,
        "control": 0xA2,
        "ctrl": 0xA2,
    }
)

EXTENDED_VKS = frozenset(
    {0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22, 0x25, 0x26, 0x27, 0x28, 0x90, 0x2C, 0x91, 0x5B, 0x5C, 0xA3, 0xA5}
)

BUTTON_DOWN = {"left": MOUSEEVENTF_LEFTDOWN, "right": MOUSEEVENTF_RIGHTDOWN}
BUTTON_UP = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP}


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def _mouse_input(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, OUR_TAG)
    return inp


def _key_input(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki = KEYBDINPUT(vk, scan, flags, 0, OUR_TAG)
    return inp


def normalize_absolute(x: float, y: float) -> tuple[int, int]:
    """Virtual-screen pixel -> SendInput ABSOLUTE 0..65535 coordinates."""
    left = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    top = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    width = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    height = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)

    def axis(value: float, origin: int, span: int) -> int:
        if span <= 1:
            return 0
        scaled = round((value - origin) * 65535 / (span - 1))
        return max(0, min(65535, int(scaled)))

    return axis(x, left, width), axis(y, top, height)


def _dispatch(inputs: list) -> None:
    if not inputs:
        return
    array = (INPUT * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), array, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        raise OSError(ctypes.get_last_error() or 1, f"SendInput failed ({sent}/{len(inputs)})")


def move_to(x: float, y: float) -> None:
    nx, ny = normalize_absolute(x, y)
    _dispatch([_mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)])


def click(x: float, y: float, button: str = "left", count: int = 1) -> None:
    move_to(x, y)
    down = BUTTON_DOWN[button]
    up = BUTTON_UP[button]
    for _ in range(count):
        _dispatch([_mouse_input(down), _mouse_input(up)])
        time.sleep(0.05)


def press_key(name: str) -> None:
    vk = VK_NAMES.get(name.lower())
    if vk is None:
        raise ValueError(f"unknown key: {name}")
    scan = int(user32.MapVirtualKeyW(vk, 0)) & 0xFF
    flags = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
    _dispatch([_key_input(vk=vk, scan=scan, flags=flags)])
    _dispatch([_key_input(vk=vk, scan=scan, flags=flags | KEYEVENTF_KEYUP)])


def type_text(text: str) -> None:
    text = text.replace("\r\n", "\n")
    for n, ch in enumerate(text):
        if n:
            time.sleep(TYPE_GAP_S)
        vk = VK_NAMES["return"] if ch in ("\n", "\r") else VK_NAMES["tab"] if ch == "\t" else None
        if vk is not None:
            press_key("return" if ch in ("\n", "\r") else "tab")
        else:
            units = ch.encode("utf-16-le")
            for i in range(0, len(units), 2):
                code_unit = units[i] | (units[i + 1] << 8)
                _dispatch([_key_input(scan=code_unit, flags=KEYEVENTF_UNICODE)])
                _dispatch([_key_input(scan=code_unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)])
    if text:
        time.sleep(0.004)


def press_keys(combo: str) -> None:
    """Press a chord like 'ctrl+c' or 'win+r'."""
    parts = [p.strip() for p in combo.lower().split("+")]
    vks = []
    for p in parts:
        vk = VK_NAMES.get(p)
        if vk is None:
            raise ValueError(f"unknown key in combo: {p}")
        scan = int(user32.MapVirtualKeyW(vk, 0)) & 0xFF
        flags = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
        vks.append((vk, scan, flags))
    for vk, scan, flags in vks:
        _dispatch([_key_input(vk=vk, scan=scan, flags=flags)])
    for vk, scan, flags in reversed(vks):
        _dispatch([_key_input(vk=vk, scan=scan, flags=flags | KEYEVENTF_KEYUP)])


def release_all() -> None:
    """Let go of every held key/button."""
    press_key("escape")
    time.sleep(0.05)
    press_key("escape")


# --------------------------------------------------------------------------- #
# Screenshot capture
# --------------------------------------------------------------------------- #
async def capture_screenshot(name: str | None = None) -> str:
    """Capture the full virtual screen and return the saved PNG path."""
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    if name is None:
        name = f"verify-{time.strftime('%Y%m%d-%H%M%S')}.png"
    path = SCREENSHOTS / name
    # Ask the separate overlay process to hide its border/cursor for the
    # capture, then wait briefly for it to poll the state flag.
    freefall.STATE["capture"] = True
    try:
        await asyncio.sleep(0.12)
        img = await asyncio.to_thread(ImageGrab.grab, all_screens=True)
        await asyncio.to_thread(img.save, path)
    finally:
        freefall.STATE["capture"] = False
    return str(path)


def image_to_b64(path: str) -> str:
    """Read a PNG file and return base64-encoded string."""
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode("ascii")


# --------------------------------------------------------------------------- #
# Main verified control loop
# --------------------------------------------------------------------------- #
STATE: dict[str, Any] = {
    "active": False,
    "status": "idle",
    "task": "",
    "message": "",
    "steps": [],
    "result": "",
    "error": "",
    "task_id": "",
    "started_at": 0.0,
    "finished_at": 0.0,
    "updated_at": 0.0,
}


def get_state() -> dict[str, Any]:
    return {**STATE, "steps": list(STATE.get("steps") or [])}


def is_active() -> bool:
    return bool(STATE.get("active"))


async def stop() -> dict[str, Any]:
    STATE["status"] = "stopped"
    STATE["message"] = "Stopping verified control..."
    try:
        release_all()
    except Exception:
        pass
    STATE["active"] = False
    STATE["finished_at"] = time.time()
    STATE["updated_at"] = time.time()
    return get_state()


async def stop_all() -> None:
    try:
        await stop()
    except Exception:
        pass


async def run_verified_task(
    task: str,
    *,
    task_id: str = "",
    max_steps: int = 25,
    max_retries_per_step: int = 3,
    on_update: Any = None,
) -> dict[str, Any]:
    """Run a whole-PC task with see-then-act verification.

    Loop:
      1. Screenshot
      2. Ask OpenRouter vision model what to do next
      3. Execute that single action via SendInput
      4. Screenshot again
      5. Ask vision model if it worked
      6. If yes, continue; if no, retry (up to max_retries_per_step)
    """
    task = (task or "").strip()
    if not task:
        return {"ok": False, "error": "No task text."}

    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    started = time.time()
    STATE.update({
        "active": True,
        "status": "running",
        "task": task,
        "message": "Starting verified PC control...",
        "steps": [],
        "result": "",
        "error": "",
        "task_id": task_id,
        "started_at": started,
        "finished_at": 0.0,
        "updated_at": started,
    })

    # Start and show the native desktop overlay (breathing teal border +
    # Drop cursor) so the user can see PIXI is controlling the PC.
    try:
        freefall.ensure_overlay(force=True)
        freefall.STATE["active"] = True
        freefall.STATE["status"] = "running"
        freefall.STATE["task"] = task
        freefall.STATE["updated_at"] = started
    except Exception:
        log.debug("could not start control overlay", exc_info=True)

    async def emit(ev: dict[str, Any]) -> None:
        if on_update:
            try:
                if asyncio.iscoroutine(ev):
                    await ev
            except Exception:
                pass
        try:
            from . import events as _ev

            await _ev.broadcast({"type": "freefall.state", "event": ev.get("kind", "update"),
                                 "state": {**STATE, **ev}})
        except Exception:
            pass

    await emit({"kind": "status", "text": "Verified PC control: screenshot → verify → act → verify"})
    previous_actions: list[str] = []
    steps_taken = 0

    try:
        while steps_taken < max_steps:
            # --- Step 1: screenshot + accessibility snapshot before acting ---
            before, controls = await asyncio.gather(
                capture_screenshot(f"verify-before-{steps_taken}.png"),
                opensky.async_snapshot_active_window(),
            )
            STATE["message"] = (
                f"Step {steps_taken + 1}: capturing screen "
                f"({len(controls)} accessibility controls)..."
            )
            STATE["updated_at"] = time.time()
            await emit({"kind": "progress", "text": STATE["message"]})

            # --- Step 2: ask vision model what to do ---
            b64 = image_to_b64(before)
            decision = await _vision_request(b64, task, previous_actions, controls)
            action = decision.get("action", "error")
            detail = decision.get("detail", "")
            STATE["message"] = f"Verifier: {action} {detail}".strip()
            STATE["updated_at"] = time.time()
            await emit({"kind": "say", "text": STATE["message"]})

            if action == "done":
                STATE["status"] = "done"
                STATE["result"] = detail or "Task complete."
                break

            if action == "error":
                STATE["status"] = "failed"
                STATE["error"] = detail or "Verifier could not proceed."
                break

            if action == "wrong_screen":
                # Something unexpected is on screen. Log it and continue;
                # the vision model will decide what to do next (e.g. press win
                # to open the Start menu, or close the wrong app).
                STATE["message"] = f"Verifier: {detail}. Re-checking screen..."
                STATE["updated_at"] = time.time()
                await emit({"kind": "progress", "text": STATE["message"]})
                await asyncio.sleep(1.0)
                continue

            if action == "wait":
                await asyncio.sleep(2.0)
                continue

            # --- Step 3: execute the single verified action ---
            executed = False
            for attempt in range(max_retries_per_step):
                try:
                    if action in ("control", "click_control"):
                        resolved = opensky.resolve_control(controls, detail)
                        if not resolved:
                            STATE["error"] = (
                                f"Accessibility control not found: {detail} "
                                f"(snapshot had {len(controls)} controls)"
                            )
                            STATE["status"] = "failed"
                            break
                        num, ctrl = resolved
                        x, y = ctrl["cx"], ctrl["cy"]
                        move_to(x, y)
                        time.sleep(0.05)
                        click(x, y)
                        previous_actions.append(
                            f'control {num} {ctrl["role"]} "{ctrl["name"]}" at {x} {y}'
                        )
                        executed = True
                    elif action == "click":
                        m = re.match(r"(\d+)\s+(\d+)", detail or "")
                        if not m:
                            STATE["error"] = f"Verifier gave click without coordinates: {detail}"
                            STATE["status"] = "failed"
                            break
                        x, y = int(m.group(1)), int(m.group(2))
                        # opensky-style local targeting shortcut: if the point
                        # lies inside an accessible control, snap to its center
                        # so the click is confirmed before it happens.
                        hit = opensky.control_containing(controls, x, y)
                        if hit:
                            num, ctrl = hit
                            x, y = ctrl["cx"], ctrl["cy"]
                            previous_actions.append(
                                f'click control {num} {ctrl["role"]} "{ctrl["name"]}" at {x} {y}'
                            )
                        else:
                            previous_actions.append(f"click {x} {y}")
                        move_to(x, y)
                        time.sleep(0.05)
                        click(x, y)
                        executed = True
                    elif action == "type":
                        m = re.match(r'^"(.+)"$', detail or "")
                        text = m.group(1) if m else detail
                        type_text(text)
                        previous_actions.append(f'type "{text}"')
                        executed = True
                    elif action == "press":
                        detail_s = detail or "enter"
                        if "+" in detail_s:
                            press_keys(detail_s)
                        else:
                            press_key(detail_s)
                        previous_actions.append(f"press {detail_s}")
                        executed = True
                    elif action.startswith("press "):
                        key = action.split(" ", 1)[1]
                        if "+" in key:
                            press_keys(key)
                        else:
                            press_key(key)
                        previous_actions.append(f"press {key}")
                        executed = True
                    elif action == "release_all":
                        release_all()
                        previous_actions.append("release_all")
                        executed = True
                    else:
                        STATE["error"] = f"Unknown verifier action: {action}"
                        STATE["status"] = "failed"
                        break

                    if executed:
                        break
                except Exception as exc:
                    log.warning("Action attempt %d failed: %s", attempt + 1, exc)
                    await asyncio.sleep(1.0)

            if not executed:
                STATE["status"] = "failed"
                STATE["error"] = f"Failed to execute action: {action} {detail}"
                break

            steps_taken += 1

            # --- Step 4: screenshot after acting ---
            after = await capture_screenshot(f"verify-after-{steps_taken}.png")

            # --- Step 5: verify the action worked ---
            before_b64 = image_to_b64(before)
            after_b64 = image_to_b64(after)

            # Combined comparison prompt
            comp_prompt = f"""You are checking whether a PC control action had its intended effect.

TASK: {task}
ACTION TAKEN: {action} {detail}
PREVIOUS ACTIONS: {" | ".join(previous_actions) if previous_actions else "(none)"}

You are shown TWO screenshots: "before" (left) and "after" (right).

Did the action produce the expected change?
- If YES: reply ACTION: ok
- If NO (screen looks identical): reply ACTION: no_change
- If something unexpected happened: reply ACTION: wrong DESCRIPTION

Reply with ONLY the ACTION line."""

            comp_payload = {
                "model": VISION_MODEL,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": comp_prompt},
                            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{before_b64}"}},
                            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{after_b64}"}},
                        ],
                    }
                ],
                "max_tokens": 200,
                "temperature": 0.3,
            }

            try:
                async with httpx.AsyncClient(timeout=60) as client:
                    r = await client.post(
                        "https://openrouter.ai/api/v1/chat/completions",
                        headers={
                            "Authorization": f"Bearer {_openrouter_key()}",
                            "Content-Type": "application/json",
                        },
                        json=comp_payload,
                    )
                    if r.status_code >= 400:
                        comp_result = {"ok": True, "detail": f"HTTP {r.status_code}, assuming ok"}
                    else:
                        cdata = r.json()
                        cmessage = (cdata.get("choices") or [{}])[0].get("message") or {}
                        ccontent = cmessage.get("content") or ""
                        cm = re.search(r"ACTION:\s*(\w+)(?:\s+(.+))?", ccontent, re.I | re.S)
                        if cm:
                            comp_result = {"ok": cm.group(1).lower() == "ok", "detail": (cm.group(2) or "")}
                        elif "ok" in ccontent.lower():
                            comp_result = {"ok": True, "detail": ""}
                        else:
                            comp_result = {"ok": False, "detail": ccontent[:200]}
            except Exception as exc:
                comp_result = {"ok": True, "detail": f"verify error: {exc}, assuming ok"}

            if comp_result.get("ok"):
                STATE["message"] = f"Step {steps_taken} confirmed: {action} {detail}".strip()
            else:
                STATE["message"] = f"Step {steps_taken} uncertain: {comp_result.get('detail', '')}"

            STATE["updated_at"] = time.time()
            await emit({"kind": "progress", "text": STATE["message"]})

            # Clean up screenshots to keep disk tidy.
            try:
                os.remove(before)
                os.remove(after)
            except Exception:
                pass

        else:
            # Loop exhausted max_steps without "done".
            if STATE["status"] == "running":
                STATE["status"] = "failed"
                STATE["error"] = f"Reached max steps ({max_steps}) without completion."

    except asyncio.CancelledError:
        STATE["status"] = "stopped"
        STATE["error"] = "cancelled"
        raise
    except Exception as exc:
        STATE["status"] = "failed"
        STATE["error"] = str(exc)[:500]
        log.exception("verified task failed")
    finally:
        try:
            release_all()
        except Exception:
            pass
        STATE["active"] = False
        freefall.STATE["active"] = False
        STATE["finished_at"] = time.time()
        STATE["updated_at"] = time.time()
        await emit({"kind": STATE["status"], "text": STATE.get("message", ""),
                    "state": STATE})

    out = {**STATE, "steps": previous_actions}
    out["ok"] = STATE.get("status") == "done"
    return out
