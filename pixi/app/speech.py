"""Speech orchestration and preparation for PIXI's voice.

Turns model replies into clean spoken prose (no code fences, markdown marks,
URLs read aloud as gibberish), splits long replies into sentence-sized beats
so TTS starts quickly and barge-in can stop on a sentence boundary, selects a
per-persona voice profile (with modest mood-aware delivery), chooses an
available TTS provider (Edge neural primary, optional Fish Audio, optional
Windows SAPI), generates audio and caches it on disk.

Text helpers kept for backwards compatibility:
    prose(), normalize_pronunciation(), prepare(), split_sentences(),
    beats(), chunks(), filler(), beats_with_fillers(), estimate_seconds()
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

from . import config

log = logging.getLogger("pixi.speech")

# --------------------------------------------------------------------------- #
# text cleaning / segmentation
# --------------------------------------------------------------------------- #
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.I)
_FENCE_RE = re.compile(r"```[\s\S]*?```|~~~[\s\S]*?~~~")
_INLINE_CODE_RE = re.compile(r"`([^`]*)`")
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_HTML_RE = re.compile(r"<[^>]+>")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s*", re.M)
_BULLET_RE = re.compile(r"^\s{0,3}(?:[-*+•]|\d{1,3}[.)])\s+", re.M)
_TABLE_SEP_RE = re.compile(r"^\s*\|?[\s:|-]{3,}\|?\s*$", re.M)
_EMPH_RE = re.compile(r"(\*\*|__|~~|(?<!\w)[*_](?=\S)|(?<=\S)[*_](?!\w))")
_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]+", re.UNICODE
)
_SPACE_RE = re.compile(r"[ \t\f\v]+")
_WS_RE = re.compile(r"\s+")

_ABBREV = {
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc", "e.g", "i.e",
    "no", "fig", "approx", "dept", "est", "inc", "ltd", "co", "jan", "feb", "mar",
    "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec", "a.m", "p.m",
    "u.s", "u.k", "ph.d", "mt", "ft", "oz", "lb", "hrs", "min", "max", "sec",
}

_FILLERS = {
    "thinking": ["Let me think about that.", "One moment.", "Checking now."],
    "working": ["On it.", "Working on that now.", "Give me a second."],
    "searching": ["Looking that up.", "Searching now."],
    "ack": ["Got it.", "Okay.", "Right."],
    "sorry": ["Sorry about that.", "My apologies."],
}


def prose(text: str, *, keep_code: bool = False) -> str:
    """Strip formatting that sounds bad when read aloud."""
    s = str(text or "")
    if not s.strip():
        return ""
    s = _FENCE_RE.sub(" code block " if keep_code else " ", s)
    s = _IMAGE_RE.sub("", s)
    s = _LINK_RE.sub(r"\1", s)
    s = _URL_RE.sub("", s)
    s = _HTML_RE.sub(" ", s)
    s = _INLINE_CODE_RE.sub(r"\1", s)
    s = _HEADING_RE.sub("", s)
    s = _BULLET_RE.sub("", s)
    s = _TABLE_SEP_RE.sub("", s)
    s = s.replace("|", ", ")
    s = _EMPH_RE.sub("", s)
    s = _EMOJI_RE.sub(" ", s)
    s = s.replace("\u2014", ", ").replace("\u2013", ", ")
    s = s.replace("\r", "\n")
    s = _SPACE_RE.sub(" ", s)
    lines = [_WS_RE.sub(" ", line).strip() for line in s.split("\n")]
    s = "\n".join(line for line in lines if line)
    s = s.replace("\n", ". ")
    s = re.sub(r"\.\s*\.", ".", s)
    s = re.sub(r"\s+([,.;:!?])", r"\1", s)
    s = _WS_RE.sub(" ", s).strip()
    return s


def normalize_pronunciation(text: str) -> str:
    s = str(text or "")
    s = re.sub(r"\bP\.?I\.?X\.?I\.?\b", "Piksee", s, flags=re.I)
    s = re.sub(r"\bMira\b", "Meera", s)
    return s


def prepare(text: str, max_chars: int = 1200) -> str:
    out = normalize_pronunciation(prose(text))
    if max_chars and len(out) > max_chars:
        cut = out[:max_chars]
        # Prefer ending at the last sentence boundary.
        m = list(re.finditer(r"[.!?۔؟](?:\s|$)", cut))
        if m and m[-1].end() > max_chars // 2:
            cut = cut[:m[-1].end()].strip()
        out = cut.rstrip(",;: ") + ("..." if not re.search(r"[.!?۔؟]$", cut.strip()) else "")
    return out.strip()


def split_sentences(text: str) -> list[str]:
    s = str(text or "").strip()
    if not s:
        return []
    out: list[str] = []
    buf: list[str] = []
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        buf.append(ch)
        if ch in ".!?۔؟":
            # Consume repeated terminators/quotes.
            j = i + 1
            while j < n and s[j] in ".!?۔؟\"')]":
                buf.append(s[j])
                j += 1
            if ch == ".":
                word = re.search(r"([A-Za-z.]+)$", "".join(buf[:-1]))
                token = (word.group(1) if word else "").lower().strip(".")
                # Abbreviations, initials and decimals don't end a sentence.
                if token in _ABBREV or (len(token) == 1 and token.isalpha()):
                    i = j
                    continue
                if j >= n or not (s[j].isspace()):
                    i = j
                    continue
            out.append("".join(buf).strip())
            buf = []
            i = j
            while i < n and s[i].isspace():
                i += 1
            continue
        if ch in "\n\r":
            seg = "".join(buf).strip()
            if seg:
                out.append(seg)
            buf = []
            i += 1
            continue
        i += 1
    rest = "".join(buf).strip()
    if rest:
        out.append(rest)
    return [o for o in out if o]


def beats(text: str, max_chars: int = 180) -> list[str]:
    """Split text into short spoken beats suitable for streaming TTS."""
    s = prose(text) if ("\n" in str(text or "") or "**" in str(text or "") or "```" in str(text or "")) else str(text or "").strip()
    if not s:
        return []
    max_chars = max(40, int(max_chars or 180))
    chunks: list[str] = []
    for sent in split_sentences(s):
        if len(sent) <= max_chars:
            chunks.append(sent)
            continue
        # Break long sentences at commas/semicolons/colons, then at word limits.
        parts = re.split(r"(?<=[,;:،؛])\s+", sent)
        cur = ""
        for part in parts:
            if not part:
                continue
            if cur and len(cur) + 1 + len(part) > max_chars:
                chunks.append(cur.strip())
                cur = part
            else:
                cur = f"{cur} {part}".strip()
            while len(cur) > max_chars:
                cut = cur.rfind(" ", 0, max_chars)
                if cut <= 0:
                    cut = max_chars
                chunks.append(cur[:cut].strip())
                cur = cur[cut:].strip()
        if cur.strip():
            chunks.append(cur.strip())
    return [c for c in chunks if c]


def chunks(text: str, *, max_chars: int = 900, beat_chars: int = 180) -> list[str]:
    """Full TTS plan: cleaned prose, split into beats, capped at max_chars total."""
    clean = prepare(text, max_chars=max_chars)
    if not clean:
        return []
    out: list[str] = []
    used = 0
    for beat in beats(clean, max_chars=beat_chars):
        if used + len(beat) + 1 > max_chars:
            remain = max_chars - used
            if remain > 0:
                out.append(beat[:remain].rstrip())
            break
        out.append(beat)
        used += len(beat) + 1
    return out


def filler(kind: str = "thinking", turn: int = 0) -> str:
    """A short natural beat before a slower reply (deterministic per turn)."""
    options = _FILLERS.get(str(kind or "thinking").lower()) or _FILLERS["thinking"]
    return options[int(turn or 0) % len(options)]


def beats_with_fillers(text: str, mood: str = "") -> list[dict[str, str]]:
    """Return beats with an optional short filler beat first for slow work."""
    out = [{"kind": "speech", "text": b} for b in beats(text)]
    if not out:
        return out
    return out


def estimate_seconds(text: str) -> float:
    words = len(re.findall(r"\S+", str(text or "")))
    return round(max(0.5, words / 2.7), 2)


# --------------------------------------------------------------------------- #
# errors
# --------------------------------------------------------------------------- #
class SpeechError(RuntimeError):
    """Structured TTS error carrying an HTTP status and machine code."""

    def __init__(self, message: str, *, code: str = "tts_error",
                 status: int = 502, provider: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.status = int(status)
        self.provider = provider


# --------------------------------------------------------------------------- #
# persona voice profiles
# --------------------------------------------------------------------------- #
VOICE_PROFILES: dict[str, dict[str, Any]] = {
    "pixi": {
        "label": "Pixi - warm", "rate": "+2%", "pitch": "+4Hz", "tone": "warm",
        "default_language": "en", "style": "warm",
        "browser_rate": 1.02, "browser_pitch": 1.12,
        "voices": {
            "en": "en-GB-SoniaNeural", "hi": "hi-IN-SwaraNeural",
            "ur": "ur-PK-UzmaNeural", "roman": "en-IN-NeerjaNeural",
        },
    },
    # Atlas: crisp, brisk British voice (not slow/lazy).
    "atlas": {
        "label": "Atlas - crisp", "rate": "+10%", "pitch": "-3Hz", "tone": "crisp",
        "default_language": "en", "style": "precise",
        "browser_rate": 1.08, "browser_pitch": 0.92,
        "voices": {
            "en": "en-GB-ThomasNeural", "hi": "hi-IN-MadhurNeural",
            "ur": "ur-PK-AsadNeural", "roman": "en-IN-PrabhatNeural",
        },
    },
    "nova": {
        "label": "Nova - bright", "rate": "+11%", "pitch": "+10Hz", "tone": "bright",
        "default_language": "en", "style": "upbeat",
        "browser_rate": 1.08, "browser_pitch": 1.18,
        "voices": {
            "en": "en-US-AvaNeural", "hi": "hi-IN-SwaraNeural",
            "ur": "ur-PK-UzmaNeural", "roman": "en-IN-NeerjaNeural",
        },
    },
    "kai": {
        "label": "Kai - calm", "rate": "+0%", "pitch": "-4Hz", "tone": "natural",
        "default_language": "en", "style": "steady",
        "browser_rate": 0.98, "browser_pitch": 0.86,
        "voices": {
            "en": "en-US-ChristopherNeural", "hi": "hi-IN-MadhurNeural",
            "ur": "ur-PK-AsadNeural", "roman": "en-IN-PrabhatNeural",
        },
    },
    "mira": {
        "label": "Mira - gentle", "rate": "-7%", "pitch": "-3Hz", "tone": "soft",
        "default_language": "en", "style": "gentle",
        "browser_rate": 0.96, "browser_pitch": 1.04,
        "voices": {
            "en": "en-US-MichelleNeural", "hi": "hi-IN-SwaraNeural",
            "ur": "ur-PK-UzmaNeural", "roman": "en-IN-NeerjaNeural",
        },
    },
    "vega": {
        "label": "Vega - vivid", "rate": "+4%", "pitch": "+6Hz", "tone": "bright",
        "default_language": "en", "style": "imaginative",
        "browser_rate": 1.03, "browser_pitch": 1.1,
        "voices": {
            "en": "en-US-AriaNeural", "hi": "hi-IN-SwaraNeural",
            "ur": "ur-PK-UzmaNeural", "roman": "en-IN-NeerjaNeural",
        },
    },
    "decepticon": {
        "label": "Decepticon - low and dry", "rate": "-4%", "pitch": "-10Hz", "tone": "warm",
        "default_language": "en", "style": "direct",
        "browser_rate": 0.95, "browser_pitch": 0.76,
        "voices": {
            "en": "en-US-ChristopherNeural", "hi": "hi-IN-MadhurNeural",
            "ur": "ur-PK-AsadNeural", "roman": "en-IN-PrabhatNeural",
        },
    },
    "ember": {
        "label": "Ember - bold", "rate": "+4%", "pitch": "+9Hz", "tone": "bright",
        "default_language": "en", "style": "bold",
        "browser_rate": 1.04, "browser_pitch": 1.08,
        "voices": {
            "en": "en-US-MichelleNeural", "hi": "hi-IN-SwaraNeural",
            "ur": "ur-PK-UzmaNeural", "roman": "en-IN-NeerjaNeural",
        },
    },
    "sage": {
        "label": "Sage - steady", "rate": "+0%", "pitch": "-2Hz", "tone": "natural",
        "default_language": "en", "style": "steady",
        "browser_rate": 0.98, "browser_pitch": 0.96,
        "voices": {
            "en": "en-US-ChristopherNeural", "hi": "hi-IN-MadhurNeural",
            "ur": "ur-PK-AsadNeural", "roman": "en-IN-PrabhatNeural",
        },
    },
}

LANG_CODES = ("en", "hi", "ur", "roman")
_LANG_ALIASES = {
    "en-us": "en", "en-gb": "en", "en-in": "en", "english": "en",
    "hi-in": "hi", "hindi": "hi",
    "ur-pk": "ur", "urdu": "ur",
    "roman-urdu": "roman", "hinglish": "roman", "roman_hindi": "roman",
    "roman_hindi": "roman",
}

# Modest mood-aware delivery shifts.  Mood changes presentation only.
MOOD_DELIVERY: dict[str, dict[str, Any]] = {
    "calm": {"rate_pct": -4, "pitch_hz": -1, "browser_rate": 0.96, "browser_pitch": -0.03, "style": "relaxed"},
    "happy": {"rate_pct": 3, "pitch_hz": 1, "browser_rate": 1.03, "browser_pitch": 0.03, "style": "warm"},
    "excited": {"rate_pct": 5, "pitch_hz": 2, "browser_rate": 1.05, "browser_pitch": 0.05, "style": "energetic"},
    "playful": {"rate_pct": 3, "pitch_hz": 2, "browser_rate": 1.03, "browser_pitch": 0.04, "style": "playful"},
    "sad": {"rate_pct": -6, "pitch_hz": -2, "browser_rate": 0.93, "browser_pitch": -0.04, "style": "gentle"},
    "tired": {"rate_pct": -8, "pitch_hz": -2, "browser_rate": 0.92, "browser_pitch": -0.04, "style": "soft"},
    "stressed": {"rate_pct": -5, "pitch_hz": -1, "browser_rate": 0.95, "browser_pitch": -0.03, "style": "grounded"},
    "anxious": {"rate_pct": -5, "pitch_hz": -1, "browser_rate": 0.95, "browser_pitch": -0.03, "style": "grounded"},
    "angry": {"rate_pct": -3, "pitch_hz": -1, "browser_rate": 0.97, "browser_pitch": -0.02, "style": "calm"},
    "curious": {"rate_pct": 2, "pitch_hz": 1, "browser_rate": 1.02, "browser_pitch": 0.03, "style": "expressive"},
    "urgent": {"rate_pct": 6, "pitch_hz": 0, "browser_rate": 1.06, "browser_pitch": 0.0, "style": "direct"},
    "neutral": {"rate_pct": 0, "pitch_hz": 0, "browser_rate": 1.0, "browser_pitch": 0.0, "style": "natural"},
}


def _mood_label(mood: Any) -> str:
    if isinstance(mood, dict):
        return str(mood.get("label") or "").strip().lower()
    return str(mood or "").strip().lower()


def _parse_pct(value: Any) -> float:
    m = re.search(r"([+-]?\d+(?:\.\d+)?)", str(value or "0"))
    return float(m.group(1)) if m else 0.0


def _parse_hz(value: Any) -> float:
    m = re.search(r"([+-]?\d+(?:\.\d+)?)", str(value or "0"))
    return float(m.group(1)) if m else 0.0


def _fmt_pct(value: float) -> str:
    s = f"{value:+.1f}".rstrip("0").rstrip(".")
    return f"{s or '0'}%".replace("+-", "-")


def _fmt_hz(value: float) -> str:
    s = f"{value:+.1f}".rstrip("0").rstrip(".")
    return f"{s or '0'}Hz".replace("+-", "-")


def resolve_language(lang: Any = "auto", persona: dict[str, Any] | None = None,
                     profile: dict[str, Any] | None = None) -> str:
    raw = str(lang or "").strip().lower().replace("_", "-")
    if raw in ("", "auto"):
        p_lang = str((persona or {}).get("language") or "").strip().lower().replace("_", "-")
        if p_lang in ("", "auto"):
            raw = str((profile or {}).get("default_language")
                      or getattr(config, "TTS_DEFAULT_LANGUAGE", "en") or "en").lower()
        else:
            raw = p_lang
    raw = _LANG_ALIASES.get(raw, raw)
    return raw if raw in LANG_CODES else "en"


def _edge_available() -> bool:
    try:
        import edge_tts  # noqa: F401
        return True
    except Exception:
        return False


def fish_api_key() -> str:
    key = (os.environ.get("FISH_API_KEY") or "").strip()
    if key:
        return key
    try:
        from . import db
        return (db.get_setting("fish_api_key", "") or "").strip()
    except Exception:
        return ""


def select_provider(profile: dict[str, Any], lang: str | None = None) -> str:
    """Pick a TTS provider. Existing Edge TTS stays the primary option."""
    explicit = str(profile.get("provider") or "").strip().lower()
    if explicit in ("sapi", "browser"):
        return explicit
    requested = str(getattr(config, "TTS_PROVIDER", "auto") or "auto").strip().lower()
    lang = str(lang or profile.get("lang") or "en").lower()
    fish_key = fish_api_key()
    fish_ready = bool(profile.get("fish_reference_id") and fish_key and lang == "en")
    sapi_name = str(profile.get("voice_name") or "").strip()
    if requested.startswith("sapi"):
        if sapi_name:
            return "sapi"
        if explicit == "sapi":
            return "sapi"
        return "edge" if _edge_available() else "sapi"
    if requested.startswith("fish"):
        if fish_ready:
            return "fish"
        return "edge" if _edge_available() else "fish"
    if requested.startswith("edge"):
        return "edge"
    # auto: edge primary, fish only when explicitly configured on the profile
    # and a key exists, SAPI for installed laptop voice ids.
    if fish_ready:
        return "fish"
    if _edge_available():
        return "edge"
    if sapi_name:
        return "sapi"
    return explicit or "edge"


def _adjust_rate(rate: str, delta_pct: float) -> str:
    return _fmt_pct(_parse_pct(rate) + delta_pct)


def _adjust_pitch(pitch: str, delta_hz: float) -> str:
    return _fmt_hz(_parse_hz(pitch) + delta_hz)


def _resolve_tone(tone: str, persona_tone: str = "", profile_tone: str = "",
                  style: str = "", delivery_style: str = "") -> str:
    """Pick the tone preset: explicit > persona > profile default > mood > style."""
    from . import voice_dsp
    for candidate in (tone, persona_tone, profile_tone):
        if str(candidate or "").strip():
            return voice_dsp.normalize_tone(candidate)
    for candidate in (delivery_style, style):
        if candidate:
            normalized = voice_dsp.normalize_tone(candidate)
            if normalized != "natural":
                return normalized
    return "natural"


def _pitch_value(value: Any) -> float | None:
    """Parse an optional pitch value (Hz number or '+4Hz' string)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        m = re.search(r"[+-]?\d+(?:\.\d+)?", raw)
        return float(m.group(0)) if m else None


def _clamp_pitch_hz(value: float) -> float:
    from . import voice_dsp
    return max(voice_dsp.PITCH_MIN_HZ, min(voice_dsp.PITCH_MAX_HZ, float(value)))


def _browser_pitch_for(hz: float) -> float:
    from . import voice_dsp
    ratio = 1.0 + hz / voice_dsp.PITCH_RANGE_HZ
    return round(max(voice_dsp.PITCH_RATIO_MIN, min(voice_dsp.PITCH_RATIO_MAX, ratio)), 3)


def voice_profile(voice_id: str | None = None, *,
                  persona: dict[str, Any] | None = None,
                  lang: str = "auto",
                  mood: Any = None,
                  style: str = "",
                  tone: str = "",
                  pitch: str = "") -> dict[str, Any]:
    """Resolve a persona/voice id into a concrete speech profile."""
    persona = persona or {}
    raw_id = str(voice_id or persona.get("voice_id") or persona.get("id") or "pixi").strip()
    low = raw_id.lower()
    profile_tone = ""
    if low.startswith("sapi:"):
        name = raw_id[5:].strip()
        profile: dict[str, Any] = {
            "id": raw_id, "provider": "sapi", "kind": "sapi",
            "label": name, "voice": raw_id, "voice_name": name,
            "rate": "+0%", "pitch": "+0Hz", "tone": "",
            "style": "natural",
            "browser_rate": 1.0, "browser_pitch": 1.0,
            "default_language": resolve_language(lang, persona),
        }
    elif low.startswith("browser:"):
        name = raw_id[8:].strip()
        profile = {
            "id": raw_id, "provider": "browser", "kind": "browser",
            "label": name, "voice": raw_id, "voice_name": name,
            "rate": "+0%", "pitch": "+0Hz", "tone": "",
            "style": "natural",
            "browser_rate": 1.0, "browser_pitch": 1.0,
            "default_language": resolve_language(lang, persona),
        }
    else:
        key = low if low in VOICE_PROFILES else "pixi"
        base = VOICE_PROFILES[key]
        resolved_lang = resolve_language(lang, persona, base)
        voices = base.get("voices") or {}
        voice = voices.get(resolved_lang) or voices.get("en") or ""
        persona_style = str(
            style
            or persona.get("voice_style")
            or persona.get("delivery")
            or (persona.get("voice") if str(persona.get("voice") or "") in MOOD_DELIVERY else "")
            or base.get("style")
            or "natural"
        ).strip()
        profile_tone = str(base.get("tone") or "")
        profile = {
            "id": key, "requested_id": raw_id, "provider": base.get("provider") or "",
            "kind": "neural", "label": base.get("label") or key,
            "voice": voice, "voice_name": voice, "lang": resolved_lang,
            "rate": base.get("rate") or "+0%", "pitch": base.get("pitch") or "+0Hz",
            "tone": profile_tone,
            "browser_rate": float(base.get("browser_rate") or 1.0),
            "browser_pitch": float(base.get("browser_pitch") or 1.0),
            "style": persona_style, "default_language": base.get("default_language") or "en",
            "voices": dict(voices),
        }
        if base.get("fish_reference_id"):
            profile["fish_reference_id"] = base["fish_reference_id"]
            profile["fish_model"] = base.get("fish_model", "s1")

    profile["lang"] = resolve_language(lang, persona, profile)
    profile["persona_id"] = str(persona.get("id") or "")

    # Explicit pitch overrides the persona setting; persona voice_pitch overrides
    # the built-in profile default.  Mood shifts are applied on top afterwards.
    explicit_pitch = _pitch_value(pitch)
    persona_pitch = _pitch_value(persona.get("voice_pitch"))
    if explicit_pitch is not None:
        resolved_pitch = _clamp_pitch_hz(explicit_pitch)
        profile["pitch"] = _fmt_hz(resolved_pitch)
        profile["browser_pitch"] = _browser_pitch_for(resolved_pitch)
    elif persona_pitch is not None:
        resolved_pitch = _clamp_pitch_hz(persona_pitch)
        profile["pitch"] = _fmt_hz(resolved_pitch)
        profile["browser_pitch"] = _browser_pitch_for(resolved_pitch)

    label_mood = _mood_label(mood)
    delivery = MOOD_DELIVERY.get(label_mood)
    base_style = profile.get("style") or "natural"
    if delivery:
        profile["rate"] = _adjust_rate(profile.get("rate", "+0%"), delivery["rate_pct"])
        profile["pitch"] = _adjust_pitch(profile.get("pitch", "+0Hz"), delivery["pitch_hz"])
        profile["browser_rate"] = round(float(profile.get("browser_rate", 1.0)) * delivery["browser_rate"], 3)
        profile["browser_pitch"] = round(float(profile.get("browser_pitch", 1.0)) + delivery["browser_pitch"], 3)
        profile["delivery_style"] = delivery["style"]
    else:
        profile["delivery_style"] = base_style
    profile["mood"] = label_mood
    profile["tone"] = _resolve_tone(
        tone, str(persona.get("voice_tone") or ""), profile_tone,
        base_style, profile.get("delivery_style") or "",
    )
    if not profile.get("provider") or profile.get("provider") in ("fish", "auto"):
        profile["provider"] = select_provider(profile, profile["lang"])
    return profile


def public_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """Profile metadata safe to expose through the API (no secrets)."""
    out = {k: v for k, v in profile.items() if k not in ("fish_reference_id", "voices")}
    out["has_fish_voice"] = bool(profile.get("fish_reference_id"))
    out["languages"] = sorted((profile.get("voices") or {}).keys())
    return out


def playback_metadata(profile: dict[str, Any], *, chunk_count: int = 0,
                      text_chars: int = 0) -> dict[str, Any]:
    return {
        "provider": profile.get("provider") or "",
        "voice_id": profile.get("id") or "",
        "voice": profile.get("voice") or profile.get("voice_name") or "",
        "label": profile.get("label") or "",
        "rate": profile.get("rate") or "+0%",
        "pitch": profile.get("pitch") or "+0Hz",
        "browser_rate": profile.get("browser_rate", 1.0),
        "browser_pitch": profile.get("browser_pitch", 1.0),
        "lang": profile.get("lang") or "en",
        "style": profile.get("style") or "",
        "delivery_style": profile.get("delivery_style") or "",
        "tone": profile.get("tone") or "natural",
        "mood": profile.get("mood") or "",
        "persona_id": profile.get("persona_id") or "",
        "chunk_count": int(chunk_count),
        "text_chars": int(text_chars),
    }


def provider_status() -> dict[str, Any]:
    return {
        "configured": str(getattr(config, "TTS_PROVIDER", "auto") or "auto"),
        "edge": {"available": _edge_available(), "primary": True},
        "fish": {"available": bool(fish_api_key()), "optional": True},
        "sapi": {"available": os.name == "nt", "optional": True},
        "cache_dir": str(getattr(config, "TTS_CACHE", "")),
        "cache_version": CACHE_VERSION,
    }


# --------------------------------------------------------------------------- #
# planning
# --------------------------------------------------------------------------- #
def _build_plan(text: str, *, voice_id: str | None = None,
                persona: dict[str, Any] | None = None,
                lang: str = "auto", mood: Any = None, style: str = "",
                tone: str = "", pitch: str = "",
                max_chars: int | None = None,
                beat_chars: int | None = None) -> tuple[str, list[str], dict[str, Any], dict[str, Any]]:
    profile = voice_profile(voice_id, persona=persona, lang=lang, mood=mood,
                            style=style, tone=tone, pitch=pitch)
    limit = int(max_chars if max_chars is not None else getattr(config, "TTS_MAX_CHARS", 4000) or 4000)
    beat_limit = int(beat_chars if beat_chars is not None else getattr(config, "TTS_CHUNK_CHARS", 180) or 180)
    clean = prepare(text, max_chars=max(1, limit))
    chunk_list: list[str] = []
    if clean:
        used = 0
        for beat in beats(clean, max_chars=beat_limit):
            if used + len(beat) + 1 > limit:
                remain = limit - used
                if remain > 0:
                    chunk_list.append(beat[:remain].rstrip())
                break
            chunk_list.append(beat)
            used += len(beat) + 1
    meta = playback_metadata(profile, chunk_count=len(chunk_list), text_chars=len(clean))
    return clean, [c for c in chunk_list if c], profile, meta


def plan_speech(text: str, *, voice_id: str | None = None,
                persona: dict[str, Any] | None = None,
                lang: str = "auto", mood: Any = None, style: str = "",
                tone: str = "", pitch: str = "",
                max_chars: int | None = None,
                beat_chars: int | None = None) -> dict[str, Any]:
    """Return cleaned text, ordered sentence chunks and playback metadata."""
    clean, chunk_list, profile, meta = _build_plan(
        text, voice_id=voice_id, persona=persona, lang=lang, mood=mood,
        style=style, tone=tone, pitch=pitch, max_chars=max_chars, beat_chars=beat_chars,
    )
    return {
        "ok": True,
        "text": clean,
        "chunks": chunk_list,
        "chunk_meta": [
            {"index": i, "text": c, "chars": len(c), "estimated_seconds": estimate_seconds(c)}
            for i, c in enumerate(chunk_list)
        ],
        "chunk_count": len(chunk_list),
        "meta": meta,
        "profile": public_profile(profile),
    }


def plan(text: str, **kwargs: Any) -> dict[str, Any]:
    return plan_speech(text, **kwargs)


# --------------------------------------------------------------------------- #
# caching + providers
# --------------------------------------------------------------------------- #
CACHE_VERSION = 2
_CACHE_MARKER = ".cache-version"
_LEGACY_CACHE_DIR = "legacy"
_CACHE_LOCK = threading.Lock()


def _migrate_legacy_cache(path: Path) -> None:
    """One-time move of pre-tone cache files into a ``legacy/`` subfolder.

    A version marker in the cache directory makes this idempotent across
    process restarts.  Old entries are never deleted here; they are promoted
    lazily when equivalent to the requested shaping, otherwise regenerated.
    """
    marker = path / _CACHE_MARKER
    try:
        if marker.read_text(encoding="utf-8").strip() == str(CACHE_VERSION):
            return
    except OSError:
        pass
    with _CACHE_LOCK:
        try:
            if marker.read_text(encoding="utf-8").strip() == str(CACHE_VERSION):
                return
        except OSError:
            pass
        legacy = path / _LEGACY_CACHE_DIR
        moved = 0
        for entry in list(path.iterdir()):
            if not entry.is_file() or entry.name == _CACHE_MARKER:
                continue
            if entry.suffix.lower() not in (".mp3", ".wav"):
                continue
            try:
                legacy.mkdir(parents=True, exist_ok=True)
                dest = legacy / entry.name
                if dest.exists():
                    entry.unlink(missing_ok=True)
                else:
                    entry.replace(dest)
                moved += 1
            except OSError:
                log.warning("Could not archive legacy TTS cache file %s", entry.name)
        try:
            tmp = path / f"{_CACHE_MARKER}.{uuid.uuid4().hex}.tmp"
            tmp.write_text(str(CACHE_VERSION), encoding="utf-8")
            tmp.replace(marker)
        except OSError:
            log.warning("Could not write TTS cache version marker")
        if moved:
            log.info("Archived %d legacy TTS cache file(s) (cache v%s)",
                     moved, CACHE_VERSION)


def _cache_dir() -> Path:
    path = Path(getattr(config, "TTS_CACHE", Path("data") / "tts"))
    path.mkdir(parents=True, exist_ok=True)
    _migrate_legacy_cache(path)
    return path


def legacy_cache_key(text: str, profile: dict[str, Any], provider: str) -> str:
    """Key used by the pre-tone/pitch shaping cache (for one-time promotion)."""
    provider = provider or profile.get("provider") or "edge"
    if provider == "sapi":
        ident = f"sapi|{str(profile.get('voice_name') or '').lower()}|{text}"
    elif provider == "fish":
        ident = (
            f"fish|{profile.get('fish_reference_id','')}|"
            f"{profile.get('fish_model','s1')}|{text}"
        )
    else:
        ident = (
            f"{profile.get('voice','')}|{profile.get('rate','+0%')}|"
            f"{profile.get('pitch','+0Hz')}|{text}"
        )
    return hashlib.sha1(ident.encode("utf-8")).hexdigest()


def _legacy_path(text: str, profile: dict[str, Any], provider: str,
                 legacy_dir: Path, *, pitch_override: str | None = None) -> Path:
    legacy_profile = dict(profile)
    if pitch_override is not None:
        legacy_profile["pitch"] = pitch_override
    digest = legacy_cache_key(text, legacy_profile, provider)
    if provider == "sapi":
        return legacy_dir / f"sapi-{digest}.wav"
    return legacy_dir / f"{digest}.mp3"


def _migrate_cache_entry(out: Path, text: str, profile: dict[str, Any],
                         provider: str) -> bool:
    """Promote or drop an archived legacy cache entry for this request.

    Pre-tone audio is equivalent only when no tone/pitch shaping is requested
    (and SAPI rate is unchanged, since the old SAPI key did not include rate).
    """
    legacy_dir = _cache_dir() / _LEGACY_CACHE_DIR
    if not legacy_dir.exists():
        return False
    from . import voice_dsp
    tone = voice_dsp.normalize_tone(profile.get("tone", "natural"))
    pitch_hz = _parse_hz(profile.get("pitch", "+0Hz"))
    equivalent = tone == "natural" and abs(pitch_hz) < 0.05
    if provider == "sapi":
        equivalent = equivalent and abs(_parse_pct(profile.get("rate", "+0%"))) < 0.05
    if equivalent:
        candidate = _legacy_path(text, profile, provider, legacy_dir,
                                 pitch_override="+0Hz")
        if not (candidate.exists() and candidate.stat().st_size > 0):
            return False
        with _CACHE_LOCK:
            if out.exists() and out.stat().st_size > 0:
                return True
            try:
                out.parent.mkdir(parents=True, exist_ok=True)
                candidate.replace(out)
                return out.exists() and out.stat().st_size > 0
            except OSError:
                log.warning("Could not promote legacy TTS cache entry %s", candidate.name)
                return False
    # Not equivalent to the new shaping: remove the stale legacy file so it is
    # regenerated once and cannot be picked up by a later request.
    stale = _legacy_path(text, profile, provider, legacy_dir)
    try:
        if stale.exists():
            stale.unlink(missing_ok=True)
    except OSError:
        pass
    return False


def cache_key(text: str, profile: dict[str, Any], provider: str) -> str:
    provider = provider or profile.get("provider") or "edge"
    if provider == "fish":
        ident = (
            f"fish|{profile.get('fish_reference_id','')}|{profile.get('fish_model','s1')}|"
            f"{profile.get('rate','+0%')}|{profile.get('pitch','+0Hz')}|"
            f"{profile.get('tone','natural')}|{text}"
        )
    elif provider == "sapi":
        ident = (
            f"sapi|{str(profile.get('voice_name') or '').lower()}|{profile.get('rate','+0%')}|"
            f"{profile.get('pitch','+0Hz')}|{profile.get('tone','natural')}|{text}"
        )
    else:
        ident = (
            f"{provider}|{profile.get('voice','')}|{profile.get('rate','+0%')}|"
            f"{profile.get('pitch','+0Hz')}|{profile.get('tone','natural')}|{text}"
        )
    return hashlib.sha1(ident.encode("utf-8")).hexdigest()


def cache_path_for(text: str, profile: dict[str, Any], provider: str) -> tuple[Path, str]:
    digest = cache_key(text, profile, provider)
    if provider == "sapi":
        return _cache_dir() / f"sapi-{digest}.wav", "audio/wav"
    return _cache_dir() / f"{digest}.mp3", "audio/mpeg"


def _run_powershell_encoded(script: str, timeout: float = 25.0) -> str:
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, creationflags=flags,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "PowerShell failed")[:200])
    return (proc.stdout or "").strip()


_LAPTOP_VOICES_CACHE: dict[str, Any] = {"ts": 0.0, "voices": []}
_LAPTOP_VOICES_TTL = 300.0


def list_laptop_voices() -> list[dict[str, Any]]:
    """Enumerate speech voices actually installed on this Windows machine."""
    script = r"""
$ErrorActionPreference = 'SilentlyContinue'
$out = New-Object System.Collections.ArrayList
$seen = @{}
try {
  Add-Type -AssemblyName System.Speech
  $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
  foreach ($iv in $s.GetInstalledVoices()) {
    if (-not $iv.Enabled) { continue }
    $v = $iv.VoiceInfo
    $seen[$v.Name.ToLower()] = $true
    [void]$out.Add([PSCustomObject]@{ id = ('sapi:' + $v.Name); name = $v.Name; gender = $v.Gender.ToString(); culture = $v.Culture.Name; source = 'sapi' })
  }
  $s.Dispose()
} catch {}
foreach ($p in @('HKLM:\SOFTWARE\Microsoft\Speech_OneCore\Voices\Tokens')) {
  if (Test-Path $p) {
    foreach ($k in Get-ChildItem $p) {
      $name = (Get-ItemProperty $k.PSPath).'(default)'
      if (-not $name) { continue }
      if ($seen.ContainsKey($name.ToLower())) { continue }
      $seen[$name.ToLower()] = $true
      $gender = ''; $culture = ''
      $attr = Join-Path $k.PSPath 'Attributes'
      if (Test-Path $attr) {
        $props = Get-ItemProperty $attr
        $gender = [string]$props.Gender
        try { $lcid = [int]$props.Language; if ($lcid -gt 0) { $culture = [System.Globalization.CultureInfo]::GetCultureInfo($lcid).Name } } catch {}
      }
      [void]$out.Add([PSCustomObject]@{ id = ('onecore:' + $name); name = $name; gender = $gender; culture = $culture; source = 'onecore' })
    }
  }
}
if ($out.Count -eq 0) { '[]' } else { ConvertTo-Json -InputObject @($out) -Compress }
"""
    text = _run_powershell_encoded(script, timeout=15.0)
    data = json.loads(text) if text else []
    if isinstance(data, dict):
        data = [data]
    voices: list[dict[str, Any]] = []
    for v in data or []:
        name = str(v.get("name") or "").strip()
        if not name:
            continue
        source = str(v.get("source") or "sapi")
        gender = str(v.get("gender") or "").strip().lower()
        culture = str(v.get("culture") or "").strip()
        bits = [x for x in (gender.capitalize() if gender else "", culture) if x]
        label = f"{name} - {' / '.join(bits)}" if bits else name
        voices.append({
            "id": str(v.get("id") or f"{source}:{name}"),
            "name": name,
            "label": label,
            "gender": gender,
            "culture": culture,
            "source": source,
        })
    return voices


def laptop_voices(force: bool = False) -> list[dict[str, Any]]:
    now = time.time()
    cached = _LAPTOP_VOICES_CACHE.get("voices") or []
    if not force and cached and now - float(_LAPTOP_VOICES_CACHE.get("ts") or 0) < _LAPTOP_VOICES_TTL:
        return [dict(v) for v in cached]
    try:
        voices = list_laptop_voices()
        _LAPTOP_VOICES_CACHE["ts"] = now
        _LAPTOP_VOICES_CACHE["voices"] = voices
        return [dict(v) for v in voices]
    except Exception:
        log.exception("laptop voice enumeration failed")
        return [dict(v) for v in cached]


def render_sapi_wav(text: str, voice_name: str, out: Path,
                    rate: str = "+0%", pitch: str = "+0Hz",
                    tone: str = "natural") -> None:
    """Render with Windows SAPI, then apply pitch/tone DSP locally.

    System.Speech only supports rate/volume, so the raw WAV is post-processed
    by voice_dsp (duration-preserving pitch shift + subtle tone curve).
    """
    out = Path(out)
    raw_out = out.with_name(f"{out.stem}.{uuid.uuid4().hex}.raw.wav")
    b64_text = base64.b64encode(text.encode("utf-8")).decode("ascii")
    q_voice = str(voice_name).replace("'", "''")
    q_out = str(raw_out).replace("'", "''")
    sapi_rate = int(max(-10, min(10, round(_parse_pct(rate) / 10.0))))
    rate_line = f"$s.Rate = {sapi_rate};" if sapi_rate else ""
    script = (
        "Add-Type -AssemblyName System.Speech;"
        "$ErrorActionPreference = 'Stop';"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        f"$s.SelectVoice('{q_voice}');"
        f"{rate_line}"
        f"$s.SetOutputToWaveFile('{q_out}');"
        f"$t = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{b64_text}'));"
        "$s.Speak($t);"
        "$s.Dispose();"
    )
    try:
        _run_powershell_encoded(script, timeout=35.0)
        if not raw_out.exists() or raw_out.stat().st_size < 128:
            raise RuntimeError("SAPI voice produced no audio")
        from . import voice_dsp
        voice_dsp.process_file(raw_out, out, pitch_hz=_parse_hz(pitch), tone=tone)
    except Exception:
        for p in (raw_out, out):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    finally:
        try:
            raw_out.unlink(missing_ok=True)
        except OSError:
            pass


async def _synth_edge(text: str, profile: dict[str, Any], out: Path) -> None:
    try:
        import edge_tts
    except Exception as exc:  # pragma: no cover - depends on install
        raise SpeechError(f"Neural voices unavailable: {exc}", code="unavailable",
                          status=503, provider="edge") from exc
    timeout = float(getattr(config, "TTS_EDGE_TIMEOUT", 10.0) or 10.0)
    tmp = out.with_name(f"{out.stem}.{uuid.uuid4().hex}.mp3")
    last_exc: Exception | None = None
    for _attempt in range(2):
        try:
            # Pitch/tone shaping is applied locally after synthesis (same DSP
            # pipeline as SAPI) so every provider gets consistent character
            # shaping; Edge only handles its native rate.
            comm = edge_tts.Communicate(
                text, profile.get("voice", ""),
                rate=profile.get("rate", "+0%"), pitch="+0Hz",
            )
            await asyncio.wait_for(comm.save(str(tmp)), timeout=timeout)
            if tmp.exists() and tmp.stat().st_size > 0:
                tmp.replace(out)
                return
            raise RuntimeError("Edge TTS produced no audio")
        except Exception as exc:
            last_exc = exc
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            await asyncio.sleep(0.2)
    raise SpeechError(f"Cloud voice failed: {last_exc}", code="provider_failed",
                      status=502, provider="edge") from last_exc


async def _synth_fish(text: str, profile: dict[str, Any], out: Path) -> None:
    key = fish_api_key()
    ref = profile.get("fish_reference_id")
    if not (key and ref):
        raise SpeechError("Fish Audio not configured.", code="unavailable",
                          status=503, provider="fish")
    import httpx
    timeout = float(getattr(config, "TTS_FISH_TIMEOUT", 20.0) or 20.0)
    tmp = out.with_name(f"{out.stem}.{uuid.uuid4().hex}.mp3")
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                "https://api.fish.audio/v1/tts",
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                    "model": str(profile.get("fish_model", "s1")),
                },
                json={
                    "text": text,
                    "reference_id": ref,
                    "format": "mp3",
                    "mp3_bitrate": 128,
                    "normalize": True,
                    "latency": "balanced",
                },
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"Fish Audio {resp.status_code}: {resp.text[:200]}")
            tmp.write_bytes(resp.content)
        if not tmp.exists() or tmp.stat().st_size <= 0:
            raise RuntimeError("Fish Audio produced no audio")
        tmp.replace(out)
    except Exception as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise SpeechError(f"Fish Audio failed: {exc}", code="provider_failed",
                          status=502, provider="fish") from exc


def apply_voice_dsp(path: Path, profile: dict[str, Any]) -> bool:
    """Post-process a synthesized file in place with pitch/tone DSP.

    Returns True when the audio was modified.  Failures keep the raw provider
    audio so a decode issue can never break speech output.
    """
    from . import voice_dsp
    pitch_hz = _parse_hz(profile.get("pitch", "+0Hz"))
    tone = voice_dsp.normalize_tone(profile.get("tone", "natural"))
    if abs(pitch_hz) < 0.05 and tone == "natural":
        return False
    tmp = path.with_name(f"{path.stem}.{uuid.uuid4().hex}.dsp{path.suffix}")
    try:
        voice_dsp.process_file(path, tmp, pitch_hz=pitch_hz, tone=tone)
        if tmp.exists() and tmp.stat().st_size > 0:
            tmp.replace(path)
            return True
        log.warning("DSP post-processing produced no audio for %s", path.name)
    except Exception as exc:
        log.warning("DSP post-processing failed for %s: %s", path.name, exc)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return False


async def synthesize_prepared(clean_text: str, profile: dict[str, Any], *,
                              provider: str | None = None) -> dict[str, Any]:
    """Generate (or reuse cached) audio for one already-cleaned chunk."""
    text = str(clean_text or "").strip()
    if not text:
        raise SpeechError("Empty text.", code="empty_text", status=400)
    prof = dict(profile)
    chosen = str(provider or prof.get("provider") or select_provider(prof, prof.get("lang"))).lower()
    if chosen == "browser":
        raise SpeechError("Browser voice cannot be rendered on the server.",
                          code="browser_provider", status=400, provider="browser")
    if chosen == "fish" and not (prof.get("fish_reference_id") and fish_api_key()):
        chosen = select_provider({**prof, "provider": ""}, prof.get("lang"))
    out, mime = cache_path_for(text, prof, chosen)
    cached = out.exists() and out.stat().st_size > 0
    if not cached:
        cached = _migrate_cache_entry(out, text, prof, chosen)
    fallback_from = ""
    if not cached:
        if chosen == "sapi":
            voice_name = str(prof.get("voice_name") or "").strip()
            if not voice_name:
                raise SpeechError("Missing voice name.", code="sapi_failed",
                                  status=400, provider="sapi")
            try:
                await asyncio.to_thread(
                    render_sapi_wav, text, voice_name, out,
                    prof.get("rate", "+0%"),
                    prof.get("pitch", "+0Hz"),
                    prof.get("tone", "natural"),
                )
            except Exception as exc:
                raise SpeechError(f"Laptop voice failed: {exc}", code="sapi_failed",
                                  status=502, provider="sapi") from exc
        elif chosen == "fish":
            try:
                await _synth_fish(text, prof, out)
            except SpeechError as exc:
                # Existing behaviour: fall back to Edge so a character still speaks.
                log.warning("Fish Audio failed, falling back to Edge: %s", exc)
                chosen = "edge"
                prof["provider"] = "edge"
                fallback_from = "fish"
                out, mime = cache_path_for(text, prof, chosen)
                cached = out.exists() and out.stat().st_size > 0
                if not cached:
                    cached = _migrate_cache_entry(out, text, prof, chosen)
                if not cached:
                    await _synth_edge(text, prof, out)
        else:
            chosen = "edge"
            await _synth_edge(text, prof, out)
        # Edge and Fish have no local tone control, so apply the same DSP
        # pipeline used by SAPI.  SAPI already processed its own output.
        if not cached and chosen != "sapi" and out.exists() and out.stat().st_size > 0:
            await asyncio.to_thread(apply_voice_dsp, out, prof)
    if not out.exists() or out.stat().st_size <= 0:
        raise SpeechError("Voice produced no audio.", code="provider_failed",
                          status=502, provider=chosen)
    result = {
        "ok": True,
        "path": out,
        "mime": mime,
        "provider": chosen,
        "voice": prof.get("voice") or prof.get("voice_name") or "",
        "rate": prof.get("rate", "+0%"),
        "pitch": prof.get("pitch", "+0Hz"),
        "lang": prof.get("lang") or "en",
        "cached": bool(cached),
        "cache_key": out.stem,
        "text": text,
        "clean_text": text,
        "estimated_seconds": estimate_seconds(text),
        "meta": playback_metadata({**prof, "provider": chosen}, chunk_count=1, text_chars=len(text)),
        "delivery_style": prof.get("delivery_style") or "",
        "tone": prof.get("tone") or "natural",
        "mood": prof.get("mood") or "",
    }
    if fallback_from:
        result["fallback_from"] = fallback_from
        result["meta"]["fallback_from"] = fallback_from
    return result


async def synthesize(text: str, *, voice_id: str | None = None,
                     persona: dict[str, Any] | None = None,
                     lang: str = "auto", mood: Any = None, style: str = "",
                     tone: str = "", pitch: str = "",
                     max_chars: int | None = None) -> dict[str, Any]:
    """Clean, profile and render text as a single cached audio file."""
    profile = voice_profile(voice_id, persona=persona, lang=lang, mood=mood,
                            style=style, tone=tone, pitch=pitch)
    limit = int(max_chars if max_chars is not None else getattr(config, "TTS_MAX_CHARS", 4000) or 4000)
    clean = prepare(text, max_chars=max(1, limit))
    if not clean:
        raise SpeechError("Empty text.", code="empty_text", status=400)
    return await synthesize_prepared(clean, profile)


# --------------------------------------------------------------------------- #
# streaming
# --------------------------------------------------------------------------- #
async def stream_speech(
    text: str,
    *,
    voice_id: str | None = None,
    persona: dict[str, Any] | None = None,
    lang: str = "auto",
    mood: Any = None,
    style: str = "",
    tone: str = "",
    pitch: str = "",
    max_chars: int | None = None,
    beat_chars: int | None = None,
    is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    providers_fallback: bool = True,
) -> "asyncio.AbstractAsyncIterator[dict[str, Any]]":
    """Yield NDJSON-ready frames as sentence chunks are generated in order."""
    try:
        clean, chunk_list, profile, meta = _build_plan(
            text, voice_id=voice_id, persona=persona, lang=lang, mood=mood,
            style=style, tone=tone, pitch=pitch, max_chars=max_chars, beat_chars=beat_chars,
        )
    except SpeechError as exc:
        yield {"type": "error", "ok": False, "error": str(exc), "code": exc.code,
               "status": exc.status, "fallback": "browser"}
        return
    if not chunk_list:
        yield {"type": "error", "ok": False, "error": "Empty text.",
               "code": "empty_text", "status": 400, "fallback": "browser"}
        return
    yield {
        "type": "meta", "ok": True,
        "meta": meta,
        "profile": public_profile(profile),
        "chunks": [
            {"index": i, "text": c, "chars": len(c), "estimated_seconds": estimate_seconds(c)}
            for i, c in enumerate(chunk_list)
        ],
    }
    count = len(chunk_list)
    first_failed = False
    for i, chunk in enumerate(chunk_list):
        if is_disconnected is not None:
            try:
                if await is_disconnected():
                    yield {"type": "cancelled", "ok": True, "index": i}
                    return
            except Exception:
                pass
        try:
            res = await synthesize_prepared(chunk, profile)
            raw = await asyncio.to_thread(res["path"].read_bytes)
            yield {
                "type": "chunk", "ok": True, "index": i, "count": count,
                "text": chunk, "chars": len(chunk),
                "audio": base64.b64encode(raw).decode("ascii"),
                "mime": res["mime"], "provider": res["provider"],
                "cached": res["cached"],
                "voice": res["voice"], "rate": res["rate"], "pitch": res["pitch"],
                "lang": res["lang"],
                "delivery_style": res.get("delivery_style", ""),
                "tone": res.get("tone", ""),
                "mood": res.get("mood", ""),
                "estimated_seconds": estimate_seconds(chunk),
                "fallback_from": res.get("fallback_from", ""),
            }
        except SpeechError as exc:
            yield {"type": "chunk_error", "ok": False, "index": i, "count": count,
                   "text": chunk, "error": str(exc), "code": exc.code,
                   "status": exc.status, "fallback": "browser" if providers_fallback else ""}
            if i == 0:
                first_failed = True
                break
        except Exception as exc:  # defensive: never kill the stream on one beat
            log.warning("speech chunk %s failed: %s", i, exc)
            yield {"type": "chunk_error", "ok": False, "index": i, "count": count,
                   "text": chunk, "error": str(exc), "code": "tts_error",
                   "status": 502, "fallback": "browser" if providers_fallback else ""}
            if i == 0:
                first_failed = True
                break
    yield {"type": "done", "ok": not first_failed, "chunk_count": count,
           "meta": meta, "partial": first_failed}


# --------------------------------------------------------------------------- #
# public API for endpoints
# --------------------------------------------------------------------------- #
def tts_provider_status() -> dict[str, Any]:
    """Compatibility alias used by media.py and diagnostics."""
    return provider_status()
