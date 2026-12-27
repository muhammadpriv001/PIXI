"""Engagement records: proposal, approval, scope fingerprinting and persistence.

Hard boundary: an engagement can only execute after an explicit operator
approval bound to the exact scope fingerprint.  Changing targets, mode,
instruction or objective invalidates any previous approval.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

from . import paths

MODE_REDTEAM = "redteam"
MODE_MAKER = "maker"
MODES = (MODE_REDTEAM, MODE_MAKER)
SCAN_MODES = ("standard", "deep", "quick", "recon")

_STATUSES = (
    "awaiting_approval", "approved", "rejected", "queued", "running",
    "done", "failed", "cancelled",
)
_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
# Targets are network assets (URLs, hosts, CIDRs, globs, repo remotes) - never
# local filesystem paths.  Local paths would expose the host/PIXI sources.
_LOCAL_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|/|\\\\)")


def valid_label(name: str) -> bool:
    return bool(_LABEL_RE.match(str(name or ""))) and ".." not in str(name)


def _now() -> float:
    return round(time.time(), 3)


def _record_path(eid: str) -> Path:
    paths.ensure_dirs()
    return paths.safe_join(paths.engagements_dir(), f"{eid}.json")


def _normalize_list(values: Any) -> list[str]:
    if isinstance(values, str):
        values = re.split(r"[\n,]+", values)
    out: list[str] = []
    for v in values or []:
        s = str(v or "").strip()
        if s and s not in out:
            out.append(s)
    return out


def validate_targets(targets: Any) -> list[str]:
    items = _normalize_list(targets)
    for t in items:
        if _LOCAL_PATH_RE.match(t):
            raise ValueError(
                f"target {t!r} looks like a local filesystem path; engagements only "
                "scope network assets and never the host or PIXI sources"
            )
        if len(t) > 512 or any(ord(c) < 32 for c in t):
            raise ValueError(f"invalid target {t!r}")
    return items


def scope_fingerprint(record: dict[str, Any]) -> str:
    """Stable hash of everything that defines what the operator approved."""
    basis = {
        "id": record.get("id") or "",
        "mode": record.get("mode") or "",
        "title": record.get("title") or "",
        "targets": sorted(_normalize_list(record.get("targets"))),
        "out_of_scope": sorted(_normalize_list(record.get("out_of_scope"))),
        "instruction": str(record.get("instruction") or "").strip(),
        "goal": str(record.get("goal") or "").strip(),
        "deliverable": str(record.get("deliverable") or "").strip(),
        "scan_mode": record.get("scan_mode") or "",
    }
    raw = json.dumps(basis, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def new_id() -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    return f"pixi-{stamp}-{uuid.uuid4().hex[:6]}"


def load_record(eid: str) -> dict[str, Any] | None:
    if not valid_label(eid):
        return None
    p = _record_path(eid)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def save_record(record: dict[str, Any]) -> dict[str, Any]:
    eid = str(record.get("id") or "")
    if not valid_label(eid):
        raise ValueError(f"invalid engagement id {eid!r}")
    record["updated_at"] = _now()
    p = _record_path(eid)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, p)
    return record


def list_records(limit: int = 50, status: str = "", mode: str = "") -> list[dict[str, Any]]:
    paths.ensure_dirs()
    out: list[dict[str, Any]] = []
    for p in paths.engagements_dir().glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        if status and data.get("status") != status:
            continue
        if mode and data.get("mode") != mode:
            continue
        out.append(data)
    out.sort(key=lambda r: float(r.get("updated_at") or r.get("created_at") or 0), reverse=True)
    return out[: max(1, min(int(limit or 50), 200))]


def public_view(record: dict[str, Any], include_transcript: bool = False) -> dict[str, Any]:
    """Trim internal fields for API responses."""
    out = dict(record)
    out.setdefault("progress", [])
    out.setdefault("approval", {})
    if not include_transcript:
        out.pop("_transcript", None)
    return out


def _base_record(mode: str, title: str, instruction: str, **extra: Any) -> dict[str, Any]:
    now = _now()
    eid = extra.pop("id", None) or new_id()
    if not valid_label(eid):
        raise ValueError("invalid engagement id")
    rec: dict[str, Any] = {
        "id": eid,
        "mode": mode,
        "title": (title or "").strip()[:200] or f"{mode} engagement",
        "instruction": (instruction or "").strip(),
        "status": "awaiting_approval",
        "approval": {},
        "scope_fingerprint": "",
        "targets": [],
        "out_of_scope": [],
        "scan_mode": "standard",
        "assistant": "decepticon",
        "thread_id": "",
        "run_id": "",
        "workspace_path": "",
        "host_workspace": "",
        "progress": [],
        "findings": {},
        "report": {},
        "last_error": "",
        "created_at": now,
        "updated_at": now,
        "started_at": 0,
        "finished_at": 0,
        "requested_by": str(extra.pop("requested_by", "") or ""),
    }
    rec.update(extra)
    rec["scope_fingerprint"] = scope_fingerprint(rec)
    return rec


def _progress(rec: dict[str, Any], text: str) -> None:
    text = (text or "").strip()
    if not text:
        return
    prog = rec.setdefault("progress", [])
    if prog and prog[-1].get("text") == text:
        return
    prog.append({"at": _now(), "text": text[:400]})
    if len(prog) > 120:
        del prog[:-120]


def propose_redteam(*, title: str, targets: Any, instruction: str,
                    out_of_scope: Any = None, scan_mode: str = "standard",
                    requested_by: str = "") -> dict[str, Any]:
    tlist = validate_targets(targets)
    if not tlist:
        raise ValueError("a red-team engagement needs at least one in-scope target")
    instr = (instruction or "").strip()
    if not instr:
        raise ValueError("describe the goal / rules of engagement (instruction) so the operator knows what they approve")
    smode = (scan_mode or "standard").strip().lower()
    if smode not in SCAN_MODES:
        smode = "standard"
    oos = validate_targets(out_of_scope)
    rec = _base_record(
        MODE_REDTEAM, title, instr,
        targets=tlist, out_of_scope=oos, scan_mode=smode,
        requested_by=requested_by,
    )
    _progress(rec, "Proposed - waiting for explicit operator approval.")
    return save_record(rec)


def propose_maker(*, title: str, goal: str, deliverable: str = "",
                  requested_by: str = "operator") -> dict[str, Any]:
    goal = (goal or "").strip()
    if not goal:
        raise ValueError("a maker project needs a goal")
    rec = _base_record(
        MODE_MAKER, title, goal,
        goal=goal, deliverable=(deliverable or "").strip(),
        requested_by=requested_by,
    )
    _progress(rec, "Maker project proposed - waiting for explicit operator approval.")
    return save_record(rec)


def approve(eid: str, *, operator: str = "operator", note: str = "",
            approve_run: bool = True) -> dict[str, Any]:
    rec = load_record(eid)
    if not rec:
        return {"ok": False, "error": "engagement not found"}
    if rec.get("status") != "awaiting_approval":
        return {"ok": False, "error": f"engagement is {rec.get('status')}, not awaiting approval"}
    fp = scope_fingerprint(rec)
    if approve_run:
        rec["status"] = "approved"
        rec["approval"] = {
            "approved": True, "by": (operator or "operator").strip()[:120],
            "at": _now(), "note": (note or "").strip()[:500], "fingerprint": fp,
        }
        rec["scope_fingerprint"] = fp
        _progress(rec, f"Approved by {rec['approval']['by']}.")
    else:
        rec["status"] = "rejected"
        rec["approval"] = {
            "approved": False, "by": (operator or "operator").strip()[:120],
            "at": _now(), "note": (note or "").strip()[:500], "fingerprint": fp,
        }
        _progress(rec, f"Rejected by {rec['approval']['by']}.")
    save_record(rec)
    return {"ok": True, "engagement": public_view(rec)}


def approval_valid(rec: dict[str, Any]) -> bool:
    ap = rec.get("approval") or {}
    return bool(
        rec.get("status") in ("approved", "queued", "running")
        and ap.get("approved") is True
        and ap.get("fingerprint") == scope_fingerprint(rec)
        and rec.get("scope_fingerprint") == scope_fingerprint(rec)
    )


def set_status(rec: dict[str, Any], status: str, *, progress: str = "",
               error: str = "") -> dict[str, Any]:
    if status not in _STATUSES:
        raise ValueError(f"invalid status {status!r}")
    rec["status"] = status
    if error:
        rec["last_error"] = error[:1000]
    if status in ("done", "failed", "cancelled"):
        rec["finished_at"] = _now()
    if progress:
        _progress(rec, progress)
    return save_record(rec)
