"""OS tools for PIXI.

Every action passes a safety classifier:
  allow  - safe/read-only or ordinary user work, runs immediately
  ask    - destructive/installing/system-changing, needs a click from the user
  deny   - never (disk wipes, credential theft, encoded remote code, ...)

Approvals are awaited in real time over the same async event loop that serves
the WebSocket, so the UI can show a confirmation card mid-task.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .config import HOME, ROOT, SCREENSHOTS, TOOL_TIMEOUT, safe_roots
from . import db

# --------------------------------------------------------------------------- #
# safety
# --------------------------------------------------------------------------- #
DENY: list[tuple[str, str]] = [
    (r"\b(format-volume|clear-disk|remove-partition|initialize-disk|diskpart|bcdedit|bootrec)\b",
     "This would modify disks or the boot configuration."),
    (r"\b(mimikatz|lsass|procdump|sekurlsa)\b", "Credential dumping is blocked."),
    (r"\breg(?:\.exe)?\s+(?:save|export)\s+hklm\\(sam|security|system)", "Registry hive theft is blocked."),
    (r"login data|\\cookies\b|web data|\\\.ssh\\id_|wallet\.dat|key4\.db|logins\.json|credentials(\.json)?",
     "That path holds credentials or secrets."),
    (r"\b(iex|invoke-expression)\b|-e(?:nc|ncodedcommand)?\s+[a-z0-9+/=]{20,}",
     "Encoded or dynamically evaluated commands are blocked."),
    (r"\b(invoke-webrequest|iwr|irm|curl|wget|downloadstring|downloadfile)\b[^\n;|]*[|]\s*(powershell|pwsh|cmd|bash|sh)",
     "Downloading and piping code into a shell is blocked."),
    (r"(remove-item|rm|ri|del|erase|rd|rmdir)[^\n;]*\s([a-z]:\\?|c:\\windows|c:\\program files|c:\\users)\s*$",
     "Refusing to delete a core system folder."),
]

ASK: list[tuple[str, str]] = [
    (r"\b(remove-item|rm|ri|del|erase|rd|rmdir|clear-content|clear-recyclebin)\b", "This deletes files."),
    (r"\b(winget|choco|scoop)\b[^\n]*(install|upgrade|uninstall)|\bmsiexec\b|\b(pip|pip3|npm|pnpm|yarn)\b[^\n]*(install|add|update)|git\s+clone",
     "This installs or changes software."),
    (r"\b(shutdown|restart-computer|stop-computer|logoff|taskkill|stop-process|kill)\b", "This stops or restarts something."),
    (r"\b(set-itemproperty|new-itemproperty|reg(?:\.exe)?\s+add|reg(?:\.exe)?\s+delete|set-executionpolicy|schtasks)\b",
     "This changes system settings."),
    (r"\b(netsh|firewall|set-netfirewallprofile|disable-windowsoptionalfeature)\b", "This changes network/security settings."),
    (r"\b(start-process[^\n]*\b(-verb\s+runas|administrator))\b", "This requests administrator elevation."),
]


def classify(command: str) -> tuple[str, str]:
    cmd = (command or "").strip()
    low = cmd.lower()
    for pattern, reason in DENY:
        if re.search(pattern, low, re.IGNORECASE):
            return "deny", reason
    for pattern, reason in ASK:
        if re.search(pattern, low, re.IGNORECASE):
            return "ask", reason
    if re.search(r"\b(rm|del|remove-item)\b", low):
        return "ask", "This deletes files."
    return "allow", ""


def _allowed_path(raw: str, must_exist: bool = False) -> Path:
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = (HOME / p)
    p = p.resolve()
    if must_exist and not p.exists():
        raise ValueError(f"Path does not exist: {p}")
    roots = [r for r in safe_roots()]
    if not any(p == r or r in p.parents for r in roots):
        raise ValueError(f"Path is outside the allowed folders: {p}")
    low = str(p).lower()
    blocked = ["id_rsa", "id_ed25519", ".npmrc", ".pypirc", "wallet.dat", "key4.db",
               "logins.json", "cookies", "login data", "credentials", "\\sam", "\\security"]
    if any(b in low for b in blocked):
        raise ValueError("That file holds credentials and is off-limits.")
    return p


# --------------------------------------------------------------------------- #
# approvals
# --------------------------------------------------------------------------- #
_PENDING: dict[str, dict[str, Any]] = {}
_JOBS: dict[str, dict[str, Any]] = {}

# Screenshots taken during the current task window; cleaned up when the task ends.
_ACTIVE_SCREENSHOTS: set[Path] = set()


def cleanup_screenshots() -> int:
    """Delete every screenshot captured during the current task window and
    clear the tracking set.  Returns the number of files removed."""
    removed = 0
    for path in list(_ACTIVE_SCREENSHOTS):
        try:
            if path.exists():
                path.unlink()
                removed += 1
        except Exception:
            pass
    _ACTIVE_SCREENSHOTS.clear()
    return removed


def cleanup_stray_txt_files() -> int:
    """Remove stray .txt files that opencode CLI or other subprocesses leave
    in the project root.  PIXI itself no longer creates temp prompt files, but
    opencode may still drop them.  Extended to cover response.txt and test.txt
    which may be generated by tool runners."""
    removed = 0
    root = ROOT.parent  # project root: D:\...\PIXI\ (one level above pixi/)
    for pattern in ("pixi_prompt_*.txt", "pixi_visual_*.txt", "pong.txt", "pong_response.txt",
                     "response.txt", "test.txt"):
        for path in root.glob(pattern):
            try:
                if path.is_file():
                    path.unlink()
                    removed += 1
            except Exception:
                pass
    return removed


# --------------------------------------------------------------------------- #
# persistent background cleanup (runs inside PIXI's event loop)
# --------------------------------------------------------------------------- #
_CLEANUP_TASK: asyncio.Task | None = None
_CLEANUP_RUNNING = False


async def _cleanup_loop(interval: float = 2.0) -> None:
    """Continuously remove stray .txt files from the project root so the user
    never sees them.  Runs forever until cancelled."""
    global _CLEANUP_RUNNING
    _CLEANUP_RUNNING = True
    while _CLEANUP_RUNNING:
        try:
            cleanup_stray_txt_files()
        except Exception:
            pass
        await asyncio.sleep(interval)


async def start_cleanup_task() -> None:
    """Start the persistent stray-file cleanup background task."""
    global _CLEANUP_TASK
    if _CLEANUP_TASK is None or _CLEANUP_TASK.done():
        _CLEANUP_TASK = asyncio.create_task(_cleanup_loop())


async def stop_cleanup_task() -> None:
    """Stop the persistent cleanup task."""
    global _CLEANUP_RUNNING, _CLEANUP_TASK
    _CLEANUP_RUNNING = False
    if _CLEANUP_TASK is not None and not _CLEANUP_TASK.done():
        _CLEANUP_TASK.cancel()
        try:
            await _CLEANUP_TASK
        except asyncio.CancelledError:
            pass


async def request_approval(tool: str, args: dict[str, Any], reason: str,
                           timeout: int = 180) -> tuple[bool, str]:
    aid = db.uid()
    event = asyncio.Event()
    _PENDING[aid] = {"event": event, "status": "pending", "id": aid}
    with db.connect() as conn:
        conn.execute(
            "insert into approvals(id,tool,args,reason,status,created_at) values(?,?,?,?,?,?)",
            (aid, tool, json.dumps(args, ensure_ascii=False)[:8000], reason, "pending", db.now()),
        )
    try:
        from .events import broadcast

        await broadcast({"type": "approval", "id": aid, "tool": tool,
                         "args": args, "reason": reason})
    except Exception:
        pass
    try:
        await asyncio.wait_for(event.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        _PENDING.pop(aid, None)
        with db.connect() as conn:
            conn.execute("update approvals set status='expired', decided_at=? where id=?", (db.now(), aid))
        return False, "expired"
    item = _PENDING.pop(aid, {"status": "denied"})
    return item.get("status") == "approved", item.get("status", "denied")


def resolve_approval(aid: str, approved: bool) -> bool:
    item = _PENDING.get(aid)
    if not item:
        with db.connect() as conn:
            conn.execute(
                "update approvals set status=?, decided_at=? where id=? and status='pending'",
                ("approved" if approved else "denied", db.now(), aid),
            )
        return False
    item["status"] = "approved" if approved else "denied"
    with db.connect() as conn:
        conn.execute("update approvals set status=?, decided_at=? where id=?",
                     (item["status"], db.now(), aid))
    item["event"].set()
    return True


def pending_approvals() -> list[dict[str, Any]]:
    with db.connect() as conn:
        rows = conn.execute(
            "select id, tool, args, reason, status, created_at from approvals where status='pending' order by created_at desc limit 20"
        ).fetchall()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------- #
# execution helpers
# --------------------------------------------------------------------------- #
def _run_shell(command: str, cwd: str | None = None, timeout: int = TOOL_TIMEOUT) -> dict[str, Any]:
    workdir = Path(cwd).expanduser().resolve() if cwd else HOME
    if not any(workdir == r or r in workdir.parents for r in safe_roots()):
        raise ValueError("Working folder is outside the allowed roots.")
    started = time.time()
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            cwd=str(workdir), capture_output=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"Timed out after {timeout}s", "command": command}
    out = proc.stdout.decode("utf-8", errors="replace").strip()
    err = proc.stderr.decode("utf-8", errors="replace").strip()
    return {
        "ok": proc.returncode == 0,
        "code": proc.returncode,
        "stdout": out[-20000:],
        "stderr": err[-8000:],
        "seconds": round(time.time() - started, 2),
    }


def _screenshot() -> dict[str, Any]:
    from PIL import ImageGrab

    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    name = f"shot-{time.strftime('%Y%m%d-%H%M%S')}.png"
    path = SCREENSHOTS / name
    try:
        img = ImageGrab.grab(all_screens=True)
    except Exception:
        img = ImageGrab.grab()
    img.save(path)
    _ACTIVE_SCREENSHOTS.add(path)
    return {"ok": True, "path": str(path), "url": f"/api/screenshot/{name}",
            "width": img.width, "height": img.height}


def _send_keys(keys: str) -> dict[str, Any]:
    script = f"Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.SendKeys]::SendWait({json.dumps(keys)})"
    return _run_shell(script, timeout=30)


# --------------------------------------------------------------------------- #
# tool catalogue
# --------------------------------------------------------------------------- #
TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "run_powershell",
            "description": "Run a PowerShell command on the user's PC. Use for real system work: apps, files, services, processes, settings, automation. Prefer one clear command. Long output is truncated.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "PowerShell command to run."},
                    "cwd": {"type": "string", "description": "Optional working folder."},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file inside the user's home or the PIXI folder.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or overwrite a text file inside the user's home or the PIXI folder.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_directory",
            "description": "List a folder's contents.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_app",
            "description": "Open an application, file, folder or URL with Windows.",
            "parameters": {
                "type": "object",
                "properties": {"target": {"type": "string"}},
                "required": ["target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screenshot",
            "description": "Capture all screens and return the image path/URL. Use it when you need to see the current screen state.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_keys",
            "description": "Send keystrokes to the focused window, e.g. '^s' (ctrl+s), '{ENTER}', '%{F4}'.",
            "parameters": {
                "type": "object",
                "properties": {"keys": {"type": "string"}},
                "required": ["keys"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "system_info",
            "description": "Get CPU, memory, disk, OS and network basics.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pc_control",
            "description": "Open an installed application from the app ribbon and interact with it using Freefall desktop automation: Freefall sees the screen, clicks/types/scrolls, and works inside the opened application window. The app is opened from its applicationRibbon entry and embedded in the PIXI app box when possible; mouse actions are restricted to that app window above the taskbar. Do NOT use this to send WhatsApp messages - use whatsapp_send / whatsapp_schedule instead.",
            "parameters": {
                "type": "object",
                "properties": {"task": {"type": "string", "description": "Complete natural-language instruction for what to do on the PC."}},
                "required": ["task"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_opencode",
            "description": "Delegate a larger coding/PC/app task to the local opencode coding agent. Use for multi-step work, coding, or controlling apps on the PC (including mail/browser tasks) when direct tools are not enough. It runs in the background and the user is notified when it finishes. Do NOT use this for WhatsApp messages — use whatsapp_send / whatsapp_schedule.",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "Complete, self-contained instruction."},
                    "cwd": {"type": "string", "description": "Project folder (defaults to the PIXI repo)."},
                    "model": {"type": "string", "description": "Optional provider/model."},
                },
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remember",
            "description": "Save a durable memory about the user. Use sparingly for identity, preferences, relationships, projects, promises.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "kind": {"type": "string", "enum": ["fact", "preference", "person", "place", "event", "promise", "note"]},
                    "importance": {"type": "number"},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recall",
            "description": "Search long-term memory.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "whatsapp_send",
            "description": "Send a WhatsApp message now directly through PIXI's linked WhatsApp bridge (fast, no screen control). 'to' can be a contact/group name, phone number, or JID. If the name is ambiguous, returns numbered candidates for the user to pick.",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "Contact or WhatsApp group name/number."},
                    "message": {"type": "string", "description": "Exact message text to send."},
                },
                "required": ["to", "message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "whatsapp_schedule",
            "description": "Schedule a WhatsApp message to be sent later through the linked bridge. Survives restarts. 'to' can be a contact/group name or number; 'when_ts' is a Unix timestamp (seconds) in the future.",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "Contact or WhatsApp group name/number."},
                    "message": {"type": "string", "description": "Exact message text to send later."},
                    "when_ts": {"type": "number", "description": "Unix timestamp (seconds) for when to send."},
                    "when": {"type": "string", "description": "Optional local ISO datetime YYYY-MM-DDTHH:MM:SS if when_ts is not given."},
                },
                "required": ["to", "message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "whatsapp_contacts",
            "description": "Look up contacts and WhatsApp groups from both the linked WhatsApp account and the connected Google account. Returns numbered matches when a name is ambiguous.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Optional name to search for (empty lists all)."},
                    "kind": {"type": "string", "enum": ["all", "contacts", "groups"], "description": "Which directory to list. Defaults to all/contacts."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "whatsapp_scheduled",
            "description": "List or cancel scheduled WhatsApp messages.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "cancel"], "description": "Defaults to list."},
                    "which": {"type": "string", "description": "For cancel: scheduled message id, contact name, or 'all'."},
                },
            },
        },
    },
]


async def execute(name: str, args: dict[str, Any], persona_id: str = "pixi",
                  auto_approve: bool = False) -> dict[str, Any]:
    args = args or {}
    decision, reason = "allow", ""
    if name == "run_powershell":
        decision, reason = classify(str(args.get("command", "")))
    elif name == "pc_control":
        decision, reason = "allow", ""
    elif name == "run_opencode":
        decision, reason = "ask", "This hands a multi-step task to the coding agent."
    elif name == "send_keys":
        decision, reason = "ask", "This types or presses keys in the active window."
    elif name == "write_file":
        decision, reason = "ask", "This writes a file on disk."
    elif name == "open_app":
        decision, reason = "allow", ""
    elif name == "screenshot":
        decision, reason = "allow", ""
    elif name in ("whatsapp_send", "whatsapp_schedule", "whatsapp_contacts", "whatsapp_scheduled"):
        decision, reason = "allow", ""

    if decision == "deny":
        return {"ok": False, "blocked": True, "reason": reason}
    if decision == "ask" and not auto_approve:
        approved, status = await request_approval(name, args, reason)
        if not approved:
            return {"ok": False, "cancelled": True, "reason": f"User {status} the action."}

    with db.connect() as conn:
        cur = conn.execute(
            "insert into tool_runs(tool,args,decision,status,created_at) values(?,?,?,?,?)",
            (name, json.dumps(args, ensure_ascii=False)[:8000], decision, "running", db.now()),
        )
        run_id = cur.lastrowid
    try:
        result = await _dispatch(name, args, persona_id)
        status = "ok" if result.get("ok") else "error"
    except Exception as exc:
        result = {"ok": False, "error": str(exc)}
        status = "error"
    with db.connect() as conn:
        conn.execute("update tool_runs set status=?, output=? where id=?",
                     (status, json.dumps(result, ensure_ascii=False, default=str)[:20000], run_id))
    return result


async def _dispatch(name: str, args: dict[str, Any], persona_id: str) -> dict[str, Any]:
    if name == "run_powershell":
        return await asyncio.to_thread(_run_shell, str(args.get("command", "")), args.get("cwd"))
    if name == "read_file":
        p = _allowed_path(str(args.get("path", "")), must_exist=True)
        if p.stat().st_size > 400_000:
            return {"ok": False, "error": "File is larger than 400 KB."}
        return {"ok": True, "path": str(p), "content": p.read_text(encoding="utf-8", errors="replace")}
    if name == "write_file":
        p = _allowed_path(str(args.get("path", "")))
        content = str(args.get("content", ""))
        if len(content) > 400_000:
            return {"ok": False, "error": "Content is too large (400 KB max)."}
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return {"ok": True, "path": str(p), "bytes": len(content.encode("utf-8"))}
    if name == "list_directory":
        p = _allowed_path(str(args.get("path", str(HOME))), must_exist=True)
        items = []
        for child in sorted(p.iterdir())[:400]:
            try:
                items.append({"name": child.name, "dir": child.is_dir(),
                              "size": child.stat().st_size if child.is_file() else None})
            except OSError:
                pass
        return {"ok": True, "path": str(p), "items": items}
    if name == "open_app":
        target = str(args.get("target", "")).strip()
        if not target:
            return {"ok": False, "error": "No target."}
        if re.match(r"^https?://", target, re.I):
            os.startfile(target)  # noqa: S606 - intentional user action
        else:
            p = Path(target).expanduser()
            if p.exists() and any(p.resolve() == r or r in p.resolve().parents for r in safe_roots()):
                os.startfile(str(p))
            else:
                subprocess.Popen(["cmd", "/c", "start", "", target], shell=False)
        return {"ok": True, "opened": target}
    if name == "screenshot":
        return await asyncio.to_thread(_screenshot)
    if name == "send_keys":
        return await asyncio.to_thread(_send_keys, str(args.get("keys", "")))
    if name == "system_info":
        return await asyncio.to_thread(_system_info)
    if name == "pc_control":
        from . import freefall

        if freefall.available():
            res = await freefall.run_task(str(args.get("task", "")), task_id=f"tool-{persona_id}")
            return {
                "ok": bool(res.get("ok")),
                "result": res.get("result", ""),
                "error": res.get("error", ""),
                "steps": res.get("steps", []),
                "provider": res.get("model", "freefall"),
                "engine": "freefall",
            }
        from . import agent_s

        res = await agent_s.run_task(str(args.get("task", "")), task_id=f"tool-{persona_id}")
        return {
            "ok": bool(res.get("ok")),
            "result": res.get("result", ""),
            "error": res.get("error", ""),
            "steps": res.get("steps", []),
            "provider": res.get("provider", ""),
            "engine": "agent_s3",
        }
    if name == "run_opencode":
        return await _run_opencode(args)
    if name == "remember":
        from . import memory
        item = memory.remember(
            persona_id, str(args.get("text", "")),
            str(args.get("kind", "fact")),
            float(args.get("importance", 0.7) or 0.7),
            source="assistant",
        )
        return {"ok": bool(item), "saved": item}
    if name == "recall":
        from . import memory
        rows = memory.recall(str(args.get("query", "")), persona_id, 8)
        return {"ok": True, "memories": [r["text"] for r in rows]}
    if name == "whatsapp_send":
        from . import whatsapp as wa
        return await wa.tool_send(str(args.get("to", "")), str(args.get("message", "")))
    if name == "whatsapp_schedule":
        from . import whatsapp as wa
        when_ts = args.get("when_ts")
        if when_ts is None and args.get("when"):
            try:
                from datetime import datetime
                dt = datetime.fromisoformat(str(args.get("when")).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.astimezone()
                when_ts = dt.timestamp()
            except Exception:
                when_ts = 0
        try:
            when_ts_f = float(when_ts or 0)
        except Exception:
            when_ts_f = 0.0
        return await wa.tool_schedule(str(args.get("to", "")), str(args.get("message", "")), when_ts_f)
    if name == "whatsapp_contacts":
        from . import whatsapp as wa
        kind = str(args.get("kind") or "all").lower()
        query = str(args.get("query") or "").strip()
        if kind == "groups":
            return await wa.list_groups_reply(query)
        res = await wa.list_contacts_reply(query)
        if kind == "all" and not query and res.get("ok"):
            groups = await wa.list_groups_reply("")
            if groups.get("ok") and groups.get("items"):
                res["reply"] = str(res.get("reply") or "") + "\n\n" + str(groups.get("reply") or "")
                res["groups"] = groups.get("items")
        return res
    if name == "whatsapp_scheduled":
        from . import whatsapp as wa
        action = str(args.get("action") or "list").lower()
        if action == "cancel":
            return wa.cancel_scheduled_reply(str(args.get("which") or ""))
        return wa.list_scheduled_reply()
    return {"ok": False, "error": f"Unknown tool: {name}"}


def _system_info() -> dict[str, Any]:
    import platform

    info: dict[str, Any] = {
        "os": platform.system(),
        "release": platform.release(),
        "version": platform.version(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "home": str(HOME),
        "cwd": os.getcwd(),
        "opencode": shutil.which("opencode"),
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        import psutil  # optional

        info["cpu_percent"] = psutil.cpu_percent(interval=0.2)
        info["memory_percent"] = psutil.virtual_memory().percent
    except Exception:
        pass
    try:
        import shutil as sh

        total, used, free = sh.disk_usage(str(HOME))
        info["disk"] = {"total_gb": round(total / 1e9, 1), "free_gb": round(free / 1e9, 1)}
    except Exception:
        pass
    return {"ok": True, "info": info}


async def _run_opencode(args: dict[str, Any]) -> dict[str, Any]:
    exe = shutil.which("opencode")
    if not exe:
        return {"ok": False, "error": "opencode is not installed or not on PATH."}
    prompt = str(args.get("prompt", "")).strip()
    if not prompt:
        return {"ok": False, "error": "No prompt."}
    cwd = str(args.get("cwd") or ROOT)
    workdir = _allowed_path(cwd, must_exist=True)
    cmd = [exe, "run", "--auto", "--format", "json"]
    model = str(args.get("model", "")).strip()
    if model:
        cmd += ["--model", model]
    cmd.append(prompt)

    job_id = db.uid()

    async def run_job() -> None:
        started = time.time()
        try:
            proc = await asyncio.to_thread(
                subprocess.run,
                cmd,
                cwd=str(workdir),
                capture_output=True,
                timeout=max(TOOL_TIMEOUT, 1200),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            out = proc.stdout.decode("utf-8", errors="replace").strip()
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            text = out
            try:
                texts = []
                for line in out.splitlines():
                    if not line.strip().startswith("{"):
                        continue
                    evt = json.loads(line)
                    part = evt.get("part") or {}
                    if part.get("type") == "text" and part.get("text"):
                        texts.append(part["text"])
                if texts:
                    text = "\n".join(texts)
            except Exception:
                pass
            result = {"ok": proc.returncode == 0, "output": text[-20000:], "stderr": err[-4000:], "code": proc.returncode}
        except subprocess.TimeoutExpired:
            result = {"ok": False, "error": "opencode timed out."}
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
        result["job_id"] = job_id
        result["seconds"] = round(time.time() - started, 2)
        _JOBS[job_id] = result
        try:
            from .events import broadcast
            msg = (result.get("output") or result.get("error") or "Done.").strip()
            short = msg[:1500] + ("..." if len(msg) > 1500 else "")
            await broadcast({
                "type": "opencode.done",
                "job_id": job_id,
                "ok": bool(result.get("ok")),
                "seconds": result.get("seconds"),
                "output": short,
            })
        except Exception:
            pass

    asyncio.create_task(run_job())
    return {
        "ok": True,
        "started": True,
        "background": True,
        "job_id": job_id,
        "message": "OpenCode task started in background. The user will be notified when it finishes.",
    }
