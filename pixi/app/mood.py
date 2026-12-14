"""Mood and tone analysis for text and voice.

Text: VADER (lexicon + rules) with a multilingual keyword layer for English,
Hindi, Urdu and Roman Hindi/Urdu.

Voice: lightweight acoustic prosody - loudness, pitch range, pitch movement,
speech rate and voice quality - computed with numpy/scipy from the same
16 kHz WAV clips the speaker-ID pipeline already receives. No model download,
no audio leaves the machine.

The result is a small dict:
    {label, valence, arousal, confidence, source, signals}
``label`` is one of happy, excited, calm, neutral, curious, playful, sad,
tired, stressed, anxious, angry, frustrated.
"""
from __future__ import annotations

import math
import re
import time
from typing import Any

import numpy as np

try:  # optional but recommended; pure-python VADER
    from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
except Exception:  # pragma: no cover - offline fallback
    SentimentIntensityAnalyzer = None  # type: ignore[assignment]

_ANALYZER = SentimentIntensityAnalyzer() if SentimentIntensityAnalyzer else None

# Words that carry mood in English plus Hindi/Urdu (native and Roman).
_LEXICON: dict[str, tuple[str, ...]] = {
    "happy": (
        "happy", "great", "awesome", "amazing", "love", "lovely", "wonderful",
        "good news", "excited", "yay", "perfect", "finally", "khush", "khushi",
        "mazaa", "zabardast", "shaandar", "खुश", "खुशी", "मज़ा", "शानदार",
        "خوش", "خوشی", "مزہ", "شاندار",
    ),
    "sad": (
        "sad", "down", "upset", "lonely", "cry", "crying", "hurt", "depressed",
        "miss", "loss", "grief", "udaas", "dukhi", "rona", "tanha", "afsos",
        "उदास", "दुखी", "रोना", "तन्हा", "अफ़सोस", "اداس", "دکھی", "رونا",
        "تنہا", "افسوس",
    ),
    "tired": (
        "tired", "exhausted", "sleepy", "drained", "burnt out", "burned out",
        "no energy", "long day", "cant focus", "can't focus", "thak", "thaka",
        "neend", "sone", "थक", "थका", "नींद", "सोना", "تھک", "تھکا", "نیند", "سونا",
    ),
    "stressed": (
        "stressed", "stress", "overwhelmed", "too much", "pressure", "deadline",
        "panic", "worried", "worry", "anxious", "nervous", "pareshan", "tension",
        "bojh", "pressure", "परेशान", "तनाव", "दबाव", "बोझ", "پریشان", "تناؤ",
        "دباؤ", "بوجھ",
    ),
    "angry": (
        "angry", "furious", "mad", "annoyed", "irritated", "frustrated", "hate",
        "stupid", "useless", "ghussa", "gussa", "chid", "बकवास", "गुस्सा",
        "चिढ़", "नाराज़", "غصہ", "چڑ", "ناراض", "بکواس",
    ),
    "curious": (
        "curious", "wonder", "how does", "what if", "why does", "explain",
        "teach me", "show me", "kaise", "kyun", "kya", "जानना", "कैसे", "क्यों",
        "क्या", "جاننا", "کیسے", "کیوں", "کیا",
    ),
    "urgent": (
        "now", "quick", "quickly", "asap", "hurry", "immediately", "right now",
        "jaldi", "foran", "abhi", "जल्दी", "फ़ौरन", "अभी", "جلدی", "فوراً", "ابھی",
    ),
}

_HIGH_AROUSAL = ("!", "!!", "???", "please", "hurry", "now", "asap", "jaldi", "foran")


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


def _hits(text: str, words: tuple[str, ...]) -> int:
    n = 0
    for w in words:
        if re.search(r"[a-z]", w):
            if re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", text):
                n += 1
        elif w in text:
            n += 1
    return n


def _base(label: str = "neutral", valence: float = 0.0, arousal: float = 0.35,
          confidence: float = 0.3, source: str = "text",
          signals: list[str] | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "label": label,
        "valence": round(float(valence), 3),
        "arousal": round(float(_clamp(arousal)), 3),
        "confidence": round(float(_clamp(confidence)), 3),
        "source": source,
        "signals": (signals or [])[:6],
        **extra,
    }


# --------------------------------------------------------------------------- #
# text
# --------------------------------------------------------------------------- #
def analyze_text(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if not raw:
        return _base()
    low = raw.lower()
    scores = _ANALYZER.polarity_scores(raw) if _ANALYZER else {}
    compound = float(scores.get("compound", 0.0))

    counts = {k: _hits(low, v) for k, v in _LEXICON.items()}
    pos = counts["happy"]
    neg = counts["sad"] + counts["stressed"] + counts["angry"]
    valence = _clamp(0.72 * compound + 0.12 * (pos - neg), -1.0, 1.0)

    exclam = min(3, low.count("!"))
    questions = low.count("?")
    caps = len(re.findall(r"\b[A-Z]{3,}\b", raw))
    urgency = counts["urgent"]
    arousal = 0.30 + 0.11 * exclam + 0.05 * min(questions, 3) + 0.10 * min(caps, 2)
    arousal += 0.12 * min(urgency, 2)
    arousal -= 0.14 * counts["tired"]
    if abs(compound) > 0.5:
        arousal += 0.12

    signals: list[str] = []
    if compound > 0.35:
        signals.append("positive wording")
    if compound < -0.35:
        signals.append("negative wording")
    for key in ("happy", "sad", "tired", "stressed", "angry", "curious", "urgent"):
        if counts[key]:
            signals.append(key)

    label = "neutral"
    if counts["angry"] and (neg or compound < -0.1):
        label = "angry"
    elif counts["stressed"] and (neg or counts["stressed"] > 0):
        label = "stressed"
    elif counts["tired"]:
        label = "tired"
    elif counts["sad"] or valence < -0.38:
        label = "sad"
    elif counts["happy"] and (arousal > 0.58 or exclam):
        label = "excited"
    elif valence > 0.32 or counts["happy"]:
        label = "happy"
    elif counts["curious"] or questions and len(raw) > 12:
        label = "curious"
    elif exclam and valence > 0.1:
        label = "playful"

    if label == "neutral" and valence > 0.15:
        label = "calm"
    confidence = 0.34 + min(0.34, abs(valence) * 0.44) + 0.06 * min(3, len(signals))
    if _ANALYZER is None:
        confidence *= 0.7
        signals.append("vader missing - keyword mode")
    return _base(label, valence, arousal, confidence, "text", signals,
                 compound=round(compound, 3), words=len(raw.split()))


# --------------------------------------------------------------------------- #
# voice prosody
# --------------------------------------------------------------------------- #
def _pitch_track(x: np.ndarray, sr: int) -> np.ndarray:
    """Autocorrelation F0 for 40 ms frames; 0 marks unvoiced."""
    win = int(0.04 * sr)
    step = int(0.02 * sr)
    if len(x) < win:
        return np.array([])
    lo, hi = int(sr / 320), int(sr / 65)
    out = []
    for start in range(0, len(x) - win + 1, step):
        frame = x[start:start + win].astype(np.float64)
        frame -= frame.mean()
        rms = float(np.sqrt(np.mean(frame ** 2)))
        if rms < 0.012:
            out.append(0.0)
            continue
        corr = np.correlate(frame, frame, mode="full")[win - 1:]
        if corr[0] <= 0:
            out.append(0.0)
            continue
        corr /= corr[0]
        seg = corr[lo:hi]
        if not seg.size:
            out.append(0.0)
            continue
        lag = int(np.argmax(seg)) + lo
        if corr[lag] < 0.28:
            out.append(0.0)
        else:
            out.append(sr / lag)
    return np.asarray(out, dtype=np.float64)


def analyze_audio(data: bytes, source: str = "voice") -> dict[str, Any]:
    try:
        from .voice import read_wav

        audio, sr = read_wav(data)
    except Exception as exc:  # unreadable clip - do not break the request
        return _base(source=source, error=str(exc)[:120])

    x = np.asarray(audio, dtype=np.float64)
    if x.size < sr // 4:
        return _base(source=source, confidence=0.12, signals=["clip too short"])

    peak = float(np.max(np.abs(x))) or 1.0
    x = x / peak
    frame, step = int(0.025 * sr), int(0.010 * sr)
    if x.size < frame:
        return _base(source=source, confidence=0.15)
    frames = np.lib.stride_tricks.sliding_window_view(x, frame)[::step]
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    zcr = np.mean(np.abs(np.diff(np.signbit(frames), axis=1)), axis=1)
    floor = max(0.012, float(np.percentile(rms, 25)))
    voiced = rms > floor
    if voiced.sum() < 4:
        return _base(source=source, confidence=0.15, signals=["mostly silence"])

    loud = rms[voiced]
    energy = _clamp(float(np.percentile(loud, 90)) / 0.32)
    f0 = _pitch_track(x, sr)
    f0 = f0[f0 > 0]
    pitch_mean = float(np.median(f0)) if f0.size else 0.0
    pitch_std = float(np.std(f0)) if f0.size > 1 else 0.0
    pitch_range = (float(np.percentile(f0, 90) - np.percentile(f0, 10))
                   if f0.size > 3 else 0.0)
    # speech rate proxy: voiced-segment onsets per second
    on = np.diff(voiced.astype(np.int8))
    onsets = int(np.sum(on == 1))
    duration = max(0.5, x.size / sr)
    rate = onsets / duration
    zcr_mean = float(np.mean(zcr[voiced]))
    pitch_var = pitch_std / max(1.0, pitch_mean)

    arousal = 0.28 + 0.34 * energy + 0.22 * min(1.0, pitch_var / 0.22)
    arousal += 0.10 * min(1.0, rate / 5.0)
    if zcr_mean > 0.16:
        arousal += 0.08
    # long pauses / low loudness read as low energy
    if energy < 0.22 and pitch_var < 0.10:
        arousal -= 0.10

    signals = []
    if energy > 0.62:
        signals.append("loud voice")
    if pitch_var > 0.18:
        signals.append("wide pitch movement")
    if rate > 4.2:
        signals.append("fast speech")
    if energy < 0.22:
        signals.append("soft voice")
    if rate < 2.2:
        signals.append("slow speech")
    if zcr_mean > 0.16:
        signals.append("tense voice quality")

    if energy < 0.24 and (pitch_var < 0.10 or rate < 2.4):
        label = "tired"
    elif energy > 0.60 and pitch_var > 0.17 and zcr_mean > 0.15:
        label = "stressed"
    elif energy > 0.62 and arousal > 0.62:
        label = "excited"
    elif arousal < 0.42:
        label = "calm"
    else:
        label = "neutral"

    confidence = 0.28 + 0.30 * min(1.0, abs(arousal - 0.45) / 0.5) + 0.06 * len(signals)
    return _base(label, 0.0, arousal, confidence, source, signals,
                 energy=round(energy, 3), pitch_hz=round(pitch_mean, 1),
                 pitch_var=round(pitch_var, 3), pitch_range=round(pitch_range, 1),
                 rate=round(rate, 2), zcr=round(zcr_mean, 3))


# --------------------------------------------------------------------------- #
# fusion + prompt text
# --------------------------------------------------------------------------- #
def fuse(text_mood: dict[str, Any] | None,
         voice_mood: dict[str, Any] | None) -> dict[str, Any]:
    text_mood = text_mood or _base()
    voice_mood = voice_mood or {}
    t_label, v_label = text_mood.get("label", "neutral"), voice_mood.get("label")
    t_conf = float(text_mood.get("confidence", 0.0))
    v_conf = float(voice_mood.get("confidence", 0.0))
    labels = {"neutral", "calm"}
    label = t_label
    source = "text"
    signals = list(text_mood.get("signals") or [])
    if t_label in labels and v_label and v_label not in labels and v_conf >= 0.35:
        label, source = v_label, "voice"
    elif t_conf < 0.35 and v_label and v_conf > t_conf:
        label, source = v_label, "voice"
    if v_label and v_label != t_label and v_conf > 0.55:
        signals.append(f"voice tone: {v_label}")
        if source == "text" and label in labels:
            label = v_label
            source = "text+voice"
    confidence = max(t_conf, v_conf) if source != "text+voice" else (t_conf + v_conf) / 2 + 0.08
    return {
        "label": label,
        "valence": text_mood.get("valence", 0.0),
        "arousal": round((float(text_mood.get("arousal", 0.35)) * 0.62
                          + float(voice_mood.get("arousal", 0.4)) * 0.38), 3),
        "confidence": round(_clamp(confidence), 3),
        "source": source,
        "signals": signals[:6],
        "text": text_mood,
        "voice": voice_mood or None,
    }


_MOOD_GUIDANCE = {
    "happy": "The user sounds happy. Match a little of that warmth, but stay useful.",
    "excited": "The user is excited. Keep pace, share the energy, and give them a concrete next step.",
    "calm": "The user is calm. Stay steady and clear.",
    "neutral": "Mood is neutral. Keep your normal tone.",
    "curious": "The user is curious. Be a little more explanatory and playful, and offer depth.",
    "playful": "The user is playful. A light touch is welcome; do not overdo it.",
    "sad": "The user seems sad or low. Be gentle, acknowledge how they feel, do not rush to fix it, and offer one small next step.",
    "tired": "The user seems tired. Be brief and soft, lower the pace, and suggest the smallest useful next action.",
    "stressed": "The user seems stressed or overwhelmed. Slow down, reassure them, break the next step into one small piece, and do not pile on options.",
    "anxious": "The user seems anxious. Ground them with a calm, short answer and a clear next step.",
    "angry": "The user seems angry or frustrated. Do not mirror the anger. Acknowledge the friction, stay calm, and offer a direct fix.",
    "frustrated": "The user seems frustrated. Acknowledge it briefly, stay calm, and get straight to the fix.",
}


def prompt_block(mood: dict[str, Any] | None) -> str:
    if not mood:
        return ""
    label = str(mood.get("label") or "neutral")
    guidance = _MOOD_GUIDANCE.get(label, _MOOD_GUIDANCE["neutral"])
    details = []
    if mood.get("source") in ("voice", "text+voice") or mood.get("voice"):
        details.append("tone detected from the user's voice")
    if mood.get("signals"):
        details.append("signals: " + ", ".join(map(str, mood["signals"][:4])))
    extra = f" ({'; '.join(details)})" if details else ""
    return f"""
## User's current state
Detected mood: {label}{extra}.
{guidance}
Treat this as a hint, not a fact. If the user's words clearly contradict it, follow the words.
"""


# Most recent voice tone, so a transcript sent a moment later can use it.
_LAST_VOICE: dict[str, Any] = {"mood": None, "ts": 0.0}
_LAST_MOOD: dict[str, Any] = {"mood": None, "ts": 0.0}


def set_last_voice(m: dict[str, Any] | None) -> None:
    _LAST_VOICE["mood"] = m
    _LAST_VOICE["ts"] = time.time()


def get_last_voice(max_age: float = 30.0) -> dict[str, Any] | None:
    if not _LAST_VOICE["mood"]:
        return None
    if time.time() - float(_LAST_VOICE["ts"]) > max_age:
        return None
    return _LAST_VOICE["mood"]


def set_last(m: dict[str, Any] | None) -> None:
    _LAST_MOOD["mood"] = m
    _LAST_MOOD["ts"] = time.time()


def get_last() -> dict[str, Any] | None:
    return _LAST_MOOD["mood"]
