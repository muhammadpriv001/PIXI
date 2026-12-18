"""Windows accessibility snapshots for see-then-act PC control.

Adapted from opensky (https://github.com/saadkamal/opensky,
``app/controls/windows.js``): read the active window's UI Automation tree
through a short-lived PowerShell helper so PIXI can target real controls
(buttons, links, tabs, checkboxes, radio buttons, menu items) by name and
number instead of guessing pixel coordinates.

Design constraints borrowed from opensky:
* The helper runs out-of-process so a blocked UIA provider can never hang PIXI.
* Only one constant request line (our own PID) travels over stdin; nothing
  user-controlled is ever interpolated into the script.
* A small time budget (~600 ms walk, max 96 controls) keeps the loop responsive.
* On timeout the whole process tree is killed (``taskkill /T /F``).
* No temporary files are written.
"""
from __future__ import annotations

import asyncio
import atexit
import base64
import json
import logging
import os
import queue
import re
import subprocess
import threading
import time

log = logging.getLogger("pixi.opensky")

ALLOWED_ROLES = frozenset(
    {"button", "link", "tab", "checkbox", "radio", "menuitem", "switch"}
)
MAX_CONTROLS = 96
DEFAULT_TIMEOUT = 6.0  # seconds (PowerShell startup + Add-Type compile + UI walk)

_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$writer = [IO.StreamWriter]::new([Console]::OpenStandardOutput(), [Text.UTF8Encoding]::new($false))
$writer.AutoFlush = $true
$wpf = [IO.Path]::Combine([Runtime.InteropServices.RuntimeEnvironment]::GetRuntimeDirectory(), 'WPF')
$references = foreach ($lib in 'WindowsBase', 'UIAutomationTypes', 'UIAutomationClient') {
  $file = [IO.Path]::Combine($wpf, $lib + '.dll')
  [void][Reflection.Assembly]::LoadFrom($file)
  $file
}
Add-Type -ReferencedAssemblies $references -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Windows;
using System.Windows.Automation;

public sealed class ControlInfo {
  public string id, role, name;
  public double x, y, width, height;
}

public sealed class ActiveWindow {
  [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] static extern int GetWindowThreadProcessId(IntPtr window, out int pid);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr window);
  [DllImport("user32.dll")] static extern bool IsWindowEnabled(IntPtr window);
  [DllImport("user32.dll")] static extern bool IsIconic(IntPtr window);
  [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
  [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr window, int flags);
  [DllImport("user32.dll")] static extern IntPtr WindowFromPoint(Pixel point);
  struct Pixel { public int x, y; }

  public List<ControlInfo> controls = new List<ControlInfo>();
  readonly IntPtr handle;
  readonly int owner, self;
  readonly AutomationElement root;
  readonly CacheRequest cache = new CacheRequest();
  readonly TreeWalker walker = TreeWalker.ControlViewWalker;
  readonly Stopwatch timer = Stopwatch.StartNew();
  int remaining = 512;

  static string Identity(AutomationElement element, string prefix) {
    int[] id = element.GetRuntimeId();
    if (id == null || id.Length == 0) throw new InvalidOperationException();
    using (var sha = SHA256.Create()) {
      var bytes = Encoding.UTF8.GetBytes(prefix + ":" + String.Join(".", id));
      return BitConverter.ToString(sha.ComputeHash(bytes)).Replace("-", "").ToLowerInvariant();
    }
  }

  public ActiveWindow(int self) {
    this.self = self;
    if (SetThreadDpiAwarenessContext(new IntPtr(-4)) == IntPtr.Zero)
      throw new InvalidOperationException();
    handle = GetForegroundWindow();
    GetWindowThreadProcessId(handle, out owner);
    if (self <= 0 || owner == self || owner <= 0 || !Active()) throw new InvalidOperationException();
    root = AutomationElement.FromHandle(handle);
    if (root.Current.ProcessId == self || root.Current.IsPassword || root.Current.IsOffscreen)
      throw new InvalidOperationException();
    cache.Add(AutomationElement.ControlTypeProperty);
    cache.Add(AutomationElement.ProcessIdProperty);
    cache.Add(AutomationElement.IsPasswordProperty);
    cache.Add(AutomationElement.IsOffscreenProperty);
    cache.Add(AutomationElement.IsEnabledProperty);
    cache.Add(AutomationElement.BoundingRectangleProperty);
  }

  public bool Active() {
    int pid;
    return handle != IntPtr.Zero && GetForegroundWindow() == handle &&
      GetWindowThreadProcessId(handle, out pid) != 0 && pid == owner &&
      IsWindowVisible(handle) && IsWindowEnabled(handle) && !IsIconic(handle);
  }

  bool Allowed(AutomationElement element) {
    var info = element.Cached;
    var type = info.ControlType;
    return info.ProcessId > 0 && info.ProcessId != self && info.IsEnabled && !info.IsPassword && !info.IsOffscreen &&
      type != ControlType.Edit && type != ControlType.ComboBox && type != ControlType.Spinner &&
      type != ControlType.Window;
  }

  static string Role(ControlType type) {
    if (type == ControlType.Button) return "button";
    if (type == ControlType.Hyperlink) return "link";
    if (type == ControlType.CheckBox) return "checkbox";
    if (type == ControlType.TabItem) return "tab";
    if (type == ControlType.RadioButton) return "radio";
    if (type == ControlType.MenuItem) return "menuitem";
    return null;
  }

  AutomationElement Hit(int x, int y) {
    var hwnd = WindowFromPoint(new Pixel { x = x, y = y });
    if (hwnd == IntPtr.Zero || GetAncestor(hwnd, 2) != handle) return null;
    var element = AutomationElement.FromPoint(new Point(x, y));
    for (int i = 0; i < 4 && element != null; i++) {
      var type = element.Current.ControlType;
      if (type != ControlType.Text && type != ControlType.Image) return element;
      element = walker.GetParent(element);
    }
    return null;
  }

  ControlInfo Read(AutomationElement element) {
    var info = element.Cached;
    string role = Role(info.ControlType);
    var box = info.BoundingRectangle;
    if (role == null || box.IsEmpty || box.Width < 1 || box.Height < 1) return null;
    int x = checked((int)Math.Floor(box.X + box.Width / 2));
    int y = checked((int)Math.Floor(box.Y + box.Height / 2));
    var hit = Hit(x, y);
    if (hit == null || !Automation.Compare(element, hit)) return null;
    if (role == "button" && (bool)element.GetCurrentPropertyValue(AutomationElement.IsTogglePatternAvailableProperty))
      role = "switch";
    string name = element.Current.Name;
    if (String.IsNullOrWhiteSpace(name) || name.Length > 96) return null;
    return new ControlInfo {
      id = Identity(element, info.ProcessId.ToString()), role = role, name = name,
      x = box.X, y = box.Y, width = box.Width, height = box.Height
    };
  }

  bool Done() {
    return remaining <= 0 || timer.ElapsedMilliseconds >= 600 || controls.Count >= 96;
  }

  public void Walk() { Visit(root, 0); }

  void Visit(AutomationElement parent, int depth) {
    if (depth >= 32 || Done()) return;
    var node = walker.GetFirstChild(parent, cache);
    while (node != null && !Done()) {
      remaining--;
      if (Allowed(node)) {
        var row = Read(node);
        if (row != null) controls.Add(row);
        Visit(node, depth + 1);
      }
      if (Done()) return;
      node = walker.GetNextSibling(node, cache);
    }
  }
}
'@
while ($true) {
  $line = [Console]::ReadLine()
  if ($null -eq $line) { break }
  if ($line.Trim().Length -eq 0) { continue }
  try {
    $request = ConvertFrom-Json -InputObject $line
    $view = [ActiveWindow]::new([int]$request.self)
    $view.Walk()
    if (!$view.Active()) {
      $writer.WriteLine('{"controls":[]}')
    } else {
      $writer.WriteLine((ConvertTo-Json -InputObject $view -Depth 4 -Compress))
    }
  } catch {
    $writer.WriteLine('{"controls":[]}')
  }
}
"""

_ENCODED_SCRIPT = base64.b64encode(_SCRIPT.encode("utf-16-le")).decode("ascii")


def _powershell_dir() -> str:
    root = os.environ.get("SystemRoot", r"C:\Windows")
    return os.path.join(root, "System32", "WindowsPowerShell", "v1.0")


def _kill_tree(pid: int) -> None:
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=5,
        )
    except Exception:
        try:
            os.kill(pid, 9)
        except Exception:
            pass


def _sanitize_controls(raw: object) -> list[dict]:
    # PowerShell 5.1 can serialize a single-item array as a JSON object.
    if isinstance(raw, dict):
        raw = list(raw.values())
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict) or len(out) >= MAX_CONTROLS:
            continue
        cid = str(item.get("id") or "")
        role = str(item.get("role") or "").lower()
        name = " ".join(str(item.get("name") or "").split())
        if role not in ALLOWED_ROLES or not name or len(name) > 96 or not cid or cid in seen:
            continue
        try:
            x = float(item.get("x"))
            y = float(item.get("y"))
            w = float(item.get("width"))
            h = float(item.get("height"))
        except (TypeError, ValueError):
            continue
        if not all(v == v and abs(v) <= 1_000_000 for v in (x, y, w, h)) or w < 1 or h < 1:
            continue
        seen.add(cid)
        out.append({
            "id": cid,
            "role": role,
            "name": name,
            "x": x,
            "y": y,
            "width": w,
            "height": h,
            "cx": int(x + w / 2),
            "cy": int(y + h / 2),
        })
    return out


class _UiaHelper:
    """A persistent PowerShell UIA helper (keeps the compiled C# loaded).

    If a UIA provider blocks and the helper exceeds the timeout, the whole
    process tree is killed and a fresh helper is started on the next request.
    """

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._lines: "queue.Queue[bytes | None]" = queue.Queue()
        self._lock = threading.Lock()

    def _env(self, ps_dir: str) -> dict[str, str]:
        root = os.environ.get("SystemRoot", r"C:\Windows")
        return {
            "SystemRoot": root,
            "WINDIR": os.environ.get("WINDIR", root),
            "TEMP": os.environ.get("TEMP", ""),
            "TMP": os.environ.get("TMP", ""),
            "USERPROFILE": os.environ.get("USERPROFILE", ""),
            "APPDATA": os.environ.get("APPDATA", ""),
            "LOCALAPPDATA": os.environ.get("LOCALAPPDATA", ""),
            "ProgramData": os.environ.get("ProgramData", ""),
            "ProgramFiles": os.environ.get("ProgramFiles", ""),
            "ComSpec": os.path.join(root, "System32", "cmd.exe"),
            "PATH": os.pathsep.join([os.path.join(root, "System32"), root, ps_dir]),
            "PSModulePath": os.path.join(ps_dir, "Modules"),
        }

    def _start(self) -> bool:
        ps_dir = _powershell_dir()
        exe = os.path.join(ps_dir, "powershell.exe")
        if not os.path.exists(exe):
            return False
        proc = subprocess.Popen(
            [
                exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Mta",
                "-EncodedCommand", _ENCODED_SCRIPT,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=ps_dir,
            env=self._env(ps_dir),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        lines: "queue.Queue[bytes | None]" = queue.Queue()

        def _reader() -> None:
            try:
                for line in proc.stdout:  # type: ignore[union-attr]
                    lines.put(line)
            except Exception:
                pass
            lines.put(None)

        threading.Thread(target=_reader, daemon=True, name="opensky-uia-reader").start()
        self._proc = proc
        self._lines = lines
        return True

    def _kill(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.poll() is None:
                    _kill_tree(proc.pid)
            except Exception:
                pass
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass

    def close(self) -> None:
        try:
            if self._proc is not None and self._proc.poll() is None:
                try:
                    self._proc.stdin.write(b"\n")
                    self._proc.stdin.close()
                except Exception:
                    pass
        finally:
            self._kill()

    def snapshot(self, timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
        if os.name != "nt":
            return []
        with self._lock:
            for _ in range(2):
                if self._proc is None or self._proc.poll() is not None:
                    self._kill()
                    try:
                        if not self._start():
                            return []
                    except Exception as exc:
                        log.debug("opensky helper start failed: %s", exc)
                        return []
                started = time.time()
                try:
                    self._proc.stdin.write((json.dumps({"self": os.getpid()}) + "\n").encode("utf-8"))
                    self._proc.stdin.flush()
                except Exception:
                    self._kill()
                    continue
                try:
                    line = self._lines.get(timeout=timeout)
                except queue.Empty:
                    log.debug("opensky snapshot timed out after %.2fs", time.time() - started)
                    self._kill()
                    return []
                if line is None:
                    # Helper exited (crash / closed pipe): restart once.
                    self._kill()
                    continue
                if len(line) > 96 * 1024:
                    return []
                text = line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    data = json.loads(text.splitlines()[0])
                except Exception:
                    return []
                if not isinstance(data, dict):
                    return []
                return _sanitize_controls(data.get("controls"))
            return []


_HELPER = _UiaHelper()
atexit.register(_HELPER.close)


def snapshot_active_window(timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
    """Return accessible controls of the foreground window (best effort).

    Never raises: returns an empty list when no snapshot is available (no
    foreground window, timeout, non-Windows, PowerShell failure, ...).
    """
    try:
        return _HELPER.snapshot(timeout)
    except Exception as exc:
        log.debug("opensky snapshot failed: %s", exc)
        return []


async def async_snapshot_active_window(timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
    """Async wrapper around :func:`snapshot_active_window`."""
    try:
        return await asyncio.to_thread(snapshot_active_window, timeout)
    except Exception:
        return []


def resolve_control(controls: list[dict], detail: str) -> tuple[int, dict] | None:
    """Resolve a vision reply like ``control 3`` or ``control "Save"``.

    Returns ``(1-based number, control)`` or ``None``.
    """
    text = (detail or "").strip()
    if not text or not controls:
        return None
    m = re.match(r"^(\d+)\b", text)
    if m:
        n = int(m.group(1))
        if 1 <= n <= len(controls):
            return n, controls[n - 1]
        return None
    # Name-based fallback: exact (case-insensitive) then unique substring.
    name = text.strip().strip('"').strip("'").strip()
    if not name:
        return None
    low = name.lower()
    exact = [(i + 1, c) for i, c in enumerate(controls) if c["name"].lower() == low]
    if len(exact) == 1:
        return exact[0]
    partial = [(i + 1, c) for i, c in enumerate(controls) if low in c["name"].lower()]
    if len(partial) == 1:
        return partial[0]
    return None


def control_containing(controls: list[dict], x: float, y: float) -> tuple[int, dict] | None:
    """Return the tightest control whose bounding box contains (x, y)."""
    best: tuple[int, dict] | None = None
    best_area = float("inf")
    for i, c in enumerate(controls):
        if c["x"] <= x <= c["x"] + c["width"] and c["y"] <= y <= c["y"] + c["height"]:
            area = c["width"] * c["height"]
            if area < best_area:
                best_area = area
                best = (i + 1, c)
    return best


def format_controls(controls: list[dict], limit: int = 40) -> str:
    """Render controls as a numbered list for the vision prompt."""
    if not controls:
        return "(none detected)"
    lines = []
    for i, c in enumerate(controls[:limit], 1):
        name = c["name"].replace('"', "'")[:64]
        lines.append(f'{i}. {c["role"]} "{name}" center=({c["cx"]},{c["cy"]})')
    return "\n".join(lines)
