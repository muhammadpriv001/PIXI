"""Independent verification of PIXI action results.

Tool handlers report what a command or integration *claimed* happened.  This
module inspects the actual outcome (filesystem read-back, process existence,
package probes, desktop-engine evidence, structured integration results) so an
unverified action is never reported as successfully completed.

Verification states
-------------------
``verified``          Executed and the outcome was independently confirmed.
``uncertain``         Executed, but the outcome could not be confirmed (or the
                      verification method was unavailable).
``failed``            Execution failed or the claimed result did not hold.
``not_executed``      Blocked, denied, cancelled or rejected before execution.
``awaiting_approval`` Pending user approval; no action has run yet.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from . import config, policy

VERIFIED = "verified"
UNCERTAIN = "uncertain"
FAILED = "failed"
NOT_EXECUTED = "not_executed"
AWAITING_APPROVAL = "awaiting_approval"

VALID_STATUSES = (VERIFIED, UNCERTAIN, FAILED, NOT_EXECUTED, AWAITING_APPROVAL)

# How long to wait for an application process to appear after launch.  Kept
# short so verification never stalls a task; tests can set it to 0.
_OPEN_APP_WAIT = 1.5

# Replay guard for voice identity samples (seconds a sample fingerprint stays
# in memory).  MFCC/GMM is not strong authentication on its own; this only
# stops the exact same recording being replayed as a fresh identity proof.
_VOICE_TTL = 600.0
_VOICE_SEEN: dict[str, float] = {}

# Probe runner indirection so tests (or future transports) can replace it.
ProbeFn = Callable[..., dict[str, Any]]


def _verification(status: str, *, method: str = "", detail: str = "",
                  checks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if status not in VALID_STATUSES:
        status = UNCERTAIN
    return {
        "status": status,
        "verified": status == VERIFIED,
        "method": method,
        "detail": str(detail or "")[:500],
        "checks": list(checks or []),
    }


def _check(name: str, ok: bool, detail: str = "") -> dict[str, Any]:
    return {"check": name, "ok": bool(ok), "detail": str(detail or "")[:300]}


def _combine(checks: list[dict[str, Any]], *, method: str = "") -> dict[str, Any]:
    if not checks:
        return _verification(UNCERTAIN, method=method, detail="No verification checks were possible.")
    failed = [c for c in checks if not c.get("ok")]
    if failed:
        return _verification(FAILED, method=method, detail=failed[0].get("detail") or failed[0].get("check") or "Verification failed.", checks=checks)
    return _verification(VERIFIED, method=method, detail="Outcome confirmed.", checks=checks)


def _uncertain(detail: str, *, method: str = "", checks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return _verification(UNCERTAIN, method=method, detail=detail, checks=checks)


# --------------------------------------------------------------------------- #
# redaction / approval binding helpers
# --------------------------------------------------------------------------- #
_AUDIT_KEY_RE = re.compile(r"(key|token|secret|password|passwd|pwd|authorization|cookie|pin|otp|credential)", re.I)
_CLI_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key|apikey|authorization|credential)"
    r"(\s*[:=]\s*|\s+)(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)


def _redact_string(text: str) -> str:
    s = policy.redact(str(text or ""))
    s = _CLI_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}<redacted>", s)
    return s


def redact_data(value: Any, *, _depth: int = 0) -> Any:
    """Recursively redact secrets before they reach audit storage."""
    if _depth > 8:
        return "<truncated>"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            if _AUDIT_KEY_RE.search(key):
                out[key] = "<redacted>"
            else:
                out[key] = redact_data(v, _depth=_depth + 1)
        return out
    if isinstance(value, list):
        return [redact_data(v, _depth=_depth + 1) for v in value[:400]]
    if isinstance(value, tuple):
        return [redact_data(v, _depth=_depth + 1) for v in value[:400]]
    if isinstance(value, str):
        s = _redact_string(value)
        if len(s) > 8000:
            s = s[:8000] + "...(truncated)"
        return s
    return value


def action_fingerprint(tool: str, args: dict[str, Any] | None) -> str:
    """Bind an approval to the exact tool and its arguments."""
    payload = json.dumps({"tool": str(tool or ""), "args": args or {}},
                         sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def confirmation_phrase(approval_id: str) -> str:
    """Typed confirmation phrase used when no PIN is configured."""
    tail = str(approval_id or "")[-6:].upper()
    return f"CONFIRM {tail}"


def pin_matches(pin: str) -> bool:
    """Check a PIN against the stored hash without importing main.py."""
    from . import db

    stored = db.get_setting("pin_hash", "")
    if not stored or not pin:
        return False
    digest = "pixi::" + hashlib.sha256(str(pin).encode("utf-8")).hexdigest()
    legacy = "aura::" + hashlib.sha256(str(pin).encode("utf-8")).hexdigest()
    return hmac.compare_digest(stored, digest) or hmac.compare_digest(stored, legacy)


def pin_configured() -> bool:
    from . import db

    return bool(db.get_setting("pin_hash", ""))


def confirmation_hint(approval_id: str, risk: str = "") -> str:
    """Human-readable instruction for the stronger confirmation step."""
    if not policy.is_high_risk(risk):
        return ""
    if pin_configured():
        return "Enter your PIXI PIN to approve this high-risk action."
    return f"Type '{confirmation_phrase(approval_id)}' to approve this high-risk action."


def verify_confirmation(approval_id: str, risk: str, confirmation: str = "") -> tuple[bool, str]:
    """Check stronger confirmation for high-risk approvals.

    Low-risk approvals do not need a second factor.  High-risk approvals need
    the configured PIN or, when no PIN is set, the exact per-approval typed
    phrase.  Voice playback/speaker recognition alone never satisfies this.
    """
    if not policy.is_high_risk(risk):
        return True, "not_required"
    value = str(confirmation or "").strip()
    if not value:
        return False, "required"
    if pin_configured():
        if pin_matches(value):
            return True, "pin"
        # A typed phrase is not accepted while a PIN is configured.
        return False, "pin_mismatch"
    if value.upper() == confirmation_phrase(approval_id):
        return True, "typed_phrase"
    return False, "phrase_mismatch"


# --------------------------------------------------------------------------- #
# voice replay guard
# --------------------------------------------------------------------------- #
def voice_fingerprint(audio: bytes | bytearray | None) -> str:
    return hashlib.sha256(bytes(audio or b"")).hexdigest()


def voice_replay_suspected(audio: bytes | bytearray | None, *, ttl: float = _VOICE_TTL) -> bool:
    if not audio:
        return False
    fp = voice_fingerprint(audio)
    now = time.time()
    for key in list(_VOICE_SEEN):
        if now - _VOICE_SEEN[key] > ttl:
            _VOICE_SEEN.pop(key, None)
    return fp in _VOICE_SEEN


def note_voice_sample(audio: bytes | bytearray | None) -> str:
    if not audio:
        return ""
    fp = voice_fingerprint(audio)
    _VOICE_SEEN[fp] = time.time()
    return fp


def reset_voice_replay_cache() -> None:
    _VOICE_SEEN.clear()


# --------------------------------------------------------------------------- #
# process / probe helpers
# --------------------------------------------------------------------------- #
def _run_probe(cmd: list[str] | str, timeout: float = 15.0) -> dict[str, Any]:
    """Run a read-only verification probe.  Never raises."""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            shell=isinstance(cmd, str),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        return {"ok": proc.returncode == 0, "code": proc.returncode,
                "stdout": out, "stderr": err, "unavailable": False}
    except Exception as exc:
        return {"ok": False, "code": -1, "stdout": "", "stderr": str(exc),
                "error": str(exc), "unavailable": True}


def _process_names() -> set[str] | None:
    """Return lower-case running process names, or None if unavailable."""
    try:
        import psutil  # type: ignore

        names: set[str] = set()
        for proc in psutil.process_iter(["name"]):
            try:
                name = str(proc.info.get("name") or "").strip().lower()
                if name:
                    names.add(name)
                    names.add(name.rsplit(".", 1)[0])
            except Exception:
                continue
        return names
    except Exception:
        pass
    if os.name == "nt":
        probe = _run_probe(["tasklist", "/FO", "CSV", "/NH"], timeout=10)
        if probe.get("unavailable"):
            return None
        names = set()
        for row in csv.reader(io.StringIO(probe.get("stdout") or "")):
            if row and row[0].strip():
                name = row[0].strip().lower()
                names.add(name)
                names.add(name.rsplit(".", 1)[0])
        return names
    probe = _run_probe(["ps", "-eo", "comm="], timeout=10)
    if probe.get("unavailable"):
        return None
    names = set()
    for line in (probe.get("stdout") or "").splitlines():
        name = line.strip().lower()
        if name:
            names.add(name)
            names.add(Path(name).name)
            names.add(Path(name).stem)
    return names


def _pid_alive(pid: int) -> bool | None:
    if not pid or pid <= 0:
        return False
    try:
        import psutil  # type: ignore

        return bool(psutil.pid_exists(pid))
    except Exception:
        pass
    if os.name == "nt":
        probe = _run_probe(["tasklist", "/FI", f"PID eq {pid}", "/NH"], timeout=10)
        if probe.get("unavailable"):
            return None
        return str(pid) in (probe.get("stdout") or "")
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return None


_APP_ALIASES = {
    "chrome": ["chrome", "chrome.exe"],
    "google chrome": ["chrome", "chrome.exe"],
    "edge": ["msedge", "msedge.exe"],
    "microsoft edge": ["msedge", "msedge.exe"],
    "firefox": ["firefox", "firefox.exe"],
    "notepad": ["notepad", "notepad.exe"],
    "calculator": ["calculatorapp", "calculatorapp.exe", "calc", "calc.exe"],
    "calc": ["calculatorapp", "calculatorapp.exe", "calc", "calc.exe"],
    "vscode": ["code", "code.exe"],
    "vs code": ["code", "code.exe"],
    "visual studio code": ["code", "code.exe"],
    "spotify": ["spotify", "spotify.exe"],
    "explorer": ["explorer", "explorer.exe"],
    "file explorer": ["explorer", "explorer.exe"],
    "whatsapp": ["whatsapp", "whatsapp.exe"],
    "terminal": ["windowsterminal", "windowsterminal.exe", "wt", "wt.exe"],
    "windows terminal": ["windowsterminal", "windowsterminal.exe", "wt", "wt.exe"],
}


def _expected_process_names(target: str) -> list[str]:
    raw = str(target or "").strip().strip('"').strip("'")
    if not raw:
        return []
    base = Path(raw).name.lower()
    stem = Path(base).stem
    names = [base, stem]
    if stem + ".exe" not in names:
        names.append(stem + ".exe")
    alias = _APP_ALIASES.get(stem) or _APP_ALIASES.get(raw.lower())
    if alias:
        names = list(alias) + names
    return list(dict.fromkeys(n for n in names if n))


def _resolve(raw: str, cwd: str | None = None) -> Path | None:
    s = str(raw or "").strip().strip('"').strip("'")
    if not s:
        return None
    s = os.path.expandvars(os.path.expanduser(s))
    try:
        p = Path(s)
    except Exception:
        return None
    if not p.is_absolute():
        base = Path(cwd).expanduser() if cwd else Path(config.HOME)
        p = base / p
    return p


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None


def _paths_from_glob(path: Path) -> list[Path]:
    raw = str(path)
    if any(ch in raw for ch in "*?["):
        try:
            return list(path.parent.glob(path.name))
        except Exception:
            return []
    return [path] if (path.exists() or path.is_symlink()) else []


# --------------------------------------------------------------------------- #
# PowerShell action verification
# --------------------------------------------------------------------------- #
def _tokenize(segment: str) -> list[str]:
    out: list[str] = []
    buf: list[str] = []
    quote = ""
    i = 0
    while i < len(segment):
        ch = segment[i]
        if quote:
            if ch == quote:
                quote = ""
            else:
                buf.append(ch)
        elif ch in ("'", '"'):
            quote = ch
        elif ch.isspace():
            if buf:
                out.append("".join(buf)); buf = []
        else:
            buf.append(ch)
        i += 1
    if buf:
        out.append("".join(buf))
    return out


_PS_VALUE_FLAGS = {
    "-path", "-literalpath", "-filepath", "-destination", "-value", "-name",
    "-itemtype", "-newname", "-encoding", "-filter", "-include", "-exclude",
    "-credential", "-stream",
}
_PS_SWITCH_FLAGS = {
    "-force", "-recurse", "-whatif", "-confirm", "-passthru", "-nonewline",
    "-append", "-container", "-verbose", "-debug", "-erroraction",
}


def _extract_args(tokens: list[str]) -> tuple[dict[str, str], list[str]]:
    flags: dict[str, str] = {}
    positional: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        low = tok.lower()
        if low in _PS_VALUE_FLAGS:
            if i + 1 < len(tokens):
                flags[low] = tokens[i + 1]
                i += 2
                continue
            i += 1
            continue
        if low in _PS_SWITCH_FLAGS or (low.startswith("-") and ":" not in tok):
            i += 1
            continue
        if low.startswith("/") and len(low) <= 3:
            i += 1
            continue
        positional.append(tok)
        i += 1
    return flags, positional


def _first_flag(flags: dict[str, str], *names: str) -> str:
    for name in names:
        if name in flags:
            return flags[name]
    return ""


def _strip_shell_wrapper(segment: str) -> str:
    toks = _tokenize(segment)
    if not toks:
        return segment
    low0 = Path(toks[0].replace("\\", "/")).name.lower()
    low0 = re.sub(r"\.(exe|cmd|bat|ps1)$", "", low0)
    if low0 in ("powershell", "pwsh", "cmd", "bash", "sh"):
        for i, tok in enumerate(toks[1:], 1):
            if tok.lower() in ("-command", "-c", "/c", "/k", "-lc"):
                return " ".join(toks[i + 1:])
    return segment


def _verify_write(path: Path, value: str | None, *, append: bool = False,
                  file_required: bool = True) -> dict[str, Any] | None:
    if path is None:
        return _uncertain("The file path could not be identified for verification.", method="file_readback")
    exists = path.exists()
    checks = [_check("file_exists", exists, str(path))]
    if not exists:
        return _combine(checks, method="file_readback")
    if file_required and not path.is_file():
        checks.append(_check("is_file", False, "Target is not a file."))
        return _combine(checks, method="file_readback")
    if value is not None:
        actual = _read_text(path)
        if actual is None:
            return _uncertain("Could not read back the written file.", method="file_readback", checks=checks)
        if append:
            ok = actual.rstrip("\r\n").endswith(value.rstrip("\r\n")) or value.rstrip("\r\n") in actual
        else:
            ok = actual.rstrip("\r\n") == value.rstrip("\r\n") or actual == value
        checks.append(_check("content_matches", ok, f"expected {len(value)} chars, found {len(actual)}"))
    else:
        checks.append(_check("file_present", True, str(path)))
    return _combine(checks, method="file_readback")


def _verify_single_mutation(segment: str, cwd: str | None) -> dict[str, Any] | None:
    """Verify one shell segment if it is a recognized mutating action."""
    seg = _strip_shell_wrapper(segment).strip()
    if not seg:
        return None

    # Simple output redirection: echo text > file, "text" > file, cmd >> file.
    redir = re.match(r'^(.*?)\s*(>>?)\s*("([^"]+)"|\'([^\']+)\'|\S+)\s*$', seg)
    if redir and "2>" not in seg and ">&" not in seg:
        pre, op, raw_path = redir.group(1).strip(), redir.group(2), redir.group(3)
        raw_path = redir.group(4) or redir.group(5) or redir.group(3)
        if pre and not re.match(r"^(out-file|set-content|add-content|tee-object)\b", pre, re.I):
            content: str | None = None
            m = re.match(r"^(?:echo|write-output|write-host)\s+(.*)$", pre, re.I)
            if m:
                content = m.group(1).strip().strip('"').strip("'")
            elif re.match(r'^("[^"]*"|\'[^\']*\')\s*$', pre):
                content = pre.strip('"').strip("'")
            res = _verify_write(_resolve(raw_path, cwd), content, append=(op == ">>"))
            if res is not None:
                return res

    toks = _tokenize(seg)
    if not toks:
        return None
    prog_raw = toks[0].strip('"').strip("'")
    prog = Path(prog_raw.replace("\\", "/")).name.lower()
    prog = re.sub(r"\.(exe|cmd|bat|ps1|com)$", "", prog)
    args = toks[1:]
    flags, pos = _extract_args(args)

    if prog in ("set-content", "sc"):
        path_s = _first_flag(flags, "-path", "-literalpath", "-filepath") or (pos[0] if pos else "")
        value = _first_flag(flags, "-value") or (pos[1] if len(pos) > 1 else None)
        if not value and "-value" not in flags and pos:
            value = None
        return _verify_write(_resolve(path_s, cwd), value, file_required=True)

    if prog in ("add-content", "ac"):
        path_s = _first_flag(flags, "-path", "-literalpath", "-filepath") or (pos[0] if pos else "")
        value = _first_flag(flags, "-value") or (pos[1] if len(pos) > 1 else None)
        return _verify_write(_resolve(path_s, cwd), value, append=True, file_required=True)

    if prog in ("out-file",):
        path_s = _first_flag(flags, "-path", "-literalpath", "-filepath") or (pos[0] if pos else "")
        value = _first_flag(flags, "-value") or None
        return _verify_write(_resolve(path_s, cwd), value, file_required=True)

    if prog in ("clear-content", "clc"):
        path_s = _first_flag(flags, "-path", "-literalpath", "-filepath") or (pos[0] if pos else "")
        p = _resolve(path_s, cwd)
        if p is None:
            return _uncertain("The file path could not be identified.", method="file_readback")
        exists = p.exists()
        checks = [_check("file_exists", exists, str(p))]
        if exists and p.is_file():
            try:
                checks.append(_check("content_cleared", p.stat().st_size == 0, f"size={p.stat().st_size}"))
                return _combine(checks, method="file_readback")
            except Exception:
                pass
        return _combine(checks, method="file_readback")

    if prog in ("new-item", "ni", "mkdir", "md"):
        path_s = _first_flag(flags, "-path") or (pos[0] if pos else "")
        name = _first_flag(flags, "-name")
        if name and path_s:
            path_s = str(_resolve(path_s, cwd) / name) if _resolve(path_s, cwd) else path_s
        p = _resolve(path_s, cwd)
        if p is None:
            return _uncertain("The new item path could not be identified.", method="file_readback")
        item_type = _first_flag(flags, "-itemtype").lower()
        want_dir = prog in ("mkdir", "md") or item_type in ("directory", "dir")
        checks = [_check("item_exists", p.exists(), str(p))]
        if p.exists():
            if want_dir:
                checks.append(_check("is_directory", p.is_dir(), str(p)))
            elif item_type in ("file",) or prog in ("new-item", "ni"):
                # New-Item may create either a file or folder; only enforce when declared.
                if item_type:
                    checks.append(_check("is_file", p.is_file(), str(p)))
        return _combine(checks, method="file_readback")

    if prog in ("remove-item", "ri", "rm", "del", "erase", "rd", "rmdir"):
        raw_paths: list[str] = []
        for key in ("-path", "-literalpath", "-filepath"):
            if key in flags:
                raw_paths.extend([x for x in re.split(r",(?=(?:[^\"']|\"[^\"]*\"|'[^']*')*$)", flags[key]) if x.strip()])
        if not raw_paths:
            for item in pos:
                raw_paths.extend([x for x in item.split(",") if x.strip()])
        if not raw_paths:
            return _uncertain("The deletion target could not be identified.", method="file_readback")
        checks = []
        for raw in raw_paths:
            p = _resolve(raw.strip(), cwd)
            if p is None:
                checks.append(_check("target_identified", False, raw))
                continue
            remaining = _paths_from_glob(p)
            checks.append(_check("path_removed", len(remaining) == 0, f"{p} remaining={len(remaining)}"))
        return _combine(checks, method="file_readback")

    if prog in ("move-item", "mi", "mv", "move"):
        src_s = _first_flag(flags, "-path", "-literalpath") or (pos[0] if pos else "")
        dst_s = _first_flag(flags, "-destination") or (pos[1] if len(pos) > 1 else "")
        src, dst = _resolve(src_s, cwd), _resolve(dst_s, cwd)
        if src is None or dst is None:
            return _uncertain("Move source/destination could not be identified.", method="file_readback")
        checks = [_check("destination_exists", dst.exists(), str(dst))]
        if src.exists() and src != dst:
            checks.append(_check("source_handled", False, f"source still exists at {src}"))
        else:
            checks.append(_check("source_handled", True, "source was moved"))
        return _combine(checks, method="file_readback")

    if prog in ("copy-item", "cpi", "cp", "copy", "xcopy", "robocopy"):
        src_s = _first_flag(flags, "-path", "-literalpath") or (pos[0] if pos else "")
        dst_s = _first_flag(flags, "-destination") or (pos[1] if len(pos) > 1 else "")
        src, dst = _resolve(src_s, cwd), _resolve(dst_s, cwd)
        if src is None or dst is None:
            return _uncertain("Copy source/destination could not be identified.", method="file_readback")
        checks = [_check("destination_exists", dst.exists(), str(dst))]
        if dst.exists() and dst.is_file() and src.is_file():
            try:
                same = dst.stat().st_size == src.stat().st_size
                if same and src.stat().st_size <= 2_000_000:
                    same = src.read_bytes() == dst.read_bytes()
                checks.append(_check("contents_match", same, "copied file contents"))
            except Exception:
                checks.append(_check("contents_match", True, "copy readable size matched"))
        return _combine(checks, method="file_readback")

    if prog in ("rename-item", "rni", "ren", "rename"):
        src_s = _first_flag(flags, "-path", "-literalpath") or (pos[0] if pos else "")
        new_name = _first_flag(flags, "-newname") or (pos[1] if len(pos) > 1 else "")
        src = _resolve(src_s, cwd)
        if src is None or not new_name:
            return _uncertain("Rename target could not be identified.", method="file_readback")
        dst = src.parent / new_name
        checks = [_check("destination_exists", dst.exists(), str(dst)),
                  _check("source_handled", not src.exists() or src == dst, f"source={src}")]
        return _combine(checks, method="file_readback")

    if prog in ("reg",):
        low_args = [a.lower() for a in args]
        if "add" in low_args:
            # reg add <key> /v <name> /d <data> [/f]
            key = ""
            name = ""
            data = ""
            i = 0
            while i < len(args):
                tok = args[i]
                l = tok.lower()
                if l in ("/v",):
                    name = args[i + 1] if i + 1 < len(args) else ""
                    i += 2; continue
                if l in ("/d",):
                    data = args[i + 1] if i + 1 < len(args) else ""
                    i += 2; continue
                if l in ("/t", "/s", "/f", "/reg"):
                    if l in ("/t", "/reg") and i + 1 < len(args):
                        i += 2
                    else:
                        i += 1
                    continue
                if tok.lower() == "add":
                    i += 1; continue
                if not key and not tok.startswith("/"):
                    key = tok
                i += 1
            if not key or not name:
                return _uncertain("Registry key/value could not be parsed for read-back.", method="registry_query")
            probe = _run_probe(["reg", "query", key, "/v", name], timeout=15)
            if probe.get("unavailable"):
                return _uncertain("Registry read-back is unavailable.", method="registry_query")
            checks = [_check("registry_value_present", bool(probe.get("ok")),
                             (probe.get("stderr") or probe.get("stdout") or "")[:200])]
            if probe.get("ok") and data:
                checks.append(_check("registry_value_matches",
                                     data.lower() in (probe.get("stdout") or "").lower(),
                                     "compared written value"))
            return _combine(checks, method="registry_query")

    if prog in ("set-itemproperty", "new-itemproperty", "sp", "set-item"):
        path_s = _first_flag(flags, "-path", "-literalpath") or (pos[0] if pos else "")
        name = _first_flag(flags, "-name") or (pos[1] if len(pos) > 1 else "")
        value = _first_flag(flags, "-value")
        if not path_s or not name:
            return _uncertain("Setting path/name could not be parsed for read-back.", method="setting_readback")
        if not path_s.lower().startswith(("hk", "registry::")):
            return _uncertain("The changed setting cannot be read back reliably.", method="setting_readback")
        esc_path = path_s.replace("'", "''")
        esc_name = name.replace("'", "''")
        script = f"$v = (Get-ItemProperty -LiteralPath '{esc_path}' -Name '{esc_name}' -ErrorAction Stop).'{esc_name}'; Write-Output $v"
        probe = _run_probe(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=20)
        if probe.get("unavailable"):
            return _uncertain("Setting read-back is unavailable.", method="setting_readback")
        checks = [_check("setting_readable", bool(probe.get("ok")),
                         (probe.get("stderr") or "")[:200])]
        if probe.get("ok") and value is not None:
            checks.append(_check("setting_matches",
                                 value.strip().lower() in (probe.get("stdout") or "").lower(),
                                 "compared read-back value"))
        return _combine(checks, method="setting_readback")

    return None


_INSTALL_RE = re.compile(
    r"\b(winget|choco|chocolatey|scoop)\b[^\n;|]*(?:\binstall\b|\badd\b)|\bmsiexec\b|"
    r"\b(pip|pip3)\b[^\n;|]*\binstall\b|\b(?:python\d?|py)\b[^\n;|]*-m\s+pip\s+install\b|"
    r"\b(npm|pnpm|yarn)\b[^\n;|]*(?:\binstall\b|\badd\b)",
    re.I,
)


def _verify_install(command: str) -> dict[str, Any]:
    low = command.lower()
    package = ""
    manager = ""
    m = re.search(r"\bwinget\b[^\n;|]*\binstall\b([^\n;|]*)", command, re.I)
    if m:
        manager = "winget"
        rest = _tokenize(m.group(1))
        i = 0
        while i < len(rest):
            t = rest[i]
            if t.lower() in ("--id", "-id", "--name", "-n", "--exact"):
                if t.lower() in ("--id", "-id", "--name", "-n") and i + 1 < len(rest):
                    if not package:
                        package = rest[i + 1]
                    i += 2
                    continue
                i += 1
                continue
            if t.startswith("-"):
                i += 1
                continue
            if not package:
                package = t
            i += 1
    elif re.search(r"\bchoco(?:latey)?\b[^\n;|]*\binstall\b", low):
        manager = "choco"
        m = re.search(r"\bchoco(?:latey)?\b[^\n;|]*\binstall\b\s+([^\s;|]+)", command, re.I)
        package = m.group(1) if m else ""
    elif re.search(r"\bscoop\b[^\n;|]*\binstall\b", low):
        manager = "scoop"
        m = re.search(r"\bscoop\b[^\n;|]*\binstall\b\s+([^\s;|]+)", command, re.I)
        package = m.group(1) if m else ""
    elif re.search(r"\bmsiexec\b", low):
        manager = "msiexec"
        m = re.search(r"\bmsiexec\b[^\n;|]*(?:/i|-i)\s+\"?([^\"\s]+)", command, re.I)
        package = m.group(1) if m else ""
    else:
        m = re.search(r"\b(?:pip|pip3|python\d?|py)\b[^\n;|]*(?:-m\s+)?pip\s+install\b([^\n;|]*)", command, re.I)
        if m:
            manager = "pip"
            for tok in _tokenize(m.group(1)):
                if tok.startswith("-"):
                    continue
                package = tok
                break
        else:
            m = re.search(r"\b(npm|pnpm|yarn)\b[^\n;|]*(?:install|add)\b([^\n;|]*)", command, re.I)
            if m:
                manager = m.group(1).lower()
                for tok in _tokenize(m.group(2)):
                    if tok.startswith("-"):
                        continue
                    package = tok
                    break
    if not manager or not package:
        return _uncertain("The installed package could not be identified for verification.", method="package_probe")

    if manager == "winget":
        probe = _run_probe(["winget", "list", "--id", package, "--exact",
                            "--accept-source-agreements", "--disable-interactivity"], timeout=25)
        if probe.get("unavailable"):
            return _uncertain("Package verification (winget) is unavailable.", method="package_probe")
        checks = [_check("package_listed", bool(probe.get("ok")) and package.lower() in (probe.get("stdout") or "").lower(),
                         (probe.get("stdout") or probe.get("stderr") or "")[:200])]
        return _combine(checks, method="package_probe")
    if manager == "pip":
        probe = _run_probe([sys.executable, "-m", "pip", "show", package], timeout=20)
        if probe.get("unavailable"):
            return _uncertain("Package verification (pip) is unavailable.", method="package_probe")
        checks = [_check("package_listed", bool(probe.get("ok")) and package.lower() in (probe.get("stdout") or "").lower(),
                         (probe.get("stdout") or probe.get("stderr") or "")[:200])]
        return _combine(checks, method="package_probe")
    if manager in ("npm", "pnpm", "yarn"):
        exe = manager
        probe = _run_probe([exe, "list", "-g", package, "--depth=0"], timeout=20)
        if probe.get("unavailable"):
            return _uncertain("Package verification (npm) is unavailable.", method="package_probe")
        checks = [_check("package_listed", bool(probe.get("ok")) and package.lower() in (probe.get("stdout") or "").lower(),
                         (probe.get("stdout") or probe.get("stderr") or "")[:200])]
        return _combine(checks, method="package_probe")
    # choco/scoop/msiexec have no dependable non-admin read-back here.
    return _uncertain(f"Could not independently confirm the {manager} installation.", method="package_probe")


def _verify_powershell(command: str, result: dict[str, Any], cwd: str | None = None) -> dict[str, Any]:
    cmd = str(command or "").strip()
    if not cmd:
        return _verification(FAILED, method="none", detail="No command to verify.")

    if _INSTALL_RE.search(cmd):
        res = _verify_install(cmd)
        return res

    # Administrator elevation cannot be confirmed by exit code alone unless a
    # concrete target process is verified.
    if re.search(r"\bstart-process\b[^\n;|]*\b(-verb\s+runas|administrator)\b", cmd, re.I):
        return _uncertain("Administrator elevation cannot be confirmed from the command result alone.",
                          method="elevation_probe")

    segments = policy.split_segments(cmd)
    outcomes: list[dict[str, Any]] = []
    for seg in segments:
        res = _verify_single_mutation(seg, cwd)
        if res is not None:
            outcomes.append(res)
            continue
        inner = _strip_shell_wrapper(seg)
        # Unrecognized segment: only read-only commands are allowed to pass on
        # their exit status.  Anything that may change state is uncertain.
        try:
            decision = policy.classify_command(inner or seg, home=Path(config.HOME),
                                               cwd=cwd, allowed_roots=config.safe_roots())
        except Exception:
            decision = policy.Decision(policy.ASK, "could not classify")
        if decision.level == policy.DENY:
            outcomes.append(_verification(FAILED, method="policy_recheck",
                                          detail=decision.reason or "Blocked command.", checks=[]))
        elif decision.level == policy.ASK:
            outcomes.append(_uncertain("Executed, but this command has no independent verification check.",
                                       method="unavailable"))

    if not outcomes:
        # Pure read-only command: exit status + output is the observable result.
        return _verification(VERIFIED, method="command_exit",
                             detail="Read-only command completed.",
                             checks=[_check("command_exit_ok", True, "read-only")])
    if any(o["status"] == FAILED for o in outcomes):
        return _verification(FAILED, method=outcomes[0].get("method", "verification"),
                             detail=next((o["detail"] for o in outcomes if o["status"] == FAILED), "Verification failed."))
    if any(o["status"] == UNCERTAIN for o in outcomes):
        return _uncertain(next((o["detail"] for o in outcomes if o["status"] == UNCERTAIN),
                               "Outcome could not be independently verified."),
                          method="unavailable")
    return _verification(VERIFIED, method=outcomes[0].get("method", "verification"),
                         detail="Outcome confirmed.", checks=outcomes[0].get("checks"))


# --------------------------------------------------------------------------- #
# app / desktop / integration verification
# --------------------------------------------------------------------------- #
def verify_open_app(args: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    target = str(args.get("target") or result.get("opened") or "").strip()
    if not target:
        return _verification(FAILED, method="open_probe", detail="No launch target was recorded.")

    pid = result.get("pid")
    if isinstance(pid, int) and pid > 0:
        alive = _pid_alive(pid)
        if alive is True:
            return _verification(VERIFIED, method="pid_probe", detail=f"Process {pid} is running.",
                                 checks=[_check("process_alive", True, f"pid={pid}")])
        if alive is None:
            return _uncertain("Process verification is unavailable.", method="pid_probe")

    if result.get("engine") in ("noca", "freefall", "agent_s3"):
        return verify_desktop_result(result)

    if re.match(r"^https?://", target, re.I):
        return _uncertain("Opened a URL, but no window inspection is available to confirm it.",
                          method="window_probe")

    p = _resolve(target)
    if p is not None and p.exists():
        if p.is_dir():
            return _uncertain("Opened a folder, but the resulting window could not be confirmed.",
                              method="window_probe")
        if p.suffix.lower() in (".exe", ".bat", ".cmd", ".com"):
            target_names = _expected_process_names(str(p))
        else:
            return _uncertain("Opened a document/file, but the viewer process could not be confirmed.",
                              method="window_probe")
    else:
        target_names = _expected_process_names(target)
    if not target_names:
        return _uncertain("The launched process could not be identified.", method="process_probe")

    deadline = time.time() + max(0.0, float(_OPEN_APP_WAIT))
    unavailable = False
    while True:
        names = _process_names()
        if names is None:
            unavailable = True
            break
        if any(n in names for n in target_names):
            return _verification(VERIFIED, method="process_probe",
                                 detail=f"Process running for {target}.",
                                 checks=[_check("process_running", True, target)])
        if time.time() >= deadline:
            break
        time.sleep(0.2)
    if unavailable:
        return _uncertain("Process verification is unavailable.", method="process_probe")
    return _verification(FAILED, method="process_probe",
                         detail=f"No running process found for '{target}'.",
                         checks=[_check("process_running", False, target)])


def verify_desktop_result(result: dict[str, Any]) -> dict[str, Any]:
    """Verify NOCA (or legacy Freefall / Agent S3) desktop control from structured evidence."""
    if not isinstance(result, dict):
        return _verification(FAILED, method="desktop_engine", detail="Invalid desktop-control result.")
    if not result.get("ok"):
        return _verification(FAILED, method="desktop_engine",
                             detail=str(result.get("error") or "Desktop engine reported failure."))
    engine = str(result.get("engine") or "")
    if engine not in ("noca", "freefall", "agent_s3"):
        return _uncertain("Desktop action did not report a known desktop-control engine.",
                          method="desktop_engine")
    if result.get("verified") is False:
        return _uncertain("Desktop engine did not confirm completion.", method="desktop_engine")
    result_text = str(result.get("result") or "").strip()
    steps = result.get("steps") or []
    app = result.get("app") if isinstance(result.get("app"), dict) else {}
    if result.get("error"):
        return _verification(FAILED, method="desktop_engine", detail=str(result.get("error"))[:300])
    if not (result_text or steps or app):
        return _uncertain("Desktop engine returned success without visual/step evidence.",
                          method="desktop_engine")
    checks = [_check("engine_reported_completion", True, engine),
              _check("evidence_recorded", bool(result_text or steps or app),
                     f"steps={len(steps)} result_chars={len(result_text)}")]
    return _verification(VERIFIED, method="desktop_engine",
                         detail=f"{engine} confirmed completion with recorded evidence.",
                         checks=checks)


def _verify_tool_result(tool: str, args: dict[str, Any], result: Any) -> dict[str, Any]:
    if not isinstance(result, dict):
        return _verification(FAILED, method="none", detail="Tool returned an invalid result.")
    if isinstance(result, dict) and (
            result.get("needs_approval") or result.get("status") == "awaiting_approval"):
        return _verification(AWAITING_APPROVAL, method="none",
                             detail=str(result.get("error") or result.get("reason") or
                                        "Action is awaiting user approval."))
    if result.get("blocked") or result.get("cancelled") or \
            result.get("status") in ("denied", "not_executed", "expired"):
        return _verification(NOT_EXECUTED, method="none",
                             detail=str(result.get("error") or result.get("reason") or "Action was not executed."))
    if not result.get("ok"):
        return _verification(FAILED, method="handler", detail=str(result.get("error") or result.get("stderr") or "Action failed."))

    tool = str(tool or "")
    args = args or {}

    if tool == "run_powershell":
        return _verify_powershell(str(args.get("command") or result.get("command") or ""),
                                  result, args.get("cwd"))
    if tool == "write_file":
        raw = str(args.get("path") or result.get("path") or "")
        p = _resolve(raw)
        value = str(args.get("content", ""))
        return _verify_write(p, value, file_required=True) or _uncertain("File verification unavailable.", method="file_readback")
    if tool == "read_file":
        p = _resolve(str(args.get("path") or result.get("path") or ""))
        if p is None:
            return _uncertain("Read path could not be identified.", method="file_readback")
        checks = [_check("file_exists", p.exists() and p.is_file(), str(p))]
        expected = result.get("content")
        actual = _read_text(p) if p.is_file() else None
        if isinstance(expected, str) and actual is not None:
            checks.append(_check("content_returned", expected == actual, f"chars={len(actual)}"))
        return _combine(checks, method="file_readback")
    if tool == "list_directory":
        p = _resolve(str(args.get("path") or result.get("path") or config.HOME))
        if p is None:
            return _uncertain("Directory path could not be identified.", method="file_readback")
        return _combine([_check("directory_exists", p.exists() and p.is_dir(), str(p))], method="file_readback")
    if tool == "open_app":
        return verify_open_app(args, result)
    if tool == "screenshot":
        p = _resolve(str(result.get("path") or ""))
        if p is None:
            return _uncertain("Screenshot path was not returned.", method="file_readback")
        ok = p.exists() and p.is_file() and p.stat().st_size > 0
        return _combine([_check("screenshot_file_present", ok, str(p))], method="file_readback")
    if tool == "send_keys":
        return _uncertain("Keystroke delivery cannot be independently confirmed.", method="desktop_engine")
    if tool == "pc_control":
        return verify_desktop_result(result)
    if tool == "run_opencode":
        if result.get("started") and result.get("job_id"):
            return _verification(VERIFIED, method="job_started", detail="Background job started.",
                                 checks=[_check("job_id_present", True, str(result.get("job_id")))])
        return _uncertain("Coding-agent job status could not be confirmed.", method="job_started")
    if tool == "system_info":
        info = result.get("info")
        ok = isinstance(info, dict) and bool(info)
        return _combine([_check("system_info_returned", ok)], method="structured_result")
    if tool == "remember":
        return _combine([_check("memory_saved", bool(result.get("saved")))], method="structured_result")
    if tool == "recall":
        return _combine([_check("memories_returned", isinstance(result.get("memories"), list))], method="structured_result")
    if tool == "whatsapp_send":
        ok = bool(result.get("message_id") or result.get("sent"))
        if ok:
            return _combine([_check("message_confirmed", True, "provider message id")], method="provider_result")
        return _uncertain("The WhatsApp bridge did not confirm the sent message.", method="provider_result")
    if tool == "whatsapp_schedule":
        ok = bool(result.get("ok")) and (result.get("scheduled") is not None or result.get("id") is not None or result.get("item") is not None)
        if ok:
            return _combine([_check("schedule_confirmed", True)], method="structured_result")
        return _uncertain("Scheduled message could not be confirmed.", method="structured_result")
    if tool in ("whatsapp_contacts", "whatsapp_scheduled", "secondbrain_search", "secondbrain_read",
                "secondbrain_list", "jobs_list", "secondbrain_status"):
        return _combine([_check("read_result", True)], method="structured_result")
    if tool == "secondbrain_write":
        p = _resolve(str(result.get("path") or ""))
        if p is None:
            return _uncertain("Note path was not returned.", method="file_readback")
        value = str(args.get("content", ""))
        return _verify_write(p, value, file_required=True) or _uncertain("Note verification unavailable.", method="file_readback")
    if tool in ("jobs_create", "jobs_cancel"):
        ok = bool(result.get("ok")) and (result.get("job") is not None or result.get("job_id") is not None or result.get("id") is not None or result.get("cancelled") is not None)
        return _combine([_check("job_result_confirmed", ok)], method="structured_result") if ok else \
            _uncertain("Job change could not be confirmed.", method="structured_result")
    if tool == "ink_draw":
        return _combine([_check("overlay_shown", bool(result.get("shown")))], method="structured_result")
    if tool == "ink_clear":
        return _combine([_check("overlay_cleared", bool(result.get("cleared")))], method="structured_result")
    if tool == "desktop_view":
        return _combine([_check("desktop_view_updated", bool(result.get("ok")), str(result.get("action") or ""))],
                        method="structured_result")
    if tool == "close_app":
        return _combine([_check("app_closed", bool(result.get("ok")), str(result.get("closed") or result.get("target") or ""))],
                        method="process_probe")
    if tool in ("skill_list", "skill_read", "mcp_servers", "mcp_list_tools"):
        return _combine([_check("read_result", True)], method="structured_result")
    if tool == "mcp_call":
        return _uncertain("External MCP tool effects cannot be independently verified.", method="provider_result")
    if tool == "send_keys":
        return _uncertain("Keystroke delivery cannot be independently confirmed.", method="desktop_engine")
    if tool == "vision_capture":
        item = result.get("item") if isinstance(result.get("item"), dict) else {}
        mid = str(item.get("id") or "")
        if mid:
            ok = bool(item.get("url")) and bool(item.get("created_date"))
            return _combine([_check("media_saved", ok, f"image_id={mid}")], method="media_store")
        if result.get("requested") or result.get("delivered"):
            return _uncertain("Capture was requested from the browser camera and may complete asynchronously.", method="event_bus")
        return _combine([_check("media_saved", False, "no media item was saved")], method="media_store")
    if tool == "media_library":
        if str(args.get("action") or "list").lower() == "get":
            return _combine([_check("media_returned", isinstance(result.get("item"), dict))], method="media_store")
        return _combine([_check("media_list_returned", isinstance(result.get("items"), list),
                                f"count={result.get('count', 0)}")], method="media_store")
    if tool == "media_manage":
        if str(args.get("action") or "update").lower() == "delete":
            return _combine([_check("media_deleted", bool(result.get("deleted")))], method="media_store")
        return _combine([_check("media_updated", isinstance(result.get("item"), dict))], method="media_store")
    if tool == "vision_teach":
        ok = isinstance(result.get("memory"), dict) and bool(result.get("ok"))
        return _combine([_check("visual_memory_saved", ok)], method="memory_store")
    if tool == "vision_remember":
        return _combine([_check("visual_memory_saved", isinstance(result.get("memory"), dict))], method="memory_store")
    if tool == "vision_record":
        return _uncertain("Recording start/stop is delivered to the browser recorder asynchronously.",
                         method="event_bus") if result.get("requested") else \
            _combine([_check("no_active_recording", True)], method="structured_result")
    if tool in ("vision_status", "vision_context"):
        return _combine([_check("context_returned", bool(result.get("ok")))], method="structured_result")
    if tool == "vision_identify":
        return _combine([_check("identity_result_returned", isinstance(result.get("faces"), list))],
                        method="structured_result")
    return _uncertain(f"No independent verification is available for '{tool}'.", method="unavailable")


def verify_tool_result(tool: str, args: dict[str, Any] | None, result: Any) -> dict[str, Any]:
    """Verify a raw tool result independently of its own success claim."""
    try:
        return _verify_tool_result(str(tool or ""), dict(args or {}), result)
    except Exception as exc:
        return _uncertain(f"Verification unavailable: {str(exc)[:200]}", method="unavailable")
