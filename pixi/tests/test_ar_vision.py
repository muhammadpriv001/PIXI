"""Lightweight verification for AR live vision (pose metrics + object pipeline glue).

Run from ``pixi/``:
    .venv\\Scripts\\python.exe -m unittest tests.test_ar_vision -v
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config, pose_metrics, vision
from app.object_intelligence.db import DatabaseManager
from app.object_intelligence.detector import (
    calculate_iou,
    filter_locked,
    fuse_detections,
    lock_is_match,
)

PIXI_DIR = Path(__file__).resolve().parents[1]
STATIC_DIR = PIXI_DIR / "static"


def _synthetic_landmarks():
    pts = [
        {"x": 0.5, "y": 0.5, "z": 0.0, "visibility": 0.9, "presence": 0.9}
        for _ in range(33)
    ]
    # Left arm: shoulder (0.4,0.4) -> elbow (0.4,0.6) -> wrist (0.6,0.6): 90 deg at elbow.
    pts[11] = {"x": 0.4, "y": 0.4, "z": 0.0, "visibility": 0.9, "presence": 0.9}
    pts[13] = {"x": 0.4, "y": 0.6, "z": 0.0, "visibility": 0.9, "presence": 0.9}
    pts[15] = {"x": 0.6, "y": 0.6, "z": 0.0, "visibility": 0.9, "presence": 0.9}
    # Right arm: hide elbow so its elbow angle must be "--" (low visibility gate).
    pts[12] = {"x": 0.6, "y": 0.4, "z": 0.0, "visibility": 0.9, "presence": 0.9}
    pts[14] = {"x": 0.6, "y": 0.6, "z": 0.0, "visibility": 0.2, "presence": 0.2}
    pts[16] = {"x": 0.8, "y": 0.5, "z": 0.0, "visibility": 0.9, "presence": 0.9}
    pts[23] = {"x": 0.45, "y": 0.7, "z": 0.0, "visibility": 0.9, "presence": 0.9}
    pts[24] = {"x": 0.55, "y": 0.7, "z": 0.0, "visibility": 0.9, "presence": 0.9}
    pts[25] = {"x": 0.45, "y": 0.85, "z": 0.0, "visibility": 0.9, "presence": 0.9}
    pts[27] = {"x": 0.4, "y": 0.95, "z": 0.0, "visibility": 0.9, "presence": 0.9}
    pts[26] = {"x": 0.55, "y": 0.85, "z": 0.0, "visibility": 0.9, "presence": 0.9}
    pts[28] = {"x": 0.6, "y": 0.95, "z": 0.0, "visibility": 0.9, "presence": 0.9}
    return pts


class PoseMetricsTests(unittest.TestCase):
    def test_visibility_gate_and_angles(self):
        img = _synthetic_landmarks()
        metrics = pose_metrics.compute_metrics(img, None, [], 100, 100)
        self.assertTrue(metrics["presence"])
        self.assertTrue(metrics["angles"]["leftElbow"]["ok"])
        self.assertAlmostEqual(metrics["angles"]["leftElbow"]["value"], 90.0, places=1)
        self.assertEqual(metrics["angles"]["leftElbow"]["source"], "image")
        # Low-visibility right elbow hides right elbow angle.
        self.assertFalse(metrics["angles"]["rightElbow"]["ok"])
        self.assertIsNone(metrics["angles"]["rightElbow"]["value"])
        # Torso lean: shoulders midpoint (0.5,0.4), hips midpoint (0.5,0.7) => vertical.
        self.assertAlmostEqual(metrics["angles"]["torsoLean"]["value"], 0.0, places=1)

    def test_world_landmarks_preferred(self):
        img = _synthetic_landmarks()
        world = [dict(p) for p in img]
        # World points bend left elbow to 180 deg (straight arm).
        world[15] = {"x": 0.4, "y": 0.8, "z": 0.0, "visibility": 0.9, "presence": 0.9}
        metrics = pose_metrics.compute_metrics(img, world, [], 100, 100)
        self.assertEqual(metrics["angles"]["leftElbow"]["source"], "world")
        self.assertAlmostEqual(metrics["angles"]["leftElbow"]["value"], 180.0, places=1)

    def test_distances_and_proximity(self):
        img = _synthetic_landmarks()
        dets = [
            {"bbox": [55, 55, 65, 65], "label": "cup", "type": "open_vocabulary", "confidence": 0.9},
            {"bbox": [0, 0, 10, 10], "label": "cup", "type": "open_vocabulary", "confidence": 0.8},
        ]
        metrics = pose_metrics.compute_metrics(img, None, dets, 100, 100)
        self.assertTrue(metrics["distances"]["wristToWrist"]["ok"])
        # wrist distance sqrt(0.2^2 + 0.1^2) normalized by shoulder width 0.2.
        self.assertAlmostEqual(metrics["distances"]["wristToWrist"]["value"], 1.118, places=3)
        prox = metrics["proximity"]
        self.assertTrue(prox["ok"])
        self.assertTrue(prox["near"])
        self.assertEqual(prox["label"], "cup")
        self.assertEqual(prox["anchor"], "leftWrist")

    def test_smoothing_ema(self):
        prev = [{"x": 0.0, "y": 0.0, "z": 0.0, "visibility": 0.9, "presence": 0.9} for _ in range(33)]
        cur = [{"x": 1.0, "y": 1.0, "z": 0.0, "visibility": 0.9, "presence": 0.9} for _ in range(33)]
        out = pose_metrics.smooth_points(prev, cur)
        self.assertAlmostEqual(out[0]["x"], pose_metrics.EMA_ALPHA, places=6)
        self.assertAlmostEqual(out[0]["y"], pose_metrics.EMA_ALPHA, places=6)
        first = pose_metrics.smooth_points(None, cur)
        self.assertAlmostEqual(first[0]["x"], 1.0, places=6)

    def test_js_python_metrics_parity(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        img = _synthetic_landmarks()
        dets = [{"bbox": [55, 55, 65, 65], "label": "cup", "type": "open_vocabulary", "confidence": 0.9}]
        js_path = (STATIC_DIR / "pose-metrics.js").as_posix()
        script = (
            f"const fs=require('fs'); require('{js_path}');"
            "const input=JSON.parse(fs.readFileSync(0,'utf8'));"
            "const out=globalThis.PoseMetrics.computeMetrics({image:input.img,world:null,detections:input.dets,width:100,height:100});"
            "process.stdout.write(JSON.stringify(out));"
        )
        proc = subprocess.run(
            [node, "-e", script],
            input=json.dumps({"img": img, "dets": dets}),
            capture_output=True, text=True, timeout=20, check=True,
        )
        js_metrics = json.loads(proc.stdout)
        py_metrics = pose_metrics.compute_metrics(img, None, dets, 100, 100)
        self.assertEqual(js_metrics["presence"], py_metrics["presence"])
        for key in py_metrics["angles"]:
            self.assertEqual(js_metrics["angles"][key]["ok"], py_metrics["angles"][key]["ok"], key)
            self.assertEqual(js_metrics["angles"][key]["value"], py_metrics["angles"][key]["value"], key)
        for key in py_metrics["distances"]:
            self.assertEqual(js_metrics["distances"][key]["ok"], py_metrics["distances"][key]["ok"], key)
            self.assertEqual(js_metrics["distances"][key]["value"], py_metrics["distances"][key]["value"], key)
        for key in ("ok", "value", "near", "threshold", "anchor", "label", "type"):
            self.assertEqual(js_metrics["proximity"][key], py_metrics["proximity"][key], key)


class ObjectPipelineGlueTests(unittest.TestCase):
    def test_iou_and_fusion_prefers_specific(self):
        a = [0, 0, 100, 100]
        b = [0, 0, 100, 100]
        self.assertAlmostEqual(calculate_iou(a, b), 1.0, places=5)
        known = [{"bbox": [0, 0, 100, 100], "label": "cup", "type": "known", "confidence": 0.8}]
        specific = [{"bbox": [2, 2, 98, 98], "label": "My Cup", "specific_identity": "My Cup",
                     "type": "specific", "confidence": 0.77}]
        fused = fuse_detections([known, specific], iou_threshold=0.5)
        self.assertEqual(len(fused), 1)
        self.assertEqual(fused[0]["label"], "My Cup")
        self.assertEqual(fused[0]["type"], "specific")

    def test_lock_filter(self):
        dets = [
            {"label": "cell phone", "category": "cell phone", "bbox": [0, 0, 10, 10]},
            {"label": "cup", "category": "cup", "bbox": [20, 20, 30, 30]},
        ]
        self.assertTrue(lock_is_match(dets[0], "my phone"))
        kept, locked = filter_locked(dets, True, "My Cup")
        self.assertTrue(locked)
        self.assertEqual([d["label"] for d in kept], ["cup"])
        kept2, locked2 = filter_locked(dets, False, "My Cup")
        self.assertFalse(locked2)
        self.assertEqual(len(kept2), 2)

    def test_sqlite_schema_and_embedding_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = DatabaseManager(str(Path(tmp) / "objects.db"))
            obj = manager.create_object("My Cup", "kitchen", "favorite mug")
            manager.add_embedding(obj.id, [1.0, 0.0, 0.0])
            manager.add_image_record(obj.id, "sample.jpg")
            objs = manager.get_all_objects()
            self.assertEqual(len(objs), 1)
            self.assertEqual(objs[0].image_count, 1)
            self.assertEqual(objs[0].embedding_count, 1)
            name, sim = manager.find_best_matching_object([0.99, 0.01, 0.0], min_threshold=0.7)
            self.assertEqual(name, "My Cup")
            self.assertGreater(sim, 0.99)
            self.assertEqual(manager.count_embeddings(), 1)
            self.assertTrue(manager.delete_object(obj.id))
            self.assertEqual(manager.get_all_objects(), [])

    def test_config_defaults_and_assets(self):
        self.assertEqual(config.LIVE_OBJECT_DEFAULT_MODE, "open_vocabulary")
        self.assertTrue(1.0 <= config.LIVE_OBJECT_FPS_CAP <= 15.0)
        self.assertTrue(config.AR_POSE_MODEL_LITE.exists())
        self.assertTrue(config.AR_POSE_MODEL_FULL.exists())
        self.assertTrue((STATIC_DIR / "pose-metrics.js").exists())
        self.assertTrue((STATIC_DIR / "vendor" / "mediapipe" / "vision_bundle.mjs").exists())
        self.assertTrue((STATIC_DIR / "vendor" / "mediapipe" / "wasm" / "vision_wasm_internal.js").exists())
        self.assertTrue((STATIC_DIR / "vendor" / "mediapipe" / "wasm" / "vision_wasm_internal.wasm").exists())
        # AR display only: tracking lines + boxes, no metrics table markup.
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn("ar-smart-overlay", html)
        self.assertIn("ar-pose-toggle", html)
        self.assertNotIn("ar-metrics-toggle", html)
        self.assertNotIn("ar-pose-metrics", html)
        # Whole camera feed fits inside the smart box (no crop), and the
        # overlay canvas uses the same fit so skeleton/boxes stay aligned.
        import re
        css = (STATIC_DIR / "ar.css").read_text(encoding="utf-16")
        cam_rule = re.search(r"\.ar-smart-camera\s*\{[^}]*\}", css)
        overlay_rule = re.search(r"\.ar-smart-overlay\s*\{[^}]*\}", css)
        self.assertIsNotNone(cam_rule)
        self.assertIsNotNone(overlay_rule)
        self.assertIn("object-fit: contain", cam_rule.group(0))
        self.assertIn("object-fit: contain", overlay_rule.group(0))


class FakeDetector:
    def __init__(self):
        self.calls = []

    def detect(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "ok": True, "busy": False, "status": "success",
            "mode": kwargs.get("mode") or "open_vocabulary",
            "lock_mode": bool(kwargs.get("lock_mode")),
            "lock_target": kwargs.get("lock_target") if kwargs.get("lock_mode") else None,
            "detections": [{"bbox": [1, 2, 30, 40], "label": "cup", "confidence": 0.81,
                            "type": "open_vocabulary"}],
            "meta": {"ms": 12.3, "count": 1},
        }


class VisionRouterTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(vision.router)
        self.client = TestClient(app)
        self.fake = FakeDetector()
        self._orig_get = vision.get_object_detector
        vision.get_object_detector = lambda: self.fake

    def tearDown(self):
        vision.get_object_detector = self._orig_get

    def test_config_endpoint(self):
        r = self.client.get("/api/ar/vision/config")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["defaultMode"], "open_vocabulary")
        self.assertEqual(data["poseModels"]["lite"], "/static/models/pose_landmarker_lite.task")
        self.assertEqual(data["poseModels"]["full"], "/static/models/pose_landmarker_full.task")

    def test_detect_rejects_invalid_image(self):
        r = self.client.post("/api/ar/detect", files={"file": ("bad.jpg", b"not-an-image", "image/jpeg")})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.fake.calls, [])

    def test_detect_accepts_form_fields_and_adjusts_size_additively(self):
        import cv2
        import numpy as np
        ok, buf = cv2.imencode(".jpg", np.zeros((240, 320, 3), dtype=np.uint8))
        self.assertTrue(ok)
        r = self.client.post(
            "/api/ar/detect",
            files={"file": ("frame.jpg", buf.tobytes(), "image/jpeg")},
            data={
                "mode": "specific",
                "lock_mode": "true",
                "lock_target": "My Cup",
                "open_vocab_prompts": "cup, bottle",
                "max_width": "160",
            },
        )
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["ok"])
        self.assertIn("detections", body)
        self.assertIn("meta", body)
        self.assertEqual(self.fake.calls[0]["mode"], "specific")
        self.assertTrue(self.fake.calls[0]["lock_mode"])
        self.assertEqual(self.fake.calls[0]["lock_target"], "My Cup")
        self.assertEqual(self.fake.calls[0]["prompts"], "cup, bottle")
        # Resized to requested max width by the route before detection.
        self.assertEqual(self.fake.calls[0]["image"].shape[1], 160)


if __name__ == "__main__":
    unittest.main()
