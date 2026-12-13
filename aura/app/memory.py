"""Local long-term memory: durable facts + FTS search + digest/chunking.

Design borrowed from the best desktop companions: verbatim turns are cheap,
episodic summaries are medium-lived, and durable memories are what actually
survive.  Chunking collapses old raw turns into facts so the database stays
small without losing what matters.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

from . import db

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


def _norm(text: str) -> str:
    t = text.lower()
    t = t.replace("’", "'")
    t = re.sub(r"[^\w\s'\u0600-\u06FF\u0900-\u097F]", " ", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def _tokens(text: str) -> list[str]:
    return [w for w in _norm(text).split() if len(w) > 2 and w not in STOP]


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


def remember(persona_id: str, text: str, kind: str = "fact",
             importance: float = 0.6, source: str = "chat",
             tags: list[str] | None = None) -> dict[str, Any] | None:
    text = text.strip()
    if len(text) < 3:
        return None
    with db.connect() as conn:
        dup = conn.execute(
            "select id from memories where lower(text) = lower(?) and archived = 0",
            (text,),
        ).fetchone()
        if dup:
            conn.execute(
                "update memories set importance = max(importance, ?) where id = ?",
                (importance, dup["id"]),
            )
            return {"id": dup["id"], "duplicate": True}
        cur = conn.execute(
            """insert into memories(uid,persona_id,kind,text,summary,importance,source,tags,created_at)
               values(?,?,?,?,?,?,?,?,?)""",
            (db.uid(), persona_id, kind, text, text[:160], importance, source,
             json.dumps(tags or [], ensure_ascii=False), db.now()),
        )
        return {"id": int(cur.lastrowid), "duplicate": False}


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
        if remember(persona_id, text, kind, max(0.0, min(1.0, importance)), source):
            n += 1
    return n


def recall(query: str, persona_id: str | None = None, limit: int = 8) -> list[dict[str, Any]]:
    toks = _tokens(query)[:12]
    rows: list[Any] = []
    with db.connect() as conn:
        if toks:
            match = " OR ".join(f'"{t}"*' for t in toks)
            try:
                rows = conn.execute(
                    """select m.id, m.text, m.summary, m.kind, m.importance, m.created_at,
                              bm25(memories_fts) as rank
                       from memories_fts f join memories m on m.id = f.rowid
                       where memories_fts match ? and m.archived = 0
                         and (? is null or m.persona_id is ? or m.persona_id = ?)
                       order by rank, m.importance desc limit ?""",
                    (match, persona_id, persona_id, persona_id, limit),
                ).fetchall()
            except Exception:
                rows = []
        if not rows and toks:
            like = "%" + toks[0] + "%"
            rows = conn.execute(
                """select id, text, summary, kind, importance, created_at, 0 as rank
                   from memories where archived = 0 and (text like ? or summary like ?)
                   and (? is null or persona_id is ? or persona_id = ?)
                   order by importance desc, id desc limit ?""",
                (like, like, persona_id, persona_id, persona_id, limit),
            ).fetchall()
        if rows:
            ids = [r["id"] for r in rows]
            conn.executemany(
                "update memories set use_count = use_count + 1, last_used_at = ? where id = ?",
                [(db.now(), i) for i in ids],
            )
    return [dict(r) for r in rows]


def context(persona_id: str, query: str = "", limit: int = 8) -> str:
    with db.connect() as conn:
        top = conn.execute(
            """select text, kind, importance from memories
               where archived = 0 and (persona_id is ? or persona_id = ?)
               order by importance desc, use_count desc, id desc limit 5""",
            (persona_id, persona_id),
        ).fetchall()
        due = conn.execute(
            "select text, due_at from intentions where status='open' order by coalesce(due_at, created_at) limit 5"
        ).fetchall()
    parts: list[str] = []
    if top:
        parts.append("What you remember about them:\n" + "\n".join(
            f"- {r['text']} ({r['kind']}, importance {r['importance']:.1f})" for r in top
        ))
    relevant = recall(query, persona_id, limit) if query else []
    if relevant:
        parts.append("Relevant memories right now:\n" + "\n".join(
            f"- {r['text']}" for r in relevant
        ))
    if due:
        parts.append("Open promises / follow-ups:\n" + "\n".join(
            f"- {r['text']}" + (f" (due {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['due_at']))})" if r['due_at'] else "")
            for r in due
        ))
    return "\n\n".join(parts)


def list_memories(persona_id: str | None = None, query: str = "", limit: int = 100) -> list[dict[str, Any]]:
    if query.strip():
        return recall(query, persona_id, limit)
    with db.connect() as conn:
        rows = conn.execute(
            """select id, text, summary, kind, importance, source, created_at, use_count, archived
               from memories where (? is null or persona_id is ? or persona_id = ?)
               order by archived, importance desc, id desc limit ?""",
            (persona_id, persona_id, persona_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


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
        return {
            "turns": n("select count(*) from turns"),
            "memories": n("select count(*) from memories where archived = 0"),
            "sessions": n("select count(*) from sessions"),
            "intentions": n("select count(*) from intentions where status='open'"),
            "personas": n("select count(*) from personas"),
        }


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
            facts.append({"text": text, "kind": "fact", "importance": 0.7})
        elif len(text) > 40:
            facts.append({"text": text[:400], "kind": "note", "importance": 0.45})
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
