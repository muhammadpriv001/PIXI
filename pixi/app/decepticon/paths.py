"""Runtime filesystem layout for the Decepticon integration.

Everything lives under ``pixi/decepticon_runtime/`` (git-ignored):

    repo/            source clone of BitterSecurity/Decepticon (tracks main)
    workspace/       the ONLY host directory mounted into the sandbox/langgraph
                     containers at /workspace.  Holds engagement folders only;
                     never PIXI source, .env, database or models.
    engagements/     PIXI-side engagement records (JSON)
    reports/         structured findings artifacts (Markdown + JSON)
    maker/           dedicated workspaces for maker-mode builds
    .env             generated stack secrets + forwarded provider keys
    llm_token.txt    bearer token accepted by PIXI's /api/decepticon/v1 proxy
    compose.pixi.yml generated lightweight compose file (no LiteLLM/Postgres-log)
    state.json       tracked commit / previous commit for rollback
"""
from __future__ import annotations

import os
from pathlib import Path

from .. import config


def runtime_root() -> Path:
    raw = (os.environ.get("PIXI_DECEPTICON_RUNTIME") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return config.ROOT / "decepticon_runtime"


def repo_dir() -> Path:
    return runtime_root() / "repo"


def workspace_root() -> Path:
    return runtime_root() / "workspace"


def engagements_dir() -> Path:
    return runtime_root() / "engagements"


def reports_dir() -> Path:
    return runtime_root() / "reports"


def maker_dir() -> Path:
    return runtime_root() / "maker"


def env_file() -> Path:
    return runtime_root() / ".env"


def token_file() -> Path:
    return runtime_root() / "llm_token.txt"


def compose_file() -> Path:
    return runtime_root() / "compose.pixi.yml"


def state_file() -> Path:
    return runtime_root() / "state.json"


def ensure_dirs() -> None:
    for p in (runtime_root(), workspace_root(), engagements_dir(), reports_dir(), maker_dir()):
        p.mkdir(parents=True, exist_ok=True)


def safe_join(root: Path, name: str) -> Path:
    """Join ``name`` onto ``root`` and refuse traversal outside it."""
    if not name or "/" in name or "\\" in name or ".." in name:
        raise ValueError(f"invalid engagement label {name!r}")
    base = root.resolve()
    target = (root / name).resolve()
    if target == base or base not in target.parents:
        raise ValueError(f"path escapes {root}")
    return target
