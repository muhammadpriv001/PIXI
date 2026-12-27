"""Docker runtime manager for the Decepticon stack.

Design goals:
* Track Decepticon ``main`` with one-step rollback to the previously running
  commit.
* Lightweight compose: keep only postgres, neo4j, sandbox, the OpenShell
  gateway (required by current Decepticon main: without it the quantum server
  falls back to an in-memory state backend with no bash/web tools) and the
  langgraph (quantum-agent) server.  LiteLLM is replaced by a tiny TCP bridge
  container named ``litellm`` that forwards to PIXI's loopback
  OpenAI-compatible proxy (``/api/decepticon/v1``), so the stack reuses PIXI's
  existing provider chain and never needs a second credential silo.  Skillogy,
  C2, Blue and the CLI are dropped.
* Target-blind isolation: the ONLY host directory mounted into the sandbox and
  langgraph containers is the dedicated ``decepticon_runtime/workspace`` folder
  containing engagement folders.  PIXI's source, .env, database, models and
  user files are never mounted.
* Every function degrades cleanly when Docker is unavailable (returns a
  structured error instead of raising, except pure helpers like compose
  generation used by tests).
"""
from __future__ import annotations

import asyncio
import copy
import ipaddress
import json
import os
import re
import secrets
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

from . import paths

REPO_URL = "https://github.com/BitterSecurity/Decepticon.git"
STACK_NAME = "decepticon-pixi"
KEEP_SERVICES = (
    "postgres", "quantum-db-init", "neo4j", "sandbox",
    "openshell-gateway-init", "openshell-gateway",
    "langgraph",
)
OPENSHELL_GATEWAY_TAG = "0.1.12"
PUBLIC_WEB_IMAGE = "decepticon-public-web:local"
SANDBOX_BASE_IMAGE = "ghcr.io/bittersecurity/decepticon-sandbox:latest"
SANDBOX_IMAGE = "decepticon-sandbox-pixi:latest"
KEEP_VOLUMES = ("langgraph_data", "postgres_data", "neo4j_data", "neo4j_logs")
KEEP_NETWORKS = ("decepticon-net", "sandbox-net")
SOCAT_IMAGE = "alpine/socat:1.8.0.0"
LLM_BRIDGE_PORT = 4000

_PLACEHOLDER_RE = re.compile(r"(your[-_].*(key|here|token)|placeholder|changeme|^<.*>$)", re.I)


def _looks_real(value: str) -> bool:
    v = str(value or "").strip()
    return bool(v) and len(v) >= 8 and not _PLACEHOLDER_RE.search(v)


def _load_yaml():
    try:
        import yaml  # type: ignore
        return yaml
    except Exception as exc:  # pragma: no cover - depends on environment
        raise RuntimeError("PyYAML is required to build the Decepticon compose file") from exc


def _docker_env() -> dict[str, str]:
    env = dict(os.environ)
    extra = [r"C:\Program Files\Docker\Docker\resources\bin", r"C:\Program Files\Docker\Docker\resources\cli-plugins"]
    path = env.get("PATH", "")
    for p in extra:
        if p and p not in path and os.path.isdir(p):
            path = p + os.pathsep + path
    env["PATH"] = path
    return env


def _run_subprocess(args: list[str], *, cwd: Path | None = None, input_text: str | None = None,
                    timeout: float = 120.0) -> dict[str, Any]:
    try:
        proc = subprocess.run(
            args,
            cwd=str(cwd) if cwd else None,
            input=input_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env=_docker_env(),
        )
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": (proc.stdout or "").strip(),
            "stderr": (proc.stderr or "").strip(),
        }
    except FileNotFoundError:
        return {"ok": False, "returncode": 127, "stdout": "", "stderr": "executable not found"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": -1, "stdout": "", "stderr": f"timed out after {timeout:.0f}s"}
    except Exception as exc:
        return {"ok": False, "returncode": -1, "stdout": "", "stderr": str(exc)}


def docker_executable() -> str:
    found = shutil.which("docker")
    if found:
        return found
    # Windows Docker Desktop default locations (PATH may be stale in long-lived processes).
    for cand in (
        os.path.expandvars(r"%ProgramFiles%\Docker\Docker\resources\bin\docker.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Docker\Docker\resources\bin\docker.exe"),
        r"C:\Program Files\Docker\Docker\resources\bin\docker.exe",
    ):
        if cand and os.path.isfile(cand):
            return cand
    return ""


def docker_available() -> bool:
    """True when a Docker CLI exists and its daemon responds."""
    exe = docker_executable()
    if not exe:
        return False
    res = _run_subprocess([exe, "info", "--format", "{{.ServerVersion}}"], timeout=8)
    return bool(res.get("ok"))


def setup_hint() -> str:
    if not docker_executable():
        return "Docker is not installed or not in PATH. Install Docker Desktop, then retry."
    return "The Docker daemon is not running. Start Docker Desktop, then retry."


# --------------------------------------------------------------------------- #
# Git tracking (main + rollback)
# --------------------------------------------------------------------------- #
def _state() -> dict[str, Any]:
    try:
        data = json.loads(paths.state_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(state: dict[str, Any]) -> None:
    paths.ensure_dirs()
    paths.state_file().write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


def _git(args: list[str], cwd: Path, timeout: float = 180.0) -> dict[str, Any]:
    git = shutil.which("git")
    if not git:
        return {"ok": False, "returncode": 127, "stdout": "", "stderr": "git is not installed or not in PATH"}
    return _run_subprocess([git, *args], cwd=cwd, timeout=timeout)


def repo_commit() -> str:
    repo = paths.repo_dir()
    if not (repo / ".git").exists():
        return ""
    res = _git(["rev-parse", "HEAD"], repo, timeout=20)
    return res["stdout"] if res.get("ok") else ""


def clone_or_update(*, update: bool = False) -> dict[str, Any]:
    """Clone Decepticon (main) or fetch + reset to origin/main, saving rollback point."""
    paths.ensure_dirs()
    repo = paths.repo_dir()
    state = _state()
    if not (repo / ".git").exists():
        if repo.exists() and any(repo.iterdir()):
            return {"ok": False, "error": f"{repo} exists but is not a git checkout; remove it and retry"}
        res = _git(["clone", "--branch", "main", "--single-branch", REPO_URL, str(repo)], paths.runtime_root(), timeout=600)
        if not res.get("ok"):
            return {"ok": False, "error": f"git clone failed: {res.get('stderr') or res.get('stdout')}"}
        commit = repo_commit()
        state.update({"current_commit": commit, "previous_commit": state.get("previous_commit", ""),
                      "updated_at": int(time.time())})
        _save_state(state)
        return {"ok": True, "cloned": True, "commit": commit, "repo": str(repo)}
    if not update:
        commit = repo_commit()
        return {"ok": True, "cloned": False, "commit": commit, "repo": str(repo)}
    before = repo_commit()
    fetch = _git(["fetch", "origin", "main"], repo, timeout=600)
    if not fetch.get("ok"):
        return {"ok": False, "error": f"git fetch failed: {fetch.get('stderr') or fetch.get('stdout')}",
                "commit": before}
    reset = _git(["reset", "--hard", "origin/main"], repo, timeout=180)
    if not reset.get("ok"):
        return {"ok": False, "error": f"git reset failed: {reset.get('stderr') or reset.get('stdout')}",
                "commit": before}
    after = repo_commit()
    if before and after and before != after:
        state["previous_commit"] = before
    state["current_commit"] = after
    state["updated_at"] = int(time.time())
    _save_state(state)
    return {"ok": True, "updated": before != after, "previous_commit": state.get("previous_commit", ""),
            "commit": after, "repo": str(repo)}


def rollback() -> dict[str, Any]:
    """Return the checkout to the commit recorded before the last update."""
    repo = paths.repo_dir()
    state = _state()
    prev = str(state.get("previous_commit") or "").strip()
    if not (repo / ".git").exists():
        return {"ok": False, "error": "Decepticon repo is not cloned yet"}
    if not prev:
        return {"ok": False, "error": "No previous commit recorded for rollback"}
    cur = repo_commit()
    res = _git(["checkout", "--detach", prev], repo, timeout=120)
    if not res.get("ok"):
        return {"ok": False, "error": f"git checkout failed: {res.get('stderr') or res.get('stdout')}"}
    state.update({"current_commit": prev, "previous_commit": cur, "updated_at": int(time.time()),
                  "rolled_back_from": cur})
    _save_state(state)
    # Regenerate compose from the rolled-back tree.
    try:
        write_compose()
    except Exception:
        pass
    return {"ok": True, "commit": prev, "rolled_back_from": cur}


# --------------------------------------------------------------------------- #
# Secrets / env / compose generation
# --------------------------------------------------------------------------- #
def ensure_token() -> str:
    paths.ensure_dirs()
    tf = paths.token_file()
    if tf.exists():
        tok = tf.read_text(encoding="utf-8", errors="replace").strip()
        if tok:
            return tok
    tok = "pixi-dc-" + secrets.token_urlsafe(32)
    tf.write_text(tok + "\n", encoding="utf-8")
    try:
        os.chmod(tf, 0o600)
    except Exception:
        pass
    return tok


def _read_env_file() -> dict[str, str]:
    out: dict[str, str] = {}
    p = paths.env_file()
    if not p.exists():
        return out
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _env_line(key: str, value: str) -> str:
    v = str(value).replace("\r", "").replace("\n", "").strip()
    if re.search(r"[\s#\"']", v):
        v = '"' + v.replace('"', '\\"') + '"'
    return f"{key}={v}"


def _write_openshell_gateway_toml() -> Path | None:
    """Render the OpenShell gateway config with local loopback opt-in.

    The shipped static TOML keeps authenticated admission, which cannot work
    here because Decepticon's SDK client sends no bearer token and this stack
    has no OIDC provider.  The gateway is only reachable on the internal
    compose bridge and host loopback, matching Decepticon launcher behaviour
    (DECEPTICON_OPENSHELL_ALLOW_UNAUTHENTICATED=1).
    """
    src = paths.repo_dir() / "containers" / "openshell" / "gateway.docker.toml"
    try:
        text = src.read_text(encoding="utf-8")
    except Exception:
        return None
    text = text.replace("allow_unauthenticated_users = false", "allow_unauthenticated_users = true")
    data_dir = _read_env_file().get("OPENSHELL_DATA_DIR") or "/var/lib/openshell"
    text = text.replace("/var/lib/openshell", data_dir)
    out = paths.runtime_root() / "openshell-gateway.toml"
    out.write_text(text, encoding="utf-8")
    return out


def write_env(*, pixi_port: int | None = None) -> dict[str, Any]:
    """Generate the stack .env, preserving secrets across restarts."""
    paths.ensure_dirs()
    old = _read_env_file()
    token = ensure_token()

    def keep(key: str, factory) -> str:
        val = str(old.get(key) or "").strip()
        return val if _looks_real(val) or (val and key.startswith("DECEPTICON_")) else factory()

    from .. import config
    port = int(pixi_port or getattr(config, "PORT", 8765) or 8765)
    values: dict[str, str] = {
        "DECEPTICON_STACK_NAME": "pixi",
        "DECEPTICON_VERSION": str(old.get("DECEPTICON_VERSION") or "latest"),
        "LANGGRAPH_PORT": str(old.get("LANGGRAPH_PORT") or "2024"),
        "DECEPTICON_ENGAGEMENT_WORKSPACE": str(paths.workspace_root()),
        "DECEPTICON_FORCED_MODEL": "noca-chain",
        "DECEPTICON_LLM_BRIDGE_PORT": str(LLM_BRIDGE_PORT),
        "PIXI_LLM_BRIDGE_TARGET": f"host.docker.internal:{port}",
        "POSTGRES_PASSWORD": keep("POSTGRES_PASSWORD", lambda: secrets.token_urlsafe(24)),
        "NEO4J_PASSWORD": keep("NEO4J_PASSWORD", lambda: secrets.token_urlsafe(24)),
        "LITELLM_MASTER_KEY": old.get("LITELLM_MASTER_KEY") or token,
        "LITELLM_SALT_KEY": keep("LITELLM_SALT_KEY", lambda: secrets.token_urlsafe(24)),
        "BHCE_POSTGRES_PASSWORD": keep("BHCE_POSTGRES_PASSWORD", lambda: secrets.token_urlsafe(24)),
        "BHCE_DEFAULT_ADMIN_PASSWORD": keep("BHCE_DEFAULT_ADMIN_PASSWORD", lambda: secrets.token_urlsafe(24)),
        "BHCE_NEO4J_PASSWORD": keep("BHCE_NEO4J_PASSWORD", lambda: secrets.token_urlsafe(24)),
        "DECEPTICON_STARTUP_TIMEOUT_SECONDS": "600",
        "DECEPTICON_MODEL_PROFILE": "eco",
        # OpenShell gateway: current Decepticon main only attaches bash/web
        # tools when the admitted OpenShell backend is reachable.
        "OPENSHELL_GATEWAY_TAG": str(old.get("OPENSHELL_GATEWAY_TAG") or OPENSHELL_GATEWAY_TAG),
        "OPENSHELL_DATA_DIR": str(old.get("OPENSHELL_DATA_DIR") or "/var/lib/openshell"),
        "OPENSHELL_COMPUTE_SOCK": str(old.get("OPENSHELL_COMPUTE_SOCK") or "/var/run/docker.sock"),
        "OPENSHELL_GATEWAY_USER": str(old.get("OPENSHELL_GATEWAY_USER") or "0"),
        "OPENSHELL_GATEWAY_USERNS": str(old.get("OPENSHELL_GATEWAY_USERNS") or "host"),
        "DECEPTICON_OPENSHELL_ENDPOINT": "openshell-gateway:8080",
        "DECEPTICON_OPENSHELL_ALLOW_UNAUTHENTICATED": "1",
        "DECEPTICON_PUBLIC_WEB_IMAGE": PUBLIC_WEB_IMAGE,
        "DECEPTICON_OPENSHELL_IMAGE": str(old.get("DECEPTICON_OPENSHELL_IMAGE") or "").strip() or SANDBOX_IMAGE,
        # Explicit defaults: the Rust policy reader treats an empty env var as
        # an explicit empty list (no ports / no binaries) rather than defaults.
        "DECEPTICON_OPENSHELL_ROE_PORTS": str(old.get("DECEPTICON_OPENSHELL_ROE_PORTS") or "").strip() or "80,443,8000,8080,8443",
        "DECEPTICON_OPENSHELL_ROE_BINARIES": str(old.get("DECEPTICON_OPENSHELL_ROE_BINARIES") or "").strip() or "**",
        "DECEPTICON_OSINT_EGRESS_HOSTS": str(old.get("DECEPTICON_OSINT_EGRESS_HOSTS") or "").strip() or "duckduckgo.com,html.duckduckgo.com",
    }
    # Provider API keys are deliberately NOT copied here: the stack reaches
    # PIXI's /api/decepticon/v1 proxy with the generated llm_token.txt secret,
    # so there is one credential store (PIXI) and one place to rotate keys.
    # Keep any extra non-secret operator overrides the user added to the file.
    for k, v in old.items():
        if k not in values and k.startswith("DECEPTICON_") and not k.endswith(("_KEY", "_PASSWORD")):
            if str(v or "").strip():
                values[k] = v
    toml_path = _write_openshell_gateway_toml()
    if toml_path:
        values["OPENSHELL_GATEWAY_TOML"] = str(toml_path)
    lines = ["# Generated by PIXI - Decepticon stack secrets and settings (git-ignored)."]
    lines += [_env_line(k, v) for k, v in values.items()]
    paths.env_file().write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"ok": True, "env_file": str(paths.env_file()), "forwarded_providers": [],
            "llm_proxy": f"http://host.docker.internal:{port}/api/decepticon/v1"}


def _abs_volume(entry: Any, repo: Path) -> Any:
    """Make relative bind-mount sources absolute against the repo clone."""
    if isinstance(entry, str):
        parts = entry.split(":")
        if len(parts) >= 2 and parts[0].startswith("."):
            src = (repo / parts[0]).resolve()
            return ":".join([str(src), *parts[1:]])
        return entry
    if isinstance(entry, dict):
        src = str(entry.get("source") or "")
        if src.startswith("."):
            out = dict(entry)
            out["source"] = str((repo / src).resolve())
            return out
    return entry


def _env_to_dict(env: Any) -> dict[str, Any]:
    if isinstance(env, dict):
        return {str(k): ("" if v is None else v) for k, v in env.items()}
    out: dict[str, Any] = {}
    if isinstance(env, list):
        for item in env:
            s = str(item)
            if "=" in s:
                k, v = s.split("=", 1)
                out[k] = v
            elif s:
                out[s] = ""
    return out


def build_compose_dict(base_compose: dict[str, Any], repo_dir: str | Path, *,
                       workspace_root: str | Path, token_file: str | Path,
                       stack_name: str = STACK_NAME, langgraph_port: int = 2024,
                       bridge_target: str = "host.docker.internal:8765",
                       gateway_toml: str | Path | None = None) -> dict[str, Any]:
    """Derive the lightweight PIXI compose from Decepticon's docker-compose.yml.

    Pure function (no Docker, no disk writes) so it can be unit tested against
    a fixture and against the real tracked compose file.
    """
    repo = Path(repo_dir).resolve()
    ws = Path(workspace_root).resolve()
    base = copy.deepcopy(base_compose or {})
    services = dict(base.get("services") or {})
    out_services: dict[str, Any] = {}
    for name in KEEP_SERVICES:
        if name not in services:
            raise ValueError(f"base compose is missing required service {name!r}")
        out_services[name] = services[name]

    # --- tiny TCP bridge named "litellm" -> PIXI's loopback OpenAI proxy ---
    out_services["litellm"] = {
        "image": SOCAT_IMAGE,
        "container_name": f"{stack_name}-llm-bridge",
        "command": [f"TCP4-LISTEN:{LLM_BRIDGE_PORT},fork,reuseaddr", f"TCP4:{bridge_target}"],
        "extra_hosts": ["host.docker.internal:host-gateway"],
        "networks": ["decepticon-net"],
        "restart": "unless-stopped",
        "logging": {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}},
    }
    for name, svc in out_services.items():
        if not isinstance(svc, dict):
            continue
        # Keep the compose lightweight: use published/local images only.
        svc.pop("build", None)
        # Activate kept services unconditionally (openshell profile is required).
        svc.pop("profiles", None)
        # Docker Desktop rejects cross-platform userns modes; the default is host.
        svc.pop("userns_mode", None)
        if isinstance(svc.get("volumes"), list):
            svc["volumes"] = [_abs_volume(v, repo) for v in svc["volumes"]]
        if name == "litellm":
            continue
        env = _env_to_dict(svc.get("environment"))
        if name == "langgraph":
            # Target-blind: only the dedicated workspace folder is mounted.
            vols = [v for v in (svc.get("volumes") or [])
                    if not (isinstance(v, str) and v.endswith(":/workspace"))]
            vols.append(f"{ws}:/workspace")
            svc["volumes"] = vols
            env.update({
                "DECEPTICON_QUANTUM_MODEL_BASE_URL": f"http://litellm:{LLM_BRIDGE_PORT}/v1",
                "DECEPTICON_QUANTUM_MODEL_ROUTE_MODE": "litellm",
                "DECEPTICON_FORCED_MODEL": "noca-chain",
                "DECEPTICON_QUANTUM_MODEL_KEY_FILE": "/run/secrets/decepticon_litellm_key",
                "DECEPTICON_ENGAGEMENT_WORKSPACE": str(ws),
                "DECEPTICON_STACK_NAME": "pixi",
                "DECEPTICON_RUNTIME_ENGAGEMENT": "",
                "DECEPTICON_OPENSHELL_ENDPOINT": "openshell-gateway:8080",
                "DECEPTICON_OPENSHELL_WORKSPACE": "default",
                "DECEPTICON_PUBLIC_WEB_IMAGE": PUBLIC_WEB_IMAGE,
            })
            svc["environment"] = env
            svc["container_name"] = f"{stack_name}-langgraph"
            svc["ports"] = [f"127.0.0.1:{int(langgraph_port)}:2024"]
            deps = dict(svc.get("depends_on") or {})
            deps["litellm"] = {"condition": "service_started"}
            deps["openshell-gateway"] = {"condition": "service_started"}
            svc["depends_on"] = deps
            svc["secrets"] = ["decepticon_litellm_key"]
        elif name in ("openshell-gateway-init", "openshell-gateway"):
            svc["environment"] = env
            if name == "openshell-gateway-init":
                svc["container_name"] = f"{stack_name}-openshell-init"
            else:
                svc["container_name"] = f"{stack_name}-openshell-gateway"
                deps = dict(svc.get("depends_on") or {})
                deps.pop("openshell-public-web-image", None)
                svc["depends_on"] = deps
                if gateway_toml:
                    vols = []
                    for v in (svc.get("volumes") or []):
                        if isinstance(v, str) and "/etc/openshell/gateway.toml" in v:
                            vols.append(f"{Path(gateway_toml).resolve()}:/etc/openshell/gateway.toml:ro")
                        else:
                            vols.append(v)
                    svc["volumes"] = vols
        elif name == "sandbox":
            vols = [v for v in (svc.get("volumes") or [])
                    if not (isinstance(v, str) and v.endswith(":/workspace"))]
            vols.append(f"{ws}:/workspace")
            svc["volumes"] = vols
            svc["environment"] = env
            svc["container_name"] = f"{stack_name}-sandbox"
            svc["networks"] = ["sandbox-net"]
        elif name == "postgres":
            svc.pop("ports", None)
            svc["container_name"] = f"{stack_name}-postgres"
            svc["environment"] = env
        elif name == "quantum-db-init":
            svc["environment"] = env
            svc["container_name"] = f"{stack_name}-db-init"
        elif name == "neo4j":
            svc.pop("ports", None)
            svc["container_name"] = f"{stack_name}-neo4j"
            svc["environment"] = env

    volumes = {k: v for k, v in (base.get("volumes") or {}).items() if k in KEEP_VOLUMES}
    for name in KEEP_VOLUMES:
        volumes.setdefault(name, None)
    networks = {k: v for k, v in (base.get("networks") or {}).items() if k in KEEP_NETWORKS}
    for name in KEEP_NETWORKS:
        networks.setdefault(name, {"driver": "bridge"})

    return {
        "name": stack_name,
        "services": out_services,
        "volumes": volumes,
        "networks": networks,
        "secrets": {"decepticon_litellm_key": {"file": str(Path(token_file).resolve())}},
    }


def write_compose(*, langgraph_port: int | None = None) -> dict[str, Any]:
    """Generate runtime/compose.pixi.yml from the tracked Decepticon compose."""
    paths.ensure_dirs()
    base_path = paths.repo_dir() / "docker-compose.yml"
    if not base_path.exists():
        return {"ok": False, "error": f"{base_path} not found; clone/update Decepticon first"}
    yaml = _load_yaml()
    try:
        base = yaml.safe_load(base_path.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        return {"ok": False, "error": f"could not parse Decepticon compose: {exc}"}
    from .. import config
    port = int(langgraph_port or 2024)
    token = ensure_token()
    try:
        compose = build_compose_dict(
            base, paths.repo_dir(), workspace_root=paths.workspace_root(),
            token_file=paths.token_file(), langgraph_port=port,
            bridge_target=f"host.docker.internal:{int(getattr(config, 'PORT', 8765) or 8765)}",
            gateway_toml=paths.runtime_root() / "openshell-gateway.toml",
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    paths.compose_file().write_text(
        "# Generated by PIXI from Decepticon docker-compose.yml - do not edit manually.\n"
        + yaml.safe_dump(compose, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return {"ok": True, "compose_file": str(paths.compose_file()), "services": sorted(compose["services"])}


# --------------------------------------------------------------------------- #
# Docker lifecycle
# --------------------------------------------------------------------------- #
def _compose_cmd() -> list[str]:
    exe = docker_executable() or "docker"
    return [exe, "compose", "-f", str(paths.compose_file()), "--env-file", str(paths.env_file()),
            "-p", STACK_NAME]


def _compose(args: list[str], *, timeout: float = 600.0, input_text: str | None = None) -> dict[str, Any]:
    if not docker_executable():
        return {"ok": False, "returncode": 127, "stdout": "", "stderr": setup_hint()}
    return _run_subprocess([*_compose_cmd(), *args], cwd=paths.runtime_root(),
                           input_text=input_text, timeout=timeout)


def prepare_stack(*, update: bool = False) -> dict[str, Any]:
    """Ensure repo, env, token and compose are ready.  Works without Docker."""
    paths.ensure_dirs()
    clone = clone_or_update(update=update)
    if not clone.get("ok"):
        return clone
    env = write_env()
    comp = write_compose()
    if not comp.get("ok"):
        return comp
    return {"ok": True, "commit": clone.get("commit", ""), "env_file": env["env_file"],
            "compose_file": comp["compose_file"], "services": comp["services"],
            "docker": docker_available()}


def _say(progress: Any, message: str) -> None:
    if progress is None or not message:
        return
    try:
        progress(message)
    except Exception:
        pass


def _ensure_sandbox_image(progress: Any = None) -> dict[str, Any]:
    """Derive PIXI's sandbox image with a world-writable /workspace.

    The OpenShell supervisor validates that the image WorkingDir is usable by
    the unprivileged sandbox identity (non-root).  The local/upstream Kali
    sandbox image ships /workspace as root:0755, so a thin derived layer makes
    it 1777 without rebuilding the whole image.
    """
    exe = docker_executable() or "docker"
    exists = _run_subprocess([exe, "image", "inspect", SANDBOX_IMAGE], timeout=30)
    if exists.get("ok"):
        return {"ok": True, "built": False}
    dockerfile = paths.runtime_root() / "sandbox-pixi.Dockerfile"
    dockerfile.parent.mkdir(parents=True, exist_ok=True)
    dockerfile.write_text(
        f"FROM {SANDBOX_BASE_IMAGE}\n"
        "COPY packages/decepticon/decepticon_sandbox /usr/local/lib/decepticon-sandbox/decepticon_sandbox\n"
        "RUN chmod 1777 /workspace && python3 -c \"import pathlib, sysconfig; "
        "pathlib.Path(sysconfig.get_paths()['purelib'], 'decepticon-sandbox.pth')"
        ".write_text('/usr/local/lib/decepticon-sandbox\\n')\"\n",
        encoding="utf-8",
    )
    _say(progress, "Building Decepticon sandbox image (first run, one-time)...")
    res = _run_subprocess([exe, "build", "-t", SANDBOX_IMAGE, "-f", str(dockerfile),
                           str(paths.repo_dir())], timeout=1800)
    if not res.get("ok"):
        return {"ok": False, "error": (res.get("stderr") or res.get("stdout") or "sandbox image build failed")[-1200:]}
    _say(progress, "Sandbox image ready.")
    return {"ok": True, "built": True}


def _ensure_public_web_image(progress: Any = None) -> dict[str, Any]:
    """Build Decepticon's public-web sandbox image from the tracked Dockerfile.

    ``web_search``/``web_fetch`` run through a separate OpenShell sandbox
    (``dcptw-*``) that must contain ``/usr/local/bin/decepticon-sandbox-web``.
    The upstream compose builds ``decepticon-public-web:local`` from
    ``containers/public-web.Dockerfile``; we stripped that service from the
    lightweight compose, so build it here (best-effort, idempotent).
    """
    exe = docker_executable() or "docker"
    exists = _run_subprocess([exe, "image", "inspect", PUBLIC_WEB_IMAGE], timeout=30)
    if exists.get("ok"):
        return {"ok": True, "built": False, "image": PUBLIC_WEB_IMAGE}
    dockerfile = paths.repo_dir() / "containers" / "public-web.Dockerfile"
    if not dockerfile.is_file():
        return {"ok": False, "image": PUBLIC_WEB_IMAGE,
                "error": f"public-web Dockerfile missing: {dockerfile}"}
    _say(progress, "Building Decepticon public-web image (first run, one-time Rust build, several minutes)...")
    res = _run_subprocess([exe, "build", "-t", PUBLIC_WEB_IMAGE, "-f", str(dockerfile),
                           str(paths.repo_dir())], timeout=3600)
    if not res.get("ok"):
        return {"ok": False, "image": PUBLIC_WEB_IMAGE,
                "error": (res.get("stderr") or res.get("stdout") or "public-web image build failed")[-1200:]}
    _say(progress, "Public-web image ready.")
    return {"ok": True, "built": True, "image": PUBLIC_WEB_IMAGE}


def _http_ok(url: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 200 <= int(getattr(resp, "status", 200)) < 300
    except Exception:
        return False


def _wait_gateway_ready(timeout: float = 120.0) -> bool:
    """Wait for OpenShell's health listener.

    On a fresh Docker Desktop start the gateway takes ~40s to initialize its
    compute driver and bind :8080; langgraph exits if it connects earlier and
    relies on restart backoff.  Waiting here lets us restart it deterministically.
    """
    deadline = time.time() + max(5.0, float(timeout))
    while time.time() < deadline:
        if _http_ok("http://127.0.0.1:28081/readyz"):
            return True
        time.sleep(2.0)
    return False


def _wait_langgraph_ready(timeout: float = 60.0) -> bool:
    deadline = time.time() + max(5.0, float(timeout))
    while time.time() < deadline:
        if _http_ok("http://127.0.0.1:2024/ok"):
            return True
        time.sleep(2.0)
    return False


def up(*, update: bool = False, progress: Any = None) -> dict[str, Any]:
    if not docker_available():
        return {"ok": False, "error": setup_hint()}
    _say(progress, "Preparing Decepticon runtime files (repo, env, compose)...")
    prep = prepare_stack(update=update)
    if not prep.get("ok"):
        return prep
    img = _ensure_sandbox_image(progress=progress)
    if not img.get("ok"):
        return img
    # Public web tools depend on this image; failure is non-fatal so scanning
    # and bash tools still start when the build cannot run (e.g. offline).
    public_web = _ensure_public_web_image(progress=progress)
    _say(progress, "Starting Decepticon containers...")
    res = _compose(["up", "-d", "--remove-orphans"], timeout=1800)
    if not res.get("ok"):
        return {"ok": False, "error": (res.get("stderr") or res.get("stdout") or "docker compose up failed")[-1200:]}
    # OpenShell must be accepting connections before the quantum server starts,
    # otherwise langgraph crash-loops until the gateway binds its listener.
    _say(progress, "Waiting for OpenShell gateway (~40s on cold start)...")
    gateway_ready = _wait_gateway_ready(120.0)
    if gateway_ready and not _wait_langgraph_ready(12.0):
        _say(progress, "Restarting Decepticon langgraph to attach to the gateway...")
        _compose(["restart", "langgraph"], timeout=120)
        _wait_langgraph_ready(60.0)
    _say(progress, "Decepticon stack is ready.")
    return {"ok": True, "gateway_ready": gateway_ready,
            "public_web_image": public_web, "status": status()}


def down() -> dict[str, Any]:
    if not docker_available():
        return {"ok": False, "error": setup_hint()}
    if not paths.compose_file().exists():
        return {"ok": True, "status": status()}
    res = _compose(["down", "--remove-orphans"], timeout=300)
    if not res.get("ok"):
        return {"ok": False, "error": (res.get("stderr") or res.get("stdout") or "docker compose down failed")[-800:]}
    return {"ok": True, "status": status()}


def ps() -> list[dict[str, Any]]:
    if not docker_available() or not paths.compose_file().exists():
        return []
    res = _compose(["ps", "--format", "json"], timeout=30)
    if not res.get("ok"):
        return []
    out: list[dict[str, Any]] = []
    raw = res.get("stdout") or ""
    try:
        parsed = json.loads(raw)
        items = parsed if isinstance(parsed, list) else [parsed]
    except Exception:
        items = []
        for line in raw.splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    items.append(json.loads(line))
                except Exception:
                    pass
    for it in items:
        if isinstance(it, dict):
            out.append({
                "service": it.get("Service") or it.get("service") or "",
                "name": it.get("Name") or it.get("name") or "",
                "state": str(it.get("State") or it.get("state") or "").lower(),
                "health": str(it.get("Health") or it.get("health") or "").lower(),
            })
    return out


def status() -> dict[str, Any]:
    repo = paths.repo_dir()
    state = _state()
    docker_ok = docker_available()
    services = ps() if docker_ok else []
    lg = next((s for s in services if s.get("service") == "langgraph"), None)
    langgraph_up = bool(lg and lg.get("state") == "running")
    return {
        "ok": True,
        "engine": "decepticon",
        "docker_available": docker_ok,
        "hint": "" if docker_ok else setup_hint(),
        "repo_present": (repo / ".git").exists(),
        "repo_path": str(repo),
        "commit": repo_commit() if (repo / ".git").exists() else "",
        "previous_commit": state.get("previous_commit", ""),
        "compose_present": paths.compose_file().exists(),
        "workspace_root": str(paths.workspace_root()),
        "langgraph_url": "http://127.0.0.1:2024",
        "stack_up": langgraph_up,
        "public_web_image": bool(docker_ok and _run_subprocess(
            [docker_executable() or "docker", "image", "inspect", PUBLIC_WEB_IMAGE],
            timeout=15).get("ok")),
        "services": services,
        "llm_bridge": "pixi-proxy",
    }


def logs(service: str = "langgraph", tail: int = 120) -> dict[str, Any]:
    if not docker_available() or not paths.compose_file().exists():
        return {"ok": False, "error": setup_hint() if not docker_available() else "Stack is not prepared."}
    svc = re.sub(r"[^a-zA-Z0-9_-]", "", service or "langgraph") or "langgraph"
    res = _compose(["logs", "--no-color", f"--tail={max(1, min(int(tail or 120), 1000))}", svc], timeout=60)
    return {"ok": bool(res.get("ok")), "logs": res.get("stdout") or res.get("stderr") or ""}


_ENGAGEMENT_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_HOST_SCOPE_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789.-*?:")


def _normalize_hostname(host: str) -> str:
    value = (host or "").strip().rstrip(".").lower()
    if not value:
        return ""
    try:
        value.encode("ascii")
    except UnicodeEncodeError:
        try:
            value = value.encode("idna").decode("ascii")
        except UnicodeError:
            return value
    return value


def _looks_like_ipv6(value: str) -> bool:
    try:
        return isinstance(ipaddress.ip_address(value), ipaddress.IPv6Address)
    except ValueError:
        return value.count(":") > 1


def normalize_scope_target(raw: str) -> str:
    """Match Decepticon's ``normalize_scope_target`` for RoE generation."""
    value = (raw or "").strip()
    if not value:
        return ""
    if "://" in value or value.startswith("//"):
        return _normalize_hostname(urlsplit(value).hostname or "")
    if "/" in value:
        try:
            return str(ipaddress.ip_network(value, strict=False))
        except ValueError:
            pass
    value = value.split("/", 1)[0]
    if "@" in value:
        value = value.rpartition("@")[2]
    if value.startswith("["):
        value = value[1:].partition("]")[0]
    elif ":" in value and not _looks_like_ipv6(value):
        value = value.split(":", 1)[0]
    if set(value) <= {"*", "."}:
        return value
    return _normalize_hostname(value)


def _is_dead_scope_pattern(pattern: str) -> bool:
    try:
        ipaddress.ip_network(pattern, strict=False)
        return False
    except ValueError:
        pass
    if not pattern or any(c not in _HOST_SCOPE_CHARS for c in pattern):
        return True
    if pattern.startswith("*."):
        body = pattern[2:]
        return not body or any(part == "" for part in body.split("."))
    if "*" in pattern or "?" in pattern:
        return False
    return any(part == "" for part in pattern.split("."))


def _dedupe_scope_targets(targets: Iterable[str]) -> list[str]:
    seen: dict[str, None] = {}
    for raw in targets:
        for part in re.split(r"[,\s]+", str(raw or "")):
            if not part:
                continue
            norm = normalize_scope_target(part)
            if not norm or _is_dead_scope_pattern(norm):
                continue
            seen.setdefault(norm, None)
    return list(seen)


def materialize_roe(engagement_name: str, targets: Iterable[str],
                    out_of_scope: Iterable[str] | None = None) -> dict[str, Any]:
    """Write the enforced ``plan/roe.json`` into the shared engagement workspace.

    Mirrors Decepticon's own creation path (``build_engagement_roe``): targets
    are normalized to host/network scope rules and the machine-enforcement
    block is always present.  An existing RoE is never overwritten.
    """
    if not _ENGAGEMENT_LABEL_RE.match(engagement_name or ""):
        return {"ok": False, "error": f"invalid engagement name {engagement_name!r}"}
    in_scope = _dedupe_scope_targets(targets)
    if not in_scope:
        return {"ok": False, "error": "engagement RoE requires at least one in-scope target"}
    ws_host = paths.safe_join(paths.workspace_root(), engagement_name)
    plan = ws_host / "plan"
    if plan.is_symlink():
        return {"ok": False, "error": "plan directory must not be a symlink"}
    plan.mkdir(parents=True, exist_ok=True)
    destination = plan / "roe.json"
    if destination.is_symlink():
        return {"ok": False, "error": "plan/roe.json must not be a symlink"}
    if not destination.exists():
        roe = {
            "engagement_name": engagement_name,
            "machine_enforcement": {
                "in_scope": in_scope,
                "out_of_scope": _dedupe_scope_targets(out_of_scope or []),
            },
        }
        tmp = plan / f".roe-{secrets.token_hex(6)}.tmp"
        try:
            tmp.write_text(json.dumps(roe, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, destination)
        except Exception as exc:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            return {"ok": False, "error": f"could not write RoE: {exc}"}
    return {"ok": True, "workspace_path": f"/workspace/{engagement_name}",
            "host_workspace": str(ws_host), "targets": in_scope}


def provision_roe(name: str, targets: list[str], out_of_scope: list[str] | None = None) -> dict[str, Any]:
    """Materialize plan/roe.json in the shared workspace mounted at /workspace.

    The workspace folder is the only host directory bind-mounted into the
    langgraph/sandbox containers, so writing the RoE on the host lands at the
    exact path the runtime reads.  Fails closed when no usable scope exists.
    """
    return materialize_roe(name, list(targets or []), list(out_of_scope or []))


def sync_sandbox_workspace(engagement_name: str, host_dir: str | Path) -> dict[str, Any]:
    """Copy files the agent wrote inside its OpenShell sandbox back to the host.

    The OpenShell sandbox runs its own container filesystem; ``/workspace/<id>``
    is not the host bind mount.  PIXI reads findings/reports from the dedicated
    host workspace, so poll/finish copies them back read-only-ish via ``docker cp``.
    """
    if not _ENGAGEMENT_LABEL_RE.match(engagement_name or ""):
        return {"ok": False, "error": f"invalid engagement name {engagement_name!r}"}
    exe = docker_executable()
    if not exe:
        return {"ok": False, "error": "Docker is not available"}
    dest = Path(host_dir)
    dest.mkdir(parents=True, exist_ok=True)
    listed = _run_subprocess(
        [exe, "ps", "--filter", "label=openshell.ai/isolation-role=sandbox",
         "--format", "{{.Names}}"],
        timeout=15,
    )
    if not listed.get("ok"):
        return {"ok": False, "error": listed.get("stderr") or "docker ps failed"}
    for name in [ln.strip() for ln in (listed.get("stdout") or "").splitlines() if ln.strip()]:
        check = _run_subprocess(
            [exe, "exec", name, "test", "-d", f"/workspace/{engagement_name}"],
            timeout=10,
        )
        if not check.get("ok"):
            continue
        copied = _run_subprocess(
            [exe, "cp", f"{name}:/workspace/{engagement_name}/.", str(dest)],
            timeout=90,
        )
        if copied.get("ok"):
            return {"ok": True, "container": name, "host_workspace": str(dest)}
        return {"ok": False, "error": (copied.get("stderr") or "docker cp failed")[:500]}
    return {"ok": False, "error": "engagement workspace not found in sandbox"}


async def up_async(*, update: bool = False) -> dict[str, Any]:
    return await asyncio.to_thread(up, update=update)


async def down_async() -> dict[str, Any]:
    return await asyncio.to_thread(down)
