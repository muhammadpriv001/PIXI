"""Local long-term memory: durable facts + FTS search + digest/chunking.

Design borrowed from the best desktop companions: verbatim turns are cheap,
episodic summaries are medium-lived, and durable memories are what actually
survive.  Chunking collapses old raw turns into facts so the database stays
small without losing what matters.

Memory upgrade (v1): five categories (working, episodic, semantic, procedural,
prospective), provenance/confidence metadata, optional local embeddings for
hybrid retrieval, similarity/contradiction checks and a compact context
package.  FTS5 remains fully functional when embeddings are disabled.
"""
from __future__ import annotations

import json
import math
import re
import time
from typing import Any

from . import config, db, embeddings

STOP = set("""
a an the and or but if then of to in on at by for from with as is are was were be been being
i me my we us our you your he him his she her they them their it its this that these those
what which who whom when where why how can could would should do does did doing done have has had
not no yes ok okay please just very also too only about into over under again still
hai hain hun ho hoga hogi honge hota hoti hote hona hua hui hue tha thi the thay thy
ka ki ke ko se ne par pe mein tak ya aur lekin magar agar to bhi hi na nahi
kya kyun kyunki kaise kaisa kaisi kab kahan kaun kis kisi koi kuch kitna kitni kitne
jo jab jaise jis ye wo is us in un yahan wahan aisa aise aisi itna itni itne
mujhe mujh mujhko tujhe tum tu hum mera meri mere tera teri tere hamara hamari hamare
maine tumne usne isne humne unhone inhone kisne jisne ga gi ge
apna apni apne usko isko unko inko usay isay unhe unhen inhe inhen
kar karna karne karni karo karta karti karte karke karen karun karunga karungi
raha rahi rahe gaya gayi gaye liya liye sakta sakti sakte chahiye wala wale
phir bohat zyada sirf bas ab acha yaar ji han
the and is a
""".split())

# Five memory categories.  `kind` is kept for backward compatibility and maps
# onto one of these when no explicit category is supplied.
CATEGORIES = ("working", "episodic", "semantic", "procedural", "prospective")
KIND_TO_CATEGORY = {
    "fact": "semantic",
    "preference": "semantic",
    "person": "semantic",
    "place": "semantic",
    "identity": "semantic",
    "project": "semantic",
    "note": "semantic",
    "event": "episodic",
    "interaction": "episodic",
    "outcome": "episodic",
    "promise": "prospective",
    "reminder": "prospective",
    "intention": "prospective",
    "followup": "prospective",
    "workflow": "procedural",
    "procedure": "procedural",
    "instruction": "procedural",
    "skill": "procedural",
    "method": "procedural",
    "task": "working",
    "working": "working",
    "context": "working",
}

# Provenance: who established the information.  Inferred AI output is never
# treated as an established user fact.
PROVENANCES = ("explicit", "extracted", "inferred", "imported")
SOURCE_TO_PROVENANCE = {
    "user": "explicit",
    "explicit": "explicit",
    "assistant": "explicit",
    "digest": "extracted",
    "chat": "extracted",
    "extracted": "extracted",
    "ai": "inferred",
    "inferred": "inferred",
    "import": "imported",
    "imported": "imported",
    "calendar": "imported",
    "reflection": "extracted",
}
PROVENANCE_DEFAULT_CONFIDENCE = {
    "explicit": 0.85,
    "extracted": 0.65,
    "inferred": 0.35,
    "imported": 0.70,
}


def _norm(text: str) -> str:
    t = str(text or "").lower()
    t = t.replace("’", "'")
    t = re.sub(r"[^\w\s'\u0600-\u06FF\u0900-\u097F]", " ", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def _tokens(text: str) -> list[str]:
    return [w for w in _norm(text).split() if len(w) > 2 and w not in STOP]


def _token_set(text: str) -> set[str]:
    return set(_tokens(text))


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = lo
    return max(lo, min(hi, v))


def _category_for(kind: str, category: str | None = None) -> str:
    if category:
        c = str(category).strip().lower()
        if c in CATEGORIES:
            return c
    k = str(kind or "fact").strip().lower()
    return KIND_TO_CATEGORY.get(k, "semantic")


def _provenance_for(source: str, provenance: str | None = None) -> str:
    if provenance:
        p = str(provenance).strip().lower()
        if p in PROVENANCES:
            return p
    s = str(source or "chat").strip().lower()
    return SOURCE_TO_PROVENANCE.get(s, "extracted")


# State-change words that often signal an update to an earlier fact.
_CHANGE_CUE = re.compile(
    r"\b(?:switched|switch(?:ing)?\s+to|changed|change(?:d)?\s+to|no\s+longer|"
    r"not\s+anymore|instead\s+of|now\s+us(?:e|es|ing)|replaced|upgraded|"
    r"downgraded|moved\s+to|migrated|converted|ab\s+|abhi|badal|badla|"
    r"badli|chhod|chhoda|chhod\s+diya|naya|nayi)\b",
    re.I,
)
_NEGATIONS = {"not", "no", "never", "without", "none", "nothing", "nahi", "nahin",
              "na", "mat", "dont", "don't", "doesnt", "doesn't", "didnt", "didn't",
              "cant", "can't", "wont", "won't", "isnt", "isn't", "arent", "aren't",
              "cannot", "neither", "nor"}
_ENTITY_STOP = {"the", "a", "an", "i", "my", "our", "his", "her", "their", "this",
                "that", "these", "those", "it", "we", "you", "he", "she", "they"}
# Predicate normalization used to compare "same frame, different value" facts.
_PRED_SYNONYMS = {
    "like": "prefer", "likes": "prefer", "liked": "prefer", "love": "prefer",
    "loves": "prefer", "loved": "prefer", "prefer": "prefer", "prefers": "prefer",
    "preferred": "prefer", "favorite": "prefer", "favourite": "prefer",
    "use": "use", "uses": "use", "using": "use", "used": "use",
    "is": "be", "are": "be", "was": "be", "were": "be", "am": "be",
    "be": "be", "being": "be", "been": "be",
    "has": "have", "have": "have", "had": "have",
    "live": "live", "lives": "live", "lived": "live", "living": "live",
    "work": "work", "works": "work", "worked": "work", "working": "work",
    "name": "call", "named": "call", "called": "call", "calls": "call",
    "cost": "cost", "costs": "cost", "costing": "cost",
    "speak": "speak", "speaks": "speak", "speaking": "speak",
    "play": "play", "plays": "play", "playing": "play",
    "drive": "drive", "drives": "drive", "driving": "drive",
    "want": "want", "wants": "want", "wanted": "want",
    "need": "need", "needs": "need", "needed": "need",
    "mean": "mean", "means": "mean", "meant": "mean",
}


def _entities(text: str) -> set[str]:
    found = re.findall(r"\b[A-Z][A-Za-z0-9_.+-]{1,}\b", str(text or ""))
    return {w for w in found if w.lower() not in _ENTITY_STOP}


def _comparison_tokens(text: str) -> list[str]:
    """Normalized token sequence for predicate/value comparison."""
    out: list[str] = []
    for word in _norm(text).split():
        if word in _PRED_SYNONYMS:
            out.append(_PRED_SYNONYMS[word])
            continue
        w = word
        if len(w) > 4 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 5 and w.endswith("ing"):
            w = w[:-3]
        elif len(w) > 4 and w.endswith("ed"):
            w = w[:-2]
        elif len(w) > 4 and w.endswith("es"):
            w = w[:-2]
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


def _same_frame_value_swap(old_text: str, new_text: str) -> bool:
    """True when two facts share a subject/predicate frame but differ in value.

    Examples: "favorite color is teal" vs "... navy", "prefers dark mode" vs
    "... light mode", "uses Groq for PIXI" vs "... OpenRouter for PIXI".
    Extensions ("teal" -> "teal and blue") and pure rewordings are ignored.
    """
    a = _comparison_tokens(old_text)
    b = _comparison_tokens(new_text)
    if not a or not b or a == b:
        return False
    p = 0
    while p < len(a) and p < len(b) and a[p] == b[p]:
        p += 1
    s = 0
    while s < (len(a) - p) and s < (len(b) - p) and a[-1 - s] == b[-1 - s]:
        s += 1
    if p + s < 2:
        return False
    end_a = len(a) - s if s else len(a)
    end_b = len(b) - s if s else len(b)
    raw_mid_a = a[p:end_a]
    raw_mid_b = b[p:end_b]
    # If the divergent middle contains a relation/copula word, the predicate
    # frame itself differs ("favorite color is X" vs "favorite food is Y"), so
    # this is not a simple value substitution.
    if any(tok in _PRED_SYNONYMS for tok in raw_mid_a + raw_mid_b):
        return False
    mid_a = [w for w in raw_mid_a if w not in STOP and len(w) > 2]
    mid_b = [w for w in raw_mid_b if w not in STOP and len(w) > 2]
    if not mid_a or not mid_b:
        return False
    if set(mid_a) & set(mid_b):
        return False
    # Allow small value substitutions ("teal" -> "dark blue") but avoid
    # flagging long additive expansions as contradictions.
    if abs(len(mid_a) - len(mid_b)) > 2:
        return False
    context = a[:p] + (a[len(a) - s:] if s else [])
    context_content = {w for w in context if w not in STOP and len(w) > 2}
    return bool(context_content)


def _detect_contradiction(old_text: str, new_text: str) -> tuple[bool, str]:
    """Heuristic check that new_text updates/contradicts old_text."""
    old_tokens = _token_set(old_text)
    new_tokens = _token_set(new_text)
    shared = old_tokens & new_tokens
    shared_entities = _entities(old_text) & _entities(new_text)
    jac = _jaccard(old_tokens, new_tokens)

    if _CHANGE_CUE.search(new_text or ""):
        if shared_entities or len(shared) >= 2 or jac >= 0.25:
            return True, "state-change"
    old_raw = set(_norm(old_text).split())
    new_raw = set(_norm(new_text).split())
    old_neg = bool(old_raw & _NEGATIONS)
    new_neg = bool(new_raw & _NEGATIONS)
    if old_neg != new_neg and (len(shared) >= 2 or shared_entities):
        return True, "negation-change"
    # Same subject/predicate frame with a different value is an update.
    # Two negated statements ("don't like tea" / "don't like coffee") are
    # compatible unless the negation polarity itself changed above.
    if not (old_neg and new_neg) and _same_frame_value_swap(old_text, new_text):
        return True, "value-change"
    return False, ""


# --------------------------------------------------------------------------- #
# Embedding helpers
# --------------------------------------------------------------------------- #
def _embed_texts(texts: list[str]) -> list[list[float]] | None:
    if not texts:
        return None
    try:
        if not embeddings.enabled():
            return None
        vecs = embeddings.embed_documents(texts)
    except Exception:
        return None
    if not isinstance(vecs, list) or len(vecs) != len(texts):
        return None
    return vecs


def _embed_query_text(query: str) -> list[float] | None:
    try:
        if not embeddings.enabled():
            return None
        return embeddings.embed_query(query)
    except Exception:
        return None


def _store_embedding(conn: Any, memory_id: int, vec: list[float]) -> None:
    if not vec:
        return
    try:
        conn.execute(
            """insert or replace into memory_embeddings(memory_id, model, dim, vector, created_at)
               values(?,?,?,?,?)""",
            (memory_id, embeddings.embedding_name() or "local", len(vec),
             embeddings.pack(vec), db.now()),
        )
    except Exception:
        pass


def _store_embeddings(conn: Any, pairs: list[tuple[int, list[float]]]) -> None:
    for memory_id, vec in pairs:
        _store_embedding(conn, memory_id, vec)


def _clear_embedding(conn: Any, memory_id: int) -> None:
    try:
        conn.execute("delete from memory_embeddings where memory_id = ?", (memory_id,))
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Sessions / turns
# --------------------------------------------------------------------------- #
def ensure_session(persona_id: str) -> str:
    with db.connect() as conn:
        row = conn.execute(
            "select id from sessions where persona_id is ? and ended_at is null order by started_at desc limit 1",
            (persona_id,),
        ).fetchone()
        if row:
            return row["id"]
        sid = db.uid()
        conn.execute(
            "insert into sessions(id,persona_id,title,started_at) values(?,?,?,?)",
            (sid, persona_id, "Session", db.now()),
        )
        return sid


def add_turn(session_id: str, persona_id: str, role: str, text: str,
             lang: str = "auto") -> int:
    with db.connect() as conn:
        cur = conn.execute(
            "insert into turns(session_id,persona_id,role,text,lang,created_at) values(?,?,?,?,?,?)",
            (session_id, persona_id, role, text, lang, db.now()),
        )
        return int(cur.lastrowid)


def history(persona_id: str, limit: int = 12) -> list[dict[str, Any]]:
    with db.connect() as conn:
        rows = conn.execute(
            """select role, text, created_at from turns
               where persona_id is ? order by id desc limit ?""",
            (persona_id, limit),
        ).fetchall()
    return [dict(r) for r in reversed(rows)]


# --------------------------------------------------------------------------- #
# Writing memories + quality controls
# --------------------------------------------------------------------------- #
def _active_memories_for_scope(conn: Any, persona_id: str | None,
                               limit: int = 200) -> list[Any]:
    if persona_id:
        return conn.execute(
            """select * from memories
               where archived = 0 and superseded_by is null
                 and (persona_id is null or persona_id = ?)
               order by id desc limit ?""",
            (persona_id, limit),
        ).fetchall()
    return conn.execute(
        """select * from memories
           where archived = 0 and superseded_by is null
           order by id desc limit ?""",
        (limit,),
    ).fetchall()


def remember(persona_id: str, text: str, kind: str = "fact",
             importance: float = 0.6, source: str = "chat",
             tags: list[str] | None = None, *,
             category: str | None = None, provenance: str | None = None,
             confidence: float | None = None, summary: str = "",
             expires_at: int | None = None,
             detect_conflicts: bool = True) -> dict[str, Any] | None:
    """Store a memory with duplicate/similarity/contradiction checks.

    Returns a dict with ``id`` and ``duplicate``; callers that need details can
    also read ``category``, ``provenance``, ``confidence``, ``superseded``
    (older memories marked as superseded by this one) and ``conflicts``.
    """
    text = str(text or "").strip()
    if len(text) < 3:
        return None
    kind = (str(kind or "fact").strip() or "fact")[:40]
    category = _category_for(kind, category)
    provenance = _provenance_for(source, provenance)
    imp = _clamp(importance)
    if provenance == "inferred":
        # Never let an AI inference become a high-confidence user fact.
        imp = min(imp, 0.5)
    if confidence is None:
        conf = PROVENANCE_DEFAULT_CONFIDENCE.get(provenance, 0.6)
    else:
        conf = _clamp(confidence)
        if provenance == "inferred":
            conf = min(conf, 0.5)
    summary = str(summary or text[:160]).strip()[:400]
    norm_new = _norm(text)
    tokens_new = _token_set(text)
    null_tags: list[str] = []

    with db.connect() as conn:
        candidates = _active_memories_for_scope(conn, persona_id)

        # Exact duplicate (normalized) first.
        for row in candidates:
            if _norm(row["text"]) == norm_new:
                conn.execute(
                    """update memories set importance = max(importance, ?),
                              confidence = max(confidence, ?), updated_at = ?
                       where id = ?""",
                    (imp, conf, db.now(), row["id"]),
                )
                return {
                    "id": int(row["id"]), "duplicate": True, "reason": "duplicate",
                    "category": row["category"], "provenance": row["provenance"],
                    "confidence": float(row["confidence"]), "superseded": [],
                    "conflicts": [],
                }

        # Compute similarities (embeddings when available, token Jaccard fallback).
        sims: dict[int, float] = {}
        new_vec: list[float] | None = None
        if embeddings.enabled():
            texts = [text] + [row["text"] for row in candidates]
            vecs = _embed_texts(texts)
            if vecs:
                new_vec = vecs[0]
                if candidates:
                    for row, old_vec in zip(candidates, vecs[1:]):
                        sims[int(row["id"])] = embeddings.cosine(new_vec, old_vec)
        for row in candidates:
            if int(row["id"]) not in sims:
                sims[int(row["id"])] = _jaccard(tokens_new, _token_set(row["text"]))

        similar_threshold = float(getattr(config, "MEMORY_SIMILAR_THRESHOLD", 0.93))
        jaccard_threshold = float(getattr(config, "MEMORY_SIMILAR_JACCARD", 0.85))
        similar: list[Any] = []
        for row in candidates:
            rid = int(row["id"])
            sim = sims.get(rid, 0.0)
            jac = _jaccard(tokens_new, _token_set(row["text"]))
            if sim >= similar_threshold or jac >= jaccard_threshold:
                similar.append(row)

        conflicts: list[tuple[Any, str]] = []
        if detect_conflicts:
            for row in candidates:
                is_conflict, why = _detect_contradiction(row["text"], text)
                if not is_conflict:
                    continue
                rid = int(row["id"])
                sim = sims.get(rid, 0.0)
                jac = _jaccard(tokens_new, _token_set(row["text"]))
                shared_entities = _entities(row["text"]) & _entities(text)
                if sim >= 0.35 or jac >= 0.15 or shared_entities:
                    conflicts.append((row, why))

        # A similar non-conflicting memory is an update/duplicate, not a new fact.
        conflict_ids = {int(r["id"]) for r, _ in conflicts}
        similar_plain = [r for r in similar if int(r["id"]) not in conflict_ids]
        if similar_plain:
            old = similar_plain[0]
            old_prov = str(old["provenance"] or "extracted")
            # Never let an AI inference overwrite an explicit user fact.
            if provenance == "inferred" and old_prov == "explicit":
                return {
                    "id": int(old["id"]), "duplicate": True, "reason": "similar_ignored",
                    "category": old["category"], "provenance": old_prov,
                    "confidence": float(old["confidence"]), "superseded": [],
                    "conflicts": [], "similarity": sims.get(int(old["id"]), 0.0),
                }
            new_is_richer = (len(text) >= len(str(old["text"])) + 8
                             or conf > float(old["confidence"]) + 0.05
                             or imp > float(old["importance"]) + 0.1)
            if new_is_richer or (provenance == "explicit" and old_prov != "explicit"):
                conn.execute(
                    """update memories set text = ?, summary = ?, importance = max(importance, ?),
                              confidence = max(confidence, ?), provenance = ?, updated_at = ?
                       where id = ?""",
                    (text, summary, imp, conf, provenance, db.now(), old["id"]),
                )
                if new_vec is not None:
                    _store_embedding(conn, int(old["id"]), new_vec)
                return {
                    "id": int(old["id"]), "duplicate": True, "reason": "similar_updated",
                    "updated": True, "category": old["category"], "provenance": provenance,
                    "confidence": conf, "superseded": [], "conflicts": [],
                    "similarity": sims.get(int(old["id"]), 0.0),
                }
            conn.execute(
                "update memories set importance = max(importance, ?), updated_at = ? where id = ?",
                (imp, db.now(), old["id"]),
            )
            return {
                "id": int(old["id"]), "duplicate": True, "reason": "similar",
                "category": old["category"], "provenance": old["provenance"],
                "confidence": float(old["confidence"]), "superseded": [], "conflicts": [],
                "similarity": sims.get(int(old["id"]), 0.0),
            }

        ts = db.now()
        cur = conn.execute(
            """insert into memories(uid, persona_id, kind, category, text, summary,
                   importance, source, provenance, confidence, tags, created_at,
                   updated_at, expires_at, archived)
               values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)""",
            (db.uid(), persona_id, kind, category, text, summary, imp, source,
             provenance, conf, json.dumps(tags or null_tags, ensure_ascii=False),
             ts, ts, expires_at),
        )
        new_id = int(cur.lastrowid)

        if new_vec is not None:
            _store_embedding(conn, new_id, new_vec)

        superseded_ids: list[int] = []
        if conflicts:
            if provenance == "inferred":
                # Inferred suggestion cannot replace established memories.
                conn.execute(
                    "update memories set importance = min(importance, 0.5) where id = ?",
                    (new_id,),
                )
            else:
                for old_row, _why in conflicts:
                    conn.execute(
                        """update memories set superseded_by = ?, updated_at = ?,
                                  archived_reason = 'superseded'
                           where id = ? and archived = 0 and superseded_by is null""",
                        (new_id, ts, old_row["id"]),
                    )
                    superseded_ids.append(int(old_row["id"]))

        return {
            "id": new_id, "duplicate": False, "reason": "created",
            "category": category, "provenance": provenance, "confidence": conf,
            "superseded": superseded_ids,
            "conflicts": [
                {"id": int(r["id"]), "text": str(r["text"]), "reason": why}
                for r, why in conflicts
            ],
        }


def remember_many(persona_id: str, items: list[dict[str, Any]], source: str = "digest") -> int:
    n = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        kind = str(item.get("kind") or "fact")
        try:
            importance = float(item.get("importance", 0.6))
        except (TypeError, ValueError):
            importance = 0.6
        category = item.get("category")
        provenance = item.get("provenance")
        confidence = item.get("confidence")
        try:
            conf_val = float(confidence) if confidence is not None else None
        except (TypeError, ValueError):
            conf_val = None
        summary = str(item.get("summary") or "")
        result = remember(
            persona_id, text, kind, max(0.0, min(1.0, importance)), source,
            category=category, provenance=provenance,
            confidence=conf_val, summary=summary,
        )
        if result:
            n += 1
    return n


# --------------------------------------------------------------------------- #
# Companion growth: automatic learning, reflection and maturity
# --------------------------------------------------------------------------- #
GROWTH_STAGES: list[tuple[int, str, str]] = [
    (0, "new", "New companion"),
    (40, "curious", "Curious listener"),
    (120, "attentive", "Attentive helper"),
    (280, "trusted", "Trusted confidant"),
    (560, "close", "Close companion"),
    (1000, "partner", "Long-term partner"),
    (1800, "mature", "Mature companion"),
    (3000, "kindred", "Kindred spirit"),
]

_GROWTH_GUIDANCE = {
    "new": "Be friendly and attentive. Learn the user's name, preferences and routines without assuming.",
    "curious": "You are starting to know the user. Reference remembered preferences naturally when relevant.",
    "attentive": "You know several durable facts about the user. Anticipate small needs and follow up on open promises.",
    "trusted": "The user relies on you. Be consistent, protective of their time, and proactive with reminders they asked for.",
    "close": "You share real history. Speak with warmth and continuity; connect today's topics to what you remember.",
    "partner": "You are a long-term companion. Notice patterns, habits and goals, and adapt your tone and suggestions to them.",
    "mature": "You have grown with the user over a long shared history. Be a steady, mature presence: wise, concise, dependable.",
    "kindred": "You are a lifelong companion who deeply understands the user. Be natural, loyal and thoughtful; never fabricate memories.",
}


def _ensure_growth(conn: Any, persona_id: str) -> Any:
    conn.execute(
        "insert or ignore into companion_growth(persona_id,xp,interactions,last_turn_id,"
        "last_reflection_at,traits,updated_at) values(?,0,0,0,0,'{}',?)",
        (persona_id, db.now()),
    )
    return conn.execute(
        "select * from companion_growth where persona_id = ?", (persona_id,)
    ).fetchone()


def _growth_level(xp: int) -> tuple[int, int, str, str, int, int]:
    """Return (index, level, key, title, next_xp, progress_pct)."""
    idx = 0
    for i, (threshold, _key, _title) in enumerate(GROWTH_STAGES):
        if xp >= threshold:
            idx = i
    _threshold, key, title = GROWTH_STAGES[idx]
    if idx + 1 < len(GROWTH_STAGES):
        next_xp = GROWTH_STAGES[idx + 1][0]
        base = GROWTH_STAGES[idx][0]
        span = max(1, next_xp - base)
        progress = int(max(0, min(100, round((xp - base) / span * 100))))
    else:
        next_xp = GROWTH_STAGES[idx][0]
        progress = 100
    return idx, idx + 1, key, title, next_xp, progress


def _bump_growth(persona_id: str, xp: int = 0, interactions: int = 0,
                 turn_id: int | None = None, reflection: bool = False) -> None:
    pid = str(persona_id or "").strip() or "pixi"
    with db.connect() as conn:
        _ensure_growth(conn, pid)
        sets = ["xp = xp + ?", "interactions = interactions + ?", "updated_at = ?"]
        args: list[Any] = [max(0, int(xp)), max(0, int(interactions)), db.now()]
        if turn_id is not None:
            sets.append("last_turn_id = max(last_turn_id, ?)")
            args.append(int(turn_id))
        if reflection:
            sets.append("last_reflection_at = ?")
            args.append(db.now())
        args.append(pid)
        conn.execute(
            f"update companion_growth set {', '.join(sets)} where persona_id = ?",
            tuple(args),
        )


def growth(persona_id: str | None = None) -> dict[str, Any]:
    """Companion maturity/growth snapshot for the UI and prompt context."""
    pid = str(persona_id or "").strip() or "pixi"
    with db.connect() as conn:
        row = _ensure_growth(conn, pid)
        scope = "(persona_id is null or persona_id = ?)"
        active = conn.execute(
            f"select count(*) from memories where archived = 0 and superseded_by is null and {scope}",
            (pid,),
        ).fetchone()[0]
        archived = conn.execute(
            f"select count(*) from memories where archived = 1 and {scope}", (pid,)
        ).fetchone()[0]
        cats = {c: 0 for c in CATEGORIES}
        for r in conn.execute(
            f"select category, count(*) as n from memories where archived = 0 "
            f"and superseded_by is null and {scope} group by category",
            (pid,),
        ).fetchall():
            key = str(r["category"] or "semantic")
            cats[key] = int(r["n"])
        total_mem = int(active)
        traits: dict[str, Any] = {}
        if total_mem:
            def _taglike(pattern: str) -> int:
                return int(conn.execute(
                    f"select count(*) from memories where archived = 0 and superseded_by is null "
                    f"and {scope} and (lower(tags) like ? or lower(text) like ?)",
                    (pid, pattern, pattern),
                ).fetchone()[0])
            traits = {
                "preferences": max(cats.get("semantic", 0) and _taglike("%prefer%") or 0,
                                   _taglike("%like%"), _taglike("%love%"), _taglike("%favorite%"),
                                   _taglike("%favourite%"), _taglike("%pasand%")),
                "projects": _taglike("%project%"),
                "promises": cats.get("prospective", 0),
                "events": cats.get("episodic", 0),
                "calendar_events": _taglike("%calendar%"),
                "lessons": _taglike("%reflection%"),
                "identity": max(_taglike("%my name%"), _taglike("%i live%"), _taglike("%i work%")),
            }
        rel = conn.execute(
            "select closeness, trust_level, interaction_count from relationships where persona_id = ?",
            (pid,),
        ).fetchone()
    xp = int(row["xp"] or 0)
    idx, level, key, title, next_xp, progress = _growth_level(xp)
    stages = [
        {"key": k, "title": t, "threshold": th, "reached": xp >= th}
        for th, k, t in GROWTH_STAGES
    ]
    return {
        "persona_id": pid,
        "xp": xp,
        "level": level,
        "stage": key,
        "stage_title": title,
        "next_xp": next_xp,
        "progress": progress,
        "interactions": int(row["interactions"] or 0),
        "memories": total_mem,
        "archived_memories": int(archived or 0),
        "categories": cats,
        "traits": traits,
        "last_reflection_at": int(row["last_reflection_at"] or 0),
        "relationship": {
            "closeness": float(rel["closeness"]) if rel else 0.5,
            "trust": float(rel["trust_level"]) if rel else 0.5,
            "interaction_count": int(rel["interaction_count"]) if rel else 0,
        },
        "stages": stages,
        "guidance": _GROWTH_GUIDANCE.get(key, ""),
        "summary": (
            f"Level {level} · {title}: {int(row['interactions'] or 0)} interactions, "
            f"{total_mem} memories learned."
        ),
    }


def growth_context(persona_id: str | None = None) -> str:
    """Compact growth guidance injected into the chat prompt."""
    try:
        g = growth(persona_id)
    except Exception:
        return ""
    if not g.get("level"):
        return ""
    parts = [
        f"Companion growth: level {g['level']} ({g['stage_title']}), "
        f"{g['interactions']} interactions, {g['memories']} memories "
        f"({g['categories'].get('semantic', 0)} facts, "
        f"{g['categories'].get('prospective', 0)} promises, "
        f"{g['categories'].get('episodic', 0)} events).",
        str(g.get("guidance") or ""),
        "Use memories naturally as shared history; do not recite them mechanically or invent new ones.",
    ]
    return "\n".join(p for p in parts if p)


# -- Automatic durable-memory extraction from user messages ----------------- #
_PREF_RE = re.compile(
    r"\b(?:i\s+(?:really\s+|usually\s+|always\s+|never\s+)?(?:like|love|prefer|enjoy|adore|hate|dislike)|"
    r"i'?m\s+(?:into|a fan of|not a fan of)|my\s+favou?rite|i\s+always|i\s+never|"
    r"mujhe\s+.{1,60}(?:pasand|achha|acha)|mera\s+favou?rite|meri\s+favou?rite)\b", re.I)
_IDENTITY_RE = re.compile(
    r"\b(?:my\s+name\s+is|call\s+me|i\s+am\s+called|i'?m\s+\d{1,3}\b|i\s+am\s+\d{1,3}\b|"
    r"i\s+live\s+in|i'?m\s+from|i\s+am\s+from|i\s+work\s+(?:at|as|for|with)|"
    r"i\s+study\s+(?:at|in)|my\s+birthday|i'?m\s+a\s+student|i\s+am\s+a\s+student|"
    r"mera\s+naam|main\s+.{0,30}(?:rehta|rehti|rahata|rahati)|mera\s+birthday)\b", re.I)
_PEOPLE_RE = re.compile(
    r"\bmy\s+(?:mom|mother|dad|father|brother|sister|wife|husband|friend|best\s+friend|"
    r"boss|manager|partner|girlfriend|boyfriend|son|daughter|family|teacher|mentor|"
    r"colleague|team|dog|cat)\b", re.I)
_PROJECT_RE = re.compile(
    r"\b(?:i'?m\s+(?:working\s+on|building|creating|designing|learning|studying|planning|writing)|"
    r"i\s+am\s+(?:working\s+on|building|creating|designing|learning|studying|planning|writing)|"
    r"my\s+(?:project|goal|dream|startup|app|business|thesis)|"
    r"i\s+want\s+to\s+(?:build|learn|become|start|create)|"
    r"i'?m\s+trying\s+to|main\s+.{0,30}(?:seekh|bana|bana)\s*raha)\b", re.I)
_PROMISE_RE = re.compile(
    r"\b(?:remind\s+me|don'?t\s+let\s+me\s+forget|i\s+(?:will|shall|need\s+to|have\s+to|must|plan\s+to|'m\s+going\s+to|am\s+going\s+to)|"
    r"i\s+promise|yaad\s+dilana|mujhe\s+yaad)\b", re.I)
_EVENT_RE = re.compile(
    r"\b(?:i\s+(?:have|got|have\s+got)\s+(?:a|an|my)?\s*.{0,40}(?:meeting|exam|test|quiz|interview|"
    r"appointment|class|lecture|presentation|trip|flight|wedding|event|call|demo|deadline|viva)|"
    r"(?:exam|meeting|interview|appointment|deadline|birthday|anniversary)\s+(?:is\s+|was\s+)?"
    r"(?:on|at|tomorrow|today|next|this))\b", re.I)
_NARRATIVE_RE = re.compile(
    r"\b(?:today\s+i|i\s+(?:went|visited|finished|completed|started|bought|booked|watched|read|met|felt|am\s+feeling|'m\s+feeling))\b",
    re.I)
_COMMAND_RE = re.compile(
    r"^(?:please\s+)?(?:open|close|click|type|press|play|pause|resume|stop|show|hide|take|"
    r"write|create|make|build|run|execute|launch|search|find|google|send|call|text|email|"
    r"schedule|set|turn|switch|minimi[sz]e|maximi[sz]e|shutdown|restart|sleep|lock|unlock|"
    r"tell\s+me|explain|describe|translate|summari[sz]e|check|read|list|give\s+me|"
    r"what|why|how|when|where|who|which|can\s+you|could\s+you|would\s+you)\b", re.I)
_REMEMBER_PREFIX_RE = re.compile(
    r"^\s*(?:please\s+)?(?:remember(?:\s+that)?|note\s+that|save(?:\s+this)?(?:\s+to\s+memory)?)\s*[:\-]?\s*",
    re.I)
_GREETING_RE = re.compile(
    r"^(?:hi+|hey+|hello+|yo|salam|assalam[ou]?\s*alaikum|good\s+(?:morning|evening|afternoon|night)|"
    r"thanks?|thank\s+you|ok(?:ay)?|yes|no|hmm+|lol|nice|great|cool|fine)\b[\s!.,]*$",
    re.I)


def _extract_durable_facts(text: str) -> list[dict[str, Any]]:
    """High-precision heuristic extraction of durable facts from a user turn."""
    raw = str(text or "").strip()
    if len(raw) < 8:
        return []
    explicit_prefix = bool(_REMEMBER_PREFIX_RE.match(raw))
    raw = _REMEMBER_PREFIX_RE.sub("", raw).strip()
    if len(raw) < 8:
        return []
    chips = re.split(r"(?<=[.!?])\s+|\n+|;\s*", raw)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, chip in enumerate(chips):
        sentence = re.sub(r"\s+", " ", chip).strip().strip('"\' ')
        if len(sentence) < 8:
            continue
        if sentence.endswith("?"):
            continue
        if _GREETING_RE.match(sentence):
            continue
        low = sentence.lower()
        explicit_remember = explicit_prefix and idx == 0
        stripped_for_cmd = sentence.lstrip()
        if _COMMAND_RE.match(stripped_for_cmd) and not _PROMISE_RE.search(sentence):
            continue
        norm = _norm(sentence)
        if not norm or norm in seen:
            continue
        kind = category = ""
        importance = 0.0
        if _PREF_RE.search(sentence):
            kind, category, importance = "preference", "semantic", 0.72
        elif _IDENTITY_RE.search(sentence):
            kind, category, importance = "fact", "semantic", 0.80
        elif _PEOPLE_RE.search(sentence):
            kind, category, importance = "person", "semantic", 0.72
        elif _PROJECT_RE.search(sentence):
            kind, category, importance = "project", "semantic", 0.74
        elif _PROMISE_RE.search(sentence):
            kind, category, importance = "promise", "prospective", 0.76
        elif _EVENT_RE.search(sentence):
            kind, category, importance = "event", "episodic", 0.68
        elif explicit_remember:
            kind, category, importance = "fact", "semantic", 0.78
        elif _NARRATIVE_RE.search(sentence) and len(sentence) >= 16:
            kind, category, importance = "note", "episodic", 0.45
        else:
            continue
        if len(sentence) > 320:
            sentence = sentence[:319].rstrip() + "…"
        seen.add(norm)
        out.append({
            "text": sentence, "kind": kind, "category": category,
            "importance": importance, "provenance": "extracted", "confidence": 0.65,
        })
        if len(out) >= 4:
            break
    return out


def observe_turn(persona_id: str, role: str, text: str, *,
                 turn_id: int | None = None,
                 count_interaction: bool = True) -> dict[str, Any]:
    """Learn from a live user turn: extract durable facts + advance growth."""
    pid = str(persona_id or "").strip() or "pixi"
    if str(role or "").lower() != "user":
        return {"learned": [], "facts": [], "interactions": 0}
    facts = _extract_durable_facts(text)
    learned: list[int] = []
    xp = 2 if count_interaction else 1
    for fact in facts:
        try:
            res = remember(
                pid, fact["text"], fact.get("kind") or "fact",
                float(fact.get("importance") or 0.6), source="chat",
                tags=["auto"], category=fact.get("category"),
                provenance=fact.get("provenance") or "extracted",
                confidence=fact.get("confidence"),
            )
        except Exception:
            res = None
        if not res:
            continue
        if res.get("duplicate"):
            if res.get("updated"):
                learned.append(int(res["id"]))
                xp += 1
        else:
            learned.append(int(res["id"]))
            xp += 3 + int(round(float(fact.get("importance") or 0.6) * 5))
    try:
        _bump_growth(pid, xp=xp, interactions=1 if count_interaction else 0,
                     turn_id=turn_id)
    except Exception:
        pass
    if count_interaction:
        try:
            db.bump_interaction(pid)
        except Exception:
            pass
    if learned:
        try:
            db.log_event("memory.auto", {"persona_id": pid, "ids": learned, "count": len(learned)})
        except Exception:
            pass
    return {"learned": learned, "facts": facts,
            "interactions": 1 if count_interaction else 0}


def backfill_history(limit_per_persona: int = 200) -> dict[str, Any]:
    """Process existing user turns that predate automatic memory capture."""
    processed = 0
    learned = 0
    with db.connect() as conn:
        pids = [r["id"] for r in conn.execute("select id from personas").fetchall()]
    for pid in pids:
        with db.connect() as conn:
            row = _ensure_growth(conn, pid)
            last = int(row["last_turn_id"] or 0)
            rows = conn.execute(
                "select id, text from turns where role = 'user' and persona_id = ? "
                "and id > ? order by id limit ?",
                (pid, last, max(1, int(limit_per_persona))),
            ).fetchall()
        for r in rows:
            res = observe_turn(pid, "user", str(r["text"] or ""), turn_id=int(r["id"]))
            processed += 1
            learned += len(res.get("learned") or [])
    return {"processed": processed, "learned": learned}


def calendar_meta() -> dict[str, Any]:
    with db.connect() as conn:
        last = conn.execute(
            "select value from settings where key = 'memory_calendar_last_sync'"
        ).fetchone()
        last_result = conn.execute(
            "select value from settings where key = 'memory_calendar_last_result'"
        ).fetchone()
    result: dict[str, Any] = {}
    if last_result:
        try:
            result = json.loads(last_result["value"] or "{}")
        except Exception:
            result = {}
    return {
        "last_sync": int(last["value"]) if last and str(last["value"]).isdigit() else 0,
        "last_result": result,
    }


_CAL_KEYWORDS = re.compile(
    r"\b(?:meeting|meet|sync|standup|exam|test|quiz|deadline|due|appointment|interview|"
    r"birthday|anniversary|flight|trip|travel|vacation|doctor|hospital|clinic|dentist|"
    r"checkup|bill|payment|rent|fee|class|lecture|seminar|workshop|presentation|demo|"
    r"launch|release|review|viva|party|wedding|function|event|conference|call|zoom|"
    r"renewal|subscription|submit|assignment|admission)\b",
    re.I,
)


def _parse_event_start(ev: dict[str, Any]) -> tuple[float | None, bool, str]:
    raw = str(ev.get("start") or "").strip()
    if not raw:
        return None, False, ""
    timed = "T" in raw
    try:
        from datetime import datetime
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            ts = parsed.timestamp()
        else:
            ts = parsed.timestamp()
        if timed:
            label = parsed.strftime("%Y-%m-%d %H:%M")
        else:
            label = parsed.strftime("%Y-%m-%d")
        return ts, timed, label
    except Exception:
        return None, timed, raw[:40]


def _calendar_should_remember(ev: dict[str, Any]) -> bool:
    summary = str(ev.get("summary") or "").strip()
    if not summary:
        return False
    status = str(ev.get("status") or "").lower()
    if status == "cancelled":
        return False
    etype = str(ev.get("event_type") or ev.get("eventType") or "").lower()
    if etype in ("workinglocation", "outofoffice"):
        return False
    _ts, timed, _label = _parse_event_start(ev)
    if timed:
        return True
    if _CAL_KEYWORDS.search(summary):
        return True
    if str(ev.get("location") or "").strip():
        return True
    attendees = ev.get("attendees") or []
    if isinstance(attendees, list) and len(attendees) > 0:
        return True
    if str(ev.get("description") or "").strip():
        return True
    return False


def _calendar_memory_fields(ev: dict[str, Any]) -> tuple[str, float]:
    summary = " ".join(str(ev.get("summary") or "").split()) or "(untitled event)"
    ts, timed, label = _parse_event_start(ev)
    location = " ".join(str(ev.get("location") or "").split())
    desc = " ".join(str(ev.get("description") or "").split())
    attendees = ev.get("attendees") or []
    n_att = len(attendees) if isinstance(attendees, list) else 0
    when = (f"on {label}" if timed else f"on {label} (all day)") if label else ""
    text = f"Calendar event: {summary}"
    if when:
        text += f" {when}"
    if location:
        text += f" at {location}"
    if n_att:
        text += f" with {n_att} attendee{'s' if n_att != 1 else ''}"
    if desc:
        text += f" — {desc[:160]}"
    text = text[:420]
    imp = 0.52
    if timed:
        imp += 0.10
    if location:
        imp += 0.07
    if n_att:
        imp += 0.06
    if desc:
        imp += 0.04
    if _CAL_KEYWORDS.search(summary) or _CAL_KEYWORDS.search(desc):
        imp += 0.12
    if ts is not None:
        delta = ts - time.time()
        if -3600 <= delta <= 7 * 86400:
            imp += 0.07
    return text, max(0.35, min(0.92, imp))


async def sync_calendar(persona_id: str | None = None, *, days_ahead: int = 30,
                        days_back: int = 1) -> dict[str, Any]:
    """Import memory-worthy upcoming calendar events into long-term memory."""
    from . import google

    if not google.connected():
        return {
            "ok": False, "connected": False, "created": 0, "updated": 0,
            "skipped": 0, "archived": 0, "events": 0,
            "error": "Google account is not connected.",
        }
    now_ts = time.time()
    try:
        events = await google.list_upcoming_events(
            max_items=100,
            time_min=now_ts - max(0, int(days_back)) * 86400,
            time_max=now_ts + max(1, int(days_ahead)) * 86400,
        )
    except Exception as exc:
        return {
            "ok": False, "connected": True, "created": 0, "updated": 0,
            "skipped": 0, "archived": 0, "events": 0, "error": str(exc)[:300],
        }
    pid = str(persona_id or "").strip() or None
    created = updated = skipped = archived = 0
    learned_ids: list[int] = []
    for ev in events or []:
        ev_id = str(ev.get("id") or "").strip()
        if not ev_id:
            skipped += 1
            continue
        tag = f"cal_event:{ev_id}"
        with db.connect() as conn:
            existing = conn.execute(
                "select * from memories where tags like ? order by id desc limit 1",
                (f'%"{tag}"%',),
            ).fetchone()
        status = str(ev.get("status") or "").lower()
        if status == "cancelled":
            if existing and int(existing["archived"] or 0) == 0:
                if archive_memory(int(existing["id"]), "calendar event cancelled"):
                    archived += 1
            else:
                skipped += 1
            continue
        if not _calendar_should_remember(ev):
            skipped += 1
            continue
        text, importance = _calendar_memory_fields(ev)
        if existing:
            if int(existing["archived"] or 0) == 1 or existing["superseded_by"] is not None:
                # Respect explicit user archival/supersession; do not resurrect.
                skipped += 1
                continue
            if str(existing["text"] or "").strip() == text:
                skipped += 1
                continue
            new_imp = max(float(existing["importance"] or 0.0), importance)
            res = update_memory(int(existing["id"]), text=text, importance=new_imp,
                                 summary=f"Calendar: {str(ev.get('summary') or '')}"[:160])
            if res:
                updated += 1
                learned_ids.append(int(existing["id"]))
            else:
                skipped += 1
            continue
        res = remember(
            pid, text, "event", importance, source="calendar",
            tags=["calendar", tag], category="episodic", provenance="imported",
            confidence=0.85, summary=f"Calendar: {str(ev.get('summary') or '')}"[:160],
        )
        if res and not res.get("duplicate"):
            created += 1
            learned_ids.append(int(res["id"]))
        elif res and res.get("updated"):
            updated += 1
            learned_ids.append(int(res["id"]))
        else:
            skipped += 1
    result = {
        "ok": True, "connected": True, "events": len(events or []),
        "created": created, "updated": updated, "skipped": skipped,
        "archived": archived, "learned": len(learned_ids),
    }
    try:
        now_i = int(time.time())
        with db.connect() as conn:
            db.set_setting(conn, "memory_calendar_last_sync", str(now_i))
            db.set_setting(conn, "memory_calendar_last_result", json.dumps(result, ensure_ascii=False))
    except Exception:
        pass
    if pid and (created or updated):
        try:
            _bump_growth(pid, xp=(created + updated) * 2)
        except Exception:
            pass
    try:
        db.log_event("memory.calendar_sync", result)
    except Exception:
        pass
    return result


_LLM_REFLECT_PROMPT = (
    "You maintain long-term memories for a personal AI companion. Read the transcript and "
    "extract higher-level, durable insights about the user: identity, stable preferences, "
    "important people/relationships, ongoing projects/goals, habits/routines, promises, "
    "and significant life events. Return ONLY a JSON array of objects: "
    '{"text": "...", "kind": "fact|preference|person|project|promise|event|note|pattern", '
    '"category": "semantic|prospective|episodic|procedural", "importance": 0.0-1.0}. '
    "Write each insight as a clear standalone sentence in the user's language (keep Roman "
    "Hindi/Urdu as Roman). Never invent anything not supported by the transcript. Merge "
    "duplicates and prefer lasting patterns over small talk. Maximum 12 items."
)


async def reflect(persona_id: str | None = None, *, use_llm: bool = False) -> dict[str, Any]:
    """Periodic reflection: consolidate recent history into growth + insights."""
    with db.connect() as conn:
        if persona_id:
            pids = [str(persona_id)]
        else:
            pids = [r["id"] for r in conn.execute("select id from personas").fetchall()]
    total_stored = 0
    used_llm = False
    notes: list[str] = []
    for pid in pids:
        with db.connect() as conn:
            rows = conn.execute(
                "select role, text from turns where persona_id = ? and role in ('user','assistant') "
                "order by id desc limit 80",
                (pid,),
            ).fetchall()
        turns = [dict(r) for r in reversed(rows)]
        if not turns:
            continue
        insights: list[dict[str, Any]] = []
        if use_llm:
            from . import grok

            transcript = "\n".join(
                f'{t["role"]}: {str(t["text"] or "")[:800]}' for t in turns
            )[-14000:]
            data: Any = None
            llm_error = ""
            if grok.has_key():
                try:
                    data = await grok.json_task(
                        _LLM_REFLECT_PROMPT, transcript,
                        max_tokens=2500, reasoning_effort="low",
                    )
                except Exception as exc:
                    llm_error = str(exc)[:140]
            if data is None:
                # Full-chain fallback through the main brain (covers free models
                # reachable only through opencode/kilo gateways, not direct HTTP).
                try:
                    from . import agent

                    cli_prompt = (
                        f"{_LLM_REFLECT_PROMPT}\n\nTranscript:\n{transcript}\n\n"
                        "Return ONLY the JSON array now."
                    )
                    cli_res = await agent._run_opencode_prompt(
                        cli_prompt, profile="background", timeout=90,
                        prefer_direct=False, direct_fallback=False,
                    )
                    cli_out = str((cli_res or {}).get("output") or "").strip()
                    if cli_out:
                        data = grok._parse_json_text(cli_out)
                except Exception as exc:
                    llm_error = (
                        f"{llm_error}; CLI: {str(exc)[:90]}" if llm_error
                        else str(exc)[:140]
                    )
            if data is not None:
                if isinstance(data, dict):
                    data = data.get("items") or data.get("memories") or []
                if isinstance(data, list):
                    insights = [d for d in data if isinstance(d, dict)]
                    used_llm = True
            if data is None:
                notes.append(
                    "LLM reflection was unavailable, so PIXI ran lightweight "
                    f"reflection instead ({llm_error[:140]})"
                )
        stored_now = 0
        if insights:
            for it in insights[:12]:
                text = str(it.get("text") or "").strip()
                if len(text) < 4:
                    continue
                cat = str(it.get("category") or "semantic").strip().lower()
                category = cat if cat in CATEGORIES else "semantic"
                kind = str(it.get("kind") or "note").strip()[:40]
                try:
                    imp = max(0.2, min(0.75, float(it.get("importance", 0.5))))
                except (TypeError, ValueError):
                    imp = 0.5
                res = remember(
                    pid, text, kind, imp, source="reflection",
                    tags=["reflection"], category=category, provenance="inferred",
                    confidence=0.5,
                )
                if res and not res.get("duplicate"):
                    stored_now += 1
        # Heuristic consolidation: slight reinforcement of highly used memories,
        # and decay of stale working memories that were never reused.
        with db.connect() as conn:
            conn.execute(
                """update memories set importance = min(0.95, importance + 0.01),
                          updated_at = ?
                   where archived = 0 and superseded_by is null
                     and (persona_id is null or persona_id = ?)
                     and use_count >= 2""",
                (db.now(), pid),
            )
        try:
            _bump_growth(pid, xp=3 + stored_now * 2, reflection=True)
        except Exception:
            pass
        total_stored += stored_now
    if total_stored:
        try:
            db.log_event("memory.reflect", {"stored": total_stored, "used_llm": used_llm})
        except Exception:
            pass
    out: dict[str, Any] = {
        "ok": True, "stored": total_stored, "used_llm": used_llm,
    }
    if notes:
        out["note"] = "; ".join(notes[:2])
    return out


def find_similar(persona_id: str | None, text: str, limit: int = 5,
                 threshold: float | None = None) -> list[dict[str, Any]]:
    """Return active memories similar to ``text`` with scores/explanation."""
    text = str(text or "").strip()
    if not text:
        return []
    th = float(threshold if threshold is not None
               else getattr(config, "MEMORY_SIMILAR_THRESHOLD", 0.93))
    with db.connect() as conn:
        rows = _active_memories_for_scope(conn, persona_id)
    tokens = _token_set(text)
    vecs = None
    if rows and embeddings.enabled():
        vecs = _embed_texts([text] + [r["text"] for r in rows])
    out: list[dict[str, Any]] = []
    for i, row in enumerate(rows):
        sim = 0.0
        if vecs and len(vecs) == len(rows) + 1:
            sim = embeddings.cosine(vecs[0], vecs[i + 1])
        jac = _jaccard(tokens, _token_set(row["text"]))
        score = max(sim, jac)
        if score >= th:
            out.append({"id": row["id"], "text": row["text"], "persona_id": row["persona_id"],
                        "category": row["category"], "provenance": row["provenance"],
                        "importance": row["importance"], "similarity": round(score, 4),
                        "method": "embedding" if sim >= jac and sim > 0 else "tokens"})
    out.sort(key=lambda r: r["similarity"], reverse=True)
    return out[:limit]


def update_memory(memory_id: int, *, text: str | None = None,
                  summary: str | None = None,
                  importance: float | None = None,
                  confidence: float | None = None,
                  category: str | None = None,
                  kind: str | None = None,
                  provenance: str | None = None,
                  expires_at: int | None = None,
                  archived: bool | None = None) -> dict[str, Any] | None:
    """Controlled update of an existing memory (re-embeds when text changes)."""
    with db.connect() as conn:
        row = conn.execute("select * from memories where id = ?", (memory_id,)).fetchone()
        if not row:
            return None
        new_text = str(text).strip() if text is not None else str(row["text"])
        if len(new_text) < 3:
            return None
        new_summary = (str(summary).strip()[:400] if summary is not None
                       else (new_text[:160] if text is not None else row["summary"]))
        new_imp = _clamp(importance) if importance is not None else float(row["importance"])
        new_conf = _clamp(confidence) if confidence is not None else float(row["confidence"])
        new_cat = (_category_for(row["kind"], category) if category is not None
                   else str(row["category"] or "semantic"))
        new_kind = (str(kind).strip()[:40] or row["kind"]) if kind is not None else row["kind"]
        new_prov = (_provenance_for(row["source"], provenance) if provenance is not None
                    else str(row["provenance"] or "extracted"))
        if new_prov == "inferred":
            new_imp = min(new_imp, 0.5)
            new_conf = min(new_conf, 0.5)
        new_exp = expires_at if expires_at is not None else row["expires_at"]
        new_arch = (1 if archived else 0) if archived is not None else int(row["archived"])
        new_reason = str(row["archived_reason"] or "")
        if archived is not None and not archived:
            new_reason = ""
        ts = db.now()
        conn.execute(
            """update memories set text = ?, summary = ?, importance = ?, confidence = ?,
                      category = ?, kind = ?, provenance = ?, expires_at = ?,
                      archived = ?, archived_reason = ?, updated_at = ? where id = ?""",
            (new_text, new_summary, new_imp, new_conf, new_cat, new_kind, new_prov,
             new_exp, new_arch, new_reason, ts, memory_id),
        )
        if text is not None:
            _clear_embedding(conn, memory_id)
            vecs = _embed_texts([new_text])
            if vecs:
                _store_embedding(conn, memory_id, vecs[0])
        updated = conn.execute("select * from memories where id = ?", (memory_id,)).fetchone()
        return dict(updated) if updated else None


def archive_memory(memory_id: int, reason: str = "") -> bool:
    """Archive (hide from normal recall) without deleting history."""
    with db.connect() as conn:
        cur = conn.execute(
            "update memories set archived = 1, archived_reason = ?, updated_at = ? where id = ?",
            (str(reason or "")[:200], db.now(), memory_id),
        )
        _clear_embedding(conn, memory_id)
        return bool(cur.rowcount)


def adjust_importance(memory_id: int, delta: float) -> float | None:
    """Nudge a memory's importance up or down, clamped to 0..1."""
    with db.connect() as conn:
        row = conn.execute("select importance from memories where id = ?", (memory_id,)).fetchone()
        if not row:
            return None
        new_val = _clamp(float(row["importance"]) + float(delta))
        conn.execute(
            "update memories set importance = ?, updated_at = ? where id = ?",
            (new_val, db.now(), memory_id),
        )
        return new_val


# --------------------------------------------------------------------------- #
# Hybrid retrieval
# --------------------------------------------------------------------------- #
def _recency_score(created_at: Any, now_ts: int) -> float:
    half_life = max(1.0, float(getattr(config, "MEMORY_RECENCY_HALF_LIFE_DAYS", 90.0)))
    try:
        age_days = max(0.0, (now_ts - float(created_at or now_ts)) / 86400.0)
    except (TypeError, ValueError):
        age_days = 0.0
    return float(0.5 ** (age_days / half_life))


def _usage_score(use_count: Any) -> float:
    try:
        n = max(0, int(use_count or 0))
    except (TypeError, ValueError):
        n = 0
    return min(1.0, math.log1p(n) / math.log1p(10))


def _row_to_memory(row: Any, score: float, explanation: dict[str, Any] | None = None) -> dict[str, Any]:
    d = dict(row)
    # Drop internal helpers that aren't part of the memory metadata.
    for k in ("bm25_rank", "vector"):
        d.pop(k, None)
    try:
        tags = json.loads(d.get("tags") or "[]")
    except Exception:
        tags = []
    d["tags"] = tags if isinstance(tags, list) else []
    d["score"] = round(float(score), 6)
    d["rank"] = round(float(score), 6)
    if explanation is not None:
        d["explanation"] = explanation
    return d


def recall(query: str, persona_id: str | None = None, limit: int = 8, *,
           include_other_personas: bool | None = None,
           include_superseded: bool = False,
           kind: str | None = None, category: str | None = None,
           explain: bool = True, touch: bool = True) -> list[dict[str, Any]]:
    """Hybrid memory recall: FTS5 lexical + semantic similarity + importance,
    recency, usage and persona relevance.

    When embeddings are unavailable this degrades to FTS5 + metadata ranking
    (the original behavior), never raising.
    """
    q = str(query or "").strip()
    if not q:
        return []
    toks = _tokens(q)[:16]
    qt = set(toks)
    now = db.now()
    limit = max(1, int(limit or 8))
    if include_other_personas is None:
        include_other_personas = bool(getattr(config, "MEMORY_SHARED_ACROSS_PERSONAS", False))

    filters = ["m.archived = 0", "(m.expires_at is null or m.expires_at > ?)"]
    fargs: list[Any] = [now]
    if not include_superseded:
        filters.append("m.superseded_by is null")
    if kind:
        filters.append("m.kind = ?")
        fargs.append(kind)
    if category:
        filters.append("m.category = ?")
        fargs.append(category)
    if persona_id and not include_other_personas:
        filters.append("(m.persona_id is null or m.persona_id = ?)")
        fargs.append(persona_id)
    fsql = " and ".join(filters)

    candidates: dict[int, dict[str, Any]] = {}
    with db.connect() as conn:
        def add_candidate(row: Any, *, lex: float = 0.0, sem: float = 0.0,
                          matched: set[str] | None = None) -> None:
            rid = int(row["id"])
            entry = candidates.get(rid)
            if entry is None:
                entry = {"row": dict(row), "lex": 0.0, "sem": 0.0,
                         "matched": set(matched or set())}
                candidates[rid] = entry
            entry["lex"] = max(entry["lex"], lex)
            entry["sem"] = max(entry["sem"], sem)
            if matched:
                entry["matched"] |= set(matched)

        # 1) Existing SQLite FTS5 lexical retrieval.
        if toks:
            match = " OR ".join('"' + t.replace('"', '') + '"*' for t in toks)
            try:
                rows = conn.execute(
                    f"""select m.*, bm25(memories_fts) as bm25_rank
                        from memories_fts f join memories m on m.id = f.rowid
                        where memories_fts match ? and {fsql}
                        order by bm25_rank, m.importance desc limit ?""",
                    (match, *fargs, max(limit * 4, 24)),
                ).fetchall()
            except Exception:
                rows = []
            for row in rows:
                rank = float(row["bm25_rank"] or 0.0)
                bm_norm = 1.0 / (1.0 + abs(rank))
                shared = qt & _token_set(str(row["text"]) + " " + str(row["summary"]))
                overlap = len(shared) / max(1, len(qt))
                add_candidate(row, lex=max(bm_norm, overlap), matched=shared)

            # LIKE fallback if FTS returned nothing (old behavior, preserved).
            if not candidates:
                like_toks = toks[:3]
                clauses = " or ".join("(m.text like ? or m.summary like ?)" for _ in like_toks)
                largs: list[Any] = []
                for t in like_toks:
                    like = "%" + t + "%"
                    largs.extend([like, like])
                try:
                    rows = conn.execute(
                        f"""select m.* from memories m
                            where {fsql} and ({clauses})
                            order by m.importance desc, m.id desc limit ?""",
                        (*fargs, *largs, limit),
                    ).fetchall()
                except Exception:
                    rows = []
                for row in rows:
                    shared = qt & _token_set(str(row["text"]) + " " + str(row["summary"]))
                    lex = 0.35 + 0.4 * (len(shared) / max(1, len(qt)))
                    add_candidate(row, lex=min(1.0, lex), matched=shared)

        # 2) Semantic similarity from the local SQLite vector store.
        qv = _embed_query_text(q)
        min_sim = float(getattr(config, "MEMORY_SEMANTIC_MIN_SIM", 0.35))
        if qv:
            model = embeddings.embedding_name() or "local"
            try:
                erows = conn.execute(
                    f"""select m.*, e.vector as vector
                        from memory_embeddings e join memories m on m.id = e.memory_id
                        where {fsql} and e.model = ?""",
                    (*fargs, model),
                ).fetchall()
            except Exception:
                erows = []
            for row in erows:
                vec = embeddings.unpack(row["vector"])
                if len(vec) != len(qv):
                    continue
                sim = embeddings.cosine(qv, vec)
                if sim >= min_sim:
                    shared = qt & _token_set(str(row["text"]) + " " + str(row["summary"]))
                    add_candidate(row, sem=sim, matched=shared)

            # Backfill vectors for lexical candidates missing an embedding
            # (lazy, capped) so future queries can find them semantically.
            missing = [c for c in candidates.values() if c["sem"] == 0.0]
            batch_limit = max(0, int(getattr(config, "MEMORY_EMBED_BATCH_LIMIT", 16)))
            if missing and batch_limit:
                missing = missing[:batch_limit]
                vecs = _embed_texts([str(c["row"]["text"]) for c in missing])
                if vecs:
                    pairs: list[tuple[int, list[float]]] = []
                    for c, vec in zip(missing, vecs):
                        sim = embeddings.cosine(qv, vec)
                        c["sem"] = max(0.0, sim)
                        pairs.append((int(c["row"]["id"]), vec))
                    _store_embeddings(conn, pairs)

        # 3) Score and rank.
        w_lex = max(0.0, float(getattr(config, "MEMORY_W_LEXICAL", 0.40)))
        w_sem_cfg = max(0.0, float(getattr(config, "MEMORY_W_SEMANTIC", 0.28)))
        w_imp = max(0.0, float(getattr(config, "MEMORY_W_IMPORTANCE", 0.16)))
        w_rec = max(0.0, float(getattr(config, "MEMORY_W_RECENCY", 0.09)))
        w_use = max(0.0, float(getattr(config, "MEMORY_W_USAGE", 0.07)))
        w_sem = w_sem_cfg if qv else 0.0
        weights = {"lexical": w_lex, "semantic": w_sem, "importance": w_imp,
                   "recency": w_rec, "usage": w_use}
        total_w = sum(weights.values()) or 1.0

        ranked: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
        for rid, c in candidates.items():
            row = c["row"]
            lex = _clamp(c["lex"])
            sem = _clamp(c["sem"]) if qv else 0.0
            # Relevance gate: ignore only-metadata candidates with zero relevance.
            if not (lex > 0.0 or sem >= min_sim):
                continue
            imp = _clamp(row.get("importance", 0.5))
            rec = _recency_score(row.get("created_at"), now)
            use = _usage_score(row.get("use_count"))
            if persona_id and row.get("persona_id") == persona_id:
                persona_factor = 1.0
            elif row.get("persona_id") is None:
                persona_factor = 0.94
            else:
                persona_factor = 0.60
            cat = str(row.get("category") or "semantic")
            cat_factor = 1.0
            if cat == "prospective":
                cat_factor = 1.02
            elif cat == "working":
                cat_factor = 1.03
            raw = (w_lex * lex + w_sem * sem + w_imp * imp
                   + w_rec * rec + w_use * use) / total_w
            score = raw * persona_factor * cat_factor
            explanation = {
                "score": round(score, 6),
                "components": {
                    "lexical": round(lex, 4),
                    "semantic": round(sem, 4),
                    "importance": round(imp, 4),
                    "recency": round(rec, 4),
                    "usage": round(use, 4),
                },
                "weights": weights,
                "persona_factor": persona_factor,
                "category_factor": cat_factor,
                "matched_terms": sorted(c["matched"]),
                "embedding_used": bool(qv),
                "category": cat,
                "provenance": row.get("provenance", "extracted"),
            }
            ranked.append((score, row, explanation))

        ranked.sort(key=lambda item: (item[0], _clamp(item[1].get("importance", 0.5)),
                                      int(item[1].get("id") or 0)), reverse=True)
        top = ranked[:limit]
        if top and touch:
            ids = [int(row["id"]) for _s, row, _e in top]
            conn.executemany(
                "update memories set use_count = use_count + 1, last_used_at = ? where id = ?",
                [(now, i) for i in ids],
            )

    out: list[dict[str, Any]] = []
    for score, row, expl in top:
        item = _row_to_memory(row, score, expl if explain else None)
        out.append(item)
    return out


# --------------------------------------------------------------------------- #
# Compact prompt context package
# --------------------------------------------------------------------------- #
def context(persona_id: str, query: str = "", limit: int = 8) -> str:
    """Build a compact, deduplicated context package for the LLM prompt.

    Prioritizes directly relevant memories, active intentions, current
    projects, relevant preferences and recent related events, then fills the
    remaining budget with the most important durable memories.
    """
    q = str(query or "").strip()
    now = db.now()
    max_chars = max(200, int(getattr(config, "MEMORY_CONTEXT_MAX_CHARS", 1800)))
    item_chars = max(60, int(getattr(config, "MEMORY_CONTEXT_ITEM_CHARS", 260)))
    per = max(1, int(getattr(config, "MEMORY_CONTEXT_MAX_PER_SECTION", 5)))

    relevant = recall(q, persona_id, limit, explain=False, touch=False) if q else []
    base_filter = ("archived = 0 and superseded_by is null "
                   "and (expires_at is null or expires_at > ?)")
    pfilter = " and (persona_id is null or persona_id = ?)" if persona_id else ""
    pargs: tuple[Any, ...] = (persona_id,) if persona_id else ()

    with db.connect() as conn:
        top = [dict(r) for r in conn.execute(
            f"""select text, kind, category, importance, provenance from memories
                where {base_filter} {pfilter}
                order by importance desc, use_count desc, id desc limit ?""",
            (now, *pargs, max(per * 2, 10)),
        ).fetchall()]
        prefs = [dict(r) for r in conn.execute(
            f"""select text, kind, importance, provenance from memories
                where {base_filter} {pfilter}
                  and (lower(kind) in ('preference','like','dislike')
                       or lower(tags) like '%preference%'
                       or lower(text) like '%i prefer%'
                       or lower(text) like '%i like%'
                       or lower(text) like '%i love%'
                       or lower(text) like '%i hate%'
                       or lower(text) like '%favorite%'
                       or lower(text) like '%favourite%'
                       or lower(text) like '%pasand%')
                order by importance desc, updated_at desc, id desc limit ?""",
            (now, *pargs, per),
        ).fetchall()]
        projects = [dict(r) for r in conn.execute(
            f"""select text, kind, importance, provenance from memories
                where {base_filter} {pfilter}
                  and (lower(kind) = 'project'
                       or lower(tags) like '%project%'
                       or lower(text) like '%project%'
                       or lower(text) like '%working on%'
                       or lower(text) like '%building%')
                order by importance desc, updated_at desc, id desc limit ?""",
            (now, *pargs, per),
        ).fetchall()]
        events = [dict(r) for r in conn.execute(
            f"""select text, kind, importance, provenance, created_at from memories
                where {base_filter} {pfilter} and category = 'episodic'
                order by created_at desc, id desc limit ?""",
            (now, *pargs, per),
        ).fetchall()]
        working = [dict(r) for r in conn.execute(
            f"""select text, kind, importance, provenance from memories
                where {base_filter} {pfilter} and category = 'working'
                  and created_at >= ?
                order by created_at desc, id desc limit ?""",
            (now, *pargs, now - 2 * 86400, per),
        ).fetchall()]
        ipfilter = " and (persona_id is null or persona_id = ?)" if persona_id else ""
        due = [dict(r) for r in conn.execute(
            f"""select text, due_at from intentions
                where status = 'open' {ipfilter}
                order by coalesce(due_at, created_at) limit ?""",
            (*pargs, per),
        ).fetchall()]

    seen_norm: set[str] = set()
    seen_tokens: list[set[str]] = []
    budget = [max_chars]

    def _dedupe(text: str) -> bool:
        n = _norm(text)
        if not n or n in seen_norm:
            return False
        toks = _token_set(text)
        for prev in seen_tokens:
            if toks and _jaccard(toks, prev) >= 0.87:
                return False
        seen_norm.add(n)
        seen_tokens.append(toks)
        return True

    def _fmt_item(text: str, provenance: str = "", extra: str = "") -> str:
        body = " ".join(str(text or "").split())
        if len(body) > item_chars:
            body = body[: item_chars - 1].rstrip() + "…"
        suffix = ""
        if provenance == "inferred":
            suffix += " (AI-inferred, unconfirmed)"
        if extra:
            suffix += extra
        return f"- {body}{suffix}"

    sections: list[str] = []

    def _add_section(title: str, lines: list[str]) -> None:
        if not lines or budget[0] <= 0:
            return
        header = f"{title}:\n"
        kept: list[str] = []
        for line in lines:
            cost = len(line) + 1
            header_cost = len(header) + 2 if not kept else 0
            if cost + header_cost > budget[0]:
                break
            kept.append(line)
            budget[0] -= cost + header_cost
        if kept:
            block = header + "\n".join(kept)
            sections.append(block)

    if relevant:
        lines = []
        for r in relevant:
            if not _dedupe(r["text"]):
                continue
            lines.append(_fmt_item(r["text"], str(r.get("provenance") or "")))
            if len(lines) >= per:
                break
        _add_section("Relevant memories right now", lines)

    if due:
        lines = []
        for r in due:
            label = str(r["text"] or "").strip()
            if not label or not _dedupe(label):
                continue
            extra = ""
            if r["due_at"]:
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["due_at"]))
                extra = f" (due {when}{', overdue' if r['due_at'] < now else ''})"
            lines.append(_fmt_item(label, "", extra))
            if len(lines) >= per:
                break
        _add_section("Open promises / follow-ups", lines)

    if projects:
        lines = []
        for r in projects:
            if not _dedupe(r["text"]):
                continue
            lines.append(_fmt_item(r["text"], str(r.get("provenance") or "")))
            if len(lines) >= per:
                break
        _add_section("Current projects", lines)

    if prefs:
        lines = []
        for r in prefs:
            if not _dedupe(r["text"]):
                continue
            lines.append(_fmt_item(r["text"], str(r.get("provenance") or "")))
            if len(lines) >= per:
                break
        _add_section("Relevant preferences", lines)

    if events:
        lines = []
        for r in events:
            if not _dedupe(r["text"]):
                continue
            lines.append(_fmt_item(r["text"], str(r.get("provenance") or "")))
            if len(lines) >= per:
                break
        _add_section("Recent related events", lines)

    if working:
        lines = []
        for r in working:
            if not _dedupe(r["text"]):
                continue
            lines.append(_fmt_item(r["text"], str(r.get("provenance") or "")))
            if len(lines) >= per:
                break
        _add_section("Working memory (current task)", lines)

    if top:
        lines = []
        for r in top:
            if not _dedupe(r["text"]):
                continue
            prov = str(r["provenance"] or "")
            lines.append(
                _fmt_item(str(r["text"]), prov,
                          f" ({r['kind']}, importance {float(r['importance']):.1f})")
            )
            if len(lines) >= per:
                break
        _add_section("What you remember about them", lines)

    text = "\n\n".join(sections)
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


def list_memories(persona_id: str | None = None, query: str = "", limit: int = 100, *,
                  include_archived: bool = False,
                  include_superseded: bool = False,
                  category: str | None = None,
                  kind: str | None = None,
                  include_other_personas: bool = False,
                  explain: bool = True) -> list[dict[str, Any]]:
    if query.strip():
        return recall(
            query, persona_id, limit,
            include_other_personas=include_other_personas,
            include_superseded=include_superseded, kind=kind, category=category,
            explain=explain, touch=False,
        )
    filters = ["1=1"]
    args: list[Any] = []
    if persona_id and not include_other_personas:
        filters.append("(persona_id is null or persona_id = ?)")
        args.append(persona_id)
    if not include_archived:
        filters.append("archived = 0")
    if not include_superseded:
        filters.append("superseded_by is null")
    if category:
        filters.append("category = ?")
        args.append(str(category).strip().lower())
    if kind:
        filters.append("kind = ?")
        args.append(str(kind).strip())
    where = " and ".join(filters)
    with db.connect() as conn:
        rows = conn.execute(
            f"""select id, uid, persona_id, text, summary, kind, category, importance,
                       source, provenance, confidence, tags, created_at, updated_at,
                       last_used_at, use_count, expires_at, superseded_by, archived,
                       archived_reason
                from memories
                where {where}
                order by archived, importance desc, id desc limit ?""",
            (*args, limit),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["tags"] = json.loads(d.get("tags") or "[]")
        except Exception:
            d["tags"] = []
        out.append(d)
    return out


def get_memory(memory_id: int) -> dict[str, Any] | None:
    """Return one memory with parsed tags (including archived/superseded)."""
    with db.connect() as conn:
        row = conn.execute("select * from memories where id = ?", (memory_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    try:
        d["tags"] = json.loads(d.get("tags") or "[]")
    except Exception:
        d["tags"] = []
    return d


# --------------------------------------------------------------------------- #
# Prospective memory: open intentions / promises / follow-ups
# --------------------------------------------------------------------------- #
def list_intentions(persona_id: str | None = None, status: str = "open",
                    limit: int = 100) -> list[dict[str, Any]]:
    filters = ["1=1"]
    args: list[Any] = []
    st = str(status or "").strip().lower()
    if st and st != "all":
        filters.append("status = ?")
        args.append(st)
    if persona_id:
        filters.append("(persona_id is null or persona_id = ?)")
        args.append(persona_id)
    where = " and ".join(filters)
    with db.connect() as conn:
        rows = conn.execute(
            f"""select id, persona_id, text, due_at, status, created_at, resolved_at
                from intentions where {where}
                order by case when status = 'open' then 0 else 1 end,
                         coalesce(due_at, created_at) asc, id desc
                limit ?""",
            (*args, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def add_intention(persona_id: str | None, text: str, due_at: int | None = None) -> dict[str, Any] | None:
    text = str(text or "").strip()
    if len(text) < 2:
        return None
    try:
        due = int(due_at) if due_at is not None and str(due_at) != "" else None
    except (TypeError, ValueError):
        due = None
    with db.connect() as conn:
        if persona_id:
            existing = conn.execute(
                """select * from intentions
                   where status = 'open' and lower(text) = lower(?)
                     and (persona_id is null or persona_id = ?)
                   order by id desc limit 1""",
                (text, persona_id),
            ).fetchone()
        else:
            existing = conn.execute(
                """select * from intentions
                   where status = 'open' and lower(text) = lower(?) and persona_id is null
                   order by id desc limit 1""",
                (text,),
            ).fetchone()
        if existing:
            if due is not None:
                conn.execute("update intentions set due_at = ? where id = ?", (due, existing["id"]))
                existing = conn.execute("select * from intentions where id = ?",
                                        (existing["id"],)).fetchone()
            d = dict(existing)
            d["duplicate"] = True
            return d
        cur = conn.execute(
            "insert into intentions(persona_id, text, due_at, status, created_at) values(?,?,?,?,?)",
            (persona_id, text, due, "open", db.now()),
        )
        row = conn.execute("select * from intentions where id = ?", (cur.lastrowid,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["duplicate"] = False
    return d


def resolve_intention(intention_id: int, status: str = "done") -> dict[str, Any] | None:
    raw = str(status or "done").strip().lower()
    mapping = {"done": "done", "completed": "done", "complete": "done",
               "cancelled": "cancelled", "canceled": "cancelled", "dismissed": "cancelled"}
    new_status = mapping.get(raw, "done")
    with db.connect() as conn:
        cur = conn.execute(
            "update intentions set status = ?, resolved_at = ? where id = ?",
            (new_status, db.now(), intention_id),
        )
        if not cur.rowcount:
            return None
        row = conn.execute("select * from intentions where id = ?", (intention_id,)).fetchone()
    return dict(row) if row else None


# --------------------------------------------------------------------------- #
# Embeddings status / reindexing (local optional semantic index)
# --------------------------------------------------------------------------- #
def embeddings_info() -> dict[str, Any]:
    st = embeddings.status()
    model = embeddings.embedding_name() or "local"
    with db.connect() as conn:
        active = int(conn.execute(
            "select count(*) from memories where archived = 0 and superseded_by is null"
        ).fetchone()[0])
        embedded = int(conn.execute(
            """select count(*) from memory_embeddings e
               join memories m on m.id = e.memory_id
               where m.archived = 0 and m.superseded_by is null and e.model = ?""",
            (model,),
        ).fetchone()[0])
        total_vectors = int(conn.execute("select count(*) from memory_embeddings").fetchone()[0])
        models = [dict(r) for r in conn.execute(
            "select model, count(*) as count from memory_embeddings group by model order by count desc"
        ).fetchall()]
    st.update({
        "active_memories": active,
        "embedded_memories": embedded,
        "missing_embeddings": max(0, active - embedded),
        "total_vectors": total_vectors,
        "stored_models": models,
    })
    return st


def reindex_embeddings(persona_id: str | None = None, *, force: bool = False,
                       limit: int = 500) -> dict[str, Any]:
    """Backfill local embeddings for active memories missing the current vector."""
    st = embeddings.status()
    if not embeddings.enabled():
        return {
            "ok": False, "available": False, "embedded": 0, "remaining": 0,
            "model": embeddings.embedding_name() or "local",
            "error": st.get("error") or "Embedding model is not available.",
            "status": st,
        }
    limit = max(1, min(int(limit or 500), 5000))
    model = embeddings.embedding_name() or "local"
    pfilter = ""
    pargs: tuple[Any, ...] = ()
    if persona_id:
        pfilter = " and (m.persona_id is null or m.persona_id = ?)"
        pargs = (persona_id,)
    with db.connect() as conn:
        rows = conn.execute(
            f"""select m.id, m.text from memories m
                left join memory_embeddings e on e.memory_id = m.id and e.model = ?
                where m.archived = 0 and m.superseded_by is null {pfilter}
                  and (? = 1 or e.memory_id is null)
                order by m.id limit ?""",
            (model, 1 if force else 0, *pargs, limit),
        ).fetchall()
        to_embed = [(int(r["id"]), str(r["text"])) for r in rows]

    embedded = 0
    error = ""
    for start in range(0, len(to_embed), 32):
        batch = to_embed[start:start + 32]
        vecs = _embed_texts([text for _id, text in batch])
        if not vecs or len(vecs) != len(batch):
            error = embeddings.status().get("error") or "Embedding failed."
            break
        pairs = [(mid, vec) for (mid, _text), vec in zip(batch, vecs)]
        with db.connect() as conn:
            _store_embeddings(conn, pairs)
        embedded += len(batch)

    with db.connect() as conn:
        remaining = int(conn.execute(
            f"""select count(*) from memories m
                left join memory_embeddings e on e.memory_id = m.id and e.model = ?
                where m.archived = 0 and m.superseded_by is null {pfilter}
                  and e.memory_id is null""",
            (model, *pargs),
        ).fetchone()[0])
    return {
        "ok": not error, "available": True, "embedded": embedded,
        "remaining": max(0, remaining), "model": model, "error": error,
        "status": embeddings.status(),
    }


def clear_history(persona_id: str | None = None) -> int:
    """Delete transcript turns (and empty sessions) for one persona or all."""
    with db.connect() as conn:
        if persona_id:
            cur = conn.execute("delete from turns where persona_id is ? or persona_id = ?",
                               (persona_id, persona_id))
            conn.execute("delete from sessions where persona_id is ? or persona_id = ?",
                         (persona_id, persona_id))
        else:
            cur = conn.execute("delete from turns")
            conn.execute("delete from sessions")
        return int(cur.rowcount or 0)


def stats() -> dict[str, int]:
    with db.connect() as conn:
        def n(sql: str, args: tuple = ()) -> int:
            return int(conn.execute(sql, args).fetchone()[0])
        out = {
            "turns": n("select count(*) from turns"),
            "memories": n("select count(*) from memories where archived = 0"),
            "sessions": n("select count(*) from sessions"),
            "intentions": n("select count(*) from intentions where status='open'"),
            "personas": n("select count(*) from personas"),
            "archived_memories": n("select count(*) from memories where archived = 1"),
            "superseded_memories": n("select count(*) from memories where superseded_by is not null"),
            "embeddings": n("select count(*) from memory_embeddings"),
        }
        for cat in CATEGORIES:
            out[f"category_{cat}"] = n(
                "select count(*) from memories where archived = 0 and category = ?", (cat,)
            )
        return out


def _heuristic_facts(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    facts = []
    seen = set()
    for t in turns:
        text = t["text"].strip()
        if t["role"] != "user" or not text:
            continue
        low = _norm(text)
        if low in seen:
            continue
        seen.add(low)
        # keep statements that sound durable, drop questions and one-word replies
        if len(text) < 12 or text.endswith("?"):
            continue
        if re.search(r"\b(i am|i'm|i like|i love|i hate|i live|my |remember|always|never|"
                     r"mujhe|mera|meri|mujh|passand|yaad|hamesha|kabhi)\b", low):
            kind = "preference" if re.search(r"\b(like|love|hate|passand)\b", low) else "fact"
            facts.append({"text": text, "kind": kind, "importance": 0.7,
                          "provenance": "extracted"})
        elif len(text) > 40:
            facts.append({"text": text[:400], "kind": "note", "importance": 0.45,
                          "provenance": "extracted"})
    return facts[:60]


async def chunk(persona_id: str | None = None, keep_last: int = 40,
                use_llm: bool = True) -> dict[str, Any]:
    """Compress old turns into durable memories, then drop the raw turns.

    The newest `keep_last` turns stay verbatim so the conversation still flows.
    """
    with db.connect() as conn:
        total = conn.execute("select count(*) from turns").fetchone()[0]
        keep = max(0, keep_last)
        if total <= keep:
            return {"ok": True, "chunked": 0, "kept": total,
                    "message": "Not enough history to chunk yet."}
        cutoff = conn.execute(
            "select id from turns order by id desc limit 1 offset ?", (keep,)
        ).fetchone()["id"]
        where = "where id <= ?"
        args: tuple = (cutoff,)
        if persona_id:
            where += " and (persona_id is ? or persona_id = ?)"
            args = (cutoff, persona_id, persona_id)
        rows = conn.execute(
            f"select id, persona_id, role, text, created_at from turns {where} order by id",
            args,
        ).fetchall()
        turns = [dict(r) for r in rows]

    facts: list[dict[str, Any]] = []
    if use_llm:
        try:
            from . import grok

            if grok.has_key():
                transcript = "\n".join(f'{t["role"]}: {t["text"]}' for t in turns)[-24000:]
                data = await grok.json_task(
                    "You compress conversation history into durable personal memories. "
                    "Return ONLY a JSON array of objects: "
                    '{"text": "...", "kind": "fact|preference|person|place|event|promise|note", '
                    '"category": "working|episodic|semantic|procedural|prospective", '
                    '"importance": 0.0-1.0}. '
                    "Keep only what will matter later: identity, preferences, relationships, "
                    "projects, decisions, promises, recurring places, hard constraints. "
                    "Never invent. Merge duplicates. Write in the user's own language, "
                    "keeping Roman Hindi/Urdu as Roman. Maximum 40 items.",
                    transcript,
                )
                if isinstance(data, list):
                    facts = data
        except Exception:
            facts = []
    if not facts:
        facts = _heuristic_facts(turns)

    by_persona: dict[str | None, list[dict[str, Any]]] = {}
    for f in facts:
        by_persona.setdefault(persona_id, []).append(f)

    stored = 0
    for pid, items in by_persona.items():
        stored += remember_many(pid, items, source="digest")

    ids = [t["id"] for t in turns]
    with db.connect() as conn:
        if ids:
            marks = ",".join("?" for _ in ids)
            conn.execute(f"delete from turns where id in ({marks})", ids)
    db.log_event("memory.chunk", {"removed_turns": len(ids), "facts": stored})
    return {
        "ok": True,
        "chunked": len(ids),
        "stored": stored,
        "kept": keep,
        "used_llm": use_llm and bool(facts),
    }
