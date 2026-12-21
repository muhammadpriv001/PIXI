"""User-owned second-brain notes folder for PIXI.

A configurable local folder (for example an Obsidian vault) that PIXI can
read and search, with explicit locations:

    root
      _raw/       raw evidence - read-only for PIXI
      _context/   wiki / summarised memory
      _research/  research write-ups
      projects/   project notes
      .agents/    optional skills/rules

Rules from ``AGENTS.md`` or ``CLAUDE.md`` at the vault root are loaded into
PIXI's context (size-capped so local models still fit).  PIXI's own SQLite
memory stays separate; the vault is human-editable long-term workspace memory.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from . import db, policy

LOCATIONS: list[dict[str, Any]] = [
    {"key": "root", "label": "Root", "default": ""},
    {"key": "raw", "label": "Raw evidence", "default": "_raw",
     "role": "raw evidence, unedited: the proof. Read and cite it; never change it"},
    {"key": "context", "label": "Context (wiki)", "default": "_context",
     "role": "memory and the wiki: summarised context, notes and decisions. Memory, not proof"},
    {"key": "research", "label": "Research", "default": "_research",
     "role": "research write-ups built from the context"},
    {"key": "projects", "label": "Projects", "default": "projects",
     "role": "projects, each self-contained with its own rules"},
    {"key": "agents", "label": "Agents folder", "default": ".agents",
     "role": "agent files; its skills/ folder holds skills (how-tos)"},
]
KEYS = [loc["key"] for loc in LOCATIONS]
RULE_FILES = ("AGENTS.md", "CLAUDE.md")
RULES_MAX = 6000
CONTEXT_KEY = "secondbrain_locations"
_LOCK = threading.RLock()
_RULES_CACHE: dict[str, tuple[float, int, str]] = {}


def _home() -> Path:
    return Path.home().resolve()


def _real(path: Path) -> Path:
    """Resolve the nearest existing ancestor so not-yet-created files cannot hide behind a symlink."""
    at, rest = path, []
    for _ in range(64):
        try:
            base = at.resolve(strict=False)
            return base.joinpath(*reversed(rest)) if rest else base
        except (OSError, RuntimeError):
            if at.parent == at:
                return path
            rest.append(at.name)
            at = at.parent
    return path


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _expand(raw: str) -> Path | None:
    s = str(raw or "").strip().strip('"').strip("'")
    if not s:
        return None
    home = _home()
    if s == "~" or s.startswith("~/") or s.startswith("~\\"):
        s = str(home / s[2:]) if len(s) > 1 else str(home)
    p = Path(s)
    if not p.is_absolute():
        return None
    return _real(p)


def validate_root(raw: str) -> tuple[bool, str, Path | None]:
    p = _expand(raw)
    if p is None:
        return False, "Give the full path of a folder, such as ~/Documents/PIXI Notes.", None
    home = _home()
    if p == home:
        return False, "Pick the vault folder itself, not your whole home folder.", None
    if not _inside(p, home):
        return False, "The second-brain folder must be inside your home folder.", None
    if p.exists() and not p.is_dir():
        return False, "That path is a file, not a folder.", None
    return True, "", p


def load_raw() -> dict[str, str]:
    try:
        data = json.loads(db.get_setting(CONTEXT_KEY, "{}") or "{}")
        return {k: str(data.get(k) or "") for k in KEYS} if isinstance(data, dict) else {}
    except Exception:
        return {}


def resolve_locations(raw: dict[str, str] | None = None) -> dict[str, Path | None]:
    cfg = dict(raw if raw is not None else load_raw())
    root = _expand(cfg.get("root", ""))
    out: dict[str, Path | None] = {k: None for k in KEYS}
    out["root"] = root
    if not root:
        return out
    home = _home()
    for loc in LOCATIONS[1:]:
        key, default = loc["key"], loc["default"]
        chosen = _expand(cfg.get(key, ""))
        if chosen is None:
            # Look for the default folder in root in any letter case.
            hit = None
            try:
                for child in root.iterdir():
                    if child.is_dir() and child.name.lower() == default.lower():
                        hit = _real(child)
                        break
            except OSError:
                pass
            chosen = hit or (root / default)
        if chosen and _inside(chosen, root) and _inside(chosen, home):
            out[key] = chosen
    return out


def _refresh_policy() -> None:
    locs = resolve_locations()
    raw = locs.get("raw")
    policy.set_read_only_roots([raw] if raw else [])


def save_locations(payload: dict[str, Any], *, create: bool = False) -> dict[str, Any]:
    root_ok, why, root = validate_root(str(payload.get("root") or ""))
    if not root_ok or root is None:
        if not str(payload.get("root") or "").strip():
            with db.connect() as conn:
                db.set_setting(conn, CONTEXT_KEY, "{}")
            policy.set_read_only_roots([])
            return {"ok": True, "configured": False, "locations": {}}
        return {"ok": False, "error": why}
    home = _home()
    cleaned: dict[str, str] = {"root": str(root)}
    for loc in LOCATIONS[1:]:
        key = loc["key"]
        raw = str(payload.get(key) or "").strip()
        if not raw:
            continue
        p = _expand(raw)
        if p is None or not _inside(p, root) or not _inside(p, home):
            return {"ok": False, "error": f"{loc['label']} must be a folder inside the vault root."}
        if p.exists() and not p.is_dir():
            return {"ok": False, "error": f"{loc['label']} is a file, not a folder."}
        cleaned[key] = str(p)
    with db.connect() as conn:
        db.set_setting(conn, CONTEXT_KEY, json.dumps(cleaned, ensure_ascii=False))
    if create:
        root.mkdir(parents=True, exist_ok=True)
        locs = resolve_locations(cleaned)
        for key in ("raw", "context", "research", "projects", "agents"):
            p = locs.get(key)
            if p:
                p.mkdir(parents=True, exist_ok=True)
        (locs["agents"] / "skills").mkdir(parents=True, exist_ok=True) if locs.get("agents") else None
    _refresh_policy()
    return status()


def ensure_layout(raw_root: str | None = None) -> dict[str, Any]:
    """Create the vault at ``raw_root`` (or the configured root) if needed."""
    if raw_root:
        return save_locations({"root": raw_root}, create=True)
    ok, why, root = validate_root(str(load_raw().get("root") or ""))
    if not ok or root is None:
        return {"ok": False, "error": why or "Second brain is not configured."}
    return save_locations({"root": str(root)}, create=True)


def status() -> dict[str, Any]:
    raw = load_raw()
    locs = resolve_locations(raw)
    root = locs.get("root")
    if not root:
        return {"ok": True, "configured": False, "locations": {}, "rules_file": "", "rules_chars": 0}
    out: dict[str, Any] = {}
    for loc in LOCATIONS:
        key = loc["key"]
        p = locs.get(key)
        out[key] = {
            "label": loc["label"], "path": str(p) if p else "",
            "exists": bool(p and p.exists()), "default": loc["default"],
            "role": loc.get("role", ""),
        }
    rules_file, rules = rules_of(root)
    _refresh_policy()
    return {"ok": True, "configured": True, "root": str(root), "locations": out,
            "rules_file": rules_file, "rules_chars": len(rules), "home": str(_home())}


def rules_of(root: Path) -> tuple[str, str]:
    for name in RULE_FILES:
        f = root / name
        try:
            st = f.stat()
            if not f.is_file():
                continue
            key = str(f)
            hit = _RULES_CACHE.get(key)
            if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
                return name, hit[2]
            text = f.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff").strip()
            text = text[:RULES_MAX]
            _RULES_CACHE[key] = (st.st_mtime, st.st_size, text)
            return name, text
        except OSError:
            continue
    return "", ""


def rules_text() -> str:
    root = resolve_locations().get("root")
    if not root:
        return ""
    _name, text = rules_of(root)
    return text


def _rel_path(rel: str) -> tuple[Path | None, str]:
    root = resolve_locations().get("root")
    if not root:
        return None, "Second brain is not configured."
    s = str(rel or "").strip().replace("\\", "/").lstrip("/")
    if not s or s == "." or ".." in Path(s).parts:
        return None, "Invalid note path."
    p = _real(root / s)
    if not _inside(p, root):
        return None, "Note path is outside the second-brain vault."
    return p, ""


def _read_only_roots() -> list[Path]:
    raw = resolve_locations().get("raw")
    return [raw] if raw else []


def read_note(rel: str) -> dict[str, Any]:
    p, err = _rel_path(rel)
    if p is None:
        return {"ok": False, "error": err}
    locs = resolve_locations()
    if locs.get("root") and not _inside(p, locs["root"]):
        return {"ok": False, "error": "Outside the vault."}
    d = policy.check_read(str(p), _home(), [_home()])
    if d.level == policy.DENY:
        return {"ok": False, "error": d.reason, "blocked": True}
    if not p.exists() or not p.is_file():
        return {"ok": False, "error": "Note not found."}
    if p.stat().st_size > 400_000:
        return {"ok": False, "error": "Note is larger than 400 KB."}
    return {"ok": True, "path": str(p), "relative": p.relative_to(locs["root"]).as_posix(),
            "content": p.read_text(encoding="utf-8", errors="replace")}


def write_note(rel: str, content: str) -> dict[str, Any]:
    p, err = _rel_path(rel)
    if p is None:
        return {"ok": False, "error": err}
    d = policy.check_write(str(p), _home(), [_home()], read_only=_read_only_roots())
    if d.level == policy.DENY:
        return {"ok": False, "error": d.reason, "blocked": True}
    if len(content.encode("utf-8")) > 400_000:
        return {"ok": False, "error": "Note is too large (400 KB max)."}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(str(content or ""), encoding="utf-8")
    return {"ok": True, "path": str(p), "bytes": len(content.encode("utf-8"))}


def list_notes(sub: str = "", limit: int = 200) -> dict[str, Any]:
    root = resolve_locations().get("root")
    if not root:
        return {"ok": False, "error": "Second brain is not configured."}
    base = root
    if sub:
        base, err = _rel_path(sub)
        if base is None:
            return {"ok": False, "error": err}
    if not base.exists():
        return {"ok": True, "root": str(root), "notes": []}
    items: list[dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in ("node_modules", "__pycache__"))
        for name in sorted(filenames):
            if not re.search(r"\.(md|txt|markdown|rst|org|json|yaml|yml)$", name, re.I):
                continue
            p = Path(dirpath) / name
            try:
                st = p.stat()
            except OSError:
                continue
            items.append({"path": p.relative_to(root).as_posix(), "name": name,
                          "dir": p.parent.relative_to(root).as_posix() if p.parent != root else "",
                          "size": st.st_size, "modified": int(st.st_mtime)})
            if len(items) >= max(1, min(int(limit or 200), 1000)):
                return {"ok": True, "root": str(root), "notes": items}
    return {"ok": True, "root": str(root), "notes": items}


def search(query: str, limit: int = 20) -> dict[str, Any]:
    q = str(query or "").strip()
    root = resolve_locations().get("root")
    if not root:
        return {"ok": False, "error": "Second brain is not configured."}
    if not q:
        return {"ok": True, "results": [], "query": ""}
    terms = [t.lower() for t in re.findall(r"[\w\u0600-\u06FF]{2,}", q)][:8]
    results: list[dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in ("node_modules", "__pycache__"))
        for name in filenames:
            if not re.search(r"\.(md|txt|markdown|rst|org|json|yaml|yml)$", name, re.I):
                continue
            p = Path(dirpath) / name
            try:
                if p.stat().st_size > 600_000:
                    continue
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            low = text.lower()
            if not all(t in low for t in terms):
                continue
            score = sum(low.count(t) for t in terms)
            snippet = ""
            for line in text.splitlines():
                if any(t in line.lower() for t in terms):
                    snippet = line.strip()[:280]
                    break
            results.append({"path": p.relative_to(root).as_posix(), "name": name,
                            "score": score, "snippet": snippet})
    results.sort(key=lambda r: (-r["score"], r["path"]))
    return {"ok": True, "results": results[:max(1, min(int(limit or 20), 100))], "query": q}


def context_prompt(max_chars: int = 5000) -> str:
    """Compact second-brain summary for the system/context prompt.

    AGENTS.md rules are prepended at the start of every context prompt,
    ensuring the second-brain rules guide the model's reasoning on every turn.
    """
    root = resolve_locations().get("root")
    if not root or not root.exists():
        return ""
    parts: list[str] = []
    name, rules = rules_of(root)
    if rules:
        parts.append(f"Second-brain rules ({name}, capped at {RULES_MAX} chars):\n{rules[:RULES_MAX]}")
    # AGENTS.md integration: every prompt starts with the rules, so the model
    # reasons under the user's explicit second-brain guidelines on each turn.
    locs = resolve_locations()
    listed = list_notes(limit=18)
    lines: list[str] = []
    for item in listed.get("notes", []):
        rel = item["path"]
        if rel.lower() in ("agents.md", "claude.md"):
            continue
        lines.append(f"- {rel}")
    if lines:
        parts.append("Second-brain notes (read/search with the secondbrain tools when relevant):\n" + "\n".join(lines))
    roles = []
    for loc in LOCATIONS[1:]:
        p = locs.get(loc["key"])
        if p and p.exists():
            roles.append(f"{loc['label']}: {p.relative_to(root).as_posix() or '.'} ({loc.get('role', '')})")
    if roles:
        parts.append("Second-brain locations:\n" + "\n".join(roles))
    text = "\n\n".join(parts)
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + "\n...(second-brain context truncated)"
    return text
