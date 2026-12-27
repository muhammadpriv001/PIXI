"""Lightweight voice DSP for Windows SAPI output.

Windows System.Speech (SAPI desktop voices) only exposes rate and volume, not
pitch or tone.  This module post-processes the rendered WAV locally with
numpy/scipy (already project dependencies):

* ``process_file`` reads a PCM WAV, applies a duration-preserving pitch shift
  (phase-vocoder time stretch followed by resampling) and a subtle tone/EQ
  curve, then writes a 16-bit PCM WAV.

No model download, no network, no ffmpeg and no paid service are required.
"""
from __future__ import annotations

import wave
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
from scipy import signal

# Subtle tone curves.  Gains are intentionally modest so voices stay natural.
TONE_PRESETS: dict[str, dict[str, Any]] = {
    "natural": {},
    "warm": {"low_shelf": 0.20, "high_cut": 0.12},
    "soft": {"low_shelf": 0.14, "lowpass_hz": 6500},
    "bright": {"presence": 0.22, "low_cut": 0.08},
    "crisp": {"presence": 0.18, "high_boost": 0.05},
}

TONE_OPTIONS: list[dict[str, str]] = [
    {"id": "natural", "label": "Natural", "description": "Clear, uncoloured voice"},
    {"id": "warm", "label": "Warm", "description": "Fuller lows, softer highs"},
    {"id": "soft", "label": "Soft", "description": "Gentle, rounded and calm"},
    {"id": "bright", "label": "Bright", "description": "Lively presence and clarity"},
    {"id": "crisp", "label": "Crisp", "description": "Sharp, precise and direct"},
]

# Character voice presets: one click sets both tone character and pitch.
VOICE_PRESETS: list[dict[str, Any]] = [
    {"id": "balanced", "label": "Balanced", "tone": "natural", "pitch_hz": 0,
     "description": "Clear and even"},
    {"id": "warm", "label": "Warm", "tone": "warm", "pitch_hz": -3,
     "description": "Cozy and close"},
    {"id": "soft", "label": "Soft", "tone": "soft", "pitch_hz": -6,
     "description": "Gentle and calm"},
    {"id": "deep", "label": "Deep", "tone": "warm", "pitch_hz": -10,
     "description": "Low and steady"},
    {"id": "bright", "label": "Bright", "tone": "bright", "pitch_hz": 8,
     "description": "Lively and clear"},
    {"id": "playful", "label": "Playful", "tone": "bright", "pitch_hz": 10,
     "description": "Light and fun"},
    {"id": "energetic", "label": "Energetic", "tone": "bright", "pitch_hz": 14,
     "description": "Upbeat and bold"},
    {"id": "crisp", "label": "Crisp", "tone": "crisp", "pitch_hz": 3,
     "description": "Sharp and precise"},
]

PITCH_MIN_HZ = -24.0
PITCH_MAX_HZ = 24.0
PITCH_RANGE_HZ = 100.0
PITCH_RATIO_MIN = 0.55
PITCH_RATIO_MAX = 1.80

_TONE_ALIASES = {
    "relaxed": "warm", "calm": "warm", "grounded": "warm", "warm": "warm",
    "gentle": "soft", "sad": "soft", "soft": "soft",
    "bright": "bright", "energetic": "bright", "upbeat": "bright",
    "expressive": "bright", "imaginative": "bright", "bold": "bright",
    "playful": "bright",
    "crisp": "crisp", "precise": "crisp", "direct": "crisp",
    "urgent": "crisp",
    "natural": "natural", "steady": "natural", "": "natural",
}


def normalize_tone(tone: str | None) -> str:
    key = str(tone or "").strip().lower()
    return _TONE_ALIASES.get(key, "natural")


# Canonical shaping per built-in voice.  Custom characters/voices fall back to
# natural/0 Hz.  Persisting these defaults (instead of blank tone/null pitch)
# avoids ambiguous "inherit or mute?" state in older databases.
VOICE_SHAPING_DEFAULTS: dict[str, tuple[str, float]] = {
    "pixi": ("warm", 4.0),
    "atlas": ("crisp", -3.0),
    "nova": ("bright", 10.0),
    "kai": ("natural", -4.0),
    "mira": ("soft", -3.0),
    "vega": ("bright", 6.0),
    "decepticon": ("warm", -10.0),
    "ember": ("bright", 9.0),
    "sage": ("natural", -2.0),
}


def default_shaping(voice_id: str | None) -> tuple[str, float]:
    """Return ``(tone, pitch_hz)`` defaults for a voice/profile id."""
    key = str(voice_id or "").strip().lower()
    tone, pitch = VOICE_SHAPING_DEFAULTS.get(key, ("natural", 0.0))
    return tone, float(pitch)


def materialize_shaping(voice_id: str | None, tone: Any = "",
                        pitch: Any = None) -> tuple[str, float]:
    """Resolve blank tone/null pitch to the chosen voice's defaults.

    Explicit values are kept (normalized/clamped); ``0`` pitch is valid and is
    never treated as missing.
    """
    default_tone, default_pitch = default_shaping(voice_id)
    raw_tone = str(tone or "").strip()
    resolved_tone = normalize_tone(raw_tone) if raw_tone else default_tone
    if pitch is None or isinstance(pitch, bool) or str(pitch).strip() == "":
        resolved_pitch = default_pitch
    else:
        try:
            number = float(pitch)
        except (TypeError, ValueError):
            resolved_pitch = default_pitch
        else:
            resolved_pitch = max(PITCH_MIN_HZ, min(PITCH_MAX_HZ, number))
    return resolved_tone, resolved_pitch


# --------------------------------------------------------------------------- #
# WAV IO
# --------------------------------------------------------------------------- #
def _decode_pcm(raw: bytes, sampwidth: int) -> np.ndarray:
    if sampwidth == 1:
        data = np.frombuffer(raw, dtype=np.uint8).astype(np.float32)
        return (data - 128.0) / 128.0
    if sampwidth == 2:
        return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if sampwidth == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        val = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        val = np.where(val & 0x800000, val - 0x1000000, val)
        return val.astype(np.float32) / 8388608.0
    if sampwidth == 4:
        return np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    raise ValueError(f"Unsupported WAV sample width: {sampwidth}")


def read_wav(path: str | Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        channels = w.getnchannels()
        width = w.getsampwidth()
        rate = w.getframerate()
        frames = w.getnframes()
        raw = w.readframes(frames)
    data = _decode_pcm(raw, width)
    if channels > 1:
        data = data.reshape(-1, channels)
    else:
        data = data.reshape(-1, 1)
    return data.astype(np.float32), rate


def write_wav(path: str | Path, data: np.ndarray, rate: int) -> None:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    arr = np.asarray(data, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr.reshape(-1, 1)
    channels = arr.shape[1]
    pcm = np.clip(arr, -1.0, 1.0) * 32767.0
    pcm = pcm.astype("<i2").tobytes()
    with wave.open(str(out), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(int(rate))
        w.writeframes(pcm)


def _read_audio(path: str | Path) -> tuple[np.ndarray, int]:
    """Read WAV or compressed audio (MP3/OGG/FLAC) as float stereo/mono."""
    src = Path(path)
    if src.suffix.lower() == ".wav":
        try:
            data, rate = read_wav(src)
            return data.astype(np.float32), int(rate)
        except Exception:
            pass
    import soundfile as sf
    data, rate = sf.read(str(src), always_2d=True, dtype="float32")
    return data.astype(np.float32), int(rate)


def _write_audio(path: str | Path, data: np.ndarray, rate: int) -> None:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    suffix = out.suffix.lower()
    if suffix == ".wav":
        write_wav(out, data, rate)
        return
    import soundfile as sf
    arr = np.asarray(data, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr.reshape(-1, 1)
    arr = np.clip(arr, -1.0, 1.0)
    if suffix == ".mp3":
        sf.write(str(out), arr, int(rate), format="MP3", subtype="MPEG_LAYER_III")
    else:
        sf.write(str(out), arr, int(rate))


# --------------------------------------------------------------------------- #
# pitch shift (duration preserving)
# --------------------------------------------------------------------------- #
def _time_stretch(x: np.ndarray, sr: int, factor: float) -> np.ndarray:
    """Phase-vocoder time stretch.  factor > 1 makes the clip longer."""
    x = np.asarray(x, dtype=np.float64)
    n = int(len(x))
    factor = float(factor)
    if n < 64 or abs(factor - 1.0) < 1e-4:
        return x.copy()
    n_fft = 1024 if sr >= 16000 else 512
    while n_fft > 128 and n_fft > max(128, n // 2):
        n_fft //= 2
    hop_a = max(1, n_fft // 4)
    hop_s = max(1, int(round(hop_a * factor)))
    if hop_s == hop_a:
        return x.copy()
    win = signal.windows.hann(n_fft, sym=False)
    pad = n_fft
    xp = np.pad(x, (pad, pad))
    n_frames = 1 + max(0, (len(xp) - n_fft) // hop_a)
    if n_frames <= 0:
        return x.copy()
    bins = n_fft // 2 + 1
    k = np.arange(bins, dtype=np.float64)
    expected = 2.0 * np.pi * k * hop_a / n_fft
    out_len = (n_frames - 1) * hop_s + n_fft
    out = np.zeros(out_len, dtype=np.float64)
    norm = np.zeros(out_len, dtype=np.float64)
    prev_phase = None
    syn_phase = None
    for m in range(n_frames):
        start = m * hop_a
        frame = xp[start:start + n_fft]
        if len(frame) < n_fft:
            frame = np.pad(frame, (0, n_fft - len(frame)))
        spec = np.fft.rfft(frame * win, n=n_fft)
        mag = np.abs(spec)
        phase = np.angle(spec)
        if syn_phase is None:
            syn_phase = phase.copy()
        else:
            delta = phase - prev_phase - expected
            delta = (delta + np.pi) % (2.0 * np.pi) - np.pi
            omega = (expected + delta) / hop_a
            syn_phase = syn_phase + omega * hop_s
        prev_phase = phase
        y_frame = np.fft.irfft(mag * np.exp(1j * syn_phase), n=n_fft) * win
        pos = m * hop_s
        out[pos:pos + n_fft] += y_frame
        norm[pos:pos + n_fft] += win * win
    mask = norm > 1e-6
    out[mask] /= norm[mask]
    return out


def _fit_length(y: np.ndarray, n: int) -> np.ndarray:
    y = np.asarray(y, dtype=np.float64)
    if len(y) == n:
        return y
    if len(y) > n:
        return y[:n]
    return np.pad(y, (0, n - len(y)))


def pitch_shift(x: np.ndarray, sr: int, ratio: float) -> np.ndarray:
    """Shift pitch by ``ratio`` (1.05 = +5%) without changing duration."""
    ratio = float(ratio)
    if abs(ratio - 1.0) < 1e-4:
        return np.asarray(x, dtype=np.float64).copy()
    x = np.asarray(x, dtype=np.float64)
    n = len(x)
    if n < 64:
        return x.copy()
    # 1) time-stretch by ratio (keeps pitch, duration becomes n * ratio)
    stretched = _time_stretch(x, sr, ratio)
    # 2) resample back to the original length: pitch becomes ratio * original
    frac = Fraction(ratio).limit_denominator(120)
    try:
        resampled = signal.resample_poly(stretched, frac.denominator, frac.numerator)
    except Exception:
        resampled = signal.resample(stretched, max(1, n))
    return _fit_length(resampled, n)


# --------------------------------------------------------------------------- #
# tone control
# --------------------------------------------------------------------------- #
def _safe_wn(freq: float, sr: int) -> float:
    return float(min(0.98, max(0.001, freq / (sr / 2.0))))


def _sos_filter(x: np.ndarray, sr: int, kind: str, freq: Any, order: int = 2) -> np.ndarray:
    if isinstance(freq, (tuple, list)):
        wn = [_safe_wn(float(f), sr) for f in freq]
        if wn[0] >= wn[1]:
            return np.zeros_like(x)
    else:
        wn = _safe_wn(float(freq), sr)
    sos = signal.butter(order, wn, btype=kind, output="sos")
    return signal.sosfilt(sos, x)


def apply_tone(x: np.ndarray, sr: int, tone: str = "natural") -> np.ndarray:
    preset = TONE_PRESETS.get(normalize_tone(tone), {})
    if not preset:
        return np.asarray(x, dtype=np.float64).copy()
    y = np.asarray(x, dtype=np.float64).copy()
    if preset.get("low_shelf"):
        low = _sos_filter(y, sr, "lowpass", 280.0)
        y = y + float(preset["low_shelf"]) * low
    if preset.get("high_cut"):
        high = _sos_filter(y, sr, "highpass", 3500.0)
        y = y - float(preset["high_cut"]) * high
    if preset.get("low_cut"):
        low = _sos_filter(y, sr, "lowpass", 220.0)
        y = y - float(preset["low_cut"]) * low
    if preset.get("presence"):
        band = _sos_filter(y, sr, "bandpass", (1800.0, 5200.0))
        y = y + float(preset["presence"]) * band
    if preset.get("high_boost"):
        high = _sos_filter(y, sr, "highpass", 4500.0)
        y = y + float(preset["high_boost"]) * high
    if preset.get("lowpass_hz"):
        cutoff = min(float(preset["lowpass_hz"]), sr * 0.45)
        filtered = _sos_filter(y, sr, "lowpass", cutoff)
        y = 0.65 * y + 0.35 * filtered
    peak = float(np.max(np.abs(y))) if len(y) else 0.0
    if peak > 0.98:
        y = y * (0.98 / peak)
    return y


def pitch_ratio_for(pitch_hz: float) -> float:
    """Map a Hz pitch offset to a clamped duration-preserving pitch ratio.

    +10 Hz is about one semitone brighter; the wider 0.55-1.80 range allows
    strong character voices while still avoiding extreme chipmunk artefacts.
    """
    value = float(pitch_hz or 0.0)
    value = max(PITCH_MIN_HZ, min(PITCH_MAX_HZ, value))
    ratio = 1.0 + value / PITCH_RANGE_HZ
    return max(PITCH_RATIO_MIN, min(PITCH_RATIO_MAX, ratio))


def process_audio(src: str | Path, dst: str | Path, *,
                  pitch_ratio: float = 1.0,
                  tone: str = "natural") -> None:
    """Apply pitch and tone to any supported audio file.

    Output format follows the destination extension (``.wav`` writes 16-bit
    PCM WAV, ``.mp3`` writes MP3, other formats use soundfile).
    """
    data, sr = _read_audio(src)
    # Process each channel independently so stereo audio stays stereo.
    channels = [data[:, i].astype(np.float64) for i in range(data.shape[1])]
    processed = []
    for ch in channels:
        y = pitch_shift(ch, sr, pitch_ratio)
        y = apply_tone(y, sr, tone)
        processed.append(y)
    out = np.stack(processed, axis=1)
    _write_audio(dst, out, sr)


# Backwards-compatible alias for WAV-specific callers/tests.
def process_wav_file(src: str | Path, dst: str | Path, *,
                     pitch_ratio: float = 1.0,
                     tone: str = "natural") -> None:
    data, sr = read_wav(src)
    channels = [data[:, i].astype(np.float64) for i in range(data.shape[1])]
    processed = []
    for ch in channels:
        y = pitch_shift(ch, sr, pitch_ratio)
        y = apply_tone(y, sr, tone)
        processed.append(y)
    write_wav(dst, np.stack(processed, axis=1), sr)


def process_file(src: str | Path, dst: str | Path, *,
                 pitch_hz: float = 0.0,
                 tone: str = "natural") -> None:
    """Apply pitch (Hz offset) and tone preset to any rendered audio file."""
    ratio = pitch_ratio_for(pitch_hz)
    tone = normalize_tone(tone)
    if abs(ratio - 1.0) < 1e-4 and tone == "natural":
        Path(dst).write_bytes(Path(src).read_bytes())
        return
    process_audio(src, dst, pitch_ratio=ratio, tone=tone)
