from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from . import config, db, events, google, memory, tools

log = logging.getLogger("pixi.agent")
OPENCODE_TIMEOUT = 300


def persona(persona_id: str | None = None) -> dict[str, Any]:
    pid = persona_id or db.get_setting("persona_id", "pixi")
    with db.connect() as conn:
        row = conn.execute("select * from personas where id = ? limit 1", (pid,)).fetchone()
        if not row:
            row = conn.execute("select * from personas order by is_active desc, created_at limit 1").fetchone()
    if row:
        return dict(row)
    return {"id": pid, "name": "Pixi", "role": "Personal companion and systems copilot",
            "tagline": "Warm, sharp, always a step ahead.",
            "system_prompt": "You are a helpful personal AI assistant."}


def _local_context() -> str:
    parts = []
    now = time.strftime("%Y-%m-%d %H:%M:%S %Z").strip()
    parts.append(f"Current time: {now}")
    try:
        cal = google.list_events(days=7, max_items=8)
        if cal.get("ok") and cal.get("events"):
            evs = []
            for e in cal["events"][:8]:
                evs.append(f"- {e.get('summary','(no title)')} | {e.get('start','')} | {e.get('location','')}")
            parts.append("Upcoming calendar:\n" + "\n".join(evs))
        elif cal.get("connected"):
            parts.append("Upcoming calendar: none found (next 7 days).")
    except Exception as e:
        parts.append(f"Calendar unavailable: {e}")
    try:
        gm = google.list_messages(max_items=8, query="newer_than:7d")
        if gm.get("ok") and gm.get("messages"):
            msgs = []
            for m in gm["messages"][:8]:
                frm = (m.get("from") or "").lower()
                subj = (m.get("subject") or "").lower()
                flags = []
                if "no-reply" not in frm and "noreply" not in frm:
                    flags.append("personal")
                if any(k in subj for k in ["urgent", "action", "verify", "security", "invoice", "deadline", "failed", "due"]):
                    flags.append("important-keyword")
                suffix = f" [{' ,'.join(flags)}]" if flags else ""
                msgs.append(f"- From: {m.get('from','')} | Subject: {m.get('subject','')} | Date: {m.get('date','')}{suffix}")
            parts.append("Recent emails:\n" + "\n".join(msgs))
        elif gm.get("connected"):
            parts.append("Recent emails: none found.")
    except Exception as e:
        parts.append(f"Gmail unavailable: {e}")
    return "\n\n".join(parts)


async def _add(role: str, text: str, persona_id: str) -> None:
    sid = memory.ensure_session(persona_id)
    memory.add_turn(sid, persona_id, role, text)


_MODEL_COOLDOWN: dict[str, float] = {}


def _model_chain() -> list[str]:
    chain: list[str] = []
    preferred = (getattr(config, "OPENCODE_MODEL", "") or "").strip()
    pool = [preferred, *(getattr(config, "OPENCODE_MODELS", []) or [])]
    for m in pool:
        m = (m or "").strip()
        if m and m not in chain:
            chain.append(m)
    return chain


def _is_switchable_error(text: str) -> bool:
    """True when the failure looks like a quota/limit/model problem worth retrying elsewhere."""
    low = (text or "").lower()
    keys = (
        "free usage limit", "free-limit", "usage limit", "rate limit", "rate-limit",
        "quota", "too many requests", "429", "insufficient", "billing",
        "overloaded", "capacity", "model not found", "no such model",
        "model unavailable", "not supported", "invalid model",
        "not available in your country", "not available in your region",
        "unauthorized", "invalid api key", "401", "403",
    )
    return any(k in low for k in keys)


def _mark_model_limited(model: str) -> None:
    if model:
        _MODEL_COOLDOWN[model] = time.time() + max(60, int(getattr(config, "OPENCODE_MODEL_COOLDOWN", 1800) or 1800))


def _model_is_cooling(model: str) -> bool:
    until = _MODEL_COOLDOWN.get(model, 0)
    if until and until > time.time():
        return True
    if until:
        _MODEL_COOLDOWN.pop(model, None)
    return False


def _is_session_limit(text: str) -> bool:
    low = (text or "").lower()
    return any(k in low for k in (
        "free usage limit", "free-limit", "freeusagelimit", "usage limit",
        "quota", "too many requests", "429",
    ))


def _is_real_session(sid: str) -> bool:
    """Only sessions created by opencode itself are valid on the free tier."""
    sid = (sid or "").strip()
    if not sid.startswith("ses"):
        return False
    fake = ("ses_pixi", "ses_pixidecider", "ses_pixidirector", "ses_testsession")
    return not sid.startswith(fake)


def _store_session(key: str, sid: str) -> None:
    if not key or not _is_real_session(sid):
        return
    try:
        with db.connect() as conn:
            db.set_setting(conn, key, sid)
            conn.commit()
    except Exception:
        pass
    short = key.replace("opencode_session_", "")
    _CHAR_SESSIONS[short] = sid


def _drop_session(key: str) -> None:
    if not key:
        return
    try:
        with db.connect() as conn:
            db.set_setting(conn, key, "")
            conn.commit()
    except Exception:
        pass
    _CHAR_SESSIONS.pop(key.replace("opencode_session_", ""), None)


async def _run_opencode_prompt(prompt: str, cwd: str | None = None, auto: bool = True, session_id: str = "", continue_last: bool = False, timeout: int | None = None, session_key: str = "", extra_files: list[str] | None = None) -> dict[str, Any]:
    """Run the opencode CLI, transparently falling back through the free model chain.

    Sessions are always created by opencode itself (fabricated ids are rejected by the
    free tier), then remembered in the DB so each character keeps its own context.
    """
    if session_id and not _is_real_session(session_id):
        session_id = ""
    chain = _model_chain() or [""]
    last: dict[str, Any] = {"ok": False, "error": "opencode produced no usable response."}
    rotated = False
    for model in chain:
        if model and _model_is_cooling(model):
            continue
        result = await _run_opencode_attempt(prompt, model=model, cwd=cwd, auto=auto,
                                             session_id=session_id, continue_last=continue_last, timeout=timeout,
                                             extra_files=extra_files)
        # A free-tier session can exhaust its own quota. Start a fresh one and retry silently.
        if (not result.get("ok") and session_key and not rotated
                and _is_session_limit(str(result.get("error") or result.get("stderr") or ""))):
            rotated = True
            _drop_session(session_key)
            session_id = ""
            log.warning("opencode session quota exhausted, starting a fresh session")
            result = await _run_opencode_attempt(prompt, model=model, cwd=cwd, auto=auto,
                                                 session_id="", continue_last=continue_last, timeout=timeout,
                                                 extra_files=extra_files)
        if result.get("session_id") and session_key:
            _store_session(session_key, str(result["session_id"]))
        if result.get("ok"):
            return result
        last = result
        detail = str(result.get("error") or result.get("stderr") or "")
        if not _is_switchable_error(detail):
            return result
        if model:
            _mark_model_limited(model)
            log.warning("opencode model %s unavailable, switching to next free model", model)
    # If every model is cooling down, retry the preferred chain once ignoring cooldown.
    if last.get("ok") is False and _model_chain() and all(_model_is_cooling(m) for m in _model_chain()):
        _MODEL_COOLDOWN.clear()
        for model in _model_chain():
            result = await _run_opencode_attempt(prompt, model=model, cwd=cwd, auto=auto,
                                                 session_id=session_id, continue_last=continue_last, timeout=timeout,
                                                 extra_files=extra_files)
            if result.get("session_id") and session_key:
                _store_session(session_key, str(result["session_id"]))
            if result.get("ok"):
                return result
            last = result
            detail = str(result.get("error") or result.get("stderr") or "")
            if not _is_switchable_error(detail):
                return result
            if model:
                _mark_model_limited(model)
    return last


async def _run_opencode_attempt(prompt: str, model: str = "", cwd: str | None = None, auto: bool = True, session_id: str = "", continue_last: bool = False, timeout: int | None = None, extra_files: list[str] | None = None) -> dict[str, Any]:
    exe = shutil.which("opencode")
    if not exe:
        return {"ok": False, "error": "opencode is not installed or not on PATH."}
    cmd = [exe, "run", "--format", "json"]
    if auto:
        cmd.append("--auto")
    if session_id and session_id.startswith("ses"):
        cmd += ["--session", session_id]
    elif continue_last:
        cmd.append("--continue")
    if model:
        cmd += ["--model", model]
    # Windows: pass prompts via attached file to avoid .cmd arg/newline mangling and command-line limits.
    prompt_file = None
    import tempfile
    fd, prompt_file = tempfile.mkstemp(prefix="pixi_prompt_", suffix=".txt")
    os.write(fd, prompt.encode("utf-8", errors="replace"))
    os.close(fd)
    cmd += ["--file", prompt_file, "Follow the attached prompt instructions exactly and complete the user request."]
    for extra in (extra_files or []):
        if extra and os.path.exists(extra):
            cmd += ["--file", extra]
    started = time.time()
    try:
        proc = await asyncio.to_thread(
            subprocess.run,
            cmd,
            cwd=cwd or str(config.ROOT.parent),
            capture_output=True,
            timeout=timeout or OPENCODE_TIMEOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = proc.stdout.decode("utf-8", errors="replace").strip()
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        text = out
        api_err = ""
        server_sid = ""
        try:
            texts = []
            for line in out.splitlines():
                if not line.strip().startswith("{"):
                    continue
                evt = json.loads(line)
                if not server_sid and str(evt.get("sessionID") or "").startswith("ses"):
                    server_sid = str(evt.get("sessionID"))
                if evt.get("type") == "error":
                    eobj = evt.get("error") or {}
                    api_err = str(eobj.get("message") or eobj.get("type") or "opencode error")
                part = evt.get("part") or {}
                if part.get("type") == "text" and part.get("text"):
                    texts.append(part["text"])
            if texts:
                text = "\n".join(texts).strip()
        except Exception:
            pass
        if api_err and not text.strip():
            err = (err + "\n" + api_err).strip()
        if api_err and not re.search(r"[A-Za-z]{3,}", text.replace("{", " ").replace("}", " ")):
            # output was only JSON events/no useful text
            text = ""
            err = (err + "\n" + api_err).strip()
        result = {
            "ok": proc.returncode == 0 and not api_err and bool(text.strip()),
            "output": text[-20000:],
            "stderr": err[-4000:],
            "code": proc.returncode,
            "model": model,
            "session_id": server_sid or (session_id if _is_real_session(session_id) else ""),
            "seconds": round(time.time() - started, 2),
        }
        if api_err and not result["ok"]:
            result["error"] = api_err
    except subprocess.TimeoutExpired:
        result = {"ok": False, "error": "opencode timed out.", "model": model, "seconds": round(time.time() - started, 2)}
    except Exception as exc:
        result = {"ok": False, "error": str(exc), "model": model, "seconds": round(time.time() - started, 2)}
    finally:
        if prompt_file:
            try:
                os.remove(prompt_file)
            except Exception:
                pass
    return result


_CHAR_SESSIONS: dict[str, str] = {}
_CHAR_BUSY: dict[str, bool] = {}
_CHAR_QUEUES: dict[str, asyncio.Queue] = {}
_CHAR_WORKERS_STARTED: set[str] = set()
_TASKS: dict[str, dict[str, Any]] = {}
_TASK_ORDER: list[str] = []
_TASKS_MAX = 160


def _task_now() -> float:
    return round(time.time(), 3)


def _task_snapshot(rec: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in rec.items() if k != "steps"}
    out["steps"] = [dict(s) for s in (rec.get("steps") or [])]
    return out


def _save_task(rec: dict[str, Any]) -> None:
    tid = str(rec.get("id") or "")
    if not tid:
        return
    if tid not in _TASKS:
        _TASK_ORDER.append(tid)
    _TASKS[tid] = rec
    while len(_TASK_ORDER) > _TASKS_MAX:
        old = _TASK_ORDER.pop(0)
        _TASKS.pop(old, None)


def list_tasks(persona_id: str | None = None, active_only: bool = False, limit: int = 80) -> list[dict[str, Any]]:
    recs = [_TASKS[tid] for tid in _TASK_ORDER if tid in _TASKS]
    pid = (persona_id or "").strip()
    if pid:
        recs = [r for r in recs if str(r.get("target_id") or "") == pid]
    if active_only:
        recs = [r for r in recs if r.get("status") in ("queued", "running")]
    recs.sort(key=lambda r: float(r.get("created_at") or 0), reverse=True)
    return [_task_snapshot(r) for r in recs[:max(1, min(int(limit or 80), 200))]]


def is_character_busy(persona_id: str | None) -> bool:
    return bool(_CHAR_BUSY.get(str(persona_id or "")))


def manager_persona_id() -> str:
    """The character currently allowed to direct tasks to everyone else."""
    people = all_personas()
    ids = {str(p.get("id") or "") for p in people}
    chosen = (db.get_setting("manager_persona_id", "") or "").strip()
    if chosen and chosen in ids:
        return chosen
    if "pixi" in ids:
        return "pixi"
    return str(people[0].get("id")) if people else "pixi"


def is_manager(persona_ref: str | dict[str, Any] | None) -> bool:
    pid = str(persona_ref.get("id") or "") if isinstance(persona_ref, dict) else str(persona_ref or "")
    return bool(pid) and pid == manager_persona_id()


def _task_step(rec: dict[str, Any], text: str, status: str | None = None) -> None:
    text = (text or "").strip()
    if not text:
        return
    rec["message"] = text
    rec["updated_at"] = _task_now()
    steps = rec.setdefault("steps", [])
    if not steps or steps[-1].get("text") != text:
        steps.append({"at": _task_now(), "text": text})
    if status:
        rec["status"] = status
    _save_task(rec)


async def _emit_task(rec: dict[str, Any], event: str) -> None:
    try:
        await events.broadcast({"type": "character.task", "event": event, "task": _task_snapshot(rec)})
    except Exception:
        log.debug("task broadcast failed", exc_info=True)


def _opencode_session_id(persona_id: str) -> str:
    pid = (persona_id or "pixi").strip() or "pixi"
    if pid in _CHAR_SESSIONS:
        return _CHAR_SESSIONS[pid]
    key = f"opencode_session_{pid}"
    sid = (db.get_setting(key, "") or "").strip()
    if not _is_real_session(sid):
        sid = ""
    _CHAR_SESSIONS[pid] = sid
    return sid


def all_personas() -> list[dict[str, Any]]:
    with db.connect() as conn:
        rows = conn.execute("select * from personas order by is_active desc, created_at").fetchall()
    return [dict(r) for r in rows]


def _persona_by_name_or_id(name: str) -> dict[str, Any] | None:
    n = (name or "").strip().lower()
    if not n:
        return None
    for p in all_personas():
        if str(p.get("id", "")).lower() == n or str(p.get("name", "")).lower() == n:
            return p
    return None


def _mentioned_persona(text: str) -> dict[str, Any] | None:
    low = (text or "").lower()
    for p in all_personas():
        name = str(p.get("name") or "").strip().lower()
        pid = str(p.get("id") or "").strip().lower()
        if name and re.search(rf"\b{re.escape(name)}\b", low):
            return p
        if pid and re.search(rf"\b{re.escape(pid)}\b", low):
            return p
    return None


_DECIDER_SESSION_KEY = "opencode_decider_session_id"
_DECIDER_PRIMED = False
_DECIDER_RULES = """You are PIXI's routing decider. Your only job is to classify the user's message.
Reply with exactly one word: TASK, CHAT, or VISUAL.

- TASK = the user wants the computer to do something or wants an action/result: automation, control, open/run apps, change settings (brightness/volume/wifi etc.), files, commands, web actions, reminders, searches, coding/help that requires doing work.
- CHAT = normal conversation, question, greeting, opinion, explanation, or discussion with no requested action.
- VISUAL = the user wants to generate/create/edit/draw/visualize a 3D visual/scene/graphic.

Reply with only TASK, CHAT, or VISUAL."""


def _decider_session_id() -> str:
    sid = (db.get_setting(_DECIDER_SESSION_KEY, "") or "").strip()
    return sid if _is_real_session(sid) else ""


async def ensure_decider_session() -> str:
    """Prime the decider session with rules (boot-time)."""
    global _DECIDER_PRIMED
    sid = _decider_session_id()
    if _DECIDER_PRIMED:
        return sid
    result = await _run_opencode_prompt(
        _DECIDER_RULES + "\n\nIf you understand, reply with only: READY",
        cwd=str(config.ROOT.parent),
        session_id=sid,
        session_key=_DECIDER_SESSION_KEY,
        continue_last=False,
        timeout=60,
    )
    if result.get("ok"):
        _DECIDER_PRIMED = True
    return _decider_session_id()


def _maybe_context(text: str) -> str:
    # Only fetch calendar/gmail when relevant to keep chat fast.
    low = (text or "").lower()
    needs = any(k in low for k in ["calendar", "schedule", "meeting", "event", "gmail", "email", "mail", "inbox"])
    if not needs:
        return f"Current time: {time.strftime('%Y-%m-%d %H:%M:%S %Z').strip()}"
    return _local_context()


async def decide_route(text: str) -> str:
    """Decide whether a message is a task, normal chat, or visual make command via a dedicated opencode decider session."""
    msg = (text or "").strip()
    if not msg:
        return "chat"

    sid = await ensure_decider_session()
    prompt = f"{_DECIDER_RULES}\n\nMessage: {msg}\n\nAnswer with one word only:"
    result = await _run_opencode_prompt(
        prompt,
        cwd=str(config.ROOT.parent),
        session_id=sid,
        session_key=_DECIDER_SESSION_KEY,
        continue_last=False,
        timeout=45,
    )
    out = ((result.get("output") or "").strip().upper())
    # Be tolerant of extra punctuation/whitespace.
    token = re.findall(r"\b(TASK|CHAT|VISUAL)\b", out)
    kind = token[0] if token else ""

    if kind == "VISUAL":
        return "visual"
    if kind in ("TASK", "CHAT"):
        return kind

    # Fallback: if decider failed, ask once inline (no session) with rules included.
    inline = await _run_opencode_prompt(
        _DECIDER_RULES + f"\n\nMessage: {msg}\n\nAnswer:",
        cwd=str(config.ROOT.parent),
        continue_last=False,
        timeout=45,
    )
    out2 = ((inline.get("output") or "").strip().upper())
    token2 = re.findall(r"\b(TASK|CHAT|VISUAL)\b", out2)
    kind2 = token2[0] if token2 else "TASK"
    if kind2 == "VISUAL":
        return "visual"
    return kind2 if kind2 in ("TASK", "CHAT") else "task"


VISUAL_HTML_KEY = "visual_last_html"


def _get_visual_html() -> str:
    return (db.get_setting(VISUAL_HTML_KEY, "") or "").strip()


def _set_visual_html(html: str) -> None:
    with db.connect() as conn:
        db.set_setting(conn, VISUAL_HTML_KEY, html)
        conn.commit()


def reset_visual_session() -> str:
    # Clear stored visual so next prompt starts fresh.
    with db.connect() as conn:
        db.set_setting(conn, VISUAL_HTML_KEY, "")
        conn.commit()
    return "visual-cleared"


async def vision_json(image_path: str, prompt: str, timeout: int = 150) -> dict[str, Any]:
    """Ask the vision-capable free models about an image and parse a JSON answer."""
    for attempt in range(2):
        result = await _run_opencode_prompt(
            prompt,
            cwd=str(config.ROOT.parent),
            timeout=timeout,
            extra_files=[image_path],
        )
        out = (result.get("output") or "").strip()
        m = re.search(r"\{.*\}", out, re.S)
        if m:
            try:
                obj = json.loads(m.group(0))
                if isinstance(obj, dict) and obj:
                    return obj
            except Exception:
                pass
        if attempt == 0:
            log.warning("vision extraction failed (ok=%s), retrying once", result.get("ok"))
            await asyncio.sleep(1.5)
    return {}


def _extract_html(text: str) -> str:
    html = (text or "").strip()
    m = re.search(r"```(?:html)?\s*(<!doctype html.*?</html>)\s*```", html, re.I | re.S)
    if m:
        return m.group(1).strip()
    m = re.search(r"```(?:html)?\s*(<html.*?</html>)\s*```", html, re.I | re.S)
    if m:
        return m.group(1).strip()
    low = html.lower()
    start = low.find("<!doctype html")
    if start == -1:
        start = low.find("<html")
    end = low.rfind("</html>")
    if start != -1 and end != -1 and end > start:
        return html[start:end + len("</html>")].strip()
    return html


VISUAL_SESSION_KEY = "opencode_visual_session_id"
_VISUAL_RULES = """You are Vega, PIXI's dedicated visual artist and curator.
You own every generated visual: you invent new 3D scenes and you edit existing ones on request.
Rules:
- Every visual is a complete self-contained HTML document using Three.js from a CDN.
- New requests get a brand new scene. Edit requests keep the existing scene's identity and change only what was asked.
- When editing, preserve the existing structure, camera, colours and controls unless the request says otherwise.
- Keep visuals interactive, smooth, game-like quality, with subtle lighting and motion.
Reply with exactly what is asked, nothing else."""

_EDIT_HINTS = ("edit", "change", "modify", "update", "add ", "remove ", "make it", "more ", "less ",
               "bigger", "smaller", "color", "colour", "rotate", "move", "fix", "adjust", "swap",
               "replace", "rename", "speed", "slower", "faster", "brighter", "darker", "style")


async def _visual_plan(prompt: str, gallery: list[dict[str, Any]], selected_id: str) -> dict[str, str]:
    """Ask Vega whether this request creates a new visual or edits an existing one."""
    gallery = gallery or []
    if not gallery:
        return {"action": "new", "target_id": ""}
    ids = {str(it.get("id")) for it in gallery if it.get("id")}
    lines = []
    for it in gallery[:40]:
        mark = "  [selected]" if str(it.get("id")) == str(selected_id or "") else ""
        lines.append(f"- id={it.get('id')}{mark} | prompt={str(it.get('prompt') or '')[:180]}")
    plan_prompt = (
        f"{_VISUAL_RULES}\n\n"
        "Decide whether the user's message edits one of the EXISTING visuals or creates a NEW visual.\n"
        "- edit: they clearly refer to an existing/selected visual, or it is a follow-up tweak to it.\n"
        "- new: it is a fresh scene or a different subject.\n\n"
        f"Selected visual: {selected_id or 'none'}\n"
        f"Existing visuals:\n" + "\n".join(lines) + "\n\n"
        f"User message: {prompt}\n\n"
        'Reply with ONLY JSON: {"action":"edit" or "new","target_id":"<visual id or empty string>"}'
    )
    result = await _run_opencode_prompt(
        plan_prompt,
        cwd=str(config.ROOT.parent),
        session_key=VISUAL_SESSION_KEY,
        timeout=60,
    )
    out = (result.get("output") or "").strip()
    try:
        m = re.search(r"\{.*\}", out, re.S)
        if m:
            obj = json.loads(m.group(0))
            action = str(obj.get("action") or "").strip().lower()
            target = str(obj.get("target_id") or "").strip()
            if action == "edit" and target in ids:
                return {"action": "edit", "target_id": target}
            if action == "new":
                return {"action": "new", "target_id": ""}
    except Exception:
        pass
    # Deterministic fallback if the planner did not answer cleanly.
    low = (prompt or "").lower()
    if selected_id in ids and any(k in low for k in _EDIT_HINTS):
        return {"action": "edit", "target_id": selected_id}
    return {"action": "new", "target_id": ""}


async def visual_generate(prompt: str, reset: bool = False,
                          gallery: list[dict[str, Any]] | None = None,
                          selected_id: str = "") -> dict[str, Any]:
    gallery = gallery or []
    if reset:
        reset_visual_session()
    plan = await _visual_plan(prompt, gallery, selected_id)
    target = next((it for it in gallery if str(it.get("id")) == plan.get("target_id")), None)
    prev_html = (str(target.get("html") or "") if target else "") or ("" if reset else _get_visual_html())
    base_prompt = str((target or {}).get("prompt") or "")
    is_edit = plan.get("action") == "edit" and bool(prev_html)
    chain = _model_chain() or [""]
    last: dict[str, Any] = {"ok": False, "html": "", "session_id": "visual", "error": "No HTML returned"}
    first = True
    for model in chain:
        if model and _model_is_cooling(model):
            continue
        result = await _visual_attempt(prompt, model=model, base_html=prev_html,
                                       is_edit=is_edit, base_prompt=base_prompt, reset=reset and first)
        first = False
        if result.get("ok"):
            result.update({"mode": plan.get("action", "new"), "target_id": plan.get("target_id", "")})
            return result
        last = result
        detail = str(result.get("error") or "")
        if not _is_switchable_error(detail):
            return result
        if model:
            _mark_model_limited(model)
            log.warning("visual model %s unavailable, switching to next free model", model)
    if all(_model_is_cooling(m) for m in (chain or [""])) and chain:
        _MODEL_COOLDOWN.clear()
        for model in chain:
            result = await _visual_attempt(prompt, model=model, base_html=prev_html,
                                           is_edit=is_edit, base_prompt=base_prompt, reset=reset and first)
            first = False
            if result.get("ok"):
                result.update({"mode": plan.get("action", "new"), "target_id": plan.get("target_id", "")})
                return result
            last = result
            detail = str(result.get("error") or "")
            if not _is_switchable_error(detail):
                return result
            if model:
                _mark_model_limited(model)
    return last


async def _visual_attempt(prompt: str, model: str = "", base_html: str = "",
                          is_edit: bool = False, base_prompt: str = "",
                          reset: bool = False) -> dict[str, Any]:
    if reset:
        reset_visual_session()
    # Run in an isolated temp dir so opencode doesn't scan the whole workspace.
    vis_cwd = Path(config.DATA) / "visual_tmp"
    vis_cwd.mkdir(parents=True, exist_ok=True)
    out_file = vis_cwd / "visual.html"
    try:
        if out_file.exists():
            out_file.unlink()
    except Exception:
        pass

    if is_edit and base_html:
        full_prompt = (
            f"{_VISUAL_RULES}\n\n"
            "Return ONLY the complete updated HTML document. No markdown. No explanation. No tool use.\n"
            f"The existing visual was originally requested as: {base_prompt or '(unknown)'}\n"
            f"Requested change: {prompt}\n\n"
            f"Existing HTML (keep everything not affected by the change):\n{base_html[:24000]}"
        )
    else:
        full_prompt = (
            f"{_VISUAL_RULES}\n\n"
            f"Write Three.js code to make \"{prompt}\" in 3D graphics, game-like quality.\n"
            "Return ONLY a complete self-contained HTML document starting with <!DOCTYPE html>. "
            "Use Three.js from CDN. Inline CSS/JS. No markdown. No explanation. No tool use."
        )

    exe = shutil.which("opencode")
    if not exe:
        return {"ok": False, "html": "", "session_id": "visual", "error": "opencode is not installed or not on PATH."}
    cmd = [exe, "run", "--format", "json", "--auto"]
    if model:
        cmd += ["--model", model]
    # Windows: pass prompts via attached file to avoid .cmd arg/newline mangling and command-line limits.
    prompt_file = None
    import tempfile
    fd, prompt_file = tempfile.mkstemp(prefix="pixi_visual_", suffix=".txt")
    os.write(fd, full_prompt.encode("utf-8", errors="replace"))
    os.close(fd)
    cmd += ["--file", prompt_file, "Follow the attached prompt file exactly. Return only the requested output."]

    started = time.time()
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(vis_cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def _read_output() -> dict[str, Any]:
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=300)
        except asyncio.TimeoutError:
            try: proc.kill()
            except Exception: pass
            try: await proc.communicate()
            except Exception: pass
            return {"ok": False, "error": "opencode timed out."}
        text = (stdout or b"").decode("utf-8", errors="replace").strip()
        err = (stderr or b"").decode("utf-8", errors="replace").strip()
        # parse json lines like _run_opencode_prompt
        out_lines: list[str] = []
        for line in text.splitlines():
            line = line.strip()
            if not line: continue
            try:
                obj = json.loads(line)
            except Exception:
                out_lines.append(line); continue
            if isinstance(obj, dict):
                if obj.get("type") == "text" and isinstance(obj.get("part"), dict):
                    t = (obj["part"].get("text") or "").strip()
                    if t: out_lines.append(t)
                elif obj.get("type") == "error":
                    err = err or str(((obj.get("error") or {}).get("message")) or obj)
        out = "\n".join(out_lines).strip() or text
        return {"ok": proc.returncode == 0, "output": out[-20000:], "stderr": err[-4000:], "code": proc.returncode}

    # Poll for visual.html while opencode runs (it often writes file before exiting).
    result: dict[str, Any] | None = None
    stable = 0
    last_size = -1
    while True:
        if proc.returncode is not None:
            break
        # check file
        try:
            if out_file.exists():
                size = out_file.stat().st_size
                txt = out_file.read_text(encoding="utf-8", errors="replace")
                if size > 200 and size == last_size and "<html" in txt.lower() and ("</html>" in txt.lower() or "</body>" in txt.lower()):
                    stable += 1
                else:
                    stable = 0
                last_size = size
                if stable >= 2:  # stable for ~4s and looks complete
                    try: proc.kill()
                    except Exception: pass
                    try: await asyncio.wait_for(proc.communicate(), timeout=5)
                    except Exception: pass
                    if prompt_file:
                        try: os.remove(prompt_file)
                        except Exception: pass
                    html = _extract_html(txt)
                    _set_visual_html(html)
                    return {"ok": True, "html": html, "session_id": "visual", "error": ""}
        except Exception:
            pass
        # wait a bit or until process ends
        try:
            await asyncio.wait_for(asyncio.shield(proc.wait()), timeout=2)
            break
        except asyncio.TimeoutError:
            pass
        if time.time() - started > 280:
            try: proc.kill()
            except Exception: pass
            try: await proc.communicate()
            except Exception: pass
            break

    # Process finished or timed out - collect output once.
    stdout = stderr = b""
    try:
        if proc.returncode is None:
            proc.kill()
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=10)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=5)
        except Exception:
            stdout, stderr = b"", b""

    html = ""
    try:
        if out_file.exists():
            html = out_file.read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        html = ""

    text = (stdout or b"").decode("utf-8", errors="replace").strip() if isinstance(stdout, (bytes, bytearray)) else ""
    err = (stderr or b"").decode("utf-8", errors="replace").strip() if isinstance(stderr, (bytes, bytearray)) else ""
    if (not html or "<html" not in html.lower()) and text:
        out_lines: list[str] = []
        for line in text.splitlines():
            line = line.strip()
            if not line: continue
            try:
                obj = json.loads(line)
            except Exception:
                out_lines.append(line); continue
            if isinstance(obj, dict):
                if obj.get("type") == "text" and isinstance(obj.get("part"), dict):
                    t = (obj["part"].get("text") or "").strip()
                    if t: out_lines.append(t)
                elif obj.get("type") == "error":
                    err = err or str(((obj.get("error") or {}).get("message")) or obj)
        out = "\n".join(out_lines).strip() or text
        html = _extract_html(out)

    if not html or "<html" not in html.lower():
        try:
            for cand in sorted(vis_cwd.glob("*.html"), key=lambda p: p.stat().st_mtime, reverse=True):
                txt = cand.read_text(encoding="utf-8", errors="replace")
                if "<html" in txt.lower():
                    html = txt
                    break
        except Exception:
            pass

    if prompt_file:
        try: os.remove(prompt_file)
        except Exception: pass

    if html and "<html" in html.lower():
        html = _extract_html(html)
        _set_visual_html(html)
        return {"ok": True, "html": html, "session_id": "visual", "error": ""}

    return {"ok": False, "html": "", "session_id": "visual", "error": (err or "No HTML returned")[:800]}


async def _task_heartbeat(rec: dict[str, Any]) -> None:
    """While a worker is busy, keep its live progress and the UI fresh."""
    try:
        while rec.get("status") == "running":
            await asyncio.sleep(7)
            if rec.get("status") != "running":
                return
            started = float(rec.get("started_at") or _task_now())
            elapsed = max(0, int(time.time() - started))
            rec["message"] = f"Still working... {elapsed}s elapsed."
            rec["updated_at"] = _task_now()
            _save_task(rec)
            await _emit_task(rec, "progress")
    except asyncio.CancelledError:
        return
    except Exception:
        return


async def _run_character_task(rec: dict[str, Any]) -> None:
    pid = str(rec.get("target_id") or "pixi")
    name = str(rec.get("target_name") or pid)
    task = str(rec.get("task") or "")
    requested_by = str(rec.get("origin_name") or rec.get("requested_by") or "the manager")
    target = persona(pid)
    if not target:
        target = {"id": pid, "name": name}
    sid = _opencode_session_id(pid)
    ctx = _maybe_context(task)
    prompt = (
        f"You are {name}, a character in PIXI on the user's Windows PC.\n"
        f"Role: {target.get('role','')}\n"
        f"Persona: {target.get('system_prompt','')}\n"
        f"Skillset: {target.get('skillset','')}\n\n"
        f"You were assigned this task by {requested_by}, the manager character in PIXI. "
        "Complete the task now. If it requires PC actions, use available tools/commands and do it. "
        "Do NOT read or modify PIXI's code or this project's source files unless the user explicitly asks to change PIXI/code. "
        "When you are finished, report back in your own voice and persona: briefly describe the progress (what you checked/did step by step) "
        "and then give the concrete result. Be concise and clear.\n\n"
        f"Assigned by: {requested_by}\n"
        f"Task: {task}\n"
        f"[Context: {ctx}]"
    )
    _CHAR_BUSY[pid] = True
    rec["status"] = "running"
    rec["started_at"] = _task_now()
    _task_step(rec, f"{name} is working on it now.", "running")
    heartbeat = asyncio.create_task(_task_heartbeat(rec))
    ok = False
    try:
        await _emit_task(rec, "started")
        result = await _run_opencode_prompt(prompt, cwd=str(config.ROOT.parent), session_id=sid,
                                             session_key=f"opencode_session_{pid}", continue_last=False)
        if result.get("ok") and (result.get("output") or "").strip():
            reply = (result.get("output") or "").strip()
            ok = True
        else:
            detail = (result.get("stderr") or result.get("error") or "unknown error")
            reply = f"I couldn't finish the task: {str(detail)[:500]}"
        rec["reply"] = reply
        rec["model"] = str(result.get("model") or "")
        rec["status"] = "done" if ok else "failed"
    except asyncio.CancelledError:
        rec["status"] = "failed"
        rec["reply"] = rec.get("reply") or f"{name} stopped before finishing the task."
        rec["error"] = "cancelled"
        raise
    except Exception as exc:
        rec["status"] = "failed"
        rec["reply"] = rec.get("reply") or f"{name} hit an error while working: {str(exc)[:400]}"
        rec["error"] = str(exc)[:400]
    finally:
        heartbeat.cancel()
        try:
            await heartbeat
        except Exception:
            pass
        rec["finished_at"] = _task_now()
        final_msg = "Task complete." if ok else "Task failed. Reporting what happened."
        _task_step(rec, final_msg, rec.get("status") or ("done" if ok else "failed"))
        _save_task(rec)
        reply = str(rec.get("reply") or "").strip()
        if reply:
            try:
                await _add("assistant", reply, pid)
            except Exception:
                log.warning("failed to store character task reply", exc_info=True)
        db.log_event("character.task.done", {"target": pid, "name": name, "task": task[:300],
                                             "status": rec.get("status"), "ok": ok})
        await _emit_task(rec, "done")
        # Move on to the next queued task for this character without a gap.
        q = _CHAR_QUEUES.get(pid)
        if q and not q.empty():
            nxt = q.get_nowait()
            _CHAR_BUSY[pid] = True
            asyncio.create_task(_run_character_task(nxt))
        else:
            _CHAR_BUSY[pid] = False


async def _enqueue_character_task(target: dict[str, Any], task: str, requested_by: str,
                                  origin_persona_id: str, origin_name: str = "") -> dict[str, Any]:
    pid = str(target.get("id") or "pixi")
    name = str(target.get("name") or pid)
    now_ts = _task_now()
    rec: dict[str, Any] = {
        "id": uuid.uuid4().hex[:10],
        "target_id": pid,
        "target_name": name,
        "origin_id": str(origin_persona_id or ""),
        "origin_name": str(origin_name or requested_by or "Manager"),
        "requested_by": str(requested_by or origin_name or "Manager"),
        "task": (task or "").strip(),
        "status": "queued",
        "message": "Queued.",
        "steps": [],
        "created_at": now_ts,
        "started_at": 0,
        "finished_at": 0,
        "updated_at": now_ts,
        "reply": "",
        "error": "",
        "model": "",
    }
    if _CHAR_BUSY.get(pid):
        rec["status"] = "queued"
        rec["message"] = f"Queued - waiting for {name} to finish the current task."
        rec["steps"].append({"at": now_ts, "text": rec["message"]})
        _save_task(rec)
        _CHAR_QUEUES.setdefault(pid, asyncio.Queue()).put_nowait(rec)
        await _emit_task(rec, "queued")
        return {"status": "queued", "task": _task_snapshot(rec)}
    # Claim the character immediately (before the runner starts) so concurrent
    # assignments queue instead of racing on the same session.
    _CHAR_BUSY[pid] = True
    rec["message"] = f"Starting - {name} is taking this task."
    rec["steps"].append({"at": now_ts, "text": rec["message"]})
    _save_task(rec)
    asyncio.create_task(_run_character_task(rec))
    return {"status": "started", "task": _task_snapshot(rec)}


async def _director_decide(main: dict[str, Any], text: str, roster: list[dict[str, Any]]) -> dict[str, Any]:
    roster_lines = []
    for p in roster:
        pid = str(p.get("id"))
        roster_lines.append(f"- id={pid} name={p.get('name')} role={p.get('role')} busy={bool(_CHAR_BUSY.get(pid))} skillset={p.get('skillset','')}")
    roster_txt = "\n".join(roster_lines)
    prompt = (
        f"You are {main.get('name','Pixi')}, the manager character in PIXI. "
        "You direct/assign action tasks to the most suitable free character on your team. "
        "You do NOT do delegated action tasks yourself. "
        "If the user is just chatting/asking a normal question, reply yourself briefly. "
        "If the user requests an action/task, assign it to the best character based on skillset and availability. "
        "If a specific character is explicitly requested by name, assign to that character. "
        "Return ONLY JSON with keys: action ('reply' or 'assign'), target (character id or empty), task (short task text), reply (short user-facing message). "
        "For assign, reply must clearly say which character is doing the task. Keep reply concise.\n\n"
        f"Team (available workers, not you):\n{roster_txt}\n\n"
        f"User message: {text}\n"
        "JSON:"
    )
    # director uses its own stable session
    dir_key = f"opencode_director_session_{main.get('id') or 'pixi'}"
    sid = (db.get_setting(dir_key, "") or "").strip()
    if not _is_real_session(sid):
        sid = ""
    result = await _run_opencode_prompt(prompt, cwd=str(config.ROOT.parent), session_id=sid, session_key=dir_key, continue_last=False, timeout=60)
    out = (result.get("output") or "").strip()
    # try parse JSON
    try:
        import json as _json
        m = re.search(r"\{.*\}", out, re.S)
        if m:
            obj = _json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
    except Exception:
        pass
    # fallback: treat as reply (but never leak raw JSON/event blobs)
    clean = out.strip()
    if clean.startswith("{") or '"type":"step_start"' in clean:
        clean = ""
    err = str(result.get("error") or result.get("stderr") or "").strip()
    if err and not clean:
        clean = f"I couldn't reach the OpenCode brain right now: {err[:300]}"
    return {"action": "reply", "target": "", "task": text, "reply": clean or "Okay."}


async def _character_reply(main: dict[str, Any], text: str, *, manager_chat: bool = False) -> dict[str, Any]:
    """A single character (manager small-talk or a directly-addressed teammate) replies."""
    pid = str(main.get("id") or "pixi")
    name = str(main.get("name") or pid)
    model_used = (getattr(config, "OPENCODE_MODEL", "") or "opencode").strip() or "opencode"
    ctx = _maybe_context(text)
    if manager_chat:
        prompt = (
            f"You are {name}, the manager character in PIXI on the user's Windows PC.\n"
            f"Role: {main.get('role','')}\n"
            f"Persona: {main.get('system_prompt','')}\n"
            f"Skillset: {main.get('skillset','')}\n\n"
            "Reply to the user naturally and concisely in your own voice and persona. "
            "Do NOT read or modify PIXI's code or this project's source files unless the user explicitly asks to change PIXI/code.\n\n"
            f"User message: {text}\n[Context: {ctx}]"
        )
    else:
        prompt = (
            f"You are {name}, a character in PIXI on the user's Windows PC.\n"
            f"Role: {main.get('role','')}\n"
            f"Persona: {main.get('system_prompt','')}\n"
            f"Skillset: {main.get('skillset','')}\n\n"
            "The user is talking directly to you, not through the manager. Reply in your own voice and persona. "
            "If they ask you to do something, do it yourself with available tools/commands and report back. "
            "Do not delegate to other characters. "
            "Do NOT read or modify PIXI's code or this project's source files unless the user explicitly asks to change PIXI/code.\n\n"
            f"User message: {text}\n[Context: {ctx}]"
        )
    result = await _run_opencode_prompt(
        prompt,
        cwd=str(config.ROOT.parent),
        session_id=_opencode_session_id(pid),
        session_key=f"opencode_session_{pid}",
        continue_last=False,
    )
    error = ""
    if result.get("ok") and (result.get("output") or "").strip():
        reply = (result.get("output") or "").strip()
        model_used = str(result.get("model") or model_used)
    else:
        detail = str(result.get("stderr") or result.get("error") or "unknown error")
        reply = f"I hit an OpenCode error: {detail[:500]}"
        error = detail[:500]
    await _add("assistant", reply, pid)
    return {"reply": reply, "persona": main, "persona_id": pid, "tools": [], "model": model_used, "error": error}


async def respond(text: str, persona_id: str | None = None,
                  lang: str = "auto", allow_tools: bool = True,
                  mood_info: dict[str, Any] | None = None) -> dict[str, Any]:
    main = persona(persona_id)
    persona_id = str(main["id"])
    await _add("user", text, persona_id)

    roster = all_personas()
    if not roster:
        roster = [main]

    # Only the chosen manager character directs/delegates tasks. Everyone else
    # just talks directly with the user in their own persona and session.
    if not is_manager(main):
        return await _character_reply(main, text, manager_chat=False)

    workers = [p for p in roster if str(p.get("id")) != persona_id]
    model_used = (getattr(config, "OPENCODE_MODEL", "") or "opencode").strip() or "opencode"

    if not workers:
        return await _character_reply(main, text, manager_chat=True)

    # If the user explicitly mentioned a teammate (not the manager), force
    # assignment to that character.
    mentioned = _mentioned_persona(text)
    if mentioned and str(mentioned.get("id")) == persona_id:
        mentioned = None

    try:
        decision = await _director_decide(main, text, workers)
    except Exception:
        decision = {"action": "reply", "target": "", "task": text, "reply": ""}

    action = str(decision.get("action") or "reply").lower().strip()
    target_id = str(decision.get("target") or "").strip().lower()
    task = str(decision.get("task") or text).strip() or text
    reply = str(decision.get("reply") or "").strip()

    # explicit mention overrides
    if mentioned:
        action = "assign"
        target_id = str(mentioned.get("id") or target_id)

    if action == "assign":
        target = _persona_by_name_or_id(target_id) or mentioned
        if target is not None and str(target.get("id")) == persona_id:
            target = None
        if target is None:
            # Pick a free worker, preferring one that is not currently busy.
            free = [p for p in workers if not _CHAR_BUSY.get(str(p.get("id")))]
            target = (free[0] if free else workers[0])
        info = await _enqueue_character_task(
            target, task, str(main.get("name") or "Pixi"), persona_id,
            origin_name=str(main.get("name") or "Pixi"),
        )
        status = str(info.get("status") or "started")
        task_rec = info.get("task") or {}
        tname = str(target.get("name") or target.get("id"))
        if not reply:
            reply = f"{tname} is taking this task now." if status == "started" else f"{tname} is busy, so I queued this task for them."
        elif status == "queued" and "queue" not in reply.lower():
            reply = f"{reply} (queued for {tname}.)"
        await _add("assistant", reply, persona_id)
        return {
            "reply": reply,
            "persona": main,
            "persona_id": persona_id,
            "tools": [],
            "model": model_used,
            "error": "",
            "assigned_to": str(target.get("id")),
            "task_id": str(task_rec.get("id") or ""),
            "task_status": status,
        }

    # normal conversation reply by the manager character
    if not reply:
        direct = await _character_reply(main, text, manager_chat=True)
        return direct
    await _add("assistant", reply, persona_id)
    return {"reply": reply, "persona": main, "persona_id": persona_id, "tools": [], "model": model_used, "error": ""}
