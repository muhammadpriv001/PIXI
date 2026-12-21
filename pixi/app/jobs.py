"""Persistent background and scheduled jobs for PIXI.

Jobs live in PIXI's SQLite database so they survive restarts.  A single
scheduler loop wakes up periodically, runs everything that is due (including
work that came due while PIXI was closed), saves each run as a Markdown/JSON
artifact under ``data/jobs/<id>/`` and broadcasts completion events.

Independent PIXI implementation; no third-party code copied.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from . import config, db

log = logging.getLogger("pixi.jobs")
JOBS_DIR = config.DATA / "jobs"
_RUNNING: set[str] = set()
_SCHEDULER: asyncio.Task | None = None
_STOP = False

Runner = Callable[[str, dict[str, Any]], Any]

SCHEMA = """
create table if not exists background_jobs (
  id text primary key,
  name text not null default '',
  prompt text not null,
  kind text not null default 'once',
  next_run integer not null default 0,
  run_at integer not null default 0,
  every_seconds integer not null default 0,
  daily_at text not null default '',
  enabled integer not null default 1,
  runs integer not null default 0,
  missed integer not null default 0,
  last_run integer not null default 0,
  last_status text not null default '',
  last_error text not null default '',
  last_result text not null default '',
  last_artifact text not null default '',
  created_by text not null default 'user',
  created_at integer not null default 0,
  updated_at integer not null default 0
);
"""


def _now() -> int:
    return int(time.time())


def ensure() -> None:
    with db.connect() as conn:
        conn.executescript(SCHEMA)


def _row(r: Any) -> dict[str, Any]:
    d = dict(r)
    d["enabled"] = bool(d.get("enabled"))
    return d


def _daily_next(hhmm: str, now: int) -> int:
    m = re.match(r"^(\d{1,2}):(\d{2})$", str(hhmm or "").strip())
    if not m:
        return 0
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return 0
    lt = time.localtime(now)
    cand = int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1)))
    if cand <= now:
        cand += 86400
    return cand


def _advance(job: dict[str, Any], now: int, after_run: bool = True) -> tuple[int, int, int]:
    """Return (next_run, enabled, missed) after a due/manual run."""
    kind = str(job.get("kind") or "once")
    prev = int(job.get("next_run") or 0)
    if kind == "interval":
        every = max(5, int(job.get("every_seconds") or 60))
        if not after_run:
            return prev, int(bool(job.get("enabled", 1))), int(job.get("missed") or 0)
        if prev > now:
            return prev, 1, 0
        missed = max(0, (now - prev) // every)
        return prev + (missed + 1) * every, 1, missed
    if kind == "daily":
        if not after_run:
            return prev, int(bool(job.get("enabled", 1))), int(job.get("missed") or 0)
        return _daily_next(str(job.get("daily_at") or ""), now), 1, 0
    # once
    if after_run:
        return 0, 0, 0
    return prev, int(bool(job.get("enabled", 1))), 0


def create_job(prompt: str, *, name: str = "", when_ts: float | int | None = None,
               every_seconds: int = 0, daily_at: str = "", run_now: bool = False,
               created_by: str = "user") -> dict[str, Any]:
    ensure()
    prompt = str(prompt or "").strip()
    if not prompt:
        return {"ok": False, "error": "A job needs a prompt describing what to do."}
    if len(prompt) > 6000:
        return {"ok": False, "error": "Job prompt is too long (6000 characters max)."}
    now = _now()
    every = int(every_seconds or 0)
    daily_at = str(daily_at or "").strip()
    if every and daily_at:
        return {"ok": False, "error": "Choose either an interval or a daily time, not both."}
    if every:
        if every < 5:
            return {"ok": False, "error": "Interval jobs must run at least every 5 seconds."}
        kind = "interval"
        next_run = now if run_now else now + every
    elif daily_at:
        if not re.match(r"^\d{1,2}:\d{2}$", daily_at):
            return {"ok": False, "error": "Daily time must look like HH:MM (24-hour)."}
        kind = "daily"
        next_run = now if run_now else _daily_next(daily_at, now)
        if not next_run:
            return {"ok": False, "error": "Invalid daily time."}
    elif when_ts is not None:
        try:
            ts = int(float(when_ts))
        except Exception:
            return {"ok": False, "error": "Invalid when timestamp."}
        kind = "once"
        next_run = max(now, ts) if not run_now else now
    elif run_now:
        kind = "once"
        next_run = now
    else:
        return {"ok": False, "error": "Give a time, a repeat interval, a daily HH:MM, or run_now."}

    jid = "job_" + db.uid()
    label = str(name or "").strip()[:120] or prompt.splitlines()[0][:60]
    with db.connect() as conn:
        conn.execute(
            "insert into background_jobs(id,name,prompt,kind,next_run,run_at,every_seconds,daily_at,enabled,"
            "created_by,created_at,updated_at) values(?,?,?,?,?,?,?,?,?,?,?,?)",
            (jid, label, prompt, kind, int(next_run), int(when_ts or 0), every, daily_at, 1,
             created_by[:40], now, now),
        )
    return {"ok": True, "job": get_job(jid)}


def get_job(job_id: str) -> dict[str, Any] | None:
    ensure()
    with db.connect() as conn:
        r = conn.execute("select * from background_jobs where id=?", (str(job_id),)).fetchone()
    return _row(r) if r else None


def list_jobs(include_disabled: bool = True, limit: int = 100) -> list[dict[str, Any]]:
    ensure()
    sql = "select * from background_jobs"
    if not include_disabled:
        sql += " where enabled=1"
    sql += " order by enabled desc, next_run asc, created_at desc limit ?"
    with db.connect() as conn:
        rows = conn.execute(sql, (max(1, min(int(limit or 100), 500)),)).fetchall()
    return [_row(r) for r in rows]


def due(now: int | None = None, limit: int = 20) -> list[dict[str, Any]]:
    ensure()
    now = _now() if now is None else int(now)
    with db.connect() as conn:
        rows = conn.execute(
            "select * from background_jobs where enabled=1 and next_run>0 and next_run<=? "
            "order by next_run asc limit ?",
            (now, max(1, int(limit))),
        ).fetchall()
    return [_row(r) for r in rows if _row(r)["id"] not in _RUNNING]


def cancel_job(job_id: str) -> dict[str, Any]:
    ensure()
    now = _now()
    with db.connect() as conn:
        cur = conn.execute(
            "update background_jobs set enabled=0, next_run=0, updated_at=? where id=?",
            (now, str(job_id)),
        )
    if not cur.rowcount:
        return {"ok": False, "error": "Job not found."}
    return {"ok": True, "cancelled": str(job_id)}


def _artifact(job: dict[str, Any], result: Any) -> tuple[str, str, str]:
    """Write JSON + Markdown artifacts; return (json_path, reply, error)."""
    now = _now()
    if isinstance(result, dict):
        ok = bool(result.get("ok", True))
        reply = str(result.get("reply") or result.get("result") or result.get("output") or "").strip()
        error = str(result.get("error") or "").strip()
    else:
        ok = True
        reply = str(result or "").strip()
        error = ""
    if not ok and not error:
        error = "Job runner reported failure."
    folder = JOBS_DIR / str(job["id"])
    try:
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        base = folder / f"{stamp}-{job.get('runs', 0) + 1}"
        payload = {
            "job_id": job["id"], "name": job.get("name", ""), "prompt": job.get("prompt", ""),
            "kind": job.get("kind", ""), "status": "ok" if ok else "error",
            "reply": reply[:50000], "error": error[:4000], "finished_at": now,
        }
        jpath = base.with_suffix(".json")
        jpath.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        mpath = base.with_suffix(".md")
        mtext = (f"# {job.get('name') or job['id']}\n\n"
                 f"- Job: `{job['id']}`\n- Finished: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now))}\n"
                 f"- Status: {'ok' if ok else 'error'}\n\n## Prompt\n\n{job.get('prompt', '')}\n\n"
                 f"## Result\n\n{reply or '(no reply)'}\n"
                 + (f"\n## Error\n\n{error}\n" if error else ""))
        mpath.write_text(mtext, encoding="utf-8")
        return str(jpath), reply, error
    except Exception as exc:
        log.warning("could not write job artifact: %s", exc)
        return "", reply, error


async def run_job(job_id: str, runner: Runner, *, manual: bool = False) -> dict[str, Any]:
    job = get_job(job_id)
    if not job:
        return {"ok": False, "error": "Job not found."}
    if job["id"] in _RUNNING:
        return {"ok": False, "busy": True, "error": "Job is already running."}
    _RUNNING.add(job["id"])
    try:
        try:
            from .events import broadcast
            await broadcast({"type": "job.started", "id": job["id"], "name": job.get("name", "")})
        except Exception:
            pass
        try:
            res = runner(job["prompt"], job)
            if inspect.isawaitable(res):
                res = await res
        except Exception as exc:
            log.warning("job %s failed: %s", job["id"], exc)
            res = {"ok": False, "error": str(exc)}
        artifact, reply, error = _artifact(job, res)
        ok = not (isinstance(res, dict) and res.get("ok") is False) and not error
        now = _now()
        next_run, enabled, missed = _advance(job, now, after_run=True)
        if manual and job.get("kind") != "once":
            # Manual run of a recurring job does not move its schedule.
            next_run, enabled, missed = _advance(job, now, after_run=False)
        with db.connect() as conn:
            conn.execute(
                "update background_jobs set next_run=?, enabled=?, runs=runs+1, missed=missed+?, "
                "last_run=?, last_status=?, last_error=?, last_result=?, last_artifact=?, updated_at=? "
                "where id=?",
                (int(next_run), int(enabled), int(missed), now, "ok" if ok else "error",
                 error[:4000], reply[:4000], artifact, now, job["id"]),
            )
        out = {"ok": ok, "job": get_job(job["id"]), "reply": reply, "error": error,
               "artifact": artifact}
        try:
            await broadcast({"type": "job.done", "id": job["id"], "name": job.get("name", ""),
                             "ok": ok, "reply": reply[:1500], "error": error[:500]})
        except Exception:
            pass
        return out
    finally:
        _RUNNING.discard(job["id"])


async def run_due(runner: Runner, now: int | None = None) -> list[dict[str, Any]]:
    results = []
    for job in due(now):
        results.append(await run_job(job["id"], runner))
    return results


async def _scheduler_loop(runner: Runner, interval: float) -> None:
    global _STOP
    # Small delay lets the rest of the server finish starting.
    await asyncio.sleep(2.0)
    while not _STOP:
        try:
            await run_due(runner)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("background job scheduler error")
        await asyncio.sleep(max(2.0, float(interval)))


def start_scheduler(runner: Runner, interval: float = 15.0) -> bool:
    global _SCHEDULER, _STOP
    if _SCHEDULER is not None and not _SCHEDULER.done():
        return False
    ensure()
    _STOP = False
    _SCHEDULER = asyncio.create_task(_scheduler_loop(runner, interval))
    return True


async def stop_scheduler() -> None:
    global _SCHEDULER, _STOP
    _STOP = True
    task = _SCHEDULER
    _SCHEDULER = None
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
