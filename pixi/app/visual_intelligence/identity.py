"""Local-first face identity analysis built on PIXI's existing YuNet + SFace.

The local matcher in :mod:`app.face` (and its ``face_templates`` table) is
always tried first and works completely offline.  A face that does not match
an enrolled local profile is reported as ``UNKNOWN``.  Any internet fallback
is owned by the separate :mod:`investigation` service and is never required
for local recognition.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from typing import Any

import numpy as np

from .. import config, db
from .types import IdentityStatus

log = logging.getLogger("pixi.vision.identity")

_FACE_LOCK = threading.Lock()
_template_cache: dict[str, Any] = {"at": 0.0, "items": []}
_TEMPLATE_CACHE_TTL = 1.5


def _threshold() -> float:
    try:
        return float(db.get_setting("face_threshold", str(config.FACE_THRESHOLD)) or config.FACE_THRESHOLD)
    except Exception:
        return float(config.FACE_THRESHOLD)


def _templates_cached() -> list[dict[str, Any]]:
    now = time.time()
    cache = _template_cache
    if cache["items"] and now - float(cache["at"]) < _TEMPLATE_CACHE_TTL:
        return cache["items"]
    try:
        from .. import face

        items = face._templates()
    except Exception as exc:
        log.debug("face templates lookup failed: %s", exc)
        items = []
    cache["at"] = now
    cache["items"] = items
    return items


def invalidate_template_cache() -> None:
    _template_cache["at"] = 0.0
    _template_cache["items"] = []


def _face_crop_jpeg(image: np.ndarray, bbox: list[int], quality: int = 88) -> bytes:
    import cv2

    h, w = image.shape[:2]
    x1, y1, x2, y2 = [int(v) for v in bbox]
    bw, bh = max(1, x2 - x1), max(1, y2 - y1)
    mx, my = int(bw * 0.28), int(bh * 0.28)
    cx1, cy1 = max(0, x1 - mx), max(0, y1 - my)
    cx2, cy2 = min(w, x2 + mx), min(h, y2 + my)
    crop = image[cy1:cy2, cx1:cx2]
    if crop.size == 0:
        return b""
    # Evidence only needs a modestly sized face; keep the upload tiny.
    max_side = 220
    ch, cw = crop.shape[:2]
    if max(ch, cw) > max_side:
        scale = max_side / float(max(ch, cw))
        crop = cv2.resize(crop, (max(1, int(cw * scale)), max(1, int(ch * scale))), interpolation=cv2.INTER_AREA)
    ok, encoded = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    return bytes(encoded) if ok else b""


class IdentityResolver:
    """Detect faces, match them locally and classify unresolved identities."""

    def analyze(
        self,
        image: np.ndarray,
        *,
        ts: float | None = None,
        session_id: str = "",
        tracker: Any = None,
        include_crops: bool = False,
        max_faces: int = 8,
    ) -> list[dict[str, Any]]:
        if image is None or getattr(image, "size", 0) == 0:
            return []
        ts = float(ts if ts is not None else time.time())
        try:
            from .. import face
        except Exception as exc:
            log.debug("face module unavailable: %s", exc)
            return []
        try:
            with _FACE_LOCK:
                detector, recognizer = face._engines()
                img = image
                h, w = img.shape[:2]
                detector.setInputSize((w, h))
                _, faces = detector.detect(img)
                if faces is None or len(faces) == 0:
                    return []
                rows = sorted(faces, key=lambda f: float(f[2]) * float(f[3]), reverse=True)[:max_faces]
                templates = _templates_cached()
                threshold = _threshold()
                out: list[dict[str, Any]] = []
                for row in rows:
                    fx, fy, fw, fh = [float(v) for v in row[:4]]
                    score = float(row[-1]) if len(row) >= 15 else 0.0
                    if fw < 8 or fh < 8:
                        continue
                    aligned = recognizer.alignCrop(img, row)
                    feat = recognizer.feature(aligned).flatten().astype(np.float32)
                    norm = float(np.linalg.norm(feat))
                    if norm <= 1e-9:
                        continue
                    feat /= norm
                    best_name, best_score = None, -1.0
                    for t in templates:
                        emb = t.get("embedding")
                        if emb is None:
                            continue
                        try:
                            s = float(np.dot(feat, emb))
                        except Exception:
                            continue
                        if s > best_score:
                            best_score, best_name = s, str(t.get("name") or "")
                    known = bool(best_name) and best_score >= threshold
                    x1, y1 = max(0, int(round(fx))), max(0, int(round(fy)))
                    x2, y2 = min(w, int(round(fx + fw))), min(h, int(round(fy + fh)))
                    bbox = [x1, y1, x2, y2]
                    face_pixels = int(min(fw, fh))
                    quality = self._quality(img, bbox, face_pixels)
                    item: dict[str, Any] = {
                        "bbox": bbox,
                        "face_box": [int(round(fx)), int(round(fy)), int(round(fw)), int(round(fh))],
                        "confidence": round(score, 4),
                        "quality": quality,
                        "identity_status": (
                            IdentityStatus.LOCAL_KNOWN.value if known else IdentityStatus.UNKNOWN.value
                        ),
                        "recognized_identity": best_name if known else None,
                        "recognition_confidence": round(best_score, 4) if best_name else None,
                        "match_score": round(best_score, 4),
                        "threshold": round(threshold, 4),
                        "recognized_locally": bool(known),
                    }
                    if include_crops:
                        item["_crop_jpeg"] = _face_crop_jpeg(img, bbox)
                    out.append(item)
                return out
        except Exception as exc:
            log.warning("local face analysis failed: %s", exc)
            return []

    @staticmethod
    def _quality(image: np.ndarray, bbox: list[int], face_pixels: int) -> dict[str, Any]:
        import cv2

        x1, y1, x2, y2 = bbox
        crop = image[max(0, y1):max(0, y2), max(0, x1):max(0, x2)]
        blur = 0.0
        if crop.size:
            gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
            blur = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        enough_size = face_pixels >= int(config.IDENTITY_FACE_MIN_PIXELS)
        sharp = blur >= float(config.IDENTITY_BLUR_MIN_VAR)
        return {
            "face_pixels": face_pixels,
            "blur_variance": round(blur, 2),
            "size_ok": bool(enough_size),
            "sharp": bool(sharp),
            "usable_for_evidence": bool(enough_size and sharp),
        }

    def analyze_with_tracking(
        self,
        image: np.ndarray,
        *,
        ts: float | None = None,
        session_id: str = "",
        tracker: Any = None,
        include_crops: bool = False,
    ) -> list[dict[str, Any]]:
        ts = float(ts if ts is not None else time.time())
        faces = self.analyze(image, ts=ts, session_id=session_id, include_crops=include_crops)
        out: list[dict[str, Any]] = []
        for face in faces:
            bbox = face["bbox"]
            track = None
            if tracker is not None:
                try:
                    track = tracker.update(bbox, ts)
                except Exception:
                    track = None
            if track:
                face["tracking_id"] = track.get("tracking_id")
                face["tracking_key"] = track.get("tracking_key") or ""
                face["first_seen"] = track.get("first_seen", ts)
                face["last_seen"] = track.get("last_seen", ts)
            else:
                seed = f"{session_id}|{bbox}|{int(ts)}".encode("utf-8", "ignore")
                face["tracking_id"] = 0
                face["tracking_key"] = hashlib.sha1(seed).hexdigest()[:12]
                face["first_seen"] = ts
                face["last_seen"] = ts
            crop = _face_crop_jpeg(image, bbox) if include_crops else b""
            if include_crops:
                face["_crop_jpeg"] = crop
            face["evidence_usable"] = bool(crop and face["quality"].get("usable_for_evidence"))
            out.append(face)
        return out

    # ------------------------------------------------------------------ #
    # authorized local teaching / enrollment
    # ------------------------------------------------------------------ #
    def enroll_authorized(
        self,
        name: str,
        image_payloads: list[bytes],
        *,
        authorized: bool = False,
        profile_id: str | None = None,
        description: str = "",
    ) -> dict[str, Any]:
        clean_name = str(name or "").strip()
        if not clean_name:
            return {"ok": False, "error": "A person name is required."}
        if not authorized:
            return {
                "ok": False,
                "error": "Explicit authorization is required before teaching a facial profile.",
                "authorization_required": True,
            }
        if len([p for p in image_payloads if p]) < 2:
            return {"ok": False, "error": "Capture at least 2 clear face photos from slightly different angles."}
        try:
            from .. import face

            res = face.enroll(clean_name, [p for p in image_payloads if p], profile_id=profile_id)
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:300]}
        invalidate_template_cache()
        return {
            "ok": True,
            "authorized": True,
            "name": clean_name,
            "templates": res.get("templates"),
            "added": res.get("added"),
            "coherence": res.get("coherence"),
            "profile_id": profile_id or "",
            "description": str(description or "")[:400],
        }

    def verify_local(self, image_jpeg: bytes) -> dict[str, Any]:
        try:
            from .. import face

            res = face.verify(image_jpeg)
            return res if isinstance(res, dict) else {"ok": False, "reason": "unavailable"}
        except Exception as exc:
            return {"ok": False, "reason": str(exc)[:200]}
