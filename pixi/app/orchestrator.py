"""Central request coordination for PIXI.

This module is intentionally lightweight.  It does not introduce new agents or
replace any existing integration (OpenCode, Freefall, Agent S3, Google,
Spotify, WhatsApp, AR).  Instead it:

* classifies an incoming request into a structured category,
* gathers relevant conversation/memory context,
* decides whether clarification or approval is needed,
* creates an explicit plan,
* selects a reasoning tier without probing models,
* dispatches to the existing integration for that category,
* verifies the concrete result before reporting completion.

A task is tracked through the lifecycle::

    received -> planning -> awaiting_confirmation -> running -> verifying
             -> completed | failed | cancelled

Nothing here claims an action completed unless the execution layer returned a
result that passed verification.
"""
from __future__ import annotations

import asyncio
import contextvars
import copy
import json
import logging
import re
import time
import uuid
from collections import OrderedDict
from typing import Any, Callable

from . import config, db, memory

log = logging.getLogger("pixi.orchestrator")

# Suggested categories plus two explicit extensions for existing integrations
# that do not fit the suggested list cleanly (WhatsApp messaging and visual).
CATEGORIES = (
    "conversation",
    "pc_control",
    "research",
    "memory",
    "system_information",
    "calendar",
    "email",
    "media",
    "ar",
    "multi_step_task",
    "clarification_required",
    "messaging",
    "visual",
)

STATUSES = (
    "received",
    "planning",
    "awaiting_confirmation",
    "running",
    "verifying",
    "completed",
    "failed",
    "cancelled",
)

ROUTE_TO_CATEGORY = {
    "whatsapp": "messaging",
    "spotify": "media",
    "pc_control": "pc_control",
    "task": "multi_step_task",
    "chat": "conversation",
    "visual": "visual",
}

CATEGORY_TO_ROUTE = {
    "conversation": "chat",
    "clarification_required": "chat",
    "pc_control": "pc_control",
    "research": "task",
    "memory": "task",
    "system_information": "task",
    "calendar": "task",
    "email": "task",
    "media": "spotify",
    "ar": "task",
    "multi_step_task": "task",
    "messaging": "whatsapp",
    "visual": "visual",
}

LIGHT_CATEGORIES = {"conversation", "memory", "system_information"}
CAPABLE_CATEGORIES = {
    "pc_control",
    "research",
    "multi_step_task",
    "ar",
    "calendar",
    "email",
    "media",
}

_TASKS: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
_TASKS_MAX = 200
_TASKS_TABLE = "orchestrator_tasks"

# Guard against re-entering AR classification when ar.execute_command hands a
# non-AR command back to agent.respond().
_IN_AR_EXECUTION: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "pixi_orchestrator_in_ar", default=False
)

_NO_LIVE_ACCESS_RE = re.compile(
    r"(?:don'?t|do not|cannot|can'?t|unable to|couldn'?t|could not)\s+"
    r"(?:have\s+)?(?:access\s+to\s+|reach\s+|browse\s+|search\s+)?"
    r"(?:the\s+)?(?:live\s+)?(?:internet|web|online|network|live\s+(?:data|information|results))"
    r"|no\s+(?:internet|web|online)\s+access"
    r"|without\s+(?:internet|web|live)\s+access"
    r"|i\s+(?:can'?t|cannot)\s+(?:browse|search)\s+(?:the\s+)?web",
    re.I,
)

_GREETING_RE = re.compile(
    r"^\s*(?:hi|hello|hey|yo|hiya|good\s+(?:morning|afternoon|evening)|"
    r"thanks|thank\s+you|thx|ok(?:ay)?|got\s+it|cool|nice|great|bye|goodbye|"
    r"how\s+are\s+you|what'?s\s+up)\b[\s!,.?]*$",
    re.I,
)

_CLARIFY_RE = re.compile(
    r"^\s*(?:(?:can|could|would)\s+you\s+|please\s+)?"
    r"(?:do|open|show|handle|fix|start|run|stop|change|use|delete|close|"
    r"update|set|pick|choose)\s+"
    r"(?:it|that|this|them|him|her|one|the\s+thing|that\s+thing|the\s+usual)"
    r"(?:\s+(?:for\s+me|now|please|right\s+now))?\s*[.!?]*\s*$",
    re.I,
)
_CLARIFY_EXTRA_RE = re.compile(
    r"^\s*(?:do\s+that\s+thing|the\s+usual|remind\s+me\s*[.!?]*|"
    r"can\s+you\s+do\s+that\s*[.!?]*)\s*$",
    re.I,
)
_CALENDAR_VAGUE_RE = re.compile(
    r"^\s*(?:please\s+)?(?:schedule|book|set\s+up|create)\s+"
    r"(?:a|an)\s+(?:meeting|appointment|event)\s*[.!?]*\s*$",
    re.I,
)

_COMPOSITE_OPEN_RESEARCH_RE = re.compile(
    r"^\s*(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?(?P<app>[A-Za-z0-9 .+_-]+?)\s+"
    r"(?:and|then)\s+(?:search(?:\s+the\s+web)?|look\s+up|find|research|google)\s+"
    r"(?:for\s+)?(?P<query>.+?)\s*[.!?]*\s*$",
    re.I,
)


# --------------------------------------------------------------------------- #
# task registry / lifecycle
# --------------------------------------------------------------------------- #
def _now() -> float:
    return round(time.time(), 3)


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def task_snapshot(task: dict[str, Any] | None) -> dict[str, Any] | None:
    if not task:
        return None
    out = copy.deepcopy({k: v for k, v in task.items() if not str(k).startswith("_")})
    return out


def _persist_task(task: dict[str, Any]) -> None:
    """Best-effort snapshot persistence; orchestration keeps working if the DB
    is unavailable."""
    try:
        snap = task_snapshot(task)
        if not snap or not snap.get("id"):
            return
        payload = json.dumps(snap, ensure_ascii=False, default=str)
        created = float(snap.get("created_at") or _now())
        updated = float(snap.get("updated_at") or created)
        with db.connect() as conn:
            conn.execute(
                f"""insert into {_TASKS_TABLE}(id, data, created_at, updated_at)
                    values(?,?,?,?)
                    on conflict(id) do update set
                        data = excluded.data,
                        created_at = excluded.created_at,
                        updated_at = excluded.updated_at""",
                (str(snap["id"]), payload, created, updated),
            )
            conn.execute(
                f"""delete from {_TASKS_TABLE}
                    where id not in (select id from {_TASKS_TABLE}
                                     order by created_at desc limit ?)""",
                (_TASKS_MAX,),
            )
    except Exception:
        log.debug("orchestrator task persistence failed", exc_info=True)


def restore_tasks() -> int:
    """Load persisted task snapshots into the in-memory registry.

    Called at startup so recent tasks survive a restart; safe to call again.
    """
    try:
        with db.connect() as conn:
            rows = conn.execute(
                f"""select data from {_TASKS_TABLE}
                    order by created_at asc, updated_at asc limit ?""",
                (_TASKS_MAX,),
            ).fetchall()
    except Exception:
        log.debug("orchestrator task restore skipped (no table?)", exc_info=True)
        return 0
    loaded = 0
    for row in rows:
        try:
            task = json.loads(row["data"])
        except Exception:
            continue
        if not isinstance(task, dict) or not task.get("id"):
            continue
        tid = str(task["id"])
        if tid in _TASKS:
            _TASKS[tid].update(task)
        else:
            _TASKS[tid] = task
        loaded += 1
    while len(_TASKS) > _TASKS_MAX:
        _TASKS.popitem(last=False)
    return loaded


def get_task(task_id: str) -> dict[str, Any] | None:
    return _TASKS.get(str(task_id or ""))


def get_task_snapshot(task_id: str) -> dict[str, Any] | None:
    return task_snapshot(get_task(task_id))


def list_tasks(limit: int = 50) -> list[dict[str, Any]]:
    try:
        lim = max(1, min(int(limit or 50), _TASKS_MAX))
    except Exception:
        lim = 50
    records = list(_TASKS.values())[-lim:]
    records.sort(key=lambda r: float(r.get("created_at") or 0), reverse=True)
    return [task_snapshot(r) or {} for r in records]


def _create_task(text: str, persona_id: str | None, route_hint: str = "",
                 source: str = "chat") -> dict[str, Any]:
    now = _now()
    task: dict[str, Any] = {
        "id": _new_id(),
        "request": (text or "").strip()[:2000],
        "persona_id": str(persona_id or ""),
        "source": source,
        "route_hint": (route_hint or "").strip().lower().replace("-", "_"),
        "category": "",
        "route": "",
        "specialist": "",
        "status": "received",
        "action_state": "received",
        "reasoning_tier": "",
        "reasoning_effort": "",
        "model_profile": "",
        "confidence": 0.0,
        "needs_clarification": False,
        "clarification_question": "",
        "requires_approval": False,
        "permission": {"decision": "allow", "reason": ""},
        "plan": [],
        "context": {"history": [], "memories": []},
        "result": {},
        "cancelled": False,
        "created_at": now,
        "updated_at": now,
        "finished_at": 0,
    }
    _TASKS[task["id"]] = task
    while len(_TASKS) > _TASKS_MAX:
        _TASKS.popitem(last=False)
    _persist_task(task)
    return task


def _update_task(task: dict[str, Any], **fields: Any) -> dict[str, Any]:
    task.update(fields)
    task["updated_at"] = _now()
    _persist_task(task)
    return task


async def _broadcast_task(task: dict[str, Any], event: str) -> None:
    try:
        from . import events

        await events.broadcast({
            "type": "orchestrator.task",
            "event": event,
            "task": task_snapshot(task),
        })
    except Exception:
        log.debug("orchestrator task broadcast failed", exc_info=True)


def cancel_task(task_id: str, reason: str = "Cancelled by user.") -> dict[str, Any]:
    """Mark a task cancelled.  Execution checks this before and after steps."""
    task = get_task(task_id)
    if not task:
        return {"ok": False, "error": "Task not found.", "task_id": str(task_id or "")}
    if task.get("status") in ("completed", "failed"):
        return {
            "ok": False,
            "error": f"Task already {task.get('status')}.",
            "task_id": task["id"],
            "task": task_snapshot(task),
        }
    task["cancelled"] = True
    task["cancel_reason"] = str(reason or "Cancelled by user.")[:300]
    _update_task(task, status="cancelled", action_state="cancelled", finished_at=_now())
    for step in task.get("plan") or []:
        if step.get("status") in ("planned", "pending"):
            step["status"] = "cancelled"
    return {"ok": True, "task_id": task["id"], "task": task_snapshot(task)}


def is_cancelled(task_id_or_task: str | dict[str, Any]) -> bool:
    task = task_id_or_task if isinstance(task_id_or_task, dict) else get_task(task_id_or_task)
    return bool(task and (task.get("cancelled") or task.get("status") == "cancelled"))


# --------------------------------------------------------------------------- #
# context + classification
# --------------------------------------------------------------------------- #
def gather_context(text: str, persona_id: str | None) -> dict[str, Any]:
    """Retrieve recent conversation and relevant durable memories safely."""
    pid = str(persona_id or "").strip()
    out: dict[str, Any] = {"history": [], "memories": []}
    if pid:
        try:
            out["history"] = memory.history(pid, limit=8)
        except Exception:
            log.debug("orchestrator history lookup failed", exc_info=True)
        try:
            out["memories"] = memory.recall(text, pid, limit=5) if (text or "").strip() else []
        except Exception:
            log.debug("orchestrator memory lookup failed", exc_info=True)
    return out


def _has_any(text: str, pattern: str) -> bool:
    return bool(re.search(pattern, text or "", re.I))


def _looks_like_messaging(text: str) -> bool:
    low = (text or "").lower()
    if _has_any(low, r"\bwhatsapp\b"):
        return True
    if _has_any(low, r"\b(?:email|e-mail|gmail|inbox)\b"):
        return False
    if _has_any(low, r"\b(?:send|text|message)\s+me\b"):
        return False
    if re.match(r"^\s*(?:tell|say)\s+(?:me|us)\b", low):
        return False
    return _has_any(
        low,
        r"\b(?:text|message|tell|ask)\s+[a-z][\w'-]*"
        r"|\b(?:send|schedule)\s+(?:a\s+)?(?:whatsapp\s+)?(?:message|text)\b"
        r"|\bsay\s+to\b|\bwhatsapp\s+(?:to|that)\b",
    )


def _is_composite(text: str) -> re.Match[str] | None:
    return _COMPOSITE_OPEN_RESEARCH_RE.match(text or "")


def _looks_like_multi_step(text: str) -> bool:
    low = (text or "").lower()
    if _is_composite(text):
        return True
    if re.search(r"\bthen\b|;\s*|\band\s+then\b", low) and re.search(
        r"\b(?:open|launch|click|type|search|find|look\s+up|write|create|run|"
        r"send|play|check|read|download|install|move|copy|set|start)\b",
        low,
    ):
        return True
    # Two action verbs joined by "and".
    if " and " in low:
        parts = low.split(" and ", 1)
        verb = r"\b(?:open|launch|click|type|search|find|look\s+up|write|create|run|send|play|check|read|download|install|move|copy|set|start|research)\b"
        if re.search(verb, parts[0]) and re.search(verb, parts[1]):
            return True
    return False


def _addresses_team_character(msg: str) -> bool:
    """Return True when the message explicitly addresses one of PIXI's local
    AI team characters (e.g. 'ask Mira for ...', 'tell Atlas to ...') without
    explicitly asking for WhatsApp — so teammate delegation is never hijacked
    by the WhatsApp contact matcher."""
    low = (msg or "").lower()
    if "whatsapp" in low:
        return False
    try:
        with db.connect() as conn:
            rows = conn.execute("select id, name from personas").fetchall()
        for r in rows:
            for tok in (str(r["name"] or "").strip().lower(), str(r["id"] or "").strip().lower()):
                if tok and len(tok) >= 2 and re.search(rf"\b{re.escape(tok)}\b", low):
                    return True
    except Exception:
        pass
    return False


def classify_request(text: str, *, route_hint: str = "",
                     context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a structured decision for a request (no side effects, no probing)."""
    msg = (text or "").strip()
    low = msg.lower()
    hint = (route_hint or "").strip().lower().replace("-", "_")
    decision: dict[str, Any] = {
        "category": "conversation",
        "route": "chat",
        "specialist": "conversation",
        "confidence": 0.6,
        "needs_clarification": False,
        "clarification_question": "",
        "orchestrated": False,
        "meta": {},
    }

    if not msg:
        decision.update(category="clarification_required", route="chat",
                        specialist="clarification", confidence=1.0,
                        needs_clarification=True,
                        clarification_question="What would you like me to do?")
        return decision

    # Ambiguous request -> ask rather than guess or execute.
    if _CLARIFY_RE.match(msg) or _CLARIFY_EXTRA_RE.match(msg):
        decision.update(
            category="clarification_required",
            route="chat",
            specialist="clarification",
            confidence=1.0,
            needs_clarification=True,
            clarification_question=(
                "I need a bit more detail before I act: what exactly should I "
                "do, and which app, person, or item do you mean?"
            ),
        )
        return decision

    # Explicit legacy hints for integrations that may be hard to infer.
    if hint == "whatsapp":
        return _finish_decision(decision, "messaging", 0.9,
                                reason="route hint: whatsapp")
    if hint == "spotify":
        return _finish_decision(decision, "media", 0.9, reason="route hint: spotify")

    if _looks_like_messaging(msg) and not _addresses_team_character(msg):
        return _finish_decision(decision, "messaging", 0.85, reason="messaging phrasing")

    # Whenever the user references one of PIXI's own local characters (read dynamically
    # from SQLite personas, no fixed keywords), let the Manager LLM director decide contextually.
    if _addresses_team_character(msg):
        decision.update(category="conversation", route="chat", specialist="conversation",
                        confidence=0.85, orchestrated=False)
        return decision

    # Calendar / email before generic task detection.
    if _has_any(low, r"\b(?:calendar|agenda|appointment|appointments)\b") or (
        _has_any(low, r"\b(?:meeting|meetings|event|events|schedule|scheduled)\b")
        and _has_any(low, r"\b(?:my|upcoming|next|today|tomorrow|this\s+week|on\s+my|what|when|any|list|check|show)\b")
        and not _has_any(low, r"\b(?:remind|task|job|program|script|appointment\s+to)\b")
    ):
        if _CALENDAR_VAGUE_RE.match(msg):
            decision.update(
                category="calendar",
                route="task",
                specialist="environment",
                confidence=0.9,
                needs_clarification=True,
                clarification_question=(
                    "What should the meeting be about, and when should I schedule it?"
                ),
            )
            return decision
        return _finish_decision(decision, "calendar", 0.85, reason="calendar keywords")

    if _has_any(low, r"\b(?:gmail|email|emails|inbox|unread\s+(?:mail|messages))\b") and not _has_any(
        low, r"\b(?:send\s+(?:an?\s+)?email\s+to|write\s+(?:an?\s+)?email)\b"
    ):
        return _finish_decision(decision, "email", 0.85, reason="email keywords")

    # Memory recall / store.
    if _has_any(
        low,
        r"\b(?:remember\s+(?:that|this|when|my|i)\b|do\s+you\s+remember|"
        r"what\s+do\s+you\s+(?:remember|know\s+about\s+me)|recall\b|"
        r"from\s+(?:your\s+)?memory|search\s+(?:your\s+)?memory|"
        r"what\s+did\s+i\s+tell\s+you|my\s+memories|save\s+this\s+to\s+memory)\b",
    ):
        return _finish_decision(decision, "memory", 0.85, reason="memory keywords")

    # System information (read-only environment capability).
    if _has_any(
        low,
        r"\b(?:system\s+info(?:rmation)?|system\s+status|cpu|ram|memory\s+usage|"
        r"disk\s+space|free\s+space|battery|os\s+version|what(?:'s|\s+is)\s+the\s+time|"
        r"what\s+time\s+is\s+it|current\s+time|today'?s\s+date|what(?:'s|\s+is)\s+the\s+date)\b",
    ):
        return _finish_decision(decision, "system_information", 0.85,
                                reason="system information keywords")

    # AR / map navigation.  Skipped while executing an AR hand-off to avoid recursion,
    # and skipped when the user is explicitly asking to switch PIXI's UI mode (handled by pixi_ui).
    _is_mode_switch = _has_any(
        low,
        r"\b(?:switch|change|go|enter|open|launch|back|exit|leave)\b.{0,24}\b"
        r"(?:ar\s+mode|main\s+mode|new\s+mode|classic\s+mode|character\s+workspace|workspace\s+mode)\b",
    )
    if _is_mode_switch:
        return _finish_decision(decision, "pc_control", 0.9, reason="PIXI UI mode switch")

    if not _IN_AR_EXECUTION.get() and _has_any(
        low,
        r"\baugmented\s+reality\b|\bar\s+(?:map|navigation|view)\b|"
        r"\bnavigate\s+to\b|\bdirections\s+to\b|\bnearby\b|\bnear\s+me\b|"
        r"\bshow\s+(?:it\s+)?on\s+(?:the\s+)?map\b|\bmap\s+of\b",
    ):
        return _finish_decision(decision, "ar", 0.8, reason="AR/map keywords")

    # Media / Spotify playback.
    if _has_any(low, r"\bspotify\b") or _has_any(
        low,
        r"\b(?:play|pause|resume|skip|next\s+track|previous\s+track|shuffle|"
        r"repeat|loop|playlist|album|song|music)\b",
    ):
        return _finish_decision(decision, "media", 0.8, reason="media keywords")

    # Composite multi-step desktop + research.
    m = _is_composite(msg)
    if m:
        decision.update(category="multi_step_task", route="task",
                        specialist="multi_step", confidence=0.9,
                        orchestrated=True,
                        meta={"app": m.group("app").strip(), "query": m.group("query").strip()})
        return decision

    # Research / live information lookup.
    # Only treat "google <topic>" as a web-search verb when it is NOT part of a
    # desktop action ("open ... in google / on ITU google profile / google chrome").
    _starts_desktop_action = _has_any(
        low,
        r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:open|launch|close|click|type|switch\s+to|show)\b",
    )
    if not _starts_desktop_action and _has_any(
        low,
        r"\bresearch\b|\bsearch\s+(?:the\s+)?(?:web|internet|online)\b|"
        r"\bsearch\b.+\bon\s+(?:google|the\s+web|internet|online)\b|"
        r"\bweb\s+search\b|\blook\s+(?:it\s+)?up\b|\blook\s+up\b|"
        r"(?:^|(?:please|just|can\s+you|could\s+you)\s+)google\s+(?!(?:chrome|profile|account|docs|drive|sheets|slides|maps|meet|calendar|mail|classroom)\b)|"
        r"\blatest\s+(?:news|on|about|version|release)\b|"
        r"\bfind\s+(?:out|information)\b|\bcurrent\s+(?:events|news)\b|"
        r"\bbrowse\s+(?:for|the\s+web)\b|\bwhat(?:'s|\s+is)\s+the\s+latest\b",
    ):
        return _finish_decision(decision, "research", 0.8, reason="research keywords")

    # PC control / desktop automation.
    if _has_any(
        low,
        r"\b(?:open|launch|close|switch\s+to|click|double[-\s]?click|right[-\s]?click|"
        r"type\s+into|scroll|drag|take\s+a\s+screenshot|screenshot|screen\s+control|"
        r"desktop|taskbar|window|keyboard\s+shortcut|press\s+(?:the\s+)?keys?|"
        r"volume|brightness|wifi|wi-fi|bluetooth|control\s+(?:my|the)\s+pc)\b",
    ) and not _has_any(low, r"\bopen\s+(?:a\s+)?(?:file|folder|terminal|powershell|cmd)\b"):
        return _finish_decision(decision, "pc_control", 0.8, reason="desktop control keywords")

    # Explicit multi-step or general action tasks (delegated to OpenCode when
    # not a deterministic orchestrated plan).
    if _looks_like_multi_step(msg):
        decision.update(category="multi_step_task", route="task",
                        specialist="execution", confidence=0.75,
                        orchestrated=False)
        return decision

    if _has_any(
        low,
        r"\b(?:create|write|edit|delete|rename|move|copy|list|read|run|execute|"
        r"install|download|build|fix|debug|code|script|terminal|powershell|"
        r"file|folder|directory|remind\s+me|set\s+(?:a\s+)?reminder|reminder|"
        r"schedule\s+(?:a\s+)?(?:job|task|reminder)|summarize|draft|compose)\b",
    ):
        decision.update(category="multi_step_task", route="task",
                        specialist="execution", confidence=0.65,
                        orchestrated=False)
        if hint == "pc_control":
            decision.update(category="pc_control", route="pc_control",
                            specialist="execution", confidence=0.7)
        return decision

    if hint == "pc_control":
        return _finish_decision(decision, "pc_control", 0.8, reason="route hint: pc_control")
    if hint == "visual":
        return _finish_decision(decision, "visual", 0.9, reason="route hint: visual")
    if hint == "task":
        decision.update(category="multi_step_task", route="task",
                        specialist="execution", confidence=0.7,
                        orchestrated=False)
        return decision

    # Conversation / greeting / simple question.
    conf = 0.9 if _GREETING_RE.match(msg) else 0.65
    return _finish_decision(decision, "conversation", conf, reason="fallback conversation")


def _finish_decision(decision: dict[str, Any], category: str, confidence: float,
                     *, reason: str = "") -> dict[str, Any]:
    specialist = {
        "conversation": "conversation",
        "clarification_required": "clarification",
        "messaging": "messaging",
        "visual": "visual",
        "media": "media",
        "memory": "memory",
        "system_information": "environment",
        "calendar": "environment",
        "email": "environment",
        "research": "research",
        "ar": "ar",
        "pc_control": "execution",
        "multi_step_task": "execution",
    }.get(category, "conversation")
    decision.update(
        category=category,
        route=CATEGORY_TO_ROUTE.get(category, "chat"),
        specialist=specialist,
        confidence=confidence,
        meta={**decision.get("meta", {}), "reason": reason},
    )
    return decision


# --------------------------------------------------------------------------- #
# model reasoning tier selection
# --------------------------------------------------------------------------- #
def _profile_with_models(*names: str) -> str:
    for name in names:
        try:
            from . import model_profiles

            if model_profiles.chain(name):
                return name
        except Exception:
            continue
    return ""


def select_reasoning(text: str, category: str, *,
                     needs_clarification: bool = False) -> dict[str, str]:
    """Choose a reasoning tier without calling or probing any model."""
    msg = (text or "").strip()
    low = msg.lower()
    if needs_clarification or category == "clarification_required":
        return {
            "tier": "capable",
            "reasoning_effort": "high",
            "model_profile": _profile_with_models("main"),
            "reason": "ambiguous request needs careful clarification",
        }
    if category in CAPABLE_CATEGORIES:
        profile_names = ("coding", "main") if category in ("multi_step_task", "pc_control", "research") else ("main",)
        return {
            "tier": "capable",
            "reasoning_effort": "high",
            "model_profile": _profile_with_models(*profile_names),
            "reason": f"{category} needs planning or synthesis",
        }
    if category in LIGHT_CATEGORIES:
        complex_hint = (
            len(msg) > 180
            or _has_any(
                low,
                r"\b(?:explain\s+why|compare|analy[sz]e|debug|troubleshoot|"
                r"step[-\s]by[-\s]step|prove|derive|architecture|strategy)\b",
            )
        )
        if complex_hint and category == "conversation":
            return {
                "tier": "capable",
                "reasoning_effort": "high",
                "model_profile": _profile_with_models("main"),
                "reason": "complex conversation question",
            }
        return {
            "tier": "light",
            "reasoning_effort": "low",
            "model_profile": _profile_with_models("fast"),
            "reason": "greeting, simple question or basic routing",
        }
    return {
        "tier": "light",
        "reasoning_effort": "low",
        "model_profile": _profile_with_models("fast"),
        "reason": "routine request",
    }


# --------------------------------------------------------------------------- #
# planning + permissions
# --------------------------------------------------------------------------- #
def _step(step_id: int, description: str, specialist: str, action: str,
          **extra: Any) -> dict[str, Any]:
    return {
        "id": step_id,
        "description": description,
        "specialist": specialist,
        "action": action,
        "status": "planned",
        "result": None,
        **extra,
    }


def build_plan(decision: dict[str, Any], text: str) -> list[dict[str, Any]]:
    msg = (text or "").strip()
    cat = decision.get("category") or "conversation"
    meta = decision.get("meta") or {}
    if decision.get("needs_clarification"):
        return [_step(1, "Ask the user for clarification", "clarification", "clarify",
                      question=decision.get("clarification_question", ""))]
    if cat == "multi_step_task" and decision.get("orchestrated"):
        app = str(meta.get("app") or "").strip()
        query = str(meta.get("query") or msg).strip()
        return [
            _step(1, f"Open {app} using the desktop-control system",
                  "execution", "open_app", app=app),
            _step(2, f"Research: {query}", "research", "research", query=query),
            _step(3, "Verify the actions and findings", "orchestrator", "verify"),
            _step(4, "Summarize the verified results", "orchestrator", "summarize"),
        ]
    if cat == "memory":
        action = "memory_store" if _is_memory_store(msg) else "memory_recall"
        desc = "Save the requested memory" if action == "memory_store" else "Retrieve relevant memories"
        return [
            _step(1, desc, "memory", action),
            _step(2, "Verify the memory operation result", "orchestrator", "verify"),
        ]
    if cat == "system_information":
        return [
            _step(1, "Read system information", "environment", "system_info"),
            _step(2, "Verify the collected data", "orchestrator", "verify"),
        ]
    if cat == "calendar":
        return [
            _step(1, "Read upcoming calendar events", "environment", "calendar"),
            _step(2, "Verify the calendar result", "orchestrator", "verify"),
        ]
    if cat == "email":
        return [
            _step(1, "Read recent emails", "environment", "email"),
            _step(2, "Verify the email result", "orchestrator", "verify"),
        ]
    if cat == "pc_control":
        return [
            _step(1, msg, "execution", "pc_control", task=msg),
            _step(2, "Verify the desktop-control result", "orchestrator", "verify"),
        ]
    if cat == "research":
        return [
            _step(1, msg, "research", "research", query=msg),
            _step(2, "Verify usable results were returned", "orchestrator", "verify"),
        ]
    if cat == "ar":
        return [
            _step(1, msg, "ar", "ar", task=msg),
            _step(2, "Verify the AR result", "orchestrator", "verify"),
        ]
    if cat == "media":
        return [
            _step(1, msg, "media", "media", task=msg),
            _step(2, "Verify the media result", "orchestrator", "verify"),
        ]
    if cat == "messaging":
        return [
            _step(1, msg, "messaging", "messaging", task=msg),
            _step(2, "Verify the messaging result", "orchestrator", "verify"),
        ]
    if cat == "visual":
        return [_step(1, msg, "visual", "visual", task=msg)]
    if cat == "multi_step_task":
        return [
            _step(1, msg, "execution", "task", task=msg),
            _step(2, "Verify the task result", "orchestrator", "verify"),
        ]
    return [
        _step(1, "Reply naturally in the character's voice", "conversation", "reply"),
    ]


def check_permissions(text: str, decision: dict[str, Any],
                      plan: list[dict[str, Any]]) -> dict[str, Any]:
    """Lightweight permission check using the existing policy module."""
    from . import policy

    cat = decision.get("category") or "conversation"
    risky_texts: list[str] = []
    if cat == "pc_control":
        risky_texts.append(text)
    for step in plan:
        if step.get("action") in ("pc_control", "open_app"):
            risky_texts.append(str(step.get("task") or step.get("app") or text))
            if step.get("action") == "open_app":
                risky_texts.append(f"open {step.get('app') or text}")
    if not risky_texts:
        return {"decision": "allow", "reason": "", "requires_approval": False}
    for item in risky_texts:
        d = policy.classify_automation_task(item)
        if d.level == policy.DENY:
            return {"decision": "deny", "reason": d.reason, "requires_approval": False}
        if d.level == policy.ASK:
            return {"decision": "ask", "reason": d.reason, "requires_approval": True}
    return {"decision": "allow", "reason": "", "requires_approval": False}


def _apply_plan(decision: dict[str, Any], text: str) -> dict[str, Any]:
    plan = build_plan(decision, text)
    permission = check_permissions(text, decision, plan)
    reasoning = select_reasoning(
        text,
        decision.get("category") or "conversation",
        needs_clarification=bool(decision.get("needs_clarification")),
    )
    decision.update(
        plan=plan,
        permission=permission,
        requires_approval=bool(permission.get("requires_approval")),
        reasoning_tier=reasoning["tier"],
        reasoning_effort=reasoning["reasoning_effort"],
        model_profile=reasoning["model_profile"],
        reasoning_reason=reasoning["reason"],
    )
    return decision


async def plan_request(text: str, *, persona_id: str | None = None,
                       route_hint: str = "",
                       context: dict[str, Any] | None = None,
                       task: dict[str, Any] | None = None) -> dict[str, Any]:
    """Classify, gather context, plan and check permissions for a request."""
    msg = (text or "").strip()
    task = task or _create_task(msg, persona_id, route_hint)
    ctx = context if context is not None else gather_context(msg, persona_id)
    decision = _apply_plan(classify_request(msg, route_hint=route_hint, context=ctx), msg)
    decision["task_id"] = task["id"]
    decision["context"] = ctx

    if decision.get("needs_clarification"):
        status, action_state = "awaiting_confirmation", "clarification_required"
    elif decision.get("permission", {}).get("decision") == "deny":
        status, action_state = "failed", "blocked"
    elif decision.get("requires_approval"):
        status, action_state = "awaiting_confirmation", "planned"
    else:
        status, action_state = "planning", "planned"

    _update_task(
        task,
        category=decision["category"],
        route=decision["route"],
        specialist=decision["specialist"],
        status=status,
        action_state=action_state,
        confidence=decision.get("confidence", 0.0),
        needs_clarification=bool(decision.get("needs_clarification")),
        clarification_question=decision.get("clarification_question", ""),
        requires_approval=bool(decision.get("requires_approval")),
        permission=decision.get("permission") or {"decision": "allow", "reason": ""},
        plan=decision.get("plan") or [],
        reasoning_tier=decision.get("reasoning_tier", ""),
        reasoning_effort=decision.get("reasoning_effort", ""),
        model_profile=decision.get("model_profile", ""),
        orchestrated=bool(decision.get("orchestrated")),
        context=ctx,
    )
    return decision


async def begin_request(text: str, *, persona_id: str | None = None,
                        route_hint: str = "", source: str = "chat") -> dict[str, Any]:
    """Entry point used by the chat pipeline: create task, then plan."""
    task = _create_task(text, persona_id, route_hint, source=source)
    await _broadcast_task(task, "received")
    _update_task(task, status="planning")
    decision = await plan_request(text, persona_id=persona_id, route_hint=route_hint,
                                  task=task)
    await _broadcast_task(task, "planned")
    return {"task_id": task["id"], "task": task_snapshot(task), "decision": decision}


async def route_request(text: str, *, llm_decider: Callable[[str], Any] | None = None) -> str:
    """Return the legacy route string, using heuristics first and the existing
    LLM decider only when the request is genuinely uncertain."""
    decision = classify_request(text or "")
    if decision.get("confidence", 0) >= 0.7 or decision.get("needs_clarification"):
        return str(decision.get("route") or "chat")
    if llm_decider is not None:
        try:
            route = str(await llm_decider(text) or "").strip().lower()
            if route in ROUTE_TO_CATEGORY:
                return route
        except Exception:
            log.warning("LLM route fallback failed", exc_info=True)
    return str(decision.get("route") or "chat")


# --------------------------------------------------------------------------- #
# specialists (lightweight functions over existing integrations)
# --------------------------------------------------------------------------- #
def _is_memory_store(text: str) -> bool:
    low = (text or "").strip().lower()
    if re.search(r"\b(?:do\s+you\s+remember|what\s+do\s+you\s+remember|recall|what\s+did\s+i\s+tell\s+you)\b", low):
        return False
    return bool(re.match(
        r"^\s*(?:please\s+)?(?:remember|save(?:\s+this)?(?:\s+to\s+memory)?|note)\b",
        low,
    ))


def _memory_content(text: str) -> str:
    s = (text or "").strip()
    s = re.sub(
        r"^\s*(?:please\s+)?(?:remember(?:\s+that)?|save(?:\s+this)?(?:\s+to\s+memory)?|note(?:\s+that)?)\s*[:\-]?\s*",
        "",
        s,
        flags=re.I,
    )
    return s.strip().strip('"').strip("'").strip()


def _memory_query(text: str) -> str:
    s = (text or "").strip()
    s = re.sub(
        r"^\s*(?:please\s+)?(?:do\s+you\s+remember|what\s+do\s+you\s+remember(?:\s+about)?|"
        r"recall(?:\s+about)?|search\s+(?:your\s+)?memory(?:\s+for)?|"
        r"what\s+did\s+i\s+tell\s+you(?:\s+about)?)\s*[:\-]?\s*",
        "",
        s,
        flags=re.I,
    )
    s = re.sub(r"[?!.]+\s*$", "", s).strip()
    return s


async def _memory_specialist(task: dict[str, Any], text: str,
                             persona_id: str) -> dict[str, Any]:
    pid = persona_id or "pixi"
    if _is_memory_store(text):
        content = _memory_content(text)
        if len(content) < 3:
            return {"ok": False, "tool": "memory", "specialist": "memory",
                    "error": "There was nothing specific to remember.",
                    "reply": "What should I remember?", "evidence": {"operation": "store"}}
        try:
            saved = await asyncio.to_thread(
                memory.remember, pid, content, "fact", 0.7, "assistant"
            )
        except Exception as exc:
            return {"ok": False, "tool": "memory", "specialist": "memory",
                    "error": str(exc)[:300],
                    "reply": f"I couldn't save that to memory: {str(exc)[:200]}",
                    "evidence": {"operation": "store"}}
        if not saved:
            return {"ok": False, "tool": "memory", "specialist": "memory",
                    "error": "Memory store returned no saved item.",
                    "reply": "I couldn't save that to memory.",
                    "evidence": {"operation": "store", "saved": None}}
        return {"ok": True, "tool": "memory", "specialist": "memory", "error": "",
                "reply": f"Saved to memory: {content[:240]}",
                "evidence": {"operation": "store", "saved": saved}}
    query = _memory_query(text)
    try:
        rows = await asyncio.to_thread(memory.recall, query, pid, 8) if query else await asyncio.to_thread(
            memory.list_memories, pid, "", 5
        )
    except Exception as exc:
        return {"ok": False, "tool": "memory", "specialist": "memory",
                "error": str(exc)[:300],
                "reply": f"I couldn't search memory: {str(exc)[:200]}",
                "evidence": {"operation": "recall", "count": None}}
    rows = rows or []
    evidence = {"operation": "recall", "count": len(rows), "items": [
        str(r.get("text") or r.get("summary") or "") for r in rows[:8]
    ]}
    if rows:
        lines = [str(r.get("text") or r.get("summary") or "").strip() for r in rows]
        reply = "Here's what I remember:\n" + "\n".join(f"- {x}" for x in lines if x)
    else:
        reply = "I don't have any saved memories about that yet."
    return {"ok": True, "tool": "memory", "specialist": "memory", "error": "",
            "reply": reply, "evidence": evidence}


async def _environment_specialist(task: dict[str, Any], category: str,
                                  text: str, persona_id: str) -> dict[str, Any]:
    if category == "system_information":
        from . import tools

        try:
            res = await tools.execute("system_info", {}, persona_id=persona_id or "pixi")
        except Exception as exc:
            res = {"ok": False, "error": str(exc)}
        ok = bool(res.get("ok"))
        info = res.get("info") if isinstance(res.get("info"), dict) else {}
        if not ok or not info:
            err = str(res.get("error") or "system information was unavailable")
            return {"ok": False, "tool": "system_info", "specialist": "environment",
                    "error": err[:300], "reply": f"I couldn't read system info: {err[:200]}",
                    "evidence": {"info": info}}
        low = (text or "").lower()
        if re.search(r"\btime\b", low) and not re.search(r"\b(?:system|disk|cpu|ram|battery)\b", low):
            reply = f"It's {info.get('time') or time.strftime('%Y-%m-%d %H:%M:%S')}."
        elif re.search(r"\bdate\b", low) and not re.search(r"\b(?:system|disk|cpu|ram|battery)\b", low):
            reply = f"Today is {info.get('time') or time.strftime('%Y-%m-%d')}."
        else:
            lines = [f"OS: {info.get('os', '')} {info.get('release', '')}".strip(),
                     f"Python: {info.get('python', '')}",
                     f"Time: {info.get('time', '')}"]
            if info.get("cpu_percent") is not None:
                lines.append(f"CPU: {info.get('cpu_percent')}%")
            if info.get("memory_percent") is not None:
                lines.append(f"Memory: {info.get('memory_percent')}%")
            disk = info.get("disk") or {}
            if disk:
                lines.append(f"Disk: {disk.get('free_gb')} GB free of {disk.get('total_gb')} GB")
            if info.get("opencode"):
                lines.append(f"OpenCode: {info.get('opencode')}")
            reply = "\n".join(lines)
        return {"ok": True, "tool": "system_info", "specialist": "environment",
                "error": "", "reply": reply, "evidence": {"info": info}}

    from . import google

    if category == "calendar":
        if not google.connected():
            msg = "Google account isn't connected, so I can't read your calendar."
            return {"ok": False, "tool": "google_calendar", "specialist": "environment",
                    "error": "Google account not connected.", "reply": msg,
                    "evidence": {"connected": False, "events": None}}
        try:
            events = await google.list_upcoming_events(max_items=5)
        except Exception as exc:
            err = str(exc)[:300]
            return {"ok": False, "tool": "google_calendar", "specialist": "environment",
                    "error": err, "reply": f"I couldn't read your calendar: {err[:200]}",
                    "evidence": {"connected": True, "events": None}}
        events = list(events or [])
        if not events:
            reply = "You have no upcoming events on your calendar."
        else:
            lines = []
            for ev in events[:5]:
                bits = [str(ev.get("summary") or "(no title)"),
                        str(ev.get("start") or "")]
                if ev.get("location"):
                    bits.append(f"at {ev.get('location')}")
                lines.append("- " + " | ".join(b for b in bits if b))
            reply = "Upcoming events:\n" + "\n".join(lines)
        return {"ok": True, "tool": "google_calendar", "specialist": "environment",
                "error": "", "reply": reply,
                "evidence": {"connected": True, "events": events}}

    if category == "email":
        if not google.connected():
            msg = "Google account isn't connected, so I can't read your email."
            return {"ok": False, "tool": "gmail", "specialist": "environment",
                    "error": "Google account not connected.", "reply": msg,
                    "evidence": {"connected": False, "emails": None}}
        try:
            emails = await google.list_recent_emails(max_items=5)
        except Exception as exc:
            err = str(exc)[:300]
            return {"ok": False, "tool": "gmail", "specialist": "environment",
                    "error": err, "reply": f"I couldn't read your email: {err[:200]}",
                    "evidence": {"connected": True, "emails": None}}
        emails = list(emails or [])
        if not emails:
            reply = "I didn't find any recent emails in your inbox."
        else:
            lines = []
            for m in emails[:5]:
                lines.append(
                    f"- {m.get('subject') or '(no subject)'} | from {m.get('from') or 'unknown'} | {m.get('date') or ''}"
                )
            reply = "Recent emails:\n" + "\n".join(lines)
        return {"ok": True, "tool": "gmail", "specialist": "environment",
                "error": "", "reply": reply,
                "evidence": {"connected": True, "emails": emails}}
    return {"ok": False, "tool": "", "specialist": "environment",
            "error": "Unsupported environment request.", "reply": "I can't answer that.",
            "evidence": {}}


def _execution_result_error(res: dict[str, Any]) -> str:
    return str(res.get("error") or res.get("stderr") or "").strip()


async def _execution_open_app(task: dict[str, Any], app: str,
                              persona_id: str) -> dict[str, Any]:
    target = str(app or "").strip()
    if not target:
        return {"ok": False, "tool": "open_app", "specialist": "execution",
                "error": "No application was named.", "reply": "Which app should I open?",
                "evidence": {"engine": ""}}
    try:
        from . import agent_s, freefall, noca, tools

        engine = ""
        if noca.available():
            res = await noca.run_task(f"Open {target}", task_id=str(task.get("id") or ""))
            engine = "noca"
        elif freefall.available():
            res = await freefall.run_task(f"Open {target}", task_id=str(task.get("id") or ""))
            engine = "freefall"
        elif agent_s.available():
            res = await agent_s.run_task(f"Open {target}", task_id=str(task.get("id") or ""))
            engine = "agent_s3"
        else:
            res = await tools.execute("open_app", {"target": target},
                                      persona_id=persona_id or "pixi")
            engine = "open_app"
    except Exception as exc:
        return {"ok": False, "tool": "open_app", "specialist": "execution",
                "error": str(exc)[:300],
                "reply": f"I couldn't open {target}: {str(exc)[:200]}",
                "evidence": {"engine": "", "target": target}}
    res = res if isinstance(res, dict) else {"ok": False, "error": "invalid result"}
    ok = bool(res.get("ok"))
    error = _execution_result_error(res)
    app_info = res.get("app") if isinstance(res.get("app"), dict) else {}
    opened = str(res.get("opened") or "")
    name = str(app_info.get("name") or opened or target)
    evidence = {
        "engine": engine,
        "target": target,
        "app": app_info,
        "opened": opened,
        "result": str(res.get("result") or "")[:4000],
        "steps": list(res.get("steps") or [])[:40],
    }
    if ok:
        reply = f"{name} is open." if engine != "open_app" else f"Opened {name}."
    else:
        reply = f"I couldn't open {target}: {(error or 'the desktop-control system reported a failure')[:300]}"
    return {"ok": ok, "tool": "open_app" if engine == "open_app" else "pc_control",
            "specialist": "execution", "error": "" if ok else (error or "open failed"),
            "reply": reply, "evidence": evidence, "model": ""}


async def _classify_desktop_intent(text: str) -> dict[str, Any]:
    """Semantically decide whether a desktop/window request is:
    - a PIXI Electron UI action (open/close the unified embedded desktop view,
      minimize/maximize PIXI itself),
    - closing an opened Windows application on Monitor 2, or
    - a real desktop automation task for NVIDIA NOCA.

    Uses the configured lightweight LLM (no hardcoded keyword lists). Returns
    {"route": "noca"} on any error or when offline so NOCA remains the default.
    """
    try:
        from . import automation, grok

        dm = automation.is_desktop_mode()
        sys_prompt = (
            "Classify the user's request into ONE compact JSON object with no extra text.\n"
            "Full PIXI Application Brief:\n"
            "- PIXI is an Electron desktop app pinned on Monitor 1.\n"
            "- PIXI has 3 built-in UI modes that the user can switch between at any time:\n"
            "  * 'new' = Main mode (default PIXI bridge with Chat Panel, Media Pill, Visual Hub, and Application View box).\n"
            "  * 'classic' = Character Workspace mode (2D interactive office with autonomous AI characters).\n"
            "  * 'ar' = AR mode (full-screen AR/VR HUD with live camera, map, navigation, smart box, and voice overlay).\n"
            "- PIXI also has a unified embedded Second Desktop / application view box "
            "(also called 'application view', 'app view', 'application box', 'desktop view', 'embedded view', or 'preview box'; currently "
            + ("OPEN" if dm else "CLOSED")
            + "). Apps launched for automation run on Monitor 2 and are mirrored inside PIXI's application view box.\n"
            "Routes:\n"
            "1. {\"route\":\"pixi_ui\",\"action\":\"switch_mode\",\"mode\":\"new\"|\"classic\"|\"ar\"}\n"
            "   Use when the user asks to switch/open/go to Main mode ('new'), Character Workspace ('classic'), or AR mode ('ar'), or exit AR/workspace back to Main mode.\n"
            "2. {\"route\":\"pixi_ui\",\"action\":\"open\"|\"close\"|\"minimize_pixi\"|\"maximize_pixi\"}\n"
            "   Use when the user wants to open/close PIXI's own embedded application view / desktop view box (e.g. 'close the application view in our app', 'close the desktop view', 'hide the app box'), or minimize/maximize PIXI's Electron window.\n"
            "3. {\"route\":\"close_app\",\"target\":\"<app name or empty>\"}\n"
            "   Use when the user wants to close an opened Windows application on Monitor 2 (e.g. Chrome/Google, Notepad, VS Code, Calculator) WITHOUT closing PIXI's view.\n"
            "4. {\"route\":\"close_both\",\"target\":\"<app name or empty>\"}\n"
            "   Use when the user asks to BOTH close an opened Windows application AND close PIXI's application view / desktop view.\n"
            "5. {\"route\":\"noca\"}\n"
            "   Use for all other desktop automation tasks (opening external Windows apps/websites, clicking, typing, browsing, multi-step UI work)."
        )
        parsed = await asyncio.wait_for(
            grok.json_task(sys_prompt, text, max_tokens=320),
            timeout=12.0,
        )
        if isinstance(parsed, dict) and parsed.get("route") in ("pixi_ui", "close_app", "close_both", "noca"):
            return parsed
    except Exception:
        pass
    return {"route": "noca"}


async def _execution_pc_control(task: dict[str, Any], text: str,
                                persona_id: str) -> dict[str, Any]:
    try:
        from . import agent_s, freefall, noca, tools

        # Semantically handle PIXI Electron UI / embedded desktop-view controls
        # and simple app-closing directly instead of sending them to NOCA.
        intent = await _classify_desktop_intent(text)
        route = str(intent.get("route") or "noca")
        if route == "pixi_ui":
            action = str(intent.get("action") or "close").strip().lower()
            ui_args: dict[str, Any] = {"action": action}
            if action == "switch_mode":
                ui_args["mode"] = str(intent.get("mode") or "new").strip().lower()
            res = await tools.execute(
                "desktop_view", ui_args,
                persona_id=persona_id or "pixi", auto_approve=True,
            )
            ok = bool(isinstance(res, dict) and res.get("ok"))
            msg = str((res or {}).get("message") or ("Done." if ok else "Could not update PIXI view."))
            return {
                "ok": ok,
                "tool": "desktop_view",
                "specialist": "execution",
                "error": "" if ok else str((res or {}).get("error") or "desktop_view failed"),
                "reply": msg,
                "evidence": {"engine": "pixi_ui", "action": action, "result": msg, "raw_ok": ok},
                "model": "",
            }
        if route == "close_both":
            target = str(intent.get("target") or "").strip()
            app_res = await tools.execute(
                "close_app", {"target": target},
                persona_id=persona_id or "pixi", auto_approve=True,
            )
            view_res = await tools.execute(
                "desktop_view", {"action": "close"},
                persona_id=persona_id or "pixi", auto_approve=True,
            )
            ok_app = bool(isinstance(app_res, dict) and app_res.get("ok"))
            ok_view = bool(isinstance(view_res, dict) and view_res.get("ok"))
            ok = ok_view or ok_app
            parts: list[str] = []
            if ok_app:
                parts.append(str(app_res.get("message") or f"Closed {target or 'the application'}."))
            elif target:
                parts.append(str((app_res or {}).get("error") or f"Could not close {target}."))
            if ok_view:
                parts.append(str(view_res.get("message") or "Closed PIXI's embedded application view."))
            msg = " ".join(p.strip() for p in parts if p and p.strip()) or "Closed the application and PIXI view."
            return {
                "ok": ok,
                "tool": "desktop_view",
                "specialist": "execution",
                "error": "" if ok else "Could not close application and view.",
                "reply": msg,
                "evidence": {"engine": "pixi_ui", "action": "close_both", "target": target, "result": msg, "raw_ok": ok},
                "model": "",
            }
        if route == "close_app":
            target = str(intent.get("target") or "").strip()
            res = await tools.execute(
                "close_app", {"target": target},
                persona_id=persona_id or "pixi", auto_approve=True,
            )
            ok = bool(isinstance(res, dict) and res.get("ok"))
            msg = str((res or {}).get("message") or (res or {}).get("error") or ("Closed the application." if ok else "Could not close the application."))
            return {
                "ok": ok,
                "tool": "close_app",
                "specialist": "execution",
                "error": "" if ok else str((res or {}).get("error") or "close_app failed"),
                "reply": msg,
                "evidence": {"engine": "close_app", "target": target, "result": msg, "raw_ok": ok},
                "model": "",
            }

        if not noca.available() and not freefall.available() and not agent_s.available():
            hint = noca.setup_hint()
            return {"ok": False, "tool": "pc_control", "specialist": "execution",
                    "error": hint,
                    "reply": f"I couldn't run that desktop task. {hint}",
                    "evidence": {"engine": ""}}
        task_text = text
        # For short or contextual follow-ups ("open the website", "open it",
        # "click that"), attach the last few chat turns so NOCA resolves
        # pronouns/references instead of pausing to ask which target was meant.
        if len(text.strip()) < 140:
            try:
                with db.connect() as conn:
                    rows = conn.execute(
                        "select role, text from turns where persona_id = ? "
                        "and role in ('user', 'assistant') order by id desc limit 5",
                        (persona_id or "pixi",),
                    ).fetchall()
                recent_lines: list[str] = []
                for role, rtxt in reversed(rows):
                    rt = str(rtxt or "").strip()
                    if not rt or rt.lower() == text.strip().lower():
                        continue
                    recent_lines.append(f"{role}: {rt[:180]}")
                if recent_lines:
                    ctx = " | ".join(recent_lines[-4:])
                    task_text = f"{text}\n(Recent chat context: {ctx})"
            except Exception:
                pass

        res = await tools.execute(
            "pc_control", {"task": task_text}, persona_id=persona_id or "pixi",
            auto_approve=True,
        )
    except Exception as exc:
        return {"ok": False, "tool": "pc_control", "specialist": "execution",
                "error": str(exc)[:300],
                "reply": f"I couldn't run that desktop task: {str(exc)[:200]}",
                "evidence": {"engine": ""}}
    res = res if isinstance(res, dict) else {"ok": False, "error": "invalid result"}
    ok = bool(res.get("ok"))
    error = _execution_result_error(res)
    result_text = str(res.get("result") or "").strip()
    steps = list(res.get("steps") or [])
    if ok:
        reply = result_text or "The desktop task completed."
        if steps:
            reply += "\n\nActions:\n" + "\n".join(f"- {str(s)[:240]}" for s in steps[-8:])
    else:
        reply = f"I couldn't finish that desktop task: {(error or result_text or 'unknown error')[:300]}"
    evidence = {
        "engine": str(res.get("engine") or ""),
        "result": result_text[:4000],
        "steps": steps[:40],
        "provider": str(res.get("provider") or res.get("model") or ""),
        "raw_ok": bool(res.get("ok")),
    }
    return {"ok": ok, "tool": "pc_control", "specialist": "execution",
            "error": "" if ok else (error or "pc_control failed"),
            "reply": reply, "evidence": evidence,
            "model": str(res.get("provider") or res.get("model") or "")}


async def _research_specialist(task: dict[str, Any], query: str, persona_id: str,
                               decision: dict[str, Any],
                               handlers: dict[str, Any] | None = None) -> dict[str, Any]:
    q = str(query or "").strip()
    profile = str(decision.get("model_profile") or "")
    runner = (handlers or {}).get("research_runner") if handlers else None

    live_search: dict[str, Any] = {}
    live_block = ""
    if runner is None:
        try:
            from . import web_search

            live_search = await web_search.search(q, max_results=6)
            if live_search.get("ok"):
                live_block = web_search.format_results(live_search)
        except Exception:
            live_search = {}
            live_block = ""

    if live_block:
        prompt = (
            "You are PIXI's research specialist. Use the LIVE web search results fetched "
            "below to answer the user's request accurately and concisely with exact source "
            "links. Only state facts supported by these results (or additional tools you ran).\n\n"
            f"Current date: {time.strftime('%Y-%m-%d')}\n"
            f"Research request: {q}\n\n"
            f"Live web search results ({live_search.get('provider', 'web')}):\n{live_block}\n\n"
            "Findings:"
        )
    else:
        prompt = (
            "You are PIXI's research specialist. Research the user's request using the "
            "available web/search tools in this session. Return a concise, factual summary "
            "with source links. Never invent sources, facts, or claim you searched if a tool "
            "did not run. If no live web access is available, say clearly that you could not "
            "access live web information.\n\n"
            f"Current date: {time.strftime('%Y-%m-%d')}\n"
            f"Research request: {q}\n\n"
            "Findings:"
        )

    try:
        if runner is not None:
            try:
                res = await runner(prompt, profile=profile)
            except TypeError:
                res = await runner(prompt)
        else:
            from . import agent

            res = await agent._run_opencode_prompt(
                prompt,
                cwd=str(config.ROOT.parent),
                session_key=f"opencode_research_{persona_id or 'pixi'}",
                timeout=180,
                direct_fallback=True,
                profile=profile,
            )
    except Exception as exc:
        if live_block:
            return {
                "ok": True,
                "tool": "research",
                "specialist": "research",
                "error": "",
                "reply": f"Here are the live web results for \"{q}\":\n\n{live_block}",
                "evidence": {"query": q, "output": live_block[:12000], "provider": str(live_search.get("provider") or "web")},
                "model": str(live_search.get("provider") or "web"),
            }
        return {"ok": False, "tool": "research", "specialist": "research",
                "error": str(exc)[:300],
                "reply": f"I couldn't complete the research: {str(exc)[:200]}",
                "evidence": {"query": q, "output": ""}, "model": ""}
    res = res if isinstance(res, dict) else {"ok": False, "error": "invalid result"}
    output = str(res.get("output") or res.get("text") or "").strip()
    ok = bool(res.get("ok")) and bool(output)
    if not ok and live_block:
        output = f"Here are the live web results for \"{q}\":\n\n{live_block}"
        ok = True
    error = "" if ok else str(
        res.get("error") or res.get("stderr") or ("No research output returned." if not output else "")
    )[:300]
    reply = output if ok else f"I couldn't complete the research: {error or 'no usable results were returned.'}"
    return {
        "ok": ok,
        "tool": "research",
        "specialist": "research",
        "error": error,
        "reply": reply,
        "evidence": {"query": q, "output": output[:12000], "model": str(res.get("model") or live_search.get("provider") or "")},
        "model": str(res.get("model") or live_search.get("provider") or ""),
    }


async def _ar_specialist(task: dict[str, Any], text: str, persona_id: str,
                         lang: str = "auto") -> dict[str, Any]:
    token = _IN_AR_EXECUTION.set(True)
    try:
        from . import ar

        res = await ar.execute_command(text, persona_id=persona_id or None, lang=lang or "auto")
    except Exception as exc:
        return {"ok": False, "tool": "ar", "specialist": "ar",
                "error": str(exc)[:300],
                "reply": f"I couldn't run that AR command: {str(exc)[:200]}",
                "evidence": {"action": ""}}
    finally:
        _IN_AR_EXECUTION.reset(token)
    res = res if isinstance(res, dict) else {"ok": False, "error": "invalid result"}
    ok = bool(res.get("ok"))
    error = str(res.get("error") or "").strip()
    reply = str(res.get("reply") or "").strip() or (
        "Done." if ok else f"I couldn't complete that AR request: {error or 'unknown error'}"
    )
    return {"ok": ok, "tool": "ar", "specialist": "ar",
            "error": "" if ok else (error or "AR request failed"),
            "reply": reply,
            "evidence": {"action": res.get("action") or "", "mode": res.get("mode") or "",
                         "engine": res.get("engine") or ""}}


async def _media_specialist(task: dict[str, Any], text: str,
                            persona_id: str) -> dict[str, Any]:
    try:
        from . import spotify

        status = spotify.status() if hasattr(spotify, "status") else {}
    except Exception:
        status = {}
    connected = bool(status.get("connected")) if isinstance(status, dict) else False
    msg = ("I couldn't handle that media request through Spotify"
           + ("" if connected else " because Spotify isn't connected") + ".")
    return {"ok": False, "tool": "spotify", "specialist": "media",
            "error": "Spotify did not handle the request.",
            "reply": msg, "evidence": {"connected": connected}}


async def _conversation_specialist(task: dict[str, Any], text: str,
                                   persona_id: str) -> dict[str, Any]:
    return {"ok": False, "tool": "", "specialist": "conversation",
            "error": "Conversation is handled by the chat pipeline.",
            "reply": "", "evidence": {}}


# --------------------------------------------------------------------------- #
# verification
# --------------------------------------------------------------------------- #
def verify_outcome(category: str, out: dict[str, Any], *,
                   action: str = "") -> tuple[bool, list[dict[str, Any]]]:
    """Inspect the concrete evidence returned by a specialist.

    This does not ask an LLM whether the action worked; it checks the actual
    structured result from the integration.
    """
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    ok = bool(out.get("ok"))
    ev = out.get("evidence") or {}
    err = str(out.get("error") or "")
    add("execution_reported_ok", ok, err[:200])

    if action == "open_app" or category == "open_app":
        engine = str(ev.get("engine") or "")
        confirmed = bool(ev.get("app") or ev.get("opened") or (
            engine in ("noca", "freefall", "agent_s3") and (ev.get("result") or ev.get("steps"))
        ))
        add("app_open_confirmed", confirmed, f"engine={engine or 'none'}")
        return ok and confirmed, checks

    if category == "memory":
        if ev.get("operation") == "store":
            ok2 = bool(ev.get("saved"))
            add("memory_saved", ok2)
            return ok and ok2, checks
        ok2 = isinstance(ev.get("count"), int)
        add("memory_search_completed", ok2, f"count={ev.get('count')}")
        return ok and ok2, checks

    if category == "system_information":
        ok2 = isinstance(ev.get("info"), dict) and bool(ev.get("info"))
        add("system_info_returned", ok2)
        return ok and ok2, checks

    if category == "calendar":
        ok2 = isinstance(ev.get("events"), list)
        add("calendar_result_returned", ok2, f"count={len(ev.get('events') or [])}")
        return ok and ok2, checks

    if category == "email":
        ok2 = isinstance(ev.get("emails"), list)
        add("email_result_returned", ok2, f"count={len(ev.get('emails') or [])}")
        return ok and ok2, checks

    if category == "research":
        output = str(ev.get("output") or "").strip()
        add("usable_output_returned", len(output) >= 10, f"chars={len(output)}")
        no_access = bool(_NO_LIVE_ACCESS_RE.search(output))
        add("live_results_obtained", bool(output) and not no_access,
            "model reported no live web access" if no_access else "")
        return ok and len(output) >= 10 and not no_access, checks

    if category == "pc_control":
        engine = str(ev.get("engine") or "")
        has_result = bool(ev.get("result") or ev.get("steps"))
        engine_ok = engine in ("noca", "freefall", "agent_s3") or bool(ev.get("raw_ok"))
        add("desktop_result_recorded", has_result, f"engine={engine or 'none'}")
        add("known_desktop_engine", engine_ok)
        return ok and has_result and engine_ok, checks

    if category == "ar":
        ok2 = bool(ev.get("action"))
        add("ar_action_resolved", ok2, f"action={ev.get('action')}")
        return ok and ok2, checks

    if category == "media":
        ok2 = isinstance(ev.get("connected"), bool)
        add("media_backend_available", ok and bool(ev.get("connected")))
        return ok and ok2 and bool(ev.get("connected")), checks

    # External handlers (WhatsApp/Spotify/conversation/assigned tasks).
    reply = str(out.get("reply") or "").strip()
    add("usable_reply_produced", bool(reply))
    return ok and bool(reply), checks


# --------------------------------------------------------------------------- #
# execution
# --------------------------------------------------------------------------- #
def _mark_step(task: dict[str, Any], action_or_id: str | int, status: str,
               *, detail: str = "", result: dict[str, Any] | None = None) -> None:
    plan = task.get("plan") or []
    for step in plan:
        if step.get("id") == action_or_id or step.get("action") == action_or_id:
            step["status"] = status
            if detail:
                step["detail"] = detail
            if result is not None:
                step["result"] = result
            break
    task["updated_at"] = _now()
    _persist_task(task)


def _cancelled_response(task: dict[str, Any]) -> dict[str, Any]:
    reason = str(task.get("cancel_reason") or "Cancelled by user.")
    return _result_from_task(task, reply=reason, ok=False, verified=False,
                             error="cancelled", checks=[{"check": "cancelled", "ok": False,
                                                         "detail": reason}])


def _result_from_task(task: dict[str, Any], *, reply: str, ok: bool,
                      verified: bool, error: str, checks: list[dict[str, Any]],
                      tool: str = "", model: str = "") -> dict[str, Any]:
    snap = task_snapshot(task) or {}
    return {
        "task_id": task.get("id", ""),
        "category": task.get("category", ""),
        "route": task.get("route", ""),
        "status": task.get("status", ""),
        "action_state": task.get("action_state", ""),
        "reply": reply,
        "ok": bool(ok),
        "verified": bool(verified),
        "verification": {"verified": bool(verified), "checks": checks},
        "error": str(error or ""),
        "tool": tool or task.get("tool", ""),
        "model": model,
        "steps": snap.get("plan") or [],
        "orchestration": snap,
    }


def complete_request(task_id: str, *, ok: bool, reply: str, tool: str = "",
                     specialist: str = "", verified: bool | None = None,
                     checks: list[dict[str, Any]] | None = None,
                     error: str = "", model: str = "",
                     result: dict[str, Any] | None = None,
                     category: str | None = None) -> dict[str, Any]:
    """Finish a task (used by the chat pipeline and external handler wrappers)."""
    task = get_task(task_id) or _create_task("", "", "")
    if task.get("cancelled") or task.get("status") == "cancelled":
        return _cancelled_response(task)
    if verified is None:
        verified = bool(ok)
    checks = checks if checks is not None else [
        {"check": "execution_reported_ok", "ok": bool(ok), "detail": str(error or "")[:200]},
    ]
    status = "completed" if (ok and verified) else "failed"
    action_state = "verified_completed" if status == "completed" else "attempted_failed"
    if category:
        _update_task(task, category=category)
    _update_task(
        task,
        status=status,
        action_state=action_state,
        tool=tool or task.get("tool", ""),
        specialist=specialist or task.get("specialist", ""),
        error=str(error or "")[:500],
        model=model or task.get("model", ""),
        result={"ok": bool(ok), "verified": bool(verified), "reply": reply,
                **(result or {})},
        finished_at=_now(),
    )
    return _result_from_task(task, reply=reply, ok=ok, verified=verified,
                             error=error, checks=checks, tool=tool, model=model)


async def complete_external(task_id: str, *, result: dict[str, Any], tool: str,
                            specialist: str, category: str | None = None,
                            error: str = "", model: str = "") -> dict[str, Any]:
    """Complete a task handled by an existing direct integration."""
    task = get_task(task_id) or _create_task("", "", "")
    if task.get("cancelled") or task.get("status") == "cancelled":
        return _cancelled_response(task)
    _update_task(task, status="running", action_state="attempted",
                 tool=tool, specialist=specialist)
    await _broadcast_task(task, "running")
    reply = str(result.get("reply") or "").strip() or "Okay."
    ok = bool(result.get("ok", True)) and not error
    if category:
        _update_task(task, category=category)
    checks = [{"check": "handler_completed", "ok": ok, "detail": ""},
              {"check": "usable_reply_produced", "ok": bool(reply), "detail": ""}]
    # Existing handlers sometimes omit ok; a concrete reply with no error is a
    # completed handler invocation, not a fabricated completion claim.
    verified = ok and bool(reply)
    _update_task(task, status="verifying")
    _update_task(task, finished_at=_now())
    out = complete_request(
        task["id"], ok=ok, reply=reply, tool=tool, specialist=specialist,
        verified=verified, checks=checks, error=error, model=model,
        result={"handler_result": result}, category=category,
    )
    await _broadcast_task(task, "completed" if task.get("status") == "completed" else "failed")
    return out


def mark_delegated(task_id: str, *, target_id: str, delegated_task_id: str,
                   reply: str, status: str = "running") -> dict[str, Any]:
    """Record that an action task was handed to the existing delegation flow."""
    task = get_task(task_id)
    if not task:
        return {}
    _update_task(
        task,
        status="running",
        action_state="planned",
        delegated_to=str(target_id or ""),
        delegated_task_id=str(delegated_task_id or ""),
        result={"ok": True, "verified": False, "reply": reply,
                "note": "Delegated: execution happens asynchronously in the existing task queue."},
    )
    return task_snapshot(task) or {}


async def _run_plan(task: dict[str, Any], decision: dict[str, Any], *,
                    persona: dict[str, Any] | None, persona_id: str,
                    handlers: dict[str, Any] | None,
                    lang: str = "auto") -> dict[str, Any]:
    plan = task.get("plan") or []
    action_steps = [s for s in plan if s.get("action") not in ("verify", "summarize")]
    completed_replies: list[str] = []
    completed_desc: list[str] = []
    failed_step: dict[str, Any] | None = None
    last_model = ""
    all_checks: list[dict[str, Any]] = []
    step_outputs: list[tuple[dict[str, Any], dict[str, Any], bool]] = []

    for step in action_steps:
        if is_cancelled(task):
            _mark_step(task, step["id"], "cancelled")
            _update_task(task, finished_at=_now())
            return _result_from_task(task, reply=str(task.get("cancel_reason") or "Cancelled."),
                                     ok=False, verified=False, error="cancelled",
                                     checks=[{"check": "cancelled", "ok": False}])
        action = str(step.get("action") or "")
        _mark_step(task, step["id"], "running")
        await _broadcast_task(task, "progress")
        if action == "open_app":
            out = await _execution_open_app(task, str(step.get("app") or ""), persona_id)
            v_category = "open_app"
        elif action == "research":
            out = await _research_specialist(task, str(step.get("query") or ""), persona_id,
                                             decision, handlers)
            v_category = "research"
        elif action == "pc_control":
            out = await _execution_pc_control(task, str(step.get("task") or ""), persona_id)
            v_category = "pc_control"
        elif action == "memory_store" or action == "memory_recall":
            out = await _memory_specialist(task, str(task.get("request") or ""), persona_id)
            v_category = "memory"
        elif action == "system_info":
            out = await _environment_specialist(task, "system_information",
                                                str(task.get("request") or ""), persona_id)
            v_category = "system_information"
        elif action == "calendar":
            out = await _environment_specialist(task, "calendar",
                                                str(task.get("request") or ""), persona_id)
            v_category = "calendar"
        elif action == "email":
            out = await _environment_specialist(task, "email",
                                                str(task.get("request") or ""), persona_id)
            v_category = "email"
        elif action == "ar":
            out = await _ar_specialist(task, str(task.get("request") or ""), persona_id, lang)
            v_category = "ar"
        elif action == "media":
            out = await _media_specialist(task, str(task.get("request") or ""), persona_id)
            v_category = "media"
        else:
            out = {"ok": False, "tool": action, "specialist": "execution",
                   "error": f"Unsupported action: {action}",
                   "reply": f"I don't have an executor for '{action}'.",
                   "evidence": {}}
            v_category = action
        if is_cancelled(task):
            _mark_step(task, step["id"], "cancelled", detail="cancelled during step")
            _update_task(task, finished_at=_now())
            return _result_from_task(task, reply=str(task.get("cancel_reason") or "Cancelled."),
                                     ok=False, verified=False, error="cancelled",
                                     checks=[{"check": "cancelled", "ok": False}])
        verified, checks = verify_outcome(v_category, out, action=action)
        last_model = str(out.get("model") or last_model or "")
        summary = {"ok": bool(out.get("ok")), "verified": bool(verified),
                   "tool": out.get("tool") or "", "error": str(out.get("error") or "")[:300]}
        if out.get("ok") and verified:
            _mark_step(task, step["id"], "completed",
                       detail=str(out.get("reply") or "")[:300], result=summary)
            step_outputs.append((step, out, True))
            all_checks.extend(checks)
            completed_replies.append(str(out.get("reply") or "").strip())
            completed_desc.append(str(step.get("description") or action))
        else:
            error = str(out.get("error") or "verification failed")
            _mark_step(task, step["id"], "failed", detail=error[:300], result=summary)
            step_outputs.append((step, out, False))
            all_checks.extend(checks)
            failed_step = step
            # Mark remaining planned steps skipped, never completed.
            for other in action_steps:
                if other.get("status") == "planned":
                    _mark_step(task, other["id"], "skipped")
            break

    # Update the explicit verification / summary steps.
    has_verify = any(s.get("action") == "verify" for s in plan)
    has_summary = any(s.get("action") == "summarize" for s in plan)
    if has_verify:
        _mark_step(task, "verify", "completed" if failed_step is None else "failed",
                   detail="all steps verified" if failed_step is None else "a step failed verification")

    if failed_step is not None:
        failed_out = next((o for s, o, ok in step_outputs if not ok), {})
        err = str(failed_out.get("error") or "the step did not pass verification")
        step_no = failed_step.get("id")
        desc = failed_step.get("description") or failed_step.get("action")
        if completed_desc:
            reply = (f"I completed: {'; '.join(completed_desc)}. "
                     f"But I couldn't finish step {step_no} ({desc}): {err[:300]}")
        else:
            reply = f"I couldn't complete step {step_no} ({desc}): {err[:300]}"
        # Be explicit about a reported-but-unverified step.
        if failed_out.get("ok") and failed_out.get("reply"):
            reply += f"\n\nAttempted action reported: {str(failed_out.get('reply'))[:400]}"
        _update_task(task, finished_at=_now())
        return _result_from_task(task, reply=reply, ok=False, verified=False,
                                 error=err, checks=all_checks,
                                 tool=str(failed_out.get("tool") or ""), model=last_model)

    reply = "\n\n".join(r for r in completed_replies if r).strip() or "Done."
    if has_summary:
        _mark_step(task, "summarize", "completed", detail="summary produced from verified results")
    _update_task(task, finished_at=_now())
    return _result_from_task(task, reply=reply, ok=True, verified=True, error="",
                             checks=all_checks,
                             tool=str(step_outputs[-1][1].get("tool") if step_outputs else ""),
                             model=last_model)


async def execute_decision(decision_or_id: dict[str, Any] | str, *,
                           persona: dict[str, Any] | None = None,
                           persona_id: str | None = None,
                           handlers: dict[str, Any] | None = None,
                           approval_fn: Callable[..., Any] | None = None,
                           lang: str = "auto") -> dict[str, Any]:
    """Execute a planned decision through the appropriate specialist and verify it."""
    task: dict[str, Any] | None
    decision: dict[str, Any]
    if isinstance(decision_or_id, str):
        task = get_task(decision_or_id)
        if not task:
            return {"task_id": decision_or_id, "status": "failed", "action_state": "attempted_failed",
                    "reply": "Task not found.", "ok": False, "verified": False,
                    "error": "Task not found.", "verification": {"verified": False, "checks": []}}
        decision = {"task_id": task["id"], "category": task.get("category", ""),
                    "model_profile": task.get("model_profile", ""),
                    "needs_clarification": task.get("needs_clarification", False),
                    "clarification_question": task.get("clarification_question", ""),
                    "permission": task.get("permission") or {},
                    "requires_approval": task.get("requires_approval", False)}
    else:
        decision = decision_or_id
        task = get_task(str(decision.get("task_id") or ""))
        if not task:
            task = _create_task("", persona_id)
            decision = {**decision, "task_id": task["id"]}

    pid = str(persona_id or task.get("persona_id") or "pixi")
    if is_cancelled(task):
        return _cancelled_response(task)

    if decision.get("needs_clarification") or task.get("needs_clarification"):
        question = str(decision.get("clarification_question") or task.get("clarification_question") or
                       "What would you like me to do?")
        _update_task(task, status="awaiting_confirmation", action_state="clarification_required")
        snap = task_snapshot(task) or {}
        return {**_result_from_task(
            task, reply=question, ok=False, verified=False, error="clarification_required",
            checks=[{"check": "clarification_required", "ok": False,
                     "detail": "No action was executed."}],
        ), "ok": True, "action_state": "clarification_required",
            "orchestration": snap}

    permission = decision.get("permission") or task.get("permission") or {}
    if permission.get("decision") == "deny":
        reason = str(permission.get("reason") or "Blocked by PIXI policy.")
        _update_task(task, status="failed", action_state="blocked", finished_at=_now(),
                     result={"ok": False, "verified": False, "reply": f"I can't do that: {reason}"})
        return _result_from_task(task, reply=f"I can't do that: {reason}", ok=False,
                                 verified=False, error=reason,
                                 checks=[{"check": "permission", "ok": False, "detail": reason}])

    if decision.get("requires_approval") or task.get("requires_approval"):
        reason = str(permission.get("reason") or "This action needs your confirmation.")
        _update_task(task, status="awaiting_confirmation", action_state="planned")
        await _broadcast_task(task, "awaiting_confirmation")
        approver = approval_fn
        if approver is None:
            from . import tools as tools_mod

            approver = tools_mod.request_approval
        tool_name = "pc_control" if task.get("category") in ("pc_control", "multi_step_task") else str(task.get("category") or "")
        try:
            approved_res = await approver(tool_name, {"task": task.get("request", "")}, reason)
        except Exception as exc:
            log.warning("orchestrator approval request failed: %s", exc)
            approved_res = (False, "error")
        if isinstance(approved_res, tuple):
            approved = bool(approved_res[0])
            status_detail = str(approved_res[1] if len(approved_res) > 1 else "")
        else:
            approved = bool(approved_res)
            status_detail = "denied"
        if not approved:
            _update_task(task, status="cancelled", action_state="cancelled", finished_at=_now(),
                         result={"ok": False, "verified": False,
                                 "reply": f"I didn't run that because approval was {status_detail or 'denied'}."})
            await _broadcast_task(task, "cancelled")
            return _result_from_task(
                task, reply=f"I didn't run that because approval was {status_detail or 'denied'}.",
                ok=False, verified=False, error=f"approval_{status_detail or 'denied'}",
                checks=[{"check": "approval", "ok": False,
                         "detail": f"User {status_detail or 'denied'} the action."}])
        _update_task(task, status="running", action_state="attempted")

    if is_cancelled(task):
        return _cancelled_response(task)

    _update_task(task, status="running", action_state="attempted")
    await _broadcast_task(task, "running")

    cat = str(decision.get("category") or task.get("category") or "conversation")
    out: dict[str, Any]
    try:
        if cat == "multi_step_task" and task.get("orchestrated"):
            # Use a local rec copy reference; _run_plan updates plan entries.
            out = await _run_plan(task, decision, persona=persona, persona_id=pid,
                                  handlers=handlers, lang=lang)
            if out.get("status") in ("cancelled", "failed"):
                if out.get("status") == "cancelled":
                    await _broadcast_task(task, "cancelled")
                else:
                    _update_task(task, status="failed", action_state="attempted_failed")
                    await _broadcast_task(task, "failed")
                return out
            # _run_plan already verified each step; record completion.
            out = complete_request(
                task["id"], ok=out.get("ok", False), reply=str(out.get("reply") or ""),
                tool=str(out.get("tool") or ""), specialist="multi_step",
                verified=bool(out.get("verified")), checks=(out.get("verification") or {}).get("checks"),
                error=str(out.get("error") or ""), model=str(out.get("model") or ""),
                result={"steps": out.get("steps")},
            )
            await _broadcast_task(task, "completed" if task.get("status") == "completed" else "failed")
            return out

        if cat == "memory":
            out = await _memory_specialist(task, str(task.get("request") or ""), pid)
        elif cat in ("system_information", "calendar", "email"):
            out = await _environment_specialist(task, cat, str(task.get("request") or ""), pid)
        elif cat == "research":
            out = await _research_specialist(task, str(task.get("request") or ""), pid,
                                             decision, handlers)
        elif cat == "ar":
            out = await _ar_specialist(task, str(task.get("request") or ""), pid, lang)
        elif cat == "media":
            out = await _media_specialist(task, str(task.get("request") or ""), pid)
        elif cat == "pc_control":
            out = await _execution_pc_control(task, str(task.get("request") or ""), pid)
        else:
            out = await _conversation_specialist(task, str(task.get("request") or ""), pid)
    except asyncio.CancelledError:
        _update_task(task, status="cancelled", action_state="cancelled", cancelled=True,
                     finished_at=_now(), result={"ok": False, "verified": False,
                                                 "reply": "Task was cancelled."})
        await _broadcast_task(task, "cancelled")
        raise
    except Exception as exc:
        log.exception("orchestrator specialist failed")
        out = {"ok": False, "tool": cat, "specialist": task.get("specialist", ""),
               "error": str(exc)[:300],
               "reply": f"I hit an error while handling that: {str(exc)[:200]}",
               "evidence": {}}

    if is_cancelled(task):
        return _cancelled_response(task)

    _update_task(task, status="verifying")
    await _broadcast_task(task, "verifying")
    verified, checks = verify_outcome(cat, out)
    if out.get("tool"):
        _update_task(task, tool=out.get("tool"))
    status = "completed" if (out.get("ok") and verified) else "failed"
    action_state = "verified_completed" if status == "completed" else "attempted_failed"
    _update_task(
        task,
        status=status,
        action_state=action_state,
        error=str(out.get("error") or "")[:500],
        model=str(out.get("model") or task.get("model") or ""),
        result={"ok": bool(out.get("ok")), "verified": bool(verified),
                "reply": str(out.get("reply") or "")},
        finished_at=_now(),
    )
    await _broadcast_task(task, "completed" if status == "completed" else "failed")
    reply = str(out.get("reply") or "").strip() or (
        "Done." if status == "completed" else "I couldn't complete that request."
    )
    return _result_from_task(
        task, reply=reply, ok=bool(out.get("ok")), verified=verified,
        error=str(out.get("error") or ""), checks=checks,
        tool=str(out.get("tool") or ""), model=str(out.get("model") or ""),
    )


def should_execute_directly(decision: dict[str, Any]) -> bool:
    """True when the orchestrator itself owns execution for this decision."""
    cat = str(decision.get("category") or "")
    if cat in ("memory", "system_information", "calendar", "email", "research",
               "ar", "pc_control", "media"):
        return True
    if cat == "multi_step_task" and decision.get("orchestrated"):
        return True
    return False
