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
SKILLSET = ROOT / "skillset.md"

for _p in (DATA, UPLOADS, SCREENSHOTS, MODELS, VOICE_DIR, CHARACTERS, AVATARS, TTS_CACHE, VISUALS):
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
VERSION = "9.1.0"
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
            # Google Gemini (connected via opencode auth / GEMINI_API_KEY; verified live)
            "google/gemini-3.5-flash-lite",
            "google/gemini-3-flash-preview",
            "google/gemini-3.1-flash-lite",
            "google/gemini-helium",
            "google/gemini-flash-lite-latest",
            "google/gemma-4-26b-a4b-it",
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
            "openrouter/openrouter/free",
            "openrouter/google/gemma-4-26b-a4b-it:free",
            "openrouter/google/gemma-4-31b-it:free",
            "openrouter/nvidia/nemotron-3-ultra-550b-a55b:free",
            # KILO gateway free models
            "kilo/kilo-auto/free",
            "kilo/particle-ai/particle-1:free",
            "kilo/nvidia/nemotron-3-ultra-550b-a55b:free",
            "kilo/nvidia/nemotron-3-super-120b-a12b",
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


# --------------------------------------------------------------------------- #
# Audio validation / VAD / transcription (optional, env-configurable)
# --------------------------------------------------------------------------- #
def _env_float(name: str, default: float) -> float:
    try:
        raw = os.environ.get(name)
        return float(raw) if raw not in (None, "") else float(default)
    except (TypeError, ValueError):
        return float(default)


def _env_int(name: str, default: int) -> int:
    try:
        raw = os.environ.get(name)
        return int(raw) if raw not in (None, "") else int(default)
    except (TypeError, ValueError):
        return int(default)


AUDIO_MIN_DURATION = _env_float("PIXI_AUDIO_MIN_DURATION", 0.35)
AUDIO_MAX_DURATION = _env_float("PIXI_AUDIO_MAX_DURATION", 120.0)
VAD_ENABLED = (os.environ.get("PIXI_VAD_ENABLED", "1").strip().lower()
               not in ("0", "false", "no", "off"))
VAD_BACKEND = os.environ.get("PIXI_VAD_BACKEND", "auto").strip().lower() or "auto"
# Optional local Silero TorchScript model. Empty = use lightweight energy VAD.
# PIXI never downloads a model at startup.
VAD_MODEL_PATH = os.environ.get("PIXI_SILERO_VAD_MODEL", "").strip()
VAD_THRESHOLD = _env_float("PIXI_VAD_THRESHOLD", 0.5)
VAD_ENERGY_FLOOR = _env_float("PIXI_VAD_ENERGY_FLOOR", 0.006)
VAD_SILENCE_PEAK = _env_float("PIXI_VAD_SILENCE_PEAK", 0.004)
VAD_MIN_SPEECH_MS = _env_int("PIXI_VAD_MIN_SPEECH_MS", 120)
VAD_TRIM_PADDING_MS = _env_int("PIXI_VAD_TRIM_PADDING_MS", 150)

# Existing STT provider is Google Web Speech (see stt.py); metadata labels are
# configurable but no new provider or API key is introduced here.
STT_PROVIDER = os.environ.get("PIXI_STT_PROVIDER", "google_web_speech").strip() or "google_web_speech"
STT_MODEL = os.environ.get("PIXI_STT_MODEL", "google-web-speech").strip() or "google-web-speech"
STT_CONFIDENCE_THRESHOLD = _env_float("PIXI_STT_CONFIDENCE_THRESHOLD", 0.6)
# Optional user-defined terms, comma-separated.  Entries may be plain terms
# ("MyProject") or "Term=alias1|alias2" for safe alias normalisation.
STT_VOCABULARY = [t.strip() for t in os.environ.get("PIXI_STT_VOCABULARY", "").split(",") if t.strip()]

# --------------------------------------------------------------------------- #
# Text-to-speech orchestration (existing Edge TTS primary; Fish/SAPI optional)
# --------------------------------------------------------------------------- #
TTS_PROVIDER = (os.environ.get("PIXI_TTS_PROVIDER", "auto") or "auto").strip().lower()
TTS_DEFAULT_LANGUAGE = (os.environ.get("PIXI_TTS_DEFAULT_LANGUAGE", "en") or "en").strip().lower()
# Total spoken characters per reply (long replies are streamed in sentence chunks).
TTS_MAX_CHARS = _env_int("PIXI_TTS_MAX_CHARS", 4000)
# Target sentence/beat size for streaming TTS chunks.
TTS_CHUNK_CHARS = _env_int("PIXI_TTS_CHUNK_CHARS", 180)
TTS_EDGE_TIMEOUT = _env_float("PIXI_TTS_EDGE_TIMEOUT", 10.0)
TTS_FISH_TIMEOUT = _env_float("PIXI_TTS_FISH_TIMEOUT", 20.0)
TTS_CACHE_MAX_FILES = _env_int("PIXI_TTS_CACHE_MAX_FILES", 500)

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
# --------------------------------------------------------------------------- #
# AR live vision: pose tracking + throttled object intelligence
# --------------------------------------------------------------------------- #
# The web smart box runs MediaPipe Pose Landmarker on-device (lite by default)
# and throttles object detection requests to this cap.  Model files live in
# static/ so the AR view works offline after install.
AR_POSE_MODEL = (os.environ.get("PIXI_AR_POSE_MODEL", "lite") or "lite").strip().lower()
AR_POSE_MODEL_LITE = STATIC / "models" / "pose_landmarker_lite.task"
AR_POSE_MODEL_FULL = STATIC / "models" / "pose_landmarker_full.task"
LIVE_OBJECT_FPS_CAP = max(1.0, min(15.0, _env_float("PIXI_LIVE_OBJECT_FPS_CAP", 5.0)))
LIVE_FRAME_WIDTH = max(160, _env_int("PIXI_LIVE_FRAME_WIDTH", 640))
MAX_SPECIFIC_CANDIDATES = max(1, _env_int("PIXI_MAX_SPECIFIC_CANDIDATES", 8))
LIVE_OBJECT_DEFAULT_MODE = (os.environ.get("PIXI_LIVE_OBJECT_MODE", "open_vocabulary") or "open_vocabulary").strip().lower()
if LIVE_OBJECT_DEFAULT_MODE not in ("combined", "known", "open_vocabulary", "specific"):
    LIVE_OBJECT_DEFAULT_MODE = "open_vocabulary"

# Object Intelligence models (same names/formats as the reference detection
# stack; ultralytics downloads weights lazily on first use).
OBJECT_DEVICE = (os.environ.get("PIXI_OBJECT_DEVICE", "").strip() or "auto")
OBJECT_RTDETR_MODEL = os.environ.get("PIXI_OBJECT_RTDETR_MODEL", "rtdetr-l.pt").strip() or "rtdetr-l.pt"
OBJECT_YOLO_WORLD_MODEL = os.environ.get("PIXI_OBJECT_YOLO_WORLD_MODEL", "yolov8s-worldv2.pt").strip() or "yolov8s-worldv2.pt"
OBJECT_KNOWN_CONF = _env_float("PIXI_OBJECT_KNOWN_CONF", 0.60)
OBJECT_OPEN_VOCAB_CONF = _env_float("PIXI_OBJECT_OPEN_VOCAB_CONF", 0.35)
OBJECT_SPECIFIC_SIMILARITY = _env_float("PIXI_OBJECT_SPECIFIC_SIMILARITY", 0.60)
OBJECT_IOU_NMS = _env_float("PIXI_OBJECT_IOU_NMS", 0.50)
OBJECT_VOCAB_PATH = Path(os.environ.get("PIXI_OBJECT_VOCAB_PATH", str(ROOT / "open_vocabulary_classes.txt"))).expanduser()
OBJECT_DB_PATH = Path(os.environ.get("PIXI_OBJECT_DB_PATH", str(DATA / "object_intelligence.db"))).expanduser()
OBJECT_DB_PATH.parent.mkdir(parents=True, exist_ok=True)

# WhatsApp contact number (with country code) that receives PIXI updates.
WHATSAPP_NUMBER = os.environ.get("WHATSAPP_NUMBER", "").strip()

HOME = Path.home()
SAFE_ROOTS = [HOME, ROOT]


# --------------------------------------------------------------------------- #
# Long-term memory: hybrid retrieval + optional local embeddings
# --------------------------------------------------------------------------- #
# Auto: use local Sentence Transformers when installed, otherwise FTS5-only.
# Set PIXI_EMBEDDINGS=off to force FTS5-only or =on to require embeddings.
MEMORY_EMBEDDINGS_MODE = (os.environ.get("PIXI_EMBEDDINGS", "auto") or "auto").strip().lower()
MEMORY_EMBEDDINGS_ENABLED = MEMORY_EMBEDDINGS_MODE not in ("0", "off", "false", "no", "disabled")
MEMORY_EMBEDDINGS_REQUIRED = MEMORY_EMBEDDINGS_MODE in ("1", "on", "true", "yes", "required")
# Any Sentence Transformers model id or a local directory path.
MEMORY_EMBEDDING_MODEL = (os.environ.get("PIXI_EMBEDDING_MODEL")
                          or "sentence-transformers/all-MiniLM-L6-v2").strip()
MEMORY_EMBEDDING_CACHE_DIR = MODELS / "embeddings"
MEMORY_EMBEDDING_DEVICE = os.environ.get("PIXI_EMBEDDING_DEVICE", "").strip() or "cpu"
MEMORY_EMBEDDING_HASH_DIM = _env_int("PIXI_EMBEDDING_HASH_DIM", 256)
MEMORY_EMBEDDING_LOCAL_ONLY = (os.environ.get("PIXI_EMBEDDING_LOCAL_ONLY", "0").strip().lower()
                               in ("1", "true", "yes", "on"))
MEMORY_SEMANTIC_MIN_SIM = _env_float("PIXI_MEMORY_SEMANTIC_MIN_SIM", 0.35)
MEMORY_SIMILAR_THRESHOLD = _env_float("PIXI_MEMORY_SIMILAR_THRESHOLD", 0.93)
MEMORY_SIMILAR_JACCARD = _env_float("PIXI_MEMORY_SIMILAR_JACCARD", 0.85)

# Hybrid retrieval score weights (normalized by their sum at runtime).
MEMORY_W_LEXICAL = _env_float("PIXI_MEMORY_W_LEXICAL", 0.40)
MEMORY_W_SEMANTIC = _env_float("PIXI_MEMORY_W_SEMANTIC", 0.28)
MEMORY_W_IMPORTANCE = _env_float("PIXI_MEMORY_W_IMPORTANCE", 0.16)
MEMORY_W_RECENCY = _env_float("PIXI_MEMORY_W_RECENCY", 0.09)
MEMORY_W_USAGE = _env_float("PIXI_MEMORY_W_USAGE", 0.07)
MEMORY_RECENCY_HALF_LIFE_DAYS = _env_float("PIXI_MEMORY_RECENCY_HALF_LIFE_DAYS", 90.0)
# Shared (persona_id is NULL) memories are visible to every persona; set to 1
# to also retrieve memories owned by other personas.
MEMORY_SHARED_ACROSS_PERSONAS = (os.environ.get("PIXI_MEMORY_SHARED_ACROSS_PERSONAS", "0").strip().lower()
                                 in ("1", "true", "yes", "on"))

# Compact context package budget (characters) for prompts.
MEMORY_CONTEXT_MAX_CHARS = _env_int("PIXI_MEMORY_CONTEXT_MAX_CHARS", 1800)
MEMORY_CONTEXT_ITEM_CHARS = _env_int("PIXI_MEMORY_CONTEXT_ITEM_CHARS", 260)
MEMORY_CONTEXT_MAX_PER_SECTION = _env_int("PIXI_MEMORY_CONTEXT_MAX_PER_SECTION", 5)
# Max memories embedded/written per recall call when backfilling vectors.
MEMORY_EMBED_BATCH_LIMIT = _env_int("PIXI_MEMORY_EMBED_BATCH_LIMIT", 16)

BACKUPS = ROOT / "backups"
BACKUPS.mkdir(parents=True, exist_ok=True)

# --------------------------------------------------------------------------- #
# Proactive monitoring (see app/monitor.py).  Deterministic checks only; no
# continuous LLM calls.  Settings overrides live in the SQLite settings table.
# --------------------------------------------------------------------------- #
MONITOR_ENABLED = (os.environ.get("PIXI_MONITOR_ENABLED", "1").strip().lower()
                   not in ("0", "false", "no", "off"))
MONITOR_INTERVAL_SECONDS = _env_int("PIXI_MONITOR_INTERVAL", 300)
MONITOR_CALENDAR_LOOKAHEAD_MIN = _env_int("PIXI_MONITOR_CALENDAR_LOOKAHEAD_MIN", 60)
MONITOR_QUIET_START = os.environ.get("PIXI_MONITOR_QUIET_START", "22:00").strip()
MONITOR_QUIET_END = os.environ.get("PIXI_MONITOR_QUIET_END", "07:00").strip()
MONITOR_AUTONOMY_LEVEL = _env_int("PIXI_MONITOR_AUTONOMY_LEVEL", 1)
MONITOR_LOW_BATTERY_PCT = _env_float("PIXI_MONITOR_LOW_BATTERY_PCT", 20.0)
MONITOR_LOW_DISK_GB = _env_float("PIXI_MONITOR_LOW_DISK_GB", 5.0)
MONITOR_GIT_FETCH = (os.environ.get("PIXI_MONITOR_GIT_FETCH", "1").strip().lower()
                     not in ("0", "false", "no", "off"))
MONITOR_GIT_FETCH_INTERVAL_SECONDS = _env_int("PIXI_MONITOR_GIT_FETCH_INTERVAL", 900)
MONITOR_GITHUB_LOOKBACK_HOURS = _env_int("PIXI_MONITOR_GITHUB_LOOKBACK_HOURS", 24)
MONITOR_GITHUB_REPOS = []  # populated below after helpers are defined


def _default_project_paths() -> list[str]:
    """Default to the git checkout PIXI lives in, when there is one."""
    for candidate in (ROOT, ROOT.parent):
        try:
            if (candidate / ".git").exists():
                return [str(candidate)]
        except OSError:
            pass
    return []


def _parse_project_paths(raw: object) -> list[str]:
    if isinstance(raw, (list, tuple)):
        chunks = [str(x) for x in raw]
    else:
        text = str(raw or "")
        chunks = []
        parsed_ok = False
        try:
            parsed = _json.loads(text)
            if isinstance(parsed, list):
                chunks = [str(x) for x in parsed]
                parsed_ok = True
        except Exception:
            pass
        if not parsed_ok:
            for piece in text.replace("\r", "\n").split("\n"):
                chunks.extend(piece.split(";"))
    out: list[str] = []
    seen: set[str] = set()
    for item in chunks:
        value = str(item or "").strip().strip('"').strip("'")
        if not value:
            continue
        key = os.path.normcase(os.path.abspath(os.path.expanduser(value)))
        if key in seen:
            continue
        seen.add(key)
        out.append(value)
    return out[:20]


MONITOR_PROJECT_PATHS = _parse_project_paths(
    os.environ.get("PIXI_MONITOR_PROJECT_PATHS", "")
    if "PIXI_MONITOR_PROJECT_PATHS" in os.environ else _default_project_paths()
)


def _parse_github_repos(raw: object) -> list[str]:
    if isinstance(raw, (list, tuple)):
        chunks = [str(x) for x in raw]
    else:
        text = str(raw or "")
        chunks = []
        try:
            import json as _json
            parsed = _json.loads(text)
            if isinstance(parsed, list):
                chunks = [str(x) for x in parsed]
        except Exception:
            text = text.replace("\r", "\n")
            for piece in text.split("\n"):
                chunks.extend(piece.split(","))
    out: list[str] = []
    for item in chunks:
        value = str(item or "").strip().strip('"').strip("'")
        if value.startswith("https://github.com/"):
            value = value[len("https://github.com/"):]
        elif value.startswith("git@github.com:"):
            value = value[len("git@github.com:"):]
        value = value.rstrip("/")
        if value.endswith(".git"):
            value = value[:-4]
        parts = value.split("/")
        if len(parts) == 2 and all(p and p not in (".", "..") for p in parts):
            repo = f"{parts[0]}/{parts[1]}"
            if repo.lower() not in [x.lower() for x in out]:
                out.append(repo)
    return out[:20]


MONITOR_GITHUB_REPOS = _parse_github_repos(os.environ.get("PIXI_MONITOR_GITHUB_REPOS", ""))


def monitor_project_roots() -> list[Path]:
    """Project folders explicitly configured for deterministic project checks."""
    values = list(MONITOR_PROJECT_PATHS)
    try:
        from . import db
        raw = db.get_setting("monitor_project_paths", "")
        if str(raw or "").strip():
            values = _parse_project_paths(raw)
    except Exception:
        pass
    roots: list[Path] = []
    for item in values:
        try:
            roots.append(Path(os.path.expanduser(item)).resolve())
        except OSError:
            pass
    return roots


def safe_roots() -> list[Path]:
    roots = [p.resolve() for p in SAFE_ROOTS]
    for p in monitor_project_roots():
        if p not in roots:
            roots.append(p)
    return roots


# --------------------------------------------------------------------------- #
# Visual intelligence (shared camera / real-time vision / media / investigation)
# --------------------------------------------------------------------------- #
MEDIA_ROOT = Path(os.environ.get("PIXI_MEDIA_DIR", str(ROOT / "media"))).expanduser()
EVIDENCE_DIR = DATA / "identity_evidence"

# Sampling and throttling for the real-time vision pipeline.
VISION_PROCESS_FPS = max(0.2, min(10.0, _env_float("PIXI_VISION_PROCESS_FPS", 2.0)))
VISION_OBJECT_INTERVAL = max(0.0, _env_float("PIXI_VISION_OBJECT_INTERVAL", 1.0))
VISION_MOTION_INTERVAL = max(0.0, _env_float("PIXI_VISION_MOTION_INTERVAL", 0.25))
VISION_CONTEXT_TTL = max(2.0, _env_float("PIXI_VISION_CONTEXT_TTL", 30.0))
VISION_FRAME_HISTORY = max(2, _env_int("PIXI_VISION_FRAME_HISTORY", 12))
VISION_OBJECT_MODE = (os.environ.get("PIXI_VISION_OBJECT_MODE", "open_vocabulary") or "open_vocabulary").strip().lower()
# On-demand camera activation: the assistant's semantic vision router may ask
# the connected browser to open the shared camera only when a request actually
# needs live sight, then release it again after an idle period.
VISION_ON_DEMAND = (
    os.environ.get("PIXI_VISION_ON_DEMAND", "1").strip().lower()
    in ("1", "true", "yes", "on")
)
VISION_ACTIVATION_TIMEOUT = max(1.0, _env_float("PIXI_VISION_ACTIVATION_TIMEOUT", 7.0))
VISION_LIVE_FRESH_SEC = max(1.0, _env_float("PIXI_VISION_LIVE_FRESH_SEC", 4.0))
VISION_ASSISTANT_IDLE_SEC = max(5.0, _env_float("PIXI_VISION_ASSISTANT_IDLE_SEC", 45.0))

# Face identity investigation (public-information fallback). Off for automatic
# attempts unless explicitly enabled; an explicit user/LLM request can still
# call the controlled investigation API when a provider key is configured.
IDENTITY_INVESTIGATION_AUTO = (
    os.environ.get("PIXI_IDENTITY_INVESTIGATION_AUTO", "0").strip().lower()
    in ("1", "true", "yes", "on")
)
IDENTITY_INVESTIGATION_TTL = max(60.0, _env_float("PIXI_IDENTITY_INVESTIGATION_TTL", 3600.0))
IDENTITY_INVESTIGATION_MAX_ATTEMPTS = max(1, _env_int("PIXI_IDENTITY_INVESTIGATION_MAX_ATTEMPTS", 2))
GOOGLE_VISION_API_KEY = (
    os.environ.get("PIXI_GOOGLE_VISION_API_KEY")
    or os.environ.get("GOOGLE_VISION_API_KEY")
    or ""
).strip()
IDENTITY_FACE_MIN_PIXELS = max(32, _env_int("PIXI_IDENTITY_FACE_MIN_PIXELS", 72))
IDENTITY_BLUR_MIN_VAR = _env_float("PIXI_IDENTITY_BLUR_MIN_VAR", 35.0)
VISION_FACE_INTERVAL = max(0.0, _env_float("PIXI_VISION_FACE_INTERVAL", 0.75))
VISION_TRACK_TTL = max(0.5, _env_float("PIXI_VISION_TRACK_TTL", 4.0))
IDENTITY_EVIDENCE_MAX_BYTES = max(4096, _env_int("PIXI_IDENTITY_EVIDENCE_MAX_BYTES", 120_000))
IDENTITY_INVESTIGATION_TIMEOUT = max(3.0, _env_float("PIXI_IDENTITY_INVESTIGATION_TIMEOUT", 18.0))
IDENTITY_INVESTIGATION_CORROBORATE_DOMAINS = max(1, _env_int("PIXI_IDENTITY_CORROBORATE_DOMAINS", 2))
BING_VISUAL_SEARCH_KEY = (
    os.environ.get("PIXI_BING_VISUAL_SEARCH_KEY")
    or os.environ.get("BING_VISUAL_SEARCH_KEY")
    or ""
).strip()
SERPAPI_KEY = (
    os.environ.get("PIXI_SERPAPI_KEY")
    or os.environ.get("SERPAPI_KEY")
    or ""
).strip()

# --------------------------------------------------------------------------- #
# NVIDIA NOCA desktop automation (second/virtual monitor)
# --------------------------------------------------------------------------- #
NOCA_ENABLED = (
    os.environ.get("NOCA_ENABLED", "1").strip().lower()
    not in ("0", "false", "no", "off")
)
NOCA_RUNTIME_DIR = Path(
    os.environ.get("NOCA_RUNTIME_DIR", str(ROOT / "noca_runtime"))
).expanduser()
NOCA_STATE_DIR = Path(
    os.environ.get("NOCA_STATE_DIR", str(DATA / "noca_state"))
).expanduser()
NOCA_TLS_DIR = Path(
    os.environ.get("NOCA_TLS_DIR", str(DATA / "noca_tls"))
).expanduser()
NOCA_API_BASE_URL = (os.environ.get("NOCA_API_BASE_URL") or "").strip().rstrip("/")
NOCA_API_KEY = (os.environ.get("NOCA_API_KEY") or "").strip()
OPENCODE_API_KEY = (os.environ.get("OPENCODE_API_KEY") or "").strip()
OPENCODE_BASE_URL = (os.environ.get("OPENCODE_BASE_URL") or "https://opencode.ai/zen/v1").strip().rstrip("/")
KILO_API_KEY = (os.environ.get("KILO_API_KEY") or "").strip()
KILO_BASE_URL = (os.environ.get("KILO_BASE_URL") or "https://api.kilo.ai/api/gateway").strip().rstrip("/")
OPENROUTER_API_KEY = (os.environ.get("OPENROUTER_API_KEY") or "").strip()
NVIDIA_API_KEY = (os.environ.get("NVIDIA_API_KEY") or "").strip()
GEMINI_API_KEY = (os.environ.get("GEMINI_API_KEY") or "").strip()
NOCA_MODEL = (os.environ.get("NOCA_MODEL") or "gemini/gemini-3.5-flash-lite").strip()
NOCA_MODELS = [
    m.strip()
    for m in os.environ.get(
        "NOCA_MODELS",
        ",".join([
            # Fast verified Google AI Studio vision + tool-calling models (1.3s-4.4s)
            "gemini/gemini-3.5-flash-lite",
            "gemini/gemini-3-flash-preview",
            "gemini/gemini-3.1-flash-lite",
            "gemini/gemini-3.1-flash-lite-preview",
            "gemini/gemini-helium",
            "gemini/gemini-flash-lite-latest",
            "gemini/gemma-4-26b-a4b-it",
            # Free gateway vision + tool-calling fallbacks
            "kilo/particle-ai/particle-1:free",
            "openrouter/openrouter/free",
            "openrouter/particle-ai/particle-1:free",
            "kilo/openrouter/free",
            "openrouter/google/gemma-4-31b-it:free",
            "openrouter/google/gemma-4-26b-a4b-it:free",
            "kilo/nvidia/nemotron-3.5-super-vl:free",
            "openrouter/nvidia/nemotron-3.5-super-vl:free",
            "opencode/nemotron-3.5-super-vl-free",
            # NVIDIA NIM free-tier vision models (optional)
            "nvidia/nvidia/nemotron-3.5-super-vl",
            # Fast text-only models (prioritized on non-image turns)
            "groq/openai/gpt-oss-120b",
            "groq/qwen/qwen3.8-27b",
            "kilo/kilo-auto/free",
            "opencode/deepseek-v4.1-flash-free",
            "opencode/iceman-free",
        ]),
    ).split(",")
    if m.strip()
]
NOCA_MODEL_COOLDOWN = max(60, _env_int("NOCA_MODEL_COOLDOWN", 1800))
NOCA_PLANNER_MODEL = (os.environ.get("NOCA_PLANNER_MODEL") or NOCA_MODEL).strip()
NOCA_EXECUTOR_MODEL = (os.environ.get("NOCA_EXECUTOR_MODEL") or NOCA_MODEL).strip()
NOCA_API_MODE = (os.environ.get("NOCA_API_MODE", "chat") or "chat").strip().lower()
if NOCA_API_MODE not in ("chat", "responses"):
    NOCA_API_MODE = "chat"
NOCA_COMPUTER_PORT = _env_int("NOCA_COMPUTER_PORT", 8000)
NOCA_BROWSER_PORT = _env_int("NOCA_BROWSER_PORT", 8001)
NOCA_TERMINAL_PORT = _env_int("NOCA_TERMINAL_PORT", 8002)
NOCA_ENABLE_TERMINAL = (
    os.environ.get("NOCA_ENABLE_TERMINAL", "1").strip().lower()
    not in ("0", "false", "no", "off")
)
NOCA_ENABLE_BROWSER = (
    os.environ.get("NOCA_ENABLE_BROWSER", "0").strip().lower()
    in ("1", "true", "yes", "on")
)
NOCA_APPROVE_TOOLS = (
    os.environ.get("NOCA_APPROVE_TOOLS", "1").strip().lower()
    not in ("0", "false", "no", "off")
)
NOCA_MAX_STEPS = max(1, _env_int("NOCA_MAX_STEPS", 30))
NOCA_TIMEOUT = max(30, _env_int("NOCA_TIMEOUT", 360))
# Keep Freefall and Agent S3 in the codebase as disabled fallbacks by default.
LEGACY_AUTOMATION_FALLBACK = (
    os.environ.get("PIXI_LEGACY_AUTOMATION_FALLBACK", "0").strip().lower()
    in ("1", "true", "yes", "on")
)

# --------------------------------------------------------------------------- #
# NVIDIA PersonaPlex conversation & per-user local character engine
# --------------------------------------------------------------------------- #
PERSONAPLEX_ENABLED = (
    os.environ.get("PERSONAPLEX_ENABLED", "1").strip().lower()
    not in ("0", "false", "no", "off")
)
# "auto" uses a live PersonaPlex moshi.server if reachable, otherwise stays in
# ultra-light local mode (zero 15GB weights, zero GPU required).
PERSONAPLEX_MODE = (os.environ.get("PERSONAPLEX_MODE", "auto") or "auto").strip().lower()
if PERSONAPLEX_MODE not in ("auto", "light", "server"):
    PERSONAPLEX_MODE = "auto"
PERSONAPLEX_URL = (os.environ.get("PERSONAPLEX_URL") or os.environ.get("COLAB_GATEWAY_URL") or "").strip().rstrip("/")
PERSONAPLEX_PORT = _env_int("PERSONAPLEX_PORT", 8998)
COLAB_GATEWAY_URL = (os.environ.get("COLAB_GATEWAY_URL") or PERSONAPLEX_URL or "").strip().rstrip("/")
COLAB_NOTEBOOK_URL = (os.environ.get("COLAB_NOTEBOOK_URL") or "").strip()
COLAB_VLLM_MODEL = (os.environ.get("COLAB_VLLM_MODEL") or "Qwen/Qwen2.5-VL-7B-Instruct").strip()
PERSONAPLEX_VOICE = (os.environ.get("PERSONAPLEX_VOICE") or "NATF2.pt").strip()
PERSONAPLEX_RUNTIME_DIR = Path(
    os.environ.get("PERSONAPLEX_RUNTIME_DIR", str(ROOT / "personaplex_runtime"))
).expanduser()
PERSONAPLEX_PROFILES_DIR = Path(
    os.environ.get("PERSONAPLEX_PROFILES_DIR", str(DATA / "personaplex_profiles"))
).expanduser()
HF_TOKEN = (os.environ.get("HF_TOKEN") or "").strip()

