"""Local embeddings for PIXI's hybrid memory retrieval.

Two local backends are supported, both fully offline and with no cloud API:

* **Sentence Transformers** (optional package) for full semantic embeddings.
* **Built-in hashing embedder** (pure standard library) as a dependency-free
  fallback so hybrid recall still has a semantic vector channel when
  ``sentence-transformers`` is not installed.

The mode is controlled by ``PIXI_EMBEDDINGS``:

* ``auto`` (default): use Sentence Transformers when installed and loadable,
  otherwise fall back to the built-in hashing embedder.
* ``local`` / ``hash`` / ``builtin``: always use the built-in hashing embedder.
* ``required`` / ``on`` / ``sentence``: require Sentence Transformers; if the
  package/model is unavailable every helper fails soft (returns ``None``).
* ``off`` / ``0``: disabled; FTS5-only recall keeps working.

Vectors are stored locally in SQLite (``memory_embeddings`` table) as packed
float32 blobs; no external vector database is needed for a personal memory
store of this size.
"""
from __future__ import annotations

import hashlib
import importlib.util
import math
import re
import struct
import threading
import unicodedata
from typing import Any

from . import config

_lock = threading.Lock()
_model: Any = None
_model_name: str = ""
_load_attempted: bool = False
_last_error: str = ""
_import_checked: bool = False
_import_ok: bool = False

_LOCAL_MODES = {"local", "hash", "hashing", "builtin", "fallback", "lite"}
_ST_MODES = {"required", "on", "1", "true", "yes", "sentence", "st",
             "sentence-transformers", "sentence_transformers", "transformer"}
_OFF_MODES = {"off", "0", "false", "no", "disabled", ""}


def _find_spec() -> bool:
    global _import_checked, _import_ok
    if not _import_checked:
        try:
            _import_ok = importlib.util.find_spec("sentence_transformers") is not None
        except Exception:
            _import_ok = False
        _import_checked = True
    return _import_ok


def _mode() -> str:
    return str(getattr(config, "MEMORY_EMBEDDINGS_MODE", "auto") or "auto").strip().lower()


def configured_model() -> str:
    """Sentence Transformers model id/path from configuration."""
    return str(getattr(config, "MEMORY_EMBEDDING_MODEL", "") or "").strip()


def hash_dim() -> int:
    try:
        return max(32, min(int(getattr(config, "MEMORY_EMBEDDING_HASH_DIM", 256)), 2048))
    except (TypeError, ValueError):
        return 256


def _local_mode() -> bool:
    return _mode() in _LOCAL_MODES


def _requires_st() -> bool:
    return _mode() in _ST_MODES


def active_backend() -> str:
    """Resolve the backend that will serve embeddings right now."""
    if not getattr(config, "MEMORY_EMBEDDINGS_ENABLED", True):
        return ""
    if _mode() in _OFF_MODES:
        return ""
    if _local_mode():
        return "local-hash"
    if _model is not None:
        return "sentence-transformers"
    if _requires_st():
        if _load_attempted and _model is None:
            return ""
        return "sentence-transformers" if _find_spec() else ""
    # auto: prefer Sentence Transformers, fall back to hashing if unavailable
    # or if loading it failed.
    if _load_attempted and _model is None:
        return "local-hash"
    if _find_spec():
        return "sentence-transformers"
    return "local-hash"


def model_name() -> str:
    """Identifier of the active embedding model (used as the vector store key)."""
    backend = active_backend()
    if backend == "sentence-transformers":
        return configured_model() or "sentence-transformers"
    if backend == "local-hash":
        return f"local-hash-{hash_dim()}"
    return ""


def embedding_name() -> str:
    return model_name()


def enabled() -> bool:
    """True when embeddings are configured and a backend can supply them."""
    return bool(active_backend())


def available() -> bool:
    """True when an embedding backend is available right now."""
    return enabled()


def status() -> dict[str, Any]:
    backend = active_backend()
    return {
        "enabled": bool(getattr(config, "MEMORY_EMBEDDINGS_ENABLED", True)),
        "available": bool(backend),
        "mode": _mode(),
        "required": bool(getattr(config, "MEMORY_EMBEDDINGS_REQUIRED", False)),
        "backend": backend,
        "model": model_name(),
        "configured_model": configured_model(),
        "dimension": hash_dim() if backend == "local-hash" else None,
        "local_fallback": backend == "local-hash",
        "loaded": _model is not None,
        "attempted": _load_attempted,
        "package": _find_spec(),
        "error": _last_error,
    }


def _get_model() -> Any:
    global _model, _model_name, _load_attempted, _last_error
    if _model is not None:
        return _model
    if not getattr(config, "MEMORY_EMBEDDINGS_ENABLED", True):
        return None
    with _lock:
        if _model is not None:
            return _model
        if _load_attempted and _model is None:
            return None
        _load_attempted = True
        name = configured_model()
        if not name:
            _last_error = "no embedding model configured"
            return None
        try:
            from sentence_transformers import SentenceTransformer  # type: ignore

            kwargs: dict[str, Any] = {"cache_folder": str(config.MEMORY_EMBEDDING_CACHE_DIR)}
            device = str(getattr(config, "MEMORY_EMBEDDING_DEVICE", "") or "").strip()
            if device:
                kwargs["device"] = device
            if getattr(config, "MEMORY_EMBEDDING_LOCAL_ONLY", False):
                try:
                    model = SentenceTransformer(name, local_files_only=True, **kwargs)
                except TypeError:
                    # Older sentence-transformers: fall back to default load.
                    model = SentenceTransformer(name, **kwargs)
            else:
                model = SentenceTransformer(name, **kwargs)
            _model = model
            _model_name = name
            _last_error = ""
        except Exception as exc:  # missing package, offline download failure, bad path...
            _model = None
            _last_error = str(exc)[:300]
        return _model


def reset() -> None:
    """Forget a failed/successful load (used by tests and settings changes)."""
    global _model, _model_name, _load_attempted, _last_error
    with _lock:
        _model = None
        _model_name = ""
        _load_attempted = False
        _last_error = ""


# --------------------------------------------------------------------------- #
# Built-in dependency-free hashing embedder
# --------------------------------------------------------------------------- #
_WORD_RE = re.compile(r"[^\W_]+(?:'[^\W_]+)?", re.UNICODE)


def _stem(word: str) -> str:
    w = word
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 5 and w.endswith("ing"):
        return w[:-3]
    if len(w) > 4 and w.endswith("ed"):
        return w[:-2]
    if len(w) > 4 and w.endswith("es"):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _hash_features(text: str) -> dict[str, float]:
    norm = unicodedata.normalize("NFKC", str(text or "")).lower()
    words = _WORD_RE.findall(norm)
    feats: dict[str, float] = {}

    def add(key: str, weight: float) -> None:
        feats[key] = feats.get(key, 0.0) + weight

    stems: list[str] = []
    for word in words:
        stem = _stem(word)
        stems.append(stem)
        add("w:" + stem, 1.0)
        if len(stem) >= 4:
            padded = f"<{stem}>"
            for i in range(len(padded) - 2):
                add("c:" + padded[i:i + 3], 0.28)
    for left, right in zip(stems, stems[1:]):
        add("b:" + left + "_" + right, 0.65)
    return feats


def _local_embed_one(text: str) -> list[float]:
    dim = hash_dim()
    vec = [0.0] * dim
    for feat, weight in _hash_features(text).items():
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if (digest[4] & 1) else -1.0
        vec[idx] += sign * weight
    norm = math.sqrt(sum(x * x for x in vec))
    if norm > 0.0:
        vec = [x / norm for x in vec]
    return vec


def _normalize(vecs: Any) -> list[list[float]]:
    out: list[list[float]] = []
    for vec in vecs:
        values = [float(x) for x in vec]
        norm = math.sqrt(sum(x * x for x in values))
        if norm > 0:
            values = [x / norm for x in values]
        out.append(values)
    return out


def _encode(texts: list[str]) -> list[list[float]] | None:
    global _last_error
    clean = [str(t or "") for t in texts]
    if not clean:
        return []
    if not _local_mode():
        if _requires_st() and not _find_spec() and _model is None:
            _last_error = "sentence-transformers is not installed"
            return None
        model = _get_model() if (_find_spec() or _load_attempted) else None
        if model is not None:
            try:
                raw = model.encode(clean, normalize_embeddings=True, show_progress_bar=False)
                return _normalize(raw)
            except Exception as exc:
                _last_error = str(exc)[:300]
                if _requires_st():
                    return None
                # auto mode: fall through to the built-in hashing embedder.
        elif _requires_st():
            if not _last_error:
                _last_error = "embedding model is not available"
            return None
    try:
        return [_local_embed_one(t) for t in clean]
    except Exception as exc:
        _last_error = str(exc)[:300]
        return None


def embed_documents(texts: list[str]) -> list[list[float]] | None:
    """Embed stored memory texts; returns None when embeddings are unavailable."""
    if not enabled():
        return None
    return _encode(texts)


def embed_query(query: str) -> list[float] | None:
    """Embed a search query; returns None when embeddings are unavailable."""
    q = str(query or "").strip()
    if not q or not enabled():
        return None
    vecs = _encode([q])
    if not vecs:
        return None
    return vecs[0]


# --------------------------------------------------------------------------- #
# Vector helpers (pure stdlib; no numpy needed for small local stores)
# --------------------------------------------------------------------------- #
def pack(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *[float(x) for x in vec])


def unpack(blob: bytes | None) -> list[float]:
    if not blob:
        return []
    n = len(blob) // 4
    if n <= 0:
        return []
    return list(struct.unpack(f"<{n}f", blob[: n * 4]))


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / math.sqrt(na * nb)
