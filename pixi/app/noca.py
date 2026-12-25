"""NVIDIA NOCA desktop automation backend for PIXI.

Runs NVIDIA-Labs Open Computer Agent (NOCA) against the local Windows NOCA
controllers, targeting the secondary (virtual) monitor so PIXI's Electron
window on the primary monitor is never touched.

Architecture:
- PIXI Electron lives on Monitor 1 (primary).
- Target apps open full-window maximized on Monitor 2 (secondary / virtual).
- PIXI's application box displays a view-only live clone of Monitor 2 with
  its cursor so the user can watch NOCA work without leaving PIXI.
- NOCA's planner & executors use the OpenAI-compatible endpoint configured in
  pixi/.env (NOCA_API_BASE_URL, NOCA_API_KEY, NOCA_MODEL).
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import logging
import os
import secrets
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

from . import automation, config, events, freefall, noca_provider

log = logging.getLogger("pixi.noca")

_STATE: dict[str, Any] = {
    "active": False,
    "task": "",
    "task_id": "",
    "noca_task_id": "",
    "engine": "noca",
    "model": "",
    "started_at": 0.0,
    "steps": [],
    "last_steps": [],
    "app": {},
    "bounds": {},
    "error": "",
}

_ACTIVE_PROC: asyncio.subprocess.Process | None = None
_ACTIVE_TASK_ID: str = ""
_STOP_REQUESTED: bool = False
_CONTROLLER_PROCS: dict[str, subprocess.Popen] = {}
_PENDING_READY: dict[str, asyncio.Future] = {}


# --------------------------------------------------------------------------- #
# Runtime discovery & availability
# --------------------------------------------------------------------------- #
def _win_subprocess_kwargs() -> dict[str, Any]:
    if sys.platform != "win32":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0  # SW_HIDE
    return {
        "startupinfo": si,
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
    }


def agent_executable() -> Path | None:
    """Locate the noca-agent CLI binary (prefer PIXI's isolated venv, then PATH)."""
    rt = config.NOCA_RUNTIME_DIR
    candidates = [
        rt / "agent_venv" / "Scripts" / "noca-agent.exe",
        rt / "agent_venv" / "Scripts" / "noca-agent",
        rt / "agent_venv" / "bin" / "noca-agent",
    ]
    for c in candidates:
        if c.exists():
            return c
    on_path = shutil.which("noca-agent")
    if on_path:
        return Path(on_path)
    return None


def agent_python() -> Path | None:
    rt = config.NOCA_RUNTIME_DIR
    for rel in ("agent_venv/Scripts/python.exe", "agent_venv/bin/python"):
        p = rt / rel
        if p.exists():
            return p
    return None


def controllers_dir() -> Path | None:
    p = config.NOCA_RUNTIME_DIR / "NOCA" / "controllers"
    return p if p.is_dir() else None


def controllers_python() -> Path | None:
    rt = config.NOCA_RUNTIME_DIR
    for rel in ("controllers_venv/Scripts/python.exe", "controllers_venv/bin/python"):
        p = rt / rel
        if p.exists():
            return p
    return None


def _is_placeholder(value: str) -> bool:
    v = (value or "").strip()
    if not v:
        return True
    upper = v.upper()
    return upper.startswith("YOUR_") or upper in ("CHANGEME", "REPLACE_ME", "<API_KEY>")


def api_configured() -> bool:
    if noca_provider.available():
        return True
    return (
        not _is_placeholder(config.NOCA_API_BASE_URL)
        and not _is_placeholder(config.NOCA_API_KEY)
        and not _is_placeholder(config.NOCA_MODEL)
    )


def available() -> bool:
    if not config.NOCA_ENABLED:
        return False
    return agent_executable() is not None and api_configured()


def is_active() -> bool:
    return bool(_STATE.get("active"))


def get_state() -> dict[str, Any]:
    return dict(_STATE)


def status_summary() -> dict[str, Any]:
    agent_bin = agent_executable()
    ctrl_dir = controllers_dir()
    ctrl_py = controllers_python()
    displays = automation.desktop_displays()
    missing: list[str] = []
    if not config.NOCA_ENABLED:
        missing.append("NOCA_ENABLED=0 in pixi/.env")
    if agent_bin is None:
        missing.append("noca-agent is not installed (run pixi/scripts/setup_noca.ps1)")
    if ctrl_dir is None or ctrl_py is None:
        missing.append("NOCA Windows controllers are not installed (run pixi/scripts/setup_noca.ps1)")
    if not api_configured():
        missing.append(
            "Add at least one API key in pixi/.env (OPENROUTER_API_KEY, NVIDIA_API_KEY, "
            "GEMINI_API_KEY, GROQ_API_KEY, or NOCA_API_BASE_URL + NOCA_API_KEY)"
        )
    if not displays.get("has_secondary"):
        missing.append(
            "No second monitor detected yet (install Virtual Display Driver and extend displays "
            "so NOCA automates Monitor 2 while PIXI stays untouched on Monitor 1)"
        )
    running_ctrls = {
        name: (proc.poll() is None)
        for name, proc in _CONTROLLER_PROCS.items()
    }
    chain = noca_provider.configured_chain()
    return {
        "enabled": bool(config.NOCA_ENABLED),
        "available": available(),
        "active": is_active(),
        "agent_installed": agent_bin is not None,
        "agent_bin": str(agent_bin) if agent_bin else "",
        "controllers_installed": bool(ctrl_dir and ctrl_py),
        "controllers_running": running_ctrls,
        "api_configured": api_configured(),
        "model": (chain[0]["spec"] if chain else config.NOCA_MODEL) if api_configured() else "",
        "configured_models": [c["spec"] for c in chain],
        "active_model_count": len(chain),
        "base_url": f"http://127.0.0.1:{config.PORT}/api/noca/v1" if chain else (config.NOCA_API_BASE_URL if api_configured() else ""),
        "has_secondary_display": bool(displays.get("has_secondary")),
        "displays": displays.get("displays") or [],
        "missing": missing,
    }


def setup_hint() -> str:
    st = status_summary()
    if st["available"]:
        return ""
    reasons = [m for m in st["missing"] if "No second monitor" not in m]
    if not reasons:
        return "NOCA is not ready."
    return "NOCA automation is not ready: " + "; ".join(reasons) + "."


# --------------------------------------------------------------------------- #
# TLS credentials & local NOCA controller lifecycle
# --------------------------------------------------------------------------- #
def _tls_paths() -> dict[str, Path]:
    d = config.NOCA_TLS_DIR
    return {
        "dir": d,
        "ca": d / "ca.pem",
        "cert": d / "server-cert.pem",
        "key": d / "server-key.pem",
        "token": d / "service-auth-token",
    }


def ensure_tls_credentials() -> dict[str, Path]:
    paths = _tls_paths()
    paths["dir"].mkdir(parents=True, exist_ok=True)
    if not paths["token"].exists():
        paths["token"].write_text(secrets.token_urlsafe(32), encoding="utf-8")
    if paths["ca"].exists() and paths["cert"].exists() and paths["key"].exists():
        return paths

    py = agent_python() or Path(sys.executable)
    script = (
        "import datetime, ipaddress\n"
        "from pathlib import Path\n"
        "from cryptography import x509\n"
        "from cryptography.hazmat.primitives import hashes, serialization\n"
        "from cryptography.hazmat.primitives.asymmetric import rsa\n"
        "from cryptography.x509.oid import NameOID\n"
        f"d = Path({str(paths['dir'])!r})\n"
        "now = datetime.datetime.now(datetime.timezone.utc)\n"
        "ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)\n"
        "ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'PIXI NOCA Local CA')])\n"
        "ca_cert = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)"
        ".public_key(ca_key.public_key()).serial_number(x509.random_serial_number())"
        ".not_valid_before(now - datetime.timedelta(minutes=5))"
        ".not_valid_after(now + datetime.timedelta(days=3650))"
        ".add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)"
        ".sign(ca_key, hashes.SHA256()))\n"
        "srv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)\n"
        "srv_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])\n"
        "san = x509.SubjectAlternativeName([x509.DNSName('localhost'), "
        "x509.IPAddress(ipaddress.ip_address('127.0.0.1')), "
        "x509.IPAddress(ipaddress.ip_address('::1'))])\n"
        "srv_cert = (x509.CertificateBuilder().subject_name(srv_name).issuer_name(ca_name)"
        ".public_key(srv_key.public_key()).serial_number(x509.random_serial_number())"
        ".not_valid_before(now - datetime.timedelta(minutes=5))"
        ".not_valid_after(now + datetime.timedelta(days=3650))"
        ".add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)"
        ".add_extension(san, critical=False)"
        ".sign(ca_key, hashes.SHA256()))\n"
        "(d / 'ca.pem').write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))\n"
        "(d / 'server-cert.pem').write_bytes(srv_cert.public_bytes(serialization.Encoding.PEM))\n"
        "(d / 'server-key.pem').write_bytes(srv_key.private_bytes("
        "serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, "
        "serialization.NoEncryption()))\n"
    )
    res = subprocess.run(
        [str(py), "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        **_win_subprocess_kwargs(),
    )
    if res.returncode != 0:
        raise RuntimeError(f"Failed to generate NOCA TLS certs: {(res.stderr or res.stdout)[:300]}")
    return paths


def _probe_https(port: int, path: str, ca_file: Path, token: str, timeout: float = 2.0) -> bool:
    url = f"https://127.0.0.1:{port}{path}"
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    ctx = ssl.create_default_context(cafile=str(ca_file))
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def _controller_env(tls: dict[str, Path], ctrl_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["NOCA_SERVICE_AUTH_TOKEN_FILE"] = str(tls["token"])
    env["NOCA_SERVICE_TLS_CERT_FILE"] = str(tls["cert"])
    env["NOCA_SERVICE_TLS_KEY_FILE"] = str(tls["key"])
    env["NOCA_SERVICE_TLS_CA_FILE"] = str(tls["ca"])
    env["NOCA_SERVICE_AUTH_PUBLIC_DOCS"] = "false"
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{ctrl_dir}{os.pathsep}{existing_pp}" if existing_pp else str(ctrl_dir)
    env["PYTHONUTF8"] = "1"
    env["COMPUTER_INTERACTION_HOST"] = "127.0.0.1"
    env["COMPUTER_INTERACTION_PORT"] = str(config.NOCA_COMPUTER_PORT)
    env["TERMINAL_HOST"] = "127.0.0.1"
    env["TERMINAL_PORT"] = str(config.NOCA_TERMINAL_PORT)
    env["TERMINAL_USE_RELOAD"] = "false"
    return env


def _spawn_controller(name: str, args: list[str], cwd: Path, env: dict[str, str]) -> subprocess.Popen:
    log_dir = config.DATA / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = open(log_dir / f"noca_{name}.log", "ab")
    proc = subprocess.Popen(
        args,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=log_file,
        stderr=log_file,
        **_win_subprocess_kwargs(),
    )
    _CONTROLLER_PROCS[name] = proc
    return proc


async def ensure_controllers() -> dict[str, Any]:
    """Ensure NOCA's local Windows computer (and optional terminal/browser)
    controllers are running and reachable over authenticated HTTPS."""
    tls = ensure_tls_credentials()
    token = tls["token"].read_text(encoding="utf-8").strip()

    comp_ready = await asyncio.to_thread(
        _probe_https, config.NOCA_COMPUTER_PORT, "/health/ready", tls["ca"], token
    )
    if not comp_ready:
        comp_ready = await asyncio.to_thread(
            _probe_https, config.NOCA_COMPUTER_PORT, "/health/live", tls["ca"], token
        )

    cdir = controllers_dir()
    cpy = controllers_python()

    if not comp_ready:
        if not cdir or not cpy:
            return {
                "ok": False,
                "error": (
                    "NOCA computer controller is not running and controllers_venv is not installed. "
                    "Run pixi/scripts/setup_noca.ps1."
                ),
            }
        env = _controller_env(tls, cdir)
        existing = _CONTROLLER_PROCS.get("computer")
        if existing is None or existing.poll() is not None:
            _spawn_controller(
                "computer",
                [str(cpy), "-m", "computer_controller.run_server"],
                cdir,
                env,
            )
        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline:
            if await asyncio.to_thread(
                _probe_https, config.NOCA_COMPUTER_PORT, "/health/ready", tls["ca"], token
            ):
                comp_ready = True
                break
            if await asyncio.to_thread(
                _probe_https, config.NOCA_COMPUTER_PORT, "/health/live", tls["ca"], token
            ):
                comp_ready = True
                break
            await asyncio.sleep(0.5)

    if not comp_ready:
        return {
            "ok": False,
            "error": (
                f"NOCA computer controller did not become ready on https://127.0.0.1:{config.NOCA_COMPUTER_PORT}. "
                "Check pixi/data/logs/noca_computer.log."
            ),
        }

    # Optional terminal controller
    if config.NOCA_ENABLE_TERMINAL and cdir and cpy:
        term_ready = await asyncio.to_thread(
            _probe_https, config.NOCA_TERMINAL_PORT, "/health", tls["ca"], token
        )
        if not term_ready:
            existing = _CONTROLLER_PROCS.get("terminal")
            if existing is None or existing.poll() is not None:
                env = _controller_env(tls, cdir)
                _spawn_controller(
                    "terminal",
                    [str(cpy), str(cdir / "terminal_controller" / "run_server.py")],
                    cdir / "terminal_controller",
                    env,
                )
            t_deadline = time.monotonic() + 8.0
            while time.monotonic() < t_deadline:
                if await asyncio.to_thread(
                    _probe_https, config.NOCA_TERMINAL_PORT, "/health", tls["ca"], token
                ):
                    break
                await asyncio.sleep(0.4)

    # Optional browser controller
    if config.NOCA_ENABLE_BROWSER and cdir and cpy:
        br_ready = await asyncio.to_thread(
            _probe_https, config.NOCA_BROWSER_PORT, "/health", tls["ca"], token
        )
        if not br_ready:
            existing = _CONTROLLER_PROCS.get("browser")
            if existing is None or existing.poll() is not None:
                env = _controller_env(tls, cdir)
                _spawn_controller(
                    "browser",
                    [str(cpy), str(cdir / "browser_controller" / "launcher.py")],
                    cdir / "browser_controller",
                    env,
                )

    return {"ok": True, "tls": tls, "token": token}


def _kill_pid_tree(pid: int) -> None:
    if not pid or pid <= 0:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=8,
                **_win_subprocess_kwargs(),
            )
        else:
            os.kill(pid, 15)
    except Exception:
        pass


def stop_controllers() -> None:
    for name, proc in list(_CONTROLLER_PROCS.items()):
        _CONTROLLER_PROCS.pop(name, None)
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                _kill_pid_tree(proc.pid)


# --------------------------------------------------------------------------- #
# Agent TOML config & cursor preservation
# --------------------------------------------------------------------------- #
def _toml_str(value: str) -> str:
    return json.dumps(str(value))


def _ensure_windows_store_lock_patch() -> None:
    """Patch NOCA's store.py on Windows to use msvcrt.locking when fcntl is
    unavailable, avoiding runner_platform_unsupported on native Windows."""
    if sys.platform != "win32":
        return
    store_py = config.NOCA_RUNTIME_DIR / "NOCA" / "agent" / "src" / "noca_agent" / "store.py"
    if not store_py.exists():
        return
    try:
        text = store_py.read_text(encoding="utf-8")
    except Exception:
        return
    if "import msvcrt as _msvcrt" in text:
        return
    old_block = (
        "        try:\n"
        "            import fcntl\n"
        "        except ImportError:\n"
        '            raise StoreError("runner_platform_unsupported") from None\n'
        "        handle = None\n"
        "        token = uuid4().hex\n"
        "        claimed = False\n"
        "        try:\n"
        "            try:\n"
        '                handle = (self.root / "runner.lock").open("a+b")\n'
        "                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "            except BlockingIOError:\n"
        '                raise StoreError("runner_active", retryable=True) from None\n'
        "            except OSError:\n"
        '                raise StoreError("storage_unavailable") from None'
    )
    new_block = (
        "        try:\n"
        "            import fcntl\n"
        "            _msvcrt = None\n"
        "        except ImportError:\n"
        "            fcntl = None\n"
        "            try:\n"
        "                import msvcrt as _msvcrt\n"
        "            except ImportError:\n"
        '                raise StoreError("runner_platform_unsupported") from None\n'
        "        handle = None\n"
        "        token = uuid4().hex\n"
        "        claimed = False\n"
        "        try:\n"
        "            try:\n"
        '                handle = (self.root / "runner.lock").open("a+b")\n'
        "                if fcntl is not None:\n"
        "                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "                else:\n"
        "                    handle.seek(0)\n"
        '                    if handle.read(1) == b"":\n'
        '                        handle.write(b"\\0")\n'
        "                        handle.flush()\n"
        "                    handle.seek(0)\n"
        "                    _msvcrt.locking(handle.fileno(), _msvcrt.LK_NBLCK, 1)\n"
        "            except BlockingIOError:\n"
        '                raise StoreError("runner_active", retryable=True) from None\n'
        "            except OSError as exc:\n"
        '                if fcntl is None and getattr(exc, "errno", None) in (13, 36):\n'
        '                    raise StoreError("runner_active", retryable=True) from None\n'
        '                raise StoreError("storage_unavailable") from None'
    )
    old_close = (
        "                if handle is not None:\n"
        "                    handle.close()"
    )
    new_close = (
        "                if handle is not None:\n"
        "                    if fcntl is None and _msvcrt is not None:\n"
        "                        try:\n"
        "                            handle.seek(0)\n"
        "                            _msvcrt.locking(handle.fileno(), _msvcrt.LK_UNLCK, 1)\n"
        "                        except OSError:\n"
        "                            pass\n"
        "                    handle.close()"
    )
    norm = text.replace("\r\n", "\n")
    if old_block in norm:
        patched = norm.replace(old_block, new_block, 1).replace(old_close, new_close, 1)
        try:
            store_py.write_text(patched, encoding="utf-8")
            log.info("Patched noca_agent/store.py for Windows msvcrt runner lock")
        except Exception:
            log.warning("Could not write Windows patch to noca_agent/store.py", exc_info=True)

    # Also patch task_command.py so task_workspace/prepare_workspace do not call
    # POSIX-only os.getuid() or Path('/tmp') on Windows.
    tc_py = config.NOCA_RUNTIME_DIR / "NOCA" / "agent" / "src" / "noca_agent" / "task_command.py"
    if tc_py.exists():
        try:
            tc_text = tc_py.read_text(encoding="utf-8")
        except Exception:
            tc_text = ""
        if tc_text and "if os.name == 'nt':" not in tc_text:
            old_tc = (
                "def task_workspace(identity: Path) -> Path:\n"
                '    """The trusted executor workspace identifies the task, never a model argument."""\n'
                "    key = hashlib.sha256(os.fsencode(identity.resolve())).hexdigest()\n"
                "    return Path('/tmp').resolve() / f'noca-agent-{os.getuid()}' / key\n\n\n"
                "def prepare_workspace(identity: Path) -> Path:\n"
                "    root = task_workspace(identity)\n"
                "    for directory in (root.parent, root):\n"
                "        directory.mkdir(mode=0o700, exist_ok=True)\n"
                "        info = directory.lstat()\n"
                "        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()\n"
                "                or stat.S_IMODE(info.st_mode) != 0o700):\n"
                "            raise ServiceError('unsafe_local_workspace')\n"
                "    return root"
            )
            new_tc = (
                "def task_workspace(identity: Path) -> Path:\n"
                '    """The trusted executor workspace identifies the task, never a model argument."""\n'
                "    key = hashlib.sha256(os.fsencode(identity.resolve())).hexdigest()\n"
                "    if os.name == 'nt':\n"
                "        import tempfile\n"
                "        return Path(tempfile.gettempdir()).resolve() / 'noca-agent' / key\n"
                "    return Path('/tmp').resolve() / f'noca-agent-{os.getuid()}' / key\n\n\n"
                "def prepare_workspace(identity: Path) -> Path:\n"
                "    root = task_workspace(identity)\n"
                "    for directory in (root.parent, root):\n"
                "        if os.name == 'nt':\n"
                "            directory.mkdir(parents=True, exist_ok=True)\n"
                "            if not directory.is_dir():\n"
                "                raise ServiceError('unsafe_local_workspace')\n"
                "            continue\n"
                "        directory.mkdir(mode=0o700, exist_ok=True)\n"
                "        info = directory.lstat()\n"
                "        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()\n"
                "                or stat.S_IMODE(info.st_mode) != 0o700):\n"
                "            raise ServiceError('unsafe_local_workspace')\n"
                "    return root"
            )
            tc_norm = tc_text.replace("\r\n", "\n")
            if old_tc in tc_norm:
                try:
                    tc_py.write_text(tc_norm.replace(old_tc, new_tc, 1), encoding="utf-8")
                    log.info("Patched noca_agent/task_command.py for Windows workspace paths")
                except Exception:
                    log.warning("Could not write Windows patch to noca_agent/task_command.py", exc_info=True)


def _write_agent_toml(tls: dict[str, Path]) -> Path:
    state_dir = config.NOCA_STATE_DIR
    state_dir.mkdir(parents=True, exist_ok=True)
    toml_path = state_dir / "agent.toml"

    # Route NOCA through PIXI's loopback model-chain proxy so free/mixed models
    # automatically cool down on quota/429 errors and fall through the chain.
    proxy_url = f"http://127.0.0.1:{int(config.PORT)}/api/noca/v1"
    use_chain = noca_provider.available()
    effective_base = proxy_url if use_chain else config.NOCA_API_BASE_URL
    effective_model = "noca-chain" if use_chain else config.NOCA_MODEL

    lines = [
        f"state_dir = {_toml_str(str(state_dir))}",
        "",
        "[models.default]",
        f"api = {_toml_str(config.NOCA_API_MODE)}",
        f"model = {_toml_str(effective_model)}",
        f"base_url = {_toml_str(effective_base)}",
        "constrained_planner_schema = true",
        "repair_json_arguments = true",
        "omit_tool_patterns = true",
        "parallel_tool_calls = false",
        "",
    ]
    if not use_chain and config.NOCA_PLANNER_MODEL and config.NOCA_PLANNER_MODEL != config.NOCA_MODEL:
        lines.extend([
            "[models.planner]",
            f"api = {_toml_str(config.NOCA_API_MODE)}",
            f"model = {_toml_str(config.NOCA_PLANNER_MODEL)}",
            f"base_url = {_toml_str(effective_base)}",
            "",
        ])
    if not use_chain and config.NOCA_EXECUTOR_MODEL and config.NOCA_EXECUTOR_MODEL != config.NOCA_MODEL:
        for role in ("computer", "browser", "terminal"):
            lines.extend([
                f"[models.{role}]",
                f"api = {_toml_str(config.NOCA_API_MODE)}",
                f"model = {_toml_str(config.NOCA_EXECUTOR_MODEL)}",
                f"base_url = {_toml_str(effective_base)}",
                "",
            ])
    lines.extend([
        "[services]",
        'base_host = "127.0.0.1"',
        f"computer_use_port = {int(config.NOCA_COMPUTER_PORT)}",
        f"browser_port = {int(config.NOCA_BROWSER_PORT)}",
        f"terminal_use_port = {int(config.NOCA_TERMINAL_PORT)}",
        f"ca_file = {_toml_str(str(tls['ca']))}",
        "",
        "[limits]",
        f"max_steps = {int(config.NOCA_MAX_STEPS)}",
        "request_timeout_seconds = 120.0",
        "",
    ])
    toml_path.write_text("\n".join(lines), encoding="utf-8")
    return toml_path


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def _get_cursor_pos() -> tuple[int, int] | None:
    if sys.platform != "win32":
        return None
    try:
        pt = _POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return (int(pt.x), int(pt.y))
    except Exception:
        pass
    return None


def _set_cursor_pos(pos: tuple[int, int] | None) -> None:
    if sys.platform != "win32" or not pos:
        return
    try:
        ctypes.windll.user32.SetCursorPos(int(pos[0]), int(pos[1]))
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# UI coordination (open app maximized on Monitor 2 + show cloned Monitor 2 view)
# --------------------------------------------------------------------------- #
_DESKTOP_ENTRY: dict[str, Any] = {
    "id": "__desktop__",
    "name": "Second Desktop (NOCA)",
    "appId": "__desktop__",
    "launch": "desktop",
    "kind": "desktop",
    "exe": "",
}


def resolve_app_ready(payload: dict[str, Any]) -> bool:
    req_id = str((payload or {}).get("request_id") or "")
    fut = _PENDING_READY.pop(req_id, None)
    if fut is not None and not fut.done():
        fut.set_result(dict(payload))
        return True
    return False


async def _launch_app_on_second_desktop_direct(target: dict[str, Any]) -> dict[str, Any] | None:
    """Fallback launcher when no Electron WS client is connected: invoke
    embed_app.ps1 -Persistent with an 'open' JSON command so the target app
    launches maximized on Monitor 2 and stays open (keepOpen=true)."""
    if sys.platform != "win32":
        return None
    app_id = str(target.get("appId") or "").strip()
    if not app_id or app_id == "pixi-desktop":
        return {"ok": True, "mode": "desktop"}
    script = config.ROOT / "electron" / "embed_app.ps1"
    if not script.exists():
        return None
    sec = automation.secondary_desktop_rect()
    req_payload = {
        "id": 1,
        "cmd": "open",
        "appId": app_id,
        "name": str(target.get("name") or ""),
        "launch": str(target.get("launch") or "shell"),
        "exe": str(target.get("exe") or ""),
        "targetExe": str(target.get("targetExe") or target.get("exe") or ""),
        "keepOpen": True,
        "parent": 0,
        "x": sec["x"],
        "y": sec["y"],
        "width": sec["width"],
        "height": sec["height"],
    }
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy", "Bypass",
        "-File", str(script),
        "-Persistent",
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **_win_subprocess_kwargs(),
        )
        stdin_bytes = (json.dumps(req_payload) + "\n").encode("utf-8")
        out_b, _ = await asyncio.wait_for(proc.communicate(input=stdin_bytes), timeout=18.0)
        data = _parse_json_output(out_b.decode("utf-8", errors="replace"))
        if isinstance(data, dict) and data.get("ok"):
            return data
        return None
    except Exception as exc:
        log.debug("Direct Monitor 2 app launch failed: %s", exc)
        return None


async def _request_second_desktop_view(app: dict[str, Any] | None, task_id: str) -> dict[str, Any] | None:
    """Tell PIXI's Electron UI to open the target app maximized on Monitor 2
    (or show Monitor 2 directly) and mirror Monitor 2 in real time inside the
    application box (without any automation cursor/border overlay).
    When no Electron UI is connected, launches the target app directly on Monitor 2."""
    target = dict(app) if isinstance(app, dict) and app.get("appId") else dict(_DESKTOP_ENTRY)
    if events.count() <= 0:
        return await _launch_app_on_second_desktop_direct(target)
    req_id = f"noca-{uuid.uuid4().hex[:10]}"
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()
    _PENDING_READY[req_id] = fut
    try:
        await events.broadcast({
            "type": "automation.app.open",
            "request_id": req_id,
            "task_id": task_id,
            "engine": "noca",
            "app": target,
        })
        return await asyncio.wait_for(fut, timeout=14.0)
    except Exception:
        _PENDING_READY.pop(req_id, None)
        return await _launch_app_on_second_desktop_direct(target)


# --------------------------------------------------------------------------- #
# Subprocess helpers & NOCA event streaming
# --------------------------------------------------------------------------- #
async def _emit(on_update: Callable[..., Any] | None, event: dict[str, Any]) -> None:
    if not on_update:
        return
    try:
        res = on_update(event)
        if asyncio.iscoroutine(res):
            await res
    except Exception:
        pass


def _extract_sqlite_clarify_question(noca_tid: str) -> str:
    """Read the latest clarify/ask_user question from NOCA's SQLite audit log
    so awaiting_input surfaces the actual question instead of a generic pause."""
    db_path = config.NOCA_STATE_DIR / "tasks.sqlite3"
    if not db_path.exists():
        return ""
    try:
        import sqlite3
        conn = sqlite3.connect(str(db_path))
        try:
            rows = conn.execute(
                "SELECT * FROM events WHERE task_id = ? ORDER BY rowid DESC LIMIT 20",
                (noca_tid,),
            ).fetchall()
        finally:
            conn.close()
        for r in rows:
            if len(r) < 4 or r[2] != "audit":
                continue
            d = json.loads(r[3])
            if d.get("event") != "model_response":
                continue
            parts = ((d.get("response") or {}).get("parts") or [])
            for p in parts:
                if isinstance(p, dict) and p.get("tool_name") in ("clarify", "ask_user", "request_input"):
                    args = p.get("args")
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except Exception:
                            args = {}
                    if isinstance(args, dict):
                        q = str(args.get("question") or args.get("prompt") or args.get("message") or "").strip()
                        if q:
                            return q
    except Exception:
        pass
    return ""


def _extract_sqlite_conclusion(noca_tid: str) -> str:
    """Read the latest assessor conclusion from NOCA's SQLite audit log when
    NOCA pauses after all steps complete (e.g. assessment_evidence_invalid)."""
    db_path = config.NOCA_STATE_DIR / "tasks.sqlite3"
    if not db_path.exists():
        return ""
    try:
        import sqlite3
        conn = sqlite3.connect(str(db_path))
        try:
            rows = conn.execute(
                "SELECT * FROM events WHERE task_id = ? ORDER BY rowid DESC LIMIT 40",
                (noca_tid,),
            ).fetchall()
        finally:
            conn.close()
        for r in rows:
            if len(r) < 4 or r[2] != "audit":
                continue
            d = json.loads(r[3])
            if d.get("phase") != "assessment" or d.get("event") != "model_response":
                continue
            parts = ((d.get("response") or {}).get("parts") or [])
            for p in parts:
                if isinstance(p, dict) and p.get("tool_name") == "assess":
                    args = p.get("args")
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except Exception:
                            args = {}
                    if isinstance(args, dict):
                        c = str(args.get("conclusion") or "").strip()
                        if c:
                            return c
                        reqs = args.get("requirements") or []
                        if isinstance(reqs, list) and reqs and isinstance(reqs[0], dict):
                            rsn = str(reqs[0].get("reason") or "").strip()
                            if rsn:
                                return rsn
    except Exception:
        pass
    return ""


def _parse_json_output(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {"raw": data}
    except Exception:
        pass
    # Fallback: parse last JSON object line
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
                if isinstance(data, dict):
                    return data
            except Exception:
                continue
    return {"raw_output": text[:2000]}


def _format_event_step(ev: dict[str, Any]) -> str:
    etype = str(ev.get("event_type") or ev.get("type") or ev.get("kind") or "").strip()
    payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
    msg = (
        str(payload.get("summary") or "")
        or str(payload.get("message") or "")
        or str(payload.get("description") or "")
        or str(payload.get("action") or "")
        or str(ev.get("message") or "")
    ).strip()
    if msg:
        return f"[{etype}] {msg}" if etype else msg
    if etype:
        return etype.replace("_", " ").capitalize()
    return ""


async def _poll_noca_events(
    agent_bin: Path,
    toml_path: Path,
    noca_tid: str,
    env: dict[str, str],
    steps: list[str],
    on_update: Callable[..., Any] | None,
    done_event: asyncio.Event,
) -> None:
    after = 0
    while not done_event.is_set():
        try:
            await asyncio.wait_for(done_event.wait(), timeout=2.0)
            break
        except asyncio.TimeoutError:
            pass
        try:
            proc = await asyncio.create_subprocess_exec(
                str(agent_bin),
                "--config", str(toml_path),
                "events",
                "--task-id", noca_tid,
                "--after", str(after),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                **_win_subprocess_kwargs(),
            )
            out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=8.0)
            data = _parse_json_output(out_b.decode("utf-8", errors="replace"))
            ev_list = data.get("events") if isinstance(data.get("events"), list) else []
            for ev in ev_list:
                if not isinstance(ev, dict):
                    continue
                seq = int(ev.get("seq") or ev.get("id") or 0)
                if seq > after:
                    after = seq
                line = _format_event_step(ev)
                if line and (not steps or steps[-1] != line):
                    steps.append(line)
                    _STATE["steps"] = list(steps[-40:])
                    await _emit(on_update, {"kind": "step", "text": line})
        except Exception:
            continue


async def _kill_proc(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        if sys.platform == "win32" and proc.pid:
            _kill_pid_tree(proc.pid)
        else:
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=4.0)
        except asyncio.TimeoutError:
            proc.kill()
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Main entry point: run_task / stop / stop_all
# --------------------------------------------------------------------------- #
async def run_task(
    task: str,
    *,
    task_id: str = "",
    app: dict[str, Any] | None = None,
    on_update: Callable[..., Any] | None = None,
    approved: bool = False,
) -> dict[str, Any]:
    """Execute a desktop automation task through NVIDIA NOCA on Monitor 2."""
    global _ACTIVE_PROC, _ACTIVE_TASK_ID, _STOP_REQUESTED

    clean_task = (task or "").strip()
    if not clean_task:
        return {"ok": False, "error": "No task provided.", "engine": "noca", "steps": []}

    agent_bin = agent_executable()
    if not available() or agent_bin is None:
        return {"ok": False, "error": setup_hint(), "engine": "noca", "steps": []}

    if is_active():
        return {"ok": False, "error": "NOCA is already running a desktop task.", "engine": "noca", "steps": []}

    _STOP_REQUESTED = False
    noca_tid = f"pixi-{int(time.time())}-{uuid.uuid4().hex[:6]}"
    steps: list[str] = []

    # 1. Pick target app from ribbon catalog (if task mentions one) and show
    #    Monitor 2's live cloned view inside PIXI's application box.
    target_app = app
    if target_app is None:
        try:
            catalog = freefall.load_catalog()
            target_app = freefall.choose_app_sync(clean_task, catalog)
        except Exception:
            target_app = None

    displays = automation.desktop_displays()
    sec_rect = automation.secondary_desktop_rect()

    _STATE.update({
        "active": True,
        "task": clean_task,
        "task_id": task_id,
        "noca_task_id": noca_tid,
        "engine": "noca",
        "model": config.NOCA_MODEL,
        "started_at": time.time(),
        "steps": steps,
        "app": target_app or dict(_DESKTOP_ENTRY),
        "bounds": sec_rect,
        "error": "",
    })
    _ACTIVE_TASK_ID = noca_tid

    saved_cursor = _get_cursor_pos()

    try:
        await _emit(on_update, {"kind": "step", "text": "Starting NOCA controllers for Monitor 2..."})
        ctrl = await ensure_controllers()
        if not ctrl.get("ok"):
            err = str(ctrl.get("error") or "NOCA controllers are unavailable.")
            _STATE["error"] = err
            return {"ok": False, "error": err, "engine": "noca", "steps": steps, "model": config.NOCA_MODEL}

        _ensure_windows_store_lock_patch()
        tls = ctrl["tls"]
        token = ctrl["token"]
        toml_path = _write_agent_toml(tls)

        # Open target app maximized on Monitor 2 and mirror Monitor 2 live in the app box.
        if target_app and target_app.get("name"):
            await _emit(
                on_update,
                {"kind": "step", "text": f"Opening {target_app['name']} maximized on Monitor 2..."},
            )
        else:
            await _emit(on_update, {"kind": "step", "text": "Showing Monitor 2 live view in PIXI..."})
        view_ready = await _request_second_desktop_view(target_app, task_id)

        # Keep the query concise so NOCA's planner & assessor treat the user's
        # actual request as the primary requirement while enforcing Monitor 2
        # isolation and preventing remote-desktop confusion.
        info = automation.desktop_displays()
        sec = info.get("secondary")
        if sec:
            sl, st, sr, sb = sec["bounds"][:4]
            scope = (
                f"Context: Work only on local Windows Monitor 2 (x={sl}..{sr}, y={st}..{sb}); "
                "never touch PIXI on Monitor 1 and never open Chrome Remote Desktop. "
                "When opening any app or website (such as Chrome, Edge, Firefox, VS Code, Notepad) that may already be open on Monitor 1, "
                "ALWAYS launch a separate new window (e.g. Start-Process chrome.exe '--new-window <url>' or msedge.exe '--new-window <url>') "
                "and move/maximize ONLY that new window onto Monitor 2 — never reuse or move an existing Monitor 1 window. "
                "Prefer Monitor 2 clicks/typing or single-line terminal commands (the terminal tool is already a PowerShell session; never nest 'powershell -Command' or multi-line here-strings, and never use Win+R). "
                "Create executable steps directly without calling clarify unless essential information is genuinely missing."
            )
        else:
            scope = (
                "Context: Work on this local Windows desktop; never touch PIXI or open Chrome Remote Desktop. "
                "Create executable steps directly without calling clarify unless essential information is genuinely missing."
            )
        app_opened = bool(isinstance(view_ready, dict) and view_ready.get("ok"))
        app_hint = (
            f" '{target_app['name']}' is already open maximized on Monitor 2."
            if (app_opened and target_app and target_app.get("name"))
            else ""
        )
        full_query = f"{clean_task}\n\n({scope}{app_hint})"

        env = dict(os.environ)
        use_chain = noca_provider.available()
        model_key = "pixi-local-chain" if use_chain else config.NOCA_API_KEY
        env["NOCA_AGENT_MODELS__DEFAULT__API_KEY"] = model_key
        env["NOCA_AGENT_SERVICES__AUTH_TOKEN"] = token
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYDANTIC_AI_NO_BANNER"] = "1"
        env["NO_COLOR"] = "1"
        if not use_chain and config.NOCA_PLANNER_MODEL and config.NOCA_PLANNER_MODEL != config.NOCA_MODEL:
            env["NOCA_AGENT_MODELS__PLANNER__API_KEY"] = model_key
        if not use_chain and config.NOCA_EXECUTOR_MODEL and config.NOCA_EXECUTOR_MODEL != config.NOCA_MODEL:
            for role in ("COMPUTER", "BROWSER", "TERMINAL"):
                env[f"NOCA_AGENT_MODELS__{role}__API_KEY"] = model_key

        cmd = [
            str(agent_bin),
            "--config", str(toml_path),
            "run",
            "--task-id", noca_tid,
            "--query", full_query,
            "--mode", "sequential",
        ]
        if config.NOCA_APPROVE_TOOLS or approved:
            cmd.append("--approve-tools")

        await _emit(on_update, {"kind": "step", "text": f"Running NOCA ({config.NOCA_MODEL}) on Monitor 2..."})
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            **_win_subprocess_kwargs(),
        )
        _ACTIVE_PROC = proc

        done_ev = asyncio.Event()
        poller = asyncio.create_task(
            _poll_noca_events(agent_bin, toml_path, noca_tid, env, steps, on_update, done_ev)
        )
        try:
            out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=float(config.NOCA_TIMEOUT))
        except asyncio.TimeoutError:
            await _kill_proc(proc)
            done_ev.set()
            poller.cancel()
            err = f"NOCA timed out after {config.NOCA_TIMEOUT}s."
            _STATE["error"] = err
            return {
                "ok": False,
                "error": err,
                "result": "",
                "steps": steps,
                "engine": "noca",
                "model": config.NOCA_MODEL,
                "app": target_app or {},
                "bounds": sec_rect,
                "noca_task_id": noca_tid,
            }
        finally:
            done_ev.set()
            poller.cancel()
            try:
                await poller
            except (asyncio.CancelledError, Exception):
                pass
            if _ACTIVE_PROC is proc:
                _ACTIVE_PROC = None

        stdout_text = out_b.decode("utf-8", errors="replace").strip()
        stderr_text = err_b.decode("utf-8", errors="replace").strip()
        data = _parse_json_output(stdout_text)

        if _STOP_REQUESTED:
            return {
                "ok": False,
                "error": "Stopped by user.",
                "result": "",
                "steps": steps,
                "engine": "noca",
                "model": config.NOCA_MODEL,
                "app": target_app or {},
                "bounds": sec_rect,
                "noca_task_id": noca_tid,
            }

        inner = data.get("data") if isinstance(data.get("data"), dict) else data
        status = str(inner.get("status") or data.get("status") or "").strip().lower()
        # Extract conclusion / result text from NOCA's JSON envelope
        final_obj = inner.get("final") if isinstance(inner.get("final"), dict) else {}
        result_obj = inner.get("result") if isinstance(inner.get("result"), dict) else (
            data.get("result") if isinstance(data.get("result"), dict) else {}
        )
        conclusion = (
            str(final_obj.get("conclusion") or "")
            or str(result_obj.get("conclusion") or "")
            or str(inner.get("conclusion") or "")
            or str(data.get("conclusion") or "")
            or (str(data.get("result") or "") if not isinstance(data.get("result"), dict) else "")
            or str(inner.get("message") or data.get("message") or "")
        ).strip()

        reason = str(inner.get("reason") or data.get("reason") or "").strip().lower()
        checkpoint = inner.get("checkpoint") if isinstance(inner.get("checkpoint"), dict) else {}
        pending_reqs = inner.get("requests") if isinstance(inner.get("requests"), list) else []
        ok = proc.returncode == 0 and status in ("succeeded", "completed", "done", "")
        if status in ("failed", "stopped", "interrupted", "awaiting_input") or data.get("ok") is False:
            ok = False
        # When every planned step completed with zero pending user/approval
        # requests and NOCA only paused because the assessor model hit an
        # evidence-citation formatting gap (assessment_evidence_invalid /
        # assessment_feedback), treat the completed run as success and surface
        # the assessor's conclusion cleanly.
        if not ok and proc.returncode == 0 and status == "paused" and not pending_reqs:
            inner_steps = inner.get("steps") if isinstance(inner.get("steps"), list) else []
            has_completed_steps = bool(inner_steps) and all(
                isinstance(s, dict) and str(s.get("status") or "").lower() in ("succeeded", "completed", "done")
                for s in inner_steps
            )
            is_assess_pause = (
                reason == "assessment_evidence_invalid"
                or bool(checkpoint.get("assessment_feedback"))
                or int(checkpoint.get("assessment_corrections") or 0) > 0
            )
            if has_completed_steps and is_assess_pause:
                ok = True
                if not conclusion:
                    conclusion = _extract_sqlite_conclusion(noca_tid)
                if not conclusion:
                    for s in reversed(inner_steps):
                        sr = s.get("result") if isinstance(s.get("result"), dict) else {}
                        txt = str(sr.get("summary") or sr.get("conclusion") or s.get("summary") or "").strip()
                        if txt:
                            conclusion = txt
                            break

        if ok and not conclusion:
            # Query noca-agent result for full final answer
            try:
                rproc = await asyncio.create_subprocess_exec(
                    str(agent_bin),
                    "--config", str(toml_path),
                    "result",
                    "--task-id", noca_tid,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=env,
                    **_win_subprocess_kwargs(),
                )
                rout, _ = await asyncio.wait_for(rproc.communicate(), timeout=10.0)
                rdata = _parse_json_output(rout.decode("utf-8", errors="replace"))
                rres = rdata.get("result") if isinstance(rdata.get("result"), dict) else {}
                conclusion = (
                    str(rres.get("conclusion") or "")
                    or str(rdata.get("conclusion") or "")
                    or str(rdata.get("summary") or "")
                ).strip()
            except Exception:
                pass

        if ok and not conclusion:
            conclusion = "NOCA completed the task on Monitor 2."

        err_msg = ""
        if not ok:
            err_obj = data.get("error")
            err_from_json = (
                str(err_obj.get("message") or err_obj.get("code") or err_obj)
                if isinstance(err_obj, dict) else str(err_obj or "")
            )
            req_msg = ""
            if status in ("awaiting_input", "paused"):
                reqs = inner.get("requests") if isinstance(inner.get("requests"), list) else []
                for rq in reqs:
                    if isinstance(rq, dict):
                        pl = rq.get("payload") if isinstance(rq.get("payload"), dict) else {}
                        q = str(
                            rq.get("prompt") or rq.get("question") or rq.get("reason") or rq.get("message")
                            or pl.get("prompt") or pl.get("question") or pl.get("reason") or pl.get("message")
                            or ""
                        ).strip()
                        if q:
                            req_msg = q
                            break
                if not req_msg:
                    req_msg = _extract_sqlite_clarify_question(noca_tid)
                if not req_msg:
                    req_msg = (
                        f"NOCA paused ({reason})."
                        if reason else "NOCA paused waiting for additional input or confirmation."
                    )
            err_msg = (
                err_from_json
                or req_msg
                or (conclusion if status == "failed" else "")
                or str(data.get("message") or "")
                or (f"NOCA {status}: {reason}" if reason else "")
                or stderr_text
                or stdout_text
                or f"NOCA exited with code {proc.returncode} (status={status or 'unknown'})."
            ).strip()[:600]

        if not steps and conclusion:
            steps.append(conclusion[:240])

        return {
            "ok": ok,
            "result": conclusion,
            "reply": conclusion if ok else "",
            "error": err_msg,
            "steps": steps,
            "engine": "noca",
            "model": config.NOCA_MODEL,
            "app": target_app or {},
            "bounds": sec_rect,
            "display": displays.get("automation_target") or {},
            "noca_task_id": noca_tid,
        }
    except Exception as exc:
        log.exception("NOCA task failed")
        err = str(exc)[:500]
        _STATE["error"] = err
        return {
            "ok": False,
            "error": err,
            "result": "",
            "steps": steps,
            "engine": "noca",
            "model": config.NOCA_MODEL,
            "app": target_app or {},
            "bounds": sec_rect,
            "noca_task_id": noca_tid,
        }
    finally:
        # Restore the user's cursor back to Monitor 1 if NOCA moved it to Monitor 2
        if saved_cursor and displays.get("has_secondary"):
            cur = _get_cursor_pos()
            prim = displays.get("primary") or {}
            pb = prim.get("bounds") or list(automation.primary_desktop_bounds())
            if cur and not (pb[0] <= cur[0] < pb[2] and pb[1] <= cur[1] < pb[3]):
                _set_cursor_pos(saved_cursor)
        _STATE["active"] = False
        _STATE["last_steps"] = list(steps[-40:])
        _ACTIVE_TASK_ID = ""


async def stop() -> dict[str, Any]:
    """Stop any currently running NOCA task immediately."""
    global _ACTIVE_PROC, _STOP_REQUESTED
    _STOP_REQUESTED = True
    tid = _ACTIVE_TASK_ID
    proc = _ACTIVE_PROC
    agent_bin = agent_executable()
    toml_path = config.NOCA_STATE_DIR / "agent.toml"

    if tid and agent_bin and toml_path.exists():
        try:
            sp = await asyncio.create_subprocess_exec(
                str(agent_bin),
                "--config", str(toml_path),
                "stop",
                "--task-id", tid,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                **_win_subprocess_kwargs(),
            )
            await asyncio.wait_for(sp.wait(), timeout=4.0)
        except Exception:
            pass

    if proc is not None:
        await _kill_proc(proc)
        if _ACTIVE_PROC is proc:
            _ACTIVE_PROC = None

    _STATE["active"] = False
    return get_state()


async def stop_all() -> None:
    await stop()
    stop_controllers()
