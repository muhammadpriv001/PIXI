"""Auto-probe and self-restart the Google Colab Pro Unified Gateway notebook.

Run automatically by ``pixi/run.ps1`` (and ``run.cmd``) on startup or on demand
from Settings -> Colab GPU Server -> Wake Colab Now:

1. Reads ``pixi/data/colab_state.json`` (persisted ``notebook_url``,
   ``gateway_url``, ``health_url``, ``auto_restart``).
2. Probes ``GET <health_url>`` with a 3-second timeout.
   - If HTTP 200 and the gateway is alive: exits 0 immediately (no browser popup).
3. If the gateway is dead/unreachable (Colab idle shutdown) and ``notebook_url``
   is saved (and ``auto_restart`` is true or ``--force`` is passed):
   - Opens ``notebook_url`` in the user's browser.
   - Waits briefly for Colab to load and sends ``Ctrl+F9`` (Run All) to the
     foreground browser window so the GPU VM wakes up automatically.
"""
from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE_PATH = ROOT / "data" / "colab_state.json"


def _load_state() -> dict:
    data: dict = {}
    if STATE_PATH.is_file():
        try:
            raw = json.loads(STATE_PATH.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(raw, dict):
                data.update(raw)
        except Exception:
            pass
    return data


def _probe_health(health_url: str, timeout: float = 3.0) -> tuple[bool, dict]:
    if not health_url:
        return False, {}
    try:
        ctx = ssl.create_default_context()
        req = urllib.request.Request(health_url, headers={"User-Agent": "PIXI/9.1.0"})
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            if resp.status == 200:
                payload = json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")
                return True, payload if isinstance(payload, dict) else {}
    except Exception:
        pass
    return False, {}


def _send_ctrl_f9_windows() -> None:
    """Send Ctrl+F9 (Colab 'Run all') to the foreground browser window on Windows."""
    if os.name != "nt":
        return
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "Start-Sleep -Seconds 9; "
        "[System.Windows.Forms.SendKeys]::SendWait('^{F9}')"
    )
    try:
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            timeout=20,
            check=False,
        )
    except Exception:
        pass


def main() -> int:
    force = "--force" in sys.argv[1:]
    state = _load_state()
    health_url = str(state.get("health_url") or "").strip()
    gateway_url = str(state.get("gateway_url") or "").strip().rstrip("/")
    notebook_url = str(state.get("notebook_url") or "").strip()
    auto_restart = bool(state.get("auto_restart", True))

    if not health_url and gateway_url:
        health_url = f"{gateway_url}/health"

    if health_url and not force:
        ok, payload = _probe_health(health_url, timeout=3.0)
        if ok:
            model = payload.get("model") or ""
            print(f"Colab gateway is live ({model or 'ok'}).")
            return 0

    if not notebook_url:
        return 0
    if not auto_restart and not force:
        print("Colab gateway offline and auto_restart is disabled.")
        return 0

    print(f"Colab gateway offline — opening {notebook_url} and triggering Run All (Ctrl+F9)...")
    try:
        webbrowser.open(notebook_url, new=2)
    except Exception as exc:
        print(f"Could not open browser: {exc}")
        return 1

    _send_ctrl_f9_windows()
    print("Sent Ctrl+F9 to wake Colab notebook.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
