"""PIXI configuration and paths.

Everything the assistant needs lives inside this folder.  Data (database,
faces, voice models, screenshots) is local and git-ignored.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
UPLOADS = DATA / "uploads"
SCREENSHOTS = DATA / "screenshots"
CHARACTERS = DATA / "characters"
TTS_CACHE = DATA / "tts"
AVATARS = ROOT / "avatars"
MODELS = ROOT / "models"
VOICE_DIR = ROOT / "Voice profile"
STATIC = ROOT / "static"
PERSONAS_DIR = ROOT / "personas"
SKILLSET = ROOT / "skillset.md"

for _p in (DATA, UPLOADS, SCREENSHOTS, MODELS, VOICE_DIR, PERSONAS_DIR, CHARACTERS, AVATARS, TTS_CACHE):
    _p.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA / "pixi.db"
_LEGACY_DB = DATA / "aura.db"

# One-time rename of an existing database from the old AURA branding.
if _LEGACY_DB.exists() and not DB_PATH.exists():
    try:
        _LEGACY_DB.replace(DB_PATH)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(_LEGACY_DB) + suffix)
            if sidecar.exists():
                sidecar.replace(Path(str(DB_PATH) + suffix))
    except OSError:
        DB_PATH = _LEGACY_DB


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for raw in env.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()

APP_NAME = "PIXI"
VERSION = "0.1.0"
PORT = int(os.environ.get("PIXI_PORT") or os.environ.get("AURA_PORT") or "8765")
HOST = os.environ.get("PIXI_HOST") or os.environ.get("AURA_HOST") or "127.0.0.1"

# LLM provider (Groq by default; OpenAI-compatible). XAI_* env vars are accepted as fallbacks.
GROQ_BASE_URL = os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "qwen/qwen3.8-27b")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()

XAI_BASE_URL = os.environ.get("XAI_BASE_URL", GROQ_BASE_URL).rstrip("/")
XAI_MODEL = os.environ.get("XAI_MODEL", GROQ_MODEL)
XAI_API_KEY = os.environ.get("XAI_API_KEY", "").strip()

# Main brain: opencode CLI (Iceman/default model). Leave empty to use opencode's default.
OPENCODE_MODEL = os.environ.get("OPENCODE_MODEL", "opencode/iceman-free").strip()

TOKEN_TTL = int(os.environ.get("PIXI_TOKEN_TTL") or os.environ.get("AURA_TOKEN_TTL") or "3600")
MAX_TOOL_STEPS = int(os.environ.get("PIXI_MAX_STEPS") or os.environ.get("AURA_MAX_STEPS") or "8")
TOOL_TIMEOUT = int(os.environ.get("PIXI_TOOL_TIMEOUT") or os.environ.get("AURA_TOOL_TIMEOUT") or "120")

# Combined owner score: (speaker score - training baseline) + 0.5 * LLR.
# Genuine speech typically lands +3..+8; other voices below +2.
VOICE_THRESHOLD = float(os.environ.get("PIXI_VOICE_THRESHOLD") or os.environ.get("AURA_VOICE_THRESHOLD") or "2.5")
FACE_THRESHOLD = float(os.environ.get("PIXI_FACE_THRESHOLD") or os.environ.get("AURA_FACE_THRESHOLD") or "0.363")
FACE_REQUIRED = (os.environ.get("PIXI_FACE_REQUIRED") or os.environ.get("AURA_FACE_REQUIRED") or "0") == "1"

HOME = Path.home()
SAFE_ROOTS = [HOME, ROOT]


def safe_roots() -> list[Path]:
    return [p.resolve() for p in SAFE_ROOTS]
