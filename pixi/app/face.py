"""Local face identity using OpenCV YuNet + SFace ONNX models.

Nothing leaves the machine.  The two models are Apache-2.0 and are downloaded
once into ./models on first use.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import numpy as np

from .config import FACE_THRESHOLD, MODELS
from . import db

_lock = threading.Lock()
_detector = None
_recognizer = None
_downloading = False

YUNET = MODELS / "face_detection_yunet_2023mar.onnx"
SFACE = MODELS / "face_recognition_sface_2021dec.onnx"

YUNET_URLS = [
    "https://huggingface.co/opencv/face_detection_yunet/resolve/main/face_detection_yunet_2023mar.onnx",
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
]
SFACE_URLS = [
    "https://huggingface.co/opencv/face_recognition_sface/resolve/main/face_recognition_sface_2021dec.onnx",
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
]


def models_ready() -> bool:
    return YUNET.exists() and SFACE.exists()


def _download(urls: list[str], dest: Path) -> None:
    import httpx

    dest.parent.mkdir(parents=True, exist_ok=True)
    last = None
    for url in urls:
        try:
            with httpx.stream("GET", url, follow_redirects=True, timeout=120) as r:
                r.raise_for_status()
                tmp = dest.with_suffix(dest.suffix + ".part")
                with open(tmp, "wb") as fh:
                    for chunk in r.iter_bytes(65536):
                        fh.write(chunk)
                size = tmp.stat().st_size
                if size < 100_000:
                    tmp.unlink(missing_ok=True)
                    raise RuntimeError(f"download too small ({size} bytes)")
                tmp.replace(dest)
                return
        except Exception as exc:  # try the next mirror
            last = exc
    raise RuntimeError(f"Could not download {dest.name}: {last}")


def ensure_models(force: bool = False) -> dict[str, Any]:
    global _downloading
    with _lock:
        if _downloading and not force:
            return {"ready": models_ready(), "busy": True}
        _downloading = True
        try:
            if force or not YUNET.exists():
                _download(YUNET_URLS, YUNET)
            if force or not SFACE.exists():
                _download(SFACE_URLS, SFACE)
        finally:
            _downloading = False
    return {"ready": models_ready(), "busy": False}


def _engines():
    global _detector, _recognizer
    if not models_ready():
        ensure_models()
    if _detector is None or _recognizer is None:
        import cv2

        _detector = cv2.FaceDetectorYN.create(
            str(YUNET), "", (320, 320), score_threshold=0.75,
            nms_threshold=0.3, top_k=50,
        )
        _recognizer = cv2.FaceRecognizerSF.create(str(SFACE), "")
    return _detector, _recognizer


def _decode(image_bytes: bytes):
    import cv2

    arr = np.frombuffer(image_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("Could not read that image.")
    return img


def embed(image_bytes: bytes) -> np.ndarray:
    cv2_ = __import__("cv2")
    det, rec = _engines()
    img = _decode(image_bytes)
    h, w = img.shape[:2]
    det.setInputSize((w, h))
    _, faces = det.detect(img)
    if faces is None or len(faces) == 0:
        raise ValueError("No face found. Face the camera in good light.")
    if len(faces) > 1:
        # use the biggest face but warn callers through meta
        faces = sorted(faces, key=lambda f: f[2] * f[3], reverse=True)
    face = faces[0]
    if face[2] < 80 or face[3] < 80:
        raise ValueError("Move closer to the camera.")
    aligned = rec.alignCrop(img, face)
    feat = rec.feature(aligned).flatten().astype(np.float32)
    feat /= max(1e-9, float(np.linalg.norm(feat)))
    return feat


def _templates() -> list[dict[str, Any]]:
    with db.connect() as conn:
        rows = conn.execute(
            """select f.id, f.embedding, p.id as profile_id, p.name
               from face_templates f join profiles p on p.id = f.profile_id
               where p.kind='face'"""
        ).fetchall()
    out = []
    for r in rows:
        out.append({
            "id": r["id"],
            "profile_id": r["profile_id"],
            "name": r["name"],
            "embedding": np.frombuffer(r["embedding"], dtype=np.float32),
        })
    return out


def any_face() -> bool:
    return bool(_templates())


def profiles() -> list[dict[str, Any]]:
    """Every enrolled face profile with its template count."""
    with db.connect() as conn:
        rows = conn.execute(
            """select p.id, p.name, count(f.id) as templates
               from profiles p left join face_templates f on f.profile_id = p.id
               where p.kind='face' group by p.id order by p.created_at"""
        ).fetchall()
    return [{"id": r["id"], "name": r["name"], "templates": int(r["templates"] or 0)} for r in rows]


def enroll(name: str, images: list[bytes], profile_id: str | None = None) -> dict[str, Any]:
    if len(images) < 2:
        raise ValueError("Capture at least 2 photos from slightly different angles.")
    embs = [embed(i) for i in images]
    # coherence: all captures should be the same person
    sims = []
    for i in range(len(embs)):
        for j in range(i + 1, len(embs)):
            sims.append(float(np.dot(embs[i], embs[j])))
    coherence = float(np.mean(sims)) if sims else 0.0
    if coherence < 0.30:
        raise ValueError(
            f"Those photos do not look like the same face (coherence {coherence:.2f}). "
            "Try again in even light, looking at the camera."
        )
    with db.connect() as conn:
        row = None
        if profile_id:
            row = conn.execute(
                "select id from profiles where kind='face' and id=?", (profile_id,)
            ).fetchone()
        if row is None:
            row = conn.execute("select id from profiles where kind='face' and name=?", (name,)).fetchone()
        profile_id = row["id"] if row else db.uid()
        if not row:
            conn.execute(
                "insert into profiles(id,kind,name,meta,created_at) values(?,?,?,?,?)",
                (profile_id, "face", name, json.dumps({"coherence": round(coherence, 3)}), db.now()),
            )
        # Adding samples appends to the existing templates instead of replacing them.
        for emb in embs:
            conn.execute(
                "insert into face_templates(id,profile_id,embedding,created_at) values(?,?,?,?)",
                (db.uid(), profile_id, emb.tobytes(), db.now()),
            )
        total = conn.execute(
            "select count(*) as n from face_templates where profile_id=?", (profile_id,)
        ).fetchone()["n"]
    db.log_event("face.enroll", {"name": name, "photos": len(images), "coherence": coherence})
    return {"ok": True, "name": name, "templates": int(total), "added": len(embs),
            "coherence": round(coherence, 3)}


def verify(image_bytes: bytes) -> dict[str, Any]:
    templates = _templates()
    if not templates:
        return {"ok": False, "reason": "not_enrolled", "score": None}
    try:
        emb = embed(image_bytes)
    except ValueError as exc:
        return {"ok": False, "reason": str(exc), "score": None}
    best = {"score": -1.0, "name": None}
    for t in templates:
        score = float(np.dot(emb, t["embedding"]))
        if score > best["score"]:
            best = {"score": score, "name": t["name"]}
    threshold = FACE_THRESHOLD
    try:
        threshold = float(db.get_setting("face_threshold", str(FACE_THRESHOLD)) or FACE_THRESHOLD)
    except ValueError:
        pass
    ok = best["score"] >= threshold
    return {
        "ok": bool(ok),
        "name": best["name"] if ok else None,
        "best": best["name"],
        "score": round(best["score"], 4),
        "threshold": threshold,
        "reason": "verified" if ok else "not_recognised",
    }
