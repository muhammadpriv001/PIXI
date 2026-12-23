"""Taught-object SQLite store for PIXI's AR vision stack.

Schema and column names intentionally match the reference Object-Detection
database (``objects``, ``object_images``, ``object_embeddings``,
``detection_logs``) so an existing ``objects.db`` can be pointed at directly via
``PIXI_OBJECT_DB_PATH``.  Nothing in the DB format is changed here.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterator, List, Optional, Tuple

import numpy as np

from .. import config


@dataclass
class TaughtObject:
    id: str
    name: str
    category: str
    description: str
    status: str = "active"
    created_at: str = ""
    image_count: int = 0
    embedding_count: int = 0


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class DatabaseManager:
    def __init__(self, db_path: Optional[str] = None):
        self.db_path = str(db_path or config.OBJECT_DB_PATH)
        self._lock = threading.RLock()
        self.init_db()

    @contextmanager
    def get_connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        with self._lock, self.get_connection() as conn:
            cur = conn.cursor()
            cur.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """)
            cur.execute("""
            CREATE TABLE IF NOT EXISTS objects (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                name TEXT UNIQUE NOT NULL,
                category TEXT NOT NULL,
                description TEXT,
                status TEXT DEFAULT 'active',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """)
            cur.execute("""
            CREATE TABLE IF NOT EXISTS object_images (
                id TEXT PRIMARY KEY,
                object_id TEXT NOT NULL,
                file_path TEXT NOT NULL,
                image_hash TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY (object_id) REFERENCES objects(id) ON DELETE CASCADE
            );
            """)
            cur.execute("""
            CREATE TABLE IF NOT EXISTS object_embeddings (
                id TEXT PRIMARY KEY,
                object_id TEXT NOT NULL,
                model_name TEXT NOT NULL,
                model_version TEXT NOT NULL,
                embedding TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (object_id) REFERENCES objects(id) ON DELETE CASCADE
            );
            """)
            cur.execute("""
            CREATE TABLE IF NOT EXISTS detection_logs (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                object_name TEXT NOT NULL,
                detection_type TEXT NOT NULL,
                confidence REAL NOT NULL,
                timestamp TEXT NOT NULL
            );
            """)

    def create_object(self, name: str, category: str = "general", description: str = "") -> TaughtObject:
        now = _utcnow()
        obj_id = f"obj_{uuid.uuid4().hex[:10]}"
        with self._lock, self.get_connection() as conn:
            conn.execute(
                "INSERT INTO objects (id, name, category, description, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (obj_id, name.strip(), (category or "general").strip(), (description or "").strip(), now, now),
            )
        return TaughtObject(id=obj_id, name=name.strip(), category=category.strip() or "general",
                            description=description.strip(), created_at=now)

    def get_object_by_name(self, name: str) -> Optional[TaughtObject]:
        with self._lock, self.get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM objects WHERE LOWER(name) = LOWER(?)", (name.strip(),)
            ).fetchone()
        if not row:
            return None
        return TaughtObject(
            id=row["id"], name=row["name"], category=row["category"],
            description=row["description"] or "", status=row["status"], created_at=row["created_at"],
        )

    def get_all_objects(self) -> List[TaughtObject]:
        objects: List[TaughtObject] = []
        with self._lock, self.get_connection() as conn:
            rows = conn.execute("""
                SELECT o.*,
                       (SELECT COUNT(*) FROM object_images WHERE object_id = o.id) AS img_cnt,
                       (SELECT COUNT(*) FROM object_embeddings WHERE object_id = o.id) AS emb_cnt
                FROM objects o
                ORDER BY o.created_at DESC
            """).fetchall()
        for r in rows:
            objects.append(TaughtObject(
                id=r["id"], name=r["name"], category=r["category"],
                description=r["description"] or "", status=r["status"],
                created_at=r["created_at"], image_count=r["img_cnt"], embedding_count=r["emb_cnt"],
            ))
        return objects

    def delete_object(self, object_id: str) -> bool:
        with self._lock, self.get_connection() as conn:
            conn.execute("DELETE FROM object_embeddings WHERE object_id = ?", (object_id,))
            conn.execute("DELETE FROM object_images WHERE object_id = ?", (object_id,))
            cur = conn.execute("DELETE FROM objects WHERE id = ?", (object_id,))
            return cur.rowcount > 0

    def add_embedding(self, object_id: str, embedding: Any, model_name: str = "resnet18",
                      model_version: str = "1.0") -> str:
        emb_id = f"emb_{uuid.uuid4().hex[:10]}"
        now = _utcnow()
        vec = embedding.tolist() if hasattr(embedding, "tolist") else list(embedding)
        with self._lock, self.get_connection() as conn:
            conn.execute(
                "INSERT INTO object_embeddings (id, object_id, model_name, model_version, embedding, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (emb_id, object_id, model_name, model_version, json.dumps(vec), now),
            )
        return emb_id

    def add_image_record(self, object_id: str, file_path: str) -> str:
        img_id = f"img_{uuid.uuid4().hex[:10]}"
        now = _utcnow()
        with self._lock, self.get_connection() as conn:
            conn.execute(
                "INSERT INTO object_images (id, object_id, file_path, created_at) VALUES (?, ?, ?, ?)",
                (img_id, object_id, file_path, now),
            )
        return img_id

    def count_embeddings(self) -> int:
        """Cheap guard so the embedding backbone is never loaded for an empty library."""
        try:
            with self._lock, self.get_connection() as conn:
                row = conn.execute("""
                    SELECT COUNT(*) AS n FROM object_embeddings e
                    JOIN objects o ON e.object_id = o.id
                    WHERE o.status = 'active'
                """).fetchone()
            return int(row["n"] if row else 0)
        except Exception:
            return 0

    def get_all_embeddings(self) -> List[Tuple[str, str, np.ndarray]]:
        results: List[Tuple[str, str, np.ndarray]] = []
        with self._lock, self.get_connection() as conn:
            rows = conn.execute("""
                SELECT e.embedding, o.id, o.name
                FROM object_embeddings e
                JOIN objects o ON e.object_id = o.id
                WHERE o.status = 'active'
            """).fetchall()
        for r in rows:
            try:
                emb_vec = np.asarray(json.loads(r["embedding"]), dtype=np.float32)
            except Exception:
                continue
            results.append((r["id"], r["name"], emb_vec))
        return results

    def find_best_matching_object(self, query_embedding: np.ndarray,
                                  min_threshold: float = 0.65) -> Tuple[Optional[str], float]:
        all_embs = self.get_all_embeddings()
        if not all_embs or query_embedding is None:
            return None, 0.0
        q = np.asarray(query_embedding, dtype=np.float32)
        q_norm = float(np.linalg.norm(q))
        if q_norm <= 0:
            return None, 0.0
        q = q / q_norm
        best_name: Optional[str] = None
        best_similarity = -1.0
        for _obj_id, obj_name, emb_vec in all_embs:
            e_norm = float(np.linalg.norm(emb_vec))
            if e_norm <= 0:
                continue
            sim = float(np.dot(q, emb_vec / e_norm))
            if sim > best_similarity:
                best_similarity = sim
                best_name = obj_name
        if best_similarity >= min_threshold:
            return best_name, best_similarity
        return None, best_similarity

    def log_detection(self, object_name: str, detection_type: str, confidence: float) -> None:
        now = _utcnow()
        log_id = f"log_{uuid.uuid4().hex[:10]}"
        with self._lock, self.get_connection() as conn:
            conn.execute(
                "INSERT INTO detection_logs (id, object_name, detection_type, confidence, timestamp) "
                "VALUES (?, ?, ?, ?, ?)",
                (log_id, object_name, detection_type, confidence, now),
            )

    def export_database_zip(self, export_path: str) -> None:
        with zipfile.ZipFile(export_path, "w") as zipf:
            import os
            if os.path.exists(self.db_path):
                zipf.write(self.db_path, arcname="database.db")
            manifest = {
                "version": "1.0",
                "exported_at": _utcnow(),
                "object_count": len(self.get_all_objects()),
            }
            zipf.writestr("manifest.json", json.dumps(manifest, indent=2))


db = DatabaseManager()
