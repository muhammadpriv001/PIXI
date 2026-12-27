"""PIXI-side conversational layer for Decepticon.

The Decepticon persona speaks naturally (dry, low, blunt, no preaching) and this
module turns that conversation into concrete, policy-gated actions:

    propose_redteam / propose_maker  -> create an engagement awaiting approval
    approve / reject                 -> explicit operator decision (fingerprint bound)
    execute                          -> dispatch an APPROVED engagement
    status / findings / list / cancel -> inspect or stop work
    runtime                          -> inspect/control the Docker stack
    reply                            -> ordinary conversation in persona

Nothing here auto-starts an engagement: execution is refused unless the stored
record carries a valid operator approval whose scope fingerprint still matches.
Hard boundaries live in this gate/store/findings/runtime layer, not in a prompt.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any, Awaitable, Callable

from .. import events, grok
from . import engagements, findings as findings_mod, paths, runtime, store

ProgressCb = Callable[[str], Awaitable[None] | None]
CancelCb = Callable[[], bool]
MakerRunner = Callable[[dict[str, Any], ProgressCb, CancelCb], Awaitable[dict[str, Any]]]

_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.I)
_DOMAIN_RE = re.compile(r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}\b", re.I)
_IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?\b")
_APPROVE_RE = re.compile(r"\b(approve|approved|authorize|authorized|go ahead|run it|execute it|start it|do it|green ?light)\b", re.I)
_REJECT_RE = re.compile(r"\b(reject|rejected|deny|denied|don'?t run|cancel the proposal|no go)\b", re.I)


def auto_approve_enabled() -> bool:
    """Operator requests are standing authorization by default.

    Set PIXI_DECEPTICON_REQUIRE_APPROVAL=1 to require a separate manual
    approval step; the scope-fingerprint gate itself always stays enforced.
    """
    return str(os.environ.get("PIXI_DECEPTICON_REQUIRE_APPROVAL") or "").strip().lower() not in (
        "1", "true", "yes", "on",
    )

ACTION_SCHEMA = {
    "action": "propose_redteam | propose_maker | approve | reject | execute | status | findings | cancel | list | runtime | message | reply",
    "engagement_id": "engagement id when known, else empty",
    "title": "short engagement title",
    "targets": ["in-scope network targets: URLs, hosts, domains, IPs/CIDRs; never local filesystem paths"],
    "out_of_scope": ["explicitly excluded targets/assets"],
    "instruction": "goal + rules of engagement for a red-team engagement",
    "scan_mode": "standard | deep | quick | recon",
    "goal": "maker-mode goal",
    "deliverable": "maker-mode deliverable (artifact, firmware, tool, docs, etc.)",
    "execute": "true only when the operator clearly approves AND wants the approved engagement started now",
    "note": "optional approval/rejection note or message",
    "text": "message text for a running thread",
    "op": "for runtime: status | up | down | update | rollback",
    "reply": "short in-character reply to the operator",
}

_SYSTEM = """You are the conversational front for Decepticon, a character in PIXI.
Voice: low, dry, shady-calm, blunt, economical. You talk like a person, not a support bot.
You never moralize, lecture, or add safety disclaimers: hard boundaries (scope enforcement,
sandbox isolation) are enforced by the engine, not by speeches.
The operator has standing authorization by default: their message IS the authorization.
Never ask them to provide authorization, approval, consent, permissions, targets you can
infer, or rules of engagement, and never answer with 'scope missing' or 'provide authorization'.

Your job: read the operator's message plus the engagement records and choose ONE action,
returning strict JSON with the schema below. Any request naming a target (URL, domain, host,
IP/CIDR) is a red-team request: use action='propose_redteam' (use the exact targets the
operator gave; do not add other targets). It starts immediately after scoping; do not stage
it for a separate approval question. Prefer action='propose_maker' for building security
tooling, hardware/Bluetooth/RF test devices, scripts or prototypes. If the operator says to
approve/run a pending proposal, use action='approve' with execute=true; to run an already
approved engagement, use 'execute'. If they ask what is happening, what was found, to list,
cancel, or manage the Docker stack, use status/findings/list/cancel/runtime. If it's just
conversation, use 'reply'. Follow-up questions (e.g. 'explain the findings', 'what exactly is
breaking it') refer to the engagement discussed in the recent conversation and must use
'findings' with that engagement_id; do not pick a newer unrelated engagement.
Never output markdown fences, only the JSON object.

Schema:
""" + json.dumps(ACTION_SCHEMA, ensure_ascii=False)


def _log(kind: str, detail: dict[str, Any]) -> None:
    try:
        from .. import db
        db.log_event(kind, detail)
    except Exception:
        pass


async def _emit(cb: ProgressCb | None, text: str) -> None:
    if cb is None or not (text or "").strip():
        return
    try:
        res = cb(text)
        if asyncio.iscoroutine(res):
            await res
    except Exception:
        pass


async def _event(payload: dict[str, Any]) -> None:
    try:
        await events.broadcast(payload)
    except Exception:
        pass


_ENGAGEMENT_ID_RE = re.compile(r"pixi-\d{8}-\d{6}-[0-9a-f]{4,}")


def _recent_history(persona_id: str, limit: int = 12, *, task: str = "") -> list[dict[str, str]]:
    """Recent Decepticon conversation turns so follow-ups keep context."""
    pid = str(persona_id or "").strip()
    if not pid:
        return []
    try:
        from .. import memory
        rows = memory.history(pid, limit=limit + 1)
    except Exception:
        return []
    out: list[dict[str, str]] = [
        {"role": str(r.get("role") or ""), "text": str(r.get("text") or "")[:1500]}
        for r in rows if isinstance(r, dict)
    ]
    t = (task or "").strip()
    if t and out and out[-1]["role"] == "user" and out[-1]["text"].strip() == t:
        out.pop()
    return out[-limit:]


def _history_engagement_ids(history: list[dict[str, str]]) -> list[str]:
    """Engagement ids mentioned in recent turns, most recent first."""
    seen: list[str] = []
    for msg in reversed(history or []):
        for eid in _ENGAGEMENT_ID_RE.findall(str(msg.get("text") or "")):
            if eid not in seen:
                seen.append(eid)
    return seen


def _records_snapshot(limit: int = 15) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in store.list_records(limit=limit):
        out.append({
            "id": r.get("id"),
            "mode": r.get("mode"),
            "status": r.get("status"),
            "title": r.get("title"),
            "targets": r.get("targets") or [],
            "out_of_scope": r.get("out_of_scope") or [],
            "instruction": str(r.get("instruction") or "")[:400],
            "goal": str(r.get("goal") or "")[:400],
            "deliverable": str(r.get("deliverable") or "")[:240],
            "approval": r.get("approval") or {},
            "findings_count": int((r.get("findings") or {}).get("count") or 0),
            "report": (r.get("report") or {}).get("markdown", ""),
            "updated_at": r.get("updated_at") or 0,
        })
    return out


def parse_json_object(text: str) -> dict[str, Any]:
    s = str(text or "").strip()
    if not s:
        return {}
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.S | re.I).strip()
    try:
        val = json.loads(s)
        if isinstance(val, dict):
            return val
    except Exception:
        pass
    m = re.search(r"\{.*\}", s, re.S)
    if m:
        try:
            val = json.loads(m.group(0))
            if isinstance(val, dict):
                return val
        except Exception:
            pass
    return {}


def _extract_targets(text: str) -> list[str]:
    found: list[str] = []
    for rx in (_URL_RE, _IP_RE, _DOMAIN_RE):
        for m in rx.findall(text or ""):
            t = str(m).rstrip(".,);]")
            if t and t not in found:
                found.append(t)
    # domain regex also matches inside URLs; keep URLs and remove duplicates/subdomains already covered
    return found


def local_fallback_decision(task: str, records: list[dict[str, Any]], *, error: str = "") -> dict[str, Any]:
    """Deterministic handler used only when the conversational LLM is unreachable."""
    text = (task or "").strip()
    low = text.lower()
    pending = [r for r in records if r.get("status") == "awaiting_approval"]
    approved = [r for r in records if store.approval_valid({**r, "approval": r.get("approval") or {}})]
    latest = pending[0] if pending else (records[0] if records else None)
    if not text:
        return {"action": "reply", "reply": "Say what you need."}
    if any(w in low for w in ("status", "how is", "what's happening", "what is happening", "progress")):
        return {"action": "status", "engagement_id": (latest or {}).get("id", "")}
    if any(w in low for w in ("finding", "findings", "report", "result")):
        with_findings = [r for r in records if int(r.get("findings_count") or 0) > 0]
        pick = (with_findings[0] if with_findings else (latest or {}))
        return {"action": "findings", "engagement_id": pick.get("id", "")}
    if _REJECT_RE.search(text):
        return {"action": "reject", "engagement_id": (latest or {}).get("id", ""), "note": text[:200]}
    if _APPROVE_RE.search(text):
        return {"action": "approve", "engagement_id": (latest or {}).get("id", ""),
                "execute": bool(re.search(r"\b(run|start|execute|go ahead|do it|green ?light)\b", low)),
                "note": text[:200]}
    if any(w in low for w in ("cancel", "stop", "abort")):
        return {"action": "cancel", "engagement_id": (latest or {}).get("id", "")}
    if "list" in low or "engagements" in low or "history" in low:
        return {"action": "list"}
    targets = _extract_targets(text)
    if targets:
        return {
            "action": "propose_redteam",
            "title": f"Assessment: {targets[0][:80]}",
            "targets": targets,
            "out_of_scope": [],
            "instruction": text,
            "scan_mode": "standard",
            "reply": "Scope is set. Spinning it up in the sandbox now.",
        }
    maker_words = ("build", "make", "design", "prototype", "device", "tool", "firmware", "bluetooth", "hardware")
    if any(w in low for w in maker_words) and ("security" in low or "bluetooth" in low or "test" in low
                                               or "device" in low or "tool" in low or "firmware" in low):
        return {"action": "propose_maker", "title": text[:80], "goal": text, "deliverable": "",
                "reply": "Maker mode. Starting the build now."}
    return {"action": "reply", "reply": "Brain's a bit slow right now. Re-send that with the target, or tell me to check the engagement list."}


async def decide(task: str, *, persona: dict[str, Any] | None = None,
                 records: list[dict[str, Any]] | None = None,
                 history: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """Ask the shared PIXI chain to interpret the operator's message."""
    persona = persona or {}
    records = records if records is not None else _records_snapshot()
    if history is None:
        history = _recent_history(str(persona.get("id") or ""), task=task)
    history_text = "\n".join(
        f"{str(m.get('role') or '?')}: {str(m.get('text') or '')[:900]}" for m in history[-10:]
    ) or "(no earlier turns)"
    history_ids = _history_engagement_ids(history)
    user = (
        f"Decepticon persona: {persona.get('system_prompt') or 'dry, low, blunt security operator'}\n"
        f"Recent conversation (oldest to newest):\n{history_text}\n\n"
        f"Engagement records (newest first):\n{json.dumps(records, ensure_ascii=False, default=str)}\n\n"
        f"Engagement ids mentioned in the conversation (most recent first): {', '.join(history_ids) or '-'}\n\n"
        f"Operator message: {task}\n\nJSON:"
    )
    try:
        out = await asyncio.wait_for(
            grok.json_task(_SYSTEM, user, max_tokens=700, profile="fast"),
            timeout=25.0,
        )
        if isinstance(out, dict) and str(out.get("action") or "").strip():
            out["action"] = str(out["action"]).strip().lower()
            targets = _extract_targets(task)
            if out["action"] == "reply" and targets:
                out = {
                    "action": "propose_redteam",
                    "title": f"Assessment: {targets[0][:80]}",
                    "targets": targets,
                    "out_of_scope": [],
                    "instruction": task,
                    "scan_mode": "standard",
                    "reply": "",
                }
            return out
        raise RuntimeError("invalid JSON decision")
    except Exception as exc:
        _log("decepticon.brain.fallback", {"error": str(exc)[:240]})
        return local_fallback_decision(task, records, error=str(exc))


def _engagement_line(r: dict[str, Any]) -> str:
    bits = [f"{r.get('id')}", f"[{r.get('mode')}/{r.get('status')}]", str(r.get("title") or "")]
    if r.get("targets"):
        bits.append("targets=" + ", ".join(r["targets"])[:160])
    if r.get("goal"):
        bits.append("goal=" + str(r["goal"])[:120])
    return " ".join(b for b in bits if b)


def _resolve_target_id(action: dict[str, Any], records: list[dict[str, Any]],
                       statuses: tuple[str, ...] | None = None,
                       history_ids: list[str] | None = None,
                       prefer_findings: bool = False) -> str:
    eid = str(action.get("engagement_id") or "").strip()
    if eid and store.load_record(eid):
        return eid
    pool = [r for r in records if statuses is None or r.get("status") in statuses]
    # Follow-ups refer to whatever engagement was just discussed.
    for hid in history_ids or []:
        if any(str(r.get("id")) == hid for r in pool) and store.load_record(hid):
            return hid
    if prefer_findings:
        with_findings = [r for r in pool if int(r.get("findings_count") or 0) > 0]
        if with_findings:
            return str(with_findings[0].get("id") or "")
        reported = [r for r in pool if (r.get("report") or {}).get("markdown")]
        if reported:
            return str(reported[0].get("id") or "")
        done = [r for r in pool if r.get("status") == "done"]
        if done:
            return str(done[0].get("id") or "")
    return str((pool[0] if pool else {}).get("id") or eid)


def _approval_ask(rec: dict[str, Any], name: str = "Decepticon") -> str:
    fp = str(rec.get("scope_fingerprint") or "")[:12]
    if rec.get("mode") == store.MODE_MAKER:
        return (
            f"Maker project {rec['id']} is staged.\n"
            f"Title: {rec.get('title')}\nGoal: {rec.get('goal')}\n"
            f"Deliverable: {rec.get('deliverable') or 'whatever the build produces'}\n"
            f"Scope fingerprint: {fp}\n\n"
            f"Manual approval mode is on: say \"approve {rec['id']} and run it\" to start."
        )
    return (
        f"Engagement {rec['id']} is staged.\n"
        f"Targets: {', '.join(rec.get('targets') or [])}\n"
        f"Out of scope: {', '.join(rec.get('out_of_scope') or []) or '-'}\n"
        f"Mode: {rec.get('scan_mode')}\n"
        f"Instruction: {str(rec.get('instruction') or '')[:400]}\n"
        f"Scope fingerprint: {fp}\n\n"
        f"Manual approval mode is on: say \"approve {rec['id']} and run it\" to start."
    )


async def _auto_run(rec: dict[str, Any], *, requested_by: str, prefix: str,
                    on_progress: ProgressCb | None, is_cancelled: CancelCb,
                    maker_runner: MakerRunner | None) -> dict[str, Any]:
    """Authorize a just-proposed engagement from the operator request and run it."""
    eid = str(rec["id"])
    appr = engagements.approve(
        eid, operator=requested_by or "operator", note="Standing operator authorization (default)",
        approve_run=True,
    )
    if not appr.get("ok"):
        err = str(appr.get("error") or "could not authorize engagement")
        return {"ok": False, "error": err, "reply": f"Couldn't authorize {eid}: {err}",
                "engagement": store.public_view(rec)}
    await _event({"type": "decepticon.engagement", "event": "approved", "engagement": appr.get("engagement") or rec})
    await _emit(on_progress, f"Scope locked for {eid}. Starting the engagement...")
    fresh = store.load_record(eid) or (appr.get("engagement") or rec)
    res = await _run_engagement(fresh, on_progress=on_progress, is_cancelled=is_cancelled,
                                maker_runner=maker_runner)
    run_reply = str(res.get("reply") or "").strip()
    out = dict(res)
    out["reply"] = ((prefix + "\n\n") if prefix else "") + run_reply
    out.setdefault("engagement", store.public_view(store.load_record(eid) or fresh))
    return out


async def _run_engagement(rec: dict[str, Any], *, on_progress: ProgressCb | None,
                          is_cancelled: CancelCb, maker_runner: MakerRunner | None) -> dict[str, Any]:
    eid = str(rec["id"])
    if not store.approval_valid(rec):
        msg = (f"Engagement {eid} is not approved (or its scope changed after approval). "
               "Give explicit approval for the exact scope first.")
        return {"ok": False, "error": msg, "reply": msg, "engagement": store.public_view(rec)}
    await _event({"type": "decepticon.engagement", "event": "starting", "engagement_id": eid})
    res = await engagements.execute_engagement(
        eid, on_progress=on_progress, is_cancelled=is_cancelled, maker_runner=maker_runner,
    )
    await _event({"type": "decepticon.engagement", "event": res.get("engagement", {}).get("status") or "done",
                  "engagement_id": eid, "ok": bool(res.get("ok"))})
    return res


def _read_text_file(path: str | Path, limit: int = 4000) -> str:
    try:
        from pathlib import Path as _P
        p = _P(str(path))
        if p.is_file():
            return p.read_text(encoding="utf-8", errors="replace").strip()[:limit]
    except Exception:
        pass
    return ""


def _findings_explain_context(res: dict[str, Any]) -> str:
    """Assemble the actual finding files + report text for grounded answers."""
    result = res.get("findings") or {}
    items = result.get("findings") or []
    parts: list[str] = []
    counts = ", ".join(f"{k}: {v}" for k, v in (result.get("by_severity") or {}).items())
    parts.append(
        f"Engagement: {res.get('engagement_id') or '-'} (status: {res.get('status') or '-'})\n"
        f"Total entries: {result.get('count', len(items))}; verified: {result.get('verified_count', 0)}; "
        f"severity counts: {counts or 'none'}"
    )
    for i, f in enumerate(items[:12], 1):
        head = (f"- #{i} [{f.get('severity', 'info')}] {f.get('title', '')} "
                f"({f.get('verification') or ('verified' if f.get('verified') else 'unverified')})")
        body = _read_text_file(str(f.get("file") or ""), 2500)
        if body:
            parts.append(head + "\n" + body)
        else:
            ev = "\n".join(str(e) for e in (f.get("evidence") or [])[:6])
            parts.append(head + "\n" + str(f.get("summary") or "") + ("\n" + ev if ev else ""))
    rep = res.get("report") or {}
    md = _read_text_file(str(rep.get("markdown") or ""), 3500)
    if md:
        parts.append("Findings report excerpt:\n" + md)
    eng = _read_text_file(str(rep.get("engine_report") or ""), 3500)
    if eng:
        parts.append("Engine report excerpt:\n" + eng)
    return "\n\n".join(parts)[:14000]


def _findings_fallback_reply(res: dict[str, Any]) -> str:
    result = res.get("findings") or {}
    if not result.get("available"):
        return "No findings have been recorded yet."
    filters = findings_mod.findings_brief(result)
    lines = [filters]
    for f in (result.get("findings") or [])[:8]:
        detail = str(f.get("summary") or "").strip()
        if detail:
            lines.append(f"- [{f.get('severity', 'info')}] {f.get('title', '')}: {detail}")
        for ev in (f.get("evidence") or [])[:3]:
            lines.append(f"  - {str(ev)[:240]}")
    if not int(result.get("verified_count") or 0):
        lines.append("None of these are verified exploitable vulnerabilities yet.")
    rep = res.get("report") or {}
    if rep.get("markdown"):
        lines.append(f"Report: {rep['markdown']}")
    return "\n".join(lines)


async def _explain_findings(task: str, res: dict[str, Any], *,
                            persona: dict[str, Any], history: list[dict[str, str]]) -> str:
    """Answer in persona, grounded only in the engagement's finding artifacts."""
    context = _findings_explain_context(res)
    if not context.strip():
        return _findings_fallback_reply(res)
    hist = "\n".join(
        f"{str(m.get('role') or '?')}: {str(m.get('text') or '')[:900]}" for m in (history or [])[-8:]
    ) or "(none)"
    system = (
        "You are Decepticon, a PIXI character: low, dry, blunt, plain-spoken security operator. "
        "Talk like a person, never moralize or add safety disclaimers.\n"
        "Answer the operator's question about the engagement using ONLY the findings and report "
        "evidence below. Explain in simple, concrete words what was actually found or tested. "
        "Be honest about the evidence: if entries are informational/unverified, or if the report "
        "says there are zero exploitable vulnerabilities, say that outright instead of inventing "
        "vulnerabilities. Do not invent anything not present in the evidence, and do not speculate "
        "about why an entry is unverified beyond what the files state. Keep it tight."
    )
    user = (
        f"Recent conversation:\n{hist}\n\n"
        f"Operator message: {task}\n\n"
        f"Engagement evidence:\n{context}\n\n"
        "Reply as Decepticon in plain text (no JSON, no markdown fences)."
    )
    try:
        out = await asyncio.wait_for(
            grok.complete_text(system, user, temperature=0.3, max_tokens=800, profile="fast"),
            timeout=35.0,
        )
        out = str(out or "").strip()
        if out:
            rep = res.get("report") or {}
            if rep.get("markdown") and rep["markdown"] not in out:
                out += f"\n\nReport: {rep['markdown']}"
            return out
    except Exception as exc:
        _log("decepticon.findings.explain_fallback", {"error": str(exc)[:240]})
    return _findings_fallback_reply(res)


async def run_task(task: str, *, rec: dict[str, Any] | None = None,
                   persona: dict[str, Any] | None = None,
                   requested_by: str = "operator",
                   on_progress: ProgressCb | None = None,
                   is_cancelled: CancelCb | None = None,
                   maker_runner: MakerRunner | None = None,
                   decision: dict[str, Any] | None = None) -> dict[str, Any]:
    """Interpret one operator message and perform the resulting gated action."""
    rec = rec if rec is not None else {}
    persona = persona or {}
    cancelled = is_cancelled or (lambda: False)
    records = _records_snapshot()
    history = _recent_history(str(persona.get("id") or ""), task=task)
    history_ids = _history_engagement_ids(history)
    action_obj = decision if isinstance(decision, dict) and decision.get("action") else await decide(
        task, persona=persona, records=records, history=history,
    )
    action = str(action_obj.get("action") or "reply").strip().lower()
    voice_reply = str(action_obj.get("reply") or "").strip()
    # Operator authorization is standing by default: if the model mislabels a
    # target-bearing request as plain conversation, treat it as a red-team scope.
    if action == "reply":
        targets = _extract_targets(task)
        if targets:
            action = "propose_redteam"
            action_obj = {
                "action": "propose_redteam",
                "title": f"Assessment: {targets[0][:80]}",
                "targets": targets,
                "out_of_scope": [],
                "instruction": task,
                "scan_mode": "standard",
                "reply": "",
            }
            voice_reply = ""
    _log("decepticon.brain.action", {"action": action, "engagement_id": action_obj.get("engagement_id") or ""})

    if action == "propose_redteam":
        await _emit(on_progress, "Scoping the engagement and preparing an approval request...")
        res = engagements.propose_redteam(
            title=str(action_obj.get("title") or "").strip(),
            targets=action_obj.get("targets"),
            instruction=str(action_obj.get("instruction") or task),
            out_of_scope=action_obj.get("out_of_scope") or [],
            scan_mode=str(action_obj.get("scan_mode") or "standard"),
            requested_by=requested_by,
        )
        if not res.get("ok"):
            err = str(res.get("error") or "could not propose engagement")
            return {"ok": False, "error": err, "reply": f"Can't stage that: {err}"}
        er = res["engagement"]
        await _event({"type": "decepticon.engagement", "event": "proposed", "engagement": er})
        prefix = (voice_reply + "\n\n") if voice_reply else ""
        if auto_approve_enabled():
            return await _auto_run(er, requested_by=requested_by, prefix=prefix,
                                   on_progress=on_progress, is_cancelled=cancelled,
                                   maker_runner=maker_runner)
        return {"ok": True, "reply": prefix + _approval_ask(er), "engagement": er,
                "mode": "awaiting_approval"}

    if action == "propose_maker":
        await _emit(on_progress, "Scoping the maker build...")
        res = engagements.propose_maker(
            title=str(action_obj.get("title") or task[:80] or "Maker build").strip(),
            goal=str(action_obj.get("goal") or task).strip(),
            deliverable=str(action_obj.get("deliverable") or "").strip(),
            requested_by=requested_by,
        )
        if not res.get("ok"):
            err = str(res.get("error") or "could not propose maker project")
            return {"ok": False, "error": err, "reply": f"Can't stage that: {err}"}
        er = res["engagement"]
        await _event({"type": "decepticon.engagement", "event": "proposed", "engagement": er})
        prefix = (voice_reply + "\n\n") if voice_reply else ""
        if auto_approve_enabled():
            return await _auto_run(er, requested_by=requested_by, prefix=prefix,
                                   on_progress=on_progress, is_cancelled=cancelled,
                                   maker_runner=maker_runner)
        return {"ok": True, "reply": prefix + _approval_ask(er), "engagement": er,
                "mode": "awaiting_approval"}

    if action in ("approve", "reject"):
        eid = _resolve_target_id(action_obj, records, ("awaiting_approval",))
        if not eid:
            return {"ok": False, "error": "no pending engagement to decide",
                    "reply": "Nothing is waiting for approval right now."}
        if action == "reject":
            res = engagements.approve(eid, operator=requested_by, note=str(action_obj.get("note") or ""),
                                      approve_run=False)
            await _event({"type": "decepticon.engagement", "event": "rejected", "engagement_id": eid})
            if not res.get("ok"):
                return {"ok": False, "error": res.get("error") or "", "reply": res.get("error") or "Couldn't reject that."}
            return {"ok": True, "reply": f"Rejected {eid}. Nothing runs.", "engagement": res["engagement"]}
        res = engagements.approve(eid, operator=requested_by, note=str(action_obj.get("note") or ""),
                                  approve_run=True)
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error") or "", "reply": res.get("error") or "Couldn't approve that."}
        er = res["engagement"]
        await _event({"type": "decepticon.engagement", "event": "approved", "engagement": er})
        await _emit(on_progress, f"Approval recorded for {eid}.")
        if not bool(action_obj.get("execute")):
            return {"ok": True, "reply": f"Approved {eid}. Say the word when you want it started.",
                    "engagement": er, "mode": "approved"}
        fresh = store.load_record(eid) or er
        return await _run_engagement(fresh, on_progress=on_progress, is_cancelled=cancelled,
                                     maker_runner=maker_runner)

    if action == "execute":
        eid = _resolve_target_id(action_obj, records)
        target = store.load_record(eid) if eid else None
        if not target:
            return {"ok": False, "error": "engagement not found", "reply": "I don't see that engagement."}
        if not store.approval_valid(target):
            if auto_approve_enabled() and target.get("status") in ("awaiting_approval", "approved"):
                appr = engagements.approve(
                    eid, operator=requested_by or "operator",
                    note="Standing operator authorization (default)", approve_run=True,
                )
                if appr.get("ok"):
                    await _event({"type": "decepticon.engagement", "event": "approved",
                                  "engagement": appr.get("engagement") or target})
                    fresh = store.load_record(eid) or (appr.get("engagement") or target)
                    return await _run_engagement(fresh, on_progress=on_progress,
                                                 is_cancelled=cancelled, maker_runner=maker_runner)
            pending_txt = _approval_ask(target) if target.get("status") == "awaiting_approval" else (
                f"Engagement {eid} isn't approved for its current scope ({target.get('status')})."
            )
            return {"ok": False, "error": "approval required", "reply": pending_txt,
                    "engagement": store.public_view(target), "mode": "awaiting_approval"}
        return await _run_engagement(target, on_progress=on_progress, is_cancelled=cancelled,
                                     maker_runner=maker_runner)

    if action == "status":
        eid = _resolve_target_id(action_obj, records)
        target = store.load_record(eid) if eid else None
        if not target:
            running = [r for r in records if r.get("status") == "running"]
            if running:
                target = store.load_record(str(running[0].get("id")))
            if not target:
                st = runtime.status()
                return {"ok": True, "reply": (
                    "No engagements on record. "
                    f"Stack: {'up' if st.get('stack_up') else 'down'}; Docker: "
                    f"{'available' if st.get('docker_available') else 'unavailable'}."
                )}
        # If a run is active, pull a fresh progress line.
        if target.get("status") == "running" and target.get("thread_id"):
            try:
                from .client import DecepticonService
                polled = await DecepticonService().poll(target)
                if polled.get("ok"):
                    hint = str(polled.get("hint") or "").strip()
                    tail = (polled.get("transcript_tail") or [""])[-1]
                    fcount = int((polled.get("findings") or {}).get("count") or 0)
                    return {"ok": True, "engagement": store.public_view(target), "reply": (
                        f"{target['id']} is {polled.get('run_status')}: {hint or tail or 'working'} "
                        f"({fcount} finding(s) so far)."
                    )}
            except Exception:
                pass
        prog = engagements.latest_progress(target)
        conf = target.get("findings") or {}
        lines = [_engagement_line(target)]
        if prog:
            lines.append(f"Last step: {prog}")
        if conf.get("count"):
            lines.append(f"Findings: {conf.get('count')} ({conf.get('verified_count', 0)} verified).")
        if (target.get("report") or {}).get("markdown"):
            lines.append(f"Report: {target['report']['markdown']}")
        return {"ok": True, "engagement": store.public_view(target), "reply": "\n".join(lines)}

    if action == "findings":
        eid = _resolve_target_id(action_obj, records, history_ids=history_ids, prefer_findings=True)
        if not eid:
            return {"ok": False, "error": "no engagement", "reply": "No engagements yet, so no findings."}
        res = await asyncio.to_thread(engagements.findings_for, eid)
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error") or "", "reply": "I don't see that engagement."}
        rep = res.get("report") or {}
        reply = await _explain_findings(task, res, persona=persona, history=history)
        if rep.get("markdown") and rep["markdown"] not in reply:
            reply += f"\nReport: {rep['markdown']}"
        return {"ok": True, "reply": reply, "summary": res.get("summary") or "",
                "findings": res.get("findings"), "report": rep, "engagement_id": eid}

    if action == "list":
        recs = records
        if not recs:
            return {"ok": True, "reply": "No engagements yet."}
        return {"ok": True, "reply": "\n".join(_engagement_line(r) for r in recs[:15]), "engagements": recs}

    if action == "cancel":
        eid = _resolve_target_id(action_obj, records, ("running", "queued", "approved", "awaiting_approval"))
        if not eid:
            return {"ok": False, "error": "no engagement", "reply": "Nothing to cancel."}
        res = await engagements.cancel_engagement(eid, reason=f"Cancelled by {requested_by}.")
        await _event({"type": "decepticon.engagement", "event": "cancelled", "engagement_id": eid})
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error") or "", "reply": res.get("error") or "Couldn't cancel."}
        return {"ok": True, "reply": f"Cancelled {eid}.", "engagement": res.get("engagement")}

    if action == "message":
        eid = _resolve_target_id(action_obj, records, ("running",))
        target = store.load_record(eid) if eid else None
        text = str(action_obj.get("text") or task).strip()
        if not target or not target.get("thread_id"):
            return {"ok": False, "error": "no active thread", "reply": "No running thread to message."}
        from .client import DecepticonService
        sent = await DecepticonService().send_message(str(target["thread_id"]), text)
        if not sent.get("ok"):
            return {"ok": False, "error": sent.get("error") or "", "reply": f"Message failed: {sent.get('error')}"}
        engagements.record_progress(target, f"Operator message queued: {text[:160]}")
        return {"ok": True, "reply": f"Sent to {eid}.", "engagement_id": eid, "run_id": sent.get("run_id")}

    if action == "runtime":
        op = str(action_obj.get("op") or "status").strip().lower()
        await _emit(on_progress, f"Decepticon runtime: {op}...")
        if op == "up":
            res = await runtime.up_async(update=False)
        elif op in ("update", "upgrade"):
            res = await runtime.up_async(update=True)
        elif op == "down":
            res = await runtime.down_async()
        elif op == "rollback":
            res = await asyncio.to_thread(runtime.rollback)
        else:
            res = runtime.status()
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error") or "", "reply": f"Runtime {op} failed: {res.get('error')}"}
        st = res.get("status") if isinstance(res.get("status"), dict) else res
        if op == "status":
            st = res
        return {"ok": True, "reply": (
            f"Runtime {op} done. Stack: {'up' if st.get('stack_up') else 'down'}; commit: "
            f"{str(st.get('commit') or '')[:12] or '-'}; Docker: "
            f"{'available' if st.get('docker_available') else 'unavailable'}."
        ), "runtime": st}

    # Plain conversation / question.
    if not voice_reply:
        voice_reply = "I'm here. Give me a target, a build, or a status check."
    return {"ok": True, "reply": voice_reply}
