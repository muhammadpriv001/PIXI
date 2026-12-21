"""Redacted diagnostics collection and export.

Diagnostics never include API keys, tokens, PINs, cookies, raw prompts or
personal file contents.  Home/user names and email addresses are redacted via
:mod:`policy` before anything leaves the machine.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from . import config, policy


def _service_flags() -> dict[str, Any]:
    out: dict[str, Any] = {}
    try:
        from . import freefall
        out["freefall"] = {"available": bool(freefall.available()), "active": bool(freefall.is_active())}
    except Exception as exc:
        out["freefall"] = {"available": False, "error": str(exc)[:120]}
    try:
        from . import agent_s
        out["agent_s3"] = {"available": bool(agent_s.available()), "active": bool(agent_s.is_active())}
    except Exception as exc:
        out["agent_s3"] = {"available": False, "error": str(exc)[:120]}
    try:
        from . import secondbrain
        sb = secondbrain.status()
        out["secondbrain"] = {"configured": bool(sb.get("configured")),
                             "rules_chars": int(sb.get("rules_chars") or 0)}
    except Exception as exc:
        out["secondbrain"] = {"configured": False, "error": str(exc)[:120]}
    try:
        from . import jobs
        jobs.ensure()
        all_jobs = jobs.list_jobs(limit=500)
        out["jobs"] = {
            "total": len(all_jobs),
            "enabled": sum(1 for j in all_jobs if j.get("enabled")),
        }
    except Exception as exc:
        out["jobs"] = {"error": str(exc)[:120]}
    return out


def _env_flags() -> dict[str, bool]:
    keys = ("GROQ_API_KEY", "XAI_API_KEY", "FISH_API_KEY", "OPENCODE_MODEL",
            "WHATSAPP_NUMBER", "SPOTIFY_CLIENT_ID", "PIXI_APP_LOCK")
    return {k: bool(str(os.environ.get(k) or "").strip()) for k in keys}


def collect() -> dict[str, Any]:
    """Return a JSON-safe, redacted diagnostics snapshot."""
    now = int(time.time())
    try:
        from . import db
        with db.connect() as conn:
            counts = {}
            for table in ("personas", "turns", "memories", "tool_runs", "approvals", "background_jobs"):
                try:
                    counts[table] = int(conn.execute(f"select count(*) from {table}").fetchone()[0])
                except Exception:
                    counts[table] = 0
            extra = {"opencode": bool(shutil.which("opencode"))}
    except Exception as exc:
        counts = {}
        extra = {"error": str(exc)[:160]}
    try:
        from . import model_profiles
        profiles = model_profiles.list_profiles()
        local = {"configured": next((p for p in profiles if p["name"] == "local"), {}).get("local", {})}
    except Exception:
        profiles = []
        local = {}
    snap: dict[str, Any] = {
        "app": {"name": config.APP_NAME, "version": config.VERSION},
        "generated_at": now,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "platform": {
            "system": platform.system(), "release": platform.release(),
            "machine": platform.machine(), "python": platform.python_version(),
            "executable": Path(sys.executable).name,
        },
        "paths": {
            "root": str(config.ROOT), "data_dir": str(config.DATA),
            "db_exists": bool(config.DB_PATH.exists()),
            "db_size_kb": round(config.DB_PATH.stat().st_size / 1024, 1) if config.DB_PATH.exists() else 0,
        },
        "config": {
            "port": config.PORT, "model": (getattr(config, "OPENCODE_MODEL", "") or "")[:80],
            "fallback_models": len(getattr(config, "OPENCODE_MODELS", []) or []),
            "env_present": _env_flags(),
            **extra,
        },
        "services": _service_flags(),
        "models": {"profiles": [p.get("name") for p in profiles], "local": local},
        "counts": counts,
    }
    text = json.dumps(snap, ensure_ascii=False, default=str)
    try:
        return json.loads(policy.redact(text))
    except Exception:
        return snap


def export_markdown(snap: dict[str, Any] | None = None) -> str:
    data = snap if isinstance(snap, dict) else collect()
    lines = [
        f"# {data.get('app', {}).get('name', 'PIXI')} diagnostics",
        "",
        f"- Version: {data.get('app', {}).get('version', '')}",
        f"- Generated: {data.get('time', '')}",
        f"- Platform: {data.get('platform', {}).get('system', '')} {data.get('platform', {}).get('release', '')}",
        f"- Python: {data.get('platform', {}).get('python', '')}",
        f"- Data folder: `{data.get('paths', {}).get('data_dir', '')}`",
        "",
        "## Services",
        "",
        "```json",
        json.dumps(data.get("services", {}), ensure_ascii=False, indent=2),
        "```",
        "",
        "## Counts",
        "",
        "```json",
        json.dumps(data.get("counts", {}), ensure_ascii=False, indent=2),
        "```",
        "",
        "## Full snapshot (redacted)",
        "",
        "```json",
        json.dumps(data, ensure_ascii=False, indent=2),
        "```",
        "",
    ]
    return policy.redact("\n".join(lines))


def save_export() -> Path:
    """Write a timestamped redacted diagnostics file under data/diagnostics/."""
    folder = config.DATA / "diagnostics"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = folder / f"pixi-diagnostics-{stamp}.md"
    path.write_text(export_markdown(), encoding="utf-8")
    return path
