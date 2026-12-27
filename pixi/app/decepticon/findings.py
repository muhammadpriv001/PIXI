"""Structured findings + report artifacts for Decepticon engagements."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from . import paths

_SEVERITIES = ("critical", "high", "medium", "low", "info")
_SEV_ALIASES = {
    "crit": "critical", "critical": "critical", "high": "high", "med": "medium",
    "medium": "medium", "moderate": "medium", "low": "low", "info": "info",
    "informational": "info", "note": "info",
}
_CANONICAL_RE = re.compile(r"^([A-Za-z]+)[_-]?(\d+)[_-]?(.*)\.md$")
_VERIFIED_RE = re.compile(r"\b(verified|confirmed|reproduced|validated|proven)\b", re.I)
_EVIDENCE_RE = re.compile(r"\b(evidence|proof|reproduc|steps to reproduce|request|response)\b", re.I)


def _severity(raw: str, body: str = "") -> str:
    key = (raw or "").strip().lower()
    if key in _SEV_ALIASES:
        return _SEV_ALIASES[key]
    m = re.search(r"severity\s*[:=]\s*\**\s*([A-Za-z]+)", body or "", re.I)
    if m and m.group(1).lower() in _SEV_ALIASES:
        return _SEV_ALIASES[m.group(1).lower()]
    return "info"


def _parse_markdown(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        text = ""
    m = _CANONICAL_RE.match(path.name)
    sev_raw = m.group(1) if m else ""
    number = int(m.group(2)) if m and m.group(2).isdigit() else 0
    slug = (m.group(3) if m else path.stem).strip("_-") or path.stem
    title = ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            title = s.lstrip("#").strip()
            break
    if not title:
        title = slug.replace("-", " ").replace("_", " ").title()
    summary = ""
    evidence: list[str] = []
    section = ""
    in_frontmatter = False
    for line in text.splitlines():
        s = line.strip()
        if s == "---":
            in_frontmatter = not in_frontmatter
            continue
        if in_frontmatter:
            continue
        if s.startswith("#"):
            section = s.lstrip("#").strip().lower()
            continue
        if not s:
            continue
        if not summary and (not s.startswith(("#", "-", "*", "|", ">"))):
            summary = s[:400]
        if "evidence" in section or "reproduc" in section or _EVIDENCE_RE.search(s):
            if len(evidence) < 12:
                evidence.append(s[:400])
    verified = bool(_VERIFIED_RE.search(text))
    return {
        "severity": _severity(sev_raw, text),
        "number": number,
        "slug": slug,
        "title": title[:240],
        "summary": summary,
        "verified": verified,
        "verification": "verified" if verified else "unverified",
        "evidence": evidence,
        "file": str(path),
        "source": "findings-md",
    }


def _iter_graph_findings(obj: Any, out: list[dict[str, Any]], depth: int = 0) -> None:
    """Best-effort extraction of finding-like dicts from graph.json."""
    if depth > 8 or len(out) >= 200:
        return
    if isinstance(obj, dict):
        title = obj.get("title") or obj.get("name")
        sev = obj.get("severity") or obj.get("level") or obj.get("risk")
        if isinstance(title, str) and title.strip() and sev:
            body = json.dumps(obj, ensure_ascii=False, default=str)
            evidence = []
            for key in ("evidence", "proof", "verification", "description", "steps"):
                val = obj.get(key)
                if val:
                    evidence.append(str(val)[:400])
            out.append({
                "severity": _severity(str(sev), body),
                "number": int(obj.get("number") or 0) if str(obj.get("number") or "").isdigit() else 0,
                "slug": re.sub(r"[^a-z0-9]+", "-", str(title).lower()).strip("-")[:80],
                "title": str(title).strip()[:240],
                "summary": str(obj.get("description") or obj.get("summary") or "")[:400],
                "verified": bool(obj.get("verified") or _VERIFIED_RE.search(body)),
                "verification": "verified" if bool(obj.get("verified") or _VERIFIED_RE.search(body)) else "unverified",
                "evidence": evidence,
                "file": "graph.json",
                "source": "graph-json",
            })
            return
        for v in obj.values():
            _iter_graph_findings(v, out, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            _iter_graph_findings(v, out, depth + 1)


def collect_findings(workspace_dir: str | Path) -> dict[str, Any]:
    """Read canonical findings/*.md (falling back to graph.json) from a workspace."""
    ws = Path(workspace_dir)
    findings: list[dict[str, Any]] = []
    sources: list[str] = []
    fdir = ws / "findings"
    if fdir.is_dir():
        for p in sorted(fdir.glob("*.md")):
            item = _parse_markdown(p)
            if item["title"]:
                findings.append(item)
                sources.append(str(p))
    if not findings:
        # Legacy layout: FIND-NNN.md at the workspace root.
        for p in sorted(ws.glob("FIND-*.md")):
            item = _parse_markdown(p)
            item["slug"] = item["slug"] or p.stem.lower()
            findings.append(item)
            sources.append(str(p))
    if not findings:
        graph = ws / "graph.json"
        if graph.is_file():
            try:
                _iter_graph_findings(json.loads(graph.read_text(encoding="utf-8", errors="replace")), findings)
                if findings:
                    sources.append(str(graph))
            except Exception:
                pass
    by_sev: dict[str, int] = {}
    for f in findings:
        by_sev[f["severity"]] = by_sev.get(f["severity"], 0) + 1
    order = {s: i for i, s in enumerate(_SEVERITIES)}
    findings.sort(key=lambda f: (order.get(f["severity"], 99), f.get("number") or 0, f.get("title") or ""))
    return {
        "available": bool(findings),
        "count": len(findings),
        "by_severity": {s: by_sev.get(s, 0) for s in _SEVERITIES if by_sev.get(s, 0)},
        "verified_count": sum(1 for f in findings if f.get("verified")),
        "findings": findings,
        "sources": sources,
        "collected_at": int(time.time()),
    }


def findings_brief(result: dict[str, Any], limit: int = 12) -> str:
    """Compact human-readable summary used in replies and progress bubbles."""
    if not result or not result.get("available"):
        return "No findings have been recorded yet."
    counts = ", ".join(f"{k}: {v}" for k, v in (result.get("by_severity") or {}).items())
    lines = [f"{result.get('count', 0)} finding(s) ({counts or 'no severity'}; "
             f"{result.get('verified_count', 0)} verified)."]
    for f in (result.get("findings") or [])[:limit]:
        mark = "verified" if f.get("verified") else "unverified"
        lines.append(f"- [{f.get('severity', 'info')}] {f.get('title', '')} ({mark})")
    if len(result.get("findings") or []) > limit:
        lines.append(f"- ... and {len(result['findings']) - limit} more in the report.")
    return "\n".join(lines)


def _copy_engine_report(workspace_dir: str | Path | None, out_dir: Path) -> str:
    """Copy Decepticon's own report/*.md into the PIXI report folder, if present."""
    if not workspace_dir:
        return ""
    try:
        ws = Path(workspace_dir)
        candidates = [ws / "report" / "security-assessment-report.md"]
        rdir = ws / "report"
        if rdir.is_dir():
            candidates += sorted(p for p in rdir.glob("*.md")
                                 if p not in candidates)
        for src in candidates:
            if src.is_file() and src.stat().st_size > 0:
                dest = out_dir / "decepticon-report.md"
                dest.write_text(src.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
                return str(dest)
    except Exception:
        pass
    return ""


def write_report(record: dict[str, Any], result: dict[str, Any],
                 transcript_tail: list[str] | None = None,
                 workspace_dir: str | Path | None = None) -> dict[str, Any]:
    """Persist structured findings report (JSON + Markdown) under reports/<id>/."""
    eid = str(record.get("id") or "engagement")
    out_dir = paths.safe_join(paths.reports_dir(), eid)
    out_dir.mkdir(parents=True, exist_ok=True)
    engine_report = _copy_engine_report(workspace_dir, out_dir)
    payload = {
        "engagement_id": eid,
        "title": record.get("title") or "",
        "mode": record.get("mode") or "",
        "status": record.get("status") or "",
        "targets": record.get("targets") or [],
        "out_of_scope": record.get("out_of_scope") or [],
        "instruction": record.get("instruction") or "",
        "created_at": record.get("created_at") or 0,
        "finished_at": record.get("finished_at") or 0,
        "thread_id": record.get("thread_id") or "",
        "run_id": record.get("run_id") or "",
        "findings": result,
        "engine_report": engine_report,
        "transcript_tail": list(transcript_tail or [])[-20:],
        "generated_at": int(time.time()),
    }
    json_path = out_dir / "findings.json"
    md_path = out_dir / "findings.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"# Findings - {record.get('title') or eid}",
        "",
        f"- Engagement: `{eid}`",
        f"- Mode: {record.get('mode') or ''}",
        f"- Status: {record.get('status') or ''}",
        f"- Targets / objective: {', '.join(record.get('targets') or []) or record.get('goal') or '-'}",
        f"- Out of scope: {', '.join(record.get('out_of_scope') or []) or '-'}",
        f"- Thread: `{record.get('thread_id') or '-'}`",
        f"- Engine report: `{engine_report}`" if engine_report else "- Engine report: -",
        "",
        "## Summary",
        "",
        findings_brief(result, limit=100),
        "",
        "## Findings",
        "",
    ]
    for f in result.get("findings") or []:
        lines += [
            f"### [{f.get('severity', 'info')}] {f.get('title', '')}",
            "",
            f"- Verification: **{f.get('verification', 'unverified')}**",
            f"- Source: `{f.get('file', '')}`",
            "",
        ]
        if f.get("summary"):
            lines += [f["summary"], ""]
        if f.get("evidence"):
            lines.append("Evidence:")
            lines += [f"- {e}" for e in f["evidence"]]
            lines.append("")
    if transcript_tail:
        lines += ["## Transcript tail", ""] + [f"- {t}" for t in transcript_tail[-12:]]
        lines.append("")
    md_path.write_text("\n".join(lines), encoding="utf-8")
    return {
        "ok": True,
        "engagement_id": eid,
        "json": str(json_path),
        "markdown": str(md_path),
        "engine_report": engine_report,
        "count": result.get("count", 0),
    }
