"""Lightweight proactive monitor for PIXI.

Background monitoring runs deterministic checks (calendar, overdue intentions,
failed tasks, local system readings) on a configurable interval.  It never
executes external actions directly and never spends LLM calls on polling:
interpretation is only needed when a deterministic check produces a finding,
and notifications are generated from fixed templates.

Every notification is persisted with a reason, timestamp, priority, source,
concise message and acknowledgement/dismissal state.  Duplicate findings are
prevented with a unique ``dedupe_key`` so restarts and repeated polls never
spam the user.  Quiet hours and an autonomy level (1 Inform, 2 Recommend,
3 Approved automation) gate delivery.  Level 3 only authorizes explicitly
allow-listed recurring scopes via :func:`execute_approved_automation`, and any
real action still has to pass through PIXI's existing tool safety/approval
system.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from . import config, db, events, google

log = logging.getLogger("pixi.monitor")

AUTONOMY_MODES = {
    1: "inform",
    2: "recommend",
    3: "approved_automation",
}
PRIORITY_RANK = {"critical": 4, "high": 3, "normal": 2, "low": 1}
VALID_PRIORITIES = tuple(PRIORITY_RANK.keys())

DEFAULT_ACTIONS = {
    "calendar": "Open your calendar and prepare for the event.",
    "intentions": "Review and resolve the overdue follow-up.",
    "task": "Check what failed and retry if appropriate.",
    "system": "Free up resources or plug in power.",
    "persona": "Review the monitor finding.",
    "project": "Review and commit or push the pending project changes.",
}

# Built-in Level-3 automation scopes.  Each one maps a narrow, named scope to a
# single existing tool call.  Nothing here bypasses PIXI's tool policy/approval
# system: every action is dispatched through ``tools.execute(...,
# auto_approve=False)``, so ask/deny rules still apply.
AUTOMATION_ACTIONS: dict[str, dict[str, Any]] = {
    "calendar.open": {
        "label": "Open Google Calendar",
        "tool": "open_app",
        "args": {"target": "https://calendar.google.com/"},
    },
    "project.open": {
        "label": "Open the project folder",
        "tool": "open_app",
        "args": {},
    },
    "github.repo": {
        "label": "Open the GitHub repository",
        "tool": "open_app",
        "args": {},
    },
    "github.issues": {
        "label": "Open the GitHub issue",
        "tool": "open_app",
        "args": {},
    },
    "github.pulls": {
        "label": "Open the GitHub pull request",
        "tool": "open_app",
        "args": {},
    },
    "github.actions": {
        "label": "Open the GitHub Actions run",
        "tool": "open_app",
        "args": {},
    },
}

_UNMERGED_STATUS = {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}

_CHECKS: list[tuple[str, Callable[[float], Awaitable[dict[str, Any]]]]] = []
_SNAPSHOT_PROVIDER: Callable[[], dict[str, Any] | None] | None = None


# --------------------------------------------------------------------------- #
# settings / autonomy / quiet hours
# --------------------------------------------------------------------------- #
def _clamp_int(raw: Any, default: int, low: int, high: int) -> int:
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        value = int(default)
    return max(low, min(high, value))


def _parse_bool(raw: Any, default: bool = True) -> bool:
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return default


def _get(key: str, default: Any) -> str:
    try:
        return db.get_setting(key, str(default))
    except Exception:
        return str(default)


def get_settings() -> dict[str, Any]:
    """Effective monitoring settings (DB overrides, config/env defaults)."""
    enabled_default = bool(getattr(config, "MONITOR_ENABLED", True))
    enabled = _parse_bool(_get("monitor_enabled", "1" if enabled_default else "0"), enabled_default)
    interval = _clamp_int(
        _get("monitor_interval_sec", getattr(config, "MONITOR_INTERVAL_SECONDS", 300)),
        getattr(config, "MONITOR_INTERVAL_SECONDS", 300), 5, 86400,
    )
    lookahead = _clamp_int(
        _get("monitor_calendar_lookahead_min", getattr(config, "MONITOR_CALENDAR_LOOKAHEAD_MIN", 60)),
        getattr(config, "MONITOR_CALENDAR_LOOKAHEAD_MIN", 60), 1, 1440,
    )
    autonomy = _clamp_int(
        _get("monitor_autonomy_level", getattr(config, "MONITOR_AUTONOMY_LEVEL", 1)),
        getattr(config, "MONITOR_AUTONOMY_LEVEL", 1), 1, 3,
    )
    return {
        "enabled": enabled,
        "interval_seconds": interval,
        "calendar_lookahead_min": lookahead,
        "quiet_start": str(_get("monitor_quiet_start", getattr(config, "MONITOR_QUIET_START", "22:00")) or "").strip(),
        "quiet_end": str(_get("monitor_quiet_end", getattr(config, "MONITOR_QUIET_END", "07:00")) or "").strip(),
        "autonomy_level": autonomy,
        "autonomy_mode": AUTONOMY_MODES.get(autonomy, "inform"),
        "low_battery_pct": float(getattr(config, "MONITOR_LOW_BATTERY_PCT", 20.0)),
        "low_disk_gb": float(getattr(config, "MONITOR_LOW_DISK_GB", 5.0)),
        "project_paths": project_paths(),
        "git_fetch": _parse_bool(
            _get("monitor_git_fetch", "1" if getattr(config, "MONITOR_GIT_FETCH", True) else "0"),
            bool(getattr(config, "MONITOR_GIT_FETCH", True)),
        ),
        "git_fetch_interval_seconds": _clamp_int(
            _get("monitor_git_fetch_interval_sec", getattr(config, "MONITOR_GIT_FETCH_INTERVAL_SECONDS", 900)),
            getattr(config, "MONITOR_GIT_FETCH_INTERVAL_SECONDS", 900), 60, 86400,
        ),
        "github_repos": configured_github_repos(),
        "github_lookback_hours": _clamp_int(
            getattr(config, "MONITOR_GITHUB_LOOKBACK_HOURS", 24),
            getattr(config, "MONITOR_GITHUB_LOOKBACK_HOURS", 24), 1, 168,
        ),
        "github_configured": bool(github_token()),
    }


def github_token() -> str:
    """GitHub token from settings or environment (never hardcoded)."""
    token = ""
    try:
        token = str(db.get_setting("github_token", "") or "").strip()
    except Exception:
        token = ""
    if not token:
        token = (os.environ.get("GITHUB_TOKEN") or os.environ.get("PIXI_GITHUB_TOKEN") or "").strip()
    return token


def _parse_github_repos(raw: Any) -> list[str]:
    if isinstance(raw, (list, tuple)):
        chunks = [str(x) for x in raw]
    else:
        text = str(raw or "")
        chunks = []
        parsed_ok = False
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                chunks = [str(x) for x in parsed]
                parsed_ok = True
        except Exception:
            pass
        if not parsed_ok:
            for line in text.replace("\r", "\n").split("\n"):
                chunks.extend(line.split(","))
    out: list[str] = []
    for item in chunks:
        value = str(item or "").strip().strip('"').strip("'")
        if value.startswith("https://github.com/"):
            value = value[len("https://github.com/"):]
        elif value.startswith("git@github.com:"):
            value = value[len("git@github.com:"):]
        value = value.rstrip("/")
        if value.endswith(".git"):
            value = value[:-4]
        parts = value.split("/")
        if len(parts) == 2 and all(p and p not in (".", "..") for p in parts):
            repo = f"{parts[0]}/{parts[1]}"
            if repo.lower() not in [x.lower() for x in out]:
                out.append(repo)
    return out[:20]


def configured_github_repos() -> list[str]:
    raw = _get("monitor_github_repos", "")
    if str(raw or "").strip():
        return _parse_github_repos(raw)
    if hasattr(config, "MONITOR_GITHUB_REPOS"):
        return _parse_github_repos(list(getattr(config, "MONITOR_GITHUB_REPOS") or []))
    return []


def _github_repo_from_url(url: str) -> str:
    text = str(url or "").strip()
    patterns = (
        r"github\.com[:/]([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$",
    )
    import re
    for pattern in patterns:
        m = re.search(pattern, text)
        if m:
            owner, name = m.group(1), re.sub(r"\.git$", "", m.group(2))
            if owner and name and owner not in (".", "..") and name not in (".", ".."):
                return f"{owner}/{name}"
    return ""


def github_repos(include_detected: bool = False) -> list[str]:
    repos = configured_github_repos()
    if include_detected:
        seen = {r.lower() for r in repos}
        for path in project_paths():
            raw = os.path.expanduser(os.path.expandvars(str(path or "").strip().strip('"')))
            if not raw or not os.path.isdir(raw):
                continue
            try:
                proc = _git(["remote", "get-url", "origin"], raw, timeout=5)
            except Exception:
                continue
            if proc.returncode == 0:
                repo = _github_repo_from_url(proc.stdout.strip())
                if repo and repo.lower() not in seen:
                    seen.add(repo.lower())
                    repos.append(repo)
    return repos


def _parse_path_list(raw: Any) -> list[str]:
    if isinstance(raw, (list, tuple)):
        chunks = [str(x) for x in raw]
    else:
        text = str(raw or "")
        chunks = []
        parsed_ok = False
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                chunks = [str(x) for x in parsed]
                parsed_ok = True
        except Exception:
            pass
        if not parsed_ok:
            for piece in text.replace("\r", "\n").split("\n"):
                chunks.extend(piece.split(";"))
    out: list[str] = []
    seen: set[str] = set()
    for item in chunks:
        value = str(item or "").strip().strip('"').strip("'")
        if not value:
            continue
        key = os.path.normcase(os.path.abspath(os.path.expanduser(value)))
        if key in seen:
            continue
        seen.add(key)
        out.append(value)
    return out[:20]


def project_paths() -> list[str]:
    """Project folders watched by the deterministic project check."""
    raw = _get("monitor_project_paths", "")
    if str(raw or "").strip():
        return _parse_path_list(raw)
    if hasattr(config, "MONITOR_PROJECT_PATHS"):
        return _parse_path_list(list(getattr(config, "MONITOR_PROJECT_PATHS") or []))
    return []


def is_enabled() -> bool:
    return bool(get_settings()["enabled"])


def autonomy_level() -> int:
    return int(get_settings()["autonomy_level"])


def parse_approved_actions(raw: Any) -> list[str]:
    """Normalize an explicit allow-list to known built-in automation scopes."""
    if isinstance(raw, (list, tuple)):
        chunks = [str(x) for x in raw]
    else:
        text = str(raw or "")
        chunks = []
        parsed_ok = False
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                chunks = [str(x) for x in parsed]
                parsed_ok = True
        except Exception:
            pass
        if not parsed_ok:
            for piece in text.replace("\r", "\n").split("\n"):
                chunks.extend(piece.split(","))
    out: list[str] = []
    for item in chunks:
        key = str(item or "").strip()
        if key in AUTOMATION_ACTIONS and key not in out:
            out.append(key)
    return out[:20]


def approved_automations() -> list[str]:
    """Explicitly allowed Level-3 action scopes (never implicit/unlimited)."""
    raw = _get("monitor_approved_actions", "[]")
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return [str(x).strip() for x in data if str(x).strip()]
    except Exception:
        pass
    return []


def automation_enabled_for(action_key: str) -> bool:
    key = str(action_key or "").strip()
    return autonomy_level() >= 3 and bool(key) and key in approved_automations()


async def execute_approved_automation(
    action_key: str,
    executor: Callable[..., Awaitable[Any]] | None = None,
    *args: Any,
    tool: str | None = None,
    tool_args: dict[str, Any] | None = None,
    persona_id: str = "pixi",
    **kwargs: Any,
) -> dict[str, Any]:
    """Run a narrowly scoped recurring action only when explicitly approved.

    The monitor never bypasses PIXI's safety layer.  Every built-in scope maps
    to an existing tool dispatched through :func:`tools.execute` with
    ``auto_approve=False`` so the normal allow/ask/deny policy and approval UI
    still apply.  A custom ``executor`` may be supplied by callers/tests; it is
    called only after the autonomy-level and allow-list gates pass.
    """
    key = str(action_key or "").strip()
    if autonomy_level() < 3:
        return {"ok": False, "error": "Autonomy level 3 (approved automation) is required."}
    if not key or key not in approved_automations():
        return {"ok": False, "error": "Automation scope is not explicitly approved."}
    if executor is not None:
        try:
            result = await executor(*args, **kwargs)
            return {"ok": True, "result": result}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:240]}
    spec = AUTOMATION_ACTIONS.get(key)
    if not spec:
        return {"ok": False, "error": "No built-in executor for this automation scope."}
    call_args = dict(spec.get("args") or {})
    if tool_args:
        call_args.update(tool_args)
    if key == "project.open":
        raw_path = str((tool_args or {}).get("path") or kwargs.get("path") or "").strip()
        if not raw_path:
            return {"ok": False, "error": "No project folder supplied."}
        target = os.path.normcase(os.path.abspath(os.path.expanduser(raw_path)))
        allowed = {
            os.path.normcase(os.path.abspath(os.path.expanduser(p)))
            for p in project_paths()
        }
        if target not in allowed:
            return {"ok": False, "error": "Project folder is not in the watched project list."}
        if not os.path.isdir(target):
            return {"ok": False, "error": "Project folder no longer exists."}
        call_args = {"target": raw_path}
    elif key.startswith("github."):
        url = str((tool_args or {}).get("url") or kwargs.get("url") or "").strip()
        if not _is_github_url(url):
            return {"ok": False, "error": "A valid github.com URL is required for this automation scope."}
        call_args = {"target": url}
    tool_name = str(tool or spec.get("tool") or "").strip()
    if not tool_name:
        return {"ok": False, "error": "Automation scope has no tool."}
    try:
        from . import tools as tools_mod
        result = await tools_mod.execute(
            tool_name, call_args, persona_id=persona_id, auto_approve=False
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:240]}
    if not isinstance(result, dict):
        return {"ok": True, "result": result}
    if not result.get("ok"):
        err = result.get("reason") or result.get("error") or "Tool action failed or was not approved."
        return {"ok": False, "error": str(err)[:240], "result": result}
    return {"ok": True, "result": result}


def _is_github_url(url: str) -> bool:
    text = str(url or "").strip()
    if not text:
        return False
    from urllib.parse import urlparse
    try:
        u = urlparse(text)
    except Exception:
        return False
    if u.scheme != "https" or (u.hostname or "").lower() not in ("github.com", "www.github.com"):
        return False
    if u.username or u.password:
        return False
    return len([p for p in (u.path or "").split("/") if p]) >= 1


def action_for_notification(record: dict[str, Any]) -> str:
    source = str(record.get("source") or "")
    data = record.get("data") if isinstance(record.get("data"), dict) else {}
    if source == "calendar":
        return "calendar.open"
    if source == "project" and data.get("path"):
        return "project.open"
    if source == "github" and data.get("url"):
        kind = str(data.get("kind") or "")
        if kind == "issue":
            return "github.issues"
        if kind == "pull":
            return "github.pulls"
        if kind == "workflow":
            return "github.actions"
        return "github.repo"
    return ""


async def maybe_execute_notification_automation(record: dict[str, Any] | None) -> dict[str, Any] | None:
    """Run an allow-listed automation for a freshly created finding, if enabled."""
    if not record:
        return None
    key = action_for_notification(record)
    if not key or not automation_enabled_for(key):
        return None
    data = record.get("data") if isinstance(record.get("data"), dict) else {}
    if key == "project.open":
        result = await execute_approved_automation(key, path=str(data.get("path") or ""))
    elif key.startswith("github."):
        result = await execute_approved_automation(key, url=str(data.get("url") or ""))
    else:
        result = await execute_approved_automation(key)
    summary = {
        "action": key,
        "label": (AUTOMATION_ACTIONS.get(key) or {}).get("label", key),
        "ok": bool(result.get("ok")),
        "error": str(result.get("error") or "")[:240],
        "ts": int(time.time()),
    }
    nid = str(record.get("id") or "")
    if nid:
        try:
            with db.connect() as conn:
                row = conn.execute(
                    "select * from monitor_notifications where id=?", (nid,)
                ).fetchone()
                if row:
                    merged = _row_to_notification(row)
                    payload = dict(merged.get("data") or {})
                    payload["automation"] = summary
                    conn.execute(
                        "update monitor_notifications set data=? where id=?",
                        (json.dumps(payload, ensure_ascii=False, default=str), nid),
                    )
                    merged["data"] = payload
                    record.clear()
                    record.update(merged)
                    record["data"] = payload
        except Exception as exc:
            log.debug("could not persist automation result: %s", exc)
        try:
            db.log_event("monitor.automation", {"notification_id": nid, **summary})
        except Exception:
            pass
        try:
            await events.broadcast({
                "type": "monitor.notification.updated",
                "notification": record,
            })
        except Exception:
            pass
    return summary


def _parse_hhmm(value: str) -> int | None:
    text = str(value or "").strip()
    if not text or ":" not in text:
        return None
    parts = text.split(":", 1)
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except (TypeError, ValueError):
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def in_quiet_hours(now: float | datetime | None = None, settings: dict[str, Any] | None = None) -> bool:
    settings = settings or get_settings()
    start = _parse_hhmm(settings.get("quiet_start", ""))
    end = _parse_hhmm(settings.get("quiet_end", ""))
    if start is None or end is None or start == end:
        return False
    if isinstance(now, datetime):
        dt = now
    elif now is None:
        dt = datetime.now()
    else:
        dt = datetime.fromtimestamp(float(now))
    minutes = dt.hour * 60 + dt.minute
    if start < end:
        return start <= minutes < end
    # Window spans midnight (e.g. 22:00 -> 07:00).
    return minutes >= start or minutes < end


# --------------------------------------------------------------------------- #
# persistent state
# --------------------------------------------------------------------------- #
def _state_get(key: str, default: Any = None) -> Any:
    try:
        with db.connect() as conn:
            row = conn.execute("select value from monitor_state where key=?", (key,)).fetchone()
        if not row:
            return default
        return json.loads(row["value"])
    except Exception:
        return default


def _state_set(key: str, value: Any) -> None:
    try:
        with db.connect() as conn:
            conn.execute(
                """insert into monitor_state(key,value,updated_at) values(?,?,?)
                   on conflict(key) do update set value=excluded.value, updated_at=excluded.updated_at""",
                (key, json.dumps(value, ensure_ascii=False, default=str), db.now()),
            )
    except Exception:
        log.debug("monitor state write failed for %s", key, exc_info=True)


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    try:
        row = conn.execute(
            "select 1 from sqlite_master where type='table' and name=?", (name,)
        ).fetchone()
        return row is not None
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# notifications
# --------------------------------------------------------------------------- #
def _row_to_notification(row: sqlite3.Row) -> dict[str, Any]:
    data: Any = {}
    try:
        data = json.loads(row["data"] or "{}")
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    status = str(row["status"] or "pending")
    out = {
        "id": row["id"],
        "dedupe_key": row["dedupe_key"],
        "source": row["source"],
        "priority": row["priority"],
        "reason": row["reason"],
        "message": row["message"],
        "data": data,
        "status": status,
        "created_at": int(row["created_at"] or 0),
        "ts": int(row["created_at"] or 0),
        "delivered_at": row["delivered_at"],
        "acknowledged_at": row["acknowledged_at"],
        "dismissed_at": row["dismissed_at"],
        "acknowledged": status == "acknowledged",
        "dismissed": status == "dismissed",
    }
    return out


def _notification_from_row_id(conn: sqlite3.Connection, nid: str) -> dict[str, Any] | None:
    row = conn.execute("select * from monitor_notifications where id=?", (nid,)).fetchone()
    return _row_to_notification(row) if row else None


def list_notifications(status: str = "pending", limit: int = 50, source: str = "") -> list[dict[str, Any]]:
    lim = max(1, min(int(limit or 50), 200))
    filters: list[str] = []
    args: list[Any] = []
    st = str(status or "pending").strip().lower()
    if st and st != "all":
        filters.append("status = ?")
        args.append(st)
    if source:
        filters.append("source = ?")
        args.append(source)
    where = (" where " + " and ".join(filters)) if filters else ""
    try:
        with db.connect() as conn:
            rows = conn.execute(
                f"""select * from monitor_notifications{where}
                    order by
                      case priority when 'critical' then 4 when 'high' then 3
                                    when 'normal' then 2 else 1 end desc,
                      created_at desc, rowid desc
                    limit ?""",
                (*args, lim),
            ).fetchall()
    except Exception:
        return []
    return [_row_to_notification(r) for r in rows]


def get_notification(nid: str) -> dict[str, Any] | None:
    try:
        with db.connect() as conn:
            return _notification_from_row_id(conn, str(nid or ""))
    except Exception:
        return None


def acknowledge_notification(nid: str) -> dict[str, Any] | None:
    with db.connect() as conn:
        row = conn.execute("select * from monitor_notifications where id=?", (str(nid),)).fetchone()
        if not row:
            return None
        if row["status"] == "pending":
            conn.execute(
                "update monitor_notifications set status='acknowledged', acknowledged_at=? where id=?",
                (db.now(), str(nid)),
            )
        return _notification_from_row_id(conn, str(nid))


def dismiss_notification(nid: str) -> dict[str, Any] | None:
    with db.connect() as conn:
        row = conn.execute("select * from monitor_notifications where id=?", (str(nid),)).fetchone()
        if not row:
            return None
        if row["status"] == "pending":
            conn.execute(
                "update monitor_notifications set status='dismissed', dismissed_at=? where id=?",
                (db.now(), str(nid)),
            )
        return _notification_from_row_id(conn, str(nid))


def pending_count() -> int:
    try:
        with db.connect() as conn:
            row = conn.execute(
                "select count(*) as n from monitor_notifications where status='pending'"
            ).fetchone()
            return int(row["n"] or 0) if row else 0
    except Exception:
        return 0


def clear_notifications(status: str = "") -> int:
    """Test/maintenance helper: remove notifications (all or one status)."""
    with db.connect() as conn:
        if status:
            cur = conn.execute("delete from monitor_notifications where status=?", (status,))
        else:
            cur = conn.execute("delete from monitor_notifications")
        return int(cur.rowcount or 0)


def _persist_notification(
    *,
    dedupe_key: str,
    source: str,
    reason: str,
    message: str,
    priority: str = "normal",
    data: dict[str, Any] | None = None,
    ts: float | int | None = None,
    respect_quiet: bool = True,
) -> tuple[dict[str, Any] | None, str]:
    """Insert a notification unless skipped/duplicate. Returns (record, state)."""
    if not is_enabled():
        return None, "disabled"
    key = str(dedupe_key or "").strip()
    if not key:
        return None, "missing_key"
    prio = str(priority or "normal").strip().lower()
    if prio not in VALID_PRIORITIES:
        prio = "normal"
    # Low-priority information is never allowed to interrupt the user.
    if prio == "low":
        return None, "low_priority"
    settings = get_settings()
    when = float(ts) if ts is not None else time.time()
    if respect_quiet and in_quiet_hours(when, settings) and prio not in ("high", "critical"):
        return None, "quiet_hours"
    clean_message = " ".join(str(message or "").split()).strip()[:280]
    clean_reason = " ".join(str(reason or "").split()).strip()[:200] or "Proactive check"
    payload = dict(data or {})
    level = int(settings["autonomy_level"])
    payload.setdefault("autonomy_level", level)
    payload.setdefault("autonomy_mode", AUTONOMY_MODES.get(level, "inform"))
    if level >= 2:
        payload.setdefault("suggested_action", DEFAULT_ACTIONS.get(source, "Review when convenient."))
    if level >= 3:
        # Automation is never implicit: actions still require approval.
        payload.setdefault("requires_approval", True)
    now_ts = int(when)
    nid = "ntf_" + db.uid()
    try:
        with db.connect() as conn:
            conn.execute(
                """insert into monitor_notifications
                   (id,dedupe_key,source,priority,reason,message,data,status,created_at,delivered_at)
                   values(?,?,?,?,?,?,?, 'pending', ?, ?)""",
                (nid, key, str(source or "monitor"), prio, clean_reason, clean_message,
                 json.dumps(payload, ensure_ascii=False, default=str), now_ts, now_ts),
            )
            row = conn.execute("select * from monitor_notifications where id=?", (nid,)).fetchone()
            return _row_to_notification(row), "created"
    except sqlite3.IntegrityError:
        try:
            with db.connect() as conn:
                row = conn.execute(
                    "select * from monitor_notifications where dedupe_key=?", (key,)
                ).fetchone()
                return (_row_to_notification(row) if row else None), "duplicate"
        except Exception:
            return None, "duplicate"
    except Exception as exc:
        log.warning("monitor notification persist failed: %s", exc)
        return None, "error"


async def _broadcast_notification(record: dict[str, Any], state: str) -> None:
    if state != "created" or not record:
        return
    try:
        await events.broadcast({"type": "monitor.notification", "notification": record})
    except Exception:
        log.debug("monitor notification broadcast failed", exc_info=True)


def notify(
    *,
    dedupe_key: str,
    source: str,
    reason: str,
    message: str,
    priority: str = "normal",
    data: dict[str, Any] | None = None,
    ts: float | int | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Synchronous notification store (for sync callers/tests)."""
    return _persist_notification(
        dedupe_key=dedupe_key, source=source, reason=reason, message=message,
        priority=priority, data=data, ts=ts,
    )


async def notify_async(
    *,
    dedupe_key: str,
    source: str,
    reason: str,
    message: str,
    priority: str = "normal",
    data: dict[str, Any] | None = None,
    ts: float | int | None = None,
) -> tuple[dict[str, Any] | None, str]:
    record, state = _persist_notification(
        dedupe_key=dedupe_key, source=source, reason=reason, message=message,
        priority=priority, data=data, ts=ts,
    )
    await _broadcast_notification(record, state)
    if record is not None and state == "created":
        try:
            await maybe_execute_notification_automation(record)
        except Exception as exc:
            log.debug("approved notification automation failed: %s", exc)
    return record, state


async def notify_task_failure(rec: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """Event hook used when a background character task fails."""
    task_id = str(rec.get("id") or rec.get("task_id") or "")
    if not task_id:
        return None, "missing_key"
    name = str(rec.get("target_name") or rec.get("target_id") or "Background task")
    task_text = " ".join(str(rec.get("task") or rec.get("text") or "").split()).strip()
    detail = " ".join(str(rec.get("error") or rec.get("reply") or "").split()).strip()
    message = f"{name} task failed"
    if task_text:
        message += f": {task_text[:100]}"
    if detail:
        message += f" ({detail[:100]})"
    return await notify_async(
        dedupe_key=f"task:character:{task_id}",
        source="task",
        reason="Background task failed",
        message=message,
        priority="high",
        data={
            "task_id": task_id,
            "target_id": rec.get("target_id") or "",
            "target_name": name,
            "task": task_text[:300],
            "error": detail[:300],
        },
        ts=rec.get("finished_at") or None,
    )


# --------------------------------------------------------------------------- #
# deterministic checks
# --------------------------------------------------------------------------- #
def _parse_event_start(raw: Any, now_ts: float) -> tuple[float | None, str, bool]:
    """Return (start_ts, display_label, is_all_day) for a Google event start."""
    text = str(raw or "").strip()
    if not text:
        return None, "", False
    local_tz = datetime.fromtimestamp(now_ts).astimezone().tzinfo
    if len(text) == 10:
        try:
            day = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=local_tz)
        except ValueError:
            return None, text, True
        start_ts = day.timestamp()
        # All-day events "start" at midnight; surface them during their day.
        today = datetime.fromtimestamp(now_ts).date()
        if day.date() == today:
            start_ts = now_ts
        return start_ts, "all day", True
    iso = text.replace("Z", "+00:00") if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None, text, False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=local_tz)
    try:
        start_ts = dt.timestamp()
        label = dt.astimezone().strftime("%H:%M")
    except Exception:
        return None, text, False
    return start_ts, label, False


async def check_calendar(now_ts: float) -> dict[str, Any]:
    if not google.connected():
        return {"ok": True, "created": 0, "skipped": "not_connected"}
    settings = get_settings()
    lookahead_sec = int(settings["calendar_lookahead_min"]) * 60
    try:
        events = await google.list_upcoming_events(
            50,
            time_min=now_ts - 86400,
            time_max=now_ts + lookahead_sec,
        )
    except Exception as exc:
        return {"ok": False, "created": 0, "error": f"Calendar unavailable: {str(exc)[:180]}"}
    created = 0
    suppressed = 0
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        raw_start = ev.get("start") or ""
        start_ts, label, _all_day = _parse_event_start(raw_start, now_ts)
        if start_ts is None:
            continue
        if not (now_ts - 60 <= start_ts <= now_ts + lookahead_sec):
            continue
        summary = " ".join(str(ev.get("summary") or "(no title)").split()).strip() or "(no title)"
        location = str(ev.get("location") or "").strip()
        when = f"at {label}" if label and label != "all day" else label
        message = f"Upcoming calendar event {when}: {summary}"
        if location:
            message += f" ({location[:80]})"
        event_key = str(ev.get("id") or "|".join([summary, str(raw_start)]))
        record, state = await notify_async(
            dedupe_key=f"calendar:{event_key}:{raw_start}",
            source="calendar",
            reason="Calendar event starting soon",
            message=message,
            priority="normal",
            data={
                "event_id": ev.get("id") or "",
                "summary": summary,
                "start": raw_start,
                "end": ev.get("end") or "",
                "location": location,
                "link": ev.get("link") or "",
                "starts_in_min": max(0, int((start_ts - now_ts) // 60)),
            },
            ts=now_ts,
        )
        if state == "created":
            created += 1
        elif record is None:
            suppressed += 1
    return {"ok": True, "created": created, "suppressed": suppressed, "checked": len(events or [])}


async def check_intentions(now_ts: float) -> dict[str, Any]:
    try:
        with db.connect() as conn:
            rows = conn.execute(
                """select id, persona_id, text, due_at, created_at
                   from intentions
                   where status='open' and due_at is not null and due_at <= ?
                   order by due_at asc limit 50""",
                (int(now_ts),),
            ).fetchall()
    except Exception as exc:
        return {"ok": False, "created": 0, "error": f"Intentions unavailable: {str(exc)[:180]}"}
    created = 0
    suppressed = 0
    for row in rows:
        item = dict(row)
        due_at = int(item.get("due_at") or 0)
        text = " ".join(str(item.get("text") or "").split()).strip() or "Open follow-up"
        overdue_h = max(0, int((now_ts - due_at) // 3600))
        message = f"Overdue follow-up ({overdue_h}h overdue): {text[:140]}"
        record, state = await notify_async(
            dedupe_key=f"intention:{item.get('id')}:overdue:{due_at}",
            source="intentions",
            reason="Open intention is overdue",
            message=message,
            priority="normal",
            data={
                "intention_id": item.get("id"),
                "persona_id": item.get("persona_id") or "",
                "text": text[:300],
                "due_at": due_at,
                "overdue_hours": overdue_h,
            },
            ts=now_ts,
        )
        if state == "created":
            created += 1
        elif record is None:
            suppressed += 1
    return {"ok": True, "created": created, "suppressed": suppressed, "checked": len(rows)}


async def check_tasks(now_ts: float) -> dict[str, Any]:
    created = 0
    suppressed = 0
    checked = 0

    async def _emit(task_id: str, name: str, text: str, error: str, extra: dict[str, Any],
                    prefix: str = "task:orchestrator:") -> None:
        nonlocal created, suppressed, checked
        checked += 1
        message = f"Background task failed: {name}"
        if text:
            message += f" - {text[:100]}"
        if error:
            message += f" ({error[:100]})"
        record, state = await notify_async(
            dedupe_key=f"{prefix}{task_id}",
            source="task",
            reason="Background task failed",
            message=message,
            priority="high",
            data={"task_id": task_id, "name": name, "task": text[:300], "error": error[:300], **extra},
            ts=now_ts,
        )
        if state == "created":
            created += 1
        elif record is None:
            suppressed += 1

    # Persisted orchestrator tasks.
    try:
        with db.connect() as conn:
            if _has_table(conn, "orchestrator_tasks"):
                rows = conn.execute(
                    "select id, data from orchestrator_tasks order by updated_at desc limit 50"
                ).fetchall()
            else:
                rows = []
        for row in rows:
            try:
                payload = json.loads(row["data"] or "{}")
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            if str(payload.get("status") or "") != "failed":
                continue
            tid = str(payload.get("id") or row["id"])
            text = str(payload.get("text") or payload.get("original_text") or "").strip()
            err = str(payload.get("error") or payload.get("reply") or "").strip()
            await _emit(tid, str(payload.get("persona_id") or "orchestrator"), text, err,
                        {"kind": "orchestrator"})
    except Exception as exc:
        log.debug("task failure scan (orchestrator) failed: %s", exc)

    # In-memory character tasks (event hook normally catches these first).
    try:
        from . import agent as agent_mod
        for task in agent_mod.list_tasks(limit=40):
            if str(task.get("status") or "") != "failed":
                continue
            tid = str(task.get("id") or "")
            if not tid:
                continue
            checked += 1
            record, state = await notify_async(
                dedupe_key=f"task:character:{tid}",
                source="task",
                reason="Background task failed",
                message=f"{task.get('target_name') or 'Character'} task failed: {str(task.get('task') or '')[:100]}",
                priority="high",
                data={
                    "task_id": tid,
                    "target_id": task.get("target_id") or "",
                    "target_name": task.get("target_name") or "",
                    "task": str(task.get("task") or "")[:300],
                    "error": str(task.get("error") or task.get("reply") or "")[:300],
                    "kind": "character",
                },
                ts=now_ts,
            )
            if state == "created":
                created += 1
            elif record is None:
                suppressed += 1
    except Exception as exc:
        log.debug("task failure scan (character) failed: %s", exc)

    # Persisted background jobs (if the jobs table has been created).
    try:
        with db.connect() as conn:
            if _has_table(conn, "background_jobs"):
                rows = conn.execute(
                    """select id, name, last_status, last_error, last_run, updated_at
                       from background_jobs where last_status='failed'
                       order by coalesce(last_run, updated_at) desc limit 20"""
                ).fetchall()
            else:
                rows = []
        for row in rows:
            item = dict(row)
            checked += 1
            stamp = int(item.get("last_run") or item.get("updated_at") or 0)
            key_id = f"{item.get('id')}:{stamp}"
            await _emit(
                key_id,
                str(item.get("name") or item.get("id") or "job"),
                "",
                str(item.get("last_error") or ""),
                {"kind": "job", "job_id": item.get("id")},
                prefix="task:job:",
            )
    except Exception as exc:
        log.debug("task failure scan (jobs) failed: %s", exc)

    return {"ok": True, "created": created, "suppressed": suppressed, "checked": checked}


def _current_snapshot() -> dict[str, Any] | None:
    if _SNAPSHOT_PROVIDER is None:
        return None
    try:
        snap = _SNAPSHOT_PROVIDER()
        return snap if isinstance(snap, dict) else None
    except Exception as exc:
        log.debug("system snapshot provider failed: %s", exc)
        return None


async def check_system(now_ts: float) -> dict[str, Any]:
    snapshot = _current_snapshot()
    if not snapshot:
        return {"ok": True, "created": 0, "skipped": "no_snapshot"}
    created = 0
    suppressed = 0
    settings = get_settings()
    day = time.strftime("%Y-%m-%d", time.localtime(now_ts))

    battery = snapshot.get("battery")
    plugged = bool(snapshot.get("plugged"))
    if battery is not None:
        try:
            pct = float(battery)
        except (TypeError, ValueError):
            pct = None
        if pct is not None and pct <= float(settings["low_battery_pct"]) and not plugged:
            tier = int(pct // 10)
            record, state = await notify_async(
                dedupe_key=f"system:battery_low:{day}:{tier}",
                source="system",
                reason="Battery is running low",
                message=f"Battery is low at {int(round(pct))}% and not charging.",
                priority="normal",
                data={"battery": pct, "plugged": plugged,
                      "threshold": settings["low_battery_pct"]},
                ts=now_ts,
            )
            if state == "created":
                created += 1
            elif record is None:
                suppressed += 1

    disk_free = snapshot.get("disk_free_gb")
    if disk_free is not None:
        try:
            free_gb = float(disk_free)
        except (TypeError, ValueError):
            free_gb = None
        if free_gb is not None and free_gb <= float(settings["low_disk_gb"]):
            record, state = await notify_async(
                dedupe_key=f"system:disk_low:{day}",
                source="system",
                reason="Disk space is low",
                message=f"Low disk space: {free_gb:.1f} GB free.",
                priority="normal",
                data={"disk_free_gb": free_gb, "threshold": settings["low_disk_gb"]},
                ts=now_ts,
            )
            if state == "created":
                created += 1
            elif record is None:
                suppressed += 1

    return {"ok": True, "created": created, "suppressed": suppressed}


def _git(args: list[str], cwd: str, timeout: float = 12.0) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("GCM_INTERACTIVE", "never")
    return subprocess.run(
        ["git", "-C", cwd, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _inspect_project(path: str, do_fetch: bool = False) -> dict[str, Any]:
    """Deterministic snapshot of one local git project.

    When ``do_fetch`` is set, updates remote-tracking refs with a bounded,
    non-interactive ``git fetch`` before computing ahead/behind counts.
    Fetch failures are reported separately and never discard local state.
    """
    raw = os.path.expanduser(os.path.expandvars(str(path or "").strip().strip('"')))
    if not raw or not os.path.isdir(raw):
        return {"path": raw or str(path), "skipped": "missing"}
    try:
        top = _git(["rev-parse", "--show-toplevel"], raw)
    except FileNotFoundError:
        return {"path": raw, "error": "git executable not found", "git_missing": True}
    except subprocess.TimeoutExpired:
        return {"path": raw, "error": "git timed out"}
    if top.returncode != 0:
        return {"path": raw, "skipped": "not_git"}
    root = (top.stdout or "").strip() or os.path.abspath(raw)
    name = Path(root).name or root
    fetch_error = ""
    try:
        if do_fetch:
            remotes_proc = _git(["remote"], root)
            remotes = [r.strip() for r in (remotes_proc.stdout or "").splitlines() if r.strip()] \
                if remotes_proc.returncode == 0 else []
            if remotes:
                remote = "origin" if "origin" in remotes else remotes[0]
                try:
                    fetch_proc = _git(["fetch", "--quiet", "--prune", remote], root, timeout=20.0)
                    if fetch_proc.returncode != 0:
                        detail = " ".join(((fetch_proc.stderr or fetch_proc.stdout or "").split()))[:180]
                        fetch_error = detail or "git fetch failed"
                except subprocess.TimeoutExpired:
                    fetch_error = "git fetch timed out"
        branch_proc = _git(["rev-parse", "--abbrev-ref", "HEAD"], root)
        branch = (branch_proc.stdout or "").strip() if branch_proc.returncode == 0 else ""
        status_proc = _git(["status", "--porcelain", "--untracked-files=normal"], root)
        lines = [ln for ln in (status_proc.stdout or "").splitlines() if ln.strip()]
        conflicts = [ln for ln in lines if ln[:2] in _UNMERGED_STATUS]
        head_proc = _git(["rev-parse", "--short", "HEAD"], root)
        head = (head_proc.stdout or "").strip() if head_proc.returncode == 0 else ""
        upstream = ""
        upstream_head = ""
        ahead = 0
        behind = 0
        up_proc = _git(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], root)
        if up_proc.returncode == 0:
            upstream = (up_proc.stdout or "").strip()
            counts_proc = _git(["rev-list", "--left-right", "--count", "@{u}...HEAD"], root)
            if counts_proc.returncode == 0:
                parts = (counts_proc.stdout or "").split()
                if len(parts) >= 2:
                    try:
                        behind = max(0, int(parts[0]))
                        ahead = max(0, int(parts[1]))
                    except ValueError:
                        behind, ahead = 0, 0
            up_head_proc = _git(["rev-parse", "--short", "@{u}"], root)
            if up_head_proc.returncode == 0:
                upstream_head = (up_head_proc.stdout or "").strip()
    except subprocess.TimeoutExpired:
        return {"path": raw, "error": "git timed out"}
    except FileNotFoundError:
        return {"path": raw, "error": "git executable not found", "git_missing": True}
    files = []
    for ln in lines[:8]:
        files.append(ln[3:].strip() if len(ln) > 3 else ln.strip())
    return {
        "path": root,
        "name": name,
        "branch": branch or "HEAD",
        "head": head,
        "dirty_count": len(lines),
        "conflicts": len(conflicts),
        "conflict_files": [ln[3:].strip() for ln in conflicts[:5]],
        "ahead": ahead,
        "behind": behind,
        "upstream": upstream,
        "upstream_head": upstream_head,
        "fetch_error": fetch_error,
        "files": files,
    }


async def check_projects(now_ts: float) -> dict[str, Any]:
    paths = project_paths()
    if not paths:
        return {"ok": True, "created": 0, "suppressed": 0, "checked": 0, "skipped": "no_projects"}
    settings = get_settings()
    fetch_enabled = bool(settings["git_fetch"])
    fetch_interval = int(settings["git_fetch_interval_seconds"])
    jobs: list[tuple[str, bool, str]] = []
    for p in paths:
        state_key = "git_fetch:" + os.path.normcase(os.path.abspath(os.path.expanduser(p)))
        do_fetch = False
        if fetch_enabled:
            prev = _state_get(state_key, {}) or {}
            last = int(prev.get("ts") or 0) if isinstance(prev, dict) else 0
            do_fetch = (now_ts - last) >= fetch_interval
        jobs.append((p, do_fetch, state_key))
    try:
        inspected = await asyncio.gather(
            *(asyncio.to_thread(_inspect_project, p, do_fetch) for p, do_fetch, _key in jobs)
        )
    except Exception as exc:
        return {"ok": False, "created": 0, "error": f"Project check unavailable: {str(exc)[:180]}"}
    fetch_failed = 0
    for (path, do_fetch, state_key), item in zip(jobs, inspected):
        if do_fetch and not item.get("skipped") and not item.get("error"):
            fetch_error = str(item.get("fetch_error") or "")
            if fetch_error:
                fetch_failed += 1
            _state_set(state_key, {
                "ts": int(now_ts),
                "ok": not bool(fetch_error),
                "error": fetch_error[:200],
            })
    if inspected and all(item.get("git_missing") for item in inspected):
        return {"ok": False, "created": 0, "error": "Project check unavailable: git executable not found"}
    created = 0
    suppressed = 0
    checked = 0
    skipped = 0
    day = time.strftime("%Y-%m-%d", time.localtime(now_ts))
    for item in inspected:
        if item.get("skipped") or item.get("error"):
            skipped += 1
            continue
        checked += 1
        root = str(item["path"])
        name = str(item["name"])
        branch = str(item.get("branch") or "HEAD")
        head = str(item.get("head") or "")
        upstream = str(item.get("upstream") or "")
        upstream_head = str(item.get("upstream_head") or "")
        base_key = f"project:{root.lower()}"

        async def _emit(kind: str, priority: str, reason: str, message: str,
                        data_extra: dict[str, Any], key_suffix: str) -> None:
            nonlocal created, suppressed
            record, state = await notify_async(
                dedupe_key=f"{base_key}:{kind}:{key_suffix}",
                source="project",
                reason=reason,
                message=message,
                priority=priority,
                data={
                    "project": name,
                    "path": root,
                    "branch": branch,
                    "head": head,
                    **data_extra,
                },
                ts=now_ts,
            )
            if state == "created":
                created += 1
            elif record is None:
                suppressed += 1

        conflicts = int(item.get("conflicts") or 0)
        dirty = int(item.get("dirty_count") or 0)
        ahead = int(item.get("ahead") or 0)
        behind = int(item.get("behind") or 0)
        if conflicts > 0:
            await _emit(
                "conflict", "high", "Project has unresolved merge conflicts",
                f"Project {name} has {conflicts} unresolved conflict file(s) on {branch}.",
                {"conflicts": conflicts, "conflict_files": item.get("conflict_files") or [],
                 "dirty_count": dirty},
                day,
            )
        elif dirty > 0:
            noun = "change" if dirty == 1 else "changes"
            await _emit(
                "dirty", "normal", "Project has uncommitted changes",
                f"Project {name} has {dirty} uncommitted {noun} on {branch}.",
                {"dirty_count": dirty, "files": item.get("files") or []},
                day,
            )
        if ahead > 0:
            noun = "commit" if ahead == 1 else "commits"
            message = f"Project {name} has {ahead} unpushed {noun} on {branch} ({head})"
            if behind > 0 and upstream:
                behind_noun = "commit" if behind == 1 else "commits"
                message += f" and is {behind} {behind_noun} behind {upstream}"
            await _emit(
                "unpushed", "normal", "Project has unpushed commits",
                message + ".",
                {"ahead": ahead, "behind": behind, "upstream": upstream,
                 "upstream_head": upstream_head},
                f"{branch}:{head}:{ahead}:{behind}",
            )
        if behind > 0 and upstream:
            noun = "commit" if behind == 1 else "commits"
            await _emit(
                "behind", "normal", "Project is behind its upstream",
                f"Project {name} is {behind} {noun} behind {upstream} on {branch}.",
                {"behind": behind, "upstream": upstream, "upstream_head": upstream_head,
                 "ahead": ahead},
                f"{branch}:{day}",
            )
    return {
        "ok": True, "created": created, "suppressed": suppressed,
        "checked": checked, "skipped_count": skipped, "fetch_failed": fetch_failed,
    }


GITHUB_API = "https://api.github.com"


async def _github_api_get(token: str, path: str, params: dict[str, Any] | None = None) -> Any:
    import httpx
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "PIXI-proactive-monitor",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get(GITHUB_API + path, params=params or {}, headers=headers)
        if r.status_code >= 400:
            detail = " ".join((r.text or "").split())[:160]
            raise RuntimeError(f"GitHub API {r.status_code}: {detail}")
        return r.json()


def _github_ts(raw: Any) -> float:
    text = str(raw or "").strip()
    if not text:
        return 0.0
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


async def check_github(now_ts: float) -> dict[str, Any]:
    repos = github_repos(include_detected=True)
    if not repos:
        return {"ok": True, "created": 0, "suppressed": 0, "checked": 0, "skipped": "no_repos"}
    token = github_token()
    if not token:
        return {"ok": True, "created": 0, "suppressed": 0, "checked": 0, "skipped": "not_configured"}
    try:
        user = await _github_api_get(token, "/user")
    except Exception as exc:
        return {"ok": False, "created": 0, "error": f"GitHub unavailable: {str(exc)[:180]}"}
    login = str((user or {}).get("login") or "").strip()
    if not login:
        return {"ok": False, "created": 0, "error": "GitHub unavailable: no authenticated user returned"}
    settings = get_settings()
    since = now_ts - int(settings["github_lookback_hours"]) * 3600
    created = 0
    suppressed = 0
    checked = 0
    errors: list[str] = []

    async def _emit(repo: str, kind: str, dedupe_suffix: str, reason: str, message: str,
                    priority: str, data: dict[str, Any]) -> None:
        nonlocal created, suppressed, checked
        checked += 1
        record, state = await notify_async(
            dedupe_key=f"github:{repo.lower()}:{dedupe_suffix}",
            source="github",
            reason=reason,
            message=message,
            priority=priority,
            data={"repo": repo, "kind": kind, **data},
            ts=now_ts,
        )
        if state == "created":
            created += 1
        elif record is None:
            suppressed += 1

    for repo in repos:
        parts = repo.split("/", 1)
        if len(parts) != 2:
            continue
        owner, name = parts
        base = f"/repos/{owner}/{name}"

        # Open issues assigned to the connected GitHub user.
        try:
            issues = await _github_api_get(
                token, f"{base}/issues",
                {"state": "open", "assignee": login, "per_page": 20},
            )
        except Exception as exc:
            errors.append(f"{repo}: {str(exc)[:100]}")
            issues = []
        for item in issues or []:
            if not isinstance(item, dict) or item.get("pull_request"):
                continue
            number = item.get("number")
            if number is None:
                continue
            title = " ".join(str(item.get("title") or "").split())[:120] or "(no title)"
            updated = str(item.get("updated_at") or item.get("created_at") or "")
            url = str(item.get("html_url") or f"https://github.com/{repo}/issues/{number}")
            await _emit(
                repo, "issue", f"issue:{number}:{item.get('created_at') or updated}",
                "GitHub issue assigned to you",
                f"GitHub issue #{number} in {repo}: {title}",
                "normal",
                {"number": number, "title": title, "url": url, "updated_at": updated},
            )

        # Pull requests waiting for the connected user's review.
        try:
            pulls = await _github_api_get(
                token, f"{base}/pulls", {"state": "open", "per_page": 30},
            )
        except Exception as exc:
            errors.append(f"{repo}: {str(exc)[:100]}")
            pulls = []
        for pr in pulls or []:
            if not isinstance(pr, dict):
                continue
            reviewers = {
                str(r.get("login") or "").lower()
                for r in (pr.get("requested_reviewers") or [])
                if isinstance(r, dict)
            }
            if login.lower() not in reviewers:
                continue
            number = pr.get("number")
            if number is None:
                continue
            title = " ".join(str(pr.get("title") or "").split())[:120] or "(no title)"
            head_sha = str((pr.get("head") or {}).get("sha") or "")
            updated = str(pr.get("updated_at") or "")
            url = str(pr.get("html_url") or f"https://github.com/{repo}/pull/{number}")
            await _emit(
                repo, "pull", f"pull:{number}:{head_sha or updated}",
                "GitHub review requested",
                f"GitHub PR #{number} review requested in {repo}: {title}",
                "normal",
                {"number": number, "title": title, "url": url,
                 "head_sha": head_sha, "updated_at": updated},
            )

        # Recent failed GitHub Actions workflow runs.
        try:
            runs_payload = await _github_api_get(
                token, f"{base}/actions/runs", {"status": "failure", "per_page": 10},
            )
        except Exception as exc:
            errors.append(f"{repo}: {str(exc)[:100]}")
            runs_payload = {}
        runs = runs_payload.get("workflow_runs") if isinstance(runs_payload, dict) else runs_payload
        for run in runs or []:
            if not isinstance(run, dict):
                continue
            run_id = run.get("id")
            if run_id is None:
                continue
            conclusion = str(run.get("conclusion") or "failure")
            if conclusion not in ("failure", "timed_out", "startup_failure"):
                continue
            created_ts = _github_ts(run.get("created_at") or run.get("updated_at"))
            if created_ts and created_ts < since:
                continue
            wf_name = " ".join(str(run.get("name") or "workflow").split())[:100]
            branch = str(run.get("head_branch") or "").strip()
            attempt = run.get("run_attempt") or 1
            url = str(run.get("html_url") or f"https://github.com/{repo}/actions/runs/{run_id}")
            message = f"GitHub workflow failed in {repo}: {wf_name}"
            if branch:
                message += f" on {branch}"
            await _emit(
                repo, "workflow", f"workflow:{run_id}:{attempt}",
                "GitHub Actions workflow failed",
                message,
                "high",
                {"run_id": run_id, "title": wf_name, "url": url,
                 "branch": branch, "conclusion": conclusion},
            )

    result: dict[str, Any] = {
        "ok": not errors,
        "created": created,
        "suppressed": suppressed,
        "checked": checked,
        "repos": len(repos),
    }
    if errors:
        result["error"] = f"GitHub unavailable: {'; '.join(errors)[:200]}"
    return result


_CHECKS = [
    ("calendar", check_calendar),
    ("intentions", check_intentions),
    ("tasks", check_tasks),
    ("system", check_system),
    ("projects", check_projects),
    ("github", check_github),
]
CHECK_NAMES = tuple(name for name, _fn in _CHECKS)


def set_snapshot_provider(provider: Callable[[], dict[str, Any] | None] | None) -> None:
    global _SNAPSHOT_PROVIDER
    _SNAPSHOT_PROVIDER = provider


# --------------------------------------------------------------------------- #
# runner / service lifecycle
# --------------------------------------------------------------------------- #
def _record_check_result(name: str, result: dict[str, Any], now_ts: float) -> None:
    prev = _state_get(f"check:{name}", {}) or {}
    prev_failures = int(prev.get("failure_count") or 0) if isinstance(prev, dict) else 0
    ok = bool(result.get("ok", True))
    entry = {
        "last_run": int(now_ts),
        "last_ok": ok,
        "last_error": "" if ok else str(result.get("error") or "check failed")[:240],
        "failure_count": 0 if ok else prev_failures + 1,
        "last_created": int(result.get("created") or 0),
        "last_skipped": str(result.get("skipped") or ""),
    }
    _state_set(f"check:{name}", entry)


async def run_once(
    *,
    now: float | None = None,
    checks: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Run deterministic checks once. Safe to call manually or from tests."""
    now_ts = float(now) if now is not None else time.time()
    if not is_enabled():
        return {"ok": True, "enabled": False, "checks": {}, "created": 0, "suppressed": 0, "ts": int(now_ts)}
    wanted = set(checks) if checks else None
    results: dict[str, Any] = {}
    total_created = 0
    total_suppressed = 0
    for name, fn in _CHECKS:
        if wanted is not None and name not in wanted:
            continue
        try:
            result = await fn(now_ts)
            if not isinstance(result, dict):
                result = {"ok": True}
        except Exception as exc:
            log.warning("monitor check %s failed: %s", name, exc)
            result = {"ok": False, "error": str(exc)[:240]}
        result.setdefault("ok", True)
        result["ok"] = bool(result.get("ok", True))
        _record_check_result(name, result, now_ts)
        results[name] = result
        total_created += int(result.get("created") or 0)
        total_suppressed += int(result.get("suppressed") or 0)
    _state_set("last_run", {"ts": int(now_ts), "created": total_created,
                            "suppressed": total_suppressed,
                            "checks": sorted(results.keys())})
    return {
        "ok": all(bool(r.get("ok")) for r in results.values()) if results else True,
        "enabled": True,
        "checks": results,
        "created": total_created,
        "suppressed": total_suppressed,
        "ts": int(now_ts),
    }


def status() -> dict[str, Any]:
    settings = get_settings()
    last = _state_get("last_run", {}) or {}
    checks: dict[str, Any] = {}
    for name in CHECK_NAMES:
        entry = _state_get(f"check:{name}", {}) or {}
        checks[name] = entry if isinstance(entry, dict) else {}
    return {
        "ok": True,
        "enabled": bool(settings["enabled"]),
        "running": _SERVICE.is_running(),
        "interval_seconds": settings["interval_seconds"],
        "calendar_lookahead_min": settings["calendar_lookahead_min"],
        "quiet_hours": {
            "start": settings["quiet_start"],
            "end": settings["quiet_end"],
            "active": in_quiet_hours(settings=settings),
        },
        "autonomy_level": settings["autonomy_level"],
        "autonomy_mode": settings["autonomy_mode"],
        "autonomy": {str(k): v for k, v in AUTONOMY_MODES.items()},
        "approved_actions": approved_automations(),
        "available_actions": {
            k: {"label": v.get("label", k), "tool": v.get("tool", "")}
            for k, v in AUTOMATION_ACTIONS.items()
        },
        "project_paths": settings["project_paths"],
        "git_fetch": settings["git_fetch"],
        "git_fetch_interval_seconds": settings["git_fetch_interval_seconds"],
        "github_repos": settings["github_repos"],
        "github_configured": settings["github_configured"],
        "last_run": last if isinstance(last, dict) else {},
        "checks": checks,
        "pending_notifications": pending_count(),
    }


class MonitorService:
    """Owns the periodic loop and stops cleanly on PIXI shutdown."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None
        self._wake_event: asyncio.Event | None = None

    def is_running(self) -> bool:
        return bool(self._task and not self._task.done())

    async def _loop(self) -> None:
        while True:
            if self._stop_event and self._stop_event.is_set():
                break
            try:
                await run_once()
            except asyncio.CancelledError:
                break
            except Exception:
                log.exception("monitor loop run failed")
            settings = get_settings()
            timeout = max(5, int(settings["interval_seconds"]))
            stop_waiter = asyncio.create_task(self._stop_event.wait())
            wake_waiter = asyncio.create_task(self._wake_event.wait())
            try:
                done, pending = await asyncio.wait(
                    {stop_waiter, wake_waiter},
                    timeout=timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                for task in pending:
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):
                        pass
            except asyncio.CancelledError:
                stop_waiter.cancel()
                wake_waiter.cancel()
                break
            if self._stop_event.is_set():
                break
            if self._wake_event.is_set():
                self._wake_event.clear()

    async def start(self) -> bool:
        if self.is_running():
            return False
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()
        # Small initial delay so startup finishes before the first sweep.
        self._task = asyncio.create_task(self._loop())
        return True

    async def stop(self) -> bool:
        task = self._task
        self._task = None
        if self._stop_event:
            self._stop_event.set()
        if self._wake_event:
            self._wake_event.set()
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._stop_event = None
        self._wake_event = None
        return True

    def wake(self) -> None:
        if self._wake_event:
            self._wake_event.set()


_SERVICE = MonitorService()


async def start() -> bool:
    return await _SERVICE.start()


async def stop() -> bool:
    return await _SERVICE.stop()


def is_running() -> bool:
    return _SERVICE.is_running()


def wake() -> None:
    _SERVICE.wake()


# --------------------------------------------------------------------------- #
# startup briefing helper (deterministic, no LLM)
# --------------------------------------------------------------------------- #
def briefing_line(limit: int = 3) -> tuple[str, list[dict[str, Any]]]:
    items = list_notifications(status="pending", limit=limit)
    if not items:
        return "", []
    if len(items) == 1:
        return f"One proactive notice: {items[0]['message']}", items
    return f"{len(items)} proactive notices, starting with: {items[0]['message']}", items
