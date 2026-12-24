"""Real-time, sampled visual context pipeline.

Responsibilities
----------------
* Consume sampled frames from the browser's shared camera (never every raw
  video frame; work is throttled by ``config.VISION_*`` intervals).
* Reuse PIXI's existing local components: the object intelligence detector
  (RT-DETR / YOLO-World / ResNet18 taught objects), YuNet + SFace face
  identity and OpenCV motion analysis.
* Maintain lightweight IoU tracking for objects, faces and motion regions and
  expose one structured ``VisualContext`` for the LLM (via the agent local
  context, the HTTP API and AR).
* Trigger the separate, consent-gated internet investigation asynchronously
  when a face stays unknown; local context never waits on the network.

Heavy work runs in a worker thread; overlapping requests get the cached
context instead of queueing expensive passes.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import logging
import math
import threading
import time
from collections import deque
from typing import Any

import cv2
import numpy as np

from .. import config, db
from .investigation import DISCLAIMER
from .types import CameraStatus, IdentityStatus

log = logging.getLogger("pixi.vision.pipeline")


def iou(a: list[int], b: list[int]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0, ix2 - ix1), max(0, iy2 - iy1)
    inter = float(iw * ih)
    if inter <= 0:
        return 0.0
    area_a = max(1.0, float((ax2 - ax1) * (ay2 - ay1)))
    area_b = max(1.0, float((bx2 - bx1) * (by2 - by1)))
    return inter / max(1e-9, area_a + area_b - inter)


def _direction(dx: float, dy: float) -> str:
    if abs(dx) < 1.0 and abs(dy) < 1.0:
        return "stationary"
    if abs(dx) >= abs(dy):
        return "right" if dx > 0 else "left"
    return "down" if dy > 0 else "up"


class VisualTracker:
    """Small IoU tracker with velocity/direction/trajectory for movement."""

    def __init__(self, prefix: str, *, iou_threshold: float = 0.28,
                 ttl: float | None = None, max_tracks: int = 64) -> None:
        self.prefix = str(prefix or "obj")
        self.iou_threshold = float(iou_threshold)
        self.ttl = float(ttl if ttl is not None else config.VISION_TRACK_TTL)
        self.max_tracks = int(max_tracks)
        self.run_id = db.uid()
        self._tracks: dict[int, dict[str, Any]] = {}
        self._next_id = 1
        self._seq = 0

    def _expire(self, now: float) -> None:
        stale = [tid for tid, t in self._tracks.items() if now - float(t["last_seen"]) > self.ttl]
        for tid in stale:
            self._tracks.pop(tid, None)

    def update(self, bbox: list[int], ts: float, *, label: str = "",
               confidence: float = 0.0, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        self._expire(ts)
        best_id, best_iou = 0, self.iou_threshold
        for tid, track in self._tracks.items():
            score = iou(bbox, track["bbox"])
            if label and track.get("label") and str(track["label"]).lower() != str(label).lower():
                score *= 0.75
            if score >= best_iou:
                best_bid = tid
                best_id, best_iou = best_bid, score
        if best_id:
            track = self._tracks[best_id]
            old_c = track.get("centroid") or self._centroid(track["bbox"])
            new_c = self._centroid(bbox)
            dt = max(0.01, ts - float(track.get("_centroid_at") or ts))
            dx = (new_c[0] - old_c[0]) / dt
            dy = (new_c[1] - old_c[1]) / dt
            track["velocity"] = [round(dx, 2), round(dy, 2)]
            track["direction"] = _direction(dx, dy)
            track["bbox"] = list(bbox)
            track["centroid"] = new_c
            track["_centroid_at"] = ts
            track["last_seen"] = ts
            track["hits"] = int(track.get("hits") or 0) + 1
            if label:
                track["label"] = str(label)
            if confidence:
                track["confidence"] = round(float(confidence), 4)
            if extra:
                track.update(extra)
            traj = track.setdefault("trajectory", [])
            traj.append(new_c)
            del traj[:-14]
            track["_seq"] = self._seq
            self._seq += 1
            return self.public(track)
        tid = self._next_id
        self._next_id += 1
        c = self._centroid(bbox)
        track = {
            "tracking_id": tid,
            "tracking_key": f"{self.prefix}-{self.run_id}-{tid}",
            "bbox": list(bbox),
            "label": str(label or ""),
            "confidence": round(float(confidence), 4),
            "first_seen": ts,
            "last_seen": ts,
            "centroid": c,
            "_centroid_at": ts,
            "velocity": [0.0, 0.0],
            "direction": "stationary",
            "trajectory": [c],
            "hits": 1,
            "_seq": self._seq,
        }
        self._seq += 1
        if extra:
            track.update(extra)
        self._tracks[tid] = track
        if len(self._tracks) > self.max_tracks:
            oldest = sorted(self._tracks.values(), key=lambda t: float(t.get("last_seen") or 0))[
                : len(self._tracks) - self.max_tracks
            ]
            for t in oldest:
                self._tracks.pop(int(t["tracking_id"]), None)
        return self.public(track)

    def active(self, now: float, *, within: float | None = None) -> list[dict[str, Any]]:
        self._expire(now)
        window = float(within if within is not None else self.ttl)
        return [
            self.public(t) for t in self._tracks.values()
            if now - float(t.get("last_seen") or 0) <= window
        ]

    @staticmethod
    def _centroid(bbox: list[int]) -> list[float]:
        x1, y1, x2, y2 = bbox
        return [round((x1 + x2) / 2.0, 1), round((y1 + y2) / 2.0, 1)]

    @staticmethod
    def public(track: dict[str, Any]) -> dict[str, Any]:
        return {k: copy.deepcopy(v) for k, v in track.items() if not str(k).startswith("_")}


class RealtimeVisionPipeline:
    def __init__(self) -> None:
        self.camera: Any = None
        self.identity: Any = None
        self.investigation: Any = None
        self._lock = threading.RLock()
        self._inflight = False
        self._last_process_at = 0.0
        self._last_object_at = 0.0
        self._last_motion_at = 0.0
        self._last_face_at = 0.0
        self._prev_gray: np.ndarray | None = None
        self._object_tracker = VisualTracker("obj", iou_threshold=0.25)
        self._person_tracker = VisualTracker("person", iou_threshold=0.2)
        self._motion_tracker = VisualTracker("motion", iou_threshold=0.15)
        self._objects: list[dict[str, Any]] = []
        self._people: list[dict[str, Any]] = []
        self._movement: list[dict[str, Any]] = []
        self._scene_changes: list[dict[str, Any]] = []
        self._people_by_key: dict[str, dict[str, Any]] = {}
        self._investigation_cache: dict[str, dict[str, Any]] = {}
        self._objects_at = 0.0
        self._people_at = 0.0
        self._motion_at = 0.0
        self._context_at = 0.0
        self._last_frame: np.ndarray | None = None
        self._last_frame_at = 0.0
        self._frame_id = 0
        self._source = ""
        self._session_id = ""
        self._camera_id = ""
        self._last_error = ""
        self._history: deque[dict[str, Any]] = deque(maxlen=int(config.VISION_FRAME_HISTORY))
        self._stats: dict[str, Any] = {
            "frames_received": 0, "frames_processed": 0, "frames_sampled": 0,
            "skipped_throttle": 0, "skipped_busy": 0, "errors": 0,
            "object_passes": 0, "face_passes": 0, "motion_passes": 0,
            "objects_ms": 0.0, "faces_ms": 0.0, "motion_ms": 0.0,
            "latency_ms": 0.0, "ema_latency_ms": 0.0, "last_error": "",
            "last_processed_at": 0.0,
        }
        self._tasks: set[asyncio.Task[Any]] = set()

    # ------------------------------------------------------------------ #
    # frame processing
    # ------------------------------------------------------------------ #
    async def process_frame(
        self,
        image: np.ndarray,
        *,
        frame_id: int = 0,
        camera_id: str = "",
        source_env: str = "",
        session_id: str = "",
        timestamp: float | None = None,
        mode: str = "",
        lock_mode: bool = False,
        lock_target: str = "",
        prompts: Any = None,
        confidence: float | None = None,
        similarity: float | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        ts = self._normalise_ts(timestamp, now)
        if self.camera is not None:
            self.camera.touch(source_env or "vision", frame=True)
        with self._lock:
            self._stats["frames_received"] += 1
            self._stats["last_seen_at"] = now
            if frame_id:
                self._frame_id = int(frame_id)
            if camera_id:
                self._camera_id = str(camera_id)
            if source_env:
                self._source = str(source_env)
            if session_id:
                self._session_id = str(session_id)

        if image is None or getattr(image, "size", 0) == 0:
            return self.context()

        # Keep a lightweight copy of the most recent real frame so an explicit
        # "take a photo" intent can be satisfied even between browser uploads.
        try:
            snap = image.copy()
            sh, sw = snap.shape[:2]
            if sw > 960:
                sc = 960.0 / sw
                snap = cv2.resize(snap, (960, max(1, int(sh * sc))), interpolation=cv2.INTER_AREA)
            with self._lock:
                self._last_frame = snap
                self._last_frame_at = ts
        except Exception:
            pass

        min_interval = 1.0 / max(0.2, float(config.VISION_PROCESS_FPS))
        if now - self._last_process_at < min_interval:
            with self._lock:
                self._stats["skipped_throttle"] += 1
            return self.context(sampled=False)
        if self._inflight:
            with self._lock:
                self._stats["skipped_busy"] += 1
            return self.context(sampled=False)

        self._inflight = True
        self._last_process_at = now
        pending: list[tuple[dict[str, Any], bytes]] = []
        try:
            await asyncio.to_thread(
                self._process_sync, image, ts, camera_id, source_env, session_id,
                mode, lock_mode, lock_target, prompts, confidence, similarity, pending,
            )
            with self._lock:
                self._stats["frames_processed"] += 1
                self._stats["frames_sampled"] += 1
            for person, crop in pending:
                self._spawn_investigation(person, crop)
        except Exception as exc:
            with self._lock:
                self._stats["errors"] += 1
                self._stats["last_error"] = str(exc)[:300]
                self._last_error = str(exc)[:300]
            log.warning("real-time vision frame failed: %s", exc)
        finally:
            self._inflight = False
        return self.context(sampled=True)

    @staticmethod
    def _normalise_ts(timestamp: float | None, fallback: float) -> float:
        try:
            ts = float(timestamp) if timestamp is not None else fallback
        except Exception:
            ts = fallback
        if ts > 1e11:  # milliseconds from browser
            ts /= 1000.0
        if ts <= 0:
            ts = fallback
        return ts

    def _process_sync(
        self,
        image: np.ndarray,
        ts: float,
        camera_id: str,
        source_env: str,
        session_id: str,
        mode: str,
        lock_mode: bool,
        lock_target: str,
        prompts: Any,
        confidence: float | None,
        similarity: float | None,
        pending: list[tuple[dict[str, Any], bytes]],
    ) -> None:
        started = time.perf_counter()
        img = image
        if not isinstance(img, np.ndarray):
            raise ValueError("Frame is not an image array.")
        if img.ndim == 2:
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        elif img.shape[2] == 4:
            img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
        h, w = img.shape[:2]
        max_w = int(config.LIVE_FRAME_WIDTH or 640)
        if w > max_w:
            scale = max_w / float(w)
            img = cv2.resize(img, (max_w, max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
            h, w = img.shape[:2]

        # ---- motion (cheap, frequent) ---------------------------------- #
        if ts - self._last_motion_at >= float(config.VISION_MOTION_INTERVAL):
            self._last_motion_at = ts
            m0 = time.perf_counter()
            self._motion_pass(img, ts, w, h)
            with self._lock:
                self._stats["motion_passes"] += 1
                self._stats["motion_ms"] = round((time.perf_counter() - m0) * 1000, 2)

        # ---- objects (existing object intelligence, throttled) ---------- #
        if ts - self._last_object_at >= float(config.VISION_OBJECT_INTERVAL):
            self._last_object_at = ts
            o0 = time.perf_counter()
            self._object_pass(img, ts, w, h, mode, lock_mode, lock_target, prompts, confidence, similarity)
            with self._lock:
                self._stats["object_passes"] += 1
                self._stats["objects_ms"] = round((time.perf_counter() - o0) * 1000, 2)

        # ---- faces (local YuNet + SFace, throttled) --------------------- #
        if ts - self._last_face_at >= float(config.VISION_FACE_INTERVAL):
            self._last_face_at = ts
            f0 = time.perf_counter()
            self._face_pass(img, ts, w, h, session_id, pending)
            with self._lock:
                self._stats["face_passes"] += 1
                self._stats["faces_ms"] = round((time.perf_counter() - f0) * 1000, 2)

        latency = round((time.perf_counter() - started) * 1000, 2)
        with self._lock:
            self._context_at = ts
            self._stats["latency_ms"] = latency
            prev = float(self._stats.get("ema_latency_ms") or 0.0)
            self._stats["ema_latency_ms"] = round((prev * 0.8 + latency * 0.2) if prev else latency, 2)
            self._stats["last_processed_at"] = ts
            self._stats["last_error"] = self._last_error
            self._history.append({
                "frame_id": self._frame_id, "at": ts,
                "objects": len(self._objects), "people": len(self._people),
                "movement": len(self._movement), "latency_ms": latency,
            })

    # ---- motion ---------------------------------------------------------- #
    def _motion_pass(self, img: np.ndarray, ts: float, w: int, h: int) -> None:
        try:
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            small = cv2.resize(gray, (160, 120), interpolation=cv2.INTER_AREA)
        except Exception:
            return
        prev = self._prev_gray
        self._prev_gray = small
        if prev is None:
            return
        try:
            diff = cv2.absdiff(small, prev)
            mean_ratio = float(diff.mean()) / 255.0
            _, mask = cv2.threshold(diff, 24, 255, cv2.THRESH_BINARY)
            kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
            mask = cv2.dilate(mask, kernel, iterations=1)
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            sx, sy = w / 160.0, h / 120.0
            boxes: list[list[int]] = []
            for c in sorted(contours, key=cv2.contourArea, reverse=True)[:8]:
                if cv2.contourArea(c) < 14:
                    continue
                x, y, bw, bh = cv2.boundingRect(c)
                boxes.append([
                    max(0, int(x * sx)), max(0, int(y * sy)),
                    min(w, int((x + bw) * sx)), min(h, int((y + bh) * sy)),
                ])
            active_now = []
            for box in boxes:
                track = self._motion_tracker.update(box, ts)
                active_now.append(track)
            scene_change = mean_ratio >= 0.20 and not boxes or mean_ratio >= 0.32
            if scene_change:
                with self._lock:
                    self._scene_changes.append({
                        "timestamp": ts, "type": "scene_change",
                        "change_ratio": round(mean_ratio, 3), "regions": len(boxes),
                    })
                    del self._scene_changes[:-12]
            with self._lock:
                self._movement = [
                    {
                        "tracking_id": t["tracking_id"],
                        "tracking_key": t["tracking_key"],
                        "bbox": t["bbox"],
                        "movement_status": (
                            "moving" if t.get("direction") not in ("", "stationary") or float(
                                math.hypot(*(t.get("velocity") or [0.0, 0.0]))
                            ) > 4.0 else "stationary"
                        ),
                        "centroid": t.get("centroid"),
                        "velocity": t.get("velocity"),
                        "direction": t.get("direction"),
                        "trajectory": t.get("trajectory") or [],
                        "first_seen": t.get("first_seen"),
                        "last_seen": t.get("last_seen"),
                    }
                    for t in active_now
                ]
                self._motion_at = ts
        except Exception as exc:
            log.debug("motion pass failed: %s", exc)

    # ---- objects --------------------------------------------------------- #
    def _object_pass(self, img: np.ndarray, ts: float, w: int, h: int, mode: str,
                     lock_mode: bool, lock_target: str, prompts: Any,
                     confidence: float | None, similarity: float | None) -> None:
        try:
            from ..object_intelligence import get_object_detector

            detector = get_object_detector()
            res = detector.detect(
                image=img, mode=(mode or config.VISION_OBJECT_MODE), lock_mode=lock_mode,
                lock_target=lock_target, prompts=prompts, confidence=confidence, similarity=similarity,
            )
        except Exception as exc:
            with self._lock:
                self._last_error = f"object detector: {str(exc)[:200]}"
            return
        if not isinstance(res, dict):
            return
        if res.get("busy"):
            with self._lock:
                self._last_error = "object detector busy"
            return
        if not res.get("ok"):
            with self._lock:
                self._last_error = str(res.get("error") or res.get("message") or "object detection failed")[:200]
            if res.get("detections") == [] and res.get("status") == "error":
                return
        out: list[dict[str, Any]] = []
        for d in (res.get("detections") or [])[:24]:
            if not isinstance(d, dict):
                continue
            bbox = d.get("bbox") or d.get("box") or []
            if not isinstance(bbox, (list, tuple)) or len(bbox) < 4:
                continue
            try:
                x1, y1, x2, y2 = [int(round(float(v))) for v in bbox[:4]]
            except Exception:
                continue
            x1, y1 = max(0, x1), max(0, y1)
            x2, y2 = min(w, x2), min(h, y2)
            if x2 - x1 < 8 or y2 - y1 < 8:
                continue
            label = str(d.get("label") or d.get("category") or "object")[:80]
            conf = float(d.get("confidence") or 0.0)
            track = self._object_tracker.update([x1, y1, x2, y2], ts, label=label, confidence=conf)
            out.append({
                "object_id": f"obj-{track['tracking_id']}",
                "label": label,
                "category": str(d.get("category") or label)[:80],
                "confidence": round(conf, 4),
                "bbox": [x1, y1, x2, y2],
                "tracking_id": track["tracking_id"],
                "first_seen": track.get("first_seen", ts),
                "last_seen": ts,
                "trained_class": bool(d.get("type") == "specific" or d.get("source") == "embedding"),
                "source": str(d.get("source") or d.get("type") or "")[:40],
                "specific_identity": str(d.get("specific_identity") or "")[:80] or None,
            })
        with self._lock:
            self._objects = out
            self._objects_at = ts

    # ---- faces ----------------------------------------------------------- #
    def _face_pass(self, img: np.ndarray, ts: float, w: int, h: int,
                   session_id: str, pending: list[tuple[dict[str, Any], bytes]]) -> None:
        if self.identity is None:
            return
        try:
            faces = self.identity.analyze_with_tracking(
                img, ts=ts, session_id=session_id, tracker=self._person_tracker, include_crops=True,
            )
        except Exception as exc:
            with self._lock:
                self._last_error = f"face identity: {str(exc)[:200]}"
            return
        people: list[dict[str, Any]] = []
        auto = False
        try:
            auto = bool(self.investigation and self.investigation.auto_enabled()
                        and self.investigation.configured_providers())
        except Exception:
            auto = False
        with self._lock:
            known_cache = dict(self._investigation_cache)
        for face in faces:
            crop = face.pop("_crop_jpeg", b"") or b""
            key = str(face.get("tracking_key") or "")
            evidence_hash = hashlib.sha256(crop).hexdigest()[:24] if crop else ""
            person: dict[str, Any] = {
                "face_detection_id": f"face-{face.get('tracking_id') or 0}",
                "person_tracking_id": int(face.get("tracking_id") or 0),
                "tracking_key": key,
                "bbox": face["bbox"],
                "confidence": face.get("confidence"),
                "identity_status": face.get("identity_status") or IdentityStatus.UNKNOWN.value,
                "recognized_identity": face.get("recognized_identity"),
                "recognition_confidence": face.get("recognition_confidence"),
                "match_score": face.get("match_score"),
                "threshold": face.get("threshold"),
                "quality": face.get("quality") or {},
                "first_seen": face.get("first_seen", ts),
                "last_seen": ts,
                "evidence_hash": evidence_hash,
                "investigation": None,
            }
            if person["identity_status"] != IdentityStatus.LOCAL_KNOWN.value and key:
                rec = known_cache.get(key)
                cached = None
                if rec and (not evidence_hash or not rec.get("evidence_hash")
                            or rec.get("evidence_hash") == evidence_hash):
                    cached = rec
                elif not rec and evidence_hash and self.investigation is not None and hasattr(self.investigation, "cached"):
                    try:
                        cached = self.investigation.cached(key, evidence_hash)
                    except Exception:
                        cached = None
                if cached:
                    person["identity_status"] = str(cached.get("status") or IdentityStatus.UNKNOWN.value)
                    person["investigation"] = self._investigation_brief(cached)
                    if cached.get("status") == IdentityStatus.INVESTIGATION_PENDING.value:
                        auto = auto  # already pending
                elif auto and evidence_hash and face.get("evidence_usable") and not any(
                    p[0].get("tracking_key") == key for p in pending
                ):
                    person["identity_status"] = IdentityStatus.INVESTIGATION_PENDING.value
                    person["investigation"] = {
                        "status": IdentityStatus.INVESTIGATION_PENDING.value,
                        "candidates": [], "disclaimer": DISCLAIMER,
                    }
                    pending.append((dict(person), crop))
            people.append(person)
        with self._lock:
            self._people = people
            self._people_at = ts
            self._people_by_key = {p["tracking_key"]: p for p in people if p.get("tracking_key")}

    @staticmethod
    def _investigation_brief(rec: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": rec.get("id") or "",
            "status": rec.get("status") or "",
            "candidate_name": rec.get("candidate_name") or "",
            "confidence": rec.get("confidence") or 0.0,
            "provider": rec.get("provider") or "",
            "candidates": (rec.get("candidates") or [])[:5],
            "sources": (rec.get("sources") or [])[:6],
            "error": rec.get("error") or "",
            "updated_at": rec.get("updated_at") or 0,
            "cached": bool(rec.get("cached")),
            "disclaimer": DISCLAIMER,
        }

    def _spawn_investigation(self, person: dict[str, Any], crop: bytes) -> None:
        key = str(person.get("tracking_key") or "")
        if not key or not crop or self.investigation is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _run() -> None:
            rec = await self.investigation.investigate(key, crop, consent=True)
            if not isinstance(rec, dict):
                return
            brief = self._investigation_brief(rec)
            with self._lock:
                self._investigation_cache[key] = rec
                live = self._people_by_key.get(key)
                if live is not None:
                    live["identity_status"] = str(rec.get("status") or IdentityStatus.INVESTIGATION_PENDING.value)
                    live["investigation"] = brief
                for p in self._people:
                    if p.get("tracking_key") == key:
                        p["identity_status"] = live["identity_status"] if live is not None else p.get("identity_status")
                        p["investigation"] = brief

        task = loop.create_task(_run())
        self._tasks.add(task)
        task.add_done_callback(lambda t: self._tasks.discard(t))

    # ------------------------------------------------------------------ #
    # context snapshots
    # ------------------------------------------------------------------ #
    def _build_context_locked(self, now: float, sampled: bool | None = None) -> dict[str, Any]:
        rec = self.camera.snapshot() if self.camera is not None else {
            "camera": {"status": CameraStatus.IDLE.value, "device_id": "", "device_label": ""},
            "recording": {"state": "IDLE"},
        }
        camera = rec.get("camera") or {}
        recording = rec.get("recording") or {}
        updated = float(self._context_at or 0.0)
        stale = (updated <= 0) or (now - updated > float(config.VISION_CONTEXT_TTL))
        last_seen = float(self._stats.get("last_seen_at") or 0.0)
        live = bool(last_seen and now - last_seen <= 5.0 and camera.get("status") == CameraStatus.ACTIVE.value)
        out: dict[str, Any] = {
            "ok": True,
            "timestamp": now,
            "updated_at": updated,
            "frame_id": self._frame_id,
            "camera_id": self._camera_id or camera.get("device_id") or "",
            "source": self._source,
            "source_env": self._source,
            "session_id": self._session_id,
            "stale": stale,
            "live": live,
            "camera_status": camera.get("status") or CameraStatus.IDLE.value,
            "camera": camera,
            "recording": recording,
            "visible_objects": copy.deepcopy(self._objects),
            "visible_people": copy.deepcopy(self._people),
            "movement": copy.deepcopy(self._movement),
            "scene_changes": copy.deepcopy(self._scene_changes[-8:]),
            "stats": {
                **copy.deepcopy(self._stats),
                "objects_age": round(max(0.0, now - self._objects_at), 2) if self._objects_at else None,
                "people_age": round(max(0.0, now - self._people_at), 2) if self._people_at else None,
                "movement_age": round(max(0.0, now - self._motion_at), 2) if self._motion_at else None,
                "context_age": round(max(0.0, now - updated), 2) if updated else None,
                "inflight": self._inflight,
            },
        }
        if sampled is not None:
            out["sampled"] = bool(sampled)
        return out

    def context(self, *, sampled: bool | None = None) -> dict[str, Any]:
        with self._lock:
            return self._build_context_locked(time.time(), sampled)

    def history(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(list(self._history))

    def latest_frame(self) -> np.ndarray | None:
        with self._lock:
            return None if self._last_frame is None else self._last_frame.copy()

    def latest_frame_age(self) -> float | None:
        with self._lock:
            if not self._last_frame_at:
                return None
            return round(max(0.0, time.time() - self._last_frame_at), 2)

    def reset(self) -> None:
        with self._lock:
            self._objects = []
            self._people = []
            self._movement = []
            self._scene_changes = []
            self._people_by_key = {}
            self._prev_gray = None
            self._context_at = 0.0
            self._objects_at = self._people_at = self._motion_at = 0.0
            self._object_tracker = VisualTracker("obj", iou_threshold=0.25)
            self._person_tracker = VisualTracker("person", iou_threshold=0.2)
            self._motion_tracker = VisualTracker("motion", iou_threshold=0.15)

    def summary_text(self) -> str:
        with self._lock:
            now = time.time()
            updated = float(self._context_at or 0.0)
            age = round(max(0.0, now - updated), 1) if updated else None
            objs = [
                f"{o.get('label')} ({float(o.get('confidence') or 0):.2f})"
                for o in sorted(self._objects, key=lambda x: float(x.get("confidence") or 0), reverse=True)[:6]
            ]
            known = [p["recognized_identity"] for p in self._people
                     if p.get("identity_status") == IdentityStatus.LOCAL_KNOWN.value and p.get("recognized_identity")]
            unknown = [p for p in self._people if p.get("identity_status") != IdentityStatus.LOCAL_KNOWN.value]
            statuses: dict[str, int] = {}
            for p in unknown:
                st = str(p.get("identity_status") or IdentityStatus.UNKNOWN.value)
                statuses[st] = statuses.get(st, 0) + 1
            cam = self.camera.camera_snapshot() if self.camera is not None else {}
            rec = self.camera.recording_snapshot() if self.camera is not None else {}
            parts = []
            if self._stats["frames_processed"] == 0:
                parts.append("Live vision: no frames processed yet")
            else:
                parts.append(f"Live vision: updated {age}s ago, {self._stats['frames_processed']} frames processed, "
                             f"~{self._stats['ema_latency_ms']:.0f} ms/frame")
            cam_status = str(cam.get("status", "idle") or "idle")
            cam_line = f"Camera: {cam_status}"
            if cam.get("device_label"):
                cam_line += f" ({cam.get('device_label')})"
            if cam_status != CameraStatus.ACTIVE.value and bool(getattr(config, "VISION_ON_DEMAND", True)):
                cam_line += " - not watching right now; the camera can be activated on demand when a request needs live sight"
            parts.append(cam_line)
            parts.append(f"Recording: {rec.get('state', 'IDLE')}")
            if objs:
                parts.append("Visible objects: " + ", ".join(objs))
            if known:
                parts.append("Locally recognized people: " + ", ".join(dict.fromkeys(known)))
            if unknown:
                detail = ", ".join(f"{v} {k}" for k, v in statuses.items())
                parts.append(f"Other faces: {len(unknown)} ({detail})")
                # Include any investigated candidate names with the mandatory caveat.
                cands = []
                for p in unknown:
                    inv = p.get("investigation") or {}
                    if inv.get("candidate_name"):
                        cands.append(f"{inv['candidate_name']} [{inv.get('status')}] (online candidate, unconfirmed)")
                if cands:
                    parts.append("Online identity leads: " + "; ".join(dict.fromkeys(cands)))
            moving = sum(1 for m in self._movement if m.get("movement_status") == "moving")
            if self._movement:
                parts.append(f"Motion regions: {len(self._movement)} ({moving} moving)")
            if self._last_error:
                parts.append(f"Last vision note: {self._last_error}")
            return "; ".join(parts)[:900]
