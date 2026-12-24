"""Tests for unified real-time Visual Intelligence.

Run from ``pixi/``:
    .venv\\Scripts\\python.exe -m unittest tests.test_visual_intelligence -v
"""
from __future__ import annotations

import asyncio
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config, db
from app.visual_intelligence import camera as camera_mod
from app.visual_intelligence import identity as identity_mod
from app.visual_intelligence import investigation as inv_mod
from app.visual_intelligence.pipeline import RealtimeVisionPipeline, VisualTracker, iou
from app.visual_intelligence.service import VisualIntelligenceService
from app.visual_intelligence.store import MediaStore
from app.visual_intelligence.types import CameraStatus, IdentityStatus, MediaType, RecordingState


def _jpeg_bytes(color=(30, 120, 200), w=160, h=120) -> bytes:
    img = np.zeros((h, w, 3), dtype=np.uint8)
    img[:] = color
    cv2.rectangle(img, (20, 20), (w - 20, h - 20), (240, 240, 240), 2)
    ok, enc = cv2.imencode(".jpg", img)
    assert ok
    return bytes(enc)


class _TempDB:
    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db = db.DB_PATH
        self._old_media = config.MEDIA_ROOT
        self._old_evidence = config.EVIDENCE_DIR

    def __enter__(self):
        root = Path(self._tmp.name)
        db.DB_PATH = str(root / "test_pixi.db")
        config.MEDIA_ROOT = root / "media"
        config.EVIDENCE_DIR = root / "evidence"
        db.init()
        return root

    def __exit__(self, *exc):
        db.DB_PATH = self._old_db
        config.MEDIA_ROOT = self._old_media
        config.EVIDENCE_DIR = self._old_evidence
        self._tmp.cleanup()


class MediaStoreTests(unittest.TestCase):
    def test_media_date_folders_filters_update_delete(self):
        with _TempDB() as root:
            store = MediaStore()
            store.ensure_ready()
            ts = 1766520000.0  # 2025-12-23 UTC
            item = store.save_media(_jpeg_bytes(), media_type="image", created_at=ts,
                                    description="red mug on desk", subjects=["mug"])
            self.assertTrue(item["id"])
            rel = item["rel_path"]
            self.assertRegex(rel, r"^\d{4}/\d{2}/\d{2}/images/")
            self.assertTrue((Path(store.root) / rel).is_file())
            self.assertTrue(item["url"].startswith("/api/media/"))
            self.assertEqual((Path(store.root) / rel).parts[-2:][0], "images")

            vid = store.save_media(b"RIFF....WEBMdata", media_type="video", duration=2.5,
                                   created_at=ts, description="walk clip")
            self.assertEqual(vid["media_type"], MediaType.VIDEO.value)
            self.assertEqual((Path(store.root) / vid["rel_path"]).parts[-2], "videos")

            date = item["created_date"]
            self.assertTrue(store.list_media(date=date))
            self.assertEqual(len(store.list_media(media_type="video", date=date)), 1)
            self.assertEqual(len(store.list_media(q="mug")), 1)
            self.assertEqual(len(store.list_media(subject="mug")), 1)
            self.assertEqual(len(store.list_media(from_ts=ts - 10, to_ts=ts + 10)), 2)
            self.assertGreaterEqual(store.count_media(), 2)

            upd = store.update_media(item["id"], description="blue cup", subjects=["cup", "kitchen"])
            self.assertTrue(upd and upd["id"])
            self.assertEqual(upd["description"], "blue cup")
            self.assertEqual(upd["subjects"], ["cup", "kitchen"])

            deleted = store.delete_media(item["id"])
            self.assertTrue(deleted["ok"])
            self.assertIsNone(store.get_media(item["id"]))
            self.assertFalse((Path(store.root) / rel).exists())


class CameraStateMachineTests(unittest.TestCase):
    def test_recording_transitions_and_persistence(self):
        with _TempDB():
            cam = camera_mod.CameraManager()
            self.assertEqual(cam.recording_snapshot()["state"], RecordingState.IDLE.value)
            bad = cam.transition("COMPLETED")
            self.assertFalse(bad["ok"])
            self.assertEqual(cam.recording_snapshot()["state"], "IDLE")

            self.assertTrue(cam.transition("INITIALIZING", source="main")["ok"])
            self.assertTrue(cam.transition("RECORDING", source="main")["ok"])
            snap = cam.recording_snapshot()
            self.assertEqual(snap["state"], "RECORDING")
            self.assertGreaterEqual(snap["elapsed"], 0)
            # Invalid jump is rejected unless forced.
            self.assertFalse(cam.transition("COMPLETED")["ok"])
            self.assertEqual(cam.recording_snapshot()["state"], "RECORDING")
            self.assertTrue(cam.transition("STOPPING")["ok"])
            self.assertTrue(cam.transition("PROCESSING")["ok"])
            self.assertTrue(cam.transition("COMPLETED", media_id="m1", duration=3.2)["ok"])
            self.assertEqual(cam.recording_snapshot()["media_id"], "m1")
            self.assertTrue(cam.transition("IDLE")["ok"])
            self.assertTrue(cam.recording_snapshot()["transitions"])

            cam.select_device("cam-2", "USB Camera")
            cam2 = camera_mod.CameraManager()
            self.assertEqual(cam2.camera_snapshot()["device_id"], "cam-2")
            self.assertEqual(cam2.camera_snapshot()["device_label"], "USB Camera")

            cam.set_status("active", source="main")
            cam.touch("main", frame=True)
            snap = cam.camera_snapshot()
            self.assertEqual(snap["status"], CameraStatus.ACTIVE.value)
            self.assertIn("main", snap["active_views"])
            self.assertGreaterEqual(snap["frames_received"], 1)

            cam.transition("FAILED", error="boom", allow_force=True)
            self.assertEqual(cam.recording_snapshot()["state"], "FAILED")
            self.assertTrue(cam.transition("IDLE")["ok"])


class _FakeDetector:
    def __init__(self):
        self.calls = 0

    def detect(self, image, **kwargs):
        self.calls += 1
        h, w = image.shape[:2]
        return {
            "ok": True,
            "busy": False,
            "detections": [
                {"label": "cup", "category": "cup", "confidence": 0.9, "bbox": [10, 10, 80, 90], "type": "specific", "source": "embedding", "specific_identity": "my cup"},
                {"label": "laptop", "category": "laptop", "confidence": 0.7, "box": [100, 30, 200, 110], "type": "open_vocab"},
            ],
            "meta": {},
        }


class PipelineTests(unittest.TestCase):
    def test_tracker_iou_and_movement(self):
        tr = VisualTracker("obj", iou_threshold=0.2)
        t1 = tr.update([10, 10, 60, 60], 1.0, label="cup", confidence=0.9)
        t2 = tr.update([14, 10, 64, 60], 1.5, label="cup", confidence=0.8)
        self.assertEqual(t1["tracking_id"], t2["tracking_id"])
        self.assertEqual(t2["direction"], "right")
        self.assertGreater(len(t2["trajectory"]), 1)
        self.assertGreater(iou([0, 0, 10, 10], [0, 0, 10, 10]), 0.99)
        self.assertEqual(iou([0, 0, 10, 10], [20, 20, 30, 30]), 0.0)
        t3 = tr.update([300, 300, 350, 350], 1.6, label="cup")
        self.assertNotEqual(t3["tracking_id"], t1["tracking_id"])

    def test_throttled_realtime_context(self):
        with _TempDB():
            cam = camera_mod.CameraManager()
            cam.set_status("active", source="main")
            pipe = RealtimeVisionPipeline()
            pipe.camera = cam
            fake = _FakeDetector()
            img = np.zeros((480, 640, 3), dtype=np.uint8)
            img[20:100, 20:120] = 255

            async def run():
                with patch("app.object_intelligence.get_object_detector", return_value=fake), \
                     patch.object(config, "VISION_PROCESS_FPS", 10.0):
                    c1 = await pipe.process_frame(img, timestamp=1000.0, session_id="s1")
                    c2 = await pipe.process_frame(img, timestamp=1000.1, session_id="s1")  # throttled
                    await asyncio.sleep(0.12)  # allow the wall-clock frame throttle to open
                    c3 = await pipe.process_frame(img, timestamp=1001.1, session_id="s1")
                    # let worker thread tasks finish
                    for t in list(pipe._tasks):
                        await t
                return c1, c2, c3

            c1, c2, c3 = asyncio.run(run())
            self.assertTrue(c1["ok"])
            self.assertTrue(c1["live"])
            self.assertFalse(c2["sampled"])
            self.assertTrue(c3["sampled"])
            self.assertEqual(fake.calls, 2)  # throttled pass skipped object detection
            labels = {o["label"] for o in c3["visible_objects"]}
            self.assertEqual(labels, {"cup", "laptop"})
            cup = next(o for o in c3["visible_objects"] if o["label"] == "cup")
            self.assertTrue(cup["trained_class"])
            self.assertEqual(cup["specific_identity"], "my cup")
            self.assertIn("visible_people", c3)
            self.assertIn("movement", c3)
            self.assertIn("scene_changes", c3)
            self.assertIn("stats", c3)
            self.assertIsNotNone(pipe.latest_frame())
            summary = pipe.summary_text()
            self.assertIn("Live vision:", summary)
            self.assertIn("cup", summary)
            self.assertTrue(pipe.history())

            async def bad_frame():
                await asyncio.sleep(0.12)
                with patch("app.object_intelligence.get_object_detector", side_effect=RuntimeError("detector down")), \
                     patch.object(config, "VISION_PROCESS_FPS", 10.0):
                    return await pipe.process_frame(img, timestamp=1003.0, session_id="s1")
            c4 = asyncio.run(bad_frame())
            self.assertTrue(c4["ok"])  # graceful: context still returned
            self.assertIn("detector down", c4["stats"].get("last_error", ""))

    def test_face_pipeline_marks_unknown_and_requests_investigation(self):
        with _TempDB():
            class FakeIdentity:
                def analyze_with_tracking(self, image, **kwargs):
                    return [{
                        "bbox": [10, 10, 60, 70], "confidence": 0.99, "quality": {"size_ok": True, "sharp": True, "usable_for_evidence": True},
                        "identity_status": "UNKNOWN", "recognized_identity": None, "tracking_key": "person-1",
                        "tracking_id": 1, "match_score": 0.1, "threshold": 0.36,
                        "_crop_jpeg": _jpeg_bytes(), "evidence_usable": True, "first_seen": 5.0, "last_seen": 5.0,
                    }]

            class FakeInvestigation:
                def auto_enabled(self):
                    return True

                def configured_providers(self):
                    return [object()]

                def cached(self, key, evidence_hash):
                    return None

            pipe = RealtimeVisionPipeline()
            pipe.camera = camera_mod.CameraManager()
            pipe.identity = FakeIdentity()
            pipe.investigation = FakeInvestigation()
            pending = []
            img = np.zeros((240, 320, 3), dtype=np.uint8)
            pipe._face_pass(img, 5.0, 320, 240, "sess", pending)
            self.assertEqual(len(pipe._people), 1)
            p = pipe._people[0]
            self.assertEqual(p["identity_status"], IdentityStatus.INVESTIGATION_PENDING.value)
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0][0]["tracking_key"], "person-1")
            self.assertTrue(pending[0][1])

            # Cached investigation result is surfaced with the unconfirmed disclaimer.
            class CachedInvestigation(FakeInvestigation):
                def cached(self, key, evidence_hash):
                    return {"id": "i1", "status": "ONLINE_CANDIDATE", "evidence_hash": evidence_hash,
                            "candidate_name": "Some Person", "confidence": 0.6,
                            "candidates": [{"name": "Some Person"}], "sources": [], "provider": "fake", "error": ""}

            pipe.investigation = CachedInvestigation()
            pending.clear()
            pipe._face_pass(img, 6.0, 320, 240, "sess", pending)
            p = pipe._people[0]
            self.assertEqual(p["identity_status"], IdentityStatus.ONLINE_CANDIDATE.value)
            self.assertIn("online candidate, unconfirmed", pipe.summary_text())
            self.assertIn("Some Person", pipe.summary_text())
            self.assertFalse(pending)


class IdentityTests(unittest.TestCase):
    def _fake_face_module(self, template_vec):
        class _Det:
            def setInputSize(self, size):
                pass

            def detect(self, img):
                row = np.array([10, 10, 60, 60, 30, 30, 45, 45, 30, 45, 45, 45, 0.3, 0.4, 0.95], dtype=np.float32)
                return np.zeros((2, 3)), np.stack([row])

        class _Rec:
            def alignCrop(self, img, row):
                return img

            def feature(self, aligned):
                return np.asarray([[1.0] + [0.0] * (len(template_vec) - 1)], dtype=np.float32)

        class _Face:
            def _engines(self):
                return _Det(), _Rec()

            def _templates(self):
                return [{"name": "Alice", "embedding": np.asarray(template_vec, dtype=np.float32)}]

        return _Face()

    def test_local_known_vs_unknown_offline(self):
        with _TempDB():
            img = np.full((120, 160, 3), 244, dtype=np.uint8)
            img[10:70, 10:70] = 0
            # Known: template matches exactly, local only (no investigation/provider configured).
            fake = self._fake_face_module([1.0] + [0.0] * 127)
            identity_mod.invalidate_template_cache()
            with patch("app.face._engines", fake._engines), patch("app.face._templates", fake._templates):
                resolver = identity_mod.IdentityResolver()
                faces = resolver.analyze_with_tracking(img, ts=10.0, session_id="s", tracker=None, include_crops=True)
            self.assertEqual(len(faces), 1)
            self.assertEqual(faces[0]["identity_status"], IdentityStatus.LOCAL_KNOWN.value)
            self.assertEqual(faces[0]["recognized_identity"], "Alice")
            self.assertTrue(faces[0]["recognized_locally"])

            # Unknown: orthogonal embedding (sim 0).
            fake = self._fake_face_module([0.0, 1.0] + [0.0] * 126)
            identity_mod.invalidate_template_cache()
            with patch("app.face._engines", fake._engines), patch("app.face._templates", fake._templates):
                faces = identity_mod.IdentityResolver().analyze_with_tracking(img, ts=11.0, session_id="s", tracker=None, include_crops=True)
            self.assertEqual(faces[0]["identity_status"], IdentityStatus.UNKNOWN.value)
            self.assertIsNone(faces[0]["recognized_identity"])
            self.assertFalse(faces[0]["recognized_locally"])

    def test_face_enrollment_requires_authorization(self):
        with _TempDB():
            resolver = identity_mod.IdentityResolver()
            res = resolver.enroll_authorized("Bob", [_jpeg_bytes(), _jpeg_bytes()], authorized=False)
            self.assertFalse(res["ok"])
            self.assertTrue(res.get("authorization_required"))
            res2 = resolver.enroll_authorized("Bob", [_jpeg_bytes()], authorized=True)
            self.assertFalse(res2["ok"])
            self.assertIn("2 clear face", res2["error"])


class _FakeProvider:
    name = "fake_provider"
    requires = "PIXI_FAKE_KEY"

    def __init__(self, candidates=None, sources=None, error=None, calls=None):
        self.candidates = candidates or []
        self.sources = sources or []
        self.error = error
        self.calls = calls if calls is not None else []

    def configured(self):
        return True

    async def search(self, face_jpeg, timeout=15.0):
        self.calls.append(1)
        if self.error:
            raise RuntimeError(self.error)
        return {
            "provider": self.name, "best_guess": (self.candidates[0]["name"] if self.candidates else ""),
            "candidates": self.candidates, "sources": self.sources, "raw_count": len(self.candidates),
        }


class InvestigationTests(unittest.TestCase):
    def test_consent_gate_and_offline_config(self):
        with _TempDB():
            svc = VisualIntelligenceService()
            self.assertFalse(svc.investigation.consent())
            res = asyncio.run(svc.investigation.investigate("k1", _jpeg_bytes(), consent=False))
            self.assertFalse(res["ok"])
            self.assertTrue(res.get("consent_required"))
            status = svc.investigation.privacy_status()
            self.assertTrue(status["local_recognition_offline"])
            self.assertIn("not proof of identity", status["disclaimer"])
            self.assertFalse(status["consent"])

    def test_candidate_corroboration_caching_and_attempts(self):
        with _TempDB():
            store = MediaStore()
            svc = inv_mod.InternetInvestigationService(store)
            svc.set_consent(True)
            calls = []
            prov = _FakeProvider(
                candidates=[{"name": "Jane Doe", "confidence": 0.8, "kind": "web_entity",
                             "sources": [{"url": "https://a.example/x", "title": "A"},
                                         {"url": "https://b.example/y", "title": "B"}]}],
                sources=[{"url": "https://a.example/x", "title": "A"}, {"url": "https://b.example/y", "title": "B"}],
                calls=calls,
            )
            crop = _jpeg_bytes()
            with patch.object(inv_mod, "_PROVIDERS", [prov]):
                r1 = asyncio.run(svc.investigate("track-1", crop, consent=True))
                self.assertEqual(r1["status"], IdentityStatus.ONLINE_CORROBORATED.value)
                self.assertEqual(r1["candidate_name"], "Jane Doe")
                self.assertEqual(r1["confidence"], 0.8)
                self.assertIn("not proof of identity", r1["disclaimer"])
                self.assertEqual(len(calls), 1)
                # Cached result must not re-run the provider.
                r2 = asyncio.run(svc.investigate("track-1", crop, consent=True))
                self.assertTrue(r2["cached"])
                self.assertEqual(len(calls), 1)
            # Different evidence whose top candidate only has a single domain:
            # global result pages must not falsely corroborate it.
            single = _FakeProvider(
                candidates=[{"name": "Jane Doe", "confidence": 0.8, "kind": "web_entity",
                             "sources": [{"url": "https://a.example/x", "title": "A"}]}],
                sources=[{"url": "https://a.example/x", "title": "A"}, {"url": "https://b.example/y", "title": "B"}],
                calls=calls,
            )
            with patch.object(inv_mod, "_PROVIDERS", [single]):
                r3 = asyncio.run(svc.investigate("track-1", _jpeg_bytes(color=(10, 10, 10)), consent=True))
                self.assertEqual(r3["status"], IdentityStatus.ONLINE_CANDIDATE.value)
                self.assertEqual(len(calls), 2)
                self.assertFalse(any(i["tracking_key"] == "track-1" and i["status"] == "ONLINE_CORROBORATED"
                                     for i in store.list_investigations() if i.get("evidence_hash") == r3["evidence_hash"]))

    def test_failed_providers_and_no_provider_are_graceful(self):
        with _TempDB():
            store = MediaStore()
            svc = inv_mod.InternetInvestigationService(store)
            svc.set_consent(True)
            with patch.object(inv_mod, "_PROVIDERS", []):
                none = asyncio.run(svc.investigate("k-none", _jpeg_bytes(), consent=True))
            self.assertEqual(none["status"], IdentityStatus.INVESTIGATION_FAILED.value)
            self.assertIn("No visual-search provider", none["error"])

            bad = _FakeProvider(error="network offline")
            with patch.object(inv_mod, "_PROVIDERS", [bad]):
                failed = asyncio.run(svc.investigate("k-bad", _jpeg_bytes(), consent=True))
            self.assertEqual(failed["status"], IdentityStatus.INVESTIGATION_FAILED.value)
            self.assertIn("providers failed", failed["error"])
            # Attempts are capped for repeated failures with the same evidence.
            with patch.object(inv_mod, "_PROVIDERS", [bad]):
                second = asyncio.run(svc.investigate("k-bad", _jpeg_bytes(), consent=True))
            self.assertEqual(second["status"], IdentityStatus.INVESTIGATION_FAILED.value)

            empty = _FakeProvider(candidates=[], sources=[])
            with patch.object(inv_mod, "_PROVIDERS", [empty]):
                unknown = asyncio.run(svc.investigate("k-empty", _jpeg_bytes(), consent=True))
            self.assertEqual(unknown["status"], IdentityStatus.UNKNOWN.value)


class ArAndToolsTests(unittest.TestCase):
    def test_ar_context_modes_and_action_normalization(self):
        from app import ar, tools

        self.assertEqual(ar._AR_BOX_MODES, ("map", "app", "visual", "media"))

        clean = ar._clean_context({
            "box_mode": "media", "section": "camera",
            "smart_box": {"mode": "media", "media": [
                {"id": "abc123", "media_type": "image", "created_date": "2026-12-24", "url": "/api/media/abc123/file"},
                {"id": "def456", "media_type": "video", "duration": 3.5, "url": "/api/media/def456/file"},
            ], "media_index": 2},
            "preview": {"kind": "recorder", "active": True},
            "recording_state": "RECORDING",
        })
        self.assertEqual(clean["box_mode"], "media")
        self.assertEqual(clean["section"], "camera")
        self.assertEqual(clean["smart_box"]["media_index"], 2)
        self.assertEqual(clean["active_media"]["id"], "def456")
        self.assertTrue(clean["preview"]["active"])
        self.assertEqual(clean["preview"]["kind"], "recorder")
        self.assertEqual(clean["smart_box"]["recording_state"], "RECORDING")

        cap = ar._normalize_intent({"action": "capture", "mode": "current"}, "take a photo")
        self.assertEqual((cap["action"], cap["mode"], cap["place_index"]), ("capture", "current", 0))
        rec = ar._normalize_intent({"action": "record", "record_action": "toggle", "mode": "current"}, "record")
        self.assertEqual((rec["action"], rec["record_action"]), ("record", "toggle"))
        nxt = ar._normalize_intent({"action": "media", "media_action": "next", "mode": "media"}, "next")
        self.assertEqual((nxt["action"], nxt["media_action"], nxt["mode"]), ("media", "next", "media"))
        close = ar._normalize_intent({"action": "media", "media_action": "close"}, "close the photo")
        self.assertEqual((close["action"], close["mode"]), ("media", "current"))
        show = ar._normalize_intent({"action": "media", "media_action": "show", "media_type": "video", "media_query": "today", "mode": "media"}, "show today's recordings")
        self.assertEqual((show["media_type"], show["media_query"], show["mode"]), ("video", "today", "media"))
        bad = ar._normalize_intent({"action": "explode"}, "x")
        self.assertIsNone(bad)
        self.assertEqual(ar._resolve_media_date("photos from 2026-12-23"), "2026-12-23")

        # Manager name is the real persona display name, never provider/model names.
        info = ar._ar_manager_name()
        self.assertIn("name", info)
        self.assertNotIn("opencode", info["name"].lower())
        self.assertNotIn("gpt", info["name"].lower())

        # Tools: semantic visual tools exist and risky ones ask / deny.
        names = {t["function"]["name"] for t in tools.TOOLS}
        for expected in ("vision_status", "vision_context", "vision_capture", "vision_record",
                         "media_library", "media_manage", "vision_teach", "vision_identify", "vision_remember"):
            self.assertIn(expected, names)
        self.assertEqual(tools.classify_action("vision_teach", {"kind": "person", "authorized": False})[0], "deny")
        self.assertEqual(tools.classify_action("vision_teach", {"kind": "person", "authorized": True})[0], "ask")
        self.assertEqual(tools.classify_action("vision_teach", {"kind": "object"})[0], "ask")
        self.assertEqual(tools.classify_action("media_manage", {"action": "delete"})[0], "ask")
        self.assertEqual(tools.classify_action("vision_status", {})[0], "allow")
        self.assertEqual(tools.classify_action("vision_capture", {})[0], "allow")

    def test_ar_manager_endpoint(self):
        from app import ar
        app = FastAPI()
        app.include_router(ar.router)
        client = TestClient(app)
        res = client.get("/api/ar/manager")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["name"])


class VisionApiTests(unittest.TestCase):
    def test_media_and_recording_http_contract(self):
        with _TempDB():
            from app import visual_intelligence
            from app.visual_intelligence import service as service_mod

            old_svc = service_mod._service
            service_mod._service = None
            try:
                app = FastAPI()
                app.include_router(visual_intelligence.router)
                client = TestClient(app)

                res = client.post("/api/media/upload",
                                  files={"file": ("photo.jpg", _jpeg_bytes(), "image/jpeg")},
                                  data={"media_type": "image", "description": "desk", "subjects": "mug,desk"})
                self.assertEqual(res.status_code, 200, res.text)
                item = res.json()["item"]
                self.assertEqual(item["media_type"], "image")
                self.assertEqual(sorted(item["subjects"]), ["desk", "mug"])

                lst = client.get("/api/media", params={"type": "image"})
                self.assertEqual(lst.status_code, 200)
                self.assertGreaterEqual(len(lst.json()["items"]), 1)
                fid = client.get(f"/api/media/{item['id']}/file")
                self.assertEqual(fid.status_code, 200)
                self.assertTrue(fid.content.startswith(b"\xff\xd8"))

                patched = client.patch(f"/api/media/{item['id']}", json={"description": "updated", "subjects": ["a"]})
                self.assertEqual(patched.status_code, 200)
                self.assertEqual(patched.json()["item"]["description"], "updated")

                # Recording transitions: invalid jumps return 409.
                ok1 = client.post("/api/vision/recording/transition", json={"state": "INITIALIZING", "source": "main"})
                self.assertEqual(ok1.status_code, 200, ok1.text)
                bad = client.post("/api/vision/recording/transition", json={"state": "COMPLETED"})
                self.assertEqual(bad.status_code, 409)
                ok2 = client.post("/api/vision/recording/transition", json={"state": "RECORDING", "source": "main"})
                self.assertEqual(ok2.json()["recording"]["state"], "RECORDING")
                cam = client.post("/api/vision/camera/status", json={"status": "active", "source": "main"})
                self.assertEqual(cam.json()["camera"]["status"], "active")

                frame = client.post("/api/vision/frame",
                                    files={"file": ("frame.jpg", _jpeg_bytes(), "image/jpeg")},
                                    data={"source_env": "main", "session_id": "s", "timestamp": "1000"})
                self.assertEqual(frame.status_code, 200, frame.text)
                self.assertTrue(frame.json()["ok"])

                # Visual memory + authorization gate.
                denied = client.post("/api/vision/memory/teach", json={"name": "Bob", "kind": "person"})
                self.assertEqual(denied.status_code, 400)
                okm = client.post("/api/vision/memory/teach", json={"name": "My Mug", "kind": "object", "description": "blue mug"})
                self.assertEqual(okm.status_code, 200, okm.text)
                mem = client.get("/api/vision/memory")
                self.assertTrue(any(m["name"] == "My Mug" for m in mem.json()["items"]))

                # Privacy config toggles consent persistently.
                p1 = client.post("/api/vision/privacy", json={"consent": True})
                self.assertTrue(p1.json()["consent"])
                p0 = client.get("/api/vision/privacy")
                self.assertTrue(p0.json()["consent"])
                p2 = client.post("/api/vision/privacy", json={"consent": False})
                self.assertFalse(p2.json()["consent"])

                inv = client.post("/api/vision/identity/investigate", data={"tracking_key": "t-1"})
                self.assertIn(inv.status_code, (400, 422))  # needs a face image / consent

                deleted = client.delete(f"/api/media/{item['id']}")
                self.assertEqual(deleted.status_code, 200)
                self.assertEqual(client.get(f"/api/media/{item['id']}").status_code, 404)
                self.assertEqual(client.delete("/api/media/missing").status_code, 404)
            finally:
                service_mod._service = old_svc


    def test_on_demand_camera_activation_broadcast_and_wait(self):
        import asyncio
        import time as _time

        with _TempDB():
            from app import events
            from app.visual_intelligence import service as service_mod

            old_svc = service_mod._service
            service_mod._service = None
            old_count, old_broadcast = events.count, events.broadcast
            try:
                svc = service_mod.get_service()
                sent = []

                async def fake_broadcast(payload):
                    sent.append(payload)
                    if payload.get("action") == "activate":
                        with svc.pipeline._lock:
                            svc.pipeline._stats["frames_processed"] += 1
                            svc.pipeline._stats["last_seen_at"] = _time.time()
                            svc.pipeline._context_at = _time.time()
                    return 1

                events.count = lambda: 1
                events.broadcast = fake_broadcast
                live = asyncio.run(svc.ensure_live(source_env="main", timeout=1.0, idle_seconds=12))
                self.assertTrue(live.get("ok"), live)
                self.assertTrue(live.get("activated"), live)
                self.assertTrue(live.get("requested"), live)
                self.assertEqual(sent[0]["type"], "vision.command")
                self.assertEqual(sent[0]["action"], "activate")
                self.assertEqual(sent[0]["idle_seconds"], 12)
                self.assertIn("context", live)

                # Once fresh context is already live, no second activation is sent.
                sent.clear()
                again = asyncio.run(svc.ensure_live(timeout=1.0))
                self.assertTrue(again.get("ok"), again)
                self.assertFalse(again.get("activated"), again)
                self.assertEqual(sent, [])

                # No connected interface -> graceful error, no crash.
                events.count = lambda: 0
                none = asyncio.run(svc.ensure_live(timeout=0.3, force=True))
                self.assertFalse(none.get("ok"))
                self.assertIn("connected", str(none.get("error", "")).lower())
            finally:
                events.count, events.broadcast = old_count, old_broadcast
                service_mod._service = old_svc


class ClientContractTests(unittest.TestCase):
    def test_frontend_assets_expose_shared_services_and_manager_status(self):
        static = Path(__file__).resolve().parents[1] / "static"
        core = (static / "vision-core.js").read_text(encoding="utf-8")
        ui = (static / "vision-main-ui.js").read_text(encoding="utf-8")
        arjs = (static / "ar.js").read_text(encoding="utf-8")
        index = (static / "index.html").read_text(encoding="utf-8")
        for token in ("getStream", "capturePhoto", "startRecording", "stopRecording", "Recorder", "elapsedSeconds", "/api/vision/frame", "/api/media/upload", "vision.command"):
            self.assertIn(token, core, token)
        # manual capture never routes through the chat send pipeline
        self.assertNotIn("sendText(", ui)
        for token in ("vision-capture-btn", "vision-record-btn", "vision-media-btn", "vision-rec-badge", "vision-media-modal", "vision-camera-select", "appendMediaCard"):
            self.assertIn(token, ui, token)
        self.assertIn("is processing your command.", arjs)
        self.assertNotIn("Thinking with PIXI", arjs)
        self.assertNotIn("same OpenCode brain", arjs)
        self.assertIn("/api/ar/manager", arjs)
        self.assertIn("ar-media-view", arjs)
        self.assertIn("ar-capture-preview", index)
        self.assertIn("ar-recorder-preview", index)
        self.assertIn("vision-core.js", index)
        self.assertIn("vision-main-ui.js", index)
        self.assertLess(index.index("vision-core.js"), index.index("app.js"))
        self.assertIn('data-tool="capture"', index)
        self.assertIn('data-tool="recorder"', index)
        self.assertIn('data-tool="media"', index)
        # Autonomous camera activation: the visual system decides to open the
        # shared camera on demand (no manual preview required).
        for token in ("activateOnDemand", 'action === "activate"', "ensureOwnerStream", "ensureHiddenVideo",
                      "assistantIdleTimer", "releaseAssistantStream", "assistant-activated"):
            self.assertIn(token, core, token)
        self.assertIn("activateOnDemand,", core)
        # Recording must survive AR/chat/assistant cleanup via a dedicated owner.
        for token in ('recordingOwner: "recorder"', 'ensureOwnerStream("recorder"', 'releaseRecorderOwner()', 'record_start'):
            self.assertIn(token, core, token)
        self.assertIn('const recSource = String(data.source_env || data.source || state.sourceEnv || "main")', core)
        self.assertIn('if (["INITIALIZING", "RECORDING", "STOPPING", "PROCESSING"].includes(state.recording.state)) return;', core)
        # AR carousel: 5-item window with arrows and loopable selection.
        for token in ('data-carousel-nav="prev"', 'data-carousel-nav="next"', 'title="Back / Exit AR view"'):
            self.assertIn(token, index, token)
        for token in ('renderCarousel', 'moveCarousel', 'selectCarouselTool', 'CAROUSEL_WINDOW = 2', 'aria-current', "carouselTool"):
            self.assertIn(token, arjs, token)
        agent = (Path(__file__).resolve().parents[1] / "app" / "agent.py").read_text(encoding="utf-8")
        for token in ("[[LOOK]]", "_VISION_LOOK_RULE", "_activate_live_camera", "Live camera check"):
            self.assertIn(token, agent, token)
        for token in ("_maybe_fast_camera_tool", "_FAST_CAMERA_ROUTER_SYSTEM", "vision_capture", "vision_record", "fast_camera_action"):
            self.assertIn(token, agent, token)


class FastCameraToolDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_semantic_camera_tool_dispatch_executes_without_keywords(self):
        from unittest.mock import AsyncMock, patch
        from app import agent

        fake_decision = {
            "model": "fake-model",
            "tool_calls": [{"id": "1", "name": "vision_capture", "arguments": '{"description":"front"}'}],
        }
        fake_result = {"ok": True, "requested": True, "delivered": True, "reply": "Capturing a photo now."}
        with patch("app.agent.grok.available", return_value=True),              patch("app.agent.grok.complete_chain", AsyncMock(return_value=fake_decision)) as complete_chain,              patch("app.agent.tools.execute", AsyncMock(return_value=fake_result)) as exec_tool,              patch("app.agent._add", AsyncMock(return_value=None)):
            out = await agent._maybe_fast_camera_tool("please snap a picture right now", {"id": "pixi", "name": "Pixi"})

        self.assertIsInstance(out, dict)
        self.assertEqual(out.get("tools"), ["vision_capture"])
        self.assertTrue(out.get("fast_camera_action"))
        self.assertIn("Capturing", str(out.get("reply") or ""))
        # Semantic router was used (LLM tool call), not keyword matching.
        self.assertTrue(complete_chain.await_count == 1)
        sent_tools = complete_chain.await_args.kwargs.get("tools") or []
        names = {((t.get("function") or {}).get("name")) for t in sent_tools}
        self.assertEqual(names, {"vision_capture", "vision_record", "vision_status"})
        exec_tool.assert_awaited_once()
        called_name = exec_tool.await_args.args[0]
        called_args = exec_tool.await_args.args[1]
        self.assertEqual(called_name, "vision_capture")
        self.assertEqual(called_args.get("description"), "front")

    async def test_non_camera_message_does_not_dispatch(self):
        from unittest.mock import AsyncMock, patch
        from app import agent

        fake_decision = {"model": "fake-model", "tool_calls": [], "content": ""}
        with patch("app.agent.grok.available", return_value=True),              patch("app.agent.grok.complete_chain", AsyncMock(return_value=fake_decision)) as complete_chain,              patch("app.agent.tools.execute", AsyncMock()) as exec_tool:
            out = await agent._maybe_fast_camera_tool("what's in front of me?", {"id": "pixi", "name": "Pixi"})

        self.assertIsNone(out)
        complete_chain.assert_awaited_once()
        exec_tool.assert_not_awaited()



if __name__ == "__main__":
    unittest.main()
