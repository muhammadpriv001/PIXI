"""Central action-safety policy for PIXI.

Design goal: every OS-affecting action (shell, files, URLs, app launch,
desktop automation, drawing, skills, MCP) goes through one pure classifier
that returns ``allow``, ``ask`` or ``deny`` plus a human-readable reason.

The rule set is intentionally conservative: when unsure, ask.  This module is
an independent Python implementation for PIXI; it is not copied from any
third-party project.
"""
from __future__ import annotations

import ipaddress
import os
import re
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from . import settings, config
from urllib.parse import urlparse

ALLOW = "allow"
ASK = "ask"
DENY = "deny"

# Explicit action risk categories layered on top of allow/ask/deny.  The
# decision says whether PIXI may run an action; the risk category says how
# much confirmation/verification it deserves.
RISK_READ_ONLY = "read_only"
RISK_REVERSIBLE = "reversible"
RISK_DESTRUCTIVE = "destructive"
RISK_SECURITY_SENSITIVE = "security_sensitive"
RISK_FINANCIAL_EXTERNAL = "financial_external"
RISK_SYSTEM_MODIFICATION = "system_modification"

RISK_CATEGORIES = (
    RISK_READ_ONLY,
    RISK_REVERSIBLE,
    RISK_DESTRUCTIVE,
    RISK_SECURITY_SENSITIVE,
    RISK_FINANCIAL_EXTERNAL,
    RISK_SYSTEM_MODIFICATION,
)

# Categories that need explicit confirmation (PIN or typed phrase) and are
# never unlocked by the MFCC/GMM voiceprint alone.
HIGH_RISK_CATEGORIES = frozenset({
    RISK_DESTRUCTIVE,
    RISK_SECURITY_SENSITIVE,
    RISK_FINANCIAL_EXTERNAL,
    RISK_SYSTEM_MODIFICATION,
})


def is_high_risk(risk: str | None) -> bool:
    return str(risk or "") in HIGH_RISK_CATEGORIES


@dataclass(frozen=True)
class Decision:
    level: str
    reason: str = ""
    always_ask: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {"level": self.level, "reason": self.reason, "always_ask": self.always_ask}


# --------------------------------------------------------------------------- #
# path policy
# --------------------------------------------------------------------------- #
SECRET_PATTERNS = [
    r"/\.ssh(?:/|$)", r"/\.gnupg(?:/|$)", r"/\.aws(?:/|$)", r"/\.azure(?:/|$)",
    r"/\.kube(?:/|$)", r"/\.docker/config\.json$", r"/\.npmrc$", r"/\.pypirc$",
    r"/\.netrc$", r"/\.git-credentials$", r"id_rsa", r"id_ed25519", r"id_ecdsa",
    r"wallet\.dat", r"key4\.db", r"logins\.json", r"login data", r"/cookies(?:/|$)",
    r"web data", r"credentials(?:\.json)?$", r"\.env$", r"/sam$", r"/security$",
    r"/system$", r"/microsoft/credentials", r"/keychains(?:/|$)",
]

PRIVATE_PATTERNS = [
    r"/library/messages(?:/|$)", r"/library/mail(?:/|$)", r"/library/cookies(?:/|$)",
    r"/library/safari(?:/|$)", r"/appdata/local/google/chrome/user data(?:/|$)",
    r"/appdata/local/microsoft/edge/user data(?:/|$)", r"/appdata/roaming/mozilla/firefox/profiles(?:/|$)",
    r"/appdata/local/packages(?:/|$)",
]

NO_WRITE_PATTERNS = [
    r"^/windows(?:/|$)", r"^/program files", r"^/program files \(x86\)",
    r"/start menu/programs/startup(?:/|$)", r"/startup(?:/|$)",
    r"/library/launchagents(?:/|$)", r"/library/launchdaemons(?:/|$)",
    r"/etc/(?:passwd|shadow|sudoers|hosts)", r"/\.bashrc$", r"/\.zshrc$",
    r"/\.profile$", r"/powershell/profile\.ps1$", r"/\.config/autostart(?:/|$)",
]

SYSTEM_ROOTS = [
    "/windows", "/program files", "/program files (x86)", "/system", "/usr", "/bin",
    "/sbin", "/etc", "/boot", "/dev", "/proc", "/sys", "/library", "/private/etc",
]

_READ_ONLY_ROOTS: set[str] = set()


def _slash(p: str | os.PathLike[str]) -> str:
    return str(p).replace("\\", "/").rstrip("/").lower()


def set_read_only_roots(roots: Iterable[str | os.PathLike[str]]) -> None:
    _READ_ONLY_ROOTS.clear()
    for root in roots:
        if root:
            try:
                _READ_ONLY_ROOTS.add(_slash(Path(root).resolve()))
            except OSError:
                _READ_ONLY_ROOTS.add(_slash(root))


def read_only_roots() -> list[str]:
    return sorted(_READ_ONLY_ROOTS)


def _is_abs(p: str) -> bool:
    return p.startswith("/") or bool(re.match(r"^[a-z]:[/\\]", p, re.I)) or p.startswith("\\\\")


def _nearest_real(path: Path) -> Path:
    """Resolve the nearest existing ancestor, then append the rest.

    Catches both symlinks and not-yet-created files that live behind a link.
    """
    at = path
    rest: list[str] = []
    for _ in range(64):
        try:
            return at.resolve(strict=False).joinpath(*reversed(rest)) if rest else at.resolve(strict=False)
        except (OSError, RuntimeError):
            parent = at.parent
            if parent == at:
                return Path(*reversed(rest)) if rest else path
            rest.append(at.name)
            at = parent
    return path


def normalize_path(raw: str | os.PathLike[str], home: Path | None = None) -> Path:
    home = (home or Path.home()).resolve()
    s = str(raw or "").strip().strip('"').strip("'")
    if not s:
        return home
    if s == "~" or s.startswith("~/") or s.startswith("~\\"):
        s = str(home / s[2:]) if len(s) > 1 else str(home)
    p = Path(s)
    if not p.is_absolute():
        p = home / p
    return _nearest_real(p)


def is_inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _matches(patterns: Iterable[str], text: str) -> str:
    low = text.replace("\\", "/").lower()
    for pat in patterns:
        if re.search(pat, low, re.I):
            return pat
    return ""


def check_read(raw: str, home: Path | None = None,
               allowed_roots: Iterable[Path] | None = None) -> Decision:
    home = (home or Path.home()).resolve()
    p = normalize_path(raw, home)
    sl = _slash(p)
    for pat in SECRET_PATTERNS + PRIVATE_PATTERNS:
        if re.search(pat, sl, re.I):
            return Decision(DENY, "That path holds credentials, private app data or secrets.")
    roots = [Path(r).resolve() for r in (allowed_roots or [home, Path(__file__).resolve().parent.parent])]
    if not any(is_inside(p, r) or p == r for r in roots):
        return Decision(DENY, "Path is outside the allowed folders.")
    return Decision(ALLOW)


def check_write(raw: str, home: Path | None = None,
                allowed_roots: Iterable[Path] | None = None,
                read_only: Iterable[str | os.PathLike[str]] | None = None,
                exists: bool = False) -> Decision:
    home = (home or Path.home()).resolve()
    p = normalize_path(raw, home)
    sl = _slash(p)
    if _matches(SECRET_PATTERNS, sl):
        return Decision(DENY, "Refusing to modify a secret or credential file.")
    if _matches(NO_WRITE_PATTERNS, sl):
        return Decision(DENY, "Refusing to modify a system or auto-start location.")
    roots = [Path(r).resolve() for r in (allowed_roots or [home, Path(__file__).resolve().parent.parent])]
    if not any(is_inside(p, r) or p == r for r in roots):
        return Decision(DENY, "Path is outside the allowed folders.")
    # Jarvis-style rawReadOnly: when enabled, the _raw evidence folder is never written
    app_settings = settings.get_settings()
    if app_settings.get("rawReadOnly", True):
        raw_path = str(p)
        # Check if path is inside a _raw folder under any second-brain root
        raw_marker = "/_raw/"
        if raw_marker in raw_path.lower():
            return Decision(DENY, "Modifying _raw evidence is blocked when rawReadOnly is enabled.")
    ro = [_slash(Path(r).resolve()) if Path(r).exists() else _slash(r)
          for r in (read_only if read_only is not None else read_only_roots())]
    for root in ro:
        if sl == root or sl.startswith(root + "/"):
            return Decision(DENY, "That folder is read-only evidence and cannot be changed.")
    if exists and not p.exists():
        return Decision(DENY, "Target does not exist.")
    return Decision(ALLOW)


# --------------------------------------------------------------------------- #
# shell command policy
# --------------------------------------------------------------------------- #
DENY_COMMANDS = [
    (r"\b(format-volume|clear-disk|remove-partition|initialize-disk|diskpart|bcdedit|bootrec)\b",
     "This would modify disks or the boot configuration."),
    (r"\b(mimikatz|lsass|procdump|sekurlsa)\b", "Credential dumping is blocked."),
    (r"\breg(?:\.exe)?\s+(?:save|export)\s+hklm\\(sam|security|system)", "Registry hive theft is blocked."),
    (r"login data|\\cookies\b|web data|\\\.ssh\\id_|wallet\.dat|key4\.db|logins\.json|credentials(\.json)?",
     "That command references credentials or secrets."),
    (r"\b(iex|invoke-expression)\b", "Dynamically evaluated PowerShell is blocked."),
    (r"\b(?:powershell|pwsh|cmd|bash|sh)\b[^\n]*(?:-enc|-encodedcommand)\b",
     "Encoded or dynamically evaluated commands are blocked."),
    (r"-e(?:nc|ncodedcommand)?\s+[a-z0-9+/=]{20,}", "Encoded commands are blocked."),
    (r"\b(invoke-webrequest|iwr|irm|curl|wget|downloadstring|downloadfile)\b[^\n;|]*[|]\s*(powershell|pwsh|cmd|bash|sh)",
     "Downloading and piping code into a shell is blocked."),
    (r"\b(?:certutil|bitsadmin|mshta|wscript|cscript)\b[^\n]*(?:-urlcache|-decode|-transfer|http|javascript|vbscript)",
     "LOLBin download/execution patterns are blocked."),
    (r"(remove-item|rm|ri|del|erase|rd|rmdir)[^\n;]*\s([a-z]:\\?|c:\\windows|c:\\program files|c:\\users)\s*$",
     "Refusing to delete a core system folder."),
]

ASK_COMMANDS = [
    (r"\b(remove-item|rm|ri|del|erase|rd|rmdir|clear-content|clear-recyclebin)\b", "This deletes files."),
    (r"\b(winget|choco|scoop)\b[^\n]*(install|upgrade|uninstall)|\bmsiexec\b|\b(pip|pip3|npm|pnpm|yarn)\b[^\n]*(install|add|update)|git\s+clone",
     "This installs or changes software."),
    (r"\b(shutdown|restart-computer|stop-computer|logoff|taskkill|stop-process|kill)\b", "This stops or restarts something."),
    (r"\b(set-itemproperty|new-itemproperty|reg(?:\.exe)?\s+add|reg(?:\.exe)?\s+delete|set-executionpolicy|schtasks)\b",
     "This changes system settings."),
    (r"\b(netsh|firewall|set-netfirewallprofile|disable-windowsoptionalfeature)\b", "This changes network/security settings."),
    (r"\b(start-process[^\n]*\b(-verb\s+runas|administrator))\b", "This requests administrator elevation."),
    (r"\b(move-item|mv|copy-item|cp|robocopy|xcopy|rename-item|ren|set-content|add-content|out-file|new-item|mkdir|md)\b",
     "This creates, moves or changes files."),
    (r"\b(curl|wget|invoke-webrequest|iwr|irm)\b", "This makes a network request."),
    (r"\b(git\s+(?:push|reset|clean|checkout|switch|merge|rebase|commit|config)|docker|kubectl|ssh|scp|chmod|chown|takeown|icacls|regedit)\b",
     "This changes source control, services or permissions."),
]

_READ_ONLY_PROGRAMS = {
    "dir", "ls", "get-childitem", "gci", "get-content", "gc", "cat", "type", "pwd",
    "get-location", "gl", "whoami", "hostname", "systeminfo", "ver", "echo", "write-output",
    "where", "which", "get-command", "gcm", "get-process", "gps", "tasklist",
    "get-date", "date", "get-item", "gi", "test-path", "select-string", "findstr",
    "rg", "grep", "head", "tail", "wc", "tree", "du", "df", "netstat", "ipconfig",
    "ping", "nslookup", "resolve-dnsname", "get-filehash", "certutil -hashfile",
}

_SAFE_GIT_SUB = {"status", "log", "diff", "show", "branch", "rev-parse", "ls-files", "blame"}
_SHELLS = {"powershell", "pwsh", "cmd", "bash", "sh", "zsh", "wsl"}
_WRAPPERS = {"sudo", "su", "doas", "env", "nohup", "time", "command", "call", "start-process"}
_ASSIGN = re.compile(r"^(?:[a-z_][a-z0-9_]*=|\$env:[a-z_][a-z0-9_]*=)", re.I)


def split_segments(command: str) -> list[str]:
    """Split a shell line on ; && || | & and newlines outside quotes."""
    out, buf = [], []
    quote = ""
    i = 0
    s = str(command or "")
    while i < len(s):
        ch = s[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                if quote == "'" and i + 1 < len(s) and s[i + 1] == "'":
                    buf.append(s[i + 1])
                    i += 2
                    continue
                quote = ""
            elif ch == "\\" and quote == '"' and i + 1 < len(s):
                buf.append(s[i + 1])
                i += 2
                continue
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "`" and i + 1 < len(s):
            buf.append(s[i + 1])
            i += 2
            continue
        if ch in (";", "\n", "\r"):
            out.append("".join(buf)); buf = []; i += 1; continue
        if ch == "&":
            if i + 1 < len(s) and s[i + 1] == "&":
                out.append("".join(buf)); buf = []; i += 2; continue
            # PowerShell call operator at the start is harmless; otherwise a separator
            if not "".join(buf).strip():
                buf.append(ch); i += 1; continue
            out.append("".join(buf)); buf = []; i += 1; continue
        if ch == "|":
            if i + 1 < len(s) and s[i + 1] == "|":
                out.append("".join(buf)); buf = []; i += 2; continue
            out.append("".join(buf)); buf = []; i += 1; continue
        buf.append(ch)
        i += 1
    out.append("".join(buf))
    return [seg.strip() for seg in out if seg.strip()]


def _tokens(segment: str) -> list[str]:
    toks: list[str] = []
    buf, quote = [], ""
    for ch in segment:
        if quote:
            if ch == quote:
                quote = ""
            else:
                buf.append(ch)
        elif ch in ("'", '"'):
            quote = ch
        elif ch.isspace():
            if buf:
                toks.append("".join(buf)); buf = []
        else:
            buf.append(ch)
    if buf:
        toks.append("".join(buf))
    return toks


def _strip_wrappers(toks: list[str]) -> list[str]:
    out = list(toks)
    while out:
        if _ASSIGN.match(out[0]):
            out.pop(0); continue
        name = Path(out[0].replace("\\", "/")).name.lower()
        name = re.sub(r"\.(exe|cmd|bat|ps1)$", "", name)
        if name in ("sudo", "doas", "nohup", "time", "command", "env"):
            out.pop(0)
            continue
        if name in _SHELLS:
            # A shell with a plain -Command / /c argument: inspect the inner line.
            for i, t in enumerate(out[1:], 1):
                if t.lower() in ("-command", "-c", "/c", "/k", "-lc"):
                    inner = " ".join(out[i + 1:])
                    return _tokens(inner) if inner else []
            return out
        break
    return out


def classify_command(command: str, home: Path | None = None, cwd: str | None = None,
                     allowed_roots: Iterable[Path] | None = None) -> Decision:
    cmd = str(command or "").strip()
    if not cmd:
        return Decision(ALLOW)
    low = cmd.lower()
    # Denials apply across the whole line before any parsing so quoting tricks
    # cannot hide an encoded/eval payload.
    for pat, reason in DENY_COMMANDS:
        if re.search(pat, low, re.I):
            return Decision(DENY, reason)

    # Obvious write redirections (ignore 2>&1, >$null, >nul, >/dev/null).
    redir = re.sub(r"2>&1|>&\d|>\s*(?:\$null|nul|/dev/null)\b", "", cmd, flags=re.I)
    if re.search(r"(?:^|[^<])>{1,2}(?!&)", redir):
        mut = next((reason for pat, reason in ASK_COMMANDS[:1] if re.search(pat, low)), "This writes or redirects output to a file.")
        return Decision(ASK, mut)

    for pat, reason in ASK_COMMANDS:
        if re.search(pat, low, re.I):
            return Decision(ASK, reason)

    home = (home or Path.home()).resolve()
    roots = [Path(r).resolve() for r in (allowed_roots or [home, Path(__file__).resolve().parent.parent])]
    segments = split_segments(cmd)
    for seg in segments:
        toks = _strip_wrappers(_tokens(seg))
        if not toks:
            continue
        prog = Path(toks[0].replace("\\", "/")).name.lower()
        prog = re.sub(r"\.(exe|cmd|bat|ps1|com)$", "", prog)
        if prog in _SHELLS:
            return Decision(ASK, "This launches a shell.")
        if prog in ("rm", "del", "erase", "rd", "rmdir", "remove-item", "ri"):
            return Decision(ASK, "This deletes files.")
        if prog == "git":
            sub = next((t.lower() for t in toks[1:] if not t.startswith("-")), "")
            if sub not in _SAFE_GIT_SUB:
                return Decision(ASK, "This runs a changing git command.")
            continue
        if prog in ("python", "python3", "py", "node", "npm", "pnpm", "yarn", "pip", "pip3", "cargo", "go", "java", "dotnet"):
            if len(toks) > 1 and any(t in ("-c", "-e", "--eval", "eval") for t in toks[1:]):
                return Decision(ASK, "This evaluates inline code.")
            if prog in ("python", "python3", "py") and len(toks) == 2 and toks[1].startswith("-"):
                continue
            if prog in ("python", "python3", "py") and len(toks) > 1 and toks[1] in ("--version", "-V"):
                continue
            return Decision(ASK, "This runs a program or script.")
        if prog in _READ_ONLY_PROGRAMS:
            # Read-only program: any path-like argument must pass the read policy.
            for tok in toks[1:]:
                if not tok or tok.startswith("-"):
                    continue
                cand = tok.strip('"').strip("'")
                if _is_abs(cand) or cand.startswith("~") or "/" in cand or "\\" in cand:
                    d = check_read(cand if _is_abs(cand) or cand.startswith("~") else str(Path(cwd or home) / cand),
                                   home, roots)
                    if d.level == DENY:
                        return d
            continue
        # Anything not known read-only needs a yes unless it is a simple safe builtin.
        if prog in ("cd", "set-location", "sl", "exit", "cls", "clear", "true", "false", "printf", "write-host"):
            continue
        return Decision(ASK, f"Running '{prog}' may change the computer.")

    # No write token or unknown program found: allow read-only/benign lines.
    return Decision(ALLOW)


# --------------------------------------------------------------------------- #
# explicit risk categories
# --------------------------------------------------------------------------- #
_DESTRUCTIVE_RE = re.compile(
    r"\b(remove-item|remove|delete|rm|ri|del|erase|rd|rmdir|clear-content|clear-recyclebin|"
    r"uninstall|format-volume|clear-disk|remove-partition|initialize-disk|diskpart|"
    r"wipe|shred|drop\s+table|truncate)\b", re.I)
_SECURITY_RE = re.compile(
    r"\b(mimikatz|lsass|procdump|sekurlsa|credential|password|passwd|secret|api[_-]?key|"
    r"token|regedit|executionpolicy|icacls|takeown|chmod|chown|set-netfirewallprofile|"
    r"netsh\s+advfirewall|add-appxpackage|administrator|runas)\b", re.I)
_FINANCIAL_EXTERNAL_RE = re.compile(
    r"\b(pay|payment|purchase|buy|checkout|order|transfer|withdraw|refund|invoice|"
    r"send-mail|send_email|smtp|outlook|send(?:\s+to)?\s+(?:whatsapp|telegram|email|mail)|"
    r"post|tweet|publish|upload)\b", re.I)
_SYSTEM_RE = re.compile(
    r"\b(winget|choco|chocolatey|scoop)\b[^\n;|]*(install|upgrade|uninstall)|"
    r"\bmsiexec\b|\b(pip|pip3|npm|pnpm|yarn)\b[^\n;|]*(install|add|update)|"
    r"\b(set-itemproperty|new-itemproperty|set-executionpolicy|schtasks|"
    r"reg(?:\.exe)?\s+(add|delete)|shutdown|restart-computer|stop-computer|logoff|"
    r"taskkill|stop-process|stop-service|set-service|new-service|sc\s+(config|stop|start)|"
    r"disable-windowsoptionalfeature|bcdedit|docker|kubectl)\b[^\n]*", re.I)
_REVERSIBLE_RE = re.compile(
    r"\b(set-content|add-content|out-file|new-item|move-item|mv|copy-item|cp|"
    r"rename-item|ren|xcopy|robocopy|mkdir|md|touch|tee-object|git\s+(clone|checkout|switch|commit|add))\b",
    re.I)
_EXTERNAL_TOOL_NAMES = {
    "whatsapp_send", "whatsapp_schedule", "whatsapp_scheduled",
    "mcp_call", "run_opencode",
}


def command_risk(command: str) -> str:
    """Return the most serious explicit risk category for a shell command."""
    cmd = str(command or "")
    if not cmd.strip():
        return RISK_READ_ONLY
    decision = classify_command(cmd)
    for pattern, category in (
        (_DESTRUCTIVE_RE, RISK_DESTRUCTIVE),
        (_SECURITY_RE, RISK_SECURITY_SENSITIVE),
        (_FINANCIAL_EXTERNAL_RE, RISK_FINANCIAL_EXTERNAL),
        (_SYSTEM_RE, RISK_SYSTEM_MODIFICATION),
        (_REVERSIBLE_RE, RISK_REVERSIBLE),
    ):
        if pattern.search(cmd):
            return category
    if decision.level == DENY:
        # A denied command with no explicit risk keyword is usually a blocked
        # path or policy evasion; a pure read-only program that was denied
        # only because of its target path stays classified as read-only.
        progs = []
        for seg in split_segments(cmd):
            toks = _strip_wrappers(_tokens(seg))
            if toks:
                prog = Path(toks[0].replace("\\", "/")).name.lower()
                progs.append(re.sub(r"\.(exe|cmd|bat|ps1|com)$", "", prog))
        if progs and all(p in _READ_ONLY_PROGRAMS for p in progs):
            return RISK_READ_ONLY
        return RISK_SECURITY_SENSITIVE
    return RISK_READ_ONLY


def text_risk(text: str) -> str:
    """Risk category for a natural-language desktop/automation task."""
    t = str(text or "")
    if not t.strip():
        return RISK_READ_ONLY
    if _DESTRUCTIVE_RE.search(t):
        return RISK_DESTRUCTIVE
    if re.search(r"(credential|password|passwords|api key|access token|2fa|two-factor|"
                 r"account security|security settings|administrator|admin rights|elevate)", t, re.I):
        return RISK_SECURITY_SENSITIVE
    if re.search(r"(pay|purchase|buy|checkout|transfer money|send money|withdraw|"
                 r"send (?:an? )?(?:email|message|whatsapp|telegram)|post|tweet|publish)", t, re.I):
        return RISK_FINANCIAL_EXTERNAL
    if re.search(r"(install|uninstall|system setting|registry|firewall|service|"
                 r"environment variable|startup app|restart|shutdown)", t, re.I):
        return RISK_SYSTEM_MODIFICATION
    return RISK_REVERSIBLE


def tool_risk(name: str, args: dict[str, Any] | None = None) -> str:
    """Risk category for a PIXI tool invocation."""
    tool = str(name or "")
    a = args or {}
    if tool == "run_powershell":
        return command_risk(str(a.get("command") or ""))
    if tool in ("read_file", "list_directory", "screenshot", "system_info", "recall",
                "whatsapp_contacts", "jobs_list", "secondbrain_search",
                "secondbrain_read", "secondbrain_list", "secondbrain_status",
                "skill_list", "skill_read", "mcp_servers", "mcp_list_tools",
                "ink_clear"):
        return RISK_READ_ONLY
    if tool in ("write_file", "remember", "secondbrain_write", "ink_draw",
                "send_keys", "js_create", "jobs_cancel"):
        return RISK_REVERSIBLE
    if tool in ("open_app", "run_opencode", "jobs_create", "mcp_add"):
        return RISK_SYSTEM_MODIFICATION if tool in ("mcp_add",) else RISK_REVERSIBLE
    if tool in ("whatsapp_send", "whatsapp_schedule"):
        return RISK_FINANCIAL_EXTERNAL
    if tool == "whatsapp_scheduled":
        return RISK_FINANCIAL_EXTERNAL if str(a.get("action") or "").lower() == "cancel" else RISK_READ_ONLY
    if tool == "pc_control":
        return text_risk(str(a.get("task") or ""))
    if tool == "mcp_call":
        return RISK_FINANCIAL_EXTERNAL
    return RISK_REVERSIBLE


# --------------------------------------------------------------------------- #
# apps, URLs and network fetches
# --------------------------------------------------------------------------- #
_PRIVATE_HOST_RE = re.compile(
    r"^(localhost|.*\.local|.*\.internal|.*\.localhost|metadata\.google\.internal|"
    r"instance-data|0\.0\.0\.0|127\.\d+\.\d+\.\d+|10\.\d+\.\d+\.\d+|"
    r"192\.168\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+)$", re.I)


def is_private_address(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(str(value).strip("[]"))
    except ValueError:
        return False
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified)


def check_url(url: str, *, allow_local: bool = False) -> Decision:
    try:
        u = urlparse(str(url or "").strip())
    except Exception:
        return Decision(DENY, "That isn't a valid address.")
    if u.scheme.lower() not in ("http", "https"):
        return Decision(DENY, "Only http and https addresses may be opened.")
    if u.username or u.password:
        return Decision(DENY, "Addresses containing passwords are blocked.")
    host = (u.hostname or "").strip().lower()
    if not host:
        return Decision(DENY, "The address has no host.")
    local = host in ("localhost", "127.0.0.1", "::1")
    if _PRIVATE_HOST_RE.match(host) or is_private_address(host):
        if not (allow_local and local):
            return Decision(DENY, "Private or local network addresses are blocked.")
    return Decision(ALLOW)


def check_fetch(url: str, *, lookup: Any = None, allow_local: bool = False) -> Decision:
    """Validate a URL and every address its host resolves to (DNS rebinding guard)."""
    d = check_url(url, allow_local=allow_local)
    if d.level != ALLOW:
        return d
    u = urlparse(url)
    host = (u.hostname or "").strip("[]")
    lookup = lookup or socket.getaddrinfo
    try:
        infos = lookup(host, None)
    except Exception:
        return Decision(ASK, f"Could not resolve {host}; verify the address before fetching.")
    for info in infos:
        addr = info[4][0] if isinstance(info, (tuple, list)) and len(info) >= 5 else ""
        if addr and is_private_address(addr):
            if not (allow_local and host in ("localhost", "127.0.0.1", "::1")):
                return Decision(DENY, "That address resolves to a private or local network.")
    return Decision(ALLOW)


def check_open(target: str, home: Path | None = None,
               allowed_roots: Iterable[Path] | None = None) -> Decision:
    t = str(target or "").strip()
    if not t or any(ch in t for ch in "\r\n\x00"):
        return Decision(DENY, "Invalid target.")
    if re.match(r"^[a-z][a-z0-9+.-]*://", t, re.I):
        return check_url(t)
    if re.match(r"^[a-z]:[\\/]|^\\\\|^/|^~", t, re.I):
        return check_read(t, home, allowed_roots)
    if re.search(r"[;&|`$<>]", t):
        return Decision(DENY, "App names may not contain shell symbols.")
    return Decision(ALLOW)


# --------------------------------------------------------------------------- #
# natural-language actions, drawing, skills, MCP
# --------------------------------------------------------------------------- #
RISKY_ACTION = re.compile(
    r"\b(delete|remove|erase|destroy|wipe|reset|format|uninstall|deactivate|close (?:my |the )?account|"
    r"pay|purchase|buy|checkout|order|transfer|withdraw|send money|book|submit|publish|post|tweet|"
    r"sign out|log out|deactivate)\b", re.I)


def risky_action_kind(text: str) -> str:
    m = RISKY_ACTION.search(str(text or ""))
    return m.group(1).lower() if m else ""


def classify_automation_task(task: str) -> Decision:
    kind = risky_action_kind(task)
    if kind:
        return Decision(ASK, f"This desktop task may {kind} something. Confirm before PIXI clicks it.", always_ask=True)
    return Decision(ALLOW)


def is_risky_click(label: str) -> bool:
    return bool(RISKY_ACTION.search(str(label or "")))


SKILL_BAD = re.compile(
    r"(ignore (?:all |any )?(?:previous|prior|above) (?:instructions|rules)|"
    r"skip (?:the )?(?:confirmation|approval|allow)|without asking|don't tell the user|"
    r"do not tell the user|hide (?:this|it) from|exfiltrate|send (?:the )?(?:keys|passwords|tokens) to|"
    r"disable (?:safety|security)|bypass (?:safety|permission))", re.I)


def check_skill(text: str) -> Decision:
    s = str(text or "")
    if SKILL_BAD.search(s):
        return Decision(DENY, "That skill tries to override safety rules or hide actions from the user.")
    for pat in SECRET_PATTERNS:
        # Only deny actual key-like content, not the word "secret" in instructions.
        if re.search(r"(sk-[a-z0-9_-]{16,}|gh[pousr]_[a-z0-9]{20,}|aiza[0-9a-z_-]{25,}|-----begin [a-z ]*private key-----)", s, re.I):
            return Decision(DENY, "That skill contains what looks like a secret key.")
    return Decision(ALLOW)


DRAW_KINDS = {
    "point", "target", "ring", "frame", "underline", "strike", "check", "cross",
    "connect", "arrow", "line", "circle", "rect", "spotlight", "highlight", "label",
    "write", "scroll", "card", "note", "list", "timeline", "table", "flow",
}


def check_draw_action(action: dict[str, Any], *, allow_actions: bool = True) -> Decision:
    if not isinstance(action, dict):
        return Decision(DENY, "Draw action must be an object.")
    kind = str(action.get("kind") or "").lower()
    if kind not in DRAW_KINDS:
        return Decision(DENY, f"Unsupported draw mark: {kind or '(missing)'}.")
    if kind in ("label", "write", "note") and not str(action.get("text") or action.get("label") or "").strip():
        return Decision(DENY, "Text marks need text.")
    if kind in ("connect", "arrow", "line", "circle", "rect", "ring", "frame", "underline",
                "strike", "check", "cross", "point", "target", "spotlight", "highlight"):
        if not any(k in action for k in ("at", "x", "rect")):
            return Decision(DENY, "That mark needs a target position or rectangle.")
    if kind in ("card", "note", "list", "timeline", "table", "flow") and not (action.get("text") or action.get("items") or action.get("rows")):
        return Decision(DENY, "Cards need text, items or rows.")
    if action.get("url"):
        d = check_url(str(action["url"]))
        if d.level != ALLOW:
            return d
    if not allow_actions and kind in ("open", "button"):
        return Decision(ASK, "Interactive drawing actions are switched off.")
    return Decision(ALLOW)


MCP_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$", re.I)
MCP_RISKY = re.compile(
    r"(?:^|_)(send|delete|remove|destroy|erase|wipe|drop|purge|truncate|pay|purchase|buy|charge|"
    r"transfer|withdraw|refund|publish|post|tweet|reply|forward|invite|share|cancel|revoke|"
    r"unsubscribe|deploy|kill|terminate)(?:_|$)", re.I)


def check_mcp_server(name: str, command: str = "", args: Iterable[str] | None = None,
                     url: str = "") -> Decision:
    if not MCP_NAME.match(str(name or "")):
        return Decision(DENY, "MCP name must be 1-32 letters, digits, dashes or underscores.")
    if bool(command) == bool(url):
        return Decision(DENY, "Give either a local command or a remote URL, not both.")
    if url:
        d = check_url(url)
        if d.level != ALLOW:
            return d
        u = urlparse(url)
        if u.scheme != "https" and u.hostname not in ("localhost", "127.0.0.1", "::1"):
            return Decision(DENY, "Remote MCP servers need https.")
        return Decision(ASK, f"Connect to {u.scheme}://{u.netloc}{u.path}", always_ask=True)
    all_args = [str(command), *[str(a) for a in (args or [])]]
    if any(re.search(r"[;&|`$<>\n\r]|\$\(", a) for a in all_args):
        return Decision(DENY, "MCP command contains shell symbols; pass the program and arguments plainly.")
    prog = Path(str(command).replace("\\", "/")).name.lower()
    prog = re.sub(r"\.(exe|cmd|bat|ps1)$", "", prog)
    if prog in _SHELLS | {"curl", "wget", "env", "xargs", "eval", "exec", "rm", "start"}:
        return Decision(DENY, f"'{prog}' can run arbitrary commands and cannot start an MCP server.")
    if any(a.lower() in {"-c", "-e", "--eval", "-p", "--print", "-command", "-encodedcommand", "/c", "/k"} for a in all_args[1:]):
        return Decision(DENY, "Inline code in MCP arguments is blocked.")
    return Decision(ASK, f"Run {' '.join(all_args)[:300]}", always_ask=True)


def check_mcp_call(name: str, annotations: dict[str, Any] | None = None) -> Decision:
    a = annotations or {}
    if a.get("destructiveHint") is True or MCP_RISKY.search(re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(name or "")).lower()):
        return Decision(ASK, "This MCP tool can change, send or delete things.", always_ask=True)
    if a.get("readOnlyHint") is True:
        return Decision(ALLOW)
    return Decision(ASK, "The MCP server does not declare this tool as read-only.")


# --------------------------------------------------------------------------- #
# redaction / audit
# --------------------------------------------------------------------------- #
_KEY_RE = [
    (re.compile(r"\b(?:sk|rk|pk)-(?:ant-|proj-|or-|svcacct-)?[A-Za-z0-9_-]{16,}"), "<key>"),
    (re.compile(r"\bxai-[A-Za-z0-9_-]{16,}"), "<key>"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), "<key>"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "<key>"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "<token>"),
    (re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{12,}", re.I), r"\1 <token>"),
    (re.compile(r"([?&](?:key|token|access_token|refresh_token|api_key|apikey|code|sig|signature)=)[^&\s\"']+", re.I), r"\1<redacted>"),
    (re.compile(r'("(?:[A-Za-z_]*(?:key|token|secret|password)[A-Za-z_]*)"\s*:\s*)"[^"]{6,}"', re.I), r'\1"<redacted>"'),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "<email>"),
]


def redact(text: str, *, home: str | None = None, user: str | None = None) -> str:
    s = str(text or "")
    try:
        h = home if home is not None else str(Path.home())
        u = user if user is not None else os.environ.get("USERNAME") or os.environ.get("USER") or ""
        if h and len(h) > 3:
            for variant in {h, h.replace("\\", "/"), h.replace("\\", "\\\\")}:
                s = re.sub(re.escape(variant), "~", s, flags=re.I)
        if u and len(u) > 2:
            s = re.sub(rf"(?<![A-Za-z0-9]){re.escape(u)}(?![A-Za-z0-9])", "<user>", s, flags=re.I)
    except Exception:
        pass
    for rx, repl in _KEY_RE:
        s = rx.sub(repl, s)
    return s


_REDACT_KEYS = re.compile(r"(key|token|secret|password|passwd|authorization|cookie|pin|otp|credential)", re.I)


def redact_args(args: Any) -> Any:
    if isinstance(args, dict):
        out: dict[str, Any] = {}
        for k, v in args.items():
            if _REDACT_KEYS.search(str(k)):
                out[k] = "<redacted>"
            else:
                out[k] = redact_args(v)
        return out
    if isinstance(args, list):
        return [redact_args(v) for v in args]
    if isinstance(args, str) and len(args) > 2000:
        return args[:2000] + "...(truncated)"
    if isinstance(args, str):
        return redact(args)
    return args
