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
from . import db, policy, verification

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


def classify(command: str, cwd: str | None = None) -> tuple[str, str]:
    """Classify a shell command using the central PIXI policy."""
    d = policy.classify_command(command, home=HOME, cwd=cwd, allowed_roots=safe_roots())
    return d.level, d.reason


def classify_action(name: str, args: dict[str, Any] | None = None) -> tuple[str, str, str]:
    """Return ``(decision, reason, risk)`` for one tool invocation.

    The decision preserves the existing allow/ask/deny contract.  The risk
    category is an explicit, independent classification used for stronger
    confirmation and audit logging.
    """
    a = args or {}
    tool = str(name or "")
    decision, reason = "allow", ""
    if tool == "run_powershell":
        decision, reason = classify(str(a.get("command", "")), a.get("cwd"))
    elif tool == "read_file":
        d = policy.check_read(str(a.get("path", "")), HOME, safe_roots())
        decision, reason = d.level, d.reason
    elif tool == "list_directory":
        d = policy.check_read(str(a.get("path", str(HOME))), HOME, safe_roots())
        decision, reason = d.level, d.reason
    elif tool == "write_file":
        d = policy.check_write(str(a.get("path", "")), HOME, safe_roots())
        if d.level == policy.DENY:
            decision, reason = policy.DENY, d.reason
        else:
            decision, reason = "ask", "This writes a file on disk."
    elif tool == "pc_control":
        d = policy.classify_automation_task(str(a.get("task", "")))
        decision, reason = d.level, d.reason
    elif tool == "run_opencode":
        decision, reason = "ask", "This hands a multi-step task to the coding agent."
    elif tool == "send_keys":
        decision, reason = "ask", "This types or presses keys in the active window."
    elif tool == "open_app":
        d = policy.check_open(str(a.get("target", "")), HOME, safe_roots())
        decision, reason = d.level, d.reason
    elif tool == "screenshot":
        decision, reason = "allow", ""
    elif tool in ("secondbrain_status", "secondbrain_search", "secondbrain_read",
                  "secondbrain_list", "ink_clear"):
        decision, reason = "allow", ""
    elif tool == "secondbrain_write":
        decision, reason = "ask", "This writes a note into the second-brain vault."
    elif tool == "jobs_create":
        decision, reason = "ask", "This schedules a persistent background job."
    elif tool in ("jobs_list", "jobs_cancel", "jobs_run"):
        decision, reason = "allow", ""
    elif tool == "ink_draw":
        decision, reason = "allow", ""
    elif tool == "mcp_call":
        decision, reason = "ask", "This calls a tool on an external MCP server."
    elif tool in ("mcp_list_tools", "mcp_servers", "skill_list", "skill_read"):
        decision, reason = "allow", ""
    elif tool in ("whatsapp_send", "whatsapp_schedule"):
        decision, reason = "ask", "This sends an external WhatsApp message."
    elif tool in ("whatsapp_contacts", "whatsapp_scheduled"):
        if tool == "whatsapp_scheduled" and str(a.get("action") or "").lower() == "cancel":
            decision, reason = "ask", "This cancels a scheduled external message."
        else:
            decision, reason = "allow", ""
    elif tool == "remember":
        decision, reason = "allow", ""
    elif tool == "recall":
        decision, reason = "allow", ""
    elif tool in ("vision_status", "vision_context", "vision_capture", "vision_record",
                  "vision_identify", "media_library"):
        decision, reason = "allow", ""
    elif tool == "vision_teach":
        if str(a.get("kind") or "object").lower() == "person" and not bool(a.get("authorized")):
            decision, reason = "deny", "Teaching a facial profile needs explicit user authorization."
        elif str(a.get("kind") or "object").lower() == "person":
            decision, reason = "ask", "This enrolls a person's facial profile."
        else:
            decision, reason = "ask", "This teaches and persists a visual concept."
    elif tool == "vision_remember":
        if str(a.get("kind") or "object").lower() == "person" and not bool(a.get("authorized")):
            decision, reason = "deny", "Remembering a person's facial identity needs explicit user authorization."
        else:
            decision, reason = "allow", ""
    elif tool == "media_manage":
        decision, reason = ("ask", "This deletes a saved media item.") if str(
            a.get("action") or "").lower() == "delete" else ("allow", "")
    risk = policy.tool_risk(tool, a)
    if decision == policy.DENY:
        # A denied action is never softened by a lower risk category.
        if risk == policy.RISK_READ_ONLY:
            risk = policy.RISK_SECURITY_SENSITIVE
    return decision, reason, risk


def _allowed_path(raw: str, must_exist: bool = False, write: bool = False) -> Path:
    if write:
        d = policy.check_write(raw, HOME, safe_roots())
    else:
        d = policy.check_read(raw, HOME, safe_roots())
    if d.level == policy.DENY:
        raise ValueError(d.reason)
    p = policy.normalize_path(raw, HOME)
    if must_exist and not p.exists():
        raise ValueError(f"Path does not exist: {p}")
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
                           timeout: int = 180, risk: str = "") -> tuple[bool, str]:
    """Ask the user to approve one exact, fingerprinted action.

    The approval is bound to the tool name and exact arguments via a
    fingerprint and expires automatically.  High-risk actions additionally
    require a PIN or a per-approval typed phrase (never just a replayed voice
    recording) when ``resolve_approval`` is called.
    """
    aid = db.uid()
    risk = str(risk or policy.tool_risk(tool, args or {}))
    fingerprint = verification.action_fingerprint(tool, args or {})
    safe_args = verification.redact_data(args or {})
    expires_ts = time.time() + max(0.0, float(timeout))
    event = asyncio.Event()
    _PENDING[aid] = {
        "event": event, "status": "pending", "id": aid, "tool": tool,
        "args": safe_args, "fingerprint": fingerprint, "risk": risk,
        "expires_at": expires_ts,
    }
    with db.connect() as conn:
        conn.execute(
            "insert into approvals(id,tool,args,reason,risk,fingerprint,status,created_at,expires_at) "
            "values(?,?,?,?,?,?,?,?,?)",
            (aid, tool, json.dumps(safe_args, ensure_ascii=False)[:8000], reason, risk,
             fingerprint, "pending", db.now(), int(expires_ts)),
        )
    requires_confirmation = policy.is_high_risk(risk)
    hint = verification.confirmation_hint(aid, risk) if requires_confirmation else ""
    try:
        from .events import broadcast

        await broadcast({"type": "approval", "id": aid, "tool": tool,
                         "args": safe_args, "reason": reason, "risk": risk,
                         "requires_confirmation": requires_confirmation,
                         "confirmation_hint": hint})
    except Exception:
        pass
    try:
        await asyncio.wait_for(event.wait(), timeout=max(0.001, timeout))
    except asyncio.TimeoutError:
        _PENDING.pop(aid, None)
        with db.connect() as conn:
            conn.execute(
                "update approvals set status='expired', decided_at=? where id=? and status='pending'",
                (db.now(), aid),
            )
        return False, "expired"
    item = _PENDING.pop(aid, {"status": "denied"})
    return item.get("status") == "approved", item.get("status", "denied")


def resolve_approval(aid: str, approved: bool, confirmation: str = "") -> bool:
    """Resolve one pending approval, enforcing expiry, binding and confirmation."""
    item = _PENDING.get(aid)
    now_ts = time.time()
    if not item:
        # Already decided or expired/unknown.
        with db.connect() as conn:
            row = conn.execute(
                "select status, expires_at, risk from approvals where id=?", (aid,)
            ).fetchone()
            if row and row["status"] == "pending" and row["expires_at"] and float(row["expires_at"]) <= now_ts:
                conn.execute(
                    "update approvals set status='expired', decided_at=? where id=?",
                    (db.now(), aid),
                )
        return False
    if item.get("expires_at") and float(item["expires_at"]) <= now_ts:
        item["status"] = "expired"
        _PENDING.pop(aid, None)
        with db.connect() as conn:
            conn.execute(
                "update approvals set status='expired', decided_at=? where id=? and status='pending'",
                (db.now(), aid),
            )
        item["event"].set()
        return False
    risk = str(item.get("risk") or "")
    confirmed_by = ""
    if approved:
        ok_conf, confirmed_by = verification.verify_confirmation(aid, risk, confirmation)
        if not ok_conf:
            # Keep the approval pending so the user can supply the right
            # confirmation; the action has not been authorized.
            return False
    status = "approved" if approved else "denied"
    if approved and not confirmed_by:
        confirmed_by = "user"
    item["status"] = status
    item["confirmed_by"] = confirmed_by
    with db.connect() as conn:
        conn.execute(
            "update approvals set status=?, decided_at=?, confirmed_at=?, confirmed_by=? where id=?",
            (status, db.now(), db.now() if approved else None,
             confirmed_by if approved else "user", aid),
        )
    item["event"].set()
    return True


def pending_approvals() -> list[dict[str, Any]]:
    with db.connect() as conn:
        rows = conn.execute(
            "select id, tool, args, reason, risk, status, created_at, expires_at "
            "from approvals where status='pending' order by created_at desc limit 20"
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

    from . import automation

    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    name = f"shot-{time.strftime('%Y%m%d-%H%M%S')}.png"
    path = SCREENSHOTS / name
    if automation.is_desktop_mode():
        l, t, r, b = automation.primary_desktop_bounds()
        bbox = (l, t, r, b)
        try:
            img = ImageGrab.grab(bbox=bbox, all_screens=True)
        except Exception:
            try:
                img = ImageGrab.grab(bbox=bbox)
            except Exception:
                img = ImageGrab.grab()
    else:
        try:
            img = ImageGrab.grab(all_screens=True)
        except Exception:
            img = ImageGrab.grab()
    img.save(path)
    _ACTIVE_SCREENSHOTS.add(path)
    return {"ok": True, "path": str(path), "url": f"/api/screenshot/{name}",
            "width": img.width, "height": img.height,
            "primary_only": bool(automation.is_desktop_mode())}


def _send_keys(keys: str) -> dict[str, Any]:
    script = f"Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.SendKeys]::SendWait({json.dumps(keys)})"
    return _run_shell(script, timeout=30)


def _close_app_sync(target: str) -> dict[str, Any]:
    """Close a named Windows application cleanly (or the active app on Monitor 2
    when target is blank), never touching PIXI's own Electron window or shells."""
    from . import automation

    clean = (target or "").strip()
    sec_l, sec_t, sec_r, sec_b = automation.secondary_desktop_bounds()
    has_sec = automation.has_secondary_display()
    ps = r"""
param([string]$Target, [int]$SL, [int]$ST, [int]$SR, [int]$SB, [int]$HasSec)
Add-Type @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class PixiCloseHelper {
  public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc cb, IntPtr lParam);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder sb, int max);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT r);
  [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr hWnd, uint msg, IntPtr w, IntPtr l);
  public static List<IntPtr> VisibleWindows() {
    var list = new List<IntPtr>();
    EnumWindows(delegate(IntPtr h, IntPtr l) {
      if (IsWindowVisible(h)) list.Add(h);
      return true;
    }, IntPtr.Zero);
    return list;
  }
  public static string Title(IntPtr h) {
    var sb = new StringBuilder(512);
    GetWindowText(h, sb, sb.Capacity);
    return sb.ToString();
  }
  public static uint Pid(IntPtr h) { uint p = 0; GetWindowThreadProcessId(h, out p); return p; }
  public static int[] Rect(IntPtr h) { RECT r; GetWindowRect(h, out r); return new int[] { r.Left, r.Top, r.Right, r.Bottom }; }
}
"@
$skip = @('explorer','powershell','pwsh','conhost','textinputhost','applicationframehost','shellexperiencehost','searchhost','startmenuexperiencehost')
$q = $Target.ToLowerInvariant().Trim()
$closed = New-Object System.Collections.ArrayList
foreach ($h in [PixiCloseHelper]::VisibleWindows()) {
  $title = [PixiCloseHelper]::Title($h)
  if (-not $title -or $title -like '*PIXI - Personal Interactive*') { continue }
  $wpid = [int][PixiCloseHelper]::Pid($h)
  $pname = ''
  try { $pname = (Get-Process -Id $wpid -ErrorAction SilentlyContinue).ProcessName.ToLowerInvariant() } catch {}
  if (-not $pname -or $skip -contains $pname) { continue }
  if ($pname -eq 'electron' -and $title -like '*PIXI*') { continue }
  $r = [PixiCloseHelper]::Rect($h)
  $cx = [int](($r[0] + $r[2]) / 2); $cy = [int](($r[1] + $r[3]) / 2)
  $onSec = ($HasSec -eq 1) -and ($cx -ge $SL) -and ($cx -lt $SR) -and ($cy -ge $ST) -and ($cy -lt $SB)
  $matched = $false
  if ($q) {
    if ($title.ToLowerInvariant().Contains($q) -or $pname.Contains($q)) { $matched = $true }
  } elseif ($onSec) {
    $matched = $true
  }
  if ($matched) {
    [void][PixiCloseHelper]::PostMessage($h, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero)
    [void]$closed.Add("$pname ($title)")
    if (-not $q) { break }
  }
}
@{ ok = ($closed.Count -gt 0); closed = @($closed); target = $Target } | ConvertTo-Json -Compress
"""
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-Command", f"& {{ {ps} }} -Target {json.dumps(clean)} -SL {sec_l} -ST {sec_t} -SR {sec_r} -SB {sec_b} -HasSec {1 if has_sec else 0}"],
            capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0,
        )
        raw = (proc.stdout or "").strip()
        data = json.loads(raw.splitlines()[-1]) if raw else {}
        if data.get("ok"):
            closed_list = data.get("closed") or []
            if isinstance(closed_list, str):
                closed_list = [closed_list]
            return {
                "ok": True,
                "target": clean or "Monitor 2 active app",
                "closed": ", ".join(str(x) for x in closed_list[:5]),
                "message": f"Closed {', '.join(str(x) for x in closed_list[:5])}.",
            }
        return {
            "ok": False,
            "target": clean,
            "error": f"No matching open window found for '{clean}'." if clean else "No open application window found on Monitor 2.",
        }
    except Exception as exc:
        return {"ok": False, "target": clean, "error": str(exc)[:240]}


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
            "description": "Capture the screen and return the image path/URL. Use it when you need to see the current screen state. In Desktop (Whole Screen) mode only the primary desktop area is captured.",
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
            "description": "Control the PC and installed Windows applications on Monitor 2 (the local virtual second monitor) using NVIDIA NOCA desktop automation: NOCA sees Monitor 2, clicks/types/scrolls, uses UI Automation/browser/terminal tools, and opens apps full-window maximized on Monitor 2 while PIXI stays untouched on Monitor 1. Do NOT use this to send WhatsApp messages (use whatsapp_send / whatsapp_schedule), and do NOT use this to open or close PIXI's own embedded desktop preview box (use desktop_view instead).",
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
            "name": "desktop_view",
            "description": "Control PIXI's own Electron app window, its 3 UI modes (Main / 'new', Character Workspace / 'classic', AR mode / 'ar'), and its unified embedded Second Desktop / application preview box. Use this whenever the user asks to switch PIXI modes, open or close the embedded desktop/app view in PIXI, or minimize/maximize PIXI's Electron window (never use pc_control for PIXI's own UI).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["open", "close", "minimize_pixi", "maximize_pixi", "switch_mode"],
                        "description": "UI action to perform on PIXI's modes, embedded desktop view, or Electron window.",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["new", "classic", "ar"],
                        "description": "Target PIXI UI mode when action='switch_mode': 'new' (Main mode), 'classic' (Character Workspace), or 'ar' (AR mode).",
                    },
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "close_app",
            "description": "Close an opened Windows application cleanly (by application name/title, or the active app on Monitor 2 if omitted). Never closes PIXI's own Electron window or system shells.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "Name or window title of the application to close (e.g. 'Chrome', 'Notepad', 'Spotify'), or empty to close the active app on Monitor 2.",
                    }
                },
                "required": [],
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
                    "profile": {"type": "string", "description": "Optional model profile name (coding, background, fast, local, ...)."},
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
    {
        "type": "function",
        "function": {
            "name": "whatsapp_transcribe",
            "description": "Transcribe a WhatsApp voice message audio file using Groq Whisper API.",
            "parameters": {
                "type": "object",
                "properties": {
                    "audio_path": {"type": "string", "description": "Path to the audio file relative to the PIXI data directory."},
                },
                "required": ["audio_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "secondbrain_search",
            "description": "Search the user's second-brain notes vault (markdown notes, research, projects).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "secondbrain_read",
            "description": "Read one note from the second-brain vault by its relative path.",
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
            "name": "secondbrain_list",
            "description": "List notes in the second-brain vault (optionally inside a subfolder).",
            "parameters": {
                "type": "object",
                "properties": {"sub": {"type": "string"}, "limit": {"type": "integer"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "secondbrain_write",
            "description": "Create or update a note in the second-brain vault. The _raw evidence folder is read-only.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path, e.g. _context/decisions.md"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "jobs_create",
            "description": "Create a persistent background or scheduled job. Survives restarts; results are saved under data/jobs.",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "What PIXI should do when the job runs."},
                    "name": {"type": "string"},
                    "when_ts": {"type": "number", "description": "Unix timestamp for a one-off job."},
                    "every_seconds": {"type": "integer", "description": "Repeat interval in seconds."},
                    "daily_at": {"type": "string", "description": "Daily local time HH:MM."},
                    "run_now": {"type": "boolean"},
                },
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "jobs_list",
            "description": "List scheduled and background jobs with their status and last result.",
            "parameters": {"type": "object", "properties": {"include_disabled": {"type": "boolean"}}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "jobs_cancel",
            "description": "Cancel/disable a background or scheduled job by id.",
            "parameters": {
                "type": "object",
                "properties": {"job_id": {"type": "string"}},
                "required": ["job_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ink_draw",
            "description": "Show constrained ink annotations (arrows, boxes, highlights, labels, cards, lists, tables) or a step-by-step walkthrough on top of the user's screen. Coordinates are fractions 0..1.",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["draw", "walkthrough"]},
                    "title": {"type": "string"},
                    "actions": {"type": "array", "items": {"type": "object"}},
                    "steps": {"type": "array", "items": {"type": "object"}},
                    "ttl": {"type": "number"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ink_clear",
            "description": "Clear the ink/walkthrough overlay from the screen.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "vision_status",
            "description": "Report the shared camera status, recording state and real-time visual context (visible objects, people, movement) from PIXI's vision pipeline. Read-only; call vision_context when you need live sight and the camera is idle.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "vision_context",
            "description": "Get live visual context: currently visible objects/tracked items, people with local identity status, movement and scene changes. Use before answering any question about what the camera sees right now. If the camera is idle, this activates the shared camera on demand and waits for a fresh frame (set activate=false to only read cached context).",
            "parameters": {
                "type": "object",
                "properties": {
                    "activate": {"type": "boolean", "description": "Activate the shared camera on demand if it is idle (default true)."},
                    "reason": {"type": "string", "description": "Short note on why live sight is needed."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "vision_capture",
            "description": "Take a photo now with the shared camera and save it into PIXI's media library. The photo is embedded in the conversation as an attachment for the user.",
            "parameters": {
                "type": "object",
                "properties": {
                    "description": {"type": "string", "description": "Optional short label for the saved photo."},
                    "subjects": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "vision_record",
            "description": "Start, stop or toggle a video recording with the shared camera. Recording state is shared across New Mode, Character Workspace Mode and AR Mode; the clip is saved to the media library when stopped.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["start", "stop", "toggle"]},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "media_library",
            "description": "Search and list saved photos and recordings in the shared media library. Filter by date (YYYY-MM-DD or 'today'/'yesterday'), time range, media type (image/video), free-text query or subject.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "get"], "default": "list"},
                    "id": {"type": "string", "description": "Media item id when action is get."},
                    "date": {"type": "string"},
                    "from_ts": {"type": "number"},
                    "to_ts": {"type": "number"},
                    "media_type": {"type": "string", "enum": ["", "image", "video"]},
                    "q": {"type": "string"},
                    "subject": {"type": "string"},
                    "limit": {"type": "integer", "default": 20},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "media_manage",
            "description": "Update the description/subjects or delete a saved media item from the shared library.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["update", "delete"]},
                    "id": {"type": "string"},
                    "description": {"type": "string"},
                    "subjects": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "vision_teach",
            "description": "Persist a learned visual concept from explicit user intent. kind='object' remembers an object concept; kind='person' records an authorized facial profile and ALWAYS requires authorized=true (explicit consent). Pass image paths to actually train the object detector / enroll face photos.",
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["object", "person"], "default": "object"},
                    "name": {"type": "string"},
                    "category": {"type": "string"},
                    "description": {"type": "string"},
                    "aliases": {"type": "array", "items": {"type": "string"}},
                    "authorized": {"type": "boolean", "default": False},
                    "images": {"type": "array", "items": {"type": "string"}, "description": "Optional local image file paths."},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "vision_identify",
            "description": "Run local-first face identity analysis on an image (or the latest camera frame). Locally enrolled faces return LOCAL_KNOWN; unknown faces return UNKNOWN. Internet investigation is a separate consent-gated step and never confirms identity.",
            "parameters": {
                "type": "object",
                "properties": {
                    "image_path": {"type": "string", "description": "Optional local image path; omit to use the latest camera frame."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "vision_remember",
            "description": "Store a visual memory (object concept, person, scene, place or fact learned through conversation). kind='person' requires explicit user authorization (authorized=true).",
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["object", "person", "scene", "place", "note"], "default": "object"},
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "aliases": {"type": "array", "items": {"type": "string"}},
                    "authorized": {"type": "boolean", "default": False},
                },
                "required": ["name"],
            },
        },
    },
]


def _action_label(name: str, args: dict[str, Any]) -> str:
    for key in ("command", "target", "path", "task", "prompt", "text", "query",
                "to", "job_id", "tool", "name"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return f"{name}: {val.strip()[:240]}"
    return str(name)


def _result_output(result: dict[str, Any]) -> str:
    for key in ("output", "stdout", "result", "reply", "content", "message"):
        val = result.get(key)
        if isinstance(val, str) and val.strip():
            return val[:20000]
    return ""


def _audit_insert(*, request_id: str, tool: str, args: dict[str, Any], decision: str,
                  risk: str, approval_id: str, approval_status: str,
                  status: str, started_at: float) -> int | None:
    try:
        safe_args = verification.redact_data(args or {})
        with db.connect() as conn:
            cur = conn.execute(
                "insert into tool_runs(request_id,tool,args,decision,permission,risk,"
                "approval_id,approval_status,status,created_at,started_at) "
                "values(?,?,?,?,?,?,?,?,?,?,?)",
                (request_id, tool, json.dumps(safe_args, ensure_ascii=False)[:8000],
                 decision, decision, risk, approval_id, approval_status, status,
                 db.now(), int(started_at)),
            )
            return cur.lastrowid
    except Exception:
        return None


def _audit_update(run_id: int | None, *, status: str, result: Any,
                  verification_result: dict[str, Any], error: str = "",
                  approval_id: str = "", approval_status: str = "",
                  finished_at: float | None = None) -> None:
    if not run_id:
        return
    try:
        safe_result = verification.redact_data(result if isinstance(result, dict) else {"value": result})
        out = _result_output(safe_result if isinstance(safe_result, dict) else {})
        with db.connect() as conn:
            conn.execute(
                "update tool_runs set status=?, execution_result=?, verification=?, "
                "verification_status=?, output=?, error=?, "
                "approval_id=case when ? != '' then ? else approval_id end, "
                "approval_status=case when ? != '' then ? else approval_status end, "
                "finished_at=? where id=?",
                (status,
                 json.dumps(safe_result, ensure_ascii=False, default=str)[:20000],
                 json.dumps(verification_result, ensure_ascii=False, default=str)[:8000],
                 str(verification_result.get("status") or ""),
                 out[:20000], str(error or "")[:4000],
                 approval_id, approval_id, approval_status, approval_status,
                 int(finished_at or time.time()), run_id),
            )
    except Exception:
        pass


def _latest_approval_id(tool: str, fingerprint: str) -> str:
    try:
        with db.connect() as conn:
            row = conn.execute(
                "select id from approvals where tool=? and fingerprint=? "
                "order by rowid desc limit 1",
                (tool, fingerprint),
            ).fetchone()
        return str(row["id"]) if row else ""
    except Exception:
        return ""


def _build_result(name: str, args: dict[str, Any], *, raw: dict[str, Any],
                  ver: dict[str, Any], started_at: float, finished_at: float,
                  request_id: str, decision: str, risk: str,
                  approval_id: str = "", approval_status: str = "") -> dict[str, Any]:
    ver_status = str(ver.get("status") or verification.UNCERTAIN)
    confirmed = bool(raw.get("ok")) and ver_status == verification.VERIFIED
    error = ""
    if not confirmed:
        error = str(raw.get("error") or raw.get("reason") or "").strip()
        if not error or ver_status != verification.FAILED:
            error = str(ver.get("detail") or error or "Action was not verified.")
    structured = dict(raw)
    structured.update({
        "ok": confirmed,
        "tool": name,
        "action": _action_label(name, args),
        "status": ver_status,
        "output": _result_output(raw),
        "error": error,
        "verification": ver,
        "started_at": started_at,
        "finished_at": finished_at,
        "request_id": request_id,
        "permission": decision,
        "risk": risk,
        "approval_id": approval_id,
        "approval_status": approval_status,
    })
    if raw.get("ok") is not None:
        structured["raw_ok"] = bool(raw.get("ok"))
    return structured


async def execute(name: str, args: dict[str, Any], persona_id: str = "pixi",
                  auto_approve: bool = False) -> dict[str, Any]:
    args = args if isinstance(args, dict) else {}
    started_ts = time.time()
    request_id = db.uid()
    decision, reason, risk = classify_action(name, args)
    approval_id = ""
    approval_status = "not_required" if decision == "allow" else "pending"

    # Denied actions are recorded and never executed, even when an internal
    # caller passed auto_approve or the LLM requested it in its arguments.
    if decision == "deny":
        raw = {"ok": False, "blocked": True, "reason": reason, "error": reason}
        ver = verification.verify_tool_result(name, args, raw)
        finished_ts = time.time()
        run_id = _audit_insert(
            request_id=request_id, tool=name, args=args, decision=decision, risk=risk,
            approval_id="", approval_status="denied", status=verification.NOT_EXECUTED,
            started_at=started_ts,
        )
        result = _build_result(
            name, args, raw=raw, ver=ver, started_at=started_ts, finished_at=finished_ts,
            request_id=request_id, decision=decision, risk=risk,
            approval_status="denied",
        )
        _audit_update(run_id, status=verification.NOT_EXECUTED, result=result, verification_result=ver,
                      error=reason, finished_at=finished_ts)
        return result

    approved_flag = bool(auto_approve)
    if decision == "ask":
        if auto_approve:
            approval_status = "auto_granted"
        else:
            approved_flag = False
            approved, status = await request_approval(name, args, reason, risk=risk)
            approval_status = str(status)
            approval_id = _latest_approval_id(name, verification.action_fingerprint(name, args))
            if not approved:
                raw = {"ok": False, "cancelled": True,
                       "reason": f"User {status} the action.",
                       "error": f"Approval {status}."}
                ver = verification.verify_tool_result(name, args, raw)
                finished_ts = time.time()
                run_id = _audit_insert(
                    request_id=request_id, tool=name, args=args, decision=decision, risk=risk,
                    approval_id=approval_id, approval_status=approval_status,
                    status=verification.NOT_EXECUTED, started_at=started_ts,
                )
                result = _build_result(
                    name, args, raw=raw, ver=ver, started_at=started_ts,
                    finished_at=finished_ts, request_id=request_id, decision=decision,
                    risk=risk, approval_id=approval_id, approval_status=approval_status,
                )
                _audit_update(run_id, status=verification.NOT_EXECUTED, result=result,
                              verification_result=ver, error=result.get("error", ""),
                              approval_id=approval_id, approval_status=approval_status,
                              finished_at=finished_ts)
                return result
            approved_flag = True

    run_id = _audit_insert(
        request_id=request_id, tool=name, args=args, decision=decision, risk=risk,
        approval_id=approval_id, approval_status=approval_status,
        status="running", started_at=started_ts,
    )
    try:
        raw_result = await _dispatch(name, args, persona_id, approved=approved_flag)
        if not isinstance(raw_result, dict):
            raw_result = {"ok": bool(raw_result), "output": raw_result}
    except Exception as exc:
        raw_result = {"ok": False, "error": str(exc)}
    ver = verification.verify_tool_result(name, args, raw_result)
    finished_ts = time.time()
    result = _build_result(
        name, args, raw=raw_result, ver=ver, started_at=started_ts,
        finished_at=finished_ts, request_id=request_id, decision=decision,
        risk=risk, approval_id=approval_id, approval_status=approval_status,
    )
    _audit_update(run_id, status=str(ver.get("status") or "uncertain"), result=result,
                  verification_result=ver, error=result.get("error", ""),
                  approval_id=approval_id, approval_status=approval_status,
                  finished_at=finished_ts)
    return result


async def _dispatch(name: str, args: dict[str, Any], persona_id: str,
                    approved: bool = False) -> dict[str, Any]:
    if name == "run_powershell":
        return await asyncio.to_thread(_run_shell, str(args.get("command", "")), args.get("cwd"))
    if name == "read_file":
        p = _allowed_path(str(args.get("path", "")), must_exist=True)
        if p.stat().st_size > 400_000:
            return {"ok": False, "error": "File is larger than 400 KB."}
        return {"ok": True, "path": str(p), "content": p.read_text(encoding="utf-8", errors="replace")}
    if name == "write_file":
        p = _allowed_path(str(args.get("path", "")), write=True)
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
    if name == "desktop_view":
        from . import automation, events
        action = str(args.get("action") or "close").strip().lower()
        if action == "open":
            automation.set_desktop_mode(True)
            await events.broadcast({
                "type": "automation.app.open",
                "request_id": f"dv-{int(time.time())}",
                "engine": "pixi_ui",
                "app": {
                    "id": "__desktop__",
                    "name": "Second Desktop (NOCA)",
                    "appId": "__desktop__",
                    "launch": "desktop",
                    "kind": "desktop",
                    "exe": "",
                },
            })
            return {"ok": True, "action": "open", "message": "Opened PIXI's embedded Second Desktop view."}
        if action == "switch_mode":
            raw_mode = str(args.get("mode") or "new").strip().lower()
            mode_map = {
                "new": ("new", "Main"),
                "main": ("new", "Main"),
                "bridge": ("new", "Main"),
                "classic": ("classic", "Character Workspace"),
                "workspace": ("classic", "Character Workspace"),
                "character_workspace": ("classic", "Character Workspace"),
                "character workspace": ("classic", "Character Workspace"),
                "office": ("classic", "Character Workspace"),
                "ar": ("ar", "AR"),
                "vr": ("ar", "AR"),
            }
            target_mode, label = mode_map.get(raw_mode, ("new", "Main"))
            await events.broadcast({"type": "pixi.mode.switch", "mode": target_mode, "engine": "pixi_ui"})
            return {"ok": True, "action": "switch_mode", "mode": target_mode, "message": f"Switched PIXI to {label} mode."}
        if action == "minimize_pixi":
            await events.broadcast({"type": "pixi.window.minimize", "engine": "pixi_ui"})
            return {"ok": True, "action": "minimize_pixi", "message": "Minimized PIXI."}
        if action == "maximize_pixi":
            await events.broadcast({"type": "pixi.window.maximize", "engine": "pixi_ui"})
            return {"ok": True, "action": "maximize_pixi", "message": "Toggled PIXI window maximize."}
        automation.set_desktop_mode(False)
        await events.broadcast({"type": "automation.app.close", "engine": "pixi_ui"})
        return {"ok": True, "action": "close", "message": "Closed PIXI's embedded Second Desktop view."}
    if name == "close_app":
        return await asyncio.to_thread(_close_app_sync, str(args.get("target") or "").strip())
    if name == "pc_control":
        from . import noca

        if noca.available():
            res = await noca.run_task(str(args.get("task", "")), task_id=f"tool-{persona_id}",
                                      approved=approved)
            return {
                "ok": bool(res.get("ok")),
                "result": res.get("result", ""),
                "error": res.get("error", ""),
                "steps": res.get("steps", []),
                "provider": res.get("model", "noca"),
                "engine": "noca",
            }
        from . import freefall

        if freefall.available():
            res = await freefall.run_task(str(args.get("task", "")), task_id=f"tool-{persona_id}",
                                          approved=approved)
            return {
                "ok": bool(res.get("ok")),
                "result": res.get("result", ""),
                "error": res.get("error", ""),
                "steps": res.get("steps", []),
                "provider": res.get("model", "freefall"),
                "engine": "freefall",
            }
        from . import agent_s

        if agent_s.available():
            res = await agent_s.run_task(str(args.get("task", "")), task_id=f"tool-{persona_id}",
                                         approved=approved)
            return {
                "ok": bool(res.get("ok")),
                "result": res.get("result", ""),
                "error": res.get("error", ""),
                "steps": res.get("steps", []),
                "provider": res.get("provider", ""),
                "engine": "agent_s3",
            }
        return {
            "ok": False,
            "result": "",
            "error": noca.setup_hint(),
            "steps": [],
            "provider": "",
            "engine": "noca",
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
    if name.startswith("secondbrain_"):
        from . import secondbrain
        if name == "secondbrain_status":
            return secondbrain.status()
        if name == "secondbrain_search":
            return secondbrain.search(str(args.get("query") or ""), int(args.get("limit") or 20))
        if name == "secondbrain_read":
            return secondbrain.read_note(str(args.get("path") or ""))
        if name == "secondbrain_list":
            return secondbrain.list_notes(str(args.get("sub") or ""), int(args.get("limit") or 200))
        if name == "secondbrain_write":
            return secondbrain.write_note(str(args.get("path") or ""), str(args.get("content") or ""))
    if name in ("jobs_create", "jobs_list", "jobs_cancel", "jobs_run"):
        from . import jobs
        if name == "jobs_list":
            return {"ok": True, "jobs": jobs.list_jobs(bool(args.get("include_disabled", True)))}
        if name == "jobs_cancel":
            return jobs.cancel_job(str(args.get("job_id") or args.get("id") or ""))
        if name == "jobs_create":
            when_ts = args.get("when_ts")
            if when_ts is None and args.get("when"):
                try:
                    from datetime import datetime
                    dt = datetime.fromisoformat(str(args.get("when")).replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.astimezone()
                    when_ts = dt.timestamp()
                except Exception:
                    when_ts = None
            return jobs.create_job(
                str(args.get("prompt") or ""), name=str(args.get("name") or ""),
                when_ts=when_ts, every_seconds=int(args.get("every_seconds") or 0),
                daily_at=str(args.get("daily_at") or ""), run_now=bool(args.get("run_now")),
                created_by=f"tool:{persona_id}" if persona_id else "tool",
            )
        if name == "jobs_run":
            from . import agent
            async def _runner(prompt: str, job: dict[str, Any]) -> dict[str, Any]:
                return await agent.respond(prompt, allow_tools=True)
            return await jobs.run_job(str(args.get("job_id") or args.get("id") or ""), _runner, manual=True)
    if name in ("ink_draw", "ink_clear"):
        from . import ink
        if name == "ink_clear":
            ink.clear()
            try:
                from .events import broadcast
                await broadcast({"type": "ink.clear"})
            except Exception:
                pass
            return {"ok": True, "cleared": True}
        built = ink.build(
            args.get("actions"), mode=str(args.get("mode") or "draw"),
            title=str(args.get("title") or ""), steps=args.get("steps"),
            ttl=args.get("ttl"),
        )
        if not built.get("ok"):
            return {"ok": False, "error": built.get("error", "Invalid ink payload.")}
        payload = ink.remember(built["payload"])
        try:
            from .events import broadcast
            await broadcast(payload)
        except Exception:
            pass
        return {"ok": True, "shown": True, "mode": payload.get("mode"),
                "actions": len(payload.get("actions") or []), "steps": len(payload.get("steps") or [])}
    if name == "vision_status":
        from . import visual_intelligence

        svc = visual_intelligence.get_service()
        svc.ensure_ready()
        return svc.status()
    if name == "vision_context":
        from . import visual_intelligence

        svc = visual_intelligence.get_service()
        svc.ensure_ready()
        activate = args.get("activate")
        activate = True if activate is None else bool(activate)
        if activate:
            live = await svc.ensure_live(source_env="main")
            return {
                "ok": bool(live.get("ok")),
                "activated": bool(live.get("activated")),
                "requested": bool(live.get("requested")),
                "live": bool(live.get("live")),
                "error": str(live.get("error") or ""),
                "context": live.get("context") or svc.context(),
                "summary": svc.context_summary(),
            }
        return {"ok": True, "context": svc.context(), "summary": svc.context_summary()}
    if name == "vision_capture":
        from . import visual_intelligence

        svc = visual_intelligence.get_service()
        res = await asyncio.to_thread(
            svc.capture_latest, description=str(args.get("description") or ""),
            subjects=[str(s) for s in (args.get("subjects") or []) if str(s).strip()],
        )
        if not res.get("ok"):
            # Fast path: ask the connected browser to capture from the shared
            # camera immediately. The browser-side capture can open the camera
            # on demand, so we avoid a long backend live-wait in the tool call.
            sent = await svc.broadcast_command("capture")
            if sent:
                return {
                    "ok": True,
                    "requested": True,
                    "delivered": True,
                    "reply": "Capturing a photo now.",
                }
            # No browser client available: try a short on-demand activation and
            # capture from the backend frame.
            live = await svc.ensure_live(source_env="main", timeout=2.5)
            if live.get("ok"):
                res = await asyncio.to_thread(
                    svc.capture_latest, description=str(args.get("description") or ""),
                    subjects=[str(s) for s in (args.get("subjects") or []) if str(s).strip()],
                )
            if not res.get("ok"):
                sent = await svc.broadcast_command("capture")
                return {"ok": bool(sent), "error": str(live.get("error") or res.get("error") or "")[:300],
                        "requested": bool(sent or live.get("requested"))}
        item = res.get("item") or {}
        await svc.broadcast_command("captured", item=item)
        return {"ok": True, "item": item,
                "reply": f"Saved photo #{item.get('id')} to the media library."}
    if name == "vision_record":
        from . import visual_intelligence

        svc = visual_intelligence.get_service()
        act = str(args.get("action") or "toggle").strip().lower()
        cur = str(svc.camera.recording_snapshot().get("state") or "IDLE").upper()
        if act == "toggle":
            act = "stop" if cur in ("INITIALIZING", "RECORDING", "STOPPING") else "start"
        if act not in ("start", "stop"):
            return {"ok": False, "error": "action must be start, stop or toggle."}
        if act == "stop" and cur not in ("INITIALIZING", "RECORDING", "STOPPING"):
            return {"ok": True, "requested": False, "recording": svc.camera.recording_snapshot(),
                    "reply": "There is no recording in progress."}
        sent = await svc.broadcast_command("record_start" if act == "start" else "record_stop")
        return {"ok": True, "requested": True, "delivered": bool(sent),
                "recording": svc.camera.recording_snapshot(),
                "reply": ("Recording started." if act == "start" else "Stopping the recording.")}
    if name == "media_library":
        from . import visual_intelligence

        svc = visual_intelligence.get_service()
        svc.ensure_ready()
        action = str(args.get("action") or "list").lower()
        if action == "get":
            item = await asyncio.to_thread(svc.media_item, str(args.get("id") or ""))
            if not item:
                return {"ok": False, "error": "Media item not found."}
            return {"ok": True, "item": item}
        date = str(args.get("date") or "").strip()
        if date in ("today", "yesterday"):
            from datetime import datetime, timedelta

            date = (datetime.now() - (timedelta(days=1) if date == "yesterday" else timedelta(0))).strftime("%Y-%m-%d")
        limit = max(1, min(int(args.get("limit") or 20), 100))
        items = await asyncio.to_thread(
            svc.list_media, date=date, from_ts=args.get("from_ts"), to_ts=args.get("to_ts"),
            media_type=str(args.get("media_type") or ""), q=str(args.get("q") or ""),
            subject=str(args.get("subject") or ""), limit=limit,
        )
        return {"ok": True, "count": len(items), "items": items}
    if name == "media_manage":
        from . import visual_intelligence

        svc = visual_intelligence.get_service()
        svc.ensure_ready()
        mid = str(args.get("id") or "").strip()
        if not mid:
            return {"ok": False, "error": "Media id is required."}
        if str(args.get("action") or "update").lower() == "delete":
            return await asyncio.to_thread(svc.delete_media, mid)
        fields: dict[str, Any] = {}
        if args.get("description") is not None:
            fields["description"] = str(args.get("description") or "")[:600]
        if args.get("subjects") is not None:
            fields["subjects"] = [str(s).strip()[:80] for s in (args.get("subjects") or []) if str(s).strip()]
        if not fields:
            return {"ok": False, "error": "Nothing to update."}
        return await asyncio.to_thread(svc.update_media, mid, **fields)
    if name == "vision_teach":
        from . import visual_intelligence

        svc = visual_intelligence.get_service()
        kind = str(args.get("kind") or "object").strip().lower()
        name_ = str(args.get("name") or "").strip()
        if not name_:
            return {"ok": False, "error": "A name is required."}
        if kind == "person" and not bool(args.get("authorized")):
            return {"ok": False, "authorization_required": True,
                    "error": "Explicit user authorization is required before teaching a person's facial profile."}
        payloads: list[bytes] = []
        for raw_path in (args.get("images") or [])[:12]:
            try:
                p = _allowed_path(str(raw_path), must_exist=True)
                if p.is_file() and p.stat().st_size <= 12_000_000:
                    payloads.append(p.read_bytes())
            except Exception:
                continue
        if kind == "person":
            if payloads:
                return await asyncio.to_thread(
                    svc.enroll_person, name_, payloads, authorized=True,
                    description=str(args.get("description") or ""),
                )
            return await asyncio.to_thread(
                svc.teach_memory, name_, kind="person", description=str(args.get("description") or ""),
                aliases=args.get("aliases") or [], authorized=True,
            )
        if payloads:
            return await asyncio.to_thread(
                svc.teach_object, name_, payloads, category=str(args.get("category") or "custom"),
                description=str(args.get("description") or ""), aliases=args.get("aliases") or [],
            )
        return await asyncio.to_thread(
            svc.teach_memory, name_, kind="object", description=str(args.get("description") or ""),
            aliases=args.get("aliases") or [],
            metadata={"category": str(args.get("category") or "custom")[:80]},
        )
    if name == "vision_remember":
        from . import visual_intelligence

        svc = visual_intelligence.get_service()
        kind = str(args.get("kind") or "object").strip().lower()
        if kind == "person" and not bool(args.get("authorized")):
            return {"ok": False, "authorization_required": True,
                    "error": "Explicit user authorization is required to remember a person's facial profile."}
        return await asyncio.to_thread(
            svc.teach_memory, str(args.get("name") or ""), kind=kind,
            description=str(args.get("description") or ""), aliases=args.get("aliases") or [],
            authorized=bool(args.get("authorized")),
        )
    if name == "vision_identify":
        from . import visual_intelligence

        svc = visual_intelligence.get_service()
        raw = b""
        img_path = str(args.get("image_path") or "").strip()
        if img_path:
            try:
                p = _allowed_path(img_path, must_exist=True)
                raw = p.read_bytes()
            except Exception as exc:
                return {"ok": False, "error": str(exc)[:200]}
        else:
            frame = svc.pipeline.latest_frame()
            if frame is not None:
                import cv2

                ok, enc = cv2.imencode(".jpg", frame)
                raw = bytes(enc) if ok else b""
        if not raw:
            return {"ok": False, "error": "No image or recent camera frame is available."}
        return await asyncio.to_thread(svc.analyze_identity, raw)
    if name in ("skill_list", "skill_read"):
        from . import extensions
        if name == "skill_list":
            return extensions.list_skills()
        return extensions.read_skill(str(args.get("name") or ""))
    if name in ("mcp_servers", "mcp_list_tools", "mcp_call", "mcp_add"):
        from . import mcp
        if name == "mcp_servers":
            return mcp.list_servers()
        if name == "mcp_add":
            return mcp.add_server(str(args.get("name") or ""), command=str(args.get("command") or ""),
                                  args=list(args.get("args") or []), url=str(args.get("url") or ""))
        if name == "mcp_list_tools":
            return await mcp.list_tools(str(args.get("server") or ""))
        return await mcp.call_tool(str(args.get("server") or ""), str(args.get("tool") or ""),
                                   dict(args.get("arguments") or {}), approved=approved)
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
    try:
        from . import automation
        _primary_rule = automation.primary_only_instruction("desktop automation, screenshots and input")
        if _primary_rule:
            prompt = f"{prompt}\n\n{_primary_rule}"
    except Exception:
        pass
    cwd = str(args.get("cwd") or ROOT)
    workdir = _allowed_path(cwd, must_exist=True)
    cmd = [exe, "run", "--auto", "--format", "json"]
    model = str(args.get("model", "")).strip()
    if not model and args.get("profile"):
        try:
            from . import model_profiles
            chain = model_profiles.chain(str(args.get("profile") or ""))
            model = chain[0] if chain else ""
        except Exception:
            model = ""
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
