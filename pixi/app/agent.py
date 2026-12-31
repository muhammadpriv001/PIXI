from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from . import (agent_s, config, db, events, freefall, google, grok, memory,
               monitor, noca, orchestrator, spotify, tools, verification, whatsapp)

log = logging.getLogger("pixi.agent")
OPENCODE_TIMEOUT = 300
# Default timeout for an opencode run when the caller does not pass one.
MODEL_ATTEMPT_TIMEOUT = OPENCODE_TIMEOUT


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


_GOOGLE_CTX_CACHE: tuple[float, str] = (0.0, "")
_GOOGLE_CTX_TTL = 45.0


async def _google_context(max_items: int = 8) -> str:
    """Fetch live Google Calendar & Gmail context asynchronously with a short TTL cache."""
    global _GOOGLE_CTX_CACHE
    if not google.connected():
        _GOOGLE_CTX_CACHE = (0.0, "")
        return ""
    now_ts = time.monotonic()
    cached_ts, cached_val = _GOOGLE_CTX_CACHE
    if cached_val and (now_ts - cached_ts) < _GOOGLE_CTX_TTL:
        return cached_val

    parts: list[str] = []
    try:
        cal_res, gm_res = await asyncio.wait_for(
            asyncio.gather(
                google.list_upcoming_events(max_items=max_items),
                google.list_recent_emails(max_items=max_items),
                return_exceptions=True,
            ),
            timeout=12.0,
        )
    except Exception as exc:
        return f"Google context timed out: {exc}"

    if isinstance(cal_res, Exception):
        parts.append(f"Calendar unavailable: {cal_res}")
    elif cal_res:
        evs = []
        for e in cal_res[:max_items]:
            loc = f" | {e.get('location')}" if e.get("location") else ""
            evs.append(f"- {e.get('summary', '(no title)')} | {e.get('start', '')}{loc}")
        parts.append("Upcoming calendar:\n" + "\n".join(evs))
    else:
        parts.append("Upcoming calendar: none found.")

    if isinstance(gm_res, Exception):
        parts.append(f"Gmail unavailable: {gm_res}")
    elif gm_res:
        msgs = []
        for m in gm_res[:max_items]:
            frm = (m.get("from") or "").lower()
            subj = (m.get("subject") or "").lower()
            flags = []
            if "no-reply" not in frm and "noreply" not in frm:
                flags.append("personal")
            if any(k in subj for k in ["urgent", "action", "verify", "security", "invoice", "deadline", "failed", "due"]):
                flags.append("important-keyword")
            suffix = f" [{', '.join(flags)}]" if flags else ""
            msgs.append(f"- From: {m.get('from', '')} | Subject: {m.get('subject', '')} | Date: {m.get('date', '')}{suffix}")
        parts.append("Recent emails:\n" + "\n".join(msgs))
    else:
        parts.append("Recent emails: none found.")

    out = "\n\n".join(parts)
    _GOOGLE_CTX_CACHE = (time.monotonic(), out)
    return out


def _local_context() -> str:
    parts = []
    now = time.strftime("%Y-%m-%d %H:%M:%S %Z").strip()
    parts.append(f"Current time: {now}")
    try:
        from . import secondbrain
        sb = secondbrain.context_prompt(2500)
        if sb:
            parts.append(sb)
    except Exception:
        pass
    try:
        line, _items = monitor.briefing_line(limit=3)
        if line:
            parts.append("Proactive notices: " + line)
    except Exception:
        pass
    try:
        from . import visual_intelligence
        vc = visual_intelligence.get_service().context_summary()
        if vc:
            parts.append("Live visual intelligence (shared camera):\n" + vc)
    except Exception:
        pass
    return "\n\n".join(parts)


async def _add(role: str, text: str, persona_id: str) -> None:
    sid = memory.ensure_session(persona_id)
    tid = memory.add_turn(sid, persona_id, role, text)
    if str(role or "").lower() == "user":
        try:
            learned = await asyncio.to_thread(
                memory.observe_turn, persona_id, role, text, turn_id=int(tid)
            )
            ids = (learned or {}).get("learned") or []
            if ids:
                try:
                    await events.broadcast({
                        "type": "memory.updated",
                        "persona_id": persona_id,
                        "learned": ids,
                        "count": len(ids),
                        "ts": db.now(),
                    })
                except Exception:
                    pass
        except Exception:
            log.debug("automatic memory observation failed", exc_info=True)


_MODEL_COOLDOWN: dict[str, float] = {}
_ACTIVE_MODEL: str = ""
_ACTIVE_MODEL_KEY = "opencode_active_model"

# --------------------------------------------------------------------------- #
# Automation preemption state (user text/voice interrupts running automation)
# --------------------------------------------------------------------------- #
_OPENCODE_PROCS: set[asyncio.subprocess.Process] = set()
_PREEMPT_EPOCH: int = 0
_PREEMPTED_TASKS: set[str] = set()
_PENDING_PREEMPTION: dict[str, Any] | None = None
_LAST_PREEMPTION: dict[str, Any] | None = None


def _model_chain(profile: str = "") -> list[str]:
    profile = str(profile or "").strip()
    chain: list[str] = []
    try:
        from . import colab_gateway
        if colab_gateway.is_vllm_ready():
            colab_gateway.sync_opencode_config()
            chain.append(f"colab/{colab_gateway.vllm_model()}")
    except Exception:
        pass
    if profile:
        try:
            from . import model_profiles
            chosen = model_profiles.chain(profile)
            if chosen:
                for m in chosen:
                    if m not in chain:
                        chain.append(m)
                return chain
        except Exception:
            log.debug("model profile lookup failed", exc_info=True)
    preferred = (getattr(config, "OPENCODE_MODEL", "") or "").strip()
    pool = [preferred, *(getattr(config, "OPENCODE_MODELS", []) or [])]
    for m in pool:
        m = (m or "").strip()
        if m and m not in chain:
            chain.append(m)
    return chain


def _active_model(chain: list[str] | None = None) -> str:
    """Return the model to use next: the last active/rolled-forward model.

    The chain is never probed or re-checked on healthy input; it only moves
    forward when the current model fails.
    """
    global _ACTIVE_MODEL
    chain = chain or _model_chain() or [""]
    if _ACTIVE_MODEL and _ACTIVE_MODEL in chain:
        return _ACTIVE_MODEL
    stored = (db.get_setting(_ACTIVE_MODEL_KEY, "") or "").strip()
    if stored and stored in chain:
        _ACTIVE_MODEL = stored
        return stored
    _ACTIVE_MODEL = chain[0]
    return _ACTIVE_MODEL


def _set_active_model(model: str) -> None:
    global _ACTIVE_MODEL
    if not model:
        return
    _ACTIVE_MODEL = model
    try:
        with db.connect() as conn:
            db.set_setting(conn, _ACTIVE_MODEL_KEY, model)
            conn.commit()
    except Exception:
        log.debug("could not persist active opencode model", exc_info=True)


def _next_model(chain: list[str], current: str, tried: set[str]) -> str:
    """Next model in chain order after ``current``, skipping tried/cooling ones."""
    models = [m for m in chain if m]
    if not models:
        return ""
    try:
        start = models.index(current) + 1
    except ValueError:
        start = 0
    rotated = [models[(start + i) % len(models)] for i in range(len(models))]
    remaining = [m for m in rotated if m not in tried]
    if not remaining:
        return ""
    for m in remaining:
        if not _model_is_cooling(m):
            return m
    return remaining[0]


def _opencode_error_detail(result: dict[str, Any]) -> str:
    return str(result.get("error") or result.get("stderr") or result.get("output") or "").strip()


async def _kill_process_tree(proc: asyncio.subprocess.Process) -> None:
    """Kill an opencode process AND its child processes (npm .cmd wrapper spawns node)."""
    if proc.returncode is not None:
        return
    try:
        if os.name == "nt":
            await asyncio.to_thread(
                subprocess.run,
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


async def quick_ack(message: str) -> str:
    """Fast, natural LLM acknowledgement sent before a WhatsApp task runs.

    Uses the direct Groq HTTP path (front of the opencode model chain) with a
    hard 5s budget so the user immediately knows their message was received.
    No hard-coded template is used when the model responds.
    """
    msg = (message or "").strip()
    if not msg:
        return ""
    try:
        text = await asyncio.wait_for(
            grok.complete_text(
                "You are PIXI, the user's personal AI running on their PC. They just sent "
                "this instruction from WhatsApp. Output ONLY one short, warm, natural "
                "acknowledgement in the same language as the message (max 12 words) that "
                "confirms you received it and are starting now. Vary your wording. "
                "Plain text only, no quotes, no reasoning, no promises of a time estimate.",
                msg[:600],
                temperature=0.8,
                max_tokens=200,
                reasoning_effort="low",
            ),
            timeout=6.0,
        )
        text = " ".join((text or "").strip().strip('"').split())
        # Guard against reasoning text leaking into the ack; keep only the last
        # short sentence if the model produced analysis before the reply.
        if text and len(text) > 160:
            parts = re.split(r"(?<=[.!?])\s+", text)
            short = [p for p in parts if 1 <= len(p.split()) <= 16]
            if short:
                text = short[-1]
        if text:
            return text[:180]
    except Exception as exc:
        log.debug("quick_ack failed: %s", exc)
    return "On it — I'm working on this now."


def _mark_model_failed(model: str) -> None:
    if model:
        _MODEL_COOLDOWN[model] = time.time() + max(60, int(getattr(config, "OPENCODE_MODEL_COOLDOWN", 1800) or 1800))


def _model_is_cooling(model: str) -> bool:
    until = _MODEL_COOLDOWN.get(model, 0)
    if until and until > time.time():
        return True
    if until:
        _MODEL_COOLDOWN.pop(model, None)
    return False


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



def _session_context_dir(key: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "_", (key or "").strip()).strip("_") or "session"
    p = config.DATA / "session_context" / safe
    p.mkdir(parents=True, exist_ok=True)
    return p


def _write_text_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text((text or "").strip() + "\n", encoding="utf-8")


def _session_rules_path(key: str) -> Path:
    return _session_context_dir(key) / "rules.md"


def _session_context_path(key: str) -> Path:
    return _session_context_dir(key) / "context.md"


def load_session_bundle(key: str) -> str:
    # Load rules/context markdown for a logical opencode session key.
    parts: list[str] = []
    for label, p in (("Rules", _session_rules_path(key)), ("Context", _session_context_path(key))):
        try:
            if p.exists():
                txt = p.read_text(encoding="utf-8", errors="replace").strip()
                if txt:
                    parts.append(f"## {label}\n{txt}")
        except Exception:
            pass
    return "\n\n".join(parts).strip()


def _character_rules_md(p: dict[str, Any]) -> str:
    name = str(p.get("name") or p.get("id") or "Character")
    pid = str(p.get("id") or "")
    return "\n".join([
        f"# Rules for {name}",
        "",
        "## Character creation / identity (locked rule)",
        f"- id: {pid}",
        f"- name: {name}",
        f"- role: {p.get('role','')}",
        f"- tagline: {p.get('tagline','')}",
        f"- system_prompt: {p.get('system_prompt','')}",
        f"- skillset: {p.get('skillset','')}",
        f"- voice: {p.get('voice_id','')}",
        f"- accent_color: {p.get('color','')}",
        f"- avatar: {p.get('avatar','')}",
        "",
        "## Task behavior rules",
        "- You are a PIXI character on the user's Windows PC.",
        "- Complete assigned tasks yourself using available tools/commands when needed.",
        "- Do NOT read or modify PIXI's code or this project's source files unless the user explicitly asks to change PIXI/code.",
        "- When finished, report back in your own voice: what you did (step by step) and the concrete result.",
        "- Be concise, clear, and persona-consistent.",
        "- If a task is interrupted by timeout, continue from where you left off and do not repeat completed work.",
    ]).strip()


def _character_context_md(p: dict[str, Any]) -> str:
    pid = str(p.get("id") or "pixi")
    name = str(p.get("name") or pid)
    lines = [f"# Context for {name}", "", "Fresh session. Use this context as prior memory.", ""]
    try:
        mems = memory.list_memories(pid, limit=30)
        if mems:
            lines.append("## Durable memories")
            for m in mems[:30]:
                txt = str(m.get("text") or m.get("summary") or "").strip()
                if txt:
                    label = " (AI-inferred, unconfirmed)" if m.get("provenance") == "inferred" else ""
                    lines.append(f"- {txt}{label}")
            lines.append("")
    except Exception:
        pass
    try:
        turns = memory.history(pid, limit=20)
        if turns:
            lines.append("## Recent conversation (from previous session)")
            for t in turns[-20:]:
                role = str(t.get("role") or "")
                txt = str(t.get("text") or "").strip().replace("\n", " ")
                if txt:
                    lines.append(f"- {role}: {txt[:300]}")
            lines.append("")
    except Exception:
        pass
    if len(lines) <= 4:
        lines.append("- No previous context found.")
    return "\n".join(lines).strip()


# Hard-coded description of PIXI's connections and execution capabilities.
# Included in every decider/director prompt so those sessions can reason about
# the right route on their own (e.g. implicit messaging without saying
# "WhatsApp") instead of relying on dynamic session files or keyword guesses.
_PIXI_CONNECTIONS = """PIXI connections and execution capabilities (hard-coded):
1. WhatsApp Bridge (linked WhatsApp account, whatsapp-web.js over local WebSocket):
   - Sends and schedules WhatsApp messages to contacts/groups through the bridge.
   - Updates a WhatsApp group's icon/picture (including using PIXI's project favicon).
   - Lists WhatsApp contacts/groups and handles numbered contact disambiguation.
   - Listens to the WhatsApp group named "PIXI" for user inputs and replies there.
   - Handles implicit person-to-person messaging even when the user never says "WhatsApp":
     "tell Ali I'll be late", "message Mom I reached home", "text Sara I'm outside",
     "ask Bilal if he is coming", "say to the family group dinner is at 8",
     "schedule a message to Ali tomorrow at 9am saying good morning".
   - NEVER uses browser WhatsApp Web, Agent S3/desktop control, or opencode for WhatsApp.
2. Spotify Web API (connected Spotify account):
   - Direct playback: play/pause/resume, next/previous, play playlist/album/artist/track,
     loop/repeat (playlist or track), shuffle on/off.
   - Implicit music playback control also routes to Spotify even without saying "Spotify":
     "put on my Zd playlist", "repeat this song", "skip this", "stop the music".
   - NEVER uses desktop control for Spotify playback commands.
3. Agent S3 whole-PC control (Windows desktop GUI automation):
   - Opens/launches desktop apps, clicks, types, scrolls, drags, presses shortcuts,
     changes system settings, operates browser UI, file dialogs, and visible windows.
   - Shows PIXI's teal border/cursor overlay and returns focus to the exact PIXI desktop window.
   - NEVER used for WhatsApp messages or Spotify playback.
4. Google account (Gmail, Calendar, Contacts; Contacts merged into the WhatsApp directory):
   - Calendar/events, Gmail/email, Google Contacts lookup and contact management.
5. Local opencode task engine:
   - Coding, files, terminal/PowerShell, web/search, multi-step work, local reminders,
     and general actions not handled directly by the connections above.
6. Visual session (Vega):
   - Generates/edits 3D scenes, graphics and interactive visuals.
7. Shared Visual Intelligence (real-time camera, media library, visual memory):
   - One camera stream and one recording state machine are shared by New Mode,
     Character Workspace Mode and AR Mode. Capture and recording save photos or
     clips into the shared media library (media/YYYY/MM/DD/images|videos).
   - A sampled real-time vision pipeline (throttled, not every raw frame) reuses
     PIXI's RT-DETR / YOLO-World / ResNet18 taught-object detection, YuNet+SFace
     local face recognition and motion tracking to provide structured visual
     context (visible objects, tracked people, movement, scene changes) for the
     LLM. The shared camera is not kept running: when the live visual context
     says the camera is idle/stale and your answer needs live sight, reply with
     exactly [[LOOK]] and PIXI will activate the shared camera on demand, wait
     for a fresh frame and re-ask you with the refreshed context. Never guess
     what the camera sees and never claim you cannot see before trying that.
   - vision_capture takes a photo now; vision_record starts/stops/toggles the
     shared video recorder; media_library searches saved photos/videos by date,
     time, type, subject or description; media_manage updates or deletes items.
   - Visual memory and teaching happen through natural conversation only when
     the user explicitly asks to learn/remember something: vision_teach trains
     an object detector or enrolls an authorized facial profile, vision_remember
     stores a visual fact. Teaching a person's face ALWAYS requires explicit user
     authorization; never enroll or remember a face without it.
   - Local face recognition works offline (LOCAL_KNOWN vs UNKNOWN). Unknown
     faces may be passed to the separate, consent-gated internet identity
     investigation (visual-search providers). ONLINE_CANDIDATE and
     ONLINE_CORROBORATED results are never confirmed identities — always say
     they are unconfirmed leads needing corroboration.
   - Choose these tools semantically from the user's intent and the live
     context; never rely on fixed hotwords, and never claim the camera is
     showing something that is not in the live visual context."""


def _system_rules_context(key: str) -> tuple[str, str]:
    if key == "decider":
        rules = "# Rules for Decider session\n\n" + _DECIDER_RULES + "\n\n- Return only one word: WHATSAPP, SPOTIFY, PC_CONTROL, TASK, CHAT, or VISUAL."
        ctx = "# Context for Decider session\n\nFresh session. Classify messages using the hard-coded rules and connections only."
        return rules, ctx
    if key == "visual":
        rules = "# Rules for Visual session\n\n" + _VISUAL_RULES
        ctx = "# Context for Visual session\n\nFresh session. No previous visual conversation context loaded."
        return rules, ctx
    if key.startswith("director:"):
        pid = key.split(":", 1)[1]
        p = persona(pid) or {"id": pid, "name": pid}
        name = p.get("name", pid)
        rules = "\n".join([
            f"# Rules for Director session ({name})",
            "",
            f"- You are {name}, the manager character in PIXI.",
            "- Direct/assign action tasks to the most suitable free character on the team.",
            "- Do NOT do delegated action tasks yourself.",
            "- If the user is just chatting/asking a normal question, reply yourself briefly.",
            "- If the user requests an action/task, assign it to the best character based on skillset and availability.",
            "- If a specific character is explicitly requested by name, assign to that character.",
            "- WhatsApp (including implicit messages like 'tell Ali I'll be late'), Spotify playback, and Agent S3 PC control are handled by PIXI's own connections; never assign WhatsApp to browser/screen control.",
            "- Return ONLY JSON with keys: action ('reply' or 'assign'), target (character id or empty), task (short task text), reply (short user-facing message).",
            "- For assign, reply must clearly say which character is doing the task. Keep reply concise.",
            "",
            _PIXI_CONNECTIONS,
        ])
        ctx = f"# Context for Director session ({name})\n\nFresh session. Use team roster provided at runtime."
        return rules, ctx
    return (f"# Rules for {key}\n\n- Follow PIXI system rules.", f"# Context for {key}\n\nFresh session.")


def _all_known_session_keys() -> list[str]:
    keys = {"decider", "visual"}
    try:
        for p in all_personas():
            pid = str(p.get("id") or "").strip()
            if pid:
                keys.add(f"character:{pid}")
                keys.add(f"director:{pid}")
    except Exception:
        pass
    try:
        with db.connect() as conn:
            rows = conn.execute("select key from settings where key like 'opencode_%session%'").fetchall()
        for r in rows:
            k = str(r["key"] or "")
            if k.startswith("opencode_session_"):
                pid = k.replace("opencode_session_", "", 1)
                if pid:
                    keys.add(f"character:{pid}")
            elif k.startswith("opencode_director_session_"):
                pid = k.replace("opencode_director_session_", "", 1)
                if pid:
                    keys.add(f"director:{pid}")
            elif k == "opencode_decider_session_id":
                keys.add("decider")
            elif k in ("opencode_visual_session_id", "opencode_visual_session"):
                keys.add("visual")
    except Exception:
        pass
    return sorted(keys)


def sync_persona_session_files(persona_id: str, clear_session: bool = False, stop_running: bool = False) -> dict[str, Any]:
    # Write/update rules.md and context.md for a character (and its director session).
    # Optionally clear stored session IDs so the next run starts fresh with new rules.
    pid = (persona_id or "").strip()
    if not pid:
        return {"ok": False, "error": "missing persona_id"}
    p = persona(pid) or {"id": pid, "name": pid}
    _write_text_file(_session_rules_path(f"character:{pid}"), _character_rules_md(p))
    _write_text_file(_session_context_path(f"character:{pid}"), _character_context_md(p))
    drules, dctx = _system_rules_context(f"director:{pid}")
    _write_text_file(_session_rules_path(f"director:{pid}"), drules)
    _write_text_file(_session_context_path(f"director:{pid}"), dctx)
    cleared = []
    if stop_running:
        clear_character_runtime(pid)
    if clear_session:
        try:
            with db.connect() as conn:
                for k in (f"opencode_session_{pid}", f"opencode_director_session_{pid}"):
                    db.set_setting(conn, k, "")
                    cleared.append(k)
                conn.commit()
        except Exception:
            pass
        _CHAR_SESSIONS.pop(pid, None)
    return {"ok": True, "persona_id": pid, "cleared": cleared,
            "rules": str(_session_rules_path(f"character:{pid}")),
            "context": str(_session_context_path(f"character:{pid}"))}


def refresh_opencode_sessions(clear_existing: bool = True) -> dict[str, Any]:
    # Build rules/context md files for each session and (optionally) reset session IDs to start fresh.
    created = []
    for key in _all_known_session_keys():
        if key.startswith("character:"):
            pid = key.split(":", 1)[1]
            p = persona(pid) or {"id": pid, "name": pid}
            rules = _character_rules_md(p)
            ctx = _character_context_md(p)
        else:
            rules, ctx = _system_rules_context(key)
        _write_text_file(_session_rules_path(key), rules)
        _write_text_file(_session_context_path(key), ctx)
        created.append(key)

    cleared = []
    if clear_existing:
        try:
            _CHAR_SESSIONS.clear()
        except Exception:
            pass
        try:
            with db.connect() as conn:
                rows = conn.execute("select key from settings where key like 'opencode_%session%'").fetchall()
                for r in rows:
                    k = str(r["key"] or "")
                    if k:
                        db.set_setting(conn, k, "")
                        cleared.append(k)
                db.set_setting(conn, VISUAL_HTML_KEY, "")
                conn.commit()
        except Exception:
            log.warning("failed clearing opencode session settings", exc_info=True)
        global _DECIDER_PRIMED
        _DECIDER_PRIMED = False
    return {"ok": True, "created": created, "cleared": cleared, "context_dir": str(config.DATA / "session_context")}

def _opencode_db_path() -> Path:
    candidates = []
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg:
        candidates.append(Path(xdg) / "opencode" / "opencode.db")
    candidates.extend([
        Path.home() / ".local" / "share" / "opencode" / "opencode.db",
        Path.home() / ".config" / "opencode" / "opencode.db",
    ])
    for env in ("APPDATA", "LOCALAPPDATA"):
        base = os.environ.get(env, "").strip()
        if base:
            candidates.append(Path(base) / "opencode" / "opencode.db")
    for cand in candidates:
        if cand.exists():
            return cand
    return candidates[0]


def _is_session_dir_error(text: str) -> bool:
    low = (text or "").lower()
    return "directory not found" in low or "directorynotfound" in low


def _missing_session_dir(text: str) -> str:
    match = re.search(r"directory\s+not\s+found\s*[:=]\s*([^\r\n\"'}]+)", text or "", re.IGNORECASE)
    return match.group(1).strip().strip('"\'') if match else ""


def _fallback_session_dir(target_dir: str, old_dir: str = "") -> str:
    """Map a renamed project's stale session directory onto the current checkout."""
    root = Path(target_dir).expanduser()
    try:
        root = root.resolve()
    except Exception:
        pass
    root_s = str(root).replace("\\", "/").rstrip("/")
    old_s = (old_dir or "").replace("\\", "/").rstrip("/")
    if old_s and "/AR-Map" in old_s:
        suffix = old_s.split("/AR-Map", 1)[1].lstrip("/")
        if suffix:
            candidate = root / suffix
            if candidate.is_dir():
                return str(candidate.resolve()).replace("\\", "/")
    return root_s


def _repair_opencode_session_directory(session_id: str, target_dir: str, old_dir: str = "") -> bool:
    """Fallback modifier: repoint an OpenCode session to an existing directory."""
    sid = (session_id or "").strip()
    if not _is_real_session(sid):
        return False
    desired = _fallback_session_dir(target_dir, old_dir)
    if not desired or not Path(desired).is_dir():
        return False
    db_path = _opencode_db_path()
    if not db_path.exists():
        return False
    try:
        conn = sqlite3.connect(str(db_path), timeout=15)
        try:
            changed = 0
            with conn:
                for table in ("session", "session_v2"):
                    try:
                        cur = conn.execute(
                            f"update {table} set directory = ? where id = ?",
                            (desired, sid),
                        )
                        changed += cur.rowcount
                    except sqlite3.Error:
                        pass
            return changed > 0
        finally:
            conn.close()
    except Exception as exc:
        log.warning("could not repair opencode session directory: %s", exc)
        return False


async def _run_opencode_prompt(prompt: str, cwd: str | None = None, auto: bool = True, session_id: str = "", continue_last: bool = False, timeout: int | None = None, session_key: str = "", extra_files: list[str] | None = None, direct_fallback: bool = False, prefer_direct: bool = False, profile: str = "") -> dict[str, Any]:
    """Run opencode in the stored session, rolling the model on failure.

    Models are never pinged or probed.  The active model is remembered and is
    the only starting point for the next input.  If it fails for any reason
    (upstream error, quota/limit, timeout, exception) we simply move to the
    next model in the chain and retry in the SAME opencode session.
    """
    if session_id and not _is_real_session(session_id):
        session_id = ""
    if not session_id and session_key:
        stored = (db.get_setting(session_key, "") or "").strip()
        if _is_real_session(stored):
            session_id = stored

    # Restrict opencode/character automation to the primary desktop while the
    # Desktop (Whole Screen) view is open.
    try:
        from . import automation

        _primary_rule = automation.primary_only_instruction(
            "desktop automation, screenshots and input"
        )
        if _primary_rule and _primary_rule not in prompt:
            prompt = f"{prompt}\n\n{_primary_rule}"
    except Exception:
        pass

    epoch = _PREEMPT_EPOCH
    profile = str(profile or "").strip()
    chain = _model_chain(profile) or [""]

    async def _direct_groq() -> dict[str, Any] | None:
        """Last-resort direct Groq API call (no opencode session/tools) for
        plain text/JSON responses."""
        try:
            text = await grok.complete_text(
                "You are PIXI's helpful AI assistant running locally on Windows. "
                "Follow the instructions in the user message exactly and keep answers concise.",
                prompt,
                temperature=0.5,
                max_tokens=1200,
            )
            if text:
                log.info("using direct Groq fallback")
                return {
                    "ok": True,
                    "output": text,
                    "stderr": "",
                    "code": 0,
                    "model": f"groq-direct/{grok.credentials()[1]}",
                    "session_id": "",
                    "seconds": 0.0,
                }
        except Exception as exc:
            log.warning("direct groq fallback failed: %s", exc)
        return None

    if prefer_direct:
        direct = await _direct_groq()
        if direct:
            return direct

    last: dict[str, Any] = {"ok": False, "error": "opencode produced no usable response."}
    tried: set[str] = set()
    model = _active_model(chain) if not profile else chain[0]
    while model and model not in tried:
        tried.add(model)
        result = await _run_opencode_attempt(
            prompt, model=model, cwd=cwd, auto=auto,
            session_id=session_id, continue_last=continue_last,
            timeout=timeout, extra_files=extra_files,
        )
        if result.get("preempted") or _PREEMPT_EPOCH != epoch:
            result["preempted"] = True
            result.setdefault("error", "Interrupted by new user input.")
            return result
        sid = str(result.get("session_id") or "").strip()
        if _is_real_session(sid):
            session_id = sid
            if session_key:
                _store_session(session_key, sid)
        if result.get("ok"):
            if not profile:
                _set_active_model(model)
            _MODEL_COOLDOWN.pop(model, None)
            return result
        last = result
        detail = _opencode_error_detail(result)
        if "opencode is not installed" in detail.lower():
            break
        _mark_model_failed(model)
        nxt = _next_model(chain, model, tried)
        if not nxt:
            log.warning("all opencode models failed; last model %s: %s", model, detail[:300] or "error")
            break
        log.warning("opencode model %s failed (%s); rolling to %s in the same session",
                    model, detail[:180] or "error", nxt)
        if not profile:
            _set_active_model(nxt)
        model = nxt

    if direct_fallback:
        direct = await _direct_groq()
        if direct:
            return direct
    return last


async def _run_opencode_attempt(prompt: str, model: str = "", cwd: str | None = None, auto: bool = True, session_id: str = "", continue_last: bool = False, timeout: int | None = None, extra_files: list[str] | None = None, _dir_retry: bool = True) -> dict[str, Any]:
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
    # Pass the prompt via stdin so no temp prompt files are ever written to disk.
    for extra in (extra_files or []):
        if extra and os.path.exists(extra):
            cmd += ["--file", extra]
    started = time.time()
    epoch = _PREEMPT_EPOCH
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=cwd or str(config.ROOT.parent),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        _OPENCODE_PROCS.add(proc)
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(input=prompt.encode("utf-8", errors="replace")),
                timeout=timeout or MODEL_ATTEMPT_TIMEOUT
            )
        except asyncio.TimeoutError:
            await _kill_process_tree(proc)
            rest_out = b""
            try:
                rest_out, _ = await asyncio.wait_for(proc.communicate(), timeout=2)
            except Exception:
                pass
            timed_sid = session_id if _is_real_session(session_id) else ""
            if not timed_sid and rest_out:
                try:
                    for line in rest_out.decode("utf-8", errors="replace").splitlines():
                        line = line.strip()
                        if not line.startswith("{"):
                            continue
                        evt = json.loads(line)
                        candidate = str(evt.get("sessionID") or "")
                        if _is_real_session(candidate):
                            timed_sid = candidate
                            break
                except Exception:
                    pass
            result = {
                "ok": False,
                "error": "opencode timed out.",
                "model": model,
                "session_id": timed_sid,
                "seconds": round(time.time() - started, 2),
            }
            return result
        if _PREEMPT_EPOCH != epoch:
            return {
                "ok": False,
                "error": "Interrupted by new user input.",
                "preempted": True,
                "model": model,
                "session_id": session_id if _is_real_session(session_id) else "",
                "seconds": round(time.time() - started, 2),
            }
        out = stdout.decode("utf-8", errors="replace").strip()
        err = stderr.decode("utf-8", errors="replace").strip()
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
    except Exception as exc:
        if _PREEMPT_EPOCH != epoch:
            result = {
                "ok": False,
                "error": "Interrupted by new user input.",
                "preempted": True,
                "model": model,
                "seconds": round(time.time() - started, 2),
            }
        else:
            result = {"ok": False, "error": str(exc), "model": model, "seconds": round(time.time() - started, 2)}
    finally:
        if proc is not None:
            _OPENCODE_PROCS.discard(proc)
    detail = " ".join(
        str(x or "") for x in (
            result.get("error"), result.get("stderr"), result.get("output")
        )
    )
    if (not result.get("ok") and not result.get("preempted") and _dir_retry and session_id
            and _is_real_session(session_id) and _is_session_dir_error(detail)):
        old_dir = _missing_session_dir(detail)
        target_dir = cwd or str(config.ROOT.parent)
        if _repair_opencode_session_directory(session_id, target_dir, old_dir):
            log.warning("repaired opencode session %s directory -> %s", session_id, target_dir)
            return await _run_opencode_attempt(
                prompt, model=model, cwd=cwd, auto=auto,
                session_id=session_id, continue_last=continue_last,
                timeout=timeout, extra_files=extra_files, _dir_retry=False,
            )
    # Clean up any stray .txt files opencode may have dropped in the root.
    tools.cleanup_stray_txt_files()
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
    out = {k: v for k, v in rec.items() if k != "steps" and not str(k).startswith("_")}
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


def current_task_for(persona_id: str) -> dict[str, Any] | None:
    pid = (persona_id or "").strip()
    for tid in reversed(_TASK_ORDER):
        rec = _TASKS.get(tid)
        if rec and str(rec.get("target_id") or "") == pid and rec.get("status") in ("queued", "running"):
            return rec
    return None


async def add_task_followup(persona_id: str, text: str, requested_by: str = "User") -> dict[str, Any]:
    """Append an instruction to a running character task and also queue a same-session follow-up."""
    pid = (persona_id or "").strip()
    msg = (text or "").strip()
    if not pid or not msg:
        return {"ok": False, "error": "persona_id and text required"}
    rec = current_task_for(pid)
    if rec and rec.get("status") == "running":
        followups = rec.setdefault("followups", [])
        followups.append({"at": _task_now(), "text": msg, "by": requested_by})
        rec.setdefault("steps", []).append({"at": _task_now(), "text": f"Follow-up received: {msg[:120]}"})
        rec["updated_at"] = _task_now()
        _save_task(rec)
        await _emit_task(rec, "progress")
        # Also queue a guaranteed follow-up task that runs after current on same session.
        target = persona(pid) or {"id": pid, "name": rec.get("target_name") or pid}
        follow_task = (
            f"Follow-up instruction from {requested_by} (apply this to the same work/session):\n{msg}\n\n"
            "If the previous task already covered this, confirm what was done. Otherwise do it now and report back."
        )
        queued = await _enqueue_character_task(target, follow_task, requested_by, str(rec.get("origin_id") or "pixi"), str(rec.get("origin_name") or "Pixi"))
        return {"ok": True, "mode": "followup+queued", "running_task_id": rec.get("id"), "queued": queued}
    # Not running - just enqueue as normal task.
    target = persona(pid)
    if not target:
        return {"ok": False, "error": "unknown persona"}
    queued = await _enqueue_character_task(target, msg, requested_by, "pixi", "Pixi")
    return {"ok": True, "mode": "queued", "queued": queued}


def is_character_busy(persona_id: str | None) -> bool:
    return bool(_CHAR_BUSY.get(str(persona_id or "")))


def clear_character_runtime(persona_id: str) -> dict[str, Any]:
    pid = (persona_id or "").strip()
    if not pid:
        return {"ok": False, "error": "missing persona_id"}
    _CHAR_BUSY.pop(pid, None)
    q = _CHAR_QUEUES.pop(pid, None)
    drained = 0
    if q:
        try:
            while not q.empty():
                q.get_nowait()
                drained += 1
        except Exception:
            pass
    _CHAR_SESSIONS.pop(pid, None)
    stopped = []
    for tid in list(_TASK_ORDER):
        rec = _TASKS.get(tid)
        if not rec or str(rec.get("target_id") or "") != pid:
            continue
        if rec.get("status") in ("running", "queued"):
            rec["status"] = "failed"
            rec["message"] = "Stopped (character deleted or session cleared)."
            rec["error"] = "stopped"
            rec["finished_at"] = _task_now()
            rec["updated_at"] = _task_now()
            rec.setdefault("steps", []).append({"at": _task_now(), "text": "Stopped by user action."})
            _save_task(rec)
            stopped.append(tid)
    try:
        with db.connect() as conn:
            for k in (f"opencode_session_{pid}", f"opencode_director_session_{pid}"):
                db.set_setting(conn, k, "")
            conn.commit()
    except Exception:
        pass
    return {"ok": True, "persona_id": pid, "stopped_tasks": stopped, "drained": drained}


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


async def _record_team_result(rec: dict[str, Any]) -> None:
    """Share a teammate's finished task output with the manager's context."""
    try:
        pid = str(rec.get("target_id") or "").strip()
        mgr = manager_persona_id()
        if not pid or pid == mgr or rec.get("_team_recorded"):
            return
        rec["_team_recorded"] = True
        reply = str(rec.get("reply") or "").strip()
        if not reply:
            return
        ok = str(rec.get("status") or "") == "done"
        name = str(rec.get("target_name") or pid)
        task = str(rec.get("task") or "").strip()
        asked = str(rec.get("origin_name") or rec.get("requested_by") or "the user")
        text = (
            f"Teammate task output — {name} {'completed' if ok else 'failed'} a task "
            f"from {asked}: {task[:240]}\nOutput from {name}: {reply[:1800]}"
        )
        await _add("team", text, mgr)
    except Exception:
        log.debug("failed to add teammate output to manager context", exc_info=True)


def _manager_team_context(limit: int = 5) -> str:
    """Recent task outputs from other characters, shared with the manager."""
    try:
        mgr = manager_persona_id()
        rows = [t for t in memory.history(mgr, limit=60) if str(t.get("role")) == "team"]
        rows = rows[-max(1, int(limit)):]
        if not rows:
            return ""
        lines = []
        for t in rows:
            body = " ".join(str(t.get("text") or "").split())
            if body:
                lines.append(f"- {body[:900]}")
        if not lines:
            return ""
        return "Recent teammate task outputs (you already received these; use them as context for follow-ups):\n" + "\n".join(lines) + "\n\n"
    except Exception:
        return ""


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
    if event == "done":
        await _record_team_result(rec)
    try:
        await events.broadcast({"type": "character.task", "event": event, "task": _task_snapshot(rec)})
    except Exception:
        log.debug("task broadcast failed", exc_info=True)


# --------------------------------------------------------------------------- #
# Automation preemption (user text/voice input takes priority mid-task)
# --------------------------------------------------------------------------- #
_PREEMPT_ACTIVE_STATUSES = ("received", "planning", "planned", "running", "verifying")


def _active_orchestrator_tasks() -> list[dict[str, Any]]:
    try:
        tasks = orchestrator.list_tasks(50)
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for t in tasks:
        if not isinstance(t, dict) or not t.get("id"):
            continue
        if t.get("cancelled"):
            continue
        if str(t.get("status") or "") in _PREEMPT_ACTIVE_STATUSES:
            out.append(t)
    return out


def _task_step_texts(steps: Any, limit: int = 10) -> list[str]:
    out: list[str] = []
    for s in list(steps or []):
        if isinstance(s, dict):
            txt = str(s.get("text") or s.get("description") or "").strip()
        else:
            txt = str(s or "").strip()
        if txt:
            out.append(txt[:240])
    return out[-limit:]


def _running_task_records() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for tid in list(_TASK_ORDER):
        rec = _TASKS.get(tid)
        if rec and rec.get("status") in ("running", "queued"):
            out.append(rec)
    return out


def _collect_active_automation() -> dict[str, Any] | None:
    """Return a snapshot of anything currently automating the PC, or None."""
    active = False
    engine = ""
    original_task = ""
    steps: list[str] = []
    app_name = ""

    try:
        nc = noca.get_state()
    except Exception:
        nc = {}
    try:
        ff = freefall.get_state()
    except Exception:
        ff = {}
    try:
        as3 = agent_s.get_state()
    except Exception:
        as3 = {}

    if nc.get("active"):
        active = True
        engine = "noca"
        original_task = str(nc.get("task") or "").strip()
        steps = _task_step_texts(nc.get("steps") or nc.get("last_steps") or [])
        app_name = str((nc.get("app") or {}).get("name") or "")
    if ff.get("active"):
        active = True
        if not engine:
            engine = "freefall"
        if not original_task:
            original_task = str(ff.get("task") or "").strip()
        if not steps:
            steps = _task_step_texts(ff.get("steps") or ff.get("last_steps") or [])
        if not app_name:
            app_name = str((ff.get("app") or {}).get("name") or "")
    if as3.get("active"):
        active = True
        if not engine:
            engine = "agent_s3"
        if not original_task:
            original_task = str(as3.get("task") or "").strip()
        if not steps:
            steps = _task_step_texts(as3.get("steps") or [])
        if not app_name:
            app_name = str((as3.get("app") or {}).get("name") or "")

    running = _running_task_records()
    orch = _active_orchestrator_tasks()
    opencode_running = bool(_OPENCODE_PROCS)

    if running:
        active = True
        latest = running[-1]
        if not engine:
            engine = str(latest.get("engine") or ("opencode" if opencode_running else "task"))
        if not original_task:
            original_task = str(latest.get("task") or "").strip()
        if not steps:
            steps = _task_step_texts(latest.get("steps") or [])
        if not app_name:
            app_name = str(latest.get("target_name") or "")
    if orch:
        active = True
        latest_orch = orch[0]
        if not engine:
            engine = str(latest_orch.get("category") or latest_orch.get("route") or "orchestrator")
        if not original_task:
            original_task = str(latest_orch.get("request") or "").strip()
        if not steps:
            steps = _task_step_texts(latest_orch.get("plan") or [])
    if opencode_running:
        active = True
        if not engine:
            engine = "opencode"

    if not active:
        return None
    return {
        "at": time.time(),
        "engine": engine or "automation",
        "task": original_task,
        "steps": steps,
        "app": app_name,
        "noca": bool(nc.get("active")),
        "freefall": bool(ff.get("active")),
        "agent_s3": bool(as3.get("active")),
        "opencode": opencode_running,
        "task_ids": [str(r.get("id") or "") for r in running if r.get("id")],
        "orchestrator_ids": [str(t.get("id") or "") for t in orch if t.get("id")],
    }


def _mark_rec_preempted(rec: dict[str, Any]) -> None:
    tid = str(rec.get("id") or "")
    if tid:
        _PREEMPTED_TASKS.add(tid)
    was_queued = rec.get("status") == "queued"
    rec["status"] = "cancelled"
    rec["error"] = "preempted"
    rec["message"] = "Stopped - you gave new input."
    rec["updated_at"] = _task_now()
    if was_queued:
        rec["finished_at"] = _task_now()
        rec["reply"] = rec.get("reply") or "Cancelled before starting because you gave new input."
    else:
        rec["reply"] = rec.get("reply") or "Stopped before finishing because you gave new input."
    steps = rec.setdefault("steps", [])
    if not steps or steps[-1].get("text") != rec["message"]:
        steps.append({"at": _task_now(), "text": rec["message"]})
    _save_task(rec)


async def _preempt_active_automation(reason: str = "user input") -> dict[str, Any] | None:
    """Stop all running automation immediately and return a snapshot of it."""
    global _PREEMPT_EPOCH, _LAST_PREEMPTION, _PENDING_PREEMPTION
    info = _collect_active_automation()
    if not info:
        return None
    _PREEMPT_EPOCH += 1
    _PENDING_PREEMPTION = None
    info["reason"] = reason

    # Kill every tracked opencode subprocess so aborted runs stop promptly.
    procs = list(_OPENCODE_PROCS)
    if procs:
        await asyncio.gather(*(_kill_process_tree(p) for p in procs), return_exceptions=True)

    # Stop NOCA / legacy Freefall / Agent S3 runtimes.
    if info.get("noca"):
        try:
            await noca.stop()
        except Exception:
            log.debug("noca preempt stop failed", exc_info=True)
    if info.get("freefall"):
        try:
            await freefall.stop()
        except Exception:
            log.debug("freefall preempt stop failed", exc_info=True)
    if info.get("agent_s3"):
        try:
            await agent_s.stop()
        except Exception:
            log.debug("agent_s preempt stop failed", exc_info=True)

    # Cancel active orchestrator tasks.
    for oid in list(info.get("orchestrator_ids") or []):
        try:
            orchestrator.cancel_task(oid, f"Preempted: {reason}")
        except Exception:
            log.debug("orchestrator preempt cancel failed", exc_info=True)

    # Mark running/queued character/chat tasks cancelled and drain queues.
    cancelled_recs: list[dict[str, Any]] = []
    for rec in _running_task_records():
        _mark_rec_preempted(rec)
        cancelled_recs.append(rec)
    for pid, q in list(_CHAR_QUEUES.items()):
        try:
            while not q.empty():
                rec = q.get_nowait()
                if isinstance(rec, dict) and rec.get("status") in ("running", "queued"):
                    _mark_rec_preempted(rec)
                    cancelled_recs.append(rec)
        except Exception:
            pass

    _LAST_PREEMPTION = info
    # Broadcast preemption + cancelled tasks to the UI.
    try:
        await events.broadcast({
            "type": "automation.preempted",
            "reason": reason,
            "preemption": info,
        })
    except Exception:
        pass
    for rec in cancelled_recs:
        try:
            await events.broadcast({
                "type": "character.task",
                "event": "done",
                "task": _task_snapshot(rec),
            })
        except Exception:
            pass
    return info


async def interrupt_active_automation(reason: str = "voice_input") -> dict[str, Any]:
    """Early interrupt hook (e.g. voice recording started). Stops automation and
    remembers the preempted task so the upcoming user input can decide whether
    to resume, modify, answer, or stop."""
    global _PENDING_PREEMPTION
    info = await _preempt_active_automation(reason)
    if info:
        _PENDING_PREEMPTION = info
        return {"ok": True, "preempted": True, "preemption": info,
                "state": _automation_runtime_state()}
    return {"ok": True, "preempted": False, "state": _automation_runtime_state()}


def _automation_runtime_state() -> dict[str, Any]:
    try:
        nc = noca.get_state()
    except Exception:
        nc = {}
    try:
        ff = freefall.get_state()
    except Exception:
        ff = {}
    try:
        as3 = agent_s.get_state()
    except Exception:
        as3 = {}
    return {
        "noca": bool(nc.get("active")),
        "freefall": bool(ff.get("active")),
        "agent_s3": bool(as3.get("active")),
        "opencode": bool(_OPENCODE_PROCS),
        "tasks": len(_running_task_records()),
        "orchestrator": len(_active_orchestrator_tasks()),
    }


def _consume_pending_preemption(max_age: float = 180.0) -> dict[str, Any] | None:
    global _PENDING_PREEMPTION
    p = _PENDING_PREEMPTION
    _PENDING_PREEMPTION = None
    if p and (time.time() - float(p.get("at") or 0)) <= max_age:
        return p
    return None


_PREEMPT_STOP_EXACT = {
    "stop", "stop it", "stop that", "stop now", "stop automation", "stop the task",
    "stop the automation", "stop everything", "cancel", "cancel it", "cancel that",
    "cancel the task", "cancel the automation", "abort", "abort it", "abort that",
    "abort the task", "halt", "quit", "forget it", "never mind", "nevermind",
    "leave it", "pause", "pause it", "hold on", "hold", "wait", "wait a second",
    "wait a moment", "enough", "that's enough", "thats enough", "don't", "dont",
    "do not", "don't do it", "dont do it", "do not do it",
}
_PREEMPT_RESUME_RE = re.compile(
    r"^(?:continue|keep\s+going|resume|carry\s+on|go\s+on|go\s+ahead|proceed|"
    r"finish\s+it|finish\s+the\s+task|continue\s+the\s+task|keep\s+doing\s+it|"
    r"as\s+you\s+were|keep\s+working|resume\s+the\s+task)\b[\s.!?,]*$",
    re.I,
)
_PREEMPT_QUESTION_RE = re.compile(
    r"^(?:what|why|how|who|where|when|which|whose|whom|is|are|was|were|am|"
    r"do|does|did|can|could|would|should|will|have|has|had|tell\s+me|explain|"
    r"show\s+me\s+what|what's|whats)\b",
    re.I,
)


def _heuristic_preemption_action(user_text: str) -> str:
    clean = " ".join(str(user_text or "").strip().lower().split())
    clean = clean.strip(" \t\r\n.!?,;:\"'")
    if not clean:
        return "stop"
    if clean in _PREEMPT_STOP_EXACT:
        return "stop"
    if _PREEMPT_RESUME_RE.match(clean):
        return "resume"
    if clean.endswith("?") or _PREEMPT_QUESTION_RE.match(clean):
        return "answer"
    # Imperative follow-up: change strategy / adjust the running task.
    return "modify"


async def _decide_preemption_action(info: dict[str, Any], user_text: str) -> str:
    """Decide what the user's new input means for the preempted automation."""
    clean = " ".join(str(user_text or "").strip().split())
    low = clean.lower().strip(" \t\r\n.!?,;:\"'")
    if not low:
        return "stop"
    if low in _PREEMPT_STOP_EXACT:
        return "stop"
    if _PREEMPT_RESUME_RE.match(low):
        return "resume"
    fallback = _heuristic_preemption_action(clean)
    # Optional fast LLM classification for ambiguous input.  Falls back to the
    # deterministic heuristic on any failure/timeout.
    try:
        from . import grok

        prompt = (
            "The user interrupted a running desktop automation with a new message. "
            "Classify the message into exactly one word:\n"
            "- stop: the user wants the running automation stopped/cancelled/paused\n"
            "- resume: the user wants the same automation to continue unchanged\n"
            "- modify: the user wants the automation to change strategy/add an instruction while continuing\n"
            "- answer: the user is asking a question or making small talk, not continuing the automation\n\n"
            f"Original automation task: {(info.get('task') or '')[:600]}\n"
            f"User's new message: {clean[:600]}\n"
            "Reply with only one word: stop, resume, modify, or answer."
        )
        out = await asyncio.wait_for(
            grok.complete_text(
                "You classify user interruptions of desktop automation. Reply with one word only.",
                prompt,
                temperature=0.0,
                max_tokens=12,
                reasoning_effort="low",
            ),
            timeout=4.0,
        )
        word = (out or "").strip().lower()
        m = re.search(r"\b(stop|resume|modify|answer)\b", word)
        if m:
            return m.group(1)
    except Exception as exc:
        log.debug("preemption LLM decision failed, using heuristic: %s", exc)
    return fallback


def _combine_preempted_task(info: dict[str, Any], user_text: str, action: str) -> str:
    original = str(info.get("task") or "").strip()
    user_text = str(user_text or "").strip()
    if not original:
        return user_text or original
    prior = _task_step_texts(info.get("steps") or [], limit=6)
    prior_txt = ("\nPrevious observed steps:\n" + "\n".join(f"- {s}" for s in prior)) if prior else ""
    if action == "resume":
        return (
            f"{original}\n\n"
            "Resume and continue this task from where the previous attempt stopped. "
            f"The user asked: {user_text}{prior_txt}"
        )
    return (
        f"{original}\n\n"
        f"The user interrupted the previous attempt with this new input: {user_text}\n"
        "Treat the user's new input as the highest-priority change/adjustment to the task, "
        f"then complete the updated task.{prior_txt}"
    )


def _preemption_engine_label(engine: str) -> str:
    e = str(engine or "").lower()
    if e == "noca":
        return "NOCA"
    if e == "freefall":
        return "Freefall"
    if e in ("agent_s3", "agent_s"):
        return "Agent S3"
    if e == "opencode":
        return "the OpenCode automation"
    if e in ("pc_control", "desktop_control"):
        return "desktop automation"
    return "the running automation"


def _preemption_stop_reply(info: dict[str, Any]) -> str:
    engine = _preemption_engine_label(str(info.get("engine") or ""))
    task = str(info.get("task") or "").strip()
    if task:
        return f"Stopped {engine}. I'm ready for your next instruction."
    return "Stopped."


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
_DECIDER_RULES = f"""You are PIXI's routing decider — the brain that decides what a user's message is asking for before any task is assigned or executed. Classify the message using the hard-coded connections and rules below.
Reply with EXACTLY ONE WORD from: WHATSAPP, SPOTIFY, PC_CONTROL, TASK, CHAT, VISUAL.

{_PIXI_CONNECTIONS}

Decision rules (apply even when the user does not name the service):
- WHATSAPP = any request to communicate with a person or group on WhatsApp (send/text/message/tell/say/ask a contact or group something, schedule a WhatsApp message, update a WhatsApp group icon/picture, list WhatsApp contacts/groups or scheduled messages, or pick from a contact list). Treat "tell Ali I'll be late", "message Mom I reached home", "ask Sara if she is coming", "say to the family group dinner is at 8", "whatsapp Ali that I reached home" as WHATSAPP even though the word "WhatsApp" is absent. Do NOT confuse with "tell me a joke", "say that again", "text summarization", or "message me the result" (those are CHAT or TASK).
- SPOTIFY = playback/music control (play, pause, resume, next, previous, loop/repeat, shuffle, play a playlist/song/artist/album, stop the music), including implicit commands like "put on the Zd playlist", "repeat this song", "skip this track".
- PC_CONTROL = wants something done on the Windows desktop through GUI/screen control: open/launch/switch/close apps, click, type, scroll, drag, keyboard shortcuts, change system settings (volume/brightness/wifi/bluetooth), look at the screen, operate another app's window.
- TASK = an action/result not covered directly above: coding, files/folders, terminal commands, web searches/research, writing/editing content, local reminders/notes, multi-step work via opencode; ALSO camera actions (taking a photo, starting/stopping a recording), finding/showing saved photos or recordings in the media library, and learning/remembering objects or authorized people from what the camera sees (use the shared Visual Intelligence tools/capabilities for those).
- CHAT = normal conversation, greeting, opinion, explanation, general question, or discussion with no requested action.
- VISUAL = the user wants to generate/create/edit/draw/visualize a 3D scene, visual, or graphic (not camera capture, recording or saved-media browsing).

If a message mixes several things, choose the main requested outcome. Never explain; reply with only the single category word."""


_DECIDER_VERSION_KEY = "opencode_decider_rules_version"
# Bump when _DECIDER_RULES / _PIXI_CONNECTIONS change so the stored opencode
# decider session is discarded and re-primed with the new hard-coded brain.
_DECIDER_RULES_VERSION = "2026-12-v4-visual-intelligence"


def _decider_session_id() -> str:
    sid = (db.get_setting(_DECIDER_SESSION_KEY, "") or "").strip()
    return sid if _is_real_session(sid) else ""


def _sync_decider_session_files() -> None:
    rules, ctx = _system_rules_context("decider")
    _write_text_file(_session_rules_path("decider"), rules)
    _write_text_file(_session_context_path("decider"), ctx)


def _decider_version_changed() -> bool:
    stored = (db.get_setting(_DECIDER_VERSION_KEY, "") or "").strip()
    return stored != _DECIDER_RULES_VERSION


def _reset_decider_session() -> None:
    global _DECIDER_PRIMED
    try:
        with db.connect() as conn:
            db.set_setting(conn, _DECIDER_SESSION_KEY, "")
            db.set_setting(conn, _DECIDER_VERSION_KEY, _DECIDER_RULES_VERSION)
            conn.commit()
    except Exception:
        log.warning("failed resetting decider session", exc_info=True)
    _DECIDER_PRIMED = False


async def ensure_decider_session() -> str:
    """Return the decider session id; a session is created only when used."""
    global _DECIDER_PRIMED
    if _decider_version_changed():
        # Hard-coded rules/connections changed: refresh the saved rules file and
        # drop the old session so it adopts the new six-route brain cleanly.
        _reset_decider_session()
        _sync_decider_session_files()
    _DECIDER_PRIMED = True
    return _decider_session_id()


async def _maybe_context(text: str = "", persona_id: str = "") -> str:
    # Live local context + live Google Calendar/Gmail context + relevance-ranked memory package.
    def _build() -> str:
        parts: list[str] = []
        try:
            local = _local_context()
            if local:
                parts.append(local)
        except Exception:
            parts.append(f"Current time: {time.strftime('%Y-%m-%d %H:%M:%S %Z').strip()}")
        try:
            mem_ctx = memory.context(str(persona_id or ""), text or "", limit=8)
            if mem_ctx:
                parts.append(mem_ctx)
        except Exception:
            log.debug("memory context build failed", exc_info=True)
        try:
            growth_ctx = memory.growth_context(str(persona_id or ""))
            if growth_ctx:
                parts.append(growth_ctx)
        except Exception:
            log.debug("growth context build failed", exc_info=True)
        return "\n\n".join(parts)

    try:
        local_res, google_res = await asyncio.gather(
            asyncio.to_thread(_build),
            _google_context(max_items=8),
            return_exceptions=True,
        )
        chunks: list[str] = []
        if isinstance(local_res, str) and local_res.strip():
            chunks.append(local_res.strip())
        else:
            chunks.append(f"Current time: {time.strftime('%Y-%m-%d %H:%M:%S %Z').strip()}")
        if isinstance(google_res, str) and google_res.strip():
            chunks.append(google_res.strip())
        return "\n\n".join(chunks)
    except Exception:
        return f"Current time: {time.strftime('%Y-%m-%d %H:%M:%S %Z').strip()}"


async def decide_route(text: str) -> str:
    """Classify a message into PIXI's legacy routes via the orchestrator.

    The orchestrator uses cheap deterministic classification first and only
    calls the existing hard-coded LLM decider when a request is genuinely
    uncertain.  This preserves the old route contract for /api/route.
    """
    return await orchestrator.route_request(text, llm_decider=_llm_decide_route)


async def _llm_decide_route(text: str) -> str:
    """Existing hard-coded decider brain (six routes)."""
    msg = (text or "").strip()
    if not msg:
        return "chat"

    sid = await ensure_decider_session()
    rules_text = _DECIDER_RULES
    prompt = f"{rules_text}\n\nMessage: {msg}\n\nAnswer with one word only:"
    result = await _run_opencode_prompt(
        prompt,
        cwd=str(config.ROOT.parent),
        session_id=sid,
        session_key=_DECIDER_SESSION_KEY,
        continue_last=False,
        timeout=25,
        direct_fallback=True,
        prefer_direct=True,
    )
    out = ((result.get("output") or "").strip().upper())
    # Be tolerant of extra punctuation/whitespace.
    token = re.findall(r"\b(WHATSAPP|SPOTIFY|PC_CONTROL|PC|TASK|CHAT|VISUAL)\b", out)
    kind = token[0] if token else ""
    mapped = {
        "WHATSAPP": "whatsapp",
        "SPOTIFY": "spotify",
        "PC_CONTROL": "pc_control",
        "PC": "pc_control",
        "TASK": "task",
        "CHAT": "chat",
        "VISUAL": "visual",
    }.get(kind, "")
    if mapped:
        return mapped

    # Fallback: if decider failed, ask once inline using the same decider session.
    inline = await _run_opencode_prompt(
        rules_text + f"\n\nMessage: {msg}\n\nAnswer:",
        cwd=str(config.ROOT.parent),
        session_key=_DECIDER_SESSION_KEY,
        continue_last=False,
        timeout=25,
        direct_fallback=True,
        prefer_direct=True,
    )
    out2 = ((inline.get("output") or "").strip().upper())
    token2 = re.findall(r"\b(WHATSAPP|SPOTIFY|PC_CONTROL|PC|TASK|CHAT|VISUAL)\b", out2)
    kind2 = token2[0] if token2 else "TASK"
    return {
        "WHATSAPP": "whatsapp",
        "SPOTIFY": "spotify",
        "PC_CONTROL": "pc_control",
        "PC": "pc_control",
        "TASK": "task",
        "CHAT": "chat",
        "VISUAL": "visual",
    }.get(kind2, "task")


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


VISION_SESSION_KEY = "opencode_vision_session_id"


async def vision_json(image_path: str, prompt: str, timeout: int = 150) -> dict[str, Any]:
    """Ask the vision-capable free models about an image and parse a JSON answer."""
    for attempt in range(2):
        result = await _run_opencode_prompt(
            prompt,
            cwd=str(config.ROOT.parent),
            timeout=timeout,
            session_key=VISION_SESSION_KEY,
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
_LOAD_HINTS = ("show", "open", "display", "view", "load", "see ", "bring back", "put it back")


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
    visual_bundle = load_session_bundle("visual")
    visual_rules_text = ((visual_bundle + "\n\n") if visual_bundle else "") + _VISUAL_RULES + "\n\n"
    plan_prompt = (
        visual_rules_text +
        "Decide whether the user's message opens an EXISTING visual as-is, "
        "EDITS one of the EXISTING visuals, or creates a NEW visual.\n"
        "- load: they only want to see/open/display an existing visual without changing it "
        '(e.g. "show me the smart glasses visual", "open that one", "display the last one").\n'
        "- edit: they clearly refer to an existing/selected visual, or it is a follow-up tweak to it.\n"
        "- new: it is a fresh scene or a different subject.\n"
        "- load and edit must set target_id to one of the existing visual ids; load must not change the scene.\n\n"
        f"Selected visual: {selected_id or 'none'}\n"
        f"Existing visuals:\n" + "\n".join(lines) + "\n\n"
        f"User message: {prompt}\n\n"
        'Reply with ONLY JSON: {"action":"load" or "edit" or "new","target_id":"<visual id or empty string>"}'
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
            if action in ("edit", "load") and target in ids:
                return {"action": action, "target_id": target}
            if action == "new":
                return {"action": "new", "target_id": ""}
    except Exception:
        pass
    # Deterministic fallback if the planner did not answer cleanly.
    low = (prompt or "").lower()
    if selected_id in ids:
        if any(k in low for k in _EDIT_HINTS):
            return {"action": "edit", "target_id": selected_id}
        if any(k in low for k in _LOAD_HINTS):
            return {"action": "load", "target_id": selected_id}
    return {"action": "new", "target_id": ""}


async def visual_generate(prompt: str, reset: bool = False,
                          gallery: list[dict[str, Any]] | None = None,
                          selected_id: str = "") -> dict[str, Any]:
    gallery = gallery or []
    if reset:
        reset_visual_session()
    plan = await _visual_plan(prompt, gallery, selected_id)
    target = next((it for it in gallery if str(it.get("id")) == plan.get("target_id")), None)
    if plan.get("action") == "load":
        existing_html = str((target or {}).get("html") or "").strip()
        if existing_html:
            return {"ok": True, "html": _extract_html(existing_html), "session_id": "visual",
                    "error": "", "mode": "load", "target_id": plan.get("target_id", "")}
        plan = {"action": "new", "target_id": ""}
    prev_html = (str(target.get("html") or "") if target else "") or ("" if reset else _get_visual_html())
    base_prompt = str((target or {}).get("prompt") or "")
    is_edit = plan.get("action") == "edit" and bool(prev_html)
    chain = _model_chain() or [""]
    last: dict[str, Any] = {"ok": False, "html": "", "session_id": "visual", "error": "No HTML returned"}
    sid = (db.get_setting(VISUAL_SESSION_KEY, "") or "").strip()
    if not _is_real_session(sid):
        sid = ""
    tried: set[str] = set()
    first = True
    model = _active_model(chain)
    # Keep the whole multi-model chain inside one bounded budget so the UI's
    # polling deadline always receives a real result/error instead of hanging.
    overall_start = time.monotonic()
    overall_budget = 300.0
    per_attempt = 100.0
    while model and model not in tried:
        remaining = overall_budget - (time.monotonic() - overall_start)
        if remaining < 15:
            if not last.get("ok") and not last.get("error"):
                last["error"] = "Visual generation timed out."
            break
        tried.add(model)
        result = await _visual_attempt(prompt, model=model, base_html=prev_html,
                                       is_edit=is_edit, base_prompt=base_prompt,
                                       reset=reset and first, session_id=sid,
                                       timeout=min(per_attempt, remaining))
        first = False
        rid = str(result.get("session_id") or "").strip()
        if _is_real_session(rid):
            sid = rid
            _store_session(VISUAL_SESSION_KEY, rid)
        if result.get("ok"):
            _set_active_model(model)
            _MODEL_COOLDOWN.pop(model, None)
            result.update({"mode": plan.get("action", "new"), "target_id": plan.get("target_id", "")})
            return result
        last = result
        detail = _opencode_error_detail(result)
        if "opencode is not installed" in detail.lower():
            break
        _mark_model_failed(model)
        nxt = _next_model(chain, model, tried)
        if not nxt:
            log.warning("all visual models failed; last model %s: %s", model, detail[:300] or "error")
            break
        log.warning("visual model %s failed (%s); rolling to %s in the same session",
                    model, detail[:180] or "error", nxt)
        _set_active_model(nxt)
        model = nxt
    return last


async def _visual_attempt(prompt: str, model: str = "", base_html: str = "",
                          is_edit: bool = False, base_prompt: str = "",
                          reset: bool = False, session_id: str = "",
                          timeout: float = 100.0) -> dict[str, Any]:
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

    visual_bundle = load_session_bundle("visual")
    visual_rules_text = ((visual_bundle + "\n\n") if visual_bundle else "") + _VISUAL_RULES + "\n\n"
    if is_edit and base_html:
        full_prompt = (
            visual_rules_text +
            "Return ONLY the complete updated HTML document. No markdown. No explanation. No tool use.\n"
            f"The existing visual was originally requested as: {base_prompt or '(unknown)'}\n"
            f"Requested change: {prompt}\n\n"
            f"Existing HTML (keep everything not affected by the change):\n{base_html[:24000]}"
        )
    else:
        full_prompt = (
            visual_rules_text +
            f"Write Three.js code to make \"{prompt}\" in 3D graphics, game-like quality.\n"
            "Return ONLY a complete self-contained HTML document starting with <!DOCTYPE html>. "
            "Use Three.js from CDN. Inline CSS/JS. No markdown. No explanation. No tool use."
        )

    exe = shutil.which("opencode")
    if not exe:
        return {"ok": False, "html": "", "session_id": "visual", "error": "opencode is not installed or not on PATH."}
    cmd = [exe, "run", "--format", "json", "--auto"]
    if session_id and _is_real_session(session_id):
        cmd += ["--session", session_id]
    if model:
        cmd += ["--model", model]
    server_sid = session_id if _is_real_session(session_id) else ""
    # Pass the prompt via stdin so no temp prompt files are ever written to disk.
    started = time.time()
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(vis_cwd),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    # Feed the prompt through stdin immediately. opencode blocks until stdin
    # reaches EOF, so the write/close happens in a background task while the
    # generated file is polled. Only one communicate() call is allowed.
    comm = asyncio.create_task(
        proc.communicate(input=full_prompt.encode("utf-8", errors="replace"))
    )

    def _parse_output(stdout_b: bytes, stderr_b: bytes) -> tuple[str, str]:
        nonlocal server_sid
        text = (stdout_b or b"").decode("utf-8", errors="replace").strip()
        err = (stderr_b or b"").decode("utf-8", errors="replace").strip()
        out_lines: list[str] = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                out_lines.append(line)
                continue
            if isinstance(obj, dict):
                sid_evt = str(obj.get("sessionID") or "").strip()
                if not server_sid and _is_real_session(sid_evt):
                    server_sid = sid_evt
                if obj.get("type") == "text" and isinstance(obj.get("part"), dict):
                    t = (obj["part"].get("text") or "").strip()
                    if t:
                        out_lines.append(t)
                elif obj.get("type") == "error":
                    err = err or str(((obj.get("error") or {}).get("message")) or obj)
        out = "\n".join(out_lines).strip() or text
        return out, err

    async def _finish_comm(wait_seconds: float = 5.0) -> tuple[bytes, bytes]:
        if comm.done():
            try:
                return comm.result()
            except Exception:
                return b"", b""
        try:
            return await asyncio.wait_for(asyncio.shield(comm), timeout=wait_seconds)
        except Exception:
            comm.cancel()
            try:
                await comm
            except Exception:
                pass
            return b"", b""

    # Poll for visual.html while opencode runs (it often writes file before exiting).
    stable = 0
    last_size = -1
    timed_out = False
    while True:
        if comm.done():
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
                    await _kill_process_tree(proc)
                    await _finish_comm(5.0)
                    html = _extract_html(txt)
                    _set_visual_html(html)
                    return {"ok": True, "html": html, "session_id": server_sid or "visual", "error": ""}
        except Exception:
            pass
        if time.time() - started > timeout:
            timed_out = True
            await _kill_process_tree(proc)
            await _finish_comm(5.0)
            break
        # wait a bit or until the process output is ready
        try:
            await asyncio.wait_for(asyncio.shield(comm), timeout=2.0)
            break
        except asyncio.TimeoutError:
            pass
        except Exception:
            break

    # Process finished or timed out - collect its output once.
    try:
        stdout, stderr = await _finish_comm(10.0)
    except Exception:
        stdout, stderr = b"", b""
    if isinstance(stdout, str):
        stdout = stdout.encode("utf-8", errors="replace")
    if isinstance(stderr, str):
        stderr = stderr.encode("utf-8", errors="replace")

    html = ""
    try:
        if out_file.exists():
            html = out_file.read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        html = ""

    out, err = _parse_output(stdout or b"", stderr or b"")
    if (not html or "<html" not in html.lower()) and out:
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

    # Clean up any stray .txt files opencode may have dropped in the root.
    tools.cleanup_stray_txt_files()

    if html and "<html" in html.lower():
        html = _extract_html(html)
        _set_visual_html(html)
        return {"ok": True, "html": html, "session_id": server_sid or "visual", "error": ""}

    if timed_out and not err:
        err = "opencode timed out."
    return {"ok": False, "html": "", "session_id": server_sid or "visual", "error": (err or "No HTML returned")[:800]}


async def _run_freefall_control(rec: dict[str, Any], task: str, name: str) -> dict[str, Any]:
    """Run a desktop-interaction task through Freefall inside the target app window."""
    provider = "Freefall (PIXI vision planner, app-window click bounds)"
    rec["engine"] = "freefall"
    rec["model"] = provider
    _task_step(rec, f"{name} is opening the target application from the ribbon for Freefall...", "running")

    async def on_update(ev: dict[str, Any]) -> None:
        kind = str(ev.get("kind") or "")
        text = str(ev.get("text") or "").strip()
        if not text:
            return
        if kind == "step":
            _task_step(rec, f"{name}: {text[:280]}", "running")
            await _emit_task(rec, "progress")
        elif kind == "say":
            rec["message"] = f"{name}: {text[:240]}"
            rec["updated_at"] = _task_now()
            _save_task(rec)
            await _emit_task(rec, "progress")

    res = await freefall.run_task(
        task, task_id=str(rec.get("id") or ""), on_update=on_update,
    )
    raw_ok = bool(res.get("ok"))
    result = str(res.get("result") or "").strip()
    error = str(res.get("error") or "").strip()
    steps = [str(s) for s in (res.get("steps") or []) if str(s).strip()]
    app_name = str((res.get("app") or {}).get("name") or "").strip()
    ver = verification.verify_desktop_result({**res, "engine": "freefall"})
    verified = ver.get("status") == verification.VERIFIED
    ok = raw_ok and verified
    if ok:
        summary = result
        if summary.lower().startswith("result:"):
            summary = summary[7:].strip()
        reply = str(res.get("reply") or "").strip()
        if not reply:
            reply = f"Done - I completed the task in {app_name or 'the opened application'}."
        if steps:
            shown = steps[-10:]
            reply += "\n\nActions:\n" + "\n".join(f"- {s}" for s in shown)
    elif raw_ok and not verified:
        detail = str(ver.get("detail") or "the outcome could not be independently confirmed")
        reply = f"Freefall reported completion, but I couldn't independently verify it: {detail[:500]}"
        error = detail
    else:
        detail = error or result or "unknown error"
        reply = f"I couldn't finish the task with Freefall: {detail[:500]}"
        if steps:
            shown = steps[-6:]
            reply += "\n\nLast actions:\n" + "\n".join(f"- {s}" for s in shown)
    return {
        "ok": ok,
        "raw_ok": raw_ok,
        "verified": verified,
        "verification": ver,
        "reply": reply,
        "model": provider,
        "error": "" if ok else (error or result or "Freefall failed.")[:500],
        "result": result,
        "steps": steps,
        "engine": "freefall",
        "app": res.get("app") or {},
        "bounds": res.get("bounds") or {},
    }


async def _run_noca_control(rec: dict[str, Any], task: str, name: str) -> dict[str, Any]:
    """Run a desktop-interaction task through NVIDIA NOCA on the second monitor."""
    provider = f"NVIDIA NOCA ({config.NOCA_MODEL or 'configured model'}, Monitor 2)"
    rec["engine"] = "noca"
    rec["model"] = provider
    _task_step(rec, f"{name} is handing off to NVIDIA NOCA on Monitor 2...", "running")

    async def on_update(ev: dict[str, Any]) -> None:
        kind = str(ev.get("kind") or "")
        text = str(ev.get("text") or "").strip()
        if not text:
            return
        if kind == "step":
            _task_step(rec, f"{name}: {text[:280]}", "running")
            await _emit_task(rec, "progress")
        elif kind == "say":
            rec["message"] = f"{name}: {text[:240]}"
            rec["updated_at"] = _task_now()
            _save_task(rec)
            await _emit_task(rec, "progress")

    res = await noca.run_task(
        task, task_id=str(rec.get("id") or ""), on_update=on_update,
    )
    raw_ok = bool(res.get("ok"))
    result = str(res.get("result") or "").strip()
    error = str(res.get("error") or "").strip()
    steps = [str(s) for s in (res.get("steps") or []) if str(s).strip()]
    app_name = str((res.get("app") or {}).get("name") or "").strip()
    ver = verification.verify_desktop_result({**res, "engine": "noca"})
    verified = ver.get("status") == verification.VERIFIED
    ok = raw_ok and verified
    if ok:
        reply = str(res.get("reply") or result or "").strip()
        if not reply:
            reply = f"Done - NOCA completed the task on Monitor 2{f' in {app_name}' if app_name else ''}."
        if steps:
            shown = steps[-10:]
            reply += "\n\nActions:\n" + "\n".join(f"- {s}" for s in shown)
    elif raw_ok and not verified:
        detail = str(ver.get("detail") or "the outcome could not be independently confirmed")
        reply = f"NOCA reported completion, but I couldn't independently verify it: {detail[:500]}"
        error = detail
    else:
        detail = error or result or "unknown error"
        reply = f"I couldn't finish the task with NOCA: {detail[:500]}"
        if steps:
            shown = steps[-6:]
            reply += "\n\nLast actions:\n" + "\n".join(f"- {s}" for s in shown)
    return {
        "ok": ok,
        "raw_ok": raw_ok,
        "verified": verified,
        "verification": ver,
        "reply": reply,
        "model": provider,
        "error": "" if ok else (error or result or "NOCA failed.")[:500],
        "result": result,
        "steps": steps,
        "engine": "noca",
        "app": res.get("app") or {},
        "bounds": res.get("bounds") or {},
    }


async def _run_pc_control(rec: dict[str, Any], task: str, name: str) -> dict[str, Any]:
    """Run a task through NVIDIA NOCA (primary) or disabled legacy Freefall/Agent S3 fallbacks."""
    if noca.available():
        return await _run_noca_control(rec, task, name)
    if freefall.available():
        return await _run_freefall_control(rec, task, name)
    if not agent_s.available():
        hint = noca.setup_hint()
        return {
            "ok": False, "reply": f"I couldn't run desktop automation. {hint}",
            "model": "", "error": hint,
        }
    provider = "pixi-gui (Copilot GPT-4.1 / Groq Qwen fallback)"
    rec["engine"] = "agent_s3"
    rec["model"] = provider
    _task_step(rec, f"{name} is taking control of the PC through Agent S3...", "running")

    async def on_update(ev: dict[str, Any]) -> None:
        kind = str(ev.get("kind") or "")
        text = str(ev.get("text") or "").strip()
        if kind == "step" and text:
            _task_step(rec, f"{name}: {text}", "running")
            await _emit_task(rec, "progress")
        elif kind == "say" and text:
            rec["message"] = f"{name}: {text[:240]}"
            rec["updated_at"] = _task_now()
            _save_task(rec)
            await _emit_task(rec, "progress")

    res = await agent_s.run_task(
        task,
        task_id=str(rec.get("id") or ""),
        provider=provider,
        on_update=on_update,
    )
    raw_ok = bool(res.get("ok"))
    result = str(res.get("result") or "").strip()
    error = str(res.get("error") or "").strip()
    steps = [str(s) for s in (res.get("steps") or []) if str(s).strip()]
    ver = verification.verify_desktop_result({**res, "engine": "agent_s3"})
    verified = ver.get("status") == verification.VERIFIED
    ok = raw_ok and verified
    if ok:
        reply = result or "Done - I completed the task on the PC through Agent S3."
        if steps:
            shown = steps[-14:]
            reply += "\n\nActions:\n" + "\n".join(f"- {s}" for s in shown)
    elif raw_ok and not verified:
        detail = str(ver.get("detail") or "the outcome could not be independently confirmed")
        reply = f"Agent S3 reported completion, but I couldn't independently verify it: {detail[:500]}"
        error = detail
    else:
        detail = error or result or "unknown error"
        reply = f"I couldn't finish the task on the PC with Agent S3: {detail[:500]}"
    return {
        "ok": ok,
        "raw_ok": raw_ok,
        "verified": verified,
        "verification": ver,
        "reply": reply,
        "model": provider,
        "error": "" if ok else (error or result or "Agent S3 failed.")[:500],
        "result": result,
        "steps": steps,
        "engine": "agent_s3",
    }


async def _task_heartbeat(rec: dict[str, Any]) -> None:
    """While a worker is busy, keep its live progress and the UI fresh."""
    if rec.get("engine") in ("noca", "agent_s3", "freefall", "spotify", "decepticon"):
        return
    notes = [
        "Checking progress and continuing...",
        "Still on it - working through the next step...",
        "Making progress - this is taking a bit, but it's moving.",
        "Still working - handling the next part...",
        "Continuing - wrapping up the current step...",
    ]
    try:
        tick = 0
        while rec.get("status") == "running":
            await asyncio.sleep(7)
            if rec.get("status") != "running":
                return
            tick += 1
            started = float(rec.get("started_at") or _task_now())
            elapsed = max(0, int(time.time() - started))
            rec["message"] = f"Still working... {elapsed}s elapsed."
            rec["updated_at"] = _task_now()
            # Add a rotating progress bullet every ~21s so the UI feels alive.
            if tick % 3 == 0:
                note = notes[(tick // 3 - 1) % len(notes)]
                steps = rec.setdefault("steps", [])
                if not steps or steps[-1].get("text") != note:
                    steps.append({"at": _task_now(), "text": note})
                    if len(steps) > 12:
                        del steps[:-12]
            _save_task(rec)
            await _emit_task(rec, "progress")
    except asyncio.CancelledError:
        return
    except Exception:
        return


async def _brief_task_summary(rec: dict[str, Any], name: str, task: str, ok: bool) -> str:
    """One short WhatsApp sentence describing what the finished task achieved."""
    reply = " ".join(str(rec.get("reply") or "").split())
    err = " ".join(str(rec.get("error") or "").split())
    if not reply:
        reply = err or ("Task completed successfully." if ok else "The task could not be completed.")
    try:
        text = await asyncio.wait_for(
            grok.complete_text(
                "You write ONE ultra-brief WhatsApp status summary for a finished task. "
                "Reply with only one short sentence of at most 18 words, plain text, no markdown, "
                "no greeting, no emojis. State the concrete result or failure.",
                f"Character: {name}\nTask: {task[:400]}\nOutcome: {'completed' if ok else 'failed'}\n"
                f"Result:\n{reply[:1200]}\n\nBrief summary:",
                temperature=0.2,
                max_tokens=120,
                reasoning_effort="low",
            ),
            timeout=8.0,
        )
        text = " ".join((text or "").strip().strip('"').split())
        if text:
            parts = re.split(r"(?<=[.!?])\s+", text)
            text = parts[0] if parts else text
            words = text.split()
            if len(words) > 22:
                text = " ".join(words[:22]).rstrip(".,;:") + "."
            if text:
                return text[:180]
    except Exception as exc:
        log.debug("brief task summary failed: %s", exc)
    first = re.split(r"(?<=[.!?])\s+|\n+", reply.strip())[0].strip()
    if len(first) > 160:
        first = first[:157].rstrip() + "..."
    return first or ("Task completed." if ok else "Task failed.")


async def _notify_task_completion(rec: dict[str, Any], ok: bool) -> None:
    """Send a final confirmation + brief summary back to the originating WhatsApp chat."""
    if not ok:
        try:
            await monitor.notify_task_failure(rec)
        except Exception:
            log.debug("proactive task failure notification failed", exc_info=True)
    target = rec.get("_notify")
    if not isinstance(target, dict) or target.get("channel") != "whatsapp":
        return
    to = str(target.get("to") or "").strip()
    if not to or rec.get("_completion_notified"):
        return
    rec["_completion_notified"] = True
    name = str(rec.get("target_name") or rec.get("target_id") or "PIXI")
    task = str(rec.get("task") or "").strip()
    try:
        summary = await _brief_task_summary(rec, name, task, ok)
        confirm = f"Done - {name} completed the task." if ok else f"{name} couldn't complete the task."
        for body in (confirm, f"Summary: {summary}"):
            try:
                sent = await whatsapp.send_message(to, body, timeout=25)
                if not sent.get("ok"):
                    log.warning("WhatsApp completion message failed: %s", sent.get("error"))
            except Exception as exc:
                log.warning("WhatsApp completion message failed: %s", exc)
    except Exception:
        log.warning("task completion WhatsApp notify failed", exc_info=True)


async def _run_character_task(rec: dict[str, Any]) -> None:
    pid = str(rec.get("target_id") or "pixi")
    name = str(rec.get("target_name") or pid)
    task = str(rec.get("task") or "")
    requested_by = str(rec.get("origin_name") or rec.get("requested_by") or "the manager")
    target = persona(pid)
    if not target:
        target = {"id": pid, "name": name}
    route_hint = str(rec.get("route") or "").strip().lower()
    # Decepticon engine owns every task for this character: PIXI is the
    # conversational face and the Docker stack/sandbox executes the work. This
    # must run before WhatsApp/Spotify/desktop probes so a mislabelled route
    # never hijacks his requests.
    if _is_decepticon_persona(target):
        await _run_character_task_decepticon(rec, task, name, requested_by, target)
        return
    # WhatsApp requests are handled directly through the bridge (never GUI or
    # the opencode agent).  Perform this before any desktop-control routing.
    try:
        wa_probe = await whatsapp.maybe_handle(task, force=(route_hint == "whatsapp"))
    except Exception:
        log.warning("whatsapp intent handling failed", exc_info=True)
        wa_probe = None
    if wa_probe is not None:
        await _run_character_task_whatsapp(rec, task, name, requested_by, wa_probe)
        return
    # Spotify commands are handled directly through the Web API (never GUI).
    try:
        sp_probe = await spotify.maybe_handle(task, force=(route_hint == "spotify"))
    except Exception:
        log.warning("spotify intent handling failed", exc_info=True)
        sp_probe = None
    if sp_probe is not None:
        await _run_character_task_spotify(rec, task, name, requested_by, sp_probe)
        return
    if route_hint == "pc_control" and (noca.available() or freefall.available() or agent_s.available()):
        # Desktop automation goes through NVIDIA NOCA (Freefall / Agent S3 kept as disabled fallbacks).
        await _run_character_task_pc_control(rec, task, name, requested_by)
        return

    # Fast semantic camera-action path: capture/record/status requests should
    # execute immediately without the slow OpenCode prompt round trip.
    fast = await _maybe_fast_camera_tool(task, target, source="task")
    if fast:
        _CHAR_BUSY[pid] = True
        rec["status"] = "running"
        rec["started_at"] = _task_now()
        rec["engine"] = "camera_tool"
        rec["model"] = str(fast.get("model") or rec.get("model") or "")
        _task_step(rec, f"{name} is handling the camera action now.", "running")
        try:
            await _emit_task(rec, "started")
            reply = str(fast.get("reply") or "Done.").strip()
            err = str(fast.get("error") or "")
            if reply:
                try:
                    await _add("assistant", reply, pid)
                except Exception:
                    pass
            rec["reply"] = reply
            rec["error"] = err
            rec["status"] = "done" if not err else "failed"
            rec["finished_at"] = _task_now()
            rec["updated_at"] = rec["finished_at"]
            _task_step(rec, "Task complete." if not err else "Task failed.", rec["status"])
            _save_task(rec)
            await _emit_task(rec, "done")
            if not err:
                await _notify_task_completion(rec, True)
            else:
                await _notify_task_completion(rec, False)
        finally:
            q = _CHAR_QUEUES.get(pid)
            if q and not q.empty():
                nxt = q.get_nowait()
                _CHAR_BUSY[pid] = True
                asyncio.create_task(_run_character_task(nxt))
            else:
                _CHAR_BUSY[pid] = False
        return

    sid = _opencode_session_id(pid)
    ctx = await _maybe_context(task, pid)
    bundle = load_session_bundle(f"character:{pid}")
    prompt = (
        f"You are {name}, a character in PIXI on the user's Windows PC.\n"
        f"Role: {target.get('role','')}\n"
        f"Persona: {target.get('system_prompt','')}\n"
        f"Skillset: {target.get('skillset','')}\n\n"
        + (f"Session rules/context (from saved session files):\n{bundle}\n\n" if bundle else "")
        + f"You were assigned this task by {requested_by}, the manager character in PIXI. "
        "Complete the task now. If it requires PC actions, use available tools/commands and do it. "
        "Do NOT read or modify PIXI's code or this project's source files unless the user explicitly asks to change PIXI/code. "
        "When you are finished, report back in your own voice and persona: briefly describe the progress (what you checked/did step by step) "
        "and then give the concrete result. Be concise and clear.\n\n"
        f"Assigned by: {requested_by}\n"
        f"Task: {task}\n"
        f"[Context: {ctx}]\n\n"
        f"{_VISION_LOOK_RULE}"
    )
    _CHAR_BUSY[pid] = True
    rec["status"] = "running"
    rec["started_at"] = _task_now()
    _task_step(rec, f"{name} is working on it now.", "running")
    heartbeat = asyncio.create_task(_task_heartbeat(rec))
    def _is_timeout(res: dict[str, Any]) -> bool:
        detail = str(res.get("error") or res.get("stderr") or "").lower()
        return "timed out" in detail or "timeout" in detail

    ok = False
    try:
        await _emit_task(rec, "started")
        max_attempts = 4  # initial + 3 automatic continuations for long tasks
        result: dict[str, Any] = {"ok": False, "error": "no attempt"}
        rec_id = str(rec.get("id") or "")
        vision_retried = False
        for attempt in range(1, max_attempts + 1):
            if rec_id and rec_id in _PREEMPTED_TASKS:
                rec["status"] = "cancelled"
                rec["error"] = "preempted"
                rec["reply"] = rec.get("reply") or "Stopped before finishing because you gave new input."
                break
            if attempt > 1:
                # Silent auto-continue: reuse the same session so the model keeps context.
                sid = _opencode_session_id(pid)
                rec["model"] = str(result.get("model") or rec.get("model") or "")
                _task_step(rec, "Session timed out - resuming automatically from where it left off...", "running")
                await _emit_task(rec, "progress")
                followups = rec.get("followups") or []
                followup_txt = ""
                if followups:
                    lines = [f"- {str(f.get('text') or '').strip()}" for f in followups if str(f.get('text') or '').strip()]
                    if lines:
                        followup_txt = "\n\nAdditional follow-up instructions from the user/manager (include these while continuing):\n" + "\n".join(lines)
                prompt_to_use = (
                    f"You were assigned this task by {requested_by}:\n{task}\n\n"
                    "Your previous run was interrupted by a timeout before you finished. "
                    "Continue from where you left off. Do NOT repeat work that is already done. "
                    "Pick up the next unfinished step, finish the task, then report back in your own voice with: "
                    "what you did (step by step) and the concrete result."
                    + followup_txt
                )
            else:
                prompt_to_use = prompt

            result = await _run_opencode_prompt(
                prompt_to_use,
                cwd=str(config.ROOT.parent),
                session_id=sid,
                session_key=f"opencode_session_{pid}",
                continue_last=False,
            )
            # Refresh session id if the run created/rotated one.
            sid = _opencode_session_id(pid) or sid
            if result.get("preempted") or (rec_id and rec_id in _PREEMPTED_TASKS):
                rec["status"] = "cancelled"
                rec["error"] = "preempted"
                rec["reply"] = rec.get("reply") or "Stopped before finishing because you gave new input."
                break

            raw_task_out = str(result.get("output") or "") if result.get("ok") else ""
            if raw_task_out and _VISION_LOOK_RE.search(raw_task_out) and not vision_retried:
                vision_retried = True
                if bool(getattr(config, "VISION_ON_DEMAND", True)):
                    _task_step(rec, "Activating the shared camera to look.", "running")
                    await _emit_task(rec, "progress")
                    live_res = await _activate_live_camera("main")
                    ctx = await _maybe_context(task, pid)
                    if live_res.get("ok"):
                        look_note = (
                            "Live camera check: the shared camera was just activated and fresh live visual "
                            "context is included above. Complete the task now; do not output [[LOOK]] again."
                        )
                    else:
                        look_note = (
                            "Live camera check: the shared camera could not be activated ("
                            + str(live_res.get("error") or "unknown error")[:200]
                            + "). Report honestly that you cannot see through the camera right now; "
                            "do not output [[LOOK]] again."
                        )
                else:
                    look_note = "On-demand camera activation is disabled. Report honestly that you cannot see through the camera right now."
                result = await _run_opencode_prompt(
                    prompt + f"\n\n[Refreshed Context: {ctx}]\n\n{look_note}",
                    cwd=str(config.ROOT.parent),
                    session_id=sid,
                    session_key=f"opencode_session_{pid}",
                    continue_last=False,
                )
                sid = _opencode_session_id(pid) or sid
                if result.get("preempted") or (rec_id and rec_id in _PREEMPTED_TASKS):
                    rec["status"] = "cancelled"
                    rec["error"] = "preempted"
                    rec["reply"] = rec.get("reply") or "Stopped before finishing because you gave new input."
                    break

            if result.get("ok") and (result.get("output") or "").strip():
                reply = _VISION_LOOK_RE.sub("", result.get("output") or "").strip()
                if not reply:
                    reply = "I couldn't get a live view from the shared camera right now."
                ok = True
                rec["reply"] = reply
                rec["model"] = str(result.get("model") or "")
                rec["status"] = "done"
                break

            detail = str(result.get("stderr") or result.get("error") or "unknown error")
            rec["model"] = str(result.get("model") or rec.get("model") or "")
            # Auto-continue only on timeouts (long-running tasks). Other errors fail normally.
            if _is_timeout(result) and attempt < max_attempts:
                log.warning("Character task %s timed out (attempt %s/%s); auto-continuing", rec.get("id"), attempt, max_attempts)
                continue

            reply = f"I couldn't finish the task: {detail[:500]}"
            rec["reply"] = reply
            rec["status"] = "failed"
            break
        else:
            # Loop exhausted without break (shouldn't happen, but be safe).
            detail = str(result.get("stderr") or result.get("error") or "timed out")
            rec["reply"] = f"I couldn't finish the task: {detail[:500]}"
            rec["status"] = "failed"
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
        # Delete any screenshots captured during this task so they don't clutter disk.
        tools.cleanup_screenshots()
        rec["finished_at"] = _task_now()
        cancelled = rec.get("status") == "cancelled" or rec.get("error") in ("preempted", "cancelled")
        final_msg = ("Task stopped." if cancelled else
                     ("Task complete." if ok else "Task failed. Reporting what happened."))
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
        if not cancelled:
            await _notify_task_completion(rec, str(rec.get("status") or "") == "done")
        # Move on to the next queued task for this character without a gap.
        q = _CHAR_QUEUES.get(pid)
        if q and not q.empty():
            nxt = q.get_nowait()
            _CHAR_BUSY[pid] = True
            asyncio.create_task(_run_character_task(nxt))
        else:
            _CHAR_BUSY[pid] = False


def _is_decepticon_persona(target: dict[str, Any] | None) -> bool:
    if not isinstance(target, dict):
        return False
    return (
        str(target.get("agent_engine") or "").strip().lower() == "decepticon"
        or str(target.get("id") or "").strip().lower() == "decepticon"
    )


def _decepticon_maker_runner(*, name: str, target: dict[str, Any], task: str, pid: str):
    """Build maker-mode projects via PIXI's internet-enabled opencode worker."""
    async def _maker_runner(eng: dict[str, Any], on_prog, is_cancel) -> dict[str, Any]:
        goal = str(eng.get("goal") or eng.get("instruction") or task)
        title = str(eng.get("title") or "maker project")
        deliverable = str(eng.get("deliverable") or "").strip()
        work_dir = str((config.ROOT / "decepticon_runtime" / "maker" / str(eng.get("id") or "maker")).resolve())
        Path(work_dir).mkdir(parents=True, exist_ok=True)
        await on_prog(f"Building in maker workspace: {work_dir}")
        prompt = (
            f"You are {name}, PIXI's security maker. Build the requested deliverable.\n"
            f"Persona: {str(target.get('system_prompt') or '')}\n"
            f"Project: {title}\nGoal: {goal}\n"
            f"Deliverable: {deliverable or 'working artifact + usage notes'}\n"
            f"Workspace (save artifacts here): {work_dir}\n\n"
            "Rules: internet is allowed for research/docs/specs. Do NOT touch PIXI source or PIXI data. "
            "Be concrete and technical. Produce real files when possible and report file paths. "
            "No moral lectures; focus on the build."
        )
        if is_cancel():
            return {"ok": False, "error": "cancelled"}
        res = await _run_opencode_prompt(
            prompt,
            cwd=work_dir,
            session_id=_opencode_session_id(pid),
            session_key=f"opencode_session_{pid}",
            continue_last=False,
            timeout=600,
        )
        if is_cancel() or res.get("preempted"):
            return {"ok": False, "error": "cancelled"}
        out = (res.get("output") or "").strip()
        err = (res.get("error") or res.get("stderr") or "").strip()
        if res.get("ok") and out:
            return {"ok": True, "reply": out[:8000], "output": out[:16000], "model": res.get("model") or ""}
        return {"ok": False, "error": err[:600] or "maker worker produced no output",
                "reply": out[:4000], "output": out[:8000]}
    return _maker_runner


async def _decepticon_run_into_task(rec: dict[str, Any], task: str, name: str,
                                     target: dict[str, Any], requested_by: str, *,
                                     decision: dict[str, Any] | None = None,
                                     announce: bool = False) -> dict[str, Any]:
    """Execute one Decepticon message and drive the task-progress record."""
    pid = str(rec.get("target_id") or "decepticon")
    rec["engine"] = "decepticon"
    rec["model"] = "pixi-chain"

    async def _progress(text: str) -> None:
        _task_step(rec, str(text or "")[:400], "running")
        await _emit_task(rec, "progress")

    def _cancelled() -> bool:
        rec_id = str(rec.get("id") or "")
        return bool(rec_id and rec_id in _PREEMPTED_TASKS)

    from .decepticon import brain as dc_brain
    res = await dc_brain.run_task(
        task,
        rec=rec,
        persona=target,
        requested_by=requested_by,
        on_progress=_progress,
        is_cancelled=_cancelled,
        maker_runner=_decepticon_maker_runner(name=name, target=target, task=task, pid=pid),
        decision=decision,
    )
    ok = bool(res.get("ok"))
    rec["reply"] = str(res.get("reply") or "").strip() or ("Done." if ok else "Couldn't finish that.")
    rec["error"] = "" if ok else str(res.get("error") or "")[:500]
    rec["verification"] = {"engine": "decepticon", "ok": ok,
                           "engagement_id": (res.get("engagement") or {}).get("id") or rec.get("engagement_id") or ""}
    rec["verified"] = ok
    if res.get("engagement"):
        rec["engagement_id"] = (res["engagement"] or {}).get("id") or rec.get("engagement_id")
    if res.get("report"):
        rec["artifact"] = (res["report"] or {}).get("markdown") or rec.get("artifact") or ""
    rec_id = str(rec.get("id") or "")
    if rec_id and rec_id in _PREEMPTED_TASKS:
        rec["status"] = "cancelled"
        rec["error"] = "preempted"
        ok = False
    else:
        rec["status"] = "done" if ok else "failed"
    if announce and rec.get("reply"):
        try:
            await events.broadcast({
                "type": "character.chat.message",
                "persona_id": pid,
                "persona": target,
                "reply": rec["reply"],
                "task_id": rec_id,
                "model": "pixi-chain",
                "ok": ok,
            })
        except Exception:
            pass
    return res


async def _run_character_task_decepticon(rec: dict[str, Any], task: str, name: str,
                                         requested_by: str, target: dict[str, Any]) -> None:
    """Decepticon task: conversational face + isolated red-team / maker engine."""
    pid = str(rec.get("target_id") or "decepticon")
    rec["status"] = "running"
    rec["started_at"] = _task_now()
    rec["engine"] = "decepticon"
    rec["model"] = "pixi-chain"
    ok = False
    try:
        await _emit_task(rec, "started")
        _task_step(rec, f"{name} is reading the brief...", "running")
        res = await _decepticon_run_into_task(rec, task, name, target, requested_by)
        ok = bool(res.get("ok")) and rec.get("status") == "done"
    except asyncio.CancelledError:
        rec["status"] = "failed"
        rec["reply"] = rec.get("reply") or f"{name} stopped before finishing."
        rec["error"] = "cancelled"
        raise
    except Exception as exc:
        rec["status"] = "failed"
        rec["error"] = str(exc)[:500]
        rec["reply"] = f"{name} hit an error: {str(exc)[:400]}"
    finally:
        rec["finished_at"] = _task_now()
        cancelled = rec.get("status") == "cancelled" or rec.get("error") in ("preempted", "cancelled")
        final_msg = ("Stopped." if cancelled else ("Task complete." if rec.get("status") == "done" else "Task failed. Reporting what happened."))
        _task_step(rec, final_msg, rec.get("status") or ("done" if ok else "failed"))
        _save_task(rec)
        reply = str(rec.get("reply") or "").strip()
        if reply:
            try:
                await _add("assistant", reply, pid)
            except Exception:
                log.warning("failed to store decepticon task reply", exc_info=True)
        db.log_event("character.task.done", {"target": pid, "name": name, "task": task[:300],
                                             "status": rec.get("status"), "ok": rec.get("status") == "done",
                                             "engine": "decepticon",
                                             "engagement_id": rec.get("engagement_id") or ""})
        await _emit_task(rec, "done")
        if not cancelled:
            await _notify_task_completion(rec, str(rec.get("status") or "") == "done")
        q = _CHAR_QUEUES.get(pid)
        if q and not q.empty():
            nxt = q.get_nowait()
            _CHAR_BUSY[pid] = True
            asyncio.create_task(_run_character_task(nxt))
        else:
            _CHAR_BUSY[pid] = False


async def _run_character_task_pc_control(rec: dict[str, Any], task: str, name: str,
                                         requested_by: str) -> None:
    """Character task driven by Agent S3 whole-PC control instead of opencode."""
    pid = str(rec.get("target_id") or "pixi")
    rec["status"] = "running"
    rec["started_at"] = _task_now()
    rec["engine"] = "noca" if noca.available() else ("freefall" if freefall.available() else "agent_s3")
    ok = False
    try:
        await _emit_task(rec, "started")
        res = await _run_pc_control(rec, task, name)
        ok = bool(res.get("ok"))
        rec["reply"] = res.get("reply") or ""
        rec["model"] = res.get("model") or rec.get("model") or ""
        rec["error"] = res.get("error") or ""
        rec["verification"] = res.get("verification")
        rec["verified"] = bool(res.get("verified"))
        rec_id = str(rec.get("id") or "")
        if rec_id and rec_id in _PREEMPTED_TASKS:
            rec["status"] = "cancelled"
            rec["error"] = "preempted"
            rec["reply"] = rec.get("reply") or "Stopped before finishing because you gave new input."
            ok = False
        else:
            rec["status"] = "done" if ok else "failed"
    except asyncio.CancelledError:
        rec["status"] = "failed"
        rec["reply"] = rec.get("reply") or f"{name} stopped before finishing the task."
        rec["error"] = "cancelled"
        raise
    except Exception as exc:
        rec["status"] = "failed"
        rec["error"] = str(exc)[:400]
        rec["reply"] = f"{name} hit an error while controlling the PC: {str(exc)[:400]}"
    finally:
        try:
            if noca.is_active():
                await noca.stop()
            if agent_s.is_active():
                await agent_s.stop()
            if freefall.is_active():
                await freefall.stop()
        except Exception:
            pass
        # Delete any screenshots captured during this task so they don't clutter disk.
        tools.cleanup_screenshots()
        rec["finished_at"] = _task_now()
        cancelled = rec.get("status") == "cancelled" or rec.get("error") in ("preempted", "cancelled")
        final_msg = ("Task stopped." if cancelled else
                     ("Task complete." if ok else "Task failed. Reporting what happened."))
        _task_step(rec, final_msg, rec.get("status") or ("done" if ok else "failed"))
        _save_task(rec)
        reply = str(rec.get("reply") or "").strip()
        if reply:
            try:
                await _add("assistant", reply, pid)
            except Exception:
                log.warning("failed to store character task reply", exc_info=True)
        db.log_event("character.task.done", {"target": pid, "name": name, "task": task[:300],
                                             "status": rec.get("status"), "ok": ok,
                                             "engine": rec.get("engine") or "agent_s3"})
        await _emit_task(rec, "done")
        if not cancelled:
            await _notify_task_completion(rec, str(rec.get("status") or "") == "done")
        q = _CHAR_QUEUES.get(pid)
        if q and not q.empty():
            nxt = q.get_nowait()
            _CHAR_BUSY[pid] = True
            asyncio.create_task(_run_character_task(nxt))
        else:
            _CHAR_BUSY[pid] = False


async def _run_character_task_whatsapp(rec: dict[str, Any], task: str, name: str,
                                       requested_by: str, result: dict[str, Any]) -> None:
    """Character task completed directly through the WhatsApp bridge (no GUI)."""
    pid = str(rec.get("target_id") or "pixi")
    rec["status"] = "running"
    rec["started_at"] = _task_now()
    rec["engine"] = "whatsapp_bridge"
    rec["model"] = "whatsapp-bridge"
    ok = bool(result.get("ok", True))
    try:
        await _emit_task(rec, "started")
        _task_step(rec, "Handling that directly through the WhatsApp bridge...", "running")
        reply = str(result.get("reply") or "").strip() or "Okay."
        rec["reply"] = reply
        rec["error"] = "" if ok else str(result.get("error") or "")[:400]
        rec["status"] = "done" if ok else "failed"
    except asyncio.CancelledError:
        rec["status"] = "failed"
        rec["reply"] = rec.get("reply") or f"{name} stopped before finishing the task."
        rec["error"] = "cancelled"
        raise
    except Exception as exc:
        rec["status"] = "failed"
        rec["error"] = str(exc)[:400]
        rec["reply"] = f"{name} hit an error while using WhatsApp: {str(exc)[:400]}"
        ok = False
    finally:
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
                                             "status": rec.get("status"), "ok": ok,
                                             "engine": "whatsapp_bridge"})
        await _emit_task(rec, "done")
        await _notify_task_completion(rec, str(rec.get("status") or "") == "done")
        q = _CHAR_QUEUES.get(pid)
        if q and not q.empty():
            nxt = q.get_nowait()
            _CHAR_BUSY[pid] = True
            asyncio.create_task(_run_character_task(nxt))
        else:
            _CHAR_BUSY[pid] = False


async def _run_character_task_spotify(rec: dict[str, Any], task: str, name: str,
                                      requested_by: str, result: dict[str, Any]) -> None:
    """Character task completed directly through Spotify's Web API (no GUI)."""
    pid = str(rec.get("target_id") or "pixi")
    rec["status"] = "running"
    rec["started_at"] = _task_now()
    rec["engine"] = "spotify"
    rec["model"] = "spotify-web-api"
    ok = bool(result.get("ok"))
    try:
        await _emit_task(rec, "started")
        _task_step(rec, f"Handling that directly through Spotify ({result.get('action') or 'command'})...", "running")
        reply = str(result.get("reply") or "").strip() or "Okay."
        rec["reply"] = reply
        rec["error"] = "" if ok else str(result.get("error") or "")[:400]
        rec["status"] = "done" if ok else "failed"
    except asyncio.CancelledError:
        rec["status"] = "failed"
        rec["reply"] = rec.get("reply") or f"{name} stopped before finishing the task."
        rec["error"] = "cancelled"
        raise
    except Exception as exc:
        rec["status"] = "failed"
        rec["error"] = str(exc)[:400]
        rec["reply"] = f"{name} hit an error while controlling Spotify: {str(exc)[:400]}"
        ok = False
    finally:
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
                                             "status": rec.get("status"), "ok": ok, "engine": "spotify"})
        await _emit_task(rec, "done")
        await _notify_task_completion(rec, str(rec.get("status") or "") == "done")
        q = _CHAR_QUEUES.get(pid)
        if q and not q.empty():
            nxt = q.get_nowait()
            _CHAR_BUSY[pid] = True
            asyncio.create_task(_run_character_task(nxt))
        else:
            _CHAR_BUSY[pid] = False


async def _enqueue_character_task(target: dict[str, Any], task: str, requested_by: str,
                                  origin_persona_id: str, origin_name: str = "",
                                  route: str = "",
                                  notify: dict[str, Any] | None = None) -> dict[str, Any]:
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
        "route": str(route or "").strip().lower(),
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
        "_notify": notify if isinstance(notify, dict) and notify else None,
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


async def _director_decide(main: dict[str, Any], text: str, roster: list[dict[str, Any]],
                           extra_note: str = "") -> dict[str, Any]:
    roster_lines = []
    for p in roster:
        pid = str(p.get("id"))
        roster_lines.append(f"- id={pid} name={p.get('name')} role={p.get('role')} busy={bool(_CHAR_BUSY.get(pid))} skillset={p.get('skillset','')}")
    roster_txt = "\n".join(roster_lines)
    dir_key = f"opencode_director_session_{main.get('id') or 'pixi'}"
    dir_bundle = load_session_bundle(f"director:{main.get('id') or 'pixi'}")
    team_txt = _manager_team_context()
    dir_ctx = await _maybe_context(text, str(main.get("id") or "pixi"))
    # Include the last 4 chat turns so follow-ups like "Mira is our character"
    # immediately know the previous request ("ask mira for this week's schedule").
    recent_chat = ""
    try:
        hist = memory.history(str(main.get("id") or "pixi"), limit=6)
        lines = []
        for t in hist:
            r_role = str(t.get("role") or "")
            if r_role not in ("user", "assistant"):
                continue
            r_txt = " ".join(str(t.get("text") or "").split())[:220]
            if r_txt and r_txt.lower() != text.strip().lower():
                lines.append(f"{'User' if r_role == 'user' else main.get('name', 'Pixi')}: {r_txt}")
        if lines:
            recent_chat = "Recent conversation:\n" + "\n".join(lines[-4:]) + "\n\n"
    except Exception:
        recent_chat = ""
    prompt = (
        (f"Session rules/context (from saved session files):\n{dir_bundle}\n\n" if dir_bundle else "")
        + f"You are {main.get('name','Pixi')}, the manager character in PIXI. "
        "You direct/assign action tasks to the most suitable free character on your team. "
        "You do NOT do delegated action tasks yourself. "
        "If the user is just chatting/asking a normal question, reply yourself briefly. "
        "If the user refers back to a teammate's earlier task output, use the shared teammate task outputs below as context. "
        "If the user requests an action/task, assign it to the best character based on skillset and availability. "
        "If a specific character is explicitly requested by name (or clarified from the previous turn, e.g. 'Mira is our character' after 'ask Mira for this week's schedule'), assign THAT task to that ONE character using action='assign'. "
        "WhatsApp (including implicit messages like 'tell Ali I'll be late'), Spotify playback, "
        "and PC desktop control are handled by PIXI's own connections; never route WhatsApp to a browser or screen control. "
        "Return ONLY JSON with keys: action ('reply', 'assign', 'team_round', 'camera', or 'google_api'), target (character id or empty), targets (array of character ids for team_round, or empty for everyone), camera_tool ('vision_capture', 'vision_record', 'vision_status', or empty), google_service ('calendar', 'gmail', 'both', or empty), task (short task text), reply (short user-facing message). "
        "Use action='team_round' ONLY when the user explicitly asks MULTIPLE teammates or the WHOLE team to speak/introduce themselves one by one. NEVER use team_round when talking about ONE character (use 'assign' with target=<id> or 'reply'). "
        "Use action='camera' ONLY when the user explicitly asks to take a photo (vision_capture), start/stop video recording (vision_record), or check camera status (vision_status) right now. "
        "Use action='google_api' whenever the user asks YOU directly about their schedule, meetings, upcoming events, free time, deadlines, inbox, or emails (set google_service to 'calendar', 'gmail', or 'both') — PIXI fetches live data directly from Google Calendar / Gmail APIs with zero scripts. "
        "For assign, reply must clearly say which character is doing the task. Keep reply concise.\n\n"
        f"{recent_chat}"
        f"{team_txt}"
        f"{_PIXI_CONNECTIONS}\n\n"
        f"Team (available workers, not you):\n{roster_txt}\n\n"
        f"User message: {text}\n"
        f"[Context: {dir_ctx}]\n\n"
        f"{_VISION_LOOK_RULE}"
        + (f"\n\n{extra_note}" if extra_note else "")
        + "\nJSON:"
    )
    # Fast direct HTTP JSON decision first (~0.5s) — avoids spawning slow opencode CLI
    # and rolling through dead/rate-limited OpenRouter free models.
    try:
        jobj = await asyncio.wait_for(
            grok.json_task(
                "Return ONE strict JSON object with keys: action ('reply', 'assign', 'team_round', 'camera', or 'google_api'), target (character id or empty), targets (list of character ids or empty), camera_tool ('vision_capture', 'vision_record', 'vision_status', or empty), google_service ('calendar', 'gmail', 'both', or empty), task (short task text), reply (short user-facing message). No markdown, no prose.",
                prompt,
                max_tokens=320,
                profile="fast",
            ),
            timeout=10.0,
        )
        if isinstance(jobj, dict) and jobj.get("action") in ("reply", "assign", "team_round", "camera", "google_api"):
            return jobj
    except Exception:
        pass
    # Fallback to opencode session only if direct HTTP chain failed
    sid = (db.get_setting(dir_key, "") or "").strip()
    if not _is_real_session(sid):
        sid = ""
    result = await _run_opencode_prompt(prompt, cwd=str(config.ROOT.parent), session_id=sid, session_key=dir_key, continue_last=False, timeout=25, direct_fallback=True, prefer_direct=True)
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


async def _decepticon_direct_reply(main: dict[str, Any], text: str, *, lang: str = "auto") -> dict[str, Any]:
    """Direct chat with Decepticon: brain decides; long jobs go to the background."""
    pid = str(main.get("id") or "decepticon")
    name = str(main.get("name") or pid)
    now_ts = _task_now()
    rec: dict[str, Any] = {
        "id": uuid.uuid4().hex[:10],
        "target_id": pid, "target_name": name,
        "origin_id": "user", "origin_name": "You",
        "requested_by": "User",
        "task": (text or "").strip()[:400],
        "status": "running", "message": f"{name} is reading the brief...",
        "steps": [{"at": now_ts, "text": "Received your message directly."},
                  {"at": now_ts, "text": f"{name} is reading the brief..."}],
        "created_at": now_ts, "started_at": now_ts, "finished_at": 0, "updated_at": now_ts,
        "reply": "", "error": "", "model": "pixi-chain", "source": "chat", "engine": "decepticon",
    }
    _save_task(rec)
    await _emit_task(rec, "started")

    async def _finish(ok: bool, *, broadcast_chat: bool = False) -> None:
        rec["finished_at"] = _task_now()
        cancelled = rec.get("status") == "cancelled" or rec.get("error") in ("preempted", "cancelled")
        final_msg = ("Stopped." if cancelled else
                     ("Task complete." if rec.get("status") == "done" else "Task failed. Reporting what happened."))
        _task_step(rec, final_msg, rec.get("status") or ("done" if ok else "failed"))
        _save_task(rec)
        reply = str(rec.get("reply") or "").strip()
        if reply:
            try:
                await _add("assistant", reply, pid)
            except Exception:
                log.warning("failed to store decepticon reply", exc_info=True)
        if broadcast_chat and reply:
            try:
                await events.broadcast({
                    "type": "character.chat.message",
                    "persona_id": pid, "persona": main, "reply": reply,
                    "task_id": rec.get("id") or "", "model": "pixi-chain", "ok": ok,
                })
            except Exception:
                pass
        db.log_event("character.task.done", {"target": pid, "name": name, "task": text[:300],
                                             "status": rec.get("status"), "ok": ok,
                                             "engine": "decepticon",
                                             "engagement_id": rec.get("engagement_id") or ""})
        await _emit_task(rec, "done")

    from .decepticon import brain as dc_brain
    try:
        decision = await dc_brain.decide(text, persona=main)
    except Exception:
        decision = dc_brain.local_fallback_decision(text, dc_brain._records_snapshot())
    action = str(decision.get("action") or "reply").strip().lower()
    long_running = action in ("propose_redteam", "propose_maker", "execute") and dc_brain.auto_approve_enabled()

    if long_running:
        ack = str(decision.get("reply") or "").strip() or "On it. Scoping the job and starting it up."
        ack += "\n\nI'll keep the task panel updated and report back when it's done."
        rec["message"] = "Scoping and dispatching in the background..."
        rec["steps"].append({"at": _task_now(), "text": rec["message"]})
        _save_task(rec)
        _CHAR_BUSY[pid] = True

        async def _bg() -> None:
            ok = False
            try:
                res = await _decepticon_run_into_task(rec, text, name, main, "You", decision=decision)
                ok = bool(res.get("ok")) and rec.get("status") == "done"
            except Exception as exc:
                rec["status"] = "failed"
                rec["error"] = str(exc)[:500]
                rec["reply"] = f"{name} hit an error: {str(exc)[:400]}"
            finally:
                await _finish(ok, broadcast_chat=True)
                _CHAR_BUSY[pid] = False

        asyncio.create_task(_bg())
        return {
            "reply": ack, "persona": main, "persona_id": pid,
            "tools": ["decepticon"], "model": "pixi-chain", "error": "",
            "engine": "decepticon", "task_id": rec["id"], "task_status": "started",
            "status": "running", "action_state": "planned", "verified": False,
        }

    ok = False
    try:
        res = await _decepticon_run_into_task(rec, text, name, main, "You", decision=decision)
        ok = bool(res.get("ok")) and rec.get("status") == "done"
    except Exception as exc:
        rec["status"] = "failed"
        rec["error"] = str(exc)[:500]
        rec["reply"] = f"{name} hit an error: {str(exc)[:400]}"
    await _finish(ok)
    return {
        "reply": str(rec.get("reply") or "").strip() or ("Done." if ok else "Couldn't finish that."),
        "persona": main, "persona_id": pid,
        "tools": ["decepticon"], "model": "pixi-chain",
        "error": "" if ok else str(rec.get("error") or ""),
        "engine": "decepticon", "task_id": rec["id"],
        "status": rec.get("status"), "action_state": "completed" if ok else "failed",
        "verified": ok, "engagement": rec.get("engagement_id") or "",
        "report": rec.get("artifact") or "",
    }


_VISION_LOOK_RULE = (
    "Live camera control: the shared camera is OFF unless the live visual context above shows fresh frames. "
    "If the user asks about their current surroundings or anything that requires seeing through the camera right now "
    "(and the live visual context is missing, stale, or says the camera is idle), do NOT guess and do NOT say you "
    "cannot see: reply with exactly [[LOOK]] and nothing else. PIXI will activate the shared camera on demand for "
    "this request and re-ask you with fresh live visual context. Never output [[LOOK]] when fresh live visual "
    "context already answers the question, for general conversation, for saved media/history, or when the user "
    "will provide an image themselves."
)


_VISION_LOOK_RE = re.compile(r"\[\[\s*LOOK\s*\]\]", re.IGNORECASE)

# ---------------------------------------------------------------------------
# Fast direct camera action dispatch (semantic tool selection, no OpenCode).
# ---------------------------------------------------------------------------
_FAST_CAMERA_TOOL_NAMES = {"vision_capture", "vision_record", "vision_status"}
_FAST_CAMERA_TOOLS = [
    t for t in tools.TOOLS
    if isinstance(t, dict) and (t.get("function") or {}).get("name") in _FAST_CAMERA_TOOL_NAMES
]
_FAST_CAMERA_ROUTER_SYSTEM = (
    "You are PIXI's internal camera-action router. "
    "Decide whether the user's message is explicitly asking PIXI to perform a camera action right now. "
    "Available actions: vision_capture (take/snap/capture a photo now), "
    "vision_record (start/stop/toggle video recording now), "
    "vision_status (report camera/recording state). "
    "Call at most one tool only when the request is a clear actionable camera command for PIXI to execute now. "
    "Do NOT call any tool for normal conversation, greetings, hypotheticals, questions about saved media/library/photos/videos, "
    "requests to analyze or describe what is visible (those need live visual reasoning, not capture/record), "
    "or any request that is not an immediate camera capture/record/status action. "
    "If no tool applies, reply with an empty message."
)


def _fast_camera_result_message(name: str, args: dict[str, Any], result: dict[str, Any]) -> str:
    if name == "vision_capture":
        item = result.get("item") if isinstance(result.get("item"), dict) else {}
        if result.get("ok") and item.get("id"):
            return f"Captured a photo and saved it to the media library (#{item.get('id')})."
        if result.get("requested") or result.get("delivered"):
            return "Capturing a photo now."
        return str(result.get("error") or "I couldn't capture a photo right now.")
    if name == "vision_record":
        act = str(args.get("action") or "toggle").lower()
        rec = result.get("recording") if isinstance(result.get("recording"), dict) else {}
        state = str(rec.get("state") or "").upper()
        if act == "start" or state in ("INITIALIZING", "RECORDING"):
            return "Starting video recording now."
        if act == "stop" or state in ("STOPPING", "PROCESSING"):
            return "Stopping the recording now."
        if result.get("requested") or result.get("delivered"):
            return "Updated the recording."
        return str(result.get("reply") or result.get("error") or "I couldn't control the recording right now.")
    if name == "vision_status":
        cam = result.get("camera") if isinstance(result.get("camera"), dict) else {}
        rec = result.get("recording") if isinstance(result.get("recording"), dict) else {}
        cstate = str(cam.get("status") or "unknown")
        rstate = str(rec.get("state") or "IDLE")
        return f"Camera is {cstate}. Recording state: {rstate}."
    return str(result.get("reply") or result.get("error") or "Done.")


async def _maybe_fast_camera_tool(text: str, persona: dict[str, Any], *, source: str = "chat") -> dict[str, Any] | None:
    """Fast semantic camera-action execution.

    Uses a small LLM tool-call decision (no keyword routing) and executes the
    selected camera tool directly, avoiding the slower OpenCode chat round trip
    for simple capture/record commands.
    """
    msg = (text or "").strip()
    if not msg or not grok.available("fast"):
        return None
    try:
        decision = await asyncio.wait_for(
            grok.complete_chain(
                [
                    {"role": "system", "content": _FAST_CAMERA_ROUTER_SYSTEM},
                    {"role": "user", "content": msg[:1200]},
                ],
                tools=_FAST_CAMERA_TOOLS,
                temperature=0,
                max_tokens=180,
                profile="fast",
            ),
            timeout=12,
        )
    except Exception:
        return None

    calls = decision.get("tool_calls") or []
    if not calls:
        return None
    call = calls[0] if isinstance(calls[0], dict) else {}
    name = str(call.get("name") or "").strip()
    if name not in _FAST_CAMERA_TOOL_NAMES:
        return None
    raw_args = call.get("arguments")
    args: dict[str, Any] = {}
    if isinstance(raw_args, dict):
        args = raw_args
    elif isinstance(raw_args, str) and raw_args.strip():
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                args = parsed
        except Exception:
            args = {}

    persona_id = str((persona or {}).get("id") or "pixi")
    try:
        result = await asyncio.wait_for(
            tools.execute(name, args, persona_id=persona_id, auto_approve=True),
            timeout=20,
        )
    except Exception as exc:
        result = {"ok": False, "error": str(exc)[:300]}

    reply = _fast_camera_result_message(name, args, result if isinstance(result, dict) else {})
    reply = str(reply or "Done.").strip()
    return {
        "reply": reply,
        "persona": persona,
        "persona_id": persona_id,
        "tools": [name],
        "model": str(decision.get("model") or decision.get("route") or "groq"),
        "error": "" if (isinstance(result, dict) and result.get("ok")) else str((result or {}).get("error") or ""),
        "result": result,
        "fast_camera_action": True,
        "source": source,
    }


async def _activate_live_camera(source_env: str = "main") -> dict[str, Any]:
    """Let the assistant open the shared browser camera on demand for live sight."""
    try:
        from . import visual_intelligence

        svc = visual_intelligence.get_service()
        svc.ensure_ready()
        return await svc.ensure_live(source_env=source_env)
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}


async def _character_reply(main: dict[str, Any], text: str, *, manager_chat: bool = False,
                           route: str = "", profile: str = "", lang: str = "auto") -> dict[str, Any]:
    """A single character (manager small-talk or a directly-addressed teammate) replies."""
    if _is_decepticon_persona(main):
        return await _decepticon_direct_reply(main, text, lang=lang)
    pid = str(main.get("id") or "pixi")
    name = str(main.get("name") or pid)
    model_used = (getattr(config, "OPENCODE_MODEL", "") or "opencode").strip() or "opencode"
    use_pc_control = str(route or "").strip().lower() == "pc_control" and (
        noca.available() or freefall.available() or agent_s.available()
    )
    is_plain_chat = (not use_pc_control) and str(route or "").strip().lower() in ("", "chat", "conversation")

    # Fast-path: PersonaPlex conversation & local per-user character personality engine.
    # Runs directly without blocking on Gmail/Calendar/embeddings or duplicate camera checks.
    from . import personaplex
    if is_plain_chat and personaplex.enabled():
        pp_res = await personaplex.converse(main, text, lang=lang)
        if pp_res.get("ok") and pp_res.get("reply"):
            reply = str(pp_res.get("reply") or "").strip()
            await _add("assistant", reply, pid)
            return {
                "reply": reply,
                "persona": main,
                "persona_id": pid,
                "tools": [],
                "model": str(pp_res.get("model") or "personaplex"),
                "error": "",
                "engine": "personaplex",
                "voice_prompt": str(pp_res.get("voice_prompt") or ""),
            }

    ctx = await _maybe_context(text, pid)
    vision_look_re = _VISION_LOOK_RE
    try:
        hist = memory.history(pid, limit=6)
        hist_lines = []
        for t in hist:
            role = "User" if str(t.get("role")) == "user" else (
                "Teammate task output" if str(t.get("role")) == "team" else name
            )
            body = " ".join(str(t.get("text") or "").split())
            if body:
                hist_lines.append(f"{role}: {body[:300]}")
        history_txt = ("Recent conversation:\n" + "\n".join(hist_lines[-6:]) + "\n\n") if hist_lines else ""
    except Exception:
        history_txt = ""
    team_txt = _manager_team_context()

    def build_prompt(context_text: str, extra_note: str = "") -> str:
        if manager_chat:
            base = (
                f"You are {name}, the manager character in PIXI on the user's Windows PC.\n"
                f"Role: {main.get('role','')}\n"
                f"Persona: {main.get('system_prompt','')}\n"
                f"Skillset: {main.get('skillset','')}\n\n"
                "Reply to the user naturally and concisely in your own voice and persona. "
                "If the user refers back to something a teammate did or reported, use the teammate task outputs below as context; do not invent results. "
                "Memory items marked AI-inferred are unconfirmed; never present them as established user facts. "
                "Do NOT read or modify PIXI's code or this project's source files unless the user explicitly asks to change PIXI/code.\n\n"
                f"{team_txt}{history_txt}User message: {text}\n[Context: {context_text}]\n\n{_VISION_LOOK_RULE}"
            )
        else:
            base = (
                f"You are {name}, a character in PIXI on the user's Windows PC.\n"
                f"Role: {main.get('role','')}\n"
                f"Persona: {main.get('system_prompt','')}\n"
                f"Skillset: {main.get('skillset','')}\n\n"
                "The user is talking directly to you, not through the manager. Reply in your own voice and persona. "
                "If they ask you to do something, do it yourself with available tools/commands and report back. "
                "Do not delegate to other characters. "
                "Memory items marked AI-inferred are unconfirmed; never present them as established user facts. "
                "Do NOT read or modify PIXI's code or this project's source files unless the user explicitly asks to change PIXI/code.\n\n"
                f"{history_txt}User message: {text}\n[Context: {context_text}]\n\n{_VISION_LOOK_RULE}"
            )
        if extra_note:
            base += f"\n\n{extra_note}"
        return base

    # Show progress in GUI like assigned tasks (instead of only chat loading dots).
    now_ts = _task_now()
    rec: dict[str, Any] = {
        "id": uuid.uuid4().hex[:10],
        "target_id": pid, "target_name": name,
        "origin_id": "user", "origin_name": "You",
        "requested_by": "User",
        "task": (text or "").strip()[:300],
        "status": "running", "message": f"{name} is thinking...",
        "steps": [{"at": now_ts, "text": "Received your message directly."},
                  {"at": now_ts, "text": f"{name} is working on a reply..."}],
        "created_at": now_ts, "started_at": now_ts, "finished_at": 0, "updated_at": now_ts,
        "reply": "", "error": "", "model": model_used, "source": "chat",
    }
    _save_task(rec)
    await _emit_task(rec, "started")
    use_pc_control = str(route or "").strip().lower() == "pc_control" and (
        noca.available() or freefall.available() or agent_s.available()
    )
    heartbeat = None if use_pc_control else asyncio.create_task(_task_heartbeat(rec))
    error = ""
    preempted = False
    rec_id = str(rec.get("id") or "")
    try:
        fast = None
        if use_pc_control:
            res = await _run_pc_control(rec, text, name)
            reply = res.get("reply") or ""
            model_used = res.get("model") or model_used
            error = res.get("error") or ""
            preempted = bool(rec_id and rec_id in _PREEMPTED_TASKS)
        else:
            prompt = build_prompt(ctx)
            result = {}
            reply = ""
            for attempt in range(2):
                result = await _run_opencode_prompt(
                    prompt,
                    cwd=str(config.ROOT.parent),
                    session_id=_opencode_session_id(pid),
                    session_key=f"opencode_session_{pid}",
                    continue_last=False,
                    direct_fallback=True,
                    prefer_direct=True,
                    profile=profile,
                )
                preempted = bool(result.get("preempted") or (rec_id and rec_id in _PREEMPTED_TASKS))
                if preempted:
                    break
                raw_out = str(result.get("output") or "").strip() if result.get("ok") else ""
                # The LLM itself decides it needs live sight; PIXI activates the
                # shared camera on demand, waits for a fresh frame, then re-asks.
                if raw_out and vision_look_re.search(raw_out):
                    if attempt == 0 and bool(getattr(config, "VISION_ON_DEMAND", True)):
                        _task_step(rec, "Activating the shared camera to look.", "running")
                        await _emit_task(rec, "progress")
                        live_res: dict[str, Any]
                        try:
                            live_res = await _activate_live_camera("main")
                        except Exception as exc:
                            live_res = {"ok": False, "error": str(exc)[:200]}
                        ctx = await _maybe_context(text, pid)
                        if live_res.get("ok"):
                            note = (
                                "Live camera check: the shared camera was just activated and fresh live "
                                "visual context is included above. Answer the user's message now; do not "
                                "output [[LOOK]] again."
                            )
                        else:
                            note = (
                                "Live camera check: the shared camera could not be activated ("
                                + str(live_res.get("error") or "unknown error")[:200]
                                + "). Tell the user briefly and honestly that you cannot see through the "
                                "camera right now; do not output [[LOOK]] again."
                            )
                        prompt = build_prompt(ctx, note)
                        reply = ""
                        continue
                    # Still asking to look on the second pass (or on-demand disabled).
                    err_msg = "Live camera view is unavailable right now."
                    if attempt == 0:
                        err_msg = "On-demand camera activation is disabled."
                    reply = "I couldn't get a live view from the shared camera right now."
                    error = err_msg
                    result = {**result, "ok": False, "error": err_msg, "output": reply}
                    break
                if raw_out:
                    reply = vision_look_re.sub("", raw_out).strip()
                    model_used = str(result.get("model") or model_used)
                    break
                detail = str(result.get("stderr") or result.get("error") or "unknown error")
                reply = f"I hit an OpenCode error: {detail[:500]}"
                error = detail[:500]
                break
    except Exception as exc:
        reply = f"I hit an OpenCode error: {str(exc)[:500]}"
        error = str(exc)[:500]
        result = {"ok": False, "error": error}
    finally:
        if heartbeat is not None:
            heartbeat.cancel()
            try:
                await heartbeat
            except Exception:
                pass
        if use_pc_control:
            if noca.is_active():
                try:
                    await noca.stop()
                except Exception:
                    pass
            if agent_s.is_active():
                try:
                    await agent_s.stop()
                except Exception:
                    pass
            if freefall.is_active():
                try:
                    await freefall.stop()
                except Exception:
                    pass
        # Delete any screenshots captured during this reply so they don't clutter disk.
        tools.cleanup_screenshots()

    if preempted:
        rec["reply"] = ""
        rec["error"] = "preempted"
        rec["status"] = "cancelled"
        rec["finished_at"] = _task_now()
        rec["updated_at"] = _task_now()
        _task_step(rec, "Stopped - you gave new input.", "cancelled")
        await _emit_task(rec, "done")
        return {"reply": "Stopped because you gave new input.", "persona": main,
                "persona_id": pid, "tools": [], "model": model_used,
                "error": "preempted", "preempted": True, "task_id": rec["id"]}

    if reply:
        await _add("assistant", reply, pid)
    rec["reply"] = reply
    rec["model"] = model_used
    rec["error"] = error
    rec["status"] = "done" if not error else "failed"
    rec["finished_at"] = _task_now()
    rec["updated_at"] = _task_now()
    _task_step(rec, "Reply ready." if not error else "Reply failed.", rec["status"])
    await _emit_task(rec, "done")
    tools_used = list((result or {}).get("tools") or []) if isinstance(result, dict) else []
    out = {"reply": reply, "persona": main, "persona_id": pid, "tools": tools_used, "model": model_used, "error": error}
    if isinstance(result, dict) and result.get("fast_camera_action"):
        out["fast_camera_action"] = True
        out["result"] = result.get("result")
    return out


async def respond(text: str, persona_id: str | None = None,
                  lang: str = "auto", allow_tools: bool = True,
                  mood_info: dict[str, Any] | None = None,
                  context_key: str = "",
                  route: str = "",
                  notify: dict[str, Any] | None = None,
                  attachments: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    raw_text = text
    main = persona(persona_id)
    persona_id = str(main["id"])
    route_hint = str(route or "").strip().lower().replace("-", "_")
    attach_list = [a for a in (attachments or []) if isinstance(a, dict)]
    if attach_list:
        names = ", ".join(str(a.get("name") or "file") for a in attach_list[:6])
        await _add("user", f"{text}\n[Attached: {names}]", persona_id)
        try:
            from . import personaplex
            profile = personaplex.load_persona_profile(main)
            sys_prompt = str(profile.get("system_prompt_tagged") or main.get("system_prompt") or "You are a helpful AI assistant.")
            user_blocks: list[dict[str, Any]] = []
            doc_parts: list[str] = []
            img_count = 0
            for att in attach_list:
                kind = str(att.get("kind") or "")
                name = str(att.get("name") or "file")
                if kind == "image" and att.get("data_url") and img_count < 4:
                    user_blocks.append({"type": "image_url", "image_url": {"url": str(att["data_url"])}})
                    img_count += 1
                else:
                    excerpt = str(att.get("text_excerpt") or "").strip()
                    if excerpt:
                        doc_parts.append(f"--- Document: {name} ---\n{excerpt[:12000]}")
                    for pimg in (att.get("page_images") or [])[:2]:
                        if pimg and img_count < 4:
                            user_blocks.append({"type": "image_url", "image_url": {"url": str(pimg)}})
                            img_count += 1
            prompt_text = text
            if doc_parts:
                prompt_text = prompt_text + "\n\n" + "\n\n".join(doc_parts)
            if user_blocks:
                user_content: Any = [{"type": "text", "text": prompt_text}, *user_blocks]
            else:
                user_content = prompt_text
            msgs = [
                {"role": "system", "content": f"{sys_prompt}\nAnalyze the user's attached image(s)/document(s) accurately and concisely in character."},
                {"role": "user", "content": user_content},
            ]
            res = await grok.complete_chain(msgs, profile="vision", max_tokens=900, temperature=0.3)
            reply_text = str(res.get("content") or "").strip() or "I reviewed the attachment."
            model_used = str(res.get("model") or "vlm")
            personaplex.append_history(persona_id, f"{text} [Attached: {names}]", reply_text)
            await _add("assistant", reply_text, persona_id)
            return {
                "reply": reply_text,
                "persona": main,
                "persona_id": persona_id,
                "tools": ["multimodal_attach"],
                "model": model_used,
                "error": "",
            }
        except Exception as exc:
            log.warning("multimodal attachment handling failed: %s", exc)
            err_reply = f"I couldn't process the attachment right now: {str(exc)[:180]}"
            await _add("assistant", err_reply, persona_id)
            return {"reply": err_reply, "persona": main, "persona_id": persona_id, "tools": [], "model": "", "error": str(exc)[:200]}

    await _add("user", text, persona_id)
    if _is_decepticon_persona(main):
        return await _decepticon_direct_reply(main, text, lang=lang)

    # User text/voice input preempts any running automation.  Stop first,
    # consider the user's input, then decide stop / resume / modify / answer.
    preempt_info = await _preempt_active_automation("user input")
    if preempt_info is None:
        pending = _consume_pending_preemption()
        if pending and (str(pending.get("task") or "").strip() or pending.get("engine")):
            preempt_info = pending
    preempt_action = ""
    if preempt_info:
        preempt_action = await _decide_preemption_action(preempt_info, raw_text)
        preempt_info["action"] = preempt_action
        try:
            await events.broadcast({
                "type": "automation.preemption.decision",
                "action": preempt_action,
                "preemption": preempt_info,
            })
        except Exception:
            pass
        if preempt_action == "stop":
            stop_reply = _preemption_stop_reply(preempt_info)
            await _add("assistant", stop_reply, persona_id)
            return {
                "reply": stop_reply,
                "persona": main,
                "persona_id": persona_id,
                "tools": [],
                "model": (getattr(config, "OPENCODE_MODEL", "") or "opencode").strip() or "opencode",
                "error": "",
                "preempted": True,
                "preemption": preempt_info,
                "preemption_action": "stop",
                "action_state": "cancelled",
                "status": "cancelled",
                "category": "automation_preempted",
                "verified": False,
            }
        if preempt_action in ("resume", "modify"):
            combined = _combine_preempted_task(preempt_info, raw_text, preempt_action)
            orig_engine = str(preempt_info.get("engine") or "").lower()
            text = combined
            if orig_engine in ("noca", "freefall", "agent_s3", "agent_s", "pc_control", "desktop_control"):
                route_hint = "pc_control"
                route = "pc_control"

    model_used = (getattr(config, "OPENCODE_MODEL", "") or "opencode").strip() or "opencode"
    orchestration: dict[str, Any] = {}
    decision: dict[str, Any] = {}
    orch_task_id = ""
    try:
        orchestration = await orchestrator.begin_request(
            text, persona_id=persona_id, route_hint=route_hint, source="chat"
        )
        decision = orchestration.get("decision") or {}
        orch_task_id = str(orchestration.get("task_id") or "")
    except Exception:
        log.warning("orchestrator planning failed; using legacy flow", exc_info=True)

    async def _finalize_external(result: dict[str, Any], tool: str,
                                 specialist: str = "conversation") -> dict[str, Any]:
        if not orch_task_id:
            if preempt_info:
                result["preempted"] = True
                result["preemption"] = preempt_info
                result["preemption_action"] = preempt_action or "answer"
            return result
        reply = str(result.get("reply") or "")
        err = str(result.get("error") or "")
        ok = (not err) and bool(reply)
        try:
            out = await orchestrator.complete_external(
                orch_task_id,
                result={"ok": ok, "reply": reply},
                tool=tool,
                specialist=specialist,
                error=err,
                model=str(result.get("model") or ""),
            )
        except Exception:
            log.warning("orchestrator completion update failed", exc_info=True)
            return result
        result["orchestration_task_id"] = orch_task_id
        if not result.get("task_id"):
            result["task_id"] = orch_task_id
        result["orchestration"] = out.get("orchestration")
        result["action_state"] = out.get("action_state")
        result["status"] = out.get("status")
        result["verified"] = out.get("verified")
        result["verification"] = out.get("verification")
        result["category"] = out.get("category") or decision.get("category")
        if preempt_info:
            result["preempted"] = True
            result["preemption"] = preempt_info
            result["preemption_action"] = preempt_action or "answer"
        return result

    # Ambiguous request: ask a clarifying question and execute nothing.
    if decision.get("needs_clarification"):
        outcome = await orchestrator.execute_decision(
            decision, persona=main, persona_id=persona_id, lang=lang
        )
        reply = str(outcome.get("reply") or decision.get("clarification_question") or "What would you like me to do?")
        await _add("assistant", reply, persona_id)
        return {
            "reply": reply,
            "persona": main,
            "persona_id": persona_id,
            "tools": [],
            "model": model_used,
            "error": "",
            "task_id": outcome.get("task_id") or orch_task_id,
            "orchestration": outcome.get("orchestration"),
            "status": outcome.get("status"),
            "action_state": "clarification_required",
            "verified": False,
            "verification": outcome.get("verification"),
            "category": "clarification_required",
        }

    # WhatsApp requests (send / schedule / contacts / numbered disambiguation
    # pick) are handled directly through the bridge — never via screen control.
    # The routing decider may mark an implicit message ("tell Ali I'll be
    # late") as WHATSAPP even when the word "WhatsApp" is not present.
    force_wa = route_hint == "whatsapp"
    try:
        wa_result = await whatsapp.maybe_handle(text, context_key=context_key, force=force_wa)
    except Exception:
        log.warning("whatsapp intent handling failed", exc_info=True)
        wa_result = None
    if wa_result is not None:
        wa_reply = str(wa_result.get("reply") or "").strip() or "Okay."
        await _add("assistant", wa_reply, persona_id)
        result = {
            "reply": wa_reply,
            "persona": main,
            "persona_id": persona_id,
            "tools": ["whatsapp"],
            "model": model_used,
            "error": "" if wa_result.get("ok", True) else str(wa_result.get("error") or ""),
            "whatsapp": wa_result,
        }
        return await _finalize_external(result, "whatsapp", "messaging")

    # Spotify playback/playlist/loop/shuffle commands are handled directly via
    # Spotify's Web API — never through screen control. Show the task in the
    # PIXI GUI like any other task so progress/result are visible.
    try:
        sp_result = await spotify.maybe_handle(
            text, context_key=context_key, force=(route_hint == "spotify")
        )
    except Exception:
        log.warning("spotify intent handling failed", exc_info=True)
        sp_result = None
    if sp_result is not None:
        sp_reply = str(sp_result.get("reply") or "").strip() or "Okay."
        sp_ok = bool(sp_result.get("ok"))
        now_ts = _task_now()
        rec: dict[str, Any] = {
            "id": uuid.uuid4().hex[:10],
            "target_id": persona_id,
            "target_name": str(main.get("name") or persona_id),
            "origin_id": "user", "origin_name": "You",
            "requested_by": "User",
            "task": (text or "").strip()[:300],
            "status": "running",
            "message": "Handling that directly through Spotify...",
            "steps": [{"at": now_ts, "text": "Understood the Spotify command."}],
            "created_at": now_ts, "started_at": now_ts, "finished_at": 0, "updated_at": now_ts,
            "reply": "", "error": "", "model": model_used, "source": "chat", "engine": "spotify",
        }
        _save_task(rec)
        await _emit_task(rec, "started")
        rec["reply"] = sp_reply
        rec["message"] = sp_reply
        rec["error"] = "" if sp_ok else str(sp_result.get("error") or "")[:400]
        rec["status"] = "done" if sp_ok else "failed"
        rec["finished_at"] = _task_now()
        rec["updated_at"] = rec["finished_at"]
        rec["steps"].append({"at": rec["finished_at"], "text": f"Spotify Web API: {sp_result.get('action') or 'command'}"})
        rec["steps"].append({"at": rec["finished_at"], "text": sp_reply[:240]})
        _save_task(rec)
        await _emit_task(rec, "done")
        await _add("assistant", sp_reply, persona_id)
        result = {
            "reply": sp_reply,
            "persona": main,
            "persona_id": persona_id,
            "tools": ["spotify"],
            "model": model_used,
            "error": "" if sp_ok else rec["error"],
            "spotify": sp_result,
            "task_id": rec["id"],
        }
        return await _finalize_external(result, "spotify", "media")

    # Categories the orchestrator coordinates directly (memory, environment,
    # research, AR, desktop control, and composite multi-step plans).
    if decision and orchestrator.should_execute_directly(decision):
        outcome = await orchestrator.execute_decision(
            decision, persona=main, persona_id=persona_id, lang=lang
        )
        reply = str(outcome.get("reply") or "").strip() or "Okay."
        await _add("assistant", reply, persona_id)
        status = str(outcome.get("status") or "")
        err = "" if status in ("completed", "awaiting_confirmation") else str(outcome.get("error") or "")
        result = {
            "reply": reply,
            "persona": main,
            "persona_id": persona_id,
            "tools": [outcome["tool"]] if outcome.get("tool") else [],
            "model": outcome.get("model") or model_used,
            "error": err,
            "task_id": outcome.get("task_id") or orch_task_id,
            "orchestration": outcome.get("orchestration"),
            "status": status,
            "action_state": outcome.get("action_state"),
            "verified": bool(outcome.get("verified")),
            "verification": outcome.get("verification"),
            "category": outcome.get("category") or decision.get("category"),
        }
        if outcome.get("status") == "cancelled":
            result["cancelled"] = True
        if preempt_info:
            result["preempted"] = True
            result["preemption"] = preempt_info
            result["preemption_action"] = preempt_action or "answer"
        return result

    roster = all_personas()
    if not roster:
        roster = [main]

    # Only the chosen manager character directs/delegates tasks. Everyone else
    # just talks directly with the user in their own persona and session.
    if not is_manager(main):
        result = await _character_reply(
            main, text, manager_chat=False, route=route_hint,
            profile=str(decision.get("model_profile") or ""), lang=lang,
        )
        return await _finalize_external(result, "conversation", "conversation")

    workers = [p for p in roster if str(p.get("id")) != persona_id]

    if not workers:
        result = await _character_reply(
            main, text, manager_chat=True, route=route_hint,
            profile=str(decision.get("model_profile") or ""), lang=lang,
        )
        return await _finalize_external(result, "conversation", "conversation")

    # If the user explicitly mentioned a teammate (not the manager), force
    # assignment to that character.
    mentioned = _mentioned_persona(text)
    if mentioned and str(mentioned.get("id")) == persona_id:
        mentioned = None

    # Always let the fast direct-HTTP LLM director decide contextually
    # (reply vs assign vs team_round vs camera) — zero hardcoded keywords.
    try:
        director_decision = await _director_decide(main, text, workers)
    except Exception:
        director_decision = {"action": "reply", "target": "", "task": text, "reply": ""}

    # The manager/director may decide on its own that answering needs live
    # sight. It replies [[LOOK]]; PIXI activates the shared camera on demand,
    # waits for a fresh frame and asks again with the refreshed context.
    if (str(director_decision.get("action") or "").lower() == "reply"
            and _VISION_LOOK_RE.search(str(director_decision.get("reply") or ""))):
        if bool(getattr(config, "VISION_ON_DEMAND", True)):
            live_res = await _activate_live_camera("main")
            if live_res.get("ok"):
                look_note = (
                    "Live camera check: the shared camera was just activated and fresh live visual "
                    "context is included above. Answer the user's message now; do not output [[LOOK]] again."
                )
            else:
                look_note = (
                    "Live camera check: the shared camera could not be activated ("
                    + str(live_res.get("error") or "unknown error")[:200]
                    + "). Tell the user briefly and honestly that you cannot see through the camera "
                    "right now; do not output [[LOOK]] again."
                )
            try:
                director_decision = await _director_decide(main, text, workers, extra_note=look_note)
            except Exception:
                pass
        if _VISION_LOOK_RE.search(str(director_decision.get("reply") or "")):
            director_decision["reply"] = "I couldn't get a live view from the shared camera right now."

    action = str(director_decision.get("action") or "reply").lower().strip()
    target_id = str(director_decision.get("target") or "").strip().lower()
    task = str(director_decision.get("task") or text).strip() or text
    reply = str(director_decision.get("reply") or "").strip()

    # Explicit single-character mention overrides: if the user named ONE specific
    # teammate (e.g. "ask Mira for this week's schedule" or "Mira is our character"),
    # never fan out to the whole team — assign directly to that teammate.
    if mentioned:
        req_targets = director_decision.get("targets")
        if action != "team_round" or not (isinstance(req_targets, list) and len(req_targets) >= 2):
            action = "assign"
            target_id = str(mentioned.get("id") or target_id)

    if action == "google_api":
        from . import google as gapi, personaplex

        svc = str(director_decision.get("google_service") or "both").strip().lower()
        if not gapi.connected():
            g_reply = "Google Calendar & Gmail aren't connected yet — connect your Google account in Settings and I'll read them directly."
            await _add("assistant", g_reply, persona_id)
            return await _finalize_external({
                "reply": g_reply, "persona": main, "persona_id": persona_id,
                "tools": ["google_api"], "model": model_used, "error": "",
            }, "google_api", "environment")

        sections: list[str] = []
        used_tools: list[str] = []
        if svc in ("calendar", "both"):
            used_tools.append("google_calendar")
            try:
                evs = await gapi.list_upcoming_events(max_items=8)
                if evs:
                    ev_lines = [f"- {e.get('summary') or '(no title)'} | {e.get('start') or ''}" + (f" @ {e.get('location')}" if e.get('location') else "") for e in evs]
                    sections.append("Upcoming Calendar Events:\n" + "\n".join(ev_lines))
                else:
                    sections.append("Upcoming Calendar Events: None scheduled.")
            except Exception as exc:
                sections.append(f"Calendar API error: {str(exc)[:140]}")
        if svc in ("gmail", "both"):
            used_tools.append("gmail")
            try:
                ems = await gapi.list_recent_emails(max_items=8)
                if ems:
                    em_lines = [f"- {m.get('subject') or '(no subject)'} | from {m.get('from') or 'unknown'} | {m.get('date') or ''}" for m in ems]
                    sections.append("Recent Gmail Messages:\n" + "\n".join(em_lines))
                else:
                    sections.append("Recent Gmail Messages: Inbox is empty.")
            except Exception as exc:
                sections.append(f"Gmail API error: {str(exc)[:140]}")

        live_data = "\n\n".join(sections)
        ans_prompt = (
            f"The user asked: \"{text}\"\n\n"
            f"Live data fetched directly from Google APIs right now:\n{live_data}\n\n"
            "Answer the user's question concisely and naturally using ONLY the live data above."
        )
        pp = await personaplex.converse(main, ans_prompt, lang=lang)
        g_reply = str(pp.get("reply") or "").strip() or live_data
        await _add("assistant", g_reply, persona_id)
        return await _finalize_external({
            "reply": g_reply,
            "persona": main,
            "persona_id": persona_id,
            "tools": used_tools or ["google_api"],
            "model": str(pp.get("model") or model_used),
            "error": "",
            "engine": "personaplex",
        }, used_tools[0] if used_tools else "google_api", "environment")

    if action == "camera":
        cam_tool = str(director_decision.get("camera_tool") or "").strip()
        if cam_tool in _FAST_CAMERA_TOOL_NAMES:
            try:
                cam_res = await asyncio.wait_for(
                    tools.execute(cam_tool, {}, persona_id=persona_id, auto_approve=True),
                    timeout=20,
                )
            except Exception as exc:
                cam_res = {"ok": False, "error": str(exc)[:300]}
            cam_reply = _fast_camera_result_message(cam_tool, {}, cam_res if isinstance(cam_res, dict) else {}) or "Done."
            await _add("assistant", cam_reply, persona_id)
            result = {
                "reply": cam_reply,
                "persona": main,
                "persona_id": persona_id,
                "tools": [cam_tool],
                "model": model_used,
                "error": "" if (isinstance(cam_res, dict) and cam_res.get("ok")) else str((cam_res or {}).get("error") or ""),
                "result": cam_res,
            }
            return await _finalize_external(result, cam_tool, "vision")

    if action == "team_round":
        from . import personaplex

        req_targets = director_decision.get("targets")
        ordered: list[dict[str, Any]] = [main]
        if isinstance(req_targets, list) and req_targets:
            seen_ids = {str(main.get("id"))}
            for tid in req_targets:
                p = _persona_by_name_or_id(str(tid))
                if p and str(p.get("id")) not in seen_ids:
                    ordered.append(p)
                    seen_ids.add(str(p.get("id")))
        if len(ordered) <= 1:
            ordered.extend(workers)

        team_turns: list[dict[str, Any]] = []
        transcript_so_far: list[str] = []
        for idx, member in enumerate(ordered):
            m_id = str(member.get("id") or "")
            m_name = str(member.get("name") or m_id)
            next_member = ordered[idx + 1] if idx + 1 < len(ordered) else None
            next_hint = (
                f" At the end of your short response, naturally hand off to {next_member.get('name')} ({next_member.get('role') or 'teammate'}) so they go next."
                if next_member else
                " You are the last teammate in this round, so wrap it up warmly."
            )
            prev_ctx = (
                "Previous teammates just said:\n" + "\n".join(transcript_so_far[-3:]) + "\n\n"
                if transcript_so_far else ""
            )
            turn_prompt = (
                f"{prev_ctx}The user asked: \"{text}\"\n"
                f"Respond briefly (1-2 natural spoken sentences) as {m_name} in your own personality and tone.{next_hint}"
            )
            pp = await personaplex.converse(member, turn_prompt, lang=lang)
            m_reply = str(pp.get("reply") or "").strip()
            if not m_reply:
                m_reply = f"Hey, I'm {m_name}, {member.get('role') or 'part of the team'}." + (
                    f" Over to you, {next_member.get('name')}!" if next_member else ""
                )
            transcript_so_far.append(f"{m_name}: {m_reply}")
            team_turns.append({
                "persona_id": m_id,
                "name": m_name,
                "role": str(member.get("role") or ""),
                "reply": m_reply,
                "persona": member,
                "voice_prompt": str(pp.get("voice_prompt") or ""),
                "model": str(pp.get("model") or "personaplex"),
            })
            if m_id == persona_id:
                await _add("assistant", m_reply, persona_id)
            else:
                await _add("team", f"Teammate {m_name} ({member.get('role') or 'teammate'}) said: {m_reply}", persona_id)

        combined_reply = "\n\n".join(f"**{t['name']}:** {t['reply']}" for t in team_turns)
        result = {
            "reply": combined_reply,
            "persona": main,
            "persona_id": persona_id,
            "tools": ["team_round"],
            "model": team_turns[0]["model"] if team_turns else model_used,
            "error": "",
            "engine": "personaplex",
            "team_turns": team_turns,
        }
        return await _finalize_external(result, "team_round", "conversation")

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
            origin_name=str(main.get("name") or "Pixi"), route=route_hint,
            notify=notify,
        )
        status = str(info.get("status") or "started")
        task_rec = info.get("task") or {}
        tname = str(target.get("name") or target.get("id"))
        if not reply:
            reply = f"{tname} is taking this task now." if status == "started" else f"{tname} is busy, so I queued this task for them."
        elif status == "queued" and "queue" not in reply.lower():
            reply = f"{reply} (queued for {tname}.)"
        await _add("assistant", reply, persona_id)
        delegated_snap: dict[str, Any] = {}
        if orch_task_id:
            try:
                delegated_snap = orchestrator.mark_delegated(
                    orch_task_id,
                    target_id=str(target.get("id") or ""),
                    delegated_task_id=str(task_rec.get("id") or ""),
                    reply=reply,
                    status=status,
                )
            except Exception:
                log.warning("orchestrator delegation update failed", exc_info=True)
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
            "orchestration_task_id": orch_task_id,
            "orchestration": delegated_snap,
            "status": "running" if orch_task_id else "",
            "action_state": "planned",
            "verified": False,
            "category": decision.get("category") if decision else "",
        }

    # normal conversation reply by the manager character
    if not reply:
        direct = await _character_reply(
            main, text, manager_chat=True, route=route_hint,
            profile=str(decision.get("model_profile") or ""),
        )
        return await _finalize_external(direct, "conversation", "conversation")
    await _add("assistant", reply, persona_id)
    result = {"reply": reply, "persona": main, "persona_id": persona_id,
              "tools": [], "model": model_used, "error": ""}
    return await _finalize_external(result, "conversation", "conversation")
