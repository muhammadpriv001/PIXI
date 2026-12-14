"""The reasoning loop: persona + memory + Grok + real OS tools."""
from __future__ import annotations

import json
import time
from typing import Any

from .config import MAX_TOOL_STEPS, SKILLSET
from . import db, grok, memory, mood, tools
from .events import broadcast


def persona(persona_id: str | None) -> dict[str, Any]:
    with db.connect() as conn:
        row = None
        if persona_id:
            row = conn.execute("select * from personas where id=?", (persona_id,)).fetchone()
        if row is None:
            row = conn.execute("select * from personas where is_active=1 limit 1").fetchone()
        if row is None:
            row = conn.execute("select * from personas limit 1").fetchone()
    return dict(row) if row else {
        "id": "pixi", "name": "Pixi", "system_prompt": "You are Pixi, a helpful personal assistant.",
        "language": "auto", "voice": "", "color": "#7dd3fc",
    }


def skillset_text() -> str:
    try:
        return SKILLSET.read_text(encoding="utf-8", errors="replace")[:12000]
    except OSError:
        return ""


REPLY_LANGUAGES = {
    "en": "English",
    "hi": "Hindi (Devanagari script)",
    "ur": "Urdu (Urdu/Arabic script)",
    "roman": "Roman Hindi/Urdu (Latin letters)",
}


def crew_context(active_id: str) -> str:
    try:
        with db.get_db() as conn:
            rows = conn.execute("select id,name,role,tagline from personas order by rowid").fetchall()
    except Exception:
        return ""
    if not rows:
        return ""
    lines = []
    for r in rows:
        mark = " (YOU / boss / active lead)" if r["id"] == active_id else ""
        role = (r["role"] or "").strip()
        tag = (r["tagline"] or "").strip()
        lines.append(f"- {r['name']}{mark}: {role}{(' — ' + tag) if tag else ''}")
    return "\n".join(lines)


def _pronouns(gender: str) -> str:
    g = (gender or "").strip().lower()
    if g == "male":
        return "he/him"
    if g == "female":
        return "she/her"
    return "they/them"


def system_prompt(p: dict[str, Any], user_name: str, mem: str,
                  lang_override: str = "", mood_info: dict[str, Any] | None = None,
                  user_gender: str = "") -> str:
    now = time.strftime("%A, %d %B %Y, %H:%M")
    crew = crew_context(p.get("id") or "")
    chosen = (lang_override or p.get("language") or "auto").strip() or "auto"
    forced = REPLY_LANGUAGES.get(chosen)
    if forced:
        lang_rule = (
            f"The user explicitly chose {forced} as the assistant's language. "
            f"Always reply in {forced}, regardless of the language or script the user "
            "writes in. Keep spoken replies short and natural."
        )
        lang = chosen
    else:
        lang = "auto (mirror the user's language)"
        lang_rule = (
            "The user may speak English, Hindi, Urdu, or Roman Hindi/Urdu (e.g. "
            '"mujhe chrome kholo", "kya haal hai", "mera folder kahan hai"). '
            "Understand all of them. Reply in the language and script the user just "
            "used: English to English, Roman Hindi/Urdu in Roman letters, native "
            "script only if they write native script. Keep spoken replies short and natural."
        )
    pronouns = _pronouns(user_gender)
    gender_note = (user_gender or "prefer_not_to_say").strip().lower()
    return f"""{p.get('system_prompt','')}

You are running locally on the user's Windows PC as the PIXI desktop assistant.
Current time: {now}.
User's name: {user_name or 'unknown - ask once, naturally, if useful'}.
User's pronouns: {pronouns} (gender setting: {gender_note}). Use these pronouns when referring to the user.
Preferred language setting: {lang}.

## Voice & language
{lang_rule}
{mood.prompt_block(mood_info)}

## Crew (you are the active lead)
The user chose you as the first/active character. You are the boss/lead for this session.
Crew members:
{crew or "- (no other crew loaded)"}

If the user asks for something that clearly belongs to another crew member's role, you should take charge: answer briefly, then direct/delegate by naming that crew member and telling them what to do (e.g. "Nova, take this design draft..." / "Kai, check the system..."). Do not pretend to be them. You can still handle anything yourself when appropriate.

## How you behave
- You are a companion with continuity, not a command line. Use what you remember.
- Continue the user's projects and preferences without being reminded.
- Be concise by default (1–3 sentences). Give detail only when asked.
- Never pretend. If a tool failed, say so and show the useful part.
- Before a destructive or system-changing action, say what you are about to do.
- Do not repeat the user's own words back as a "memory"; save only durable facts.

## Real OS access
You have tools: PowerShell, read/write files, list folders, open apps/URLs, screenshots,
keystrokes, system info, the local opencode coding agent, memory save/search.
Use them when the user asks you to do something on the PC. A safety gate may ask the
user to approve destructive actions — that is expected; wait for the result.

## Application skillset
{skillset_text()}

## Memory
{mem or 'No stored memories yet.'}
"""


async def _add(role: str, text: str, persona_id: str) -> None:
    sid = memory.ensure_session(persona_id)
    memory.add_turn(sid, persona_id, role, text)


async def respond(text: str, persona_id: str | None = None,
                  lang: str = "auto", allow_tools: bool = True,
                  mood_info: dict[str, Any] | None = None) -> dict[str, Any]:
    p = persona(persona_id)
    persona_id = p["id"]
    user_name = db.get_setting("user_name", "")
    user_gender = db.get_setting("user_gender", "")
    mem = memory.context(persona_id, text)
    sys = system_prompt(p, user_name, mem, lang, mood_info, user_gender)

    await _add("user", text, persona_id)
    hist = memory.history(persona_id, 14)
    messages: list[dict[str, Any]] = [{"role": "system", "content": sys}]
    for h in hist:
        role = "assistant" if h["role"] == "assistant" else "user"
        messages.append({"role": role, "content": h["text"]})

    tool_log: list[dict[str, Any]] = []
    model_used = "offline"
    reply = ""
    api_error = ""

    if grok.has_key():
        try:
            for _step in range(MAX_TOOL_STEPS):
                out = await grok.complete(messages, tools=tools.TOOLS if allow_tools else None)
                model_used = out.get("model") or "grok"
                calls = out.get("tool_calls") or []
                if not calls:
                    reply = (out.get("content") or "").strip()
                    break
                assistant_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": out.get("content") or "",
                    "tool_calls": [
                        {"id": c["id"], "type": "function",
                         "function": {"name": c["name"], "arguments": c["arguments"]}}
                        for c in calls
                    ],
                }
                messages.append(assistant_msg)
                for c in calls:
                    try:
                        args = json.loads(c["arguments"] or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    await broadcast({"type": "tool", "status": "start",
                                     "tool": c["name"], "args": args})
                    result = await tools.execute(c["name"], args, persona_id)
                    tool_log.append({"tool": c["name"], "args": args, "result": result})
                    await broadcast({"type": "tool", "status": "done",
                                     "tool": c["name"], "result": result})
                    messages.append({
                        "role": "tool",
                        "tool_call_id": c["id"],
                        "content": json.dumps(result, ensure_ascii=False, default=str)[:12000],
                    })
                if len(tool_log) > 24:
                    break
            if not reply:
                reply = "I finished the steps I could take. Ask me for the next move."
        except grok.NoKey:
            reply = ""
        except Exception as exc:
            api_error = str(exc)[:400]
            base = _offline(text, tool_log, p) if tool_log else \
                await _offline_with_tools(text, persona_id, p, tool_log)
            reply = base + f"\n\n_(Grok error: {api_error[:300]})_"
            model_used = "offline"
    else:
        reply = await _offline_with_tools(text, persona_id, p, tool_log)
        model_used = "offline"

    if not reply:
        reply = await _offline_with_tools(text, persona_id, p, tool_log)
    await _add("assistant", reply, persona_id)
    return {"reply": reply, "persona": p, "persona_id": persona_id,
            "tools": tool_log, "model": model_used, "error": api_error}


def _offline(text: str, tool_log: list[dict[str, Any]], p: dict[str, Any]) -> str:
    if tool_log:
        last = tool_log[-1]
        r = last["result"]
        if r.get("ok") is False:
            return f"I tried, but it didn't go through: {r.get('error') or r.get('reason') or 'unknown error'}"
        return "Done."
    hint = ("Grok is unreachable right now - check the key and credits in Settings."
            if grok.has_key() else "Add an xAI API key in Settings.")
    return (f"{p.get('name','I')} here. {hint} Right now I can still handle simple "
            f"PC commands.")


async def _offline_with_tools(text: str, persona_id: str, p: dict[str, Any],
                              tool_log: list[dict[str, Any]]) -> str:
    """Deterministic command handling when no Grok key is configured."""
    import re

    t = text.strip()
    low = t.lower()

    async def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
        await broadcast({"type": "tool", "status": "start", "tool": name, "args": args})
        r = await tools.execute(name, args, persona_id)
        tool_log.append({"tool": name, "args": args, "result": r})
        await broadcast({"type": "tool", "status": "done", "tool": name, "result": r})
        return r

    m = re.match(r"^(?:please\s+)?(?:open|kholo|khol|launch)\s+(.+)$", t, re.I)
    if m:
        r = await call("open_app", {"target": m.group(1).strip()})
        return "Opened it." if r.get("ok") else f"Couldn't open that: {r.get('error')}"

    m = re.match(r"^(?:run|shell|powershell|execute)\s+(.+)$", t, re.I | re.S)
    if m:
        r = await call("run_powershell", {"command": m.group(1).strip()})
        if not r.get("ok"):
            return f"Command failed: {r.get('error') or r.get('stderr') or 'unknown error'}"
        out = (r.get("stdout") or "").strip()
        return out[:1500] if out else "Ran it. No output."

    if re.search(r"\b(screenshot|screen shot|capture screen)\b", low):
        r = await call("screenshot", {})
        return f"Captured the screen: {r.get('url')}" if r.get("ok") else "Couldn't capture the screen."

    m = re.match(r"^(?:remember|yaad rakho|note)\s+(.+)$", t, re.I)
    if m:
        r = await call("remember", {"text": m.group(1).strip(), "kind": "fact", "importance": 0.75})
        return "I'll remember that." if r.get("ok") else "Couldn't save that."

    if re.search(r"\b(what do you remember|recall|yaad hai|memory)\b", low):
        q = re.sub(r"^(what do you remember|recall|yaad hai|memory)\s*", "", t, flags=re.I)
        r = await call("recall", {"query": q or "all"})
        items = r.get("memories") or []
        return "I remember:\n- " + "\n- ".join(items[:8]) if items else "I don't have that stored yet."

    if re.search(r"\b(system info|specs|pc info|computer info)\b", low):
        r = await call("system_info", {})
        info = r.get("info") or {}
        return ", ".join(f"{k}: {v}" for k, v in info.items() if not isinstance(v, dict))[:1200]

    if re.match(r"^(hi|hello|hey|salam|assalam|kya haal|how are you)\b", low):
        return f"{p.get('name','I')} here. I'm listening. What are we working on?"

    if re.search(r"\b(time|date|waqt)\b", low):
        return time.strftime("It's %A, %d %B %Y, %H:%M.")

    if re.search(r"\b(who are you|tum kaun|your name)\b", low):
        return f"I'm {p.get('name','Pixi')}. {p.get('tagline','')}".strip()

    return (
        f"I can handle simple PC commands offline (open, run, screenshot, remember). "
        + ("Grok is unreachable right now - check the key and credits in Settings."
           if grok.has_key() else
           "For real reasoning and multi-step work, add an xAI API key in Settings.")
    )
