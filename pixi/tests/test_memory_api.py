"""API tests for memory management endpoints (frontend-facing contract)."""
from __future__ import annotations

import contextlib
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import config, db, embeddings, memory


def _fake_vec(text: str) -> list[float]:
    low = str(text or "").lower()
    if any(w in low for w in ("teal", "colour", "color", "shade", "hue", "prefer")):
        return [1.0, 0.0, 0.0]
    if any(w in low for w in ("groq", "provider", "openrouter", "model")):
        return [0.0, 1.0, 0.0]
    return [0.5, 0.5, 0.5]


@contextlib.contextmanager
def fake_embeddings():
    with patch.object(embeddings, "enabled", return_value=True), \
         patch.object(embeddings, "embedding_name", return_value="fake-test"), \
         patch.object(embeddings, "embed_documents",
                      side_effect=lambda texts: [_fake_vec(t) for t in texts]), \
         patch.object(embeddings, "embed_query", side_effect=_fake_vec):
        yield


class MemoryApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import main as main_mod
        cls.main = main_mod
        cls.client = TestClient(main_mod.app)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._backups = tempfile.TemporaryDirectory()
        self._old_db = db.DB_PATH
        self._old_backups = config.BACKUPS
        db.DB_PATH = os.path.join(self._tmp.name, "api_pixi.db")
        config.BACKUPS = __import__("pathlib").Path(self._backups.name)
        embeddings.reset()
        db.init()

    def tearDown(self):
        embeddings.reset()
        db.DB_PATH = self._old_db
        config.BACKUPS = self._old_backups
        self._backups.cleanup()
        self._tmp.cleanup()

    def _add(self, **payload):
        body = {"text": "My favorite color is teal", "persona_id": "pixi"}
        body.update(payload)
        resp = self.client.post("/api/memory", json=body)
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()["memory"]

    def test_list_and_create_extended_fields(self):
        saved = self._add(kind="promise", category="prospective", importance=0.9,
                          tags=["memory"], summary="summary", confidence=0.8)
        self.assertTrue(saved["ok"] if "ok" in saved else True)
        self.assertEqual(saved["category"], "prospective")
        self.assertEqual(saved["provenance"], "explicit")
        mem_id = saved["id"]
        detail = self.client.get(f"/api/memory/{mem_id}").json()
        self.assertTrue(detail["ok"])
        self.assertEqual(detail["memory"]["tags"], ["memory"])
        self.assertEqual(detail["memory"]["summary"], "summary")

        listing = self.client.get("/api/memory?persona_id=pixi").json()
        self.assertTrue(listing["ok"])
        self.assertTrue(any(m["id"] == mem_id for m in listing["memories"]))
        self.assertIn("embeddings", listing)
        self.assertIn("missing_embeddings", listing["embeddings"])

        filtered = self.client.get(
            "/api/memory?persona_id=pixi&category=prospective&include_archived=false"
        ).json()
        self.assertTrue(any(m["id"] == mem_id for m in filtered["memories"]))

    def test_update_archive_importance_and_404(self):
        saved = self._add(importance=0.5)
        mem_id = saved["id"]
        patched = self.client.patch(f"/api/memory/{mem_id}", json={
            "text": "My favorite color is navy", "importance": 0.85,
            "category": "semantic", "confidence": 0.9,
        })
        self.assertEqual(patched.status_code, 200, patched.text)
        mem = patched.json()["memory"]
        self.assertEqual(mem["text"], "My favorite color is navy")
        self.assertAlmostEqual(mem["importance"], 0.85)
        self.assertAlmostEqual(mem["confidence"], 0.9)

        # PUT alias works too.
        put = self.client.put(f"/api/memory/{mem_id}", json={"summary": "navy"})
        self.assertEqual(put.status_code, 200)
        self.assertEqual(put.json()["memory"]["summary"], "navy")

        # Relative importance adjustment.
        up = self.client.post(f"/api/memory/{mem_id}/importance", json={"delta": 0.4}).json()
        self.assertAlmostEqual(up["importance"], 1.0)
        # Absolute set.
        down = self.client.post(f"/api/memory/{mem_id}/importance", json={"value": 0.3}).json()
        self.assertAlmostEqual(down["importance"], 0.3)
        bad = self.client.post(f"/api/memory/{mem_id}/importance", json={})
        self.assertEqual(bad.status_code, 400)

        archived = self.client.post(f"/api/memory/{mem_id}/archive",
                                    json={"reason": "outdated"})
        self.assertTrue(archived.json()["archived"])
        detail = self.client.get(f"/api/memory/{mem_id}").json()["memory"]
        self.assertEqual(detail["archived"], 1)
        self.assertEqual(detail["archived_reason"], "outdated")

        # Archived memories are excluded unless requested.
        active = self.client.get("/api/memory?persona_id=pixi").json()["memories"]
        self.assertFalse(any(m["id"] == mem_id for m in active))
        all_rows = self.client.get(
            "/api/memory?persona_id=pixi&include_archived=true"
        ).json()["memories"]
        self.assertTrue(any(m["id"] == mem_id for m in all_rows))

        for resp in (
            self.client.get("/api/memory/999999"),
            self.client.patch("/api/memory/999999", json={"text": "nope"}),
            self.client.post("/api/memory/999999/archive", json={}),
            self.client.post("/api/memory/999999/importance", json={"delta": 0.1}),
        ):
            self.assertEqual(resp.status_code, 404)

        deleted = self.client.delete(f"/api/memory/{mem_id}")
        self.assertTrue(deleted.json()["ok"])

    def test_recall_endpoint_exposes_explanations_and_history(self):
        old = self._add(text="The user is using Groq for PIXI.")
        new = self._add(text="The user has switched PIXI's primary provider to OpenRouter.")
        self.assertIn(old["id"], new["superseded"])

        current = self.client.get(
            "/api/memory/recall?query=Groq%20PIXI&persona_id=pixi"
        ).json()
        self.assertTrue(current["ok"])
        ids = [m["id"] for m in current["memories"]]
        self.assertNotIn(old["id"], ids)
        self.assertIn(new["id"], ids)
        self.assertIn("explanation", current["memories"][0])
        self.assertTrue(current["memories"][0]["explanation"]["embedding_used"])

        history = self.client.get(
            "/api/memory/recall?query=Groq%20PIXI&persona_id=pixi&include_superseded=true"
        ).json()
        self.assertTrue(any(m["id"] == old["id"] for m in history["memories"]))

        # touch=true increments usage metadata.
        before = self.client.get(f"/api/memory/{new['id']}").json()["memory"]["use_count"]
        self.client.get("/api/memory/recall?query=OpenRouter&persona_id=pixi&touch=true")
        after = self.client.get(f"/api/memory/{new['id']}").json()["memory"]["use_count"]
        self.assertGreater(after, before)

    def test_similar_endpoint_with_embeddings(self):
        with fake_embeddings():
            self._add(text="My favorite color is teal")
            resp = self.client.get(
                "/api/memory/similar?q=which%20shade%20do%20I%20prefer&persona_id=pixi"
            ).json()
        self.assertTrue(resp["ok"])
        self.assertEqual(resp["count"], 1)
        self.assertGreater(resp["memories"][0]["similarity"], 0.9)

    def test_embeddings_status_and_reindex_endpoint(self):
        with patch.object(config, "MEMORY_EMBEDDINGS_MODE", "local"):
            embeddings.reset()
            self._add(text="My favorite color is teal")
            self._add(text="The user likes dark mode")
            st = self.client.get("/api/memory/embeddings/status").json()
            self.assertTrue(st["ok"])
            self.assertEqual(st["active_memories"], 2)
            # The built-in hashing embedder indexes memories on write even
            # without optional sentence-transformers installed.
            self.assertEqual(st["embedded_memories"], 2)
            self.assertEqual(st["missing_embeddings"], 0)
            self.assertTrue(st["available"])
            self.assertEqual(st["backend"], "local-hash")
            self.assertTrue(st["model"].startswith("local-hash-"))

            # Simulate pre-existing memories without vectors; reindex backfills.
            with db.connect() as conn:
                conn.execute("delete from memory_embeddings")
            st_missing = self.client.get("/api/memory/embeddings/status").json()
            self.assertEqual(st_missing["missing_embeddings"], 2)

            done = self.client.post("/api/memory/embeddings/reindex", json={}).json()
            self.assertTrue(done["ok"], done)
            self.assertTrue(done["available"])
            self.assertEqual(done["embedded"], 2)
            self.assertEqual(done["remaining"], 0)
            st2 = self.client.get("/api/memory/embeddings/status").json()
            self.assertEqual(st2["embedded_memories"], 2)
            self.assertEqual(st2["missing_embeddings"], 0)
            self.assertTrue(st2["available"])
            # Local semantic recall now works through the API without stubs.
            recall = self.client.get(
                "/api/memory/recall?query=favorite%20color%20preference&persona_id=pixi"
            ).json()
            self.assertTrue(recall["memories"])
            self.assertEqual(recall["memories"][0]["text"], "My favorite color is teal")
            self.assertTrue(recall["memories"][0]["explanation"]["embedding_used"])
            self.assertGreater(
                recall["memories"][0]["explanation"]["components"]["semantic"], 0.0
            )
        embeddings.reset()

    def test_intention_endpoints_and_context(self):
        created = self.client.post("/api/memory/intentions", json={
            "text": "Send the report to Ali", "persona_id": "pixi", "due_at": 4102444800,
        }).json()
        self.assertTrue(created["ok"])
        intention = created["intention"]
        self.assertEqual(intention["status"], "open")
        # Exact duplicate open intention is reused.
        dup = self.client.post("/api/memory/intentions", json={
            "text": "Send the report to Ali", "persona_id": "pixi",
        }).json()
        self.assertTrue(dup["intention"]["duplicate"])
        self.assertEqual(dup["intention"]["id"], intention["id"])

        listing = self.client.get("/api/memory/intentions?persona_id=pixi").json()
        self.assertTrue(any(i["id"] == intention["id"] for i in listing["intentions"]))
        ctx = memory.context("pixi", "")
        self.assertIn("Send the report to Ali", ctx)

        resolved = self.client.post(
            f"/api/memory/intentions/{intention['id']}/resolve", json={"status": "done"}
        ).json()
        self.assertEqual(resolved["intention"]["status"], "done")
        self.assertTrue(resolved["intention"]["resolved_at"])
        open_now = self.client.get("/api/memory/intentions?persona_id=pixi").json()
        self.assertFalse(any(i["id"] == intention["id"] for i in open_now["intentions"]))
        self.assertEqual(
            self.client.post("/api/memory/intentions/999999/resolve", json={}).status_code, 404
        )

    def test_fts_only_api_flow_still_works(self):
        with patch.object(config, "MEMORY_EMBEDDINGS_ENABLED", False):
            saved = self._add(text="The project codename is Borealis")
            listing = self.client.get("/api/memory?persona_id=pixi&q=codename%20Borealis").json()
        self.assertTrue(any(m["id"] == saved["id"] for m in listing["memories"]))
        self.assertEqual(listing["memories"][0]["explanation"]["components"]["semantic"], 0.0)
        self.assertGreater(listing["memories"][0]["explanation"]["components"]["lexical"], 0.0)


if __name__ == "__main__":
    unittest.main()
