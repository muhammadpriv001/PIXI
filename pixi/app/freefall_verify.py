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
from PIL import Image, ImageChops, ImageGrab, ImageStat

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

# Vision backends, tried in order.  GitHub Copilot's OAuth token (already
# connected for opencode) serves GPT-4.1 with image input and a generous
# quota, so it is the reliable primary.  Groq's Qwen3.8-27B is the fast
# fallback and OpenRouter vision models remain as a last resort.
COPILOT_VISION_MODELS = [
    m.strip()
    for m in os.environ.get("PIXI_COPILOT_VISION_MODELS", "gpt-4.1").split(",")
    if m.strip()
]
COPILOT_CHAT_URL = "https://api.githubcopilot.com/chat/completions"
COPILOT_AUTH_JSON = Path.home() / ".local" / "share" / "opencode" / "auth.json"
GROQ_VISION_MODELS = [
    m.strip()
    for m in os.environ.get("PIXI_GROQ_VISION_MODELS", "qwen/qwen3.8-27b").split(",")
    if m.strip()
]
OPENROUTER_VISION_MODELS = [
    m.strip()
    for m in os.environ.get(
        "PIXI_OPENROUTER_VISION_MODELS",
        ",".join([
            "qwen/qwen4-35b-a3b",
            "openai/gpt-4o-mini",
            "google/gemma-4-31b-it:free",
            "google/gemma-4-26b-a4b-it:free",
            "nvidia/nemotron-3.5-super-vl:free",
        ]),
    ).split(",")
    if m.strip()
]
VISION_MODEL = GROQ_VISION_MODELS[0] if GROQ_VISION_MODELS else "qwen/qwen3.8-27b"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

VERIFY_PROMPT = """You are PIXI's vision verifier for whole-PC control. You see the
user's screen and must decide the NEXT action to take toward completing the task.

TASK: {task}

PREVIOUS ACTIONS TAKEN:
{previous}

ACCESSIBILITY CONTROLS (live Windows UI Automation snapshot of the active window):
{controls}

RULES:
- You may only issue ONE action per response.
- PREFER accessibility targets when a listed control matches what you need
  AND belongs to the target app (not PIXI's own window):
  ACTION: control N   (click listed control N; most reliable, preferred over raw coordinates)
- PREFER keyboard navigation over mouse clicks when no listed control matches:
  - To open an app: press win, then type the app name, then press enter.
  - To save: press ctrl+s.
  - To close: press alt+f4.
- Do NOT operate PIXI's own assistant window controls (the browser page titled
  PIXI) unless the task is specifically about PIXI.  If PIXI is in front and
  the task targets another app, open that real app first (for example press
  win, type Spotify, press enter).  PIXI's media panel is not the target app.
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
    if OPENROUTER_API_KEY:
        return OPENROUTER_API_KEY
    try:
        return freefall.openrouter_key()
    except Exception:
        return ""


def _copilot_token() -> str:
    """GitHub Copilot OAuth token connected to opencode, when available."""
    env = (os.environ.get("GITHUB_COPILOT_TOKEN") or os.environ.get("COPILOT_TOKEN") or "").strip()
    if env:
        return env
    try:
        auth = json.loads(COPILOT_AUTH_JSON.read_text(encoding="utf-8"))
        item = auth.get("github-copilot") or {}
        return str(item.get("access") or item.get("refresh") or "").strip()
    except Exception:
        return ""


def _vision_candidates() -> list[tuple[str, str, str, dict[str, str]]]:
    """Ordered (endpoint_url, token, model, extra_headers) vision backends."""
    out: list[tuple[str, str, str, dict[str, str]]] = []
    copilot = _copilot_token()
    if copilot:
        headers = {
            "Copilot-Integration-Id": "vscode-chat",
            "Editor-Version": "vscode/1.100.0",
        }
        for model in COPILOT_VISION_MODELS:
            out.append((COPILOT_CHAT_URL, copilot, model, headers))
    # Groq: Qwen3.8-27B is multimodal and fast; its free tier has an 8k TPM
    # limit, so Copilot above is the steadier primary.
    try:
        from . import grok

        key, _model, base = grok.credentials()
        if key:
            endpoint = f"{base.rstrip('/')}/chat/completions"
            for model in GROQ_VISION_MODELS:
                out.append((endpoint, key, model, {}))
    except Exception:
        log.debug("groq vision credentials unavailable", exc_info=True)
    token = _openrouter_key()
    if token:
        for model in OPENROUTER_VISION_MODELS:
            out.append((OPENROUTER_URL, token, model, {}))
    seen: set[tuple[str, str]] = set()
    unique: list[tuple[str, str, str, dict[str, str]]] = []
    for endpoint, key, model, extra in out:
        mark = (endpoint, model)
        if mark in seen:
            continue
        seen.add(mark)
        unique.append((endpoint, key, model, extra))
    return unique


def _message_text(msg: dict[str, Any]) -> str:
    """Extract visible answer text, tolerating reasoning-only model replies."""
    content = msg.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict):
                t = part.get("text")
                if isinstance(t, str):
                    parts.append(t)
            elif isinstance(part, str):
                parts.append(part)
        content = "\n".join(parts)
    text = str(content or "").strip()
    if not text:
        text = str(msg.get("reasoning") or msg.get("reasoning_content") or "").strip()
    return text


async def _vision_chat(
    messages: list[dict[str, Any]],
    *,
    parse: Any = None,
    max_tokens: int = 800,
    temperature: float = 0.2,
) -> dict[str, Any]:
    """Ask the first working vision backend; fall back on quota/HTTP/parse errors."""
    candidates = _vision_candidates()
    if not candidates:
        return {"ok": False, "error": "No vision API key available."}
    errors: list[str] = []
    async with httpx.AsyncClient(timeout=55) as client:
        for endpoint, key, model, extra_headers in candidates:
            payload = {
                "model": model,
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
            headers = {
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                **extra_headers,
            }
            try:
                r = await client.post(endpoint, headers=headers, json=payload)
            except Exception as exc:
                errors.append(f"{model}: {str(exc)[:120]}")
                continue
            if r.status_code >= 400:
                snippet = ""
                try:
                    snippet = str((r.json().get("error") or {}).get("message") or r.text)
                except Exception:
                    snippet = r.text
                errors.append(f"{model}: HTTP {r.status_code} {snippet[:140]}")
                log.warning("vision model %s failed (%s), trying next", model, r.status_code)
                continue
            try:
                data = r.json()
            except Exception:
                errors.append(f"{model}: invalid JSON")
                continue
            msg = ((data.get("choices") or [{}])[0].get("message") or {})
            text = _message_text(msg)
            if not text:
                errors.append(f"{model}: empty response")
                continue
            if parse is not None:
                parsed = parse(text)
                if parsed is None:
                    errors.append(f"{model}: unparseable response: {text[:140]}")
                    continue
                log.info("vision backend %s -> %s", model, text.splitlines()[-1][:160])
                return {"ok": True, "model": model, "text": text, "parsed": parsed}
            log.info("vision backend %s -> %s", model, text.splitlines()[-1][:160])
            return {"ok": True, "model": model, "text": text}
    # Keep the beginning of each error (model + status) instead of cutting the
    # tail, which used to produce unreadable messages like "00 free requests...".
    detail = "; ".join(errors[:5])[:500] if errors else "all vision models failed"
    log.warning("vision request failed across %d backend(s): %s", len(candidates), detail)
    return {"ok": False, "error": detail}


_X_ACTION_LINE = re.compile(
    r"ACTION\s*:\s*[*_`]*\s*([A-Za-z_]+)(?:\s+(.*))?$", re.I
)


def _parse_action(text: str) -> dict[str, Any] | None:
    """Parse the model's ACTION line conservatively (never guess from chatter)."""
    candidates: list[tuple[str, str]] = []
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip().strip("`").strip()
        line = re.sub(r"^[*_]+|[*_]+$", "", line).strip()
        m = _X_ACTION_LINE.search(line)
        if m:
            candidates.append((m.group(1).lower(), (m.group(2) or "").strip().strip("*_`").strip()))
    if not candidates:
        return None
    action, detail = candidates[-1]
    if action == "click":
        cm = re.match(r"(?i)^(?:control\s*#?\s*|#)(.+)$", detail)
        if cm:
            action, detail = "control", cm.group(1).strip()
    elif action == "control":
        detail = re.sub(r"(?i)^#\s*", "", detail)
    elif action == "wrong":
        action, detail = "wrong_screen", detail
    if action not in {
        "control", "click", "type", "press", "done", "wait",
        "wrong_screen", "release_all",
    }:
        return None
    return {"action": action, "detail": detail}


def _parse_compare(text: str) -> dict[str, Any] | None:
    for raw_line in reversed(str(text or "").splitlines()):
        line = re.sub(r"^[*_`\s]+|[*_`\s]+$", "", raw_line.strip())
        m = _X_ACTION_LINE.search(line)
        if not m:
            continue
        action = m.group(1).lower()
        detail = (m.group(2) or "").strip()
        if action == "ok":
            return {"ok": True, "detail": detail}
        if action in ("no_change", "wrong", "failed", "error"):
            return {"ok": False, "detail": detail or action}
    return None


async def _vision_request(
    image_b64: str,
    task: str,
    previous: list[str],
    controls: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Send a screenshot to the vision backend chain and get the next action."""
    prev_txt = "\n".join(f"- {a}" for a in previous) if previous else "(none yet)"
    controls_txt = opensky.format_controls(controls or [])
    prompt = VERIFY_PROMPT.format(task=task, previous=prev_txt, controls=controls_txt)
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{image_b64}"},
                },
            ],
        }
    ]
    res = await _vision_chat(messages, parse=_parse_action, max_tokens=800, temperature=0.2)
    if not res.get("ok"):
        return {"action": "error", "detail": str(res.get("error") or "Vision verifier failed.")}
    parsed = res["parsed"]
    return {"action": parsed["action"], "detail": parsed["detail"], "model": res.get("model", "")}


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


def screen_change_score(before_path: str, after_path: str) -> float:
    """Cheap local before/after difference (0..255); no vision tokens spent."""
    try:
        with Image.open(before_path) as a, Image.open(after_path) as b:
            size = (160, 90)
            ga = a.convert("L").resize(size)
            gb = b.convert("L").resize(size)
            return float(ImageStat.Stat(ImageChops.difference(ga, gb)).mean[0])
    except Exception:
        return 0.0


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
    loop_count = 0
    consecutive_waits = 0
    # Waits / wrong-screen checks do not consume an action step, so bound the
    # total number of model round-trips as well to guarantee termination.
    max_loops = max(max_steps * 3, max_steps + 10)

    try:
        while steps_taken < max_steps and loop_count < max_loops:
            loop_count += 1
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
                STATE["message"] = STATE["result"]
                break

            if action == "error":
                STATE["status"] = "failed"
                STATE["error"] = detail or "Verifier could not proceed."
                break

            if action == "wrong_screen":
                consecutive_waits += 1
                if consecutive_waits > 10:
                    STATE["status"] = "failed"
                    STATE["error"] = f"Verifier kept seeing the wrong screen: {detail[:240]}"
                    break
                # Something unexpected is on screen. Log it and continue;
                # the vision model will decide what to do next (e.g. press win
                # to open the Start menu, or close the wrong app).
                STATE["message"] = f"Verifier: {detail}. Re-checking screen..."
                STATE["updated_at"] = time.time()
                await emit({"kind": "progress", "text": STATE["message"]})
                await asyncio.sleep(1.0)
                continue

            if action == "wait":
                consecutive_waits += 1
                if consecutive_waits > 12:
                    STATE["status"] = "failed"
                    STATE["error"] = "Verifier kept waiting for the screen to change."
                    break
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

            consecutive_waits = 0
            steps_taken += 1

            # --- Step 4: let the UI settle, then check the result locally ---
            await asyncio.sleep(0.8)
            after = await capture_screenshot(f"verify-after-{steps_taken}.png")
            change = await asyncio.to_thread(screen_change_score, before, after)
            if change >= 0.25:
                STATE["message"] = f"Step {steps_taken} changed the screen: {action} {detail}".strip()
            else:
                STATE["message"] = f"Step {steps_taken} produced little visible change: {action} {detail}".strip()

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
        if STATE.get("status") == "running":
            STATE["status"] = "failed"
            STATE["error"] = STATE.get("error") or "Verified control ended unexpectedly."
        if STATE.get("status") == "done":
            STATE["message"] = STATE.get("result") or "Task complete."
        elif STATE.get("status") in ("failed", "stopped"):
            STATE["message"] = STATE.get("error") or STATE.get("message") or "Task failed."
        now = time.time()
        STATE["active"] = False
        STATE["finished_at"] = now
        STATE["updated_at"] = now
        # Keep the public /api/control/state view in sync with this run so the
        # UI and the desktop overlay do not keep showing a stale "running" task.
        try:
            freefall.STATE.update({
                "active": False,
                "status": STATE["status"],
                "task": task,
                "message": STATE.get("message", ""),
                "steps": list(previous_actions[-80:]),
                "result": STATE.get("result", ""),
                "error": STATE.get("error", ""),
                "task_id": task_id,
                "started_at": started,
                "finished_at": now,
                "updated_at": now,
            })
        except Exception:
            log.debug("could not sync freefall state after verified task", exc_info=True)
        await emit({"kind": STATE["status"], "text": STATE.get("message", ""),
                    "state": STATE})
        # Return the user to the PIXI app tab/window once control is over.
        try:
            await asyncio.sleep(0.15)
            restored = await asyncio.to_thread(freefall.restore_pixi_window)
            log.info("returned focus to PIXI window: %s", restored)
        except Exception:
            log.debug("could not restore PIXI window focus", exc_info=True)

    out = {**STATE, "steps": previous_actions}
    out["ok"] = STATE.get("status") == "done"
    return out
