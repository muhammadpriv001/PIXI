"""Facade for PIXI's shared visual-intelligence services."""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from typing import Any, Iterable

import numpy as np

from .. import config, db
from .camera import CameraManager
from .identity import IdentityResolver, invalidate_template_cache
from .investigation import InternetInvestigationService
from .pipeline import RealtimeVisionPipeline
from .store import MediaStore
from .types import CameraStatus, MediaType, RecordingState, VisualMemoryKind

log = logging.getLogger("pixi.vision.service")

_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
_VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv"}


def decode_image(raw: bytes, max_width: int = 0) -> np.ndarray | None:
    import cv2

    if not raw:
        return None
    arr = np.frombuffer(raw, dtype=np.uint8)
    image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if image is None:
        return None
    h, w = image.shape[:2]
    if max_width > 0 and w > max_width:
        scale = float(max_width) / float(w)
        image = cv2.resize(image, (int(max_width), max(1, int(round(h * scale)))), interpolation=cv2.INTER_AREA)
    return image


def _infer_media_type(media_type: str, mime: str, filename: str, data: bytes) -> str:
    t = str(media_type or "").strip().lower()
    if t in ("image", "photo", "picture"):
        return MediaType.IMAGE.value
    if t in ("video", "recording", "movie"):
        return MediaType.VIDEO.value
    m = str(mime or "").lower()
    if m.startswith("video/"):
        return MediaType.VIDEO.value
    if m.startswith("image/"):
        return MediaType.IMAGE.value
    ext = ("." + str(filename or "").rsplit(".", 1)[-1].lower()) if "." in str(filename or "") else ""
    if ext in _VIDEO_EXTS:
        return MediaType.VIDEO.value
    if ext in _IMAGE_EXTS:
        return MediaType.IMAGE.value
    if data[:4] == b"\x1aE\xdf\xa3" or data[4:8] == b"ftyp":
        return MediaType.VIDEO.value
    return MediaType.IMAGE.value


class VisualIntelligenceService:
    def __init__(self) -> None:
        self.store = MediaStore()
        self.camera = CameraManager()
        self.identity = IdentityResolver()
        self.investigation = InternetInvestigationService(self.store)
        self.pipeline = RealtimeVisionPipeline()
        self.pipeline.camera = self.camera
        self.pipeline.identity = self.identity
        self.pipeline.investigation = self.investigation
        self._teach_lock = threading.Lock()
        self._ready = False

    def ensure_ready(self) -> None:
        if self._ready:
            return
        try:
            self.store.ensure_ready()
            self._ready = True
        except Exception:
            log.warning("visual intelligence store could not be prepared", exc_info=True)

    # ------------------------------------------------------------------ #
    # status
    # ------------------------------------------------------------------ #
    def status(self) -> dict[str, Any]:
        self.ensure_ready()
        models = {"face_models_ready": False, "object_models": "", "face_error": ""}
        try:
            from .. import face

            models["face_models_ready"] = bool(face.models_ready())
        except Exception as exc:
            models["face_error"] = str(exc)[:200]
        try:
            from ..object_intelligence import get_object_detector

            st = get_object_detector().status()
            models["object_models"] = str(st.get("status") or st.get("state") or "")
            models["object_detector"] = st
        except Exception as exc:
            models["object_error"] = str(exc)[:200]
        try:
            media_count = self.store.count_media()
        except Exception:
            media_count = 0
        return {
            "ok": True,
            "ready": self._ready,
            "media_root": str(self.store.root),
            "media_count": media_count,
            "camera": self.camera.camera_snapshot(),
            "recording": self.camera.recording_snapshot(),
            "context": self.pipeline.context(),
            "models": models,
            "investigation": self.investigation.privacy_status(),
            "config": {
                "process_fps": config.VISION_PROCESS_FPS,
                "object_interval": config.VISION_OBJECT_INTERVAL,
                "face_interval": config.VISION_FACE_INTERVAL,
                "motion_interval": config.VISION_MOTION_INTERVAL,
                "context_ttl": config.VISION_CONTEXT_TTL,
                "on_demand_activation": bool(config.VISION_ON_DEMAND),
                "activation_timeout": config.VISION_ACTIVATION_TIMEOUT,
                "assistant_idle_sec": config.VISION_ASSISTANT_IDLE_SEC,
            },
        }

    # ------------------------------------------------------------------ #
    # camera + recording
    # ------------------------------------------------------------------ #
    def select_camera(self, device_id: str, label: str = "") -> dict[str, Any]:
        snap = self.camera.select_device(device_id, label)
        return {"ok": True, "camera": snap}

    def set_camera_status(self, status: str, *, error: str = "", source: str = "") -> dict[str, Any]:
        snap = self.camera.set_status(status, error=error, source=source)
        return {"ok": True, "camera": snap}

    def attach_camera_source(self, source: str) -> dict[str, Any]:
        return {"ok": True, "camera": self.camera.attach_source(source)}

    def detach_camera_source(self, source: str) -> dict[str, Any]:
        return {"ok": True, "camera": self.camera.detach_source(source)}

    def recording_transition(self, state: str, **kwargs: Any) -> dict[str, Any]:
        return self.camera.transition(state, **kwargs)

    # ------------------------------------------------------------------ #
    # real-time context
    # ------------------------------------------------------------------ #
    async def process_frame(self, image: np.ndarray, **kwargs: Any) -> dict[str, Any]:
        self.ensure_ready()
        return await self.pipeline.process_frame(image, **kwargs)

    def context(self) -> dict[str, Any]:
        return self.pipeline.context()

    @staticmethod
    def _is_live_fresh(ctx: dict[str, Any] | None) -> bool:
        if not ctx or ctx.get("stale"):
            return False
        stats = ctx.get("stats") or {}
        last_seen = float(stats.get("last_seen_at") or 0.0)
        if not last_seen or (time.time() - last_seen) > float(config.VISION_LIVE_FRESH_SEC):
            return False
        if bool(ctx.get("live")):
            return True
        # A fresh frame can be processed a moment before the browser's camera
        # status POST lands; accept it once frames are actually flowing.
        return int(stats.get("frames_processed") or 0) > 0 and bool(ctx.get("updated_at"))

    async def ensure_live(
        self,
        *,
        source_env: str = "main",
        timeout: float | None = None,
        force: bool = False,
        idle_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Return live visual context, activating the shared browser camera on demand.

        The assistant decides semantically whether sight is needed; this method
        asks any connected PIXI view to open the camera only for that need. The
        browser releases the on-demand owner again after ``idle_seconds`` if the
        user/AR is not otherwise holding the stream.
        """
        self.ensure_ready()
        ctx = self.pipeline.context()
        if not force and self._is_live_fresh(ctx):
            return {"ok": True, "activated": False, "requested": False, "live": True, "context": ctx}
        if not bool(config.VISION_ON_DEMAND):
            return {
                "ok": False, "activated": False, "requested": False, "live": False,
                "error": "On-demand camera activation is disabled (PIXI_VISION_ON_DEMAND=0).",
                "context": ctx,
            }
        try:
            from .. import events

            connected = events.count()
        except Exception:
            events = None
            connected = 0
        if not connected:
            return {
                "ok": False, "activated": False, "requested": False, "live": False,
                "error": "No connected PIXI interface is available to activate the shared camera.",
                "context": ctx,
            }
        stats0 = ctx.get("stats") or {}
        before_frames = int(stats0.get("frames_processed") or 0)
        before_seen = float(stats0.get("last_seen_at") or 0.0)
        idle = float(idle_seconds if idle_seconds is not None else config.VISION_ASSISTANT_IDLE_SEC)
        try:
            await events.broadcast({
                "type": "vision.command",
                "action": "activate",
                "source_env": str(source_env or "main"),
                "idle_seconds": idle,
            })
        except Exception as exc:
            return {
                "ok": False, "activated": False, "requested": True, "live": False,
                "error": f"Could not reach the browser view: {str(exc)[:160]}",
                "context": ctx,
            }
        wait_s = float(timeout if timeout is not None else config.VISION_ACTIVATION_TIMEOUT)
        deadline = time.time() + max(0.2, wait_s)
        started = time.time()
        latest = ctx
        while time.time() < deadline:
            await asyncio.sleep(0.15)
            latest = self.pipeline.context()
            st = latest.get("stats") or {}
            frames = int(st.get("frames_processed") or 0)
            seen = float(st.get("last_seen_at") or 0.0)
            progressed = frames > before_frames or seen > before_seen
            if progressed and self._is_live_fresh(latest):
                return {
                    "ok": True, "activated": True, "requested": True, "live": True,
                    "context": latest, "waited": round(time.time() - started, 2),
                    "idle_seconds": idle,
                }
        return {
            "ok": False, "activated": False, "requested": True, "live": False,
            "error": "The shared camera did not deliver a fresh frame in time. "
                     "The browser may have denied camera permission or no camera is available.",
            "context": latest, "waited": round(time.time() - started, 2),
        }

    def context_summary(self, *, include_media: bool = True, include_memory: bool = True) -> str:
        parts: list[str] = []
        try:
            parts.append(self.pipeline.summary_text())
        except Exception:
            parts.append("Live vision: unavailable")
        try:
            if include_media:
                recent = self.store.list_media(limit=4)
                total = self.store.count_media()
                if recent:
                    items = []
                    for it in recent:
                        bits = [str(it.get("media_type")), str(it.get("created_date")), str(it.get("created_time"))]
                        if it.get("subjects"):
                            bits.append("subjects=" + "/".join(str(s) for s in it["subjects"][:3]))
                        if it.get("description"):
                            bits.append(str(it["description"])[:60])
                        items.append(f"#{it.get('id')} " + " ".join(b for b in bits if b))
                    parts.append(f"Media library: {total} items; latest: " + " | ".join(items))
                else:
                    parts.append("Media library: empty")
            if include_memory:
                mems = self.store.list_memory(limit=12)
                if mems:
                    labels = [
                        f"{m.get('kind')}:{m.get('name')}"
                        + (" (authorized)" if m.get("authorized") else "")
                        for m in mems[:8]
                    ]
                    parts.append("Visual memory subjects: " + ", ".join(labels))
        except Exception:
            log.debug("context summary extras failed", exc_info=True)
        return "; ".join(parts)[:1200]

    # ------------------------------------------------------------------ #
    # media library
    # ------------------------------------------------------------------ #
    def save_media(
        self,
        data: bytes,
        *,
        media_type: str = "",
        filename: str = "",
        mime: str = "",
        created_at: float | None = None,
        duration: float = 0.0,
        camera_device_id: str = "",
        camera_label: str = "",
        source_env: str = "",
        description: str = "",
        subjects: Iterable[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.ensure_ready()
        if not data:
            return {"ok": False, "error": "Empty media payload."}
        resolved_type = _infer_media_type(media_type, mime, filename, data)
        resolved_mime = mime or ""
        if not resolved_mime:
            low = filename.lower()
            if resolved_type == MediaType.VIDEO.value:
                resolved_mime = "video/webm" if low.endswith(".webm") else "video/mp4"
            else:
                resolved_mime = "image/png" if low.endswith(".png") else (
                    "image/webp" if low.endswith(".webp") else "image/jpeg"
                )
        try:
            item = self.store.save_media(
                data, media_type=resolved_type, created_at=created_at, duration=duration,
                camera_device_id=camera_device_id, camera_label=camera_label,
                source_env=source_env, description=description, subjects=subjects,
                metadata=metadata or {}, original_name=filename, mime=resolved_mime,
            )
        except Exception as exc:
            log.warning("media save failed: %s", exc)
            return {"ok": False, "error": str(exc)[:300]}
        return {"ok": True, "item": item}

    def capture_latest(
        self,
        *,
        description: str = "",
        subjects: Iterable[str] | None = None,
        source_env: str = "agent",
    ) -> dict[str, Any]:
        """Save the most recent real camera frame (explicit capture intent)."""
        import cv2

        self.ensure_ready()
        frame = self.pipeline.latest_frame()
        if frame is None:
            return {"ok": False, "error": "No recent camera frame is available yet."}
        try:
            ok, enc = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
        except Exception as exc:
            return {"ok": False, "error": f"Could not encode frame: {str(exc)[:160]}"}
        if not ok:
            return {"ok": False, "error": "Could not encode frame."}
        cam = self.camera.camera_snapshot()
        return self.save_media(
            bytes(enc), media_type=MediaType.IMAGE.value, filename="capture.jpg",
            mime="image/jpeg", camera_device_id=str(cam.get("device_id") or ""),
            camera_label=str(cam.get("device_label") or ""), source_env=source_env,
            description=description, subjects=subjects,
            metadata={"captured_from": "live_vision_frame",
                      "frame_age_s": self.pipeline.latest_frame_age()},
        )

    async def broadcast_command(self, action: str, **payload: Any) -> bool:
        """Send a shared-camera command to connected browser views."""
        try:
            from .. import events

            if not events.count():
                return False
            await events.broadcast({"type": "vision.command", "action": action, **payload})
            return True
        except Exception:
            log.debug("broadcast vision command failed", exc_info=True)
            return False

    def list_media(self, **filters: Any) -> list[dict[str, Any]]:
        self.ensure_ready()
        return self.store.list_media(**filters)

    def media_item(self, item_id: str) -> dict[str, Any] | None:
        self.ensure_ready()
        return self.store.get_media(item_id)

    def media_path(self, item_id: str) -> Any:
        self.ensure_ready()
        return self.store.file_path(item_id)

    def update_media(self, item_id: str, **fields: Any) -> dict[str, Any]:
        self.ensure_ready()
        item = self.store.update_media(item_id, **fields)
        return {"ok": bool(item), "item": item} if item else {"ok": False, "error": "Media not found."}

    def delete_media(self, item_id: str) -> dict[str, Any]:
        self.ensure_ready()
        return self.store.delete_media(item_id)

    # ------------------------------------------------------------------ #
    # visual memory / teaching
    # ------------------------------------------------------------------ #
    def teach_object(
        self,
        name: str,
        images: list[bytes],
        *,
        category: str = "custom",
        description: str = "",
        aliases: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        """Reuse the existing object-intelligence teaching and remember it."""
        self.ensure_ready()
        clean_name = str(name or "").strip()
        if not clean_name:
            return {"ok": False, "error": "A name is required to teach an object."}
        payloads = [b for b in (images or []) if b]
        if not payloads:
            return {"ok": False, "error": "Provide at least one photo of the object."}
        decoded: list[np.ndarray] = []
        for raw in payloads[:16]:
            img = decode_image(raw)
            if img is not None:
                decoded.append(img)
        if not decoded:
            return {"ok": False, "error": "Those images could not be read."}
        with self._teach_lock:
            try:
                from ..object_intelligence import get_object_detector

                detector = get_object_detector()
                res = detector.teach_object(clean_name, category or "custom", description or "", decoded)
            except Exception as exc:
                log.warning("teach_object failed: %s", exc)
                return {"ok": False, "error": str(exc)[:300]}
        if not isinstance(res, dict) or not res.get("ok"):
            return {"ok": False, "error": str((res or {}).get("error") or "Teaching failed.")[:300]}
        memory = self.store.upsert_memory(
            VisualMemoryKind.OBJECT.value, clean_name,
            description=str(description or "")[:600],
            aliases=list(aliases or []),
            metadata={
                "category": str(category or "custom")[:80],
                "object_id": str(res.get("id") or ""),
                "taught_at": int(time.time()),
                "embeddings_added": len(decoded),
            },
        )
        return {"ok": True, "object": res, "memory": memory,
                "reply": f"Learned the object '{clean_name}' from {len(decoded)} image(s)."}

    def teach_memory(
        self,
        name: str,
        *,
        kind: str = "object",
        description: str = "",
        aliases: Iterable[str] | None = None,
        authorized: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.ensure_ready()
        clean_kind = kind if kind in (VisualMemoryKind.OBJECT.value, VisualMemoryKind.PERSON.value) else "object"
        if clean_kind == "person" and not authorized:
            return {
                "ok": False,
                "error": "Teaching a person's facial identity needs explicit authorization from the user.",
                "authorization_required": True,
            }
        try:
            mem = self.store.upsert_memory(
                clean_kind, name, description=description, aliases=aliases,
                authorized=authorized, metadata=metadata or {},
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:300]}
        return {"ok": True, "memory": mem}

    def enroll_person(
        self,
        name: str,
        images: list[bytes],
        *,
        authorized: bool = False,
        description: str = "",
        profile_id: str | None = None,
    ) -> dict[str, Any]:
        self.ensure_ready()
        res = self.identity.enroll_authorized(
            name, images, authorized=authorized, profile_id=profile_id, description=description,
        )
        if not res.get("ok"):
            return res
        mem = self.store.upsert_memory(
            VisualMemoryKind.PERSON.value, name,
            description=description or "Locally enrolled face profile.",
            authorized=True,
            metadata={"profile_id": res.get("profile_id") or "", "templates": res.get("templates") or 0},
        )
        return {**res, "memory": mem,
                "reply": f"Face profile enrolled for {name} ({res.get('templates')} templates)."}

    def list_memory(self, **filters: Any) -> list[dict[str, Any]]:
        self.ensure_ready()
        return self.store.list_memory(**filters)

    def delete_memory(self, mem_id: str) -> dict[str, Any]:
        self.ensure_ready()
        ok = self.store.delete_memory(mem_id)
        return {"ok": ok, "id": mem_id}

    def forget_person(self, profile_id: str) -> dict[str, Any]:
        try:
            from .. import face

            # Deleting the face profile cascades its templates (foreign key).
            with db.connect() as conn:
                cur = conn.execute("delete from profiles where kind='face' and id=?", (str(profile_id),))
                deleted = cur.rowcount > 0
            invalidate_template_cache()
            return {"ok": deleted, "profile_id": profile_id}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:300]}

    # ------------------------------------------------------------------ #
    # identity + investigation
    # ------------------------------------------------------------------ #
    def analyze_identity(self, image_bytes: bytes, *, session_id: str = "") -> dict[str, Any]:
        self.ensure_ready()
        image = decode_image(image_bytes, max_width=0)
        if image is None:
            return {"ok": False, "error": "Invalid image.", "faces": []}
        faces = self.identity.analyze_with_tracking(
            image, session_id=session_id, tracker=None, include_crops=False,
        )
        # Enrich unknown faces with any cached investigation only (no upload here).
        for f in faces:
            if f.get("identity_status") == "UNKNOWN" and f.get("tracking_key"):
                rec = self.investigation.cached(str(f["tracking_key"]), "")
                if rec:
                    f["investigation"] = {
                        "id": rec.get("id"), "status": rec.get("status"),
                        "candidate_name": rec.get("candidate_name"),
                        "confidence": rec.get("confidence"),
                        "candidates": rec.get("candidates") or [],
                        "sources": rec.get("sources") or [],
                        "disclaimer": "Online candidates are unconfirmed until corroborated.",
                    }
                    f["identity_status"] = str(rec.get("status") or "UNKNOWN")
        known = [f for f in faces if f.get("identity_status") == "LOCAL_KNOWN"]
        unknown = [f for f in faces if f.get("identity_status") != "LOCAL_KNOWN"]
        return {
            "ok": True,
            "faces": faces,
            "known": len(known),
            "unknown": len(unknown),
            "offline_capable": True,
        }

    async def investigate_face(
        self,
        tracking_key: str,
        face_jpeg: bytes,
        *,
        consent: bool | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        self.ensure_ready()
        return await self.investigation.investigate(tracking_key, face_jpeg, consent=consent, force=force)

    def investigation_config(self, *, consent: bool | None = None, auto: bool | None = None) -> dict[str, Any]:
        if consent is not None:
            self.investigation.set_consent(bool(consent))
        if auto is not None:
            self.investigation.set_auto(bool(auto))
        return self.investigation.privacy_status()


_service: VisualIntelligenceService | None = None
_service_lock = threading.Lock()


def get_service() -> VisualIntelligenceService:
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                _service = VisualIntelligenceService()
    return _service
