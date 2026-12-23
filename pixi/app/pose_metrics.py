"""Pose metrics parity module for PIXI's AR live vision.

Mirrors ``pixi/static/pose-metrics.js`` exactly: same landmark indices,
visibility gate (>= 0.5), EMA smoothing, formulas, rounding and output names.
Pure math only (O(1) trig per frame); no segmentation/depth/re-id/calibration.
Used by tests to verify the browser math stays in sync.
"""
from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

VISIBILITY_THRESHOLD = 0.5
EMA_ALPHA = 0.28
PROXIMITY_NEAR = 0.18

LANDMARKS = {
    "nose": 0,
    "leftShoulder": 11, "rightShoulder": 12,
    "leftElbow": 13, "rightElbow": 14,
    "leftWrist": 15, "rightWrist": 16,
    "leftHip": 23, "rightHip": 24,
    "leftKnee": 25, "rightKnee": 26,
    "leftAnkle": 27, "rightAnkle": 28,
}

CONNECTIONS: List[Tuple[int, int]] = [
    (0, 1), (1, 2), (2, 3), (3, 7),
    (0, 4), (4, 5), (5, 6), (6, 8),
    (9, 10),
    (11, 12), (11, 13), (13, 15), (15, 17), (15, 19), (15, 21), (17, 19),
    (12, 14), (14, 16), (16, 18), (16, 20), (16, 22), (18, 20),
    (11, 23), (12, 24), (23, 24),
    (23, 25), (24, 26), (25, 27), (26, 28), (27, 29), (28, 30),
    (29, 31), (30, 32), (27, 31), (28, 32),
]


def _get(p: Any, key: str, default: Any = 0.0) -> Any:
    if p is None:
        return default
    if isinstance(p, dict):
        value = p.get(key, default)
    else:
        value = getattr(p, key, default)
    return default if value is None else value


def _num(value: Any, fallback: float) -> float:
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    return float(fallback)


def _round(value: float, digits: int) -> float:
    return round(float(value), digits)


def visibility_of(p: Any) -> float:
    if p is None:
        return 0.0
    vis = _num(_get(p, "visibility", 1.0), 0.0)
    pres = _num(_get(p, "presence", 1.0), 0.0)
    return min(vis, pres)


def point_visible(p: Any) -> bool:
    return p is not None and visibility_of(p) >= VISIBILITY_THRESHOLD


def clone_point(p: Any) -> Dict[str, float]:
    return {
        "x": _num(_get(p, "x", 0.0), 0.0),
        "y": _num(_get(p, "y", 0.0), 0.0),
        "z": _num(_get(p, "z", 0.0), 0.0),
        "visibility": _num(_get(p, "visibility", 1.0), 1.0),
        "presence": _num(_get(p, "presence", 1.0), 1.0),
    }


def smooth_points(prev: Optional[Sequence[Any]], next_points: Optional[Sequence[Any]],
                  alpha: float = EMA_ALPHA) -> List[Dict[str, float]]:
    if not next_points:
        return []
    a = EMA_ALPHA if alpha is None else float(alpha)
    if not prev or len(prev) != len(next_points):
        return [clone_point(p) for p in next_points]
    out: List[Dict[str, float]] = []
    for old, cur in zip(prev, next_points):
        if cur is None:
            out.append(clone_point(old) if old is not None else clone_point(None))
            continue
        cp = clone_point(cur)
        if old is None:
            out.append(cp)
            continue
        ox, oy, oz = _num(_get(old, "x", 0.0), 0.0), _num(_get(old, "y", 0.0), 0.0), _num(_get(old, "z", 0.0), 0.0)
        out.append({
            "x": ox + (cp["x"] - ox) * a,
            "y": oy + (cp["y"] - oy) * a,
            "z": oz + (cp["z"] - oz) * a,
            "visibility": cp["visibility"],
            "presence": cp["presence"],
        })
    return out


def _pick_set(indices: Sequence[int], image: Optional[Sequence[Any]],
              world: Optional[Sequence[Any]]) -> Optional[Tuple[str, Sequence[Any]]]:
    for name, pts in (("world", world), ("image", image)):
        if not pts or len(pts) < 33:
            continue
        if all(point_visible(pts[i]) for i in indices):
            return name, pts
    return None


def _angle_deg(a: Any, b: Any, c: Any, use3d: bool) -> float:
    ux = _num(_get(a, "x", 0.0), 0.0) - _num(_get(b, "x", 0.0), 0.0)
    uy = _num(_get(a, "y", 0.0), 0.0) - _num(_get(b, "y", 0.0), 0.0)
    uz = (_num(_get(a, "z", 0.0), 0.0) - _num(_get(b, "z", 0.0), 0.0)) if use3d else 0.0
    vx = _num(_get(c, "x", 0.0), 0.0) - _num(_get(b, "x", 0.0), 0.0)
    vy = _num(_get(c, "y", 0.0), 0.0) - _num(_get(b, "y", 0.0), 0.0)
    vz = (_num(_get(c, "z", 0.0), 0.0) - _num(_get(b, "z", 0.0), 0.0)) if use3d else 0.0
    dot = ux * vx + uy * vy + uz * vz
    cx = uy * vz - uz * vy
    cy = uz * vx - ux * vz
    cz = ux * vy - uy * vx
    cross = math.sqrt(cx * cx + cy * cy + cz * cz)
    return math.atan2(cross, dot) * 180.0 / math.pi


def _mid(a: Any, b: Any) -> Dict[str, float]:
    return {
        "x": (_num(_get(a, "x", 0.0), 0.0) + _num(_get(b, "x", 0.0), 0.0)) / 2.0,
        "y": (_num(_get(a, "y", 0.0), 0.0) + _num(_get(b, "y", 0.0), 0.0)) / 2.0,
        "z": (_num(_get(a, "z", 0.0), 0.0) + _num(_get(b, "z", 0.0), 0.0)) / 2.0,
    }


def _dist(a: Any, b: Any, use3d: bool) -> float:
    dx = _num(_get(a, "x", 0.0), 0.0) - _num(_get(b, "x", 0.0), 0.0)
    dy = _num(_get(a, "y", 0.0), 0.0) - _num(_get(b, "y", 0.0), 0.0)
    dz = (_num(_get(a, "z", 0.0), 0.0) - _num(_get(b, "z", 0.0), 0.0)) if use3d else 0.0
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def _metric(value: Optional[float], ok: bool, source: Optional[str], digits: int,
            extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "ok": bool(ok),
        "value": _round(value, digits) if ok and value is not None else None,
        "source": source,
    }
    if extra:
        out.update(extra)
    return out


def _angle_metric(indices: Sequence[int], image: Optional[Sequence[Any]],
                  world: Optional[Sequence[Any]]) -> Dict[str, Any]:
    picked = _pick_set(indices, image, world)
    if picked is None:
        return _metric(None, False, None, 1)
    name, pts = picked
    value = _angle_deg(pts[indices[0]], pts[indices[1]], pts[indices[2]], name == "world")
    return _metric(value, True, name, 1)


def _torso_metric(image: Optional[Sequence[Any]], world: Optional[Sequence[Any]]) -> Dict[str, Any]:
    picked = _pick_set([11, 12, 23, 24], image, world)
    if picked is None:
        return _metric(None, False, None, 1)
    name, pts = picked
    ms = _mid(pts[11], pts[12])
    mh = _mid(pts[23], pts[24])
    dx = ms["x"] - mh["x"]
    dy = ms["y"] - mh["y"]
    value = abs(math.atan2(dx, -dy) * 180.0 / math.pi)
    return _metric(value, True, name, 1)


def _normalizer_for(set_name: str, image: Optional[Sequence[Any]],
                    world: Optional[Sequence[Any]]) -> float:
    pts = world if set_name == "world" else image
    if not pts or len(pts) < 33:
        return 0.0
    use3d = set_name == "world"
    if point_visible(pts[11]) and point_visible(pts[12]):
        sw = _dist(pts[11], pts[12], use3d)
        if sw > 1e-5:
            return sw
    if all(point_visible(pts[i]) for i in (11, 12, 23, 24)):
        tl = _dist(_mid(pts[11], pts[12]), _mid(pts[23], pts[24]), use3d)
        if tl > 1e-5:
            return tl
    return 0.0


def _distance_metric(indices: Sequence[int], image: Optional[Sequence[Any]],
                     world: Optional[Sequence[Any]]) -> Dict[str, Any]:
    picked = _pick_set(indices, image, world)
    if picked is None:
        return _metric(None, False, None, 3, {"raw": None})
    name, pts = picked
    raw = _dist(pts[indices[0]], pts[indices[1]], name == "world")
    norm = _normalizer_for(name, image, world)
    if not norm > 1e-5:
        norm = _normalizer_for("image" if name == "world" else "world", image, world)
    ok = norm > 1e-5
    value = (raw / norm) if ok else 0.0
    return _metric(value, ok, name, 3, {"raw": _round(raw, 4)})


def _compute_proximity(image: Optional[Sequence[Any]], detections: Optional[Sequence[Dict[str, Any]]],
                       width: Any, height: Any) -> Dict[str, Any]:
    fail = {
        "ok": False, "value": None, "near": False, "threshold": PROXIMITY_NEAR,
        "anchor": None, "label": None, "type": None, "bbox": None,
    }
    if not image or len(image) < 33 or not detections:
        return fail
    w = _num(width, 0.0)
    h = _num(height, 0.0)
    if w <= 0 or h <= 0:
        return fail
    anchors: List[Tuple[str, float, float]] = []
    if point_visible(image[15]):
        anchors.append(("leftWrist", _num(_get(image[15], "x", 0.0), 0.0) * w,
                        _num(_get(image[15], "y", 0.0), 0.0) * h))
    if point_visible(image[16]):
        anchors.append(("rightWrist", _num(_get(image[16], "x", 0.0), 0.0) * w,
                        _num(_get(image[16], "y", 0.0), 0.0) * h))
    if point_visible(image[23]) and point_visible(image[24]):
        anchors.append((
            "bodyCenter",
            (_num(_get(image[23], "x", 0.0), 0.0) + _num(_get(image[24], "x", 0.0), 0.0)) * 0.5 * w,
            (_num(_get(image[23], "y", 0.0), 0.0) + _num(_get(image[24], "y", 0.0), 0.0)) * 0.5 * h,
        ))
    if not anchors:
        return fail
    diag = math.sqrt(w * w + h * h)
    best: Optional[Dict[str, Any]] = None
    for anchor_name, ax, ay in anchors:
        for det in detections:
            bbox = det.get("bbox") if isinstance(det, dict) else None
            if not bbox or len(bbox) < 4:
                continue
            x1, y1, x2, y2 = (_num(bbox[0], 0.0), _num(bbox[1], 0.0),
                              _num(bbox[2], 0.0), _num(bbox[3], 0.0))
            cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
            px = math.sqrt((ax - cx) ** 2 + (ay - cy) ** 2)
            if best is None or px < best["px"]:
                best = {
                    "px": px, "anchor": anchor_name,
                    "label": det.get("label") or det.get("specific_identity") or "object",
                    "type": det.get("type") or det.get("source"),
                    "bbox": [bbox[0], bbox[1], bbox[2], bbox[3]],
                    "anchorX": ax, "anchorY": ay, "cx": cx, "cy": cy,
                }
    if best is None:
        return fail
    value = best["px"] / diag
    return {
        "ok": True, "value": _round(value, 3), "rawPx": _round(best["px"], 1),
        "near": value <= PROXIMITY_NEAR, "threshold": PROXIMITY_NEAR,
        "anchor": best["anchor"], "label": best["label"], "type": best["type"],
        "bbox": best["bbox"], "anchorX": best["anchorX"], "anchorY": best["anchorY"],
    }


def compute_metrics(image: Optional[Sequence[Any]], world: Optional[Sequence[Any]],
                    detections: Optional[Sequence[Dict[str, Any]]] = None,
                    width: Any = 0, height: Any = 0) -> Dict[str, Any]:
    img = image if image and len(image) >= 33 else None
    wld = world if world and len(world) >= 33 else None
    dets = list(detections or [])
    visible_count = 0
    if img:
        for p in img:
            if point_visible(p):
                visible_count += 1
    presence = visible_count >= 5
    angles = {
        "leftElbow": _angle_metric([11, 13, 15], img, wld),
        "rightElbow": _angle_metric([12, 14, 16], img, wld),
        "leftKnee": _angle_metric([23, 25, 27], img, wld),
        "rightKnee": _angle_metric([24, 26, 28], img, wld),
        "leftHip": _angle_metric([11, 23, 25], img, wld),
        "rightHip": _angle_metric([12, 24, 26], img, wld),
        "leftShoulder": _angle_metric([23, 11, 13], img, wld),
        "rightShoulder": _angle_metric([24, 12, 14], img, wld),
        "torsoLean": _torso_metric(img, wld),
    }
    distances = {
        "wristToWrist": _distance_metric([15, 16], img, wld),
        "ankleStance": _distance_metric([27, 28], img, wld),
        "leftWristToHip": _distance_metric([15, 23], img, wld),
        "rightWristToHip": _distance_metric([16, 24], img, wld),
    }
    proximity = _compute_proximity(img, dets, width, height)
    return {
        "presence": presence,
        "angles": angles,
        "distances": distances,
        "proximity": proximity,
    }
