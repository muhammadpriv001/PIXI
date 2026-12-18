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

from . import agent_s, config, db, events, google, grok, memory, spotify, tools, whatsapp

log = logging.getLogger("pixi.agent")
OPENCODE_TIMEOUT = 300
# Timeout per model attempt when walking the chain (fail fast, move to next model).
MODEL_ATTEMPT_TIMEOUT = 25
# Short timeout used only for availability probes (concurrent ping).
PING_TIMEOUT = 12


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


_PING_CACHE: dict[str, tuple[float, list[str]]] = {}
_PING_CACHE_TTL = 900  # cache ping results for 15 minutes
_LAST_OK_MODEL: str = ""
_PING_LOCK: asyncio.Lock | None = None


def _ping_lock() -> asyncio.Lock:
    global _PING_LOCK
    if _PING_LOCK is None:
        _PING_LOCK = asyncio.Lock()
    return _PING_LOCK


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


async def _ping_model(model: str, timeout: int = PING_TIMEOUT) -> tuple[str, bool]:
    """Send a minimal test prompt to check if a model is responsive."""
    if not model:
        return model, False
    try:
        result = await _run_opencode_attempt(
            "Reply with exactly: PONG",
            model=model,
            timeout=timeout,
            auto=False,
        )
        return model, bool(result.get("ok"))
    except Exception:
        return model, False


async def _ping_all_models(chain: list[str], force: bool = False) -> list[str]:
    """Ping all models concurrently (bounded) and cache which ones are available.

    Groq models are intentionally NOT pinged: they are at the front of the chain
    (tried directly) and pinging them through opencode burns the free-tier TPM
    budget that real chat requests need.
    """
    models = [m for m in chain if m]
    if not models:
        return []
    ping_models = [m for m in models if not m.startswith("groq/")]
    if not ping_models:
        return []
    cache_key = ",".join(models)
    async with _ping_lock():
        now = time.time()
        if not force and cache_key in _PING_CACHE:
            cached_at, cached_order = _PING_CACHE[cache_key]
            if now - cached_at < _PING_CACHE_TTL:
                return cached_order
        sem = asyncio.Semaphore(4)

        async def _one(m: str) -> tuple[str, bool]:
            async with sem:
                try:
                    return await _ping_model(m)
                except Exception:
                    return m, False

        results = await asyncio.gather(*(_one(m) for m in ping_models))
        available = [m for m, ok in results if ok]
        if _LAST_OK_MODEL and _LAST_OK_MODEL not in available and _LAST_OK_MODEL in models:
            available.insert(0, _LAST_OK_MODEL)
        _PING_CACHE[cache_key] = (time.time(), available)
        log.info("model ping: %d/%d available: %s", len(available), len(ping_models), ", ".join(available) or "none")
        return available


def _note_model_ok(model: str) -> None:
    """Record a successful model in the availability cache (front of list)."""
    if not model:
        return
    chain = _model_chain() or []
    if not chain:
        return
    cache_key = ",".join(chain)
    _, cached = _PING_CACHE.get(cache_key, (0.0, []))
    new_order = [model] + [m for m in cached if m != model]
    _PING_CACHE[cache_key] = (time.time(), new_order)


async def _prewarm_models() -> None:
    """Ping fallback models once shortly after startup in the background so
    later requests are fast without competing with the very first chat request.

    Models are NOT pinged periodically after that: pinging them on a timer burns
    rate limits. Availability is refreshed on demand only when the chain gets
    down to its last two untried models (see ``_run_opencode_prompt``)."""
    try:
        await asyncio.sleep(10)
        chain = _model_chain() or [""]
        log.info("prewarming %d models at startup...", len(chain))
        await _ping_all_models(chain)
    except Exception as exc:
        log.warning("model prewarm failed: %s", exc)


def _model_chain() -> list[str]:
    chain: list[str] = []
    preferred = (getattr(config, "OPENCODE_MODEL", "") or "").strip()
    pool = [preferred, *(getattr(config, "OPENCODE_MODELS", []) or [])]
    for m in pool:
        m = (m or "").strip()
        if m and m not in chain:
            chain.append(m)
    return chain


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
                    lines.append(f"- {txt}")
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
   - Shows PIXI's teal border/cursor overlay and returns focus to the exact PIXI Chrome window.
   - NEVER used for WhatsApp messages or Spotify playback.
4. Google account (Gmail, Calendar, Contacts; Contacts merged into the WhatsApp directory):
   - Calendar/events, Gmail/email, Google Contacts lookup and contact management.
5. Local opencode task engine:
   - Coding, files, terminal/PowerShell, web/search, multi-step work, local reminders,
     and general actions not handled directly by the connections above.
6. Visual session (Vega):
   - Generates/edits 3D scenes, graphics and interactive visuals."""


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


async def _run_opencode_prompt(prompt: str, cwd: str | None = None, auto: bool = True, session_id: str = "", continue_last: bool = False, timeout: int | None = None, session_key: str = "", extra_files: list[str] | None = None, direct_fallback: bool = False, prefer_direct: bool = False) -> dict[str, Any]:
    """Run the opencode CLI, transparently falling back through the free model chain.

    Sessions are always created by opencode itself (fabricated ids are rejected by the
    free tier), then remembered in the DB so each character keeps its own context.

    Model selection:
      1. Try last-known-good model first (fast path, no ping).
      2. Then try cached available models from startup prewarm / 15-min refresh.
      3. If nothing cached yet, probe chain models one at a time.
      Walks through models until one works — only gives up when all fail.
    """
    global _LAST_OK_MODEL
    if session_id and not _is_real_session(session_id):
        session_id = ""
    chain = _model_chain() or [""]
    fast_model = _LAST_OK_MODEL if _LAST_OK_MODEL in chain else ""
    cache_key = ",".join(chain)
    now = time.time()
    cached_available: list[str] = []
    if cache_key in _PING_CACHE:
        cached_at, cached_order = _PING_CACHE[cache_key]
        if now - cached_at < _PING_CACHE_TTL:
            cached_available = cached_order
    last: dict[str, Any] = {"ok": False, "error": "opencode produced no usable response."}

    async def _attempt(model: str, sid: str) -> tuple[dict[str, Any], str]:
        result = await _run_opencode_attempt(prompt, model=model, cwd=cwd, auto=auto,
                                             session_id=sid, continue_last=continue_last, timeout=timeout,
                                             extra_files=extra_files)
        if (not result.get("ok") and session_key
                and _is_session_limit(str(result.get("error") or result.get("stderr") or ""))):
            _drop_session(session_key)
            sid = ""
            log.warning("opencode session quota exhausted, starting a fresh session")
            result = await _run_opencode_attempt(prompt, model=model, cwd=cwd, auto=auto,
                                                 session_id="", continue_last=continue_last, timeout=timeout,
                                                 extra_files=extra_files)
        if result.get("session_id") and session_key:
            _store_session(session_key, str(result["session_id"]))
            sid = str(result["session_id"])
        return result, sid

    tried: set[str] = set()

    def _ordered(models: list[str], include_fast: bool = True) -> list[str]:
        pool: list[str] = []
        if include_fast and fast_model:
            pool.append(fast_model)
        pool.extend(m for m in models if m)
        pool.extend(m for m in cached_available if m)
        seen: set[str] = set()
        out: list[str] = []
        for m in pool:
            if m and m not in seen:
                seen.add(m)
                out.append(m)
        return out

    async def _direct_groq() -> dict[str, Any] | None:
        """Last-resort direct Groq API call (no opencode session/tools) for
        plain text/JSON responses — keeps chat working even if opencode is
        down or its CLI request overhead exceeds the free-tier TPM limit."""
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

    refresh_triggered = False

    async def _try_order(order: list[str], limit: int) -> dict[str, Any] | None:
        nonlocal session_id, last, refresh_triggered
        count = 0
        for model in order:
            if model in tried:
                continue
            if limit and count >= limit:
                break
            # Re-ping once when only the last two chain models remain untried.
            # This is the only mid-request refresh (no periodic model pinging).
            if not refresh_triggered:
                remaining = [m for m in chain if m and m not in tried]
                if len(remaining) <= 2:
                    refresh_triggered = True
                    try:
                        fresh = await _ping_all_models(chain, force=True)
                        for m in fresh:
                            if m not in tried and m not in order:
                                order.append(m)
                        log.info("refreshed model availability at last-2-models: %s", ", ".join(fresh) or "none")
                    except Exception as exc:
                        log.debug("last-2-models refresh failed: %s", exc)
            tried.add(model)
            count += 1
            result, session_id = await _attempt(model, session_id)
            if result.get("ok"):
                _LAST_OK_MODEL = model
                _note_model_ok(model)
                return result
            last = result
            detail = str(result.get("error") or result.get("stderr") or "")
            if detail and "opencode is not installed" in detail.lower():
                break
            if model:
                _mark_model_limited(model)
                log.warning("opencode model %s unavailable, switching to next model", model)
        return None

    # Fast path: direct Groq HTTP API (plain text/JSON only, no tools). ~1-2s vs
    # ~10-15s through the opencode CLI, and avoids opencode's token overhead.
    if prefer_direct:
        direct = await _direct_groq()
        if direct:
            return direct

    # First pass: last-known-good / cached available, then the first few chain entries.
    # Groq models are at the front of the chain, so the common case is one fast attempt.
    first_pass = _ordered(chain[:5])
    result = await _try_order(first_pass, limit=5)
    if result:
        return result

    # Second pass: try other cached-available models (populated by the background
    # prewarm / 15-minute refresh). If the cache is empty we trigger a background
    # refresh and fail fast instead of blocking the request on a full probe.
    remaining_cached = [m for m in cached_available if m not in tried]
    if remaining_cached:
        result = await _try_order(remaining_cached, limit=3)
        if result:
            return result

    if direct_fallback:
        direct = await _direct_groq()
        if direct:
            return direct

    # Nothing worked. Make sure the availability cache gets refreshed for next time
    # (non-blocking), then return the best error we have.
    if not cached_available:
        try:
            asyncio.create_task(_ping_all_models(chain, force=True))
        except Exception:
            pass
    log.warning("no working opencode model found (%d in chain)", len(chain))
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
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=cwd or str(config.ROOT.parent),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(input=prompt.encode("utf-8", errors="replace")),
                timeout=timeout or MODEL_ATTEMPT_TIMEOUT
            )
        except asyncio.TimeoutError:
            await _kill_process_tree(proc)
            try:
                await asyncio.wait_for(proc.communicate(), timeout=2)
            except Exception:
                pass
            result = {"ok": False, "error": "opencode timed out.", "model": model, "seconds": round(time.time() - started, 2)}
            return result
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
        result = {"ok": False, "error": str(exc), "model": model, "seconds": round(time.time() - started, 2)}
    detail = " ".join(
        str(x or "") for x in (
            result.get("error"), result.get("stderr"), result.get("output")
        )
    )
    if (not result.get("ok") and _dir_retry and session_id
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
_DECIDER_RULES = f"""You are PIXI's routing decider — the brain that decides what a user's message is asking for before any task is assigned or executed. Classify the message using the hard-coded connections and rules below.
Reply with EXACTLY ONE WORD from: WHATSAPP, SPOTIFY, PC_CONTROL, TASK, CHAT, VISUAL.

{_PIXI_CONNECTIONS}

Decision rules (apply even when the user does not name the service):
- WHATSAPP = any request to communicate with a person or group on WhatsApp: send/text/message/tell/say/ask a contact or group something, schedule a WhatsApp message, list WhatsApp contacts/groups or scheduled messages, or pick from a contact list. Treat "tell Ali I'll be late", "message Mom I reached home", "ask Sara if she is coming", "say to the family group dinner is at 8", "whatsapp Ali that I reached home" as WHATSAPP even though the word "WhatsApp" is absent. Do NOT confuse with "tell me a joke", "say that again", "text summarization", or "message me the result" (those are CHAT or TASK).
- SPOTIFY = playback/music control (play, pause, resume, next, previous, loop/repeat, shuffle, play a playlist/song/artist/album, stop the music), including implicit commands like "put on the Zd playlist", "repeat this song", "skip this track".
- PC_CONTROL = wants something done on the Windows desktop through GUI/screen control: open/launch/switch/close apps, click, type, scroll, drag, keyboard shortcuts, change system settings (volume/brightness/wifi/bluetooth), look at the screen, operate another app's window.
- TASK = an action/result not covered directly above: coding, files/folders, terminal commands, web searches/research, writing/editing content, local reminders/notes, multi-step work via opencode.
- CHAT = normal conversation, greeting, opinion, explanation, general question, or discussion with no requested action.
- VISUAL = the user wants to generate/create/edit/draw/visualize a 3D scene, visual, or graphic.

If a message mixes several things, choose the main requested outcome. Never explain; reply with only the single category word."""


_DECIDER_VERSION_KEY = "opencode_decider_rules_version"
# Bump when _DECIDER_RULES / _PIXI_CONNECTIONS change so the stored opencode
# decider session is discarded and re-primed with the new hard-coded brain.
_DECIDER_RULES_VERSION = "2026-12-v2-six-routes"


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
    """Prime the decider session with the hard-coded rules (boot-time, fire-and-forget)."""
    global _DECIDER_PRIMED
    if _decider_version_changed():
        # Hard-coded rules/connections changed: refresh the saved rules file and
        # drop the old session so it adopts the new six-route brain cleanly.
        _reset_decider_session()
        _sync_decider_session_files()
    sid = _decider_session_id()
    if _DECIDER_PRIMED:
        return sid
    _DECIDER_PRIMED = True
    # The decider is driven by hard-coded rules only; the saved rules.md is
    # kept in sync for visibility but never allowed to override them.
    rules_text = _DECIDER_RULES
    # Don't block startup on model responses — the decider session will be
    # primed properly on first actual use.
    asyncio.create_task(_run_opencode_prompt(
        rules_text + "\n\nIf you understand, reply with only: READY",
        cwd=str(config.ROOT.parent),
        session_id=sid,
        session_key=_DECIDER_SESSION_KEY,
        continue_last=False,
        timeout=60,
    ))
    return _decider_session_id()


def _maybe_context(text: str) -> str:
    # Only fetch calendar/gmail when relevant to keep chat fast.
    low = (text or "").lower()
    needs = any(k in low for k in ["calendar", "schedule", "meeting", "event", "gmail", "email", "mail", "inbox"])
    if not needs:
        return f"Current time: {time.strftime('%Y-%m-%d %H:%M:%S %Z').strip()}"
    return _local_context()


async def decide_route(text: str) -> str:
    """Classify a message as whatsapp, spotify, pc_control, task, chat, or visual via the hard-coded decider brain."""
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

    # Fallback: if decider failed, ask once inline (no session) with rules included.
    inline = await _run_opencode_prompt(
        rules_text + f"\n\nMessage: {msg}\n\nAnswer:",
        cwd=str(config.ROOT.parent),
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
    visual_bundle = load_session_bundle("visual")
    visual_rules_text = ((visual_bundle + "\n\n") if visual_bundle else "") + _VISUAL_RULES + "\n\n"
    plan_prompt = (
        visual_rules_text +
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
    global _LAST_OK_MODEL
    gallery = gallery or []
    if reset:
        reset_visual_session()
    plan = await _visual_plan(prompt, gallery, selected_id)
    target = next((it for it in gallery if str(it.get("id")) == plan.get("target_id")), None)
    prev_html = (str(target.get("html") or "") if target else "") or ("" if reset else _get_visual_html())
    base_prompt = str((target or {}).get("prompt") or "")
    is_edit = plan.get("action") == "edit" and bool(prev_html)
    chain = _model_chain() or [""]
    # Fast path: last-known-good model first, then cached available models.
    fast_model = _LAST_OK_MODEL if _LAST_OK_MODEL in chain else ""
    cache_key = ",".join(chain)
    now = time.time()
    cached_available: list[str] = []
    if cache_key in _PING_CACHE:
        cached_at, cached_order = _PING_CACHE[cache_key]
        if now - cached_at < _PING_CACHE_TTL:
            cached_available = cached_order
    ordered_chain: list[str] = []
    if fast_model:
        ordered_chain.append(fast_model)
    ordered_chain.extend(m for m in cached_available if m not in ordered_chain)
    ordered_chain.extend(m for m in chain if m and m not in ordered_chain)
    last: dict[str, Any] = {"ok": False, "html": "", "session_id": "visual", "error": "No HTML returned"}
    first = True
    tried: set[str] = set()

    async def _try_visual(models: list[str], limit: int) -> dict[str, Any] | None:
        nonlocal first, last
        count = 0
        for model in models:
            if model in tried:
                continue
            if limit and count >= limit:
                break
            tried.add(model)
            count += 1
            result = await _visual_attempt(prompt, model=model, base_html=prev_html,
                                           is_edit=is_edit, base_prompt=base_prompt, reset=reset and first)
            first = False
            if result.get("ok"):
                _LAST_OK_MODEL = model
                _note_model_ok(model)
                result.update({"mode": plan.get("action", "new"), "target_id": plan.get("target_id", "")})
                return result
            last = result
            detail = str(result.get("error") or "")
            if detail and "opencode is not installed" in detail.lower():
                return result
            if model:
                _mark_model_limited(model)
                log.warning("visual model %s unavailable, switching to next model", model)
        return None

    res = await _try_visual(ordered_chain, limit=4)
    if res:
        return res
    # Refresh availability in the background for next time without blocking.
    try:
        asyncio.create_task(_ping_all_models(chain, force=True))
    except Exception:
        pass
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
    if model:
        cmd += ["--model", model]
    # Pass the prompt via stdin so no temp prompt files are ever written to disk.
    started = time.time()
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(vis_cwd),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def _read_output() -> dict[str, Any]:
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(input=full_prompt.encode("utf-8", errors="replace")), timeout=300)
        except asyncio.TimeoutError:
            await _kill_process_tree(proc)
            try:
                await asyncio.wait_for(proc.communicate(), timeout=2)
            except Exception:
                pass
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
                    await _kill_process_tree(proc)
                    try: await asyncio.wait_for(proc.communicate(), timeout=5)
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
            await _kill_process_tree(proc)
            try: await asyncio.wait_for(proc.communicate(), timeout=5)
            except Exception: pass
            break

    # Process finished or timed out - collect output once.
    stdout = stderr = b""
    try:
        if proc.returncode is None:
            await _kill_process_tree(proc)
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=10)
    except Exception:
        await _kill_process_tree(proc)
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

    # Clean up any stray .txt files opencode may have dropped in the root.
    tools.cleanup_stray_txt_files()

    if html and "<html" in html.lower():
        html = _extract_html(html)
        _set_visual_html(html)
        return {"ok": True, "html": html, "session_id": "visual", "error": ""}

    return {"ok": False, "html": "", "session_id": "visual", "error": (err or "No HTML returned")[:800]}


_PC_CONTROL_PATTERNS = [
    r"\b(?:freefall|agent s3|agent-s)\b",
    r"\b(control|operate|take over|drive)\b.{0,30}\b(pc|computer|desktop|screen|mouse|keyboard|cursor)\b",
    r"\b(click|double[- ]?click|right[- ]?click|scroll|drag|hover)\b",
    r"\bmove (the )?(mouse|cursor|pointer)\b",
    r"\b(type|enter|write)\b.{0,40}\b(into|in|on)\b.{0,30}\b(notepad|app|window|field|box|browser|screen|pc|computer|whatsapp)\b",
    r"\b(press|hit)\b.{0,30}\b(win|windows|super|ctrl|alt|shift|enter|return|tab|esc|escape|key|shortcut|hotkey)\b",
    r"\b(open|launch|start)\b.{0,40}\b(app|application|program|notepad|calculator|paint|browser|chrome|edge|firefox|explorer|folder|settings|whatsapp|telegram|vscode|vs code|spotify)\b",
    r"\b(whatsapp|browser|website|web page|webpage|address bar|new tab)\b",
    r"\b(on|from|using|through) (my|the) (pc|computer|screen|desktop)\b",
    r"^(please )?(open|launch|start)\b",
    r"\b(what'?s|what is) on (my|the) screen\b|\blook at (my|the) screen\b|\bsee (my|the) screen\b",
]


def _looks_like_pc_control(text: str) -> bool:
    """True when a task asks for whole-PC GUI control (Agent S3's job)."""
    low = (text or "").strip().lower()
    if not low:
        return False
    # Spotify playback/playlist/loop commands are handled directly through
    # Spotify's Web API and must never invoke screen control.
    try:
        if spotify.looks_like_command(text):
            return False
    except Exception:
        pass
    # Any WhatsApp mention is handled through the direct bridge (send/schedule/
    # contacts/PIXI group), never through Agent S3 desktop control or a browser
    # WhatsApp Web tab.  This also catches incomplete phrasings that the intent
    # parser could not fully structure.
    if re.search(r"\b(whatsapp|wa)\b", low):
        return False
    # Coding / file / terminal jobs stay with opencode.
    if re.search(r"\b(code|coding|script|repository|repo|refactor|bug|compile|unit test|git|powershell|terminal|file content|read file|write file)\b", low):
        # An explicit Agent S3 request still uses PC control.
        if not re.search(r"\b(freefall|agent s3|agent-s)\b", low):
            return False
    return any(re.search(p, low) for p in _PC_CONTROL_PATTERNS)


async def _run_pc_control(rec: dict[str, Any], task: str, name: str) -> dict[str, Any]:
    """Run a task through Agent S3 desktop control, streaming steps into rec."""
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
    ok = bool(res.get("ok"))
    result = str(res.get("result") or "").strip()
    error = str(res.get("error") or "").strip()
    steps = [str(s) for s in (res.get("steps") or []) if str(s).strip()]
    if ok:
        reply = result or "Done - I completed the task on the PC through Agent S3."
        if steps:
            shown = steps[-14:]
            reply += "\n\nActions:\n" + "\n".join(f"- {s}" for s in shown)
    else:
        detail = error or result or "unknown error"
        reply = f"I couldn't finish the task on the PC with Agent S3: {detail[:500]}"
    return {
        "ok": ok,
        "reply": reply,
        "model": provider,
        "error": "" if ok else (error or result or "Agent S3 failed.")[:500],
        "result": result,
        "steps": steps,
    }


async def _task_heartbeat(rec: dict[str, Any]) -> None:
    """While a worker is busy, keep its live progress and the UI fresh."""
    if rec.get("engine") in ("agent_s3", "freefall", "spotify"):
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


async def _run_character_task(rec: dict[str, Any]) -> None:
    pid = str(rec.get("target_id") or "pixi")
    name = str(rec.get("target_name") or pid)
    task = str(rec.get("task") or "")
    requested_by = str(rec.get("origin_name") or rec.get("requested_by") or "the manager")
    target = persona(pid)
    if not target:
        target = {"id": pid, "name": name}
    route_hint = str(rec.get("route") or "").strip().lower()
    # WhatsApp requests are handled directly through the bridge (never GUI or
    # the opencode agent).  Perform this before any desktop-control routing.
    try:
        wa_probe = await whatsapp.maybe_handle(task, force=(route_hint == "whatsapp"))
    except Exception:
        log.warning("whatsapp intent handling failed", exc_info=True)
        wa_probe = (
            {"ok": False, "reply": "I hit an error handling the WhatsApp request. Please try again."}
            if (whatsapp._prefilter(task) or route_hint == "whatsapp") else None
        )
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
    if (route_hint == "pc_control" or _looks_like_pc_control(task)) and agent_s.available():
        # Whole-PC GUI tasks go through the Agent S3 desktop-control runtime.
        await _run_character_task_pc_control(rec, task, name, requested_by)
        return
    sid = _opencode_session_id(pid)
    ctx = _maybe_context(task)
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
        f"[Context: {ctx}]"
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
        for attempt in range(1, max_attempts + 1):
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

            if result.get("ok") and (result.get("output") or "").strip():
                reply = (result.get("output") or "").strip()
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


async def _run_character_task_pc_control(rec: dict[str, Any], task: str, name: str,
                                         requested_by: str) -> None:
    """Character task driven by Agent S3 whole-PC control instead of opencode."""
    pid = str(rec.get("target_id") or "pixi")
    rec["status"] = "running"
    rec["started_at"] = _task_now()
    rec["engine"] = "agent_s3"
    ok = False
    try:
        await _emit_task(rec, "started")
        res = await _run_pc_control(rec, task, name)
        ok = bool(res.get("ok"))
        rec["reply"] = res.get("reply") or ""
        rec["model"] = res.get("model") or rec.get("model") or ""
        rec["error"] = res.get("error") or ""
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
            if agent_s.is_active():
                await agent_s.stop()
        except Exception:
            pass
        # Delete any screenshots captured during this task so they don't clutter disk.
        tools.cleanup_screenshots()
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
                                             "status": rec.get("status"), "ok": ok, "engine": "agent_s3"})
        await _emit_task(rec, "done")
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
        q = _CHAR_QUEUES.get(pid)
        if q and not q.empty():
            nxt = q.get_nowait()
            _CHAR_BUSY[pid] = True
            asyncio.create_task(_run_character_task(nxt))
        else:
            _CHAR_BUSY[pid] = False


async def _enqueue_character_task(target: dict[str, Any], task: str, requested_by: str,
                                  origin_persona_id: str, origin_name: str = "",
                                  route: str = "") -> dict[str, Any]:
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
    dir_key = f"opencode_director_session_{main.get('id') or 'pixi'}"
    dir_bundle = load_session_bundle(f"director:{main.get('id') or 'pixi'}")
    prompt = (
        (f"Session rules/context (from saved session files):\n{dir_bundle}\n\n" if dir_bundle else "")
        + f"You are {main.get('name','Pixi')}, the manager character in PIXI. "
        "You direct/assign action tasks to the most suitable free character on your team. "
        "You do NOT do delegated action tasks yourself. "
        "If the user is just chatting/asking a normal question, reply yourself briefly. "
        "If the user requests an action/task, assign it to the best character based on skillset and availability. "
        "If a specific character is explicitly requested by name, assign to that character. "
        "WhatsApp (including implicit messages like 'tell Ali I'll be late'), Spotify playback, "
        "and Agent S3 PC control are handled by PIXI's own connections; never route WhatsApp to a browser or screen control. "
        "Return ONLY JSON with keys: action ('reply' or 'assign'), target (character id or empty), task (short task text), reply (short user-facing message). "
        "For assign, reply must clearly say which character is doing the task. Keep reply concise.\n\n"
        f"{_PIXI_CONNECTIONS}\n\n"
        f"Team (available workers, not you):\n{roster_txt}\n\n"
        f"User message: {text}\n"
        "JSON:"
    )
    # director uses its own stable session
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


async def _character_reply(main: dict[str, Any], text: str, *, manager_chat: bool = False,
                           route: str = "") -> dict[str, Any]:
    """A single character (manager small-talk or a directly-addressed teammate) replies."""
    pid = str(main.get("id") or "pixi")
    name = str(main.get("name") or pid)
    model_used = (getattr(config, "OPENCODE_MODEL", "") or "opencode").strip() or "opencode"
    ctx = _maybe_context(text)
    try:
        hist = memory.history(pid, limit=6)
        hist_lines = []
        for t in hist:
            role = "User" if str(t.get("role")) == "user" else name
            body = " ".join(str(t.get("text") or "").split())
            if body:
                hist_lines.append(f"{role}: {body[:300]}")
        history_txt = ("Recent conversation:\n" + "\n".join(hist_lines[-6:]) + "\n\n") if hist_lines else ""
    except Exception:
        history_txt = ""
    if manager_chat:
        prompt = (
            f"You are {name}, the manager character in PIXI on the user's Windows PC.\n"
            f"Role: {main.get('role','')}\n"
            f"Persona: {main.get('system_prompt','')}\n"
            f"Skillset: {main.get('skillset','')}\n\n"
            "Reply to the user naturally and concisely in your own voice and persona. "
            "Do NOT read or modify PIXI's code or this project's source files unless the user explicitly asks to change PIXI/code.\n\n"
            f"{history_txt}User message: {text}\n[Context: {ctx}]"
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
            f"{history_txt}User message: {text}\n[Context: {ctx}]"
        )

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
    use_pc_control = (
        str(route or "").strip().lower() == "pc_control" or _looks_like_pc_control(text)
    ) and agent_s.available()
    heartbeat = None if use_pc_control else asyncio.create_task(_task_heartbeat(rec))
    error = ""
    try:
        if use_pc_control:
            res = await _run_pc_control(rec, text, name)
            reply = res.get("reply") or ""
            model_used = res.get("model") or model_used
            error = res.get("error") or ""
        else:
            result = await _run_opencode_prompt(
                prompt,
                cwd=str(config.ROOT.parent),
                session_id=_opencode_session_id(pid),
                session_key=f"opencode_session_{pid}",
                continue_last=False,
                direct_fallback=True,
                prefer_direct=True,
            )
            if result.get("ok") and (result.get("output") or "").strip():
                reply = (result.get("output") or "").strip()
                model_used = str(result.get("model") or model_used)
            else:
                detail = str(result.get("stderr") or result.get("error") or "unknown error")
                reply = f"I hit an OpenCode error: {detail[:500]}"
                error = detail[:500]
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
        if use_pc_control and agent_s.is_active():
            try:
                await agent_s.stop()
            except Exception:
                pass
        # Delete any screenshots captured during this reply so they don't clutter disk.
        tools.cleanup_screenshots()

    await _add("assistant", reply, pid)
    rec["reply"] = reply
    rec["model"] = model_used
    rec["error"] = error
    rec["status"] = "done" if not error else "failed"
    rec["finished_at"] = _task_now()
    rec["updated_at"] = _task_now()
    _task_step(rec, "Reply ready." if not error else "Reply failed.", rec["status"])
    await _emit_task(rec, "done")
    return {"reply": reply, "persona": main, "persona_id": pid, "tools": [], "model": model_used, "error": error}


async def respond(text: str, persona_id: str | None = None,
                  lang: str = "auto", allow_tools: bool = True,
                  mood_info: dict[str, Any] | None = None,
                  context_key: str = "",
                  route: str = "") -> dict[str, Any]:
    main = persona(persona_id)
    persona_id = str(main["id"])
    route_hint = str(route or "").strip().lower().replace("-", "_")
    await _add("user", text, persona_id)

    # WhatsApp requests (send / schedule / contacts / numbered disambiguation
    # pick) are handled directly through the bridge — never via screen control.
    # The routing decider may mark an implicit message ("tell Ali I'll be
    # late") as WHATSAPP even when the word "WhatsApp" is not present.
    force_wa = route_hint in ("whatsapp", "wa", "message", "whatsapp_bridge")
    try:
        wa_result = await whatsapp.maybe_handle(text, context_key=context_key, force=force_wa)
    except Exception:
        log.warning("whatsapp intent handling failed", exc_info=True)
        wa_result = (
            {"ok": False, "reply": "I hit an error handling the WhatsApp request. Please try again."}
            if (whatsapp._prefilter(text) or force_wa) else None
        )
    # Safety net: any WhatsApp request must never fall through to PC control /
    # browser WhatsApp Web.  If it could not be parsed, answer via the bridge
    # flow with guidance instead.
    if wa_result is None and (whatsapp._prefilter(text) or force_wa):
        wa_result = {
            "ok": False,
            "reply": "WhatsApp messages go through the connected WhatsApp bridge. "
                     "Tell me who to message and what to say (for example: "
                     "\"send a WhatsApp message to Ali saying I will be late\").",
        }
    if wa_result is not None:
        wa_reply = str(wa_result.get("reply") or "").strip() or "Okay."
        await _add("assistant", wa_reply, persona_id)
        model_used = (getattr(config, "OPENCODE_MODEL", "") or "opencode").strip() or "opencode"
        return {
            "reply": wa_reply,
            "persona": main,
            "persona_id": persona_id,
            "tools": ["whatsapp"],
            "model": model_used,
            "error": "" if wa_result.get("ok", True) else str(wa_result.get("error") or ""),
            "whatsapp": wa_result,
        }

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
        model_used = (getattr(config, "OPENCODE_MODEL", "") or "opencode").strip() or "opencode"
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
        return {
            "reply": sp_reply,
            "persona": main,
            "persona_id": persona_id,
            "tools": ["spotify"],
            "model": model_used,
            "error": "" if sp_ok else rec["error"],
            "spotify": sp_result,
            "task_id": rec["id"],
        }

    roster = all_personas()
    if not roster:
        roster = [main]

    # Only the chosen manager character directs/delegates tasks. Everyone else
    # just talks directly with the user in their own persona and session.
    if not is_manager(main):
        return await _character_reply(main, text, manager_chat=False, route=route_hint)

    workers = [p for p in roster if str(p.get("id")) != persona_id]
    model_used = (getattr(config, "OPENCODE_MODEL", "") or "opencode").strip() or "opencode"

    if not workers:
        return await _character_reply(main, text, manager_chat=True, route=route_hint)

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
            origin_name=str(main.get("name") or "Pixi"), route=route_hint,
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
        direct = await _character_reply(main, text, manager_chat=True, route=route_hint)
        return direct
    await _add("assistant", reply, persona_id)
    return {"reply": reply, "persona": main, "persona_id": persona_id, "tools": [], "model": model_used, "error": ""}
