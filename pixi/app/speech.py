"""Speech preparation for PIXI's voice.

Turns model replies into clean spoken prose (no code fences, markdown marks,
URLs read aloud as gibberish), splits long replies into sentence-sized beats
so TTS starts quickly and barge-in can stop on a sentence boundary, and offers
short thinking/acknowledgement beats for natural turn-taking.
"""
from __future__ import annotations

import re
from typing import Iterable

_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.I)
_FENCE_RE = re.compile(r"```[\s\S]*?```|~~~[\s\S]*?~~~")
_INLINE_CODE_RE = re.compile(r"`([^`]*)`")
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_HTML_RE = re.compile(r"<[^>]+>")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s*", re.M)
_BULLET_RE = re.compile(r"^\s{0,3}(?:[-*+•]|\d{1,3}[.)])\s+", re.M)
_TABLE_SEP_RE = re.compile(r"^\s*\|?[\s:|-]{3,}\|?\s*$", re.M)
_EMPH_RE = re.compile(r"(\*\*|__|~~|(?<!\w)[*_](?=\S)|(?<=\S)[*_](?!\w))")
_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]+", re.UNICODE
)
_SPACE_RE = re.compile(r"[ \t\f\v]+")
_WS_RE = re.compile(r"\s+")

_ABBREV = {
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc", "e.g", "i.e",
    "no", "fig", "approx", "dept", "est", "inc", "ltd", "co", "jan", "feb", "mar",
    "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec", "a.m", "p.m",
}

_FILLERS = {
    "thinking": ["Let me think about that.", "One moment.", "Checking now."],
    "working": ["On it.", "Working on that now.", "Give me a second."],
    "searching": ["Looking that up.", "Searching now."],
    "ack": ["Got it.", "Okay.", "Right."],
    "sorry": ["Sorry about that.", "My apologies."],
}


def prose(text: str, *, keep_code: bool = False) -> str:
    """Strip formatting that sounds bad when read aloud."""
    s = str(text or "")
    if not s.strip():
        return ""
    s = _FENCE_RE.sub(" code block " if keep_code else " ", s)
    s = _IMAGE_RE.sub("", s)
    s = _LINK_RE.sub(r"\1", s)
    s = _URL_RE.sub("", s)
    s = _HTML_RE.sub(" ", s)
    s = _INLINE_CODE_RE.sub(r"\1", s)
    s = _HEADING_RE.sub("", s)
    s = _BULLET_RE.sub("", s)
    s = _TABLE_SEP_RE.sub("", s)
    s = s.replace("|", ", ")
    s = _EMPH_RE.sub("", s)
    s = _EMOJI_RE.sub(" ", s)
    s = s.replace("\u2014", ", ").replace("\u2013", ", ")
    s = s.replace("\r", "\n")
    s = _SPACE_RE.sub(" ", s)
    lines = [_WS_RE.sub(" ", line).strip() for line in s.split("\n")]
    s = "\n".join(line for line in lines if line)
    s = s.replace("\n", ". ")
    s = re.sub(r"\.\s*\.", ".", s)
    s = re.sub(r"\s+([,.;:!?])", r"\1", s)
    s = _WS_RE.sub(" ", s).strip()
    return s


def normalize_pronunciation(text: str) -> str:
    s = str(text or "")
    s = re.sub(r"\bP\.?I\.?X\.?I\.?\b", "Piksee", s, flags=re.I)
    s = re.sub(r"\bMira\b", "Meera", s)
    return s


def prepare(text: str, max_chars: int = 1200) -> str:
    out = normalize_pronunciation(prose(text))
    if max_chars and len(out) > max_chars:
        cut = out[:max_chars]
        # Prefer ending at the last sentence boundary.
        m = list(re.finditer(r"[.!?۔؟](?:\s|$)", cut))
        if m and m[-1].end() > max_chars // 2:
            cut = cut[:m[-1].end()].strip()
        out = cut.rstrip(",;: ") + ("..." if not re.search(r"[.!?۔؟]$", cut.strip()) else "")
    return out.strip()


def split_sentences(text: str) -> list[str]:
    s = str(text or "").strip()
    if not s:
        return []
    out: list[str] = []
    buf: list[str] = []
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        buf.append(ch)
        if ch in ".!?۔؟":
            # Consume repeated terminators/quotes.
            j = i + 1
            while j < n and s[j] in ".!?۔؟\"')]":
                buf.append(s[j])
                j += 1
            if ch == ".":
                word = re.search(r"([A-Za-z.]+)$", "".join(buf[:-1]))
                token = (word.group(1) if word else "").lower().strip(".")
                # Abbreviations, initials and decimals don't end a sentence.
                if token in _ABBREV or (len(token) == 1 and token.isalpha()):
                    i = j
                    continue
                if j >= n or not (s[j].isspace()):
                    i = j
                    continue
            out.append("".join(buf).strip())
            buf = []
            i = j
            while i < n and s[i].isspace():
                i += 1
            continue
        if ch in "\n\r":
            seg = "".join(buf).strip()
            if seg:
                out.append(seg)
            buf = []
            i += 1
            continue
        i += 1
    rest = "".join(buf).strip()
    if rest:
        out.append(rest)
    return [o for o in out if o]


def beats(text: str, max_chars: int = 180) -> list[str]:
    """Split text into short spoken beats suitable for streaming TTS."""
    s = prose(text) if ("\n" in str(text or "") or "**" in str(text or "") or "```" in str(text or "")) else str(text or "").strip()
    if not s:
        return []
    max_chars = max(40, int(max_chars or 180))
    chunks: list[str] = []
    for sent in split_sentences(s):
        if len(sent) <= max_chars:
            chunks.append(sent)
            continue
        # Break long sentences at commas/semicolons/colons, then at word limits.
        parts = re.split(r"(?<=[,;:،؛])\s+", sent)
        cur = ""
        for part in parts:
            if not part:
                continue
            if cur and len(cur) + 1 + len(part) > max_chars:
                chunks.append(cur.strip())
                cur = part
            else:
                cur = f"{cur} {part}".strip()
            while len(cur) > max_chars:
                cut = cur.rfind(" ", 0, max_chars)
                if cut <= 0:
                    cut = max_chars
                chunks.append(cur[:cut].strip())
                cur = cur[cut:].strip()
        if cur.strip():
            chunks.append(cur.strip())
    return [c for c in chunks if c]


def chunks(text: str, *, max_chars: int = 900, beat_chars: int = 180) -> list[str]:
    """Full TTS plan: cleaned prose, split into beats, capped at max_chars total."""
    clean = prepare(text, max_chars=max_chars)
    if not clean:
        return []
    out: list[str] = []
    used = 0
    for beat in beats(clean, max_chars=beat_chars):
        if used + len(beat) + 1 > max_chars:
            remain = max_chars - used
            if remain > 0:
                out.append(beat[:remain].rstrip())
            break
        out.append(beat)
        used += len(beat) + 1
    return out


def filler(kind: str = "thinking", turn: int = 0) -> str:
    """A short natural beat before a slower reply (deterministic per turn)."""
    options = _FILLERS.get(str(kind or "thinking").lower()) or _FILLERS["thinking"]
    return options[int(turn or 0) % len(options)]


def beats_with_fillers(text: str, mood: str = "") -> list[dict[str, str]]:
    """Return beats with an optional short filler beat first for slow work."""
    out = [{"kind": "speech", "text": b} for b in beats(text)]
    if not out:
        return out
    return out


def estimate_seconds(text: str) -> float:
    words = len(re.findall(r"\S+", str(text or "")))
    return round(max(0.5, words / 2.7), 2)
