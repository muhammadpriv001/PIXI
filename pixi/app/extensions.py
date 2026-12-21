"""Safe local skills for PIXI.

Skills are plain Markdown how-to files.  PIXI reads them from the second-brain
``.agents/skills`` folder and from ``pixi/skills/`` when present.  Every skill
is screened by :func:`policy.check_skill` so a note cannot quietly tell PIXI to
ignore approvals, hide actions or exfiltrate secrets.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import config, policy

MAX_SKILL_BYTES = 200_000


def _frontmatter(text: str) -> tuple[dict[str, str], str]:
    meta: dict[str, str] = {}
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            head = text[3:end]
            body = text[end + 4:].lstrip("\n")
            for line in head.splitlines():
                if ":" in line:
                    k, _, v = line.partition(":")
                    meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta, body


def _skill_dirs() -> list[tuple[str, Path]]:
    dirs: list[tuple[str, Path]] = [("pixi", config.ROOT / "skills")]
    try:
        from . import secondbrain
        locs = secondbrain.resolve_locations()
        agents = locs.get("agents")
        if agents:
            dirs.insert(0, ("secondbrain", agents / "skills"))
    except Exception:
        pass
    return dirs


def _read(path: Path) -> str:
    try:
        if not path.is_file() or path.stat().st_size > MAX_SKILL_BYTES:
            return ""
        return path.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff")
    except OSError:
        return ""


def list_skills() -> dict[str, Any]:
    found: dict[str, dict[str, Any]] = {}
    rejected: list[dict[str, str]] = []
    for source, folder in _skill_dirs():
        if not folder.exists() or not folder.is_dir():
            continue
        candidates: list[Path] = []
        for child in sorted(folder.iterdir()):
            if child.is_file() and child.suffix.lower() in (".md", ".markdown", ".txt"):
                candidates.append(child)
            elif child.is_dir():
                for name in ("SKILL.md", "skill.md", "README.md", "index.md"):
                    f = child / name
                    if f.is_file():
                        candidates.append(f)
                        break
        for f in candidates:
            text = _read(f)
            if not text.strip():
                continue
            name = f.stem if f.name.lower() in ("skill.md", "readme.md", "index.md") else f.stem
            meta, body = _frontmatter(text)
            name = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(meta.get("name") or name)).strip("-").lower()[:64] or "skill"
            d = policy.check_skill(text)
            if d.level == policy.DENY:
                rejected.append({"name": name, "path": str(f), "reason": d.reason})
                continue
            if name in found:
                continue
            desc = str(meta.get("description") or "").strip()
            if not desc:
                for line in body.splitlines():
                    line = line.strip()
                    if line and not line.startswith("#"):
                        desc = line[:180]
                        break
            found[name] = {
                "name": name, "description": desc[:300], "source": source,
                "path": str(f), "chars": len(text),
            }
    return {"ok": True, "skills": list(found.values()), "rejected": rejected}


def read_skill(name: str) -> dict[str, Any]:
    key = str(name or "").strip().lower()
    for skill in list_skills().get("skills", []):
        if skill["name"] == key:
            f = Path(skill["path"])
            text = _read(f)
            d = policy.check_skill(text)
            if d.level == policy.DENY:
                return {"ok": False, "error": d.reason, "blocked": True}
            meta, body = _frontmatter(text)
            return {"ok": True, "name": key, "description": skill.get("description", ""),
                    "path": str(f), "meta": meta, "content": body[:120_000]}
    return {"ok": False, "error": "Skill not found."}
