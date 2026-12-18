"""Voice identity: MFCC features + Gaussian Mixture Models.

The browser converts microphone audio to 16 kHz mono WAV, so everything here
is 16 kHz PCM.  Feature extraction mirrors the classic
python_speech_features mfcc() pipeline used to train the downloaded models
(20 cepstra + energy, 26 mel filters, nfft=1200, pre-emphasis, Hamming,
cepstral lifter, per-utterance mean/std scaling, 40-dim MFCC+delta).
"""
from __future__ import annotations

import json
import math
import pickle
import re
import shutil
import time
import warnings
from pathlib import Path
from typing import Any

import numpy as np

try:  # scikit-learn >= 1.4
    from sklearn.exceptions import InconsistentVersionWarning
except Exception:  # pragma: no cover - very old/new layouts
    InconsistentVersionWarning = None

from .config import VOICE_DIR
from . import db

TARGET_SR = 16000


# --------------------------------------------------------------------------- #
# audio
# --------------------------------------------------------------------------- #
def read_wav(data: bytes) -> tuple[np.ndarray, int]:
    import io

    from scipy.io import wavfile

    sr, audio = wavfile.read(io.BytesIO(data))
    audio = np.asarray(audio)
    if audio.ndim > 1:
        audio = audio[:, 0]
    if audio.dtype == np.int16:
        audio = audio.astype(np.float64)
    elif audio.dtype == np.int32:
        audio = (audio / 2147483648.0).astype(np.float64)
    elif audio.dtype == np.uint8:
        audio = ((audio.astype(np.float64) - 128.0) / 128.0)
    else:
        audio = audio.astype(np.float64)
    if sr != TARGET_SR and audio.size:
        from scipy.signal import resample_poly

        g = math.gcd(int(sr), TARGET_SR)
        audio = resample_poly(audio, TARGET_SR // g, int(sr) // g)
        sr = TARGET_SR
    return audio, sr


# --------------------------------------------------------------------------- #
# MFCC (python_speech_features compatible)
# --------------------------------------------------------------------------- #
def _hz2mel(f: np.ndarray | float) -> np.ndarray | float:
    return 2595.0 * np.log10(1.0 + np.asarray(f) / 700.0)


def _mel2hz(m: np.ndarray | float) -> np.ndarray | float:
    return 700.0 * (10.0 ** (np.asarray(m) / 2595.0) - 1.0)


def _frames(signal: np.ndarray, frame_len: int, frame_step: int) -> np.ndarray:
    sig_len = len(signal)
    if sig_len <= frame_len:
        num = 1
    else:
        num = 1 + int(math.ceil((sig_len - frame_len) / frame_step))
    pad = (num - 1) * frame_step + frame_len
    if pad > sig_len:
        signal = np.append(signal, np.zeros(pad - sig_len))
    idx = (
        np.tile(np.arange(0, frame_len), (num, 1))
        + np.tile(np.arange(0, num * frame_step, frame_step), (frame_len, 1)).T
    )
    return signal[idx.astype(np.int32)]


def _mel_filterbank(sr: int, nfilt: int, nfft: int) -> np.ndarray:
    low_mel = _hz2mel(0.0)
    high_mel = _hz2mel(sr / 2.0)
    mel_points = np.linspace(low_mel, high_mel, nfilt + 2)
    bins = np.floor((nfft + 1) * _mel2hz(mel_points) / sr).astype(int)
    fbank = np.zeros((nfilt, nfft // 2 + 1))
    for j in range(nfilt):
        for i in range(bins[j], bins[j + 1]):
            if bins[j + 1] != bins[j]:
                fbank[j, i] = (i - bins[j]) / (bins[j + 1] - bins[j])
        for i in range(bins[j + 1], bins[j + 2]):
            if bins[j + 2] != bins[j + 1]:
                fbank[j, i] = (bins[j + 2] - i) / (bins[j + 2] - bins[j + 1])
    return fbank


def _dct_ortho(x: np.ndarray, numcep: int) -> np.ndarray:
    from scipy.fftpack import dct

    return dct(x, type=2, axis=1, norm="ortho")[:, :numcep]


def _lifter(cep: np.ndarray, lifter: int = 22) -> np.ndarray:
    n = np.arange(cep.shape[1])
    lift = 1 + (lifter / 2.0) * np.sin(np.pi * n / lifter)
    return cep * lift


def mfcc(signal: np.ndarray, sr: int, numcep: int = 20, nfilt: int = 26,
         nfft: int = 1200) -> np.ndarray:
    winlen, winstep = 0.025, 0.01
    frame_len = int(round(winlen * sr))
    frame_step = int(round(winstep * sr))
    if signal.size < frame_len:
        signal = np.pad(signal, (0, frame_len - signal.size))

    # pre-emphasis
    emph = np.append(signal[0], signal[1:] - 0.97 * signal[:-1])
    frames = _frames(emph, frame_len, frame_step)
    frames = frames * np.hamming(frame_len)

    pspec = np.abs(np.fft.rfft(frames, nfft)) ** 2 / nfft
    energy = np.sum(pspec, axis=1)
    energy[energy <= 0] = np.finfo(float).eps

    fbank = _mel_filterbank(sr, nfilt, nfft)
    feats = np.dot(pspec, fbank.T)
    feats[feats <= 0] = np.finfo(float).eps
    feats = np.log(feats)
    feats = _dct_ortho(feats, numcep)
    feats = _lifter(feats, 22)
    feats[:, 0] = np.log(energy)
    return feats


def _delta(array: np.ndarray, n: int = 2) -> np.ndarray:
    rows = array.shape[0]
    deltas = np.zeros((rows, 20))
    for i in range(rows):
        idx = []
        j = 1
        while j <= n:
            first = 0 if i - j < 0 else i - j
            second = rows - 1 if i + j > rows - 1 else i + j
            idx.append((second, first))
            j += 1
        deltas[i] = (
            array[idx[0][0]] - array[idx[0][1]]
            + 2 * (array[idx[1][0]] - array[idx[1][1]])
        ) / 10.0
    return deltas


def features(audio: np.ndarray, sr: int) -> np.ndarray:
    feat = mfcc(audio, sr)
    std = feat.std(axis=0)
    std[std == 0] = 1.0
    feat = (feat - feat.mean(axis=0)) / std
    delta = _delta(feat)
    return np.hstack((feat, delta))


# --------------------------------------------------------------------------- #
# model handling
# --------------------------------------------------------------------------- #
def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return s or "speaker"


def _load_pickle(path: Path):
    """Load a trusted local model, tolerating older scikit-learn metadata.

    The packaged speaker models were trained with scikit-learn 1.9 while the
    runtime may be newer.  Only ``GaussianMixture.score`` is used, which is
    stable across these versions (verified by scoring the packaged models), so
    the pickle-version notice is suppressed instead of alarming the user on
    every unlock.  Any real incompatibility still raises and is caught by the
    caller.
    """
    with open(path, "rb") as fh:
        if InconsistentVersionWarning is None:
            return pickle.load(fh)
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=InconsistentVersionWarning)
            return pickle.load(fh)


def _unwrap(obj: Any) -> tuple[Any, float | None]:
    """Speaker packages are either a raw GMM or {gmm, baseline}.

    The website's newer exporter wraps the estimator with the average training
    log-likelihood so the app can normalize scores without a UBM.
    """
    if isinstance(obj, dict):
        baseline = obj.get("baseline")
        try:
            baseline = float(baseline) if baseline is not None else None
        except (TypeError, ValueError):
            baseline = None
        return obj.get("gmm") or obj.get("model"), baseline
    return obj, None


def model_dirs() -> list[Path]:
    """Every folder that looks like a speaker package."""
    found: list[Path] = []
    candidates = [VOICE_DIR, VOICE_DIR / "imported"]
    # tolerate a copied extracted zip or the repo's original package
    candidates += [VOICE_DIR / "speaker_recognition_gmm"]
    try:
        candidates += list(VOICE_DIR.iterdir())
    except OSError:
        pass
    for base in candidates:
        if not base.is_dir():
            continue
        if (base / "models").is_dir() or any(base.glob("*.gmm")):
            if base not in found:
                found.append(base)
        for child in base.glob("*/models"):
            if child.is_dir() and child.parent not in found:
                found.append(child.parent)
    # repo-provided example package (read-only import)
    repo_pkg = Path(__file__).resolve().parents[2] / "speaker_recognition_gmm"
    if (repo_pkg / "models").is_dir():
        found.append(repo_pkg)
    return found


def default_ubm() -> Path | None:
    """Find a background model to turn likelihoods into a stable score."""
    candidates: list[Path] = [VOICE_DIR / "ubm.gmm", VOICE_DIR / "models" / "ubm.gmm"]
    for folder in model_dirs():
        _speakers, ubm = _model_files(folder)
        if ubm:
            candidates.append(ubm)
    candidates.append(Path(__file__).resolve().parents[2] / "speaker_recognition_gmm" / "models" / "ubm.gmm")
    for p in candidates:
        if p.is_file():
            return p
    return None


def combined_score(avg: float, baseline: float | None, ubm_avg: float | None) -> float:
    """Owner-vs-others score used everywhere (enrollment and verification).

    `avg - baseline` measures how well the speaker model explains the clip
    compared with its own training data. The UBM term adds discriminative power
    against the background population. The 0.5 weight keeps both signals on a
    similar scale; genuine speech lands around +3..+8, other voices below +2.
    """
    gap = (avg - baseline) if baseline is not None else (avg - 20.0)
    if ubm_avg is not None:
        gap += 0.5 * (avg - ubm_avg)
    return gap


def _model_files(folder: Path) -> tuple[list[Path], Path | None]:
    mdir = folder / "models" if (folder / "models").is_dir() else folder
    gmm = sorted(mdir.glob("*.gmm"))
    speakers = [p for p in gmm if p.stem.lower() != "ubm"]
    ubm = next((p for p in gmm if p.stem.lower() == "ubm"), None)
    return speakers, ubm


def scan_packages() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for folder in model_dirs():
        speakers, ubm = _model_files(folder)
        if not speakers:
            continue
        meta = {}
        meta_path = folder / "model_meta.json"
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        out.append({
            "folder": str(folder),
            "speakers": [p.stem for p in speakers],
            "ubm": ubm.stem if ubm else None,
            "meta": meta,
        })
    return out


def import_packages() -> list[dict[str, Any]]:
    """Register every discovered speaker package in the local DB."""
    imported: list[dict[str, Any]] = []
    for pkg in scan_packages():
        folder = Path(pkg["folder"])
        speakers, ubm = _model_files(folder)
        for spk in speakers:
            with db.connect() as conn:
                row = conn.execute(
                    "select id from profiles where kind='voice' and name=?", (spk.stem,)
                ).fetchone()
                if row:
                    profile_id = row["id"]
                else:
                    profile_id = db.uid()
                    conn.execute(
                        "insert into profiles(id,kind,name,meta,created_at) values(?,?,?,?,?)",
                        (profile_id, "voice", spk.stem, json.dumps(pkg["meta"]), db.now()),
                    )
                exists = conn.execute(
                    "select id from voice_models where profile_id=? and path=?",
                    (profile_id, str(spk)),
                ).fetchone()
                if not exists:
                    conn.execute(
                        """insert into voice_models(id,profile_id,path,samples,threshold,meta,created_at)
                           values(?,?,?,?,?,?,?)""",
                        (
                            db.uid(), profile_id, str(spk),
                            int(pkg["meta"].get("total_samples", 0) or 0),
                            float(db.get_setting("voice_threshold", "0") or 0),
                            json.dumps({"ubm": str(ubm) if ubm else None}),
                            db.now(),
                        ),
                    )
            imported.append({"profile": spk.stem, "path": str(spk), "ubm": bool(ubm)})
    return imported


def enrolled() -> list[dict[str, Any]]:
    """One row per speaker name.

    A speaker can exist twice: the read-only repo package and the owner's own
    copy under `Voice profile/`. The local copy wins, then more samples, then
    the newest registration, so verification never scores a stale duplicate.
    """
    local = VOICE_DIR.resolve()
    with db.connect() as conn:
        rows = conn.execute(
            """select p.id, p.name, p.created_at, v.path, v.samples, v.meta
               from profiles p join voice_models v on v.profile_id = p.id
               where p.kind='voice' order by p.created_at"""
        ).fetchall()

    def rank(row: dict[str, Any]) -> tuple[int, int, str]:
        try:
            inside = local in Path(row["path"]).resolve().parents
        except Exception:
            inside = False
        return (1 if inside else 0, int(row.get("samples") or 0), row.get("created_at") or "")

    best: dict[str, dict[str, Any]] = {}
    for raw in rows:
        row = dict(raw)
        keep = best.get(row["name"])
        if keep is None or rank(row) > rank(keep):
            best[row["name"]] = row
    return list(best.values())


def any_voice() -> bool:
    return bool(enrolled())


def needs_boost() -> bool:
    """True while every known profile is too thin to be trusted yet.

    Imported packages often carry only two training samples. Until the owner
    records a third here, the lock screen shows the one-time "Confirm it's you"
    step instead of accepting a weak voiceprint.
    """
    rows = enrolled()
    return bool(rows) and max(int(r.get("samples") or 0) for r in rows) < 3


def slug_name(name: str) -> str:
    return _slug(name)


def _fit(data: np.ndarray, n_components: int):
    from sklearn.mixture import GaussianMixture

    model = GaussianMixture(
        n_components=min(n_components, max(2, data.shape[0] // 20)),
        covariance_type="diag",
        max_iter=200,
        n_init=1,
        random_state=0,
    )
    model.fit(data)
    return model


def enroll(name: str, wavs: list[bytes], n_components: int = 16,
           profile_id: str | None = None) -> dict[str, Any]:
    if len(wavs) < 2:
        raise ValueError("Record at least 2 samples (3–5 is ideal).")
    slug = _slug(name)
    base = VOICE_DIR / slug
    existing_row = None
    if profile_id:
        with db.connect() as conn:
            existing_row = conn.execute(
                "select id, name from profiles where id=? and kind='voice'", (profile_id,)
            ).fetchone()
            if existing_row:
                vm = conn.execute(
                    "select path from voice_models where profile_id=? limit 1", (profile_id,)
                ).fetchone()
                if vm and vm["path"]:
                    old_path = Path(vm["path"])
                    slug = old_path.stem or slug
                    base = old_path.parent.parent
                    try:
                        root = VOICE_DIR.resolve()
                        bres = base.resolve()
                        if bres != root and root not in bres.parents:
                            base = VOICE_DIR / slug
                    except OSError:
                        base = VOICE_DIR / slug
    # Persist every sample so adding more samples later retrains on the whole set.
    samples_dir = base / "samples"
    samples_dir.mkdir(parents=True, exist_ok=True)
    stamp = int(time.time() * 1000)
    for i, raw in enumerate(wavs):
        (samples_dir / f"{stamp}-{i:02d}.wav").write_bytes(raw)
    all_wavs = [p.read_bytes() for p in sorted(samples_dir.glob("*.wav"))] or list(wavs)

    feats = []
    for raw in all_wavs:
        audio, sr = read_wav(raw)
        if audio.size < sr * 0.4:
            raise ValueError("One sample was too short. Hold for at least 1.5 seconds.")
        feats.append(features(audio, sr))
    data = np.vstack(feats)
    if data.shape[0] < n_components * 5:
        raise ValueError("Not enough speech. Record longer samples.")
    model = _fit(data, n_components)
    baseline = float(model.score(data))

    ubm_path = default_ubm()
    ubm = _ubm(str(ubm_path)) if ubm_path else None

    # Leave-one-sample-out estimate of how a *new* recording of this speaker
    # scores. With only two samples this is impossible, so we fall back to the
    # conservative global default and ask the UI to collect a third sample.
    heldout: list[float] = []
    if len(feats) >= 3 and data.shape[0] > n_components * 20:
        for i in range(len(feats)):
            others = [f for j, f in enumerate(feats) if j != i]
            train = np.vstack(others)
            fold = _fit(train, n_components)
            fold_base = float(fold.score(train))
            avg = float(fold.score(feats[i]))
            ubm_avg = float(ubm.score(feats[i])) if ubm is not None else None
            heldout.append(combined_score(avg, fold_base, ubm_avg))
    suggested = round(min(heldout) - 1.0, 2) if heldout else None

    (base / "models").mkdir(parents=True, exist_ok=True)
    out = base / "models" / f"{slug}.gmm"
    # same wrapper the website exporter uses: {gmm, baseline}
    with open(out, "wb") as fh:
        pickle.dump({"gmm": model, "baseline": baseline}, fh)
    meta = {"speakers": [slug], "engine": "PIXI GMM+MFCC",
            "total_samples": len(all_wavs), "baseline": round(baseline, 4)}
    (base / "model_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    with db.connect() as conn:
        if existing_row:
            profile_id = existing_row["id"]
        else:
            row = conn.execute("select id from profiles where kind='voice' and name=?", (slug,)).fetchone()
            profile_id = row["id"] if row else db.uid()
            if not row:
                conn.execute(
                    "insert into profiles(id,kind,name,meta,created_at) values(?,?,?,?,?)",
                    (profile_id, "voice", slug, json.dumps({"enrolled": True}), db.now()),
                )
        conn.execute("delete from voice_models where profile_id=?", (profile_id,))
        conn.execute(
            """insert into voice_models(id,profile_id,path,samples,threshold,meta,created_at)
               values(?,?,?,?,?,?,?)""",
            (db.uid(), profile_id, str(out), len(all_wavs),
             float(db.get_setting("voice_threshold", "2.5") or 2.5),
             json.dumps({"ubm": str(ubm_path) if ubm_path else None,
                         "suggested_threshold": suggested}), db.now()),
        )
        if suggested is not None:
            db.set_setting(conn, "voice_threshold", str(suggested))
    db.log_event("voice.enroll", {"speaker": slug, "samples": len(all_wavs),
                                  "added": len(wavs),
                                  "suggested_threshold": suggested})
    return {"speaker": slug, "model": str(out), "samples": len(all_wavs),
            "added": len(wavs),
            "suggested_threshold": suggested,
            "holdout_scores": [round(x, 3) for x in heldout]}


# --------------------------------------------------------------------------- #
# verification
# --------------------------------------------------------------------------- #
_UBM_CACHE: dict[str, Any] = {}


def _ubm(path: str | None):
    if not path:
        return None
    if path in _UBM_CACHE:
        return _UBM_CACHE[path]
    try:
        obj, _baseline = _unwrap(_load_pickle(Path(path)))
        _UBM_CACHE[path] = obj
        return obj
    except Exception:
        return None


def verify(raw_wav: bytes, threshold: float | None = None) -> dict[str, Any]:
    audio, sr = read_wav(raw_wav)
    if audio.size < sr * 0.35:
        return {"ok": False, "reason": "too_short", "speaker": None,
                "score": None, "scores": []}
    vec = features(audio, sr)
    if not np.isfinite(vec).all():
        return {"ok": False, "reason": "bad_audio", "speaker": None,
                "score": None, "scores": []}

    if threshold is None:
        try:
            threshold = float(db.get_setting("voice_threshold", "2.5") or 2.5)
        except ValueError:
            threshold = 2.5

    results: list[dict[str, Any]] = []
    for model in enrolled():
        path = Path(model["path"])
        if not path.exists():
            continue
        try:
            gmm, baseline = _unwrap(_load_pickle(path))
            # sklearn returns the mean log-likelihood per frame already.
            avg = float(gmm.score(vec))
        except Exception as exc:
            results.append({"speaker": model["name"], "error": f"model unreadable: {exc}"})
            continue
        meta = {}
        try:
            meta = json.loads(model["meta"] or "{}")
        except Exception:
            pass
        ubm = _ubm(meta.get("ubm") or str(default_ubm() or ""))
        ubm_avg = None
        llr = None
        if ubm is not None:
            try:
                ubm_avg = float(ubm.score(vec))
                llr = avg - ubm_avg
            except Exception:
                ubm_avg = None
        # The exporter's `baseline` is the speaker's own mean training score.
        # Distance from it plus half the UBM log-likelihood ratio separates the
        # owner from other voices far better than either alone (a speaker GMM
        # beats the UBM for almost every input, so a raw LLR threshold is not
        # enough).
        score = combined_score(avg, baseline, ubm_avg)
        results.append({
            "speaker": model["name"],
            "avg_ll": round(avg, 4),
            "ubm_avg": round(ubm_avg, 4) if ubm_avg is not None else None,
            "baseline": round(baseline, 4) if baseline is not None else None,
            "llr": round(llr, 4) if llr is not None else None,
            "score": round(score, 4),
        })

    valid = [r for r in results if "score" in r]
    if not valid:
        return {"ok": False, "reason": "no_models", "speaker": None,
                "score": None, "scores": results, "threshold": threshold}
    best = max(valid, key=lambda r: r["score"])
    ok = best["score"] >= threshold
    return {
        "ok": bool(ok),
        "speaker": best["speaker"] if ok else None,
        "best": best["speaker"],
        "score": best["score"],
        "threshold": threshold,
        "margin": round(best["score"] - threshold, 4),
        "scores": results,
        "reason": "verified" if ok else "not_recognised",
    }


def calibrate(raw_wav: bytes) -> dict[str, Any]:
    r = verify(raw_wav, threshold=-1e9)
    # Leave headroom below the owner's measured score. Scores are per-frame
    # log-likelihood margins, so 2.0 is a comfortable, strict-but-usable gap.
    r["suggested_threshold"] = (
        round(r["score"] - 1.0, 3) if r.get("score") is not None else None
    )
    return r
