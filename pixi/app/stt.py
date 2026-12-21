"""Speech-to-text for PIXI using Google Web Speech.

No LLM or Groq key is required.  Audio from either the browser (16 kHz WAV) or
a WhatsApp voice note (OGG/Opus, MP3, M4A, ...) is decoded locally with
libsndfile/soundfile (pydub+ffmpeg as a fallback), converted to 16 kHz mono
PCM16 WAV, and sent to Google Web Speech via ``speech_recognition``.

The same converter is used before speaker verification so a WhatsApp voice
note goes through the exact same voiceprint gate as a microphone recording.
"""
from __future__ import annotations

import io
import logging
import math
import wave
from typing import Any

import numpy as np

log = logging.getLogger("pixi.stt")

TARGET_SR = 16000

# PIXI language codes -> Google Web Speech locale names.
_LANG_LOCALES: dict[str, str] = {
    "": "en-US",
    "auto": "en-US",
    "en": "en-US",
    "en-us": "en-US",
    "en-gb": "en-GB",
    "en-in": "en-IN",
    "hi": "hi-IN",
    "ur": "ur-PK",
    "roman": "hi-IN",
}


def _locales(lang: str) -> list[str]:
    """Return locale fallbacks for a PIXI language code."""
    code = str(lang or "auto").strip().lower().replace("_", "-")
    if code in ("", "auto"):
        # Try the common languages PIXI supports; Google returns UnknownValueError
        # for a mismatch, so the next locale can be tried safely.
        return ["en-US", "hi-IN", "ur-PK"]
    if code in _LANG_LOCALES:
        primary = _LANG_LOCALES[code]
    elif len(code) == 2:
        primary = _LANG_LOCALES.get(code, "en-US")
    else:
        primary = code
    if code == "en":
        return ["en-US", "en-IN"]
    return [primary]


def decode_audio(raw: bytes) -> tuple[np.ndarray, int]:
    """Decode any common audio format to mono float64 PCM at 16 kHz."""
    if not raw:
        raise ValueError("empty audio")
    try:
        import soundfile as sf

        data, sr = sf.read(io.BytesIO(raw), dtype="float64", always_2d=True)
        if data.size == 0:
            raise ValueError("empty audio")
        mono = data.mean(axis=1)
        sr = int(sr or 0)
        if sr <= 0:
            raise ValueError("invalid sample rate")
        if sr != TARGET_SR and mono.size:
            from scipy.signal import resample_poly

            g = math.gcd(sr, TARGET_SR)
            mono = resample_poly(mono, TARGET_SR // g, sr // g)
            sr = TARGET_SR
        return np.asarray(mono, dtype=np.float64), sr
    except Exception as first_exc:
        # Fallback for formats libsndfile cannot open (e.g. some M4A/WebM):
        # pydub uses ffmpeg if it is available on the machine.
        try:
            from pydub import AudioSegment

            seg = (
                AudioSegment.from_file(io.BytesIO(raw))
                .set_frame_rate(TARGET_SR)
                .set_channels(1)
                .set_sample_width(2)
            )
            samples = np.frombuffer(seg.raw_data, dtype="<i2").astype(np.float64) / 32768.0
            if samples.size == 0:
                raise ValueError("empty audio")
            return samples, TARGET_SR
        except Exception as second_exc:
            raise ValueError(
                f"could not decode audio ({first_exc}); ffmpeg fallback failed ({second_exc})"
            ) from second_exc


def encode_wav(audio: np.ndarray, sr: int = TARGET_SR) -> bytes:
    """Encode mono float audio as 16-bit PCM WAV."""
    x = np.asarray(audio, dtype=np.float64)
    if x.ndim > 1:
        x = x.mean(axis=1)
    x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
    peak = float(np.max(np.abs(x))) if x.size else 0.0
    if peak > 1.0:
        x = x / peak
    pcm = np.clip(x * 32767.0, -32768.0, 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sr))
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def to_wav16k(raw: bytes) -> bytes:
    """Convert arbitrary audio bytes (WhatsApp OGG/Opus, MP3, WAV, ...) to WAV."""
    audio, sr = decode_audio(raw)
    return encode_wav(audio, sr)


def transcribe_google(raw: bytes, lang: str = "auto") -> tuple[str, str]:
    """Transcribe audio with Google Web Speech.

    Returns ``(text, error)``.  An empty error means success.
    No Groq key or LLM is used.
    """
    if not raw:
        return "", "empty_audio"
    try:
        audio, sr = decode_audio(raw)
    except Exception as exc:
        log.warning("audio decode failed: %s", exc)
        return "", "bad_audio"
    if audio.size < sr * 0.15:
        return "", "too_short"
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if peak < 0.004:
        return "", "silent"

    # SpeechRecognition expects raw 16-bit little-endian PCM.
    x = np.nan_to_num(audio, nan=0.0, posinf=0.0, neginf=0.0)
    if peak > 1.0:
        x = x / peak
    pcm16 = np.clip(x * 32767.0, -32768.0, 32767.0).astype("<i2").tobytes()

    try:
        import speech_recognition as sr_mod
    except Exception as exc:
        log.warning("SpeechRecognition package unavailable: %s", exc)
        return "", "stt_unavailable"

    recognizer = sr_mod.Recognizer()
    try:
        recognizer.operation_timeout = 35
    except Exception:
        pass
    audio_data = sr_mod.AudioData(pcm16, TARGET_SR, 2)
    last_error = "unknown_value"
    for locale in _locales(lang):
        try:
            text = recognizer.recognize_google(audio_data, language=locale)
            text = str(text or "").strip()
            if text:
                return text, ""
            last_error = "empty_text"
        except sr_mod.UnknownValueError:
            last_error = "unintelligible"
            continue
        except sr_mod.RequestError as exc:
            log.warning("Google Web Speech request failed: %s", exc)
            return "", "network"
        except Exception as exc:
            log.warning("Google Web Speech transcribe failed: %s", exc)
            return "", "stt_error"
    return "", last_error


def inspect_google(raw: bytes) -> dict[str, Any]:
    """Small debug helper used by tests/diagnostics."""
    text, error = transcribe_google(raw)
    return {"ok": not error and bool(text), "text": text, "error": error}
