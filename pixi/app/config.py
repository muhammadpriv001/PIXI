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
VISUALS = ROOT / "visuals"
MODELS = ROOT / "models"
VOICE_DIR = ROOT / "Voice profile"
STATIC = ROOT / "static"
PERSONAS_DIR = ROOT / "personas"
SKILLSET = ROOT / "skillset.md"

for _p in (DATA, UPLOADS, SCREENSHOTS, MODELS, VOICE_DIR, PERSONAS_DIR, CHARACTERS, AVATARS, TTS_CACHE, VISUALS):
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
VERSION = "5.1.0"
PORT = int(os.environ.get("PIXI_PORT") or os.environ.get("AURA_PORT") or "8765")
HOST = os.environ.get("PIXI_HOST") or os.environ.get("AURA_HOST") or "127.0.0.1"

# LLM provider (Groq by default; OpenAI-compatible). XAI_* env vars are accepted as fallbacks.
GROQ_BASE_URL = os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()

XAI_BASE_URL = os.environ.get("XAI_BASE_URL", GROQ_BASE_URL).rstrip("/")
XAI_MODEL = os.environ.get("XAI_MODEL", GROQ_MODEL)
XAI_API_KEY = os.environ.get("XAI_API_KEY", "").strip()

# Main brain: opencode CLI. OPENCODE_MODEL is the preferred model; OPENCODE_MODELS is the
# automatic fallback chain (first one that works wins, quotas are handled silently).
OPENCODE_MODEL = os.environ.get("OPENCODE_MODEL", "groq/openai/gpt-oss-20b").strip()
OPENCODE_MODELS = [
    m.strip()
    for m in os.environ.get(
        "OPENCODE_MODELS",
        ",".join([
            # Groq (connected via opencode auth import). Fast and reliable; gpt-oss-20b
            # handles the largest context within Groq's free-tier TPM limits.
            "groq/openai/gpt-oss-20b",
            "groq/openai/gpt-oss-120b",
            "groq/qwen/qwen3.8-27b",
            # DeepSeek models from opencode namespace itself
            "opencode/deepseek-v4.1-flash-free",
            # Existing chain
            "opencode/iceman-free",
            "opencode/nemotron-3.5-super-vl-free",
            "opencode/flint-v1.1-free",
            "opencode/muse-ember-1.1-free",
            "opencode/mimo-v2.6-flash-free",
            "opencode/hy4-flash-free",
            "opencode/subq-savant-1.4-free",
            "opencode/nemotron-3.5-lightning-free",
            "opencode/tidepool-alpha-free",
            # OpenRouter free models (added for fallback when primary models hit limits)
            "openrouter/google/gemma-4-26b-a4b-it:free",
            "openrouter/google/gemma-4-31b-it:free",
            "openrouter/liquid/lfm-3-1.7b:free",
            "openrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
            "openrouter/nvidia/nemotron-3-ultra-550b-a55b:free",
            "openrouter/scaledown/toolcall-fast:free",
            "openrouter/scaledown/toolcall:free",
            "openrouter/z-ai/glm-5.3:free",
            "openrouter/recursive/flint-v1.1:free",
            "openrouter/z-ai/glm-latest:free",
            "openrouter/openrouter/free",
            # KILO gateway free models
            "kilo/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
            "kilo/nvidia/nemotron-3-ultra-550b-a55b:free",
            "kilo/nvidia/nemotron-3-super-120b-a12b",
            "kilo/nvidia/nemotron-3-nano-30b-a3b",
        ]),
    ).split(",")
    if m.strip()
]
OPENCODE_MODEL_COOLDOWN = int(os.environ.get("OPENCODE_MODEL_COOLDOWN", "1800"))

TOKEN_TTL = int(os.environ.get("PIXI_TOKEN_TTL") or os.environ.get("AURA_TOKEN_TTL") or "3600")
MAX_TOOL_STEPS = int(os.environ.get("PIXI_MAX_STEPS") or os.environ.get("AURA_MAX_STEPS") or "8")
TOOL_TIMEOUT = int(os.environ.get("PIXI_TOOL_TIMEOUT") or os.environ.get("AURA_TOOL_TIMEOUT") or "120")

# Combined owner score: (speaker score - training baseline) + 0.5 * LLR.
# Genuine speech typically lands +3..+8; other voices below +2.
VOICE_THRESHOLD = float(os.environ.get("PIXI_VOICE_THRESHOLD") or os.environ.get("AURA_VOICE_THRESHOLD") or "2.5")
FACE_THRESHOLD = float(os.environ.get("PIXI_FACE_THRESHOLD") or os.environ.get("AURA_FACE_THRESHOLD") or "0.363")
FACE_REQUIRED = (os.environ.get("PIXI_FACE_REQUIRED") or os.environ.get("AURA_FACE_REQUIRED") or "0") == "1"

# Agent S3 whole-PC control runtime: upstream ``gui-agents`` installed in its
# own virtualenv under agent_s_runtime/.  Its planner and grounding models talk
# to PIXI's loopback /v1/chat/completions bridge (GitHub Copilot GPT-4.1 with
# Groq Qwen fallback).
AGENT_S_DIR = ROOT / "agent_s_runtime"
AGENT_S_MODEL = os.environ.get("AGENT_S_MODEL", "pixi-planner").strip()
AGENT_S_GROUND_MODEL = os.environ.get("AGENT_S_GROUND_MODEL", "pixi-grounding").strip()
AGENT_S_MAX_STEPS = int(os.environ.get("AGENT_S_MAX_STEPS", "15") or "15")
AGENT_S_MAX_TRAJECTORY = int(os.environ.get("AGENT_S_MAX_TRAJECTORY", "8") or "8")
AGENT_S_TIMEOUT = int(os.environ.get("AGENT_S_TIMEOUT", "360") or "360")
AGENT_S_TESSERACT = os.environ.get("AGENT_S_TESSERACT", "").strip()
# Freefall (https://github.com/walidboulanouar/freefall) desktop interaction
# runtime.  It runs in its own virtualenv under freefall_runtime/.venv and uses
# PIXI's loopback OpenAI-compatible bridge.  Every mouse action is clamped to
# the opened application window.
FREEFALL_DIR = ROOT / "freefall_runtime"
FREEFALL_MODEL = os.environ.get("FREEFALL_MODEL", "pixi-planner").strip()
FREEFALL_MAX_TURNS = int(os.environ.get("FREEFALL_MAX_TURNS", "12") or "12")
FREEFALL_TIMEOUT = int(os.environ.get("FREEFALL_TIMEOUT", "240") or "240")
# WhatsApp contact number (with country code) that receives PIXI updates.
WHATSAPP_NUMBER = os.environ.get("WHATSAPP_NUMBER", "").strip()

HOME = Path.home()
SAFE_ROOTS = [HOME, ROOT]


def safe_roots() -> list[Path]:
    return [p.resolve() for p in SAFE_ROOTS]
