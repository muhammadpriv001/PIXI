"""Lightweight object intelligence for PIXI's AR smart box.

Ported from the reference ``Object-Detection`` stack (RT-DETR known objects,
YOLO-World open vocabulary, ResNet18 embedding refinement, result fusion and
lock-mode filtering) with live-mode hardening:

* every model is loaded lazily, only when the selected mode actually needs it;
* a non-blocking lock drops overlapping live requests instead of queueing them;
* YOLO-World vocabulary is only re-applied when the prompt list changes;
* embedding refinement runs only for ``specific``/``combined``, only when
  taught objects exist, and only on the top-K most confident candidate boxes;
* nothing is imported from the temporary reference folder at runtime.
"""
from __future__ import annotations

import importlib.util
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from .. import config
from .db import db

log = logging.getLogger("pixi.vision.objects")

_VALID_MODES = ("combined", "known", "open_vocabulary", "specific")
_LOCK_PREFIXES = ("my ", "the ", "a ", "an ")
_LOCK_SYNONYMS = {
    "mobile": ["cell phone", "phone", "mobile phone", "smartphone"],
    "cell phone": ["mobile", "phone", "smartphone"],
    "phone": ["mobile", "cell phone", "smartphone"],
    "laptop": ["computer", "notebook"],
    "tv": ["television", "monitor", "screen"],
}
_DEFAULT_PROMPTS = ["person", "cup", "laptop", "bottle", "backpack", "chair", "phone", "book"]


def _normalize_mode(mode: Optional[str]) -> str:
    value = (mode or config.LIVE_OBJECT_DEFAULT_MODE or "open_vocabulary").strip().lower()
    return value if value in _VALID_MODES else config.LIVE_OBJECT_DEFAULT_MODE


def _parse_prompts(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = raw.replace("\n", ",").split(",")
    else:
        parts = list(raw)
    out: List[str] = []
    for part in parts:
        text = str(part or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _load_default_prompts() -> List[str]:
    path = config.OBJECT_VOCAB_PATH
    try:
        if path.exists():
            lines = []
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    lines.append(line)
            if lines:
                return lines
    except OSError:
        pass
    return list(_DEFAULT_PROMPTS)


def calculate_iou(box_a: Sequence[float], box_b: Sequence[float]) -> float:
    xa = max(box_a[0], box_b[0])
    ya = max(box_a[1], box_b[1])
    xb = min(box_a[2], box_b[2])
    yb = min(box_a[3], box_b[3])
    inter_w = max(0.0, xb - xa)
    inter_h = max(0.0, yb - ya)
    inter = inter_w * inter_h
    area_a = max(1.0, (box_a[2] - box_a[0]) * (box_a[3] - box_a[1]))
    area_b = max(1.0, (box_b[2] - box_b[0]) * (box_b[3] - box_b[1]))
    return inter / float(area_a + area_b - inter)


def fuse_detections(detections_list: Sequence[Sequence[Dict[str, Any]]],
                    iou_threshold: float = None) -> List[Dict[str, Any]]:
    threshold = config.OBJECT_IOU_NMS if iou_threshold is None else float(iou_threshold)
    all_dets: List[Dict[str, Any]] = []
    for dets in detections_list:
        if dets:
            all_dets.extend(dets)
    if not all_dets:
        return []

    def priority(det: Dict[str, Any]) -> Tuple[int, float]:
        type_score = {"specific": 3, "known": 2, "open_vocabulary": 1}.get(det.get("type"), 1)
        return (type_score, float(det.get("confidence") or 0.0))

    all_dets.sort(key=priority, reverse=True)
    fused: List[Dict[str, Any]] = []
    for det in all_dets:
        keep = True
        for existing in fused:
            if calculate_iou(det["bbox"], existing["bbox"]) >= threshold:
                if det.get("type") == "specific" and existing.get("type") != "specific":
                    existing["label"] = det["label"]
                    existing["type"] = "specific"
                    existing["source"] = "embedding"
                    existing["confidence"] = det["confidence"]
                    existing["specific_identity"] = det.get("specific_identity") or det["label"]
                keep = False
                break
        if keep:
            fused.append(det)
    return fused


def lock_is_match(detection: Dict[str, Any], target: str) -> bool:
    if not target:
        return True
    target_clean = target.lower().strip()
    for prefix in _LOCK_PREFIXES:
        if target_clean.startswith(prefix):
            target_clean = target_clean[len(prefix):].strip()
    label_clean = str(detection.get("label", "")).lower().strip()
    category_clean = str(detection.get("category", "")).lower().strip()
    specific_clean = str(detection.get("specific_identity", "")).lower().strip()
    valid_targets = [target_clean]
    if target_clean in _LOCK_SYNONYMS:
        valid_targets.extend(_LOCK_SYNONYMS[target_clean])
    for cand in [c for c in (label_clean, category_clean, specific_clean) if c]:
        for t in valid_targets:
            if cand == t:
                return True
            cand_words = set(cand.split())
            t_words = set(t.split())
            if t_words and cand_words and (t_words.issubset(cand_words) or cand_words.issubset(t_words)):
                return True
    return False


def filter_locked(detections: List[Dict[str, Any]], lock_mode: bool,
                  lock_target: str) -> Tuple[List[Dict[str, Any]], bool]:
    if not lock_mode or not str(lock_target or "").strip():
        return detections, False
    return [d for d in detections if lock_is_match(d, lock_target)], True


class LiveObjectDetector:
    """Lazy, thread-safe wrapper around the object pipelines."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rtdetr: Any = None
        self._rtdetr_failed = False
        self._yolo: Any = None
        self._yolo_failed = False
        self._vocab_key: Optional[Tuple[str, ...]] = None
        self._embedder: Any = None
        self._embedder_tf: Any = None
        self._embedder_failed = False
        self._device: Optional[str] = None
        self._errors: Dict[str, str] = {}

    # ------------------------------------------------------------------ #
    # lazy models
    # ------------------------------------------------------------------ #
    def _resolve_device(self) -> str:
        if self._device is not None:
            return self._device
        raw = str(config.OBJECT_DEVICE or "auto").strip()
        if raw and raw.lower() not in ("auto", "default"):
            self._device = raw
            return self._device
        try:
            import torch
            self._device = "cuda:0" if torch.cuda.is_available() else "cpu"
        except Exception:
            self._device = "cpu"
        return self._device

    def _load_rtdetr(self) -> Any:
        if self._rtdetr is not None or self._rtdetr_failed:
            return self._rtdetr
        try:
            from ultralytics import RTDETR
            log.info("Loading RT-DETR model %s", config.OBJECT_RTDETR_MODEL)
            self._rtdetr = RTDETR(config.OBJECT_RTDETR_MODEL)
        except Exception as exc:
            self._errors["rtdetr"] = str(exc)
            log.warning("RT-DETR unavailable (%s); trying YOLO fallback", exc)
            try:
                from ultralytics import YOLO
                self._rtdetr = YOLO("yolov8s.pt")
            except Exception as exc2:
                self._errors["rtdetr"] = f"{exc}; fallback: {exc2}"
                self._rtdetr_failed = True
                log.error("Known-object detector unavailable: %s", exc2)
                self._rtdetr = None
        return self._rtdetr

    def _load_yolo_world(self) -> Any:
        if self._yolo is not None or self._yolo_failed:
            return self._yolo
        try:
            from ultralytics import YOLO
            log.info("Loading YOLO-World model %s", config.OBJECT_YOLO_WORLD_MODEL)
            self._yolo = YOLO(config.OBJECT_YOLO_WORLD_MODEL)
            self._vocab_key = None
        except Exception as exc:
            self._errors["yolo_world"] = str(exc)
            log.warning("YOLO-World unavailable (%s); trying YOLO fallback", exc)
            try:
                from ultralytics import YOLO
                self._yolo = YOLO("yolov8s.pt")
                self._vocab_key = None
            except Exception as exc2:
                self._errors["yolo_world"] = f"{exc}; fallback: {exc2}"
                self._yolo_failed = True
                log.error("Open-vocabulary detector unavailable: %s", exc2)
                self._yolo = None
        return self._yolo

    def _apply_vocab(self, model: Any, prompts: List[str]) -> List[str]:
        if model is None or not hasattr(model, "set_classes"):
            return prompts
        key = tuple(prompts)
        if key == self._vocab_key:
            return prompts
        # Ultralytics YOLO-World's set_classes() triggers a runtime pip install
        # of its CLIP fork if missing, which blocks live requests.  Only apply
        # custom vocabulary when the CLIP backend is already available; otherwise
        # keep the model's built-in COCO vocabulary so detection still works.
        clip_ready = False
        try:
            clip_ready = importlib.util.find_spec("clip") is not None
        except Exception:
            clip_ready = False
        if not clip_ready:
            self._vocab_key = key
            self._errors["vocab"] = "CLIP text encoder not installed; using YOLO-World built-in vocabulary"
            return prompts
        try:
            model.set_classes(list(prompts))
            self._vocab_key = key
            self._errors.pop("vocab", None)
        except Exception as exc:
            self._errors["vocab"] = str(exc)
            log.warning("Could not set YOLO-World vocabulary: %s", exc)
        return prompts

    def _load_embedder(self) -> bool:
        if self._embedder is not None:
            return True
        if self._embedder_failed:
            return False
        try:
            import torch
            import torchvision.models as models
            import torchvision.transforms as T
            log.info("Loading ResNet18 backbone for taught-object refinement")
            backbone = models.resnet18(weights=models.ResNet18_Weights.DEFAULT)
            model = torch.nn.Sequential(*list(backbone.children())[:-1])
            model.eval()
            device = self._resolve_device()
            model.to(device)
            self._embedder = model
            self._embedder_tf = T.Compose([
                T.Resize((224, 224)),
                T.ToTensor(),
                T.Normalize(mean=[0.485, 0.456, 0.406], std=[0.229, 0.224, 0.225]),
            ])
            return True
        except Exception as exc:
            self._embedder_failed = True
            self._errors["embedding"] = str(exc)
            log.warning("Embedding backbone unavailable: %s", exc)
            return False

    # ------------------------------------------------------------------ #
    # inference helpers
    # ------------------------------------------------------------------ #
    def _predict(self, model: Any, image: np.ndarray, confidence: float) -> List[Dict[str, Any]]:
        results = model.predict(
            source=image, conf=confidence, verbose=False, device=self._resolve_device(),
        )
        out: List[Dict[str, Any]] = []
        for r in results:
            boxes = getattr(r, "boxes", None)
            if boxes is None:
                continue
            xyxy = boxes.xyxy.cpu().numpy()
            confs = boxes.conf.cpu().numpy()
            classes = boxes.cls.cpu().numpy()
            names = getattr(model, "names", {}) or {}
            for i in range(len(confs)):
                cls_id = int(classes[i])
                label = names.get(cls_id, f"class_{cls_id}") if isinstance(names, dict) else str(cls_id)
                out.append({
                    "bbox": [int(v) for v in xyxy[i].tolist()],
                    "label": str(label),
                    "category": str(label),
                    "confidence": round(float(confs[i]), 4),
                })
        return out

    def _detect_known(self, image: np.ndarray, confidence: float) -> List[Dict[str, Any]]:
        model = self._load_rtdetr()
        if model is None:
            return []
        try:
            dets = self._predict(model, image, confidence)
            for d in dets:
                d["type"] = "known"
                d["source"] = "rtdetr"
            return dets
        except Exception as exc:
            self._errors["rtdetr"] = str(exc)
            log.error("Known detector failed: %s", exc)
            return []

    def _detect_open_vocab(self, image: np.ndarray, confidence: float,
                           prompts: List[str]) -> List[Dict[str, Any]]:
        model = self._load_yolo_world()
        if model is None:
            return []
        try:
            self._apply_vocab(model, prompts)
            dets = self._predict(model, image, confidence)
            for d in dets:
                d["type"] = "open_vocabulary"
                d["source"] = "yolo_world"
            return dets
        except Exception as exc:
            self._errors["yolo_world"] = str(exc)
            log.error("Open-vocabulary detector failed: %s", exc)
            return []
        finally:
            # Vocabulary may have been mutated by the model; keep our key in sync.
            try:
                if hasattr(model, "names"):
                    self._vocab_key = tuple(prompts)
            except Exception:
                pass

    def _embed_crop(self, crop_bgr: np.ndarray) -> Optional[np.ndarray]:
        if not self._load_embedder() or crop_bgr is None or crop_bgr.size == 0:
            return None
        try:
            from PIL import Image
            import torch
            rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB)
            pil_img = Image.fromarray(rgb).convert("RGB")
            tensor = self._embedder_tf(pil_img).unsqueeze(0).to(self._resolve_device())
            with torch.no_grad():
                feat = self._embedder(tensor).squeeze().cpu().numpy()
            norm = float(np.linalg.norm(feat))
            if norm > 0:
                feat = feat / norm
            return feat.astype(np.float32)
        except Exception as exc:
            self._errors["embedding"] = str(exc)
            return None

    def _refine_specific(self, image: np.ndarray, detections: List[Dict[str, Any]],
                         threshold: float) -> List[Dict[str, Any]]:
        if not detections or db.count_embeddings() <= 0:
            return detections
        if not self._load_embedder():
            return detections
        h, w = image.shape[:2]
        ranked = sorted(range(len(detections)),
                        key=lambda i: float(detections[i].get("confidence") or 0.0),
                        reverse=True)
        top = set(ranked[: max(1, int(config.MAX_SPECIFIC_CANDIDATES))])
        refined: List[Dict[str, Any]] = []
        for idx, det in enumerate(detections):
            if idx not in top:
                refined.append(det)
                continue
            bbox = det.get("bbox") or [0, 0, 0, 0]
            x1, y1 = max(0, int(bbox[0])), max(0, int(bbox[1]))
            x2, y2 = min(w, int(bbox[2])), min(h, int(bbox[3]))
            if x2 - x1 <= 10 or y2 - y1 <= 10:
                refined.append(det)
                continue
            emb = self._embed_crop(image[y1:y2, x1:x2])
            if emb is None:
                refined.append(det)
                continue
            matched_name, similarity = db.find_best_matching_object(emb, min_threshold=threshold)
            if matched_name:
                copy = dict(det)
                copy.update({
                    "label": matched_name,
                    "specific_identity": matched_name,
                    "type": "specific",
                    "source": "embedding",
                    "confidence": round(float(similarity), 4),
                })
                refined.append(copy)
            else:
                refined.append(det)
        return refined

    # ------------------------------------------------------------------ #
    # public API
    # ------------------------------------------------------------------ #
    def status(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "defaultMode": config.LIVE_OBJECT_DEFAULT_MODE,
            "fpsCap": config.LIVE_OBJECT_FPS_CAP,
            "frameWidth": config.LIVE_FRAME_WIDTH,
            "maxSpecificCandidates": config.MAX_SPECIFIC_CANDIDATES,
            "models": {
                "rtdetr": {"name": config.OBJECT_RTDETR_MODEL, "loaded": self._rtdetr is not None},
                "yolo_world": {"name": config.OBJECT_YOLO_WORLD_MODEL, "loaded": self._yolo is not None},
                "embedding": {"loaded": self._embedder is not None},
            },
            "taughtObjects": db.count_embeddings(),
            "errors": dict(self._errors),
        }

    def detect(self, image: np.ndarray, mode: Optional[str] = None, lock_mode: bool = False,
               lock_target: str = "", prompts: Any = None, confidence: Optional[float] = None,
               similarity: Optional[float] = None) -> Dict[str, Any]:
        started = time.perf_counter()
        resolved_mode = _normalize_mode(mode)
        if image is None or getattr(image, "size", 0) == 0:
            return {"ok": False, "busy": False, "status": "error", "message": "No image",
                    "mode": resolved_mode, "detections": [], "meta": {"ms": 0.0}}

        if not self._lock.acquire(blocking=False):
            return {"ok": False, "busy": True, "status": "busy", "mode": resolved_mode,
                    "detections": [], "meta": {"ms": round((time.perf_counter() - started) * 1000, 2)}}

        try:
            h, w = image.shape[:2]
            prompt_list = _parse_prompts(prompts)
            if not prompt_list:
                prompt_list = _load_default_prompts()
            conf_known = float(config.OBJECT_KNOWN_CONF if confidence is None else confidence)
            conf_open = float(
                config.OBJECT_OPEN_VOCAB_CONF
                if confidence is None and resolved_mode == "open_vocabulary"
                else conf_known
            )
            sim_threshold = float(config.OBJECT_SPECIFIC_SIMILARITY if similarity is None else similarity)
            candidate_lists: List[List[Dict[str, Any]]] = []
            models_used: List[str] = []

            if resolved_mode in ("combined", "known", "specific"):
                known = self._detect_known(image, conf_known)
                candidate_lists.append(known)
                models_used.append("rtdetr")
            if resolved_mode in ("combined", "open_vocabulary"):
                opened = self._detect_open_vocab(image, conf_open, prompt_list)
                candidate_lists.append(opened)
                models_used.append("yolo_world")

            detections = fuse_detections(candidate_lists)

            # Prioritize taught/custom objects whenever embeddings exist.
            # This lets a trained object (e.g. "My Mobile") override a generic
            # detection (e.g. "cell phone") in any mode; unmatched objects keep
            # their general label.
            if detections and db.count_embeddings() > 0:
                detections = self._refine_specific(image, detections, sim_threshold)
                if "embedding" not in models_used:
                    models_used.append("embedding")

            detections, locked = filter_locked(detections, bool(lock_mode), str(lock_target or ""))
            # Stable display order: highest confidence first.
            detections.sort(key=lambda d: float(d.get("confidence") or 0.0), reverse=True)
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
            return {
                "ok": True,
                "busy": False,
                "status": "success",
                "mode": resolved_mode,
                "lock_mode": locked,
                "lock_target": str(lock_target or "") if locked else None,
                "detections": detections,
                "meta": {
                    "ms": elapsed_ms,
                    "width": int(w),
                    "height": int(h),
                    "count": len(detections),
                    "modelsUsed": models_used,
                    "prompts": prompt_list[:24],
                    "errors": dict(self._errors),
                    "taughtObjects": db.count_embeddings(),
                },
            }
        finally:
            self._lock.release()

    def teach_object(self, name: str, category: str, description: str,
                     images_bgr: Sequence[np.ndarray]) -> Dict[str, Any]:
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("Missing required 'name' parameter")
        if not self._load_embedder():
            raise RuntimeError(self._errors.get("embedding") or "Embedding backbone unavailable")
        existing = db.get_object_by_name(clean_name)
        obj = existing or db.create_object(
            name=clean_name,
            category=(category or "custom").strip() or "general",
            description=(description or "").strip(),
        )
        added = 0
        for idx, image in enumerate(images_bgr):
            if image is None or getattr(image, "size", 0) == 0:
                continue
            emb = self._embed_crop(image)
            if emb is None:
                continue
            db.add_embedding(obj.id, emb.tolist())
            db.add_image_record(obj.id, f"upload-{idx}")
            added += 1
        return {
            "ok": True,
            "status": "success",
            "id": obj.id,
            "name": obj.name,
            "message": f"Taught object '{obj.name}' with {added} embeddings",
        }


_detector: Optional[LiveObjectDetector] = None
_detector_lock = threading.Lock()


def get_object_detector() -> LiveObjectDetector:
    global _detector
    if _detector is None:
        with _detector_lock:
            if _detector is None:
                _detector = LiveObjectDetector()
    return _detector
