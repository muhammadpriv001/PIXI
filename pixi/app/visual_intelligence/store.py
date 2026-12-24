"""Shared media storage + metadata index for every PIXI environment.

Files are written to ``<MEDIA_ROOT>/YYYY/MM/DD/{images,videos}/`` and indexed in
the application's SQLite database (``pixi.db``) — retrieval never relies on
directory scanning alone.  The media root is created automatically and is
git-ignored.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .. import config, db
from .types import MediaType, VisualMemoryKind

log = logging.getLogger("pixi.vision.store")

_IMAGE_EXTS = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
_VIDEO_EXTS = {".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime", ".mkv": "video/x-matroska"}

_SCHEMA = """
create table if not exists media_items (
    id text primary key,
    filename text not null,
    rel_path text not null,
    media_type text not null,
    created_at integer not null,
    created_date text not null,
    created_time text not null,
    duration real not null default 0,
    size_bytes integer not null default 0,
    mime text not null default '',
    camera_device_id text not null default '',
    camera_label text not null default '',
    source_env text not null default '',
    description text not null default '',
    subjects text not null default '[]',
    metadata text not null default '{}'
);
create index if not exists idx_media_created on media_items(created_at desc);
create index if not exists idx_media_date on media_items(created_date);
create index if not exists idx_media_type on media_items(media_type);

create table if not exists visual_memory (
    id text primary key,
    kind text not null,
    name text not null,
    description text not null default '',
    aliases text not null default '[]',
    authorized integer not null default 0,
    metadata text not null default '{}',
    created_at integer not null,
    updated_at integer not null
);
create unique index if not exists idx_visual_memory_kind_name on visual_memory(kind, name);

create table if not exists identity_investigations (
    id text primary key,
    tracking_key text not null,
    evidence_hash text not null,
    status text not null,
    candidate_name text not null default '',
    confidence real not null default 0,
    provider text not null default '',
    sources text not null default '[]',
    candidates text not null default '[]',
    error text not null default '',
    attempt_count integer not null default 1,
    created_at integer not null,
    updated_at integer not null
);
create index if not exists idx_investigation_tracking on identity_investigations(tracking_key, updated_at desc);
"""


def _json_load(raw: Any, fallback: Any) -> Any:
    if isinstance(raw, (list, dict)):
        return raw
    try:
        val = json.loads(raw) if str(raw or "").strip() else fallback
        return val if isinstance(val, type(fallback)) else fallback
    except Exception:
        return fallback


class MediaStore:
    """Date-partitioned file storage + SQLite metadata index."""

    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root or config.MEDIA_ROOT)

    # ------------------------------------------------------------------ #
    # schema / folders
    # ------------------------------------------------------------------ #
    def ensure_ready(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".gitkeep").touch(exist_ok=True)
        with db.connect() as conn:
            conn.executescript(_SCHEMA)

    def day_dir(self, ts: float, media_type: str) -> Path:
        dt = datetime.fromtimestamp(float(ts))
        sub = "videos" if media_type == MediaType.VIDEO.value else "images"
        path = self.root / dt.strftime("%Y") / dt.strftime("%m") / dt.strftime("%d") / sub
        path.mkdir(parents=True, exist_ok=True)
        return path

    @staticmethod
    def _ext_for(filename: str, mime: str, media_type: str, data: bytes = b"") -> str:
        ext = Path(str(filename or "")).suffix.lower()
        if media_type == MediaType.VIDEO.value:
            if ext in _VIDEO_EXTS:
                return ext
            if data[:4] == b"\x1aE\xdf\xa3":
                return ".webm"
            return ".mp4"
        if ext in _IMAGE_EXTS:
            return ext
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return ".png"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return ".webp"
        return ".jpg"

    @staticmethod
    def mime_for(path: Path) -> str:
        ext = path.suffix.lower()
        return _IMAGE_EXTS.get(ext) or _VIDEO_EXTS.get(ext) or "application/octet-stream"

    # ------------------------------------------------------------------ #
    # write
    # ------------------------------------------------------------------ #
    def save_media(
        self,
        data: bytes,
        *,
        media_type: str = MediaType.IMAGE.value,
        created_at: float | None = None,
        duration: float = 0.0,
        camera_device_id: str = "",
        camera_label: str = "",
        source_env: str = "",
        description: str = "",
        subjects: Iterable[str] | None = None,
        metadata: dict[str, Any] | None = None,
        original_name: str = "",
        mime: str = "",
    ) -> dict[str, Any]:
        if not data:
            raise ValueError("Empty media payload.")
        if media_type not in (MediaType.IMAGE.value, MediaType.VIDEO.value):
            raise ValueError(f"Unsupported media type: {media_type}")
        self.ensure_ready()
        ts = float(created_at if created_at is not None else time.time())
        dt = datetime.fromtimestamp(ts)
        ext = self._ext_for(original_name, mime, media_type, data)
        kind = "recording" if media_type == MediaType.VIDEO.value else "capture"
        day = self.day_dir(ts, media_type)
        stamp = dt.strftime("%H%M%S")
        base = f"{stamp}_{kind}"
        candidate = day / f"{base}{ext}"
        seq = 1
        while candidate.exists():
            candidate = day / f"{base}_{seq}{ext}"
            seq += 1
        candidate.write_bytes(data)
        rel = candidate.relative_to(self.root).as_posix()
        item_id = db.uid()
        clean_subjects = [str(s).strip() for s in (subjects or []) if str(s).strip()]
        row = {
            "id": item_id,
            "filename": candidate.name,
            "rel_path": rel,
            "media_type": media_type,
            "created_at": int(ts),
            "created_date": dt.strftime("%Y-%m-%d"),
            "created_time": dt.strftime("%H:%M:%S"),
            "duration": round(float(duration or 0.0), 3),
            "size_bytes": len(data),
            "mime": mime or self.mime_for(candidate),
            "camera_device_id": str(camera_device_id or ""),
            "camera_label": str(camera_label or ""),
            "source_env": str(source_env or ""),
            "description": str(description or ""),
            "subjects": json.dumps(clean_subjects, ensure_ascii=False),
            "metadata": json.dumps(metadata or {}, ensure_ascii=False),
        }
        with db.connect() as conn:
            conn.execute(
                """insert into media_items(id, filename, rel_path, media_type, created_at,
                       created_date, created_time, duration, size_bytes, mime,
                       camera_device_id, camera_label, source_env, description, subjects, metadata)
                   values (:id, :filename, :rel_path, :media_type, :created_at, :created_date,
                       :created_time, :duration, :size_bytes, :mime, :camera_device_id,
                       :camera_label, :source_env, :description, :subjects, :metadata)""",
                row,
            )
        log.info("media saved id=%s type=%s path=%s bytes=%s", item_id, media_type, rel, len(data))
        return self._decorate(row)

    # ------------------------------------------------------------------ #
    # read
    # ------------------------------------------------------------------ #
    def _decorate(self, row: dict[str, Any]) -> dict[str, Any]:
        item = dict(row)
        item["subjects"] = _json_load(item.get("subjects"), [])
        item["metadata"] = _json_load(item.get("metadata"), {})
        item["url"] = f"/api/media/{item['id']}/file"
        item["file_exists"] = (self.root / str(item.get("rel_path") or "")).is_file()
        return item

    def file_path(self, item_id: str) -> Path | None:
        item = self.get_media(item_id)
        if not item:
            return None
        path = (self.root / item["rel_path"]).resolve()
        try:
            path.relative_to(self.root.resolve())
        except ValueError:
            return None
        return path if path.is_file() else None

    def get_media(self, item_id: str) -> dict[str, Any] | None:
        self.ensure_ready()
        with db.connect() as conn:
            row = conn.execute("select * from media_items where id=?", (str(item_id or ""),)).fetchone()
        return self._decorate(dict(row)) if row else None

    def list_media(
        self,
        *,
        date: str = "",
        from_ts: int | float | None = None,
        to_ts: int | float | None = None,
        media_type: str = "",
        q: str = "",
        subject: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        self.ensure_ready()
        where: list[str] = []
        params: list[Any] = []
        date = str(date or "").strip()
        if date:
            where.append("created_date = ?")
            params.append(date[:10])
        if from_ts is not None:
            where.append("created_at >= ?")
            params.append(int(float(from_ts)))
        if to_ts is not None:
            where.append("created_at <= ?")
            params.append(int(float(to_ts)))
        media_type = str(media_type or "").strip().lower()
        if media_type in (MediaType.IMAGE.value, MediaType.VIDEO.value):
            where.append("media_type = ?")
            params.append(media_type)
        if str(q or "").strip():
            like = f"%{str(q).strip().lower()}%"
            where.append("(lower(filename) like ? or lower(description) like ? or lower(subjects) like ?)")
            params.extend([like, like, like])
        if str(subject or "").strip():
            like = f"%{str(subject).strip().lower()}%"
            where.append("(lower(subjects) like ? or lower(description) like ?)")
            params.extend([like, like])
        sql = "select * from media_items"
        if where:
            sql += " where " + " and ".join(where)
        sql += " order by created_at desc, id desc limit ? offset ?"
        params.extend([max(1, min(int(limit or 100), 500)), max(0, int(offset or 0))])
        with db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._decorate(dict(r)) for r in rows]

    def count_media(self, **filters: Any) -> int:
        self.ensure_ready()
        with db.connect() as conn:
            total = conn.execute("select count(*) as n from media_items").fetchone()["n"]
        return int(total or 0)

    def update_media(self, item_id: str, **fields: Any) -> dict[str, Any] | None:
        self.ensure_ready()
        allowed = {"description", "subjects", "metadata", "camera_label"}
        sets, params = [], []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key in ("subjects", "metadata"):
                value = json.dumps(value, ensure_ascii=False)
            sets.append(f"{key} = ?")
            params.append(value)
        if not sets:
            return self.get_media(item_id)
        params.append(str(item_id))
        with db.connect() as conn:
            conn.execute(f"update media_items set {', '.join(sets)} where id = ?", params)
        return self.get_media(item_id)

    def delete_media(self, item_id: str) -> dict[str, Any]:
        item = self.get_media(item_id)
        if not item:
            return {"ok": False, "error": "Media not found."}
        path = self.file_path(item_id)
        deleted_file = False
        if path is not None:
            try:
                path.unlink()
                deleted_file = True
            except OSError as exc:
                log.warning("media file delete failed %s: %s", path, exc)
        with db.connect() as conn:
            conn.execute("delete from media_items where id=?", (str(item_id),))
        return {"ok": True, "id": item_id, "deleted_file": deleted_file, "deleted": item}

    # ------------------------------------------------------------------ #
    # visual memory (index of taught objects / authorized people)
    # ------------------------------------------------------------------ #
    def upsert_memory(
        self,
        kind: str,
        name: str,
        *,
        description: str = "",
        aliases: Iterable[str] | None = None,
        authorized: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.ensure_ready()
        clean_kind = kind if kind in (VisualMemoryKind.OBJECT.value, VisualMemoryKind.PERSON.value) else VisualMemoryKind.OBJECT.value
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("Memory subject needs a name.")
        now = db.now()
        with db.connect() as conn:
            existing = conn.execute(
                "select * from visual_memory where kind=? and lower(name)=lower(?)", (clean_kind, clean_name)
            ).fetchone()
            if existing:
                merged_meta = {**_json_load(existing["metadata"], {}), **(metadata or {})}
                merged_aliases = sorted({*_json_load(existing["aliases"], []), *[str(a) for a in (aliases or []) if str(a).strip()]})
                conn.execute(
                    """update visual_memory set name=?, description=coalesce(nullif(?, ''), description),
                           aliases=?, authorized=?, metadata=?, updated_at=? where id=?""",
                    (clean_name, str(description or ""), json.dumps(merged_aliases, ensure_ascii=False),
                     1 if (authorized or existing["authorized"]) else 0, json.dumps(merged_meta, ensure_ascii=False),
                     now, existing["id"]),
                )
                mem_id = existing["id"]
            else:
                mem_id = db.uid()
                conn.execute(
                    """insert into visual_memory(id, kind, name, description, aliases, authorized, metadata, created_at, updated_at)
                       values (?,?,?,?,?,?,?,?,?)""",
                    (mem_id, clean_kind, clean_name, str(description or ""),
                     json.dumps([str(a) for a in (aliases or []) if str(a).strip()], ensure_ascii=False),
                     1 if authorized else 0, json.dumps(metadata or {}, ensure_ascii=False), now, now),
                )
        return self.get_memory(mem_id) or {}

    def get_memory(self, mem_id: str) -> dict[str, Any] | None:
        self.ensure_ready()
        with db.connect() as conn:
            row = conn.execute("select * from visual_memory where id=?", (str(mem_id),)).fetchone()
        return self._decorate_memory(dict(row)) if row else None

    @staticmethod
    def _decorate_memory(row: dict[str, Any]) -> dict[str, Any]:
        item = dict(row)
        item["aliases"] = _json_load(item.get("aliases"), [])
        item["metadata"] = _json_load(item.get("metadata"), {})
        item["authorized"] = bool(item.get("authorized"))
        return item

    def list_memory(self, *, kind: str = "", q: str = "", limit: int = 100) -> list[dict[str, Any]]:
        self.ensure_ready()
        where, params = [], []
        if kind in (VisualMemoryKind.OBJECT.value, VisualMemoryKind.PERSON.value):
            where.append("kind = ?")
            params.append(kind)
        if str(q or "").strip():
            like = f"%{str(q).strip().lower()}%"
            where.append("(lower(name) like ? or lower(description) like ? or lower(aliases) like ?)")
            params.extend([like, like, like])
        sql = "select * from visual_memory"
        if where:
            sql += " where " + " and ".join(where)
        sql += " order by updated_at desc limit ?"
        params.append(max(1, min(int(limit or 100), 500)))
        with db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._decorate_memory(dict(r)) for r in rows]

    def delete_memory(self, mem_id: str) -> bool:
        self.ensure_ready()
        with db.connect() as conn:
            cur = conn.execute("delete from visual_memory where id=?", (str(mem_id),))
            return cur.rowcount > 0

    # ------------------------------------------------------------------ #
    # identity investigation records
    # ------------------------------------------------------------------ #
    def save_investigation(self, record: dict[str, Any]) -> dict[str, Any]:
        self.ensure_ready()
        tracking_key = str(record.get("tracking_key") or "")
        now = db.now()
        inv_id = str(record.get("id") or "")
        with db.connect() as conn:
            if not inv_id:
                # One row per tracking key: reuse the existing investigation record.
                prev = conn.execute(
                    "select id from identity_investigations where tracking_key=? order by updated_at desc, rowid desc limit 1",
                    (tracking_key,),
                ).fetchone()
                inv_id = str(prev["id"]) if prev else db.uid()
            existing = conn.execute("select * from identity_investigations where id=?", (inv_id,)).fetchone()
            payload = {
                "id": inv_id,
                "tracking_key": tracking_key,
                "evidence_hash": str(record.get("evidence_hash") or ""),
                "status": str(record.get("status") or ""),
                "candidate_name": str(record.get("candidate_name") or ""),
                "confidence": float(record.get("confidence") or 0.0),
                "provider": str(record.get("provider") or ""),
                "sources": json.dumps(record.get("sources") or [], ensure_ascii=False),
                "candidates": json.dumps(record.get("candidates") or [], ensure_ascii=False),
                "error": str(record.get("error") or ""),
                "attempt_count": int(record.get("attempt_count") or 1),
                "created_at": int(record.get("created_at") or (existing["created_at"] if existing else now)),
                "updated_at": now,
            }
            conn.execute(
                """insert into identity_investigations(id, tracking_key, evidence_hash, status, candidate_name,
                       confidence, provider, sources, candidates, error, attempt_count, created_at, updated_at)
                   values (:id, :tracking_key, :evidence_hash, :status, :candidate_name, :confidence,
                       :provider, :sources, :candidates, :error, :attempt_count, :created_at, :updated_at)
                   on conflict(id) do update set tracking_key=excluded.tracking_key,
                       evidence_hash=excluded.evidence_hash, status=excluded.status,
                       candidate_name=excluded.candidate_name, confidence=excluded.confidence,
                       provider=excluded.provider, sources=excluded.sources, candidates=excluded.candidates,
                       error=excluded.error, attempt_count=excluded.attempt_count, updated_at=excluded.updated_at""",
                payload,
            )
        return self._decorate_investigation(payload)

    @staticmethod
    def _decorate_investigation(row: dict[str, Any]) -> dict[str, Any]:
        item = dict(row)
        item["sources"] = _json_load(item.get("sources"), [])
        item["candidates"] = _json_load(item.get("candidates"), [])
        return item

    def latest_investigation(self, tracking_key: str) -> dict[str, Any] | None:
        self.ensure_ready()
        with db.connect() as conn:
            row = conn.execute(
                "select * from identity_investigations where tracking_key=? order by updated_at desc, rowid desc limit 1",
                (str(tracking_key),),
            ).fetchone()
        return self._decorate_investigation(dict(row)) if row else None

    def list_investigations(self, limit: int = 50) -> list[dict[str, Any]]:
        self.ensure_ready()
        with db.connect() as conn:
            rows = conn.execute(
                "select * from identity_investigations order by updated_at desc limit ?",
                (max(1, min(int(limit or 50), 200)),),
            ).fetchall()
        return [self._decorate_investigation(dict(r)) for r in rows]
