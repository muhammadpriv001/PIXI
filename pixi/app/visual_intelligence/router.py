"""HTTP API for shared visual intelligence and the media library.

Mounted once in ``app.main`` so New Mode, Character Workspace Mode and AR Mode
all talk to the same camera/recording state, real-time visual context, media
store, visual memory and identity-investigation service.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, List, Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from .. import config
from .service import decode_image, get_service

log = logging.getLogger("pixi.vision.router")

router = APIRouter()


def _svc():
    svc = get_service()
    try:
        svc.ensure_ready()
    except Exception:
        pass
    return svc


def _parse_subjects(raw: str) -> list[str]:
    text = str(raw or "").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            val = json.loads(text)
            if isinstance(val, list):
                return [str(x).strip()[:80] for x in val if str(x).strip()][:30]
        except Exception:
            pass
    return [x.strip()[:80] for x in text.replace(";", ",").split(",") if x.strip()][:30]


def _parse_metadata(raw: str) -> dict[str, Any]:
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        val = json.loads(text)
        return val if isinstance(val, dict) else {}
    except Exception:
        return {}


# --------------------------------------------------------------------------- #
# status / context / real-time frames
# --------------------------------------------------------------------------- #
@router.get("/api/vision/status")
async def vision_status() -> dict[str, Any]:
    return await run_in_threadpool(_svc().status)


@router.get("/api/vision/context")
async def vision_context() -> dict[str, Any]:
    return await run_in_threadpool(_svc().context)


@router.post("/api/vision/reset")
async def vision_reset() -> dict[str, Any]:
    svc = _svc()
    await run_in_threadpool(svc.pipeline.reset)
    return {"ok": True, "context": svc.context()}


@router.post("/api/vision/frame")
async def vision_frame(
    file: UploadFile = File(...),
    frame_id: int = Form(default=0),
    camera_id: str = Form(default=""),
    source_env: str = Form(default=""),
    session_id: str = Form(default=""),
    timestamp: Optional[float] = Form(default=None),
    mode: str = Form(default=""),
    lock_mode: bool = Form(default=False),
    lock_target: str = Form(default=""),
    open_vocab_prompts: str = Form(default=""),
    confidence: Optional[float] = Form(default=None),
    similarity: Optional[float] = Form(default=None),
    max_width: int = Form(default=0),
) -> dict[str, Any]:
    raw = await file.read()
    width = int(max_width) if max_width and max_width > 0 else int(config.LIVE_FRAME_WIDTH)
    image = await run_in_threadpool(decode_image, raw, max(160, min(int(width), 1280)))
    if image is None:
        raise HTTPException(status_code=400, detail="Invalid or missing image file")
    svc = _svc()
    return await svc.process_frame(
        image, frame_id=frame_id, camera_id=camera_id, source_env=source_env,
        session_id=session_id, timestamp=timestamp, mode=mode or config.VISION_OBJECT_MODE,
        lock_mode=bool(lock_mode), lock_target=lock_target,
        prompts=open_vocab_prompts or None, confidence=confidence, similarity=similarity,
    )


# --------------------------------------------------------------------------- #
# shared camera + recording state
# --------------------------------------------------------------------------- #
class CameraSelectIn(BaseModel):
    device_id: str = ""
    label: str = ""


class CameraStatusIn(BaseModel):
    status: str = "idle"
    error: str = ""
    source: str = ""


class SourceIn(BaseModel):
    source: str = "main"


class RecordingTransitionIn(BaseModel):
    state: str = "IDLE"
    source: str = ""
    duration: float = 0.0
    media_id: str = ""
    error: str = ""
    force: bool = False


@router.get("/api/vision/camera")
async def vision_camera() -> dict[str, Any]:
    svc = _svc()
    return {"ok": True, "camera": svc.camera.camera_snapshot()}


@router.post("/api/vision/camera/select")
async def vision_camera_select(body: CameraSelectIn) -> dict[str, Any]:
    return await run_in_threadpool(_svc().select_camera, body.device_id, body.label)


@router.post("/api/vision/camera/status")
async def vision_camera_status(body: CameraStatusIn) -> dict[str, Any]:
    return await run_in_threadpool(
        _svc().set_camera_status, body.status, error=body.error, source=body.source
    )


@router.post("/api/vision/camera/attach")
async def vision_camera_attach(body: SourceIn) -> dict[str, Any]:
    return _svc().attach_camera_source(body.source or "main")


@router.post("/api/vision/camera/detach")
async def vision_camera_detach(body: SourceIn) -> dict[str, Any]:
    return _svc().detach_camera_source(body.source or "main")


@router.get("/api/vision/recording")
async def vision_recording() -> dict[str, Any]:
    svc = _svc()
    return {"ok": True, "recording": svc.camera.recording_snapshot()}


@router.post("/api/vision/recording/transition")
async def vision_recording_transition(body: RecordingTransitionIn) -> dict[str, Any]:
    svc = _svc()
    res = await run_in_threadpool(
        svc.recording_transition, body.state, source=body.source, duration=body.duration,
        media_id=body.media_id, error=body.error, force=bool(body.force),
    )
    if not res.get("ok"):
        raise HTTPException(status_code=409, detail=res.get("error") or "Invalid recording transition")
    return res


# --------------------------------------------------------------------------- #
# media library
# --------------------------------------------------------------------------- #
class MediaUpdateIn(BaseModel):
    description: Optional[str] = None
    subjects: Optional[list[str]] = None
    metadata: Optional[dict[str, Any]] = None


@router.post("/api/media/upload")
async def media_upload(
    file: UploadFile = File(...),
    media_type: str = Form(default=""),
    duration: float = Form(default=0.0),
    camera_device_id: str = Form(default=""),
    camera_label: str = Form(default=""),
    source_env: str = Form(default=""),
    description: str = Form(default=""),
    subjects: str = Form(default=""),
    metadata: str = Form(default=""),
    created_at: Optional[float] = Form(default=None),
) -> dict[str, Any]:
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty file")
    svc = _svc()
    res = await run_in_threadpool(
        svc.save_media, data,
        media_type=media_type, filename=file.filename or "", mime=file.content_type or "",
        created_at=created_at, duration=duration, camera_device_id=camera_device_id,
        camera_label=camera_label, source_env=source_env, description=description,
        subjects=_parse_subjects(subjects), metadata=_parse_metadata(metadata),
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "Could not save media")
    return res


@router.get("/api/media")
async def media_list(
    date: str = "",
    from_ts: Optional[float] = None,
    to_ts: Optional[float] = None,
    type: str = "",
    q: str = "",
    subject: str = "",
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    svc = _svc()
    items = await run_in_threadpool(
        svc.list_media, date=date, from_ts=from_ts, to_ts=to_ts,
        media_type=type, q=q, subject=subject, limit=limit, offset=offset,
    )
    return {"ok": True, "items": items, "count": len(items), "total": svc.store.count_media()}


@router.get("/api/media/{item_id}/file")
async def media_file(item_id: str) -> FileResponse:
    svc = _svc()
    item = await run_in_threadpool(svc.media_item, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Media not found")
    path = svc.media_path(item_id)
    if path is None:
        raise HTTPException(status_code=404, detail="Media file is missing")
    return FileResponse(path, media_type=item.get("mime") or svc.store.mime_for(Path(path)))


@router.get("/api/media/{item_id}")
async def media_get(item_id: str) -> dict[str, Any]:
    item = await run_in_threadpool(_svc().media_item, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Media not found")
    return {"ok": True, "item": item}


@router.patch("/api/media/{item_id}")
async def media_patch(item_id: str, body: MediaUpdateIn) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if body.description is not None:
        fields["description"] = body.description[:600]
    if body.subjects is not None:
        fields["subjects"] = [str(s).strip()[:80] for s in body.subjects if str(s).strip()][:30]
    if body.metadata is not None:
        fields["metadata"] = body.metadata
    res = await run_in_threadpool(_svc().update_media, item_id, **fields)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail="Media not found")
    return res


@router.delete("/api/media/{item_id}")
async def media_delete(item_id: str) -> dict[str, Any]:
    res = await run_in_threadpool(_svc().delete_media, item_id)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("error") or "Media not found")
    return res


# --------------------------------------------------------------------------- #
# visual memory / object teaching / authorized face enrollment
# --------------------------------------------------------------------------- #
class MemoryTeachIn(BaseModel):
    name: str = ""
    kind: str = "object"
    description: str = ""
    aliases: list[str] = []
    authorized: bool = False
    metadata: dict[str, Any] = {}


@router.get("/api/vision/memory")
async def vision_memory(kind: str = "", q: str = "", limit: int = 100) -> dict[str, Any]:
    items = await run_in_threadpool(_svc().list_memory, kind=kind, q=q, limit=limit)
    return {"ok": True, "items": items}


@router.post("/api/vision/memory/teach")
async def vision_memory_teach(body: MemoryTeachIn) -> dict[str, Any]:
    res = await run_in_threadpool(
        _svc().teach_memory, body.name, kind=body.kind, description=body.description,
        aliases=body.aliases, authorized=bool(body.authorized), metadata=body.metadata,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "Could not teach")
    return res


@router.delete("/api/vision/memory/{mem_id}")
async def vision_memory_delete(mem_id: str) -> dict[str, Any]:
    res = await run_in_threadpool(_svc().delete_memory, mem_id)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail="Memory item not found")
    return res


@router.post("/api/vision/objects/teach")
async def vision_object_teach(
    name: str = Form(default=""),
    category: str = Form(default="custom"),
    description: str = Form(default=""),
    aliases: str = Form(default=""),
    files: List[UploadFile] = File(default=[]),
) -> dict[str, Any]:
    payloads: list[bytes] = []
    for upload in files or []:
        try:
            data = await upload.read()
            if data:
                payloads.append(data)
        except Exception:
            continue
    svc = _svc()
    res = await run_in_threadpool(
        svc.teach_object, name, payloads, category=category, description=description,
        aliases=_parse_subjects(aliases),
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "Could not teach object")
    return res


@router.post("/api/vision/identity/analyze")
async def vision_identity_analyze(
    file: UploadFile = File(...),
    session_id: str = Form(default=""),
) -> dict[str, Any]:
    raw = await file.read()
    return await run_in_threadpool(_svc().analyze_identity, raw, session_id=session_id)


@router.post("/api/vision/identity/enroll")
async def vision_identity_enroll(
    name: str = Form(default=""),
    description: str = Form(default=""),
    authorized: bool = Form(default=False),
    profile_id: str = Form(default=""),
    files: List[UploadFile] = File(default=[]),
) -> dict[str, Any]:
    payloads: list[bytes] = []
    for upload in files or []:
        try:
            data = await upload.read()
            if data:
                payloads.append(data)
        except Exception:
            continue
    res = await run_in_threadpool(
        _svc().enroll_person, name, payloads, authorized=bool(authorized),
        description=description, profile_id=profile_id or None,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "Enrollment failed")
    return res


@router.post("/api/vision/identity/investigate")
async def vision_identity_investigate(
    tracking_key: str = Form(default=""),
    consent: bool = Form(default=False),
    force: bool = Form(default=False),
    file: Optional[UploadFile] = File(default=None),
) -> dict[str, Any]:
    crop = b""
    if file is not None:
        crop = await file.read()
    if not crop:
        raise HTTPException(status_code=400, detail="A face image is required for investigation.")
    if not tracking_key:
        tracking_key = f"manual-{int(time.time() * 1000)}"
    return await _svc().investigate_face(tracking_key, crop, consent=bool(consent), force=bool(force))


@router.get("/api/vision/identity/investigations")
async def vision_identity_investigations(limit: int = 50) -> dict[str, Any]:
    svc = _svc()
    items = await run_in_threadpool(svc.store.list_investigations, limit)
    return {"ok": True, "items": items, "disclaimer": svc.investigation.privacy_status().get("disclaimer")}


class PrivacyIn(BaseModel):
    consent: Optional[bool] = None
    auto: Optional[bool] = None


@router.get("/api/vision/privacy")
async def vision_privacy() -> dict[str, Any]:
    return _svc().investigation.privacy_status()


@router.post("/api/vision/privacy")
async def vision_privacy_set(body: PrivacyIn) -> dict[str, Any]:
    return await run_in_threadpool(
        _svc().investigation_config, consent=body.consent, auto=body.auto
    )
