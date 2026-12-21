"""Audio validation, normalization, VAD and silence trimming for PIXI voice.

The browser records 16 kHz mono WAV, but WhatsApp notes and other clients can
send OGG/MP3/M4A/WebM/FLAC.  This module centralises:

* format validation and safe decoding to 16 kHz mono float PCM,
* duration measurement and configurable min/max duration enforcement,
* silence/near-silence detection,
* optional Silero VAD (only from a local model file, loaded once, no download),
* lightweight energy VAD fallback,
* removal of leading/trailing silence.

Speaker verification (MFCC + GMM in ``voice.py``) remains independent and is
still performed by the caller before any transcript can reach the agent.
"""
from __future__ import annotations

import io
import logging
import os
import threading
import time
import wave
from typing import Any

import numpy as np

from . import config

log = logging.getLogger("pixi.audio")

TARGET_SR = 16000

# Reasons returned by process_audio() on failure.  They are stable strings so
# API clients and tests can branch on them without parsing messages.
ERR_EMPTY = "empty_audio"
ERR_UNSUPPORTED = "unsupported_audio"
ERR_CORRUPTED = "corrupted_audio"
ERR_INVALID = "invalid_audio"
ERR_TOO_SHORT = "too_short"
ERR_TOO_LONG = "too_long"
ERR_SILENT = "silent"


class AudioError(ValueError):
    """Raised when an uploaded clip cannot be safely used."""

    def __init__(self, reason: str, message: str = "") -> None:
        super().__init__(message or reason)
        self.reason = reason
        self.message = message or reason


def _cfg_float(name: str, default: float) -> float:
    try:
        return float(getattr(config, name, default))
    except (TypeError, ValueError):
        return float(default)


def _cfg_int(name: str, default: int) -> int:
    try:
        return int(getattr(config, name, default))
    except (TypeError, ValueError):
        return int(default)


def _cfg_bool(name: str, default: bool) -> bool:
    value = getattr(config, name, default)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("0", "false", "no", "off", "")


def _cfg_str(name: str, default: str) -> str:
    value = getattr(config, name, default)
    return str(value or "").strip()


# --------------------------------------------------------------------------- #
# format validation / decoding
# --------------------------------------------------------------------------- #
def detect_format(raw: bytes) -> str:
    """Best-effort container sniffing from magic bytes."""
    if not raw:
        return "empty"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        return "wav"
    if raw[:4] == b"OggS":
        return "ogg"
    if raw[:4] == b"fLaC":
        return "flac"
    if len(raw) >= 8 and raw[4:8] == b"ftyp":
        return "m4a"
    if raw[:4] == b"\x1aE\xdf\xa3":
        return "webm"
    if raw[:3] == b"ID3" or (len(raw) >= 2 and raw[0] == 0xFF and (raw[1] & 0xE0) == 0xE0):
        return "mp3"
    if len(raw) >= 12 and raw[:4] == b"FORM" and raw[8:12] in (b"AIFF", b"AIFC"):
        return "aiff"
    return "unknown"


def validate_audio_bytes(raw: bytes) -> tuple[np.ndarray, int, str]:
    """Decode and validate audio bytes, returning 16 kHz mono float PCM.

    Raises ``AudioError`` with a stable reason for empty, unsupported or
    corrupted input.  Decoding reuses the existing ``stt`` converter so every
    client (browser, WhatsApp, tests) follows one decoding path.
    """
    if not raw or not isinstance(raw, (bytes, bytearray)):
        raise AudioError(ERR_EMPTY, "No audio was received.")
    raw = bytes(raw)
    fmt = detect_format(raw)
    if fmt == "empty":
        raise AudioError(ERR_EMPTY, "No audio was received.")
    try:
        from . import stt

        audio, sr = stt.decode_audio(raw)
    except Exception as exc:
        reason = ERR_UNSUPPORTED if fmt == "unknown" else ERR_CORRUPTED
        raise AudioError(reason, f"Could not decode audio: {str(exc)[:180]}") from exc

    x = np.asarray(audio, dtype=np.float64).reshape(-1)
    if x.size == 0:
        raise AudioError(ERR_EMPTY, "Decoded audio was empty.")
    if int(sr) != TARGET_SR:
        raise AudioError(ERR_INVALID, f"Unexpected sample rate {sr}.")
    if not np.isfinite(x).all():
        x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
    return x, TARGET_SR, fmt


def encode_wav(audio: np.ndarray, sr: int = TARGET_SR) -> bytes:
    """Encode mono float audio as 16-bit PCM WAV at 16 kHz."""
    x = np.asarray(audio, dtype=np.float64).reshape(-1)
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


def duration_seconds(audio: np.ndarray, sr: int = TARGET_SR) -> float:
    x = np.asarray(audio)
    if x.size == 0 or sr <= 0:
        return 0.0
    return float(x.shape[0]) / float(sr)


# --------------------------------------------------------------------------- #
# optional Silero VAD (local model only; loaded once and reused)
# --------------------------------------------------------------------------- #
_SILERO: dict[str, Any] = {
    "checked": False,
    "model": None,
    "kind": None,
    "lock": threading.Lock(),
}


def reset_silero_cache() -> None:
    """Test helper: forget the cached Silero model."""
    with _SILERO["lock"]:
        _SILERO.update(checked=False, model=None, kind=None)


def _load_silero_model() -> tuple[Any, str | None]:
    """Load a local Silero TorchScript model once.  Never downloads."""
    if _SILERO["checked"]:
        return _SILERO["model"], _SILERO["kind"]
    with _SILERO["lock"]:
        if _SILERO["checked"]:
            return _SILERO["model"], _SILERO["kind"]
        model = None
        kind = None
        enabled = _cfg_bool("VAD_ENABLED", True)
        backend = _cfg_str("VAD_BACKEND", "auto").lower() or "auto"
        model_path = _cfg_str("VAD_MODEL_PATH", "")
        if enabled and backend in ("auto", "silero") and model_path and os.path.isfile(model_path):
            if model_path.lower().endswith(".onnx"):
                # ONNX Silero models need state handling that differs between
                # v4/v5; keep the integration conservative and use the energy
                # fallback unless a TorchScript model is supplied.
                log.info("Silero ONNX model configured; using energy VAD fallback.")
            else:
                try:
                    import torch  # optional, only imported when a model exists

                    loaded = torch.jit.load(model_path, map_location="cpu")
                    loaded.eval()
                    model = loaded
                    kind = "torchscript"
                    log.info("Loaded local Silero VAD model from %s", model_path)
                except Exception as exc:  # missing torch or unreadable model
                    log.warning("Could not load Silero VAD model (%s); using energy VAD.", exc)
        _SILERO.update(checked=True, model=model, kind=kind)
        return model, kind


def _silero_probs(audio: np.ndarray, sr: int) -> np.ndarray | None:
    if sr != TARGET_SR:
        return None
    model, kind = _load_silero_model()
    if model is None or kind != "torchscript":
        return None
    try:
        import torch

        chunk = 512
        x = np.nan_to_num(np.asarray(audio, dtype=np.float32).reshape(-1),
                          nan=0.0, posinf=0.0, neginf=0.0)
        if x.size == 0:
            return np.zeros(0, dtype=np.float64)
        t = torch.from_numpy(x)
        probs: list[float] = []
        with torch.no_grad():
            if hasattr(model, "reset_states"):
                try:
                    model.reset_states()
                except Exception:
                    pass
            for start in range(0, t.numel(), chunk):
                seg = t[start:start + chunk]
                if seg.numel() < chunk:
                    seg = torch.nn.functional.pad(seg, (0, chunk - seg.numel()))
                out = model(seg, sr)
                if isinstance(out, (tuple, list)):
                    out = out[0]
                arr = out.detach().cpu().numpy().reshape(-1)
                probs.append(float(arr[-1]) if arr.size else 0.0)
        return np.asarray(probs, dtype=np.float64)
    except Exception as exc:
        log.warning("Silero VAD inference failed (%s); using energy VAD.", exc)
        return None


# --------------------------------------------------------------------------- #
# VAD + silence detection
# --------------------------------------------------------------------------- #
def _empty_vad(backend: str, duration: float) -> dict[str, Any]:
    return {
        "backend": backend,
        "has_speech": False,
        "speech_ratio": 0.0,
        "speech_ms": 0.0,
        "total_ms": round(duration * 1000.0, 1),
        "noise_floor": 0.0,
        "peak": 0.0,
        "threshold": 0.0,
        "segments": [],
    }


def _segments_from_mask(mask: np.ndarray, hop_seconds: float, total_samples: int,
                        sr: int) -> list[list[float]]:
    """Convert a boolean frame mask into merged [start_sec, end_sec] ranges."""
    segments: list[list[float]] = []
    start: int | None = None
    for i, active in enumerate(mask.tolist()):
        if active and start is None:
            start = i
        elif not active and start is not None:
            segments.append([start * hop_seconds, min(total_samples / sr, i * hop_seconds)])
            start = None
    if start is not None:
        segments.append([start * hop_seconds, min(total_samples / sr, len(mask) * hop_seconds)])
    return [[round(a, 4), round(b, 4)] for a, b in segments if b > a]


def detect_speech(audio: np.ndarray, sr: int = TARGET_SR, *,
                  threshold: float | None = None) -> dict[str, Any]:
    """Run VAD and return speech activity metadata.

    Silero is used when a local TorchScript model was configured and loaded;
    otherwise an adaptive energy VAD is used.  This is voice-activity
    detection for trimming/silence rejection, not a security control.
    """
    x = np.nan_to_num(np.asarray(audio, dtype=np.float64).reshape(-1),
                      nan=0.0, posinf=0.0, neginf=0.0)
    duration = duration_seconds(x, sr)
    if x.size == 0 or sr <= 0:
        return _empty_vad("energy", 0.0)

    peak = float(np.max(np.abs(x)))
    silence_peak = _cfg_float("VAD_SILENCE_PEAK", 0.004)
    min_speech_ms = float(_cfg_int("VAD_MIN_SPEECH_MS", 120))
    vad_enabled = _cfg_bool("VAD_ENABLED", True)

    if vad_enabled:
        probs = _silero_probs(x, sr)
        if probs is not None:
            prob_thr = _cfg_float("VAD_THRESHOLD", 0.5) if threshold is None else float(threshold)
            mask = probs >= prob_thr
            hop = 512.0 / float(sr)
            speech_ms = float(mask.sum()) * hop * 1000.0
            ratio = float(mask.mean()) if mask.size else 0.0
            has_speech = bool(peak >= silence_peak and speech_ms >= min_speech_ms)
            return {
                "backend": "silero",
                "has_speech": has_speech,
                "speech_ratio": round(ratio, 4),
                "speech_ms": round(speech_ms, 1),
                "total_ms": round(duration * 1000.0, 1),
                "noise_floor": 0.0,
                "peak": round(peak, 6),
                "threshold": round(prob_thr, 4),
                "segments": _segments_from_mask(mask, hop, x.size, sr),
            }

    frame_len = max(1, int(0.025 * sr))
    hop_len = max(1, int(0.010 * sr))
    if x.size < frame_len:
        frames = np.zeros((1, frame_len), dtype=np.float64)
        frames[0, :x.size] = x
    else:
        frames = np.lib.stride_tricks.sliding_window_view(x, frame_len)[::hop_len]
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    noise_floor = float(np.percentile(rms, 20)) if rms.size else 0.0
    loud_rms = float(np.percentile(rms, 95)) if rms.size else 0.0
    abs_floor = _cfg_float("VAD_ENERGY_FLOOR", 0.006)
    if threshold is None:
        # Adaptive threshold: above the noise floor, but capped relative to
        # the loud signal so continuous speech without pauses is not rejected.
        energy_thr = max(abs_floor, min(noise_floor * 3.0, loud_rms * 0.5))
    else:
        energy_thr = float(threshold)
    mask = rms > energy_thr
    hop = hop_len / float(sr)
    speech_ms = float(mask.sum()) * hop * 1000.0
    ratio = float(mask.mean()) if mask.size else 0.0
    has_speech = bool(peak >= silence_peak and speech_ms >= min_speech_ms)
    return {
        "backend": "energy",
        "has_speech": has_speech,
        "speech_ratio": round(ratio, 4),
        "speech_ms": round(speech_ms, 1),
        "total_ms": round(duration * 1000.0, 1),
        "noise_floor": round(noise_floor, 6),
        "peak": round(peak, 6),
        "threshold": round(energy_thr, 6),
        "segments": _segments_from_mask(mask, hop, x.size, sr),
    }


def detect_silence(audio: np.ndarray, sr: int = TARGET_SR, *,
                   threshold: float | None = None) -> dict[str, Any]:
    """Return silence/near-silence diagnostics for a clip."""
    vad = detect_speech(audio, sr, threshold=threshold)
    return {
        "is_silent": not bool(vad["has_speech"]),
        "peak": vad["peak"],
        "speech_ratio": vad["speech_ratio"],
        "speech_ms": vad["speech_ms"],
        "backend": vad["backend"],
    }


def trim_silence(audio: np.ndarray, sr: int = TARGET_SR, *,
                 vad: dict[str, Any] | None = None,
                 padding_ms: int | None = None) -> tuple[np.ndarray, bool]:
    """Remove leading/trailing silence using VAD segments.

    Returns ``(audio, trimmed)``.  If no speech is detected the original audio
    is returned so the caller can reject it as silent.
    """
    x = np.asarray(audio, dtype=np.float64).reshape(-1)
    if x.size == 0:
        return x, False
    info = vad if vad is not None else detect_speech(x, sr)
    segments = info.get("segments") or []
    if not segments:
        return x, False
    pad = _cfg_int("VAD_TRIM_PADDING_MS", 150) if padding_ms is None else int(padding_ms)
    pad_s = max(0.0, pad / 1000.0)
    start = max(0, int(round((float(segments[0][0]) - pad_s) * sr)))
    end = min(x.size, int(round((float(segments[-1][1]) + pad_s) * sr)))
    if end <= start or (start == 0 and end == x.size):
        return x, False
    return x[start:end].copy(), True


# --------------------------------------------------------------------------- #
# main processing entry point
# --------------------------------------------------------------------------- #
def process_audio(raw: bytes, *, min_duration: float | None = None,
                  max_duration: float | None = None,
                  trim: bool = True, require_speech: bool = True) -> dict[str, Any]:
    """Validate, normalize, run VAD and optionally trim an uploaded clip.

    The returned dict always has ``ok`` and ``error``.  On success it also has:

    * ``normalized_wav`` - full clip as 16 kHz mono PCM16 WAV (for speaker ID),
    * ``wav`` - VAD-trimmed clip as 16 kHz mono PCM16 WAV (for STT/mood),
    * ``duration`` / ``trimmed_duration`` in seconds,
    * ``format``, ``sample_rate``, ``channels``,
    * ``vad`` diagnostics and ``trimmed`` flag.
    """
    started = time.perf_counter()
    base: dict[str, Any] = {
        "ok": False,
        "error": "",
        "message": "",
        "format": detect_format(raw if isinstance(raw, (bytes, bytearray)) else b""),
        "sample_rate": TARGET_SR,
        "channels": 1,
        "duration": 0.0,
        "trimmed_duration": 0.0,
        "trimmed": False,
        "vad": {},
    }
    try:
        x, sr, fmt = validate_audio_bytes(raw)
    except AudioError as exc:
        base.update(error=exc.reason, message=exc.message,
                    processing_ms=round((time.perf_counter() - started) * 1000.0, 1))
        return base

    min_d = _cfg_float("AUDIO_MIN_DURATION", 0.35) if min_duration is None else float(min_duration)
    max_d = _cfg_float("AUDIO_MAX_DURATION", 120.0) if max_duration is None else float(max_duration)
    duration = duration_seconds(x, sr)
    base.update(format=fmt, duration=round(duration, 3))
    if duration < max(0.0, min_d):
        base.update(error=ERR_TOO_SHORT,
                    message=f"Recording too short ({duration:.2f}s, minimum {min_d:.2f}s).",
                    processing_ms=round((time.perf_counter() - started) * 1000.0, 1))
        return base
    if max_d > 0 and duration > max_d:
        base.update(error=ERR_TOO_LONG,
                    message=f"Recording too long ({duration:.1f}s, maximum {max_d:.1f}s).",
                    processing_ms=round((time.perf_counter() - started) * 1000.0, 1))
        return base

    vad = detect_speech(x, sr)
    base["vad"] = vad
    if require_speech and not vad.get("has_speech"):
        base.update(error=ERR_SILENT, message="No speech detected in the recording.",
                    processing_ms=round((time.perf_counter() - started) * 1000.0, 1))
        return base

    trimmed_audio = x
    did_trim = False
    if trim and vad.get("has_speech"):
        trimmed_audio, did_trim = trim_silence(x, sr, vad=vad)
    base.update({
        "ok": True,
        "error": "",
        "message": "",
        "normalized_wav": encode_wav(x, sr),
        "wav": encode_wav(trimmed_audio, sr),
        "trimmed": bool(did_trim),
        "trimmed_duration": round(duration_seconds(trimmed_audio, sr), 3),
        "processing_ms": round((time.perf_counter() - started) * 1000.0, 1),
    })
    return base


def audio_metadata(result: dict[str, Any] | None) -> dict[str, Any]:
    """JSON-safe subset of process_audio() output (no raw audio bytes)."""
    r = result or {}
    return {
        "ok": bool(r.get("ok")),
        "error": r.get("error", ""),
        "message": r.get("message", ""),
        "format": r.get("format", ""),
        "sample_rate": r.get("sample_rate", TARGET_SR),
        "channels": r.get("channels", 1),
        "duration": r.get("duration", 0.0),
        "trimmed_duration": r.get("trimmed_duration", 0.0),
        "trimmed": bool(r.get("trimmed")),
        "processing_ms": r.get("processing_ms", 0.0),
        "vad": r.get("vad") or {},
    }
