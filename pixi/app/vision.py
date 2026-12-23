"""AR live vision endpoints: throttled object detection + taught-object library.

The web smart box runs pose tracking entirely on-device (MediaPipe Tasks
Vision in the browser) and only calls ``POST /api/ar/detect`` for throttled
object detection.  This router keeps that path additive: it does not change any
existing AR route or the reference ``/api/detect`` response contract.
"""
from __future__ import annotations

import logging
from typing import Any, List, Optional

import cv2
import numpy as np
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool

from . import config
from .object_intelligence import db, get_object_detector

log = logging.getLogger("pixi.vision")

router = APIRouter(prefix="/api/ar")


def _decode_image(raw: bytes, max_width: int) -> Optional[np.ndarray]:
    if not raw:
        return None
    arr = np.frombuffer(raw, dtype=np.uint8)
    image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if image is None:
        return None
    h, w = image.shape[:2]
    if max_width > 0 and w > max_width:
        scale = float(max_width) / float(w)
        new_h = max(1, int(round(h * scale)))
        image = cv2.resize(image, (int(max_width), new_h), interpolation=cv2.INTER_AREA)
    return image


def _truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


@router.get("/vision/config")
async def vision_config() -> dict[str, Any]:
    return {
        "ok": True,
        "defaultMode": config.LIVE_OBJECT_DEFAULT_MODE,
        "fpsCap": config.LIVE_OBJECT_FPS_CAP,
        "frameWidth": config.LIVE_FRAME_WIDTH,
        "poseModelDefault": config.AR_POSE_MODEL,
        "poseModels": {
            "lite": "/static/models/pose_landmarker_lite.task",
            "full": "/static/models/pose_landmarker_full.task",
        },
        "maxSpecificCandidates": config.MAX_SPECIFIC_CANDIDATES,
    }


@router.get("/vision/status")
async def vision_status() -> dict[str, Any]:
    detector = get_object_detector()
    return detector.status()


def _run_detect(image: np.ndarray, mode: str, lock_mode: bool, lock_target: str,
                prompts: str, confidence: Optional[float], similarity: Optional[float]) -> dict[str, Any]:
    return get_object_detector().detect(
        image=image,
        mode=mode,
        lock_mode=lock_mode,
        lock_target=lock_target,
        prompts=prompts,
        confidence=confidence,
        similarity=similarity,
    )


@router.post("/detect")
async def ar_detect(
    file: UploadFile = File(...),
    mode: str = Form(default=""),
    lock_mode: str = Form(default="false"),
    lock_target: str = Form(default=""),
    open_vocab_prompts: str = Form(default=""),
    vocabulary: str = Form(default=""),
    confidence: Optional[float] = Form(default=None),
    similarity: Optional[float] = Form(default=None),
    max_width: int = Form(default=0),
) -> dict[str, Any]:
    raw = await file.read()
    width = int(max_width) if max_width and max_width > 0 else int(config.LIVE_FRAME_WIDTH)
    try:
        image = await run_in_threadpool(_decode_image, raw, max(160, min(width, 1920)))
    except Exception as exc:
        log.warning("AR detect decode failed: %s", exc)
        image = None
    if image is None:
        raise HTTPException(status_code=400, detail="Invalid or missing image file")

    prompts = open_vocab_prompts or vocabulary or ""
    result = await run_in_threadpool(
        _run_detect, image, mode, _truthy(lock_mode), lock_target, prompts, confidence, similarity,
    )
    # Additive alias matching the reference /api/detect shape (metadata + detections).
    if isinstance(result, dict):
        result.setdefault("metadata", result.get("meta") or {})
    return result


@router.get("/objects")
async def vision_objects() -> list[dict[str, Any]]:
    return [
        {
            "id": o.id,
            "name": o.name,
            "category": o.category,
            "description": o.description,
            "images": o.image_count,
            "image_count": o.image_count,
            "embeddings": o.embedding_count,
            "created_at": o.created_at,
        }
        for o in db.get_all_objects()
    ]


def _read_image_paths(folder_path: str) -> List[bytes]:
    out: List[bytes] = []
    raw = str(folder_path or "").strip().strip('"')
    if not raw:
        return out
    p = Path(raw).expanduser()
    if not p.exists() or not p.is_dir():
        return out
    exts = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
    for child in sorted(p.iterdir()):
        if child.suffix.lower() not in exts or not child.is_file():
            continue
        try:
            data = child.read_bytes()
            if data:
                out.append(data)
        except Exception:
            continue
        if len(out) >= 24:
            break
    return out


def _teach(name: str, category: str, description: str, payloads: List[bytes]) -> dict[str, Any]:
    images: List[np.ndarray] = []
    for raw in payloads:
        try:
            arr = np.frombuffer(raw, dtype=np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if img is not None:
                images.append(img)
        except Exception:
            continue
    return get_object_detector().teach_object(name, category, description, images)


@router.post("/objects")
async def vision_teach(
    name: str = Form(default=""),
    category: str = Form(default="custom"),
    description: str = Form(default=""),
    folder_path: str = Form(default=""),
    files: List[UploadFile] = File(default=[]),
) -> dict[str, Any]:
    if not name.strip():
        raise HTTPException(status_code=400, detail="Missing required 'name' parameter")
    payloads: List[bytes] = []
    for upload in files or []:
        try:
            payloads.append(await upload.read())
        except Exception:
            continue
    if folder_path.strip():
        payloads.extend(await run_in_threadpool(_read_image_paths, folder_path))
    if not payloads:
        raise HTTPException(status_code=400, detail="Provide photos (upload/capture) or a local folder path")
    try:
        return await run_in_threadpool(_teach, name, category, description, payloads)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.delete("/objects/{object_id}")
async def vision_delete_object(object_id: str) -> dict[str, Any]:
    if not db.delete_object(object_id):
        raise HTTPException(status_code=404, detail="Object not found")
    return {"ok": True, "status": "deleted", "id": object_id}
