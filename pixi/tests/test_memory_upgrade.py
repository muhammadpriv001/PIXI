"""Tests for PIXI's memory upgrade (categories, hybrid retrieval, quality
controls, compact prompt context and versioned database migration)."""
from __future__ import annotations

import contextlib
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import config, db, embeddings, memory


def _fake_vec(text: str) -> list[float]:
    low = str(text or "").lower()
    if any(w in low for w in ("teal", "colour", "color", "shade", "hue", "prefer")):
        return [1.0, 0.0, 0.0]
    if any(w in low for w in ("groq", "provider", "openrouter", "model")):
        return [0.0, 1.0, 0.0]
    if any(w in low for w in ("luna", "cat", "pet", "dog")):
        return [0.0, 0.0, 1.0]
    return [0.5, 0.5, 0.5]


def _fake_enabled() -> bool:
    return True


def _fake_docs(texts: list[str]) -> list[list[float]]:
    return [_fake_vec(t) for t in texts]


def _fake_query(query: str) -> list[float]:
    return _fake_vec(query)


@contextlib.contextmanager
def fake_embeddings():
    with patch.object(embeddings, "enabled", side_effect=_fake_enabled), \
         patch.object(embeddings, "embedding_name", return_value="fake-test"), \
         patch.object(embeddings, "embed_documents", side_effect=_fake_docs), \
         patch.object(embeddings, "embed_query", side_effect=_fake_query):
        yield


class MemoryTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._backups = tempfile.TemporaryDirectory()
        self._old_db = db.DB_PATH
        self._old_backups = config.BACKUPS
        db.DB_PATH = os.path.join(self._tmp.name, "test_pixi.db")
        config.BACKUPS = Path(self._backups.name)
        embeddings.reset()
        db.init()

    def tearDown(self):
        embeddings.reset()
        db.DB_PATH = self._old_db
        config.BACKUPS = self._old_backups
        self._backups.cleanup()
        self._tmp.cleanup()

    def _row(self, mem_id: int) -> dict:
        with db.connect() as conn:
            return dict(conn.execute("select * from memories where id=?", (mem_id,)).fetchone())


class CategoryAndMetadataTests(MemoryTestBase):
    def test_five_categories_from_kind_and_override(self):
        cases = [
            ("event", "episodic"),
            ("promise", "prospective"),
            ("workflow", "procedural"),
            ("task", "working"),
            ("fact", "semantic"),
            ("preference", "semantic"),
        ]
        for kind, expected in cases:
            with self.subTest(kind=kind):
                res = memory.remember("pixi", f"Memory for {kind} category test", kind=kind)
                self.assertEqual(res["category"], expected)
                self.assertEqual(self._row(res["id"])["category"], expected)
        res = memory.remember("pixi", "Always deploy with the release checklist",
                              kind="note", category="procedural")
        self.assertEqual(res["category"], "procedural")

    def test_metadata_columns_and_provenance_mapping(self):
        res = memory.remember("pixi", "My dog is called Luna", kind="fact", source="user")
        self.assertEqual(res["provenance"], "explicit")
        row = self._row(res["id"])
        for col in ("uid", "persona_id", "category", "text", "summary", "importance",
                    "source", "provenance", "confidence", "created_at", "updated_at",
                    "last_used_at", "use_count", "expires_at", "archived", "superseded_by"):
            self.assertIn(col, row)
        self.assertEqual(row["source"], "user")
        self.assertGreaterEqual(row["confidence"], 0.8)

        inferred = memory.remember("pixi", "The user might enjoy jazz music",
                                   source="chat", provenance="inferred", importance=0.95)
        self.assertEqual(inferred["provenance"], "inferred")
        irow = self._row(inferred["id"])
        self.assertLessEqual(irow["importance"], 0.5)
        self.assertLessEqual(irow["confidence"], 0.5)


class RetrievalTests(MemoryTestBase):
    def test_exact_memory_recall_and_usage_tracking(self):
        saved = memory.remember("pixi", "My favorite color is teal", source="user")
        rows = memory.recall("what is my favorite color", "pixi")
        self.assertTrue(any(r["id"] == saved["id"] for r in rows))
        top = next(r for r in rows if r["id"] == saved["id"])
        self.assertIn("explanation", top)
        self.assertIn("components", top["explanation"])
        row = self._row(saved["id"])
        self.assertGreaterEqual(row["use_count"], 1)
        self.assertTrue(row["last_used_at"])

    def test_recall_persists_across_sessions(self):
        saved = memory.remember("pixi", "My favorite editor is Neovim", source="user")
        # A brand-new SQLite connection on the same file sees the same memory.
        memory.remember("pixi", "Session marker", kind="note")
        rows = memory.recall("which editor do I use", "pixi")
        self.assertTrue(any(r["id"] == saved["id"] for r in rows))

    def test_fts_still_works_when_embeddings_unavailable(self):
        with patch.object(embeddings, "enabled", return_value=False):
            saved = memory.remember("pixi", "The project codename is Borealis", source="user")
            rows = memory.recall("what is the project codename", "pixi")
        self.assertTrue(any(r["id"] == saved["id"] for r in rows))
        top = next(r for r in rows if r["id"] == saved["id"])
        self.assertFalse(top["explanation"]["embedding_used"])
        self.assertEqual(top["explanation"]["components"]["semantic"], 0.0)
        self.assertGreater(top["explanation"]["components"]["lexical"], 0.0)

    def test_unrelated_memories_are_not_retrieved(self):
        memory.remember("pixi", "The user's cat is called Luna", source="user")
        self.assertEqual(memory.recall("quantum physics equations", "pixi"), [])

    def test_empty_query_returns_empty(self):
        memory.remember("pixi", "Something remembered", source="user")
        self.assertEqual(memory.recall("", "pixi"), [])

    def test_semantic_recall_with_different_wording(self):
        with fake_embeddings():
            saved = memory.remember("pixi", "My favorite color is teal", source="user")
            rows = memory.recall("which shade do I prefer", "pixi")
        self.assertTrue(rows)
        top = rows[0]
        self.assertEqual(top["id"], saved["id"])
        self.assertTrue(top["explanation"]["embedding_used"])
        self.assertGreater(top["explanation"]["components"]["semantic"], 0.9)

    def test_old_but_important_memory_is_recalled(self):
        saved = memory.remember("pixi", "The anniversary dinner is on 12 June",
                                importance=0.95, source="user")
        old_ts = db.now() - 365 * 5 * 86400
        with db.connect() as conn:
            conn.execute("update memories set created_at=? where id=?", (old_ts, saved["id"]))
        rows = memory.recall("anniversary dinner date", "pixi")
        self.assertTrue(any(r["id"] == saved["id"] for r in rows))
        top = next(r for r in rows if r["id"] == saved["id"])
        self.assertLess(top["explanation"]["components"]["recency"], 0.05)
        self.assertGreater(top["explanation"]["components"]["importance"], 0.9)

    def test_persona_scoping_and_cross_persona_permission(self):
        atlas_mem = memory.remember("atlas", "The server rack password hint is falcon",
                                    source="user")
        self.assertEqual(memory.recall("server rack falcon hint", "pixi"), [])
        rows = memory.recall("server rack falcon hint", "pixi", include_other_personas=True)
        self.assertEqual([r["id"] for r in rows], [atlas_mem["id"]])
        self.assertLess(rows[0]["explanation"]["persona_factor"], 1.0)

        shared = memory.remember("pixi", "Shared home address is 42 Maple Street",
                                 source="user")
        rows_atlas = memory.recall("home address Maple Street", "atlas")
        # Own/shared memories are visible; the pixi-owned one is not shared.
        self.assertFalse(any(r["id"] == shared["id"] for r in rows_atlas))
        rows_pixi = memory.recall("home address Maple Street", "pixi")
        self.assertTrue(any(r["id"] == shared["id"] for r in rows_pixi))

    def test_global_memory_visible_to_every_persona(self):
        # persona_id None stores a shared/global memory.
        saved = memory.remember(None, "The wifi network is called HomeNet", source="user")
        rows = memory.recall("wifi network name", "nova")
        self.assertTrue(any(r["id"] == saved["id"] for r in rows))


class QualityControlTests(MemoryTestBase):
    def test_duplicate_detection(self):
        first = memory.remember("pixi", "My favorite color is teal", source="user")
        second = memory.remember("pixi", "my favorite color is teal.", source="user")
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(second["reason"], "duplicate")
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(memory.stats()["memories"], 1)

    def test_similar_memory_detection_with_embeddings(self):
        with fake_embeddings():
            first = memory.remember("pixi", "The user prefers dark mode", source="user")
            second = memory.remember("pixi", "They prefer dark mode", source="user")
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertIn(second["reason"], ("similar", "similar_updated"))
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(memory.stats()["memories"], 1)

    def test_contradiction_supersedes_and_preserves_history(self):
        old = memory.remember("pixi", "The user is using Groq for PIXI.", source="user")
        new = memory.remember(
            "pixi", "The user has switched PIXI's primary provider to OpenRouter.",
            source="user",
        )
        self.assertFalse(new["duplicate"])
        self.assertIn(old["id"], new["superseded"])
        old_row = self._row(old["id"])
        self.assertEqual(old_row["superseded_by"], new["id"])
        # Historical record is preserved, not deleted or archived.
        self.assertEqual(old_row["archived"], 0)
        self.assertIn("Groq", old_row["text"])

        # Default recall only surfaces current facts.
        current = memory.recall("Groq PIXI", "pixi")
        self.assertFalse(any(r["id"] == old["id"] for r in current))
        # Superseded facts remain inspectable as history.
        history_rows = memory.recall("Groq PIXI", "pixi", include_superseded=True)
        self.assertTrue(any(r["id"] == old["id"] for r in history_rows))
        self.assertTrue(any(r["id"] == new["id"] for r in current))

    def test_value_change_supersedes_previous_fact(self):
        old = memory.remember("pixi", "My favorite color is teal", source="user")
        new = memory.remember("pixi", "My favorite color is navy", source="user")
        self.assertFalse(new["duplicate"])
        self.assertIn(old["id"], new["superseded"])
        self.assertIn(
            "value-change",
            [c["reason"] for c in new["conflicts"]],
        )
        self.assertEqual(self._row(old["id"])["superseded_by"], new["id"])
        current = memory.recall("favorite color", "pixi")
        self.assertTrue(any(r["id"] == new["id"] for r in current))
        self.assertFalse(any(r["id"] == old["id"] for r in current))
        history = memory.recall("favorite color", "pixi", include_superseded=True)
        self.assertTrue(any(r["id"] == old["id"] for r in history))

    def test_negation_change_supersedes(self):
        old = memory.remember("pixi", "I like green tea", source="user")
        new = memory.remember("pixi", "I do not like green tea", source="user")
        self.assertFalse(new["duplicate"])
        self.assertIn(old["id"], new["superseded"])
        self.assertIn("negation-change", [c["reason"] for c in new["conflicts"]])

    def test_compatible_negated_statements_are_not_contradictions(self):
        old = memory.remember("pixi", "I do not like green tea", source="user")
        new = memory.remember("pixi", "I do not like black coffee", source="user")
        self.assertNotIn(old["id"], new["superseded"])
        self.assertEqual(self._row(old["id"])["superseded_by"], None)

    def test_value_extension_is_not_a_contradiction(self):
        old = memory.remember("pixi", "My favorite color is teal", source="user")
        new = memory.remember(
            "pixi", "My favorite color is teal and navy", source="user"
        )
        self.assertNotIn(old["id"], new["superseded"])
        self.assertEqual(self._row(old["id"])["superseded_by"], None)

    def test_inferred_cannot_supersede_explicit_fact(self):
        old = memory.remember("pixi", "The user is using Groq for PIXI.", source="user")
        inferred = memory.remember(
            "pixi", "The user has switched PIXI's primary provider to OpenRouter.",
            source="chat", provenance="inferred",
        )
        self.assertNotIn(old["id"], inferred["superseded"])
        self.assertEqual(self._row(old["id"])["superseded_by"], None)
        old_rows = memory.recall("Groq PIXI", "pixi")
        self.assertTrue(any(r["id"] == old["id"] for r in old_rows))

    def test_memory_update_archive_and_importance_adjustment(self):
        saved = memory.remember("pixi", "Works from home on Monday", source="user")
        updated = memory.update_memory(saved["id"], text="Works from home on Tuesday",
                                       importance=0.8)
        self.assertEqual(updated["text"], "Works from home on Tuesday")
        self.assertAlmostEqual(updated["importance"], 0.8)
        new_imp = memory.adjust_importance(saved["id"], 0.5)
        self.assertAlmostEqual(new_imp, 1.0)
        new_imp = memory.adjust_importance(saved["id"], -2.0)
        self.assertAlmostEqual(new_imp, 0.0)
        self.assertTrue(memory.archive_memory(saved["id"], "no longer relevant"))
        row = self._row(saved["id"])
        self.assertEqual(row["archived"], 1)
        self.assertEqual(row["archived_reason"], "no longer relevant")
        self.assertEqual(memory.recall("home Tuesday", "pixi"), [])

    def test_expired_memory_not_recalled(self):
        saved = memory.remember("pixi", "Temporary passcode is 4411",
                                source="user", expires_at=db.now() - 10)
        self.assertEqual(memory.recall("temporary passcode", "pixi"), [])

    def test_superseded_inferred_label_in_context(self):
        memory.remember("pixi", "The user may like hiking on weekends",
                        provenance="inferred", source="chat", importance=0.9)
        ctx = memory.context("pixi", "weekend hiking")
        self.assertIn("AI-inferred, unconfirmed", ctx)


class ContextTests(MemoryTestBase):
    def test_context_is_compact_and_deduplicated(self):
        memory.remember("pixi", "My favorite color is teal", source="user")
        memory.remember("pixi", "My favorite food is biryani", source="user")
        memory.remember("pixi", "Current project: PIXI memory upgrade", source="user")
        memory.remember("pixi", "I prefer dark mode in all apps", kind="preference",
                        source="user")
        memory.remember("pixi", "Yesterday I met Sara at the cafe", kind="event",
                        source="user")
        with db.connect() as conn:
            conn.execute(
                "insert into intentions(persona_id, text, due_at, status, created_at) "
                "values(?,?,?,?,?)",
                ("pixi", "Send the report to Ali", db.now() + 3600, "open", db.now()),
            )
        with patch.object(config, "MEMORY_CONTEXT_MAX_CHARS", 650):
            ctx = memory.context("pixi", "what is my favorite color", limit=6)
        self.assertTrue(ctx)
        self.assertLessEqual(len(ctx), 650)
        self.assertIn("Relevant memories right now", ctx)
        self.assertIn("Open promises / follow-ups", ctx)
        self.assertIn("Send the report to Ali", ctx)
        self.assertIn("Current projects", ctx)
        self.assertIn("Relevant preferences", ctx)
        self.assertIn("Recent related events", ctx)
        # Teal should appear once even if it qualifies for multiple sections.
        self.assertEqual(ctx.count("My favorite color is teal"), 1)

    def test_context_does_not_dump_whole_database(self):
        for i in range(30):
            memory.remember("pixi", f"Filler memory number {i} about topic{i}", source="user")
        with patch.object(config, "MEMORY_CONTEXT_MAX_CHARS", 500):
            ctx = memory.context("pixi", "filler topic3", limit=5)
        self.assertLessEqual(len(ctx), 500)

    def test_context_empty_database(self):
        self.assertEqual(memory.context("pixi", "anything"), "")


class MigrationTests(unittest.TestCase):
    LEGACY_SQL = """
    create table memories (
      id integer primary key,
      uid text not null unique,
      persona_id text,
      kind text not null default 'fact',
      text text not null,
      summary text not null default '',
      importance real not null default 0.5,
      source text not null default 'chat',
      tags text not null default '[]',
      created_at integer not null,
      last_used_at integer,
      use_count integer not null default 0,
      archived integer not null default 0
    );
    create index memories_persona on memories(persona_id, archived);
    create index memories_importance on memories(importance desc);
    create virtual table memories_fts using fts5(
      text, summary, content='memories', content_rowid='id',
      tokenize='unicode61 remove_diacritics 2'
    );
    create trigger memories_ai after insert on memories begin
      insert into memories_fts(rowid, text, summary) values (new.id, new.text, new.summary);
    end;
    create trigger memories_ad after delete on memories begin
      insert into memories_fts(memories_fts, rowid, text, summary)
      values ('delete', old.id, old.text, old.summary);
    end;
    create trigger memories_au after update of text, summary on memories begin
      insert into memories_fts(memories_fts, rowid, text, summary)
      values ('delete', old.id, old.text, old.summary);
      insert into memories_fts(rowid, text, summary) values (new.id, new.text, new.summary);
    end;
    insert into memories(uid, persona_id, kind, text, summary, importance, source, tags, created_at)
    values('legacy1', 'pixi', 'promise', 'Call the dentist tomorrow', '', 0.8, 'user', '[]', 1700000000);
    insert into memories(uid, persona_id, kind, text, summary, importance, source, tags, created_at)
    values('legacy2', 'pixi', 'fact', 'The legacy project is called Orion', '', 0.7, 'chat', '[]', 1700000000);
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._backups = tempfile.TemporaryDirectory()
        self._old_db = db.DB_PATH
        self._old_backups = config.BACKUPS
        db.DB_PATH = os.path.join(self._tmp.name, "legacy_pixi.db")
        config.BACKUPS = Path(self._backups.name)
        conn = sqlite3.connect(db.DB_PATH)
        try:
            conn.executescript(self.LEGACY_SQL)
            conn.commit()
        finally:
            conn.close()
        embeddings.reset()

    def tearDown(self):
        embeddings.reset()
        db.DB_PATH = self._old_db
        config.BACKUPS = self._old_backups
        self._backups.cleanup()
        self._tmp.cleanup()

    def test_existing_database_migrates_safely(self):
        db.init()
        with db.connect() as conn:
            cols = {r[1] for r in conn.execute("pragma table_info(memories)").fetchall()}
            for col in ("category", "provenance", "confidence", "updated_at",
                        "expires_at", "superseded_by", "archived_reason"):
                self.assertIn(col, cols)
            tables = {r[0] for r in conn.execute(
                "select name from sqlite_master where type='table'").fetchall()}
            self.assertIn("memory_embeddings", tables)
            self.assertIn("schema_migrations", tables)
            self.assertIn("orchestrator_tasks", tables)
            rows = {r["uid"]: dict(r) for r in conn.execute(
                "select * from memories order by id").fetchall()}
        # Existing memories and text are preserved.
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows["legacy1"]["text"], "Call the dentist tomorrow")
        self.assertEqual(rows["legacy1"]["category"], "prospective")
        self.assertEqual(rows["legacy1"]["provenance"], "explicit")
        self.assertEqual(rows["legacy2"]["category"], "semantic")
        self.assertEqual(rows["legacy2"]["provenance"], "extracted")
        # Backup was written before structural changes.
        backups = list(Path(self._backups.name).glob("pixi-pre-v*.db"))
        self.assertEqual(len(backups), 1)
        # Re-running init is idempotent.
        db.init()
        backups_after = list(Path(self._backups.name).glob("pixi-pre-v*.db"))
        self.assertEqual(len(backups_after), 1)
        # FTS still works and stays synchronized with new writes.
        legacy_rows = memory.recall("legacy project Orion", "pixi")
        self.assertTrue(any("Orion" in r["text"] for r in legacy_rows))
        saved = memory.remember("pixi", "New memory after migration about Nebula",
                                kind="fact", source="user")
        hits = memory.recall("Nebula", "pixi")
        self.assertTrue(any(r["id"] == saved["id"] for r in hits))
        self.assertEqual(memory.stats()["memories"], 3)
        # FTS integrity check.
        with db.connect() as conn:
            conn.execute("insert into memories_fts(memories_fts) values('integrity-check')")

    def test_migration_backfill_does_not_delete_memories(self):
        conn = sqlite3.connect(db.DB_PATH)
        try:
            before = conn.execute("select count(*) from memories").fetchone()[0]
        finally:
            conn.close()
        db.init()
        conn = sqlite3.connect(db.DB_PATH)
        try:
            after = conn.execute("select count(*) from memories").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(before, after)


class EmbeddingsFallbackTests(unittest.TestCase):
    def tearDown(self):
        embeddings.reset()

    def test_embedding_helpers_fail_soft_when_disabled(self):
        with patch.object(config, "MEMORY_EMBEDDINGS_ENABLED", False):
            self.assertFalse(embeddings.enabled())
            self.assertIsNone(embeddings.embed_query("hello"))
            self.assertIsNone(embeddings.embed_documents(["hello"]))
        status = embeddings.status()
        self.assertIn("model", status)

    def test_builtin_hashing_embedder_works_without_package(self):
        embeddings.reset()
        with patch.object(config, "MEMORY_EMBEDDINGS_MODE", "local"), \
             patch.object(embeddings, "_find_spec", return_value=False):
            st = embeddings.status()
            self.assertTrue(st["available"])
            self.assertEqual(st["backend"], "local-hash")
            self.assertEqual(st["model"], f"local-hash-{embeddings.hash_dim()}")
            self.assertTrue(st["local_fallback"])
            vec = embeddings.embed_query("My favorite color is teal")
            self.assertIsNotNone(vec)
            self.assertEqual(len(vec), embeddings.hash_dim())
            self.assertAlmostEqual(sum(x * x for x in vec), 1.0, places=5)
            docs = embeddings.embed_documents(["My favorite color is teal"])
            self.assertEqual(len(docs), 1)

    def test_local_hash_similarity_ranks_related_above_unrelated(self):
        embeddings.reset()
        with patch.object(config, "MEMORY_EMBEDDINGS_MODE", "local"):
            doc = embeddings.embed_documents(["My favorite color is teal"])[0]
            related = embeddings.embed_query("favorite color preference")
            unrelated = embeddings.embed_query("quantum physics equations")
        self.assertIsNotNone(related)
        self.assertIsNotNone(unrelated)
        self.assertGreater(embeddings.cosine(doc, related), 0.3)
        self.assertLess(embeddings.cosine(doc, unrelated), 0.2)

    def test_auto_mode_prefers_sentence_transformers_and_falls_back(self):
        embeddings.reset()
        with patch.object(config, "MEMORY_EMBEDDINGS_MODE", "auto"), \
             patch.object(embeddings, "_find_spec", return_value=True), \
             patch.object(embeddings, "_get_model", return_value=None) as get_model:
            # Simulate a failed Sentence Transformers load.
            embeddings._load_attempted = True
            st = embeddings.status()
            self.assertEqual(st["backend"], "local-hash")
            vec = embeddings.embed_query("hello world")
        self.assertIsNotNone(vec)
        get_model.assert_called_once()
        embeddings.reset()
        with patch.object(config, "MEMORY_EMBEDDINGS_MODE", "required"), \
             patch.object(embeddings, "_find_spec", return_value=False):
            self.assertFalse(embeddings.enabled())
            self.assertIsNone(embeddings.embed_query("hello world"))
            self.assertEqual(embeddings.status()["backend"], "")

    def test_vector_round_trip_and_cosine(self):
        blob = embeddings.pack([0.5, -0.25, 0.75])
        vec = embeddings.unpack(blob)
        self.assertEqual(len(vec), 3)
        self.assertAlmostEqual(vec[0], 0.5, places=5)
        self.assertAlmostEqual(embeddings.cosine([1.0, 0.0], [1.0, 0.0]), 1.0)
        self.assertAlmostEqual(embeddings.cosine([1.0, 0.0], [0.0, 1.0]), 0.0)


if __name__ == "__main__":
    unittest.main()
