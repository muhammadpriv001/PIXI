"""Auto-start and supervise the Node.js WhatsApp bridge.

The bridge (``app/whatsapp_bridge.js``) used to be started separately from
``run.cmd``.  PIXI now launches it itself on server startup so simply running
PIXI (``run.cmd``, ``run.ps1`` or uvicorn directly) brings WhatsApp online;
the browser only asks for the QR code when the user clicks
"Connect Mobile Device".
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import urllib.request
from pathlib import Path

from . import config, whatsapp_ws_server

log = logging.getLogger("pixi.whatsapp_bridge")

# Only pin a WhatsApp Web build when explicitly requested via WA_WEB_VERSION.
# Pinned builds expire quickly on WhatsApp's servers and cause Client.inject()
# timeouts, whereas live WhatsApp Web works cleanly with whatsapp-web.js 1.34+.
DEFAULT_WEB_VERSION = ""
WEB_VERSION_URL = (
    "https://raw.githubusercontent.com/wppconnect-team/wa-version/main/html/{version}.html"
)

_PROC: subprocess.Popen | None = None
_TASK: asyncio.Task | None = None
_STOPPING = False


def _node_exe() -> str | None:
    found = shutil.which("node")
    if found:
        return found
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs" / "node.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "nodejs" / "node.exe",
    ]
    for c in candidates:
        try:
            if c.exists():
                return str(c)
        except OSError:
            pass
    return None


def is_running() -> bool:
    return _PROC is not None and _PROC.poll() is None


def _force_remove(path: Path) -> None:
    """Remove a file or directory tree, handling Windows read-only / locked files."""
    import stat

    def _on_error(func, p, exc_info):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception:
            pass

    if path.is_dir():
        shutil.rmtree(path, onerror=_on_error)
    elif path.exists():
        try:
            path.unlink()
        except Exception:
            pass


def clear_session(preserve_auth: bool = False) -> None:
    """Kill any running bridge process (ours or a leftover from a previous
    server instance).

    By default also wipes stored WhatsApp session/auth data so the next
    bridge start requires a fresh QR code scan. Pass ``preserve_auth=True`` to
    keep the linked session across a server restart.
    """
    global _PROC
    # Kill our tracked bridge process, if any.
    proc, _PROC = _PROC, None
    if proc is not None and proc.poll() is None:
        try:
            _kill_tree(proc.pid)
        except Exception:
            pass
        try:
            proc.wait(timeout=3)
        except Exception:
            pass
    # Kill any leftover node.exe processes running whatsapp_bridge.js from a
    # previous server instance so they don't hold the old session / WS slot.
    try:
        if os.name == "nt":
            subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "Get-CimInstance Win32_Process -Filter \"Name='node.exe'\" | "
                 "Where-Object { $_.CommandLine -like '*whatsapp_bridge.js*' } | "
                 "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=8,
            )
    except Exception:
        pass
    # Give file handles a moment to release after killing processes.
    try:
        import time as _time
        _time.sleep(1.0)
    except Exception:
        pass
    if preserve_auth:
        return
    cache_dirs = [config.ROOT / ".wwebjs_cache", config.ROOT / ".wwebjs_auth"]
    for cache_dir in cache_dirs:
        if cache_dir.exists():
            try:
                _force_remove(cache_dir)
                log.info("Cleared WhatsApp bridge session data (%s).", cache_dir)
            except Exception as exc:
                log.warning("Could not clear WhatsApp bridge session data (%s): %s", cache_dir, exc)


def _kill_tree(pid: int) -> None:
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=8,
            )
        else:
            os.kill(pid, 9)
    except Exception:
        pass


def _ensure_web_cache(version: str) -> bool:
    """Make sure the pinned WhatsApp Web HTML exists in ``.wwebjs_cache``."""
    cache_dir = config.ROOT / ".wwebjs_cache"
    cache_file = cache_dir / f"{version}.html"
    try:
        if cache_file.exists() and cache_file.stat().st_size > 100_000:
            return True
    except OSError:
        pass
    url = WEB_VERSION_URL.format(version=version)
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(url, headers={"User-Agent": "pixi"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read()
        if len(data) < 100_000:
            log.warning("WhatsApp bridge: downloaded web version looks empty (%d bytes).", len(data))
            return False
        tmp = cache_file.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(cache_file)
        log.info("Cached WhatsApp Web %s (%d bytes).", version, len(data))
        return True
    except Exception as exc:
        log.warning("WhatsApp bridge: could not download web version %s: %s", version, exc)
        return False


def _spawn() -> bool:
    """Launch the Node bridge once. Returns True if a process was started."""
    global _PROC
    if is_running():
        return True
    node = _node_exe()
    script = config.ROOT / "app" / "whatsapp_bridge.js"
    if not node:
        log.warning("WhatsApp bridge not started: Node.js was not found on PATH.")
        return False
    if not script.exists():
        log.warning("WhatsApp bridge not started: %s is missing.", script)
        return False
    if not (config.ROOT / "node_modules" / "whatsapp-web.js").exists():
        log.warning(
            "WhatsApp bridge not started: run 'npm install' in %s first.", config.ROOT
        )
        return False
    try:
        version = (os.environ.get("WA_WEB_VERSION") or DEFAULT_WEB_VERSION).strip()
        if version:
            _ensure_web_cache(version)
        config.DATA.mkdir(parents=True, exist_ok=True)
        log_path = config.DATA / "whatsapp_bridge.log"
        log_file = open(log_path, "ab", buffering=0)
        env = os.environ.copy()
        if version:
            env.setdefault("WA_WEB_VERSION", version)
        else:
            env.pop("WA_WEB_VERSION", None)
        ws_host = os.environ.get("WHATSAPP_WS_HOST", "127.0.0.1")
        if ws_host in ("0.0.0.0", "::", ""):
            ws_host = "127.0.0.1"
        ws_port = os.environ.get("WHATSAPP_WS_PORT") or "8766"
        env.setdefault("WS_URL", f"ws://{ws_host}:{ws_port}/?role=bridge")
        env.setdefault("WHATSAPP_GROUP", "PIXI")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        _PROC = subprocess.Popen(
            [node, str(script)],
            cwd=str(config.ROOT),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=flags,
        )
        log.info("WhatsApp bridge started (pid %s)", _PROC.pid)
        return True
    except Exception as exc:
        log.warning("could not start WhatsApp bridge: %s", exc)
        _PROC = None
        return False


async def _supervise() -> None:
    """Keep the bridge alive; adopt an already-connected external bridge."""
    # Give an already-running bridge a moment to reconnect to the WS server.
    await asyncio.sleep(0.8)
    while not _STOPPING:
        try:
            if whatsapp_ws_server.has_bridge():
                # A bridge (ours or an external one) is connected; make sure
                # our process didn't die silently while it was adopted.
                pass
            elif not is_running():
                await asyncio.to_thread(_spawn)
        except Exception as exc:
            log.debug("whatsapp bridge supervisor error: %s", exc)
        try:
            await asyncio.sleep(5.0)
        except asyncio.CancelledError:
            break


def start() -> None:
    """Start the supervisor task (idempotent)."""
    global _TASK, _STOPPING
    _STOPPING = False
    if _TASK is not None and not _TASK.done():
        return
    try:
        loop = asyncio.get_running_loop()
        _TASK = loop.create_task(_supervise())
    except RuntimeError:
        # No running loop (e.g. sync test): spawn directly.
        _spawn()


async def stop() -> None:
    """Stop the supervisor and terminate the bridge process tree."""
    global _TASK, _PROC, _STOPPING
    _STOPPING = True
    task, _TASK = _TASK, None
    if task is not None:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
    proc, _PROC = _PROC, None
    if proc is not None and proc.poll() is None:
        try:
            _kill_tree(proc.pid)
        except Exception:
            pass
        try:
            proc.wait(timeout=3)
        except Exception:
            pass
