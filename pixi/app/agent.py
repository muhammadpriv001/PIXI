from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from . import config, db, google, memory, tools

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


async def _run_opencode_prompt(prompt: str, cwd: str | None = None, auto: bool = True, session_id: str = "", continue_last: bool = False, timeout: int | None = None) -> dict[str, Any]:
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
    model = (getattr(config, "OPENCODE_MODEL", "") or "").strip()
    if model:
        cmd += ["--model", model]
    # Windows command-line limit: pass long prompts via attached file.
    prompt_file = None
    if len(prompt) > 6000:
        import tempfile
        fd, prompt_file = tempfile.mkstemp(prefix="pixi_prompt_", suffix=".txt")
        os.write(fd, prompt.encode("utf-8", errors="replace"))
        os.close(fd)
        cmd += ["--file", prompt_file, "Follow the attached prompt file exactly. Return only the requested output."]
    else:
        cmd.append(prompt)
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
        try:
            texts = []
            for line in out.splitlines():
                if not line.strip().startswith("{"):
                    continue
                evt = json.loads(line)
                part = evt.get("part") or {}
                if part.get("type") == "text" and part.get("text"):
                    texts.append(part["text"])
            if texts:
                text = "\n".join(texts).strip()
        except Exception:
            pass
        result = {
            "ok": proc.returncode == 0,
            "output": text[-20000:],
            "stderr": err[-4000:],
            "code": proc.returncode,
            "seconds": round(time.time() - started, 2),
        }
    except subprocess.TimeoutExpired:
        result = {"ok": False, "error": "opencode timed out.", "seconds": round(time.time() - started, 2)}
    except Exception as exc:
        result = {"ok": False, "error": str(exc), "seconds": round(time.time() - started, 2)}
    finally:
        if prompt_file:
            try:
                os.remove(prompt_file)
            except Exception:
                pass
    return result


def _opencode_session_id(persona_id: str) -> str:
    # opencode requires session IDs starting with "ses"; easiest is to continue last session.
    return ""


def _maybe_context(text: str) -> str:
    # Only fetch calendar/gmail when relevant to keep chat fast.
    low = (text or "").lower()
    needs = any(k in low for k in ["calendar", "schedule", "meeting", "event", "gmail", "email", "mail", "inbox"])
    if not needs:
        return f"Current time: {time.strftime('%Y-%m-%d %H:%M:%S %Z').strip()}"
    return _local_context()


async def decide_route(text: str) -> str:
    """Decide whether a message should go to visual generator or normal chat."""
    low = (text or "").lower().strip()
    if not low:
        return "chat"
    visual_kw = ["threejs", "three.js", "3d", "visual", "visualize", "visualise", "draw", "render", "scene", "model", "animation", "cube", "sphere", "orbit", "planet", "graphic"]
    chat_kw = ["open ", "close ", "run ", "install", "fix", "file", "folder", "email", "gmail", "calendar", "remind", "alarm", "search", "code", "setting", "what", "why", "how", "who", "when"]
    has_visual = any(k in low for k in visual_kw)
    has_chat = any(k in low for k in chat_kw)
    if has_visual and not has_chat:
        return "visual"
    if has_chat and not has_visual:
        return "chat"
    # Ambiguous: ask OpenCode brain (decider session). Keep answer one word.
    result = await _run_opencode_prompt(
        "Classify this user message as VISUAL or CHAT. "
        "Reply with only one word: VISUAL or CHAT.\n\n"
        f"Message: {text}",
        cwd=str(config.ROOT.parent),
        continue_last=False,
    )
    out = ((result.get("output") or "").strip().upper())
    if "VISUAL" in out:
        return "visual"
    return "chat"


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


async def visual_generate(prompt: str, reset: bool = False) -> dict[str, Any]:
    if reset:
        reset_visual_session()
    prev = _get_visual_html()
    low = (prompt or "").lower()
    is_edit = bool(prev) and any(k in low for k in ["edit", "change", "modify", "update", "add ", "remove ", "make it", "more ", "less ", "bigger", "smaller", "color", "rotate", "move"])
    # Run in an isolated temp dir so opencode doesn't scan the whole workspace.
    vis_cwd = Path(config.DATA) / "visual_tmp"
    vis_cwd.mkdir(parents=True, exist_ok=True)
    out_file = vis_cwd / "visual.html"
    try:
        if out_file.exists():
            out_file.unlink()
    except Exception:
        pass

    if is_edit:
        full_prompt = (
            "Return ONLY the complete updated HTML document. No markdown. No explanation. No tool use.\n"
            f"Request: {prompt}\n\nExisting HTML:\n{prev[:12000]}"
        )
    else:
        full_prompt = (
            f"Write Three.js code to make \"{prompt}\" in 3D graphics, game-like quality.\n"
            "Return ONLY a complete self-contained HTML document starting with <!DOCTYPE html>. "
            "Use Three.js from CDN. Inline CSS/JS. No markdown. No explanation. No tool use."
        )

    exe = shutil.which("opencode")
    if not exe:
        return {"ok": False, "html": "", "session_id": "visual", "error": "opencode is not installed or not on PATH."}
    cmd = [exe, "run", "--format", "json", "--auto"]
    model = (getattr(config, "OPENCODE_MODEL", "") or "").strip()
    if model:
        cmd += ["--model", model]
    prompt_file = None
    if len(full_prompt) > 6000:
        import tempfile
        fd, prompt_file = tempfile.mkstemp(prefix="pixi_visual_", suffix=".txt")
        os.write(fd, full_prompt.encode("utf-8", errors="replace"))
        os.close(fd)
        cmd += ["--file", prompt_file, "Follow the attached prompt file exactly. Return only the requested output."]
    else:
        cmd.append(full_prompt)

    started = time.time()
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(vis_cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def _read_output() -> dict[str, Any]:
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=150)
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
        if time.time() - started > 150:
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


async def respond(text: str, persona_id: str | None = None,
                  lang: str = "auto", allow_tools: bool = True,
                  mood_info: dict[str, Any] | None = None) -> dict[str, Any]:
    p = persona(persona_id)
    persona_id = p["id"]

    await _add("user", text, persona_id)

    # Thin harness: send the user's request directly to opencode CLI (the brain).
    # Use --continue for session context (same ongoing OpenCode session).
    ctx = _maybe_context(text)
    prompt = f"{text}\n\n[Context: {ctx}]".strip()

    result = await _run_opencode_prompt(prompt, cwd=str(config.ROOT.parent), continue_last=True)
    api_error = ""
    model_used = (getattr(config, "OPENCODE_MODEL", "") or "opencode").strip() or "opencode"
    if result.get("ok") and (result.get("output") or "").strip():
        reply = (result.get("output") or "").strip()
    else:
        api_error = str(result.get("error") or result.get("stderr") or "opencode failed")[:600]
        # Retry once without --continue in case there is no prior session.
        retry = await _run_opencode_prompt(prompt, cwd=str(config.ROOT.parent), continue_last=False)
        if retry.get("ok") and (retry.get("output") or "").strip():
            reply = (retry.get("output") or "").strip()
            api_error = ""
        else:
            detail = (retry.get("error") or retry.get("stderr") or api_error or "unknown error")
            reply = f"opencode error: {str(detail)[:600]}"

    await _add("assistant", reply, persona_id)
    return {"reply": reply, "persona": p, "persona_id": persona_id,
            "tools": [], "model": model_used, "error": api_error}
