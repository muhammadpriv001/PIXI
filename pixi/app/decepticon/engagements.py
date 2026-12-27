"""Engagement lifecycle: propose -> operator approval -> execute -> report.

Nothing in this module starts an execution on proposal.  ``execute_engagement``
refuses any record whose approval is missing or whose scope fingerprint no
longer matches what the operator approved.
"""
from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from .. import db
from . import findings as findings_mod
from . import paths, runtime, store
from .client import DecepticonService

ProgressCb = Callable[[str], Awaitable[None] | None]
CancelCb = Callable[[], bool]
MakerRunner = Callable[[dict[str, Any], ProgressCb, CancelCb], Awaitable[dict[str, Any]]]

_TERMINAL_FAIL = {"error", "failed", "timeout", "cancelled", "canceled", "interrupted"}
_TERMINAL_OK = {"success", "done", "completed"}


def _log(kind: str, detail: dict[str, Any]) -> None:
    try:
        db.log_event(kind, detail)
    except Exception:
        pass


async def _emit(cb: ProgressCb | None, text: str) -> None:
    if cb is None or not text:
        return
    try:
        res = cb(text)
        if asyncio.iscoroutine(res):
            await res
    except Exception:
        pass


def propose_redteam(*, title: str, targets: Any, instruction: str,
                    out_of_scope: Any = None, scan_mode: str = "standard",
                    requested_by: str = "") -> dict[str, Any]:
    try:
        rec = store.propose_redteam(
            title=title, targets=targets, instruction=instruction,
            out_of_scope=out_of_scope, scan_mode=scan_mode, requested_by=requested_by,
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    _log("decepticon.engagement.proposed", {
        "id": rec["id"], "mode": rec["mode"], "targets": rec["targets"],
        "requested_by": requested_by,
    })
    return {"ok": True, "engagement": store.public_view(rec)}


def propose_maker(*, title: str, goal: str, deliverable: str = "",
                  requested_by: str = "operator") -> dict[str, Any]:
    try:
        rec = store.propose_maker(title=title, goal=goal, deliverable=deliverable,
                                  requested_by=requested_by)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    _log("decepticon.maker.proposed", {"id": rec["id"], "title": rec["title"]})
    return {"ok": True, "engagement": store.public_view(rec)}


def approve(eid: str, *, operator: str = "operator", note: str = "",
            approve_run: bool = True) -> dict[str, Any]:
    res = store.approve(eid, operator=operator, note=note, approve_run=approve_run)
    if res.get("ok"):
        _log("decepticon.engagement.approved" if approve_run else "decepticon.engagement.rejected", {
            "id": eid, "operator": operator, "note": note[:200],
        })
    return res


def record_progress(rec: dict[str, Any], text: str) -> dict[str, Any]:
    """Append a progress line and persist the record."""
    text = (text or "").strip()
    if not text:
        return rec
    prog = rec.setdefault("progress", [])
    if not prog or prog[-1].get("text") != text:
        prog.append({"at": store._now(), "text": text[:400]})
        if len(prog) > 120:
            del prog[:-120]
    return store.save_record(rec)


def latest_progress(rec: dict[str, Any]) -> str:
    prog = rec.get("progress") or []
    last = prog[-1] if prog else {}
    return str(last.get("text") or "")


async def cancel_engagement(eid: str, reason: str = "Cancelled by operator.",
                            service: DecepticonService | None = None) -> dict[str, Any]:
    rec = store.load_record(eid)
    if not rec:
        return {"ok": False, "error": "engagement not found"}
    if rec.get("status") in ("done", "failed", "cancelled", "rejected"):
        return {"ok": True, "engagement": store.public_view(rec)}
    cancel_res: dict[str, Any] = {"ok": True}
    if rec.get("mode") == store.MODE_REDTEAM and rec.get("thread_id"):
        svc = service or DecepticonService()
        cancel_res = await svc.cancel(rec)
    store.set_status(rec, "cancelled", progress=reason, error=reason)
    _log("decepticon.engagement.cancelled", {"id": eid, "reason": reason})
    return {"ok": True, "engagement": store.public_view(rec), "cancel": cancel_res}


def _poll_interval() -> float:
    try:
        return max(0.05, float(os.environ.get("PIXI_DECEPTICON_POLL_SECONDS") or "10"))
    except ValueError:
        return 10.0


def _max_seconds() -> float:
    try:
        return max(60.0, float(os.environ.get("PIXI_DECEPTICON_MAX_HOURS") or "8") * 3600.0)
    except ValueError:
        return 8 * 3600.0


async def execute_engagement(eid: str, *, on_progress: ProgressCb | None = None,
                             is_cancelled: CancelCb | None = None,
                             maker_runner: MakerRunner | None = None,
                             service: DecepticonService | None = None) -> dict[str, Any]:
    """Run an approved engagement to completion, reporting periodic progress.

    Red-team engagements are dispatched to the isolated Decepticon stack; maker
    projects run through ``maker_runner`` (PIXI's internet-enabled worker).
    """
    rec = store.load_record(eid)
    if not rec:
        return {"ok": False, "error": "engagement not found", "reply": "I couldn't find that engagement."}
    if not store.approval_valid(rec):
        msg = "This engagement is not approved (or its scope changed after approval). Operator approval is required."
        return {"ok": False, "error": msg, "reply": msg, "engagement": store.public_view(rec)}

    cancelled = is_cancelled or (lambda: False)
    if rec.get("mode") == store.MODE_MAKER:
        return await _execute_maker(rec, on_progress, cancelled, maker_runner)
    return await _execute_redteam(rec, on_progress, cancelled, service)


async def _ensure_stack(on_progress: ProgressCb | None) -> dict[str, Any]:
    """Per-engagement lazy startup of the approved Docker stack."""
    st = await asyncio.to_thread(runtime.status)
    if st.get("stack_up"):
        return {"ok": True, "already_up": True}
    if not st.get("docker_available"):
        return {"ok": False, "error": st.get("hint") or "Docker is unavailable."}
    await _emit(on_progress, "Starting the isolated Decepticon Docker stack...")
    return await runtime.up_async(update=False)


async def _execute_redteam(rec: dict[str, Any], on_progress: ProgressCb | None,
                           cancelled: CancelCb, service: DecepticonService | None) -> dict[str, Any]:
    eid = str(rec["id"])
    svc = service or DecepticonService()
    rec["started_at"] = rec.get("started_at") or store._now()
    rec["host_workspace"] = str(paths.workspace_root() / eid)
    store.set_status(rec, "running", progress="Dispatching engagement to the Decepticon sandbox...")
    await _emit(on_progress, "Dispatching engagement to the isolated Decepticon sandbox...")
    _log("decepticon.engagement.starting", {"id": eid, "targets": rec.get("targets")})

    if service is None:
        stacked = await _ensure_stack(on_progress)
        if not stacked.get("ok"):
            err = str(stacked.get("error") or "Decepticon stack is not ready")
            store.set_status(rec, "failed", progress=f"Stack unavailable: {err[:300]}", error=err)
            return {"ok": False, "error": err,
                    "reply": f"The Decepticon stack isn't ready: {err[:400]}",
                    "engagement": store.public_view(rec)}
    started = await svc.start(rec)
    if not started.get("ok"):
        err = str(started.get("error") or "failed to start Decepticon engagement")
        store.set_status(rec, "failed", progress=f"Could not start: {err[:300]}", error=err)
        _log("decepticon.engagement.start_failed", {"id": eid, "error": err[:400]})
        return {"ok": False, "error": err, "reply": f"The engagement couldn't start: {err[:400]}",
                "engagement": store.public_view(rec)}
    rec["thread_id"] = started.get("thread_id") or ""
    rec["run_id"] = started.get("run_id") or ""
    rec["workspace_path"] = started.get("workspace_path") or ""
    rec["assistant"] = started.get("assistant") or rec.get("assistant") or "decepticon"
    store.set_status(rec, "running", progress=f"Queued in Decepticon (thread {rec['thread_id']}).")
    await _emit(on_progress, f"Decepticon is running the engagement (thread {rec['thread_id']}).")

    interval = _poll_interval()
    deadline = time.time() + _max_seconds()
    last_note = ""
    final_run_status = "unknown"
    last_tail: list[str] = []
    while True:
        if cancelled():
            await svc.cancel(rec)
            store.set_status(rec, "cancelled", progress="Cancelled by operator.")
            return {"ok": False, "error": "cancelled", "reply": "Engagement cancelled.",
                    "engagement": store.public_view(rec)}
        try:
            current = store.load_record(eid)
        except Exception:
            current = None
        if current and current.get("status") == "cancelled":
            await svc.cancel(rec)
            return {"ok": False, "error": "cancelled",
                    "reply": "Engagement cancelled.",
                    "engagement": store.public_view(current)}
        if time.time() > deadline:
            await svc.cancel(rec)
            err = "engagement exceeded the maximum allowed duration and was cancelled"
            store.set_status(rec, "failed", progress=err, error=err)
            return {"ok": False, "error": err, "reply": err, "engagement": store.public_view(rec)}
        polled = await svc.poll(rec)
        if polled.get("ok"):
            final_run_status = str(polled.get("run_status") or "unknown")
            last_tail = list(polled.get("transcript_tail") or [])
            fcount = int((polled.get("findings") or {}).get("count") or 0)
            hint = str(polled.get("hint") or "").strip()
            if last_tail:
                tail = last_tail[-1]
                if len(tail) > 180:
                    tail = tail[:177].rstrip() + "..."
            else:
                tail = ""
            parts = [f"Decepticon run: {final_run_status}"]
            if hint:
                parts.append(hint)
            if tail:
                parts.append(tail)
            parts.append(f"{fcount} finding(s) so far")
            note = " | ".join(parts)
            if note != last_note:
                rec["run_id"] = str(polled.get("run_id") or rec.get("run_id") or "")
                rec["findings"] = polled.get("findings") or rec.get("findings") or {}
                record_progress(rec, note)
                last_note = note
            await _emit(on_progress, f"Decepticon {final_run_status}: {hint or tail or 'working...'} "
                                       f"({fcount} finding(s) so far)")
            if final_run_status in _TERMINAL_OK or final_run_status in _TERMINAL_FAIL:
                break
        else:
            note = f"Waiting for Decepticon stack: {str(polled.get('error') or '')[:200]}"
            if note != last_note:
                record_progress(rec, note)
                last_note = note
            await _emit(on_progress, note)
            if cancelled():
                continue
        await asyncio.sleep(interval)

    host_ws = Path(rec.get("host_workspace") or (paths.workspace_root() / eid))
    try:
        await asyncio.to_thread(runtime.sync_sandbox_workspace, eid, host_ws)
    except Exception:
        pass
    result = findings_mod.collect_findings(host_ws)
    rec["findings"] = result
    ok = final_run_status in _TERMINAL_OK
    status = "done" if ok else "failed"
    store.set_status(rec, status, progress="Engagement completed." if ok else f"Decepticon run ended with {final_run_status}.",
                     error="" if ok else f"Decepticon run ended with {final_run_status}")
    report = findings_mod.write_report(rec, result, last_tail, workspace_dir=host_ws)
    rec["report"] = report
    store.save_record(rec)
    _log("decepticon.engagement.finished", {"id": eid, "status": status, "findings": result.get("count", 0),
                                            "verified": result.get("verified_count", 0)})
    summary = findings_mod.findings_brief(result)
    reply = (
        f"Engagement {eid} finished ({final_run_status}).\n\n{summary}\n\n"
        f"Report: {report.get('markdown')}"
    )
    return {"ok": ok, "reply": reply, "engagement": store.public_view(rec), "findings": result,
            "report": report}


async def _execute_maker(rec: dict[str, Any], on_progress: ProgressCb | None,
                         cancelled: CancelCb, maker_runner: MakerRunner | None) -> dict[str, Any]:
    eid = str(rec["id"])
    if maker_runner is None:
        err = "maker-mode runner is not available in this context"
        store.set_status(rec, "failed", progress=err, error=err)
        return {"ok": False, "error": err, "reply": err, "engagement": store.public_view(rec)}
    rec["started_at"] = rec.get("started_at") or store._now()
    work_dir = paths.maker_dir() / eid
    work_dir.mkdir(parents=True, exist_ok=True)
    rec["host_workspace"] = str(work_dir)
    store.set_status(rec, "running", progress="Starting maker build in an internet-enabled workspace...")
    await _emit(on_progress, "Starting the maker build in an internet-enabled workspace...")
    _log("decepticon.maker.starting", {"id": eid, "title": rec.get("title")})
    try:
        out = await maker_runner(rec, on_progress, cancelled)
    except asyncio.CancelledError:
        store.set_status(rec, "cancelled", progress="Maker project cancelled.")
        raise
    except Exception as exc:
        out = {"ok": False, "error": str(exc)[:500]}
    ok = bool((out or {}).get("ok"))
    reply = str((out or {}).get("reply") or "").strip()
    artifact_text = str((out or {}).get("output") or "").strip()
    if artifact_text:
        try:
            (work_dir / "output.md").write_text(artifact_text, encoding="utf-8")
            rec["output_file"] = str(work_dir / "output.md")
        except Exception:
            pass
    store.set_status(rec, "done" if ok else "failed",
                     progress="Maker build completed." if ok else "Maker build failed.",
                     error="" if ok else str((out or {}).get("error") or "")[:500])
    result = findings_mod.collect_findings(work_dir)
    rec["findings"] = result
    report = findings_mod.write_report(rec, result, [], workspace_dir=work_dir)
    rec["report"] = report
    store.save_record(rec)
    _log("decepticon.maker.finished", {"id": eid, "ok": ok})
    if not reply:
        reply = (f"Maker project {eid} is done." if ok else
                 f"Maker project {eid} failed: {str((out or {}).get('error') or '')[:300]}")
    return {"ok": ok, "reply": reply, "engagement": store.public_view(rec), "report": report,
            "findings": result}


def findings_for(eid: str) -> dict[str, Any]:
    rec = store.load_record(eid)
    if not rec:
        return {"ok": False, "error": "engagement not found"}
    ws = (paths.maker_dir() / eid) if rec.get("mode") == store.MODE_MAKER else (paths.workspace_root() / eid)
    if rec.get("mode") != store.MODE_MAKER:
        try:
            runtime.sync_sandbox_workspace(eid, ws)
        except Exception:
            pass
    result = findings_mod.collect_findings(ws)
    report = rec.get("report") or {}
    if result.get("available") or rec.get("status") in ("done", "failed", "cancelled"):
        report = findings_mod.write_report(rec, result, list(rec.get("_transcript") or []), workspace_dir=ws)
        rec["findings"] = result
        rec["report"] = report
        store.save_record(rec)
    return {"ok": True, "engagement_id": eid, "status": rec.get("status"),
            "findings": result, "report": report, "summary": findings_mod.findings_brief(result)}
