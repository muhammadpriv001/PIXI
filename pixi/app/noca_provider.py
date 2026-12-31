"""Loopback OpenAI-compatible model-chain proxy for NVIDIA NOCA.

Mirrors PIXI's OpenCode model-chaining pattern so NOCA can run on free/mixed
OpenAI-compatible models with automatic quota/rate-limit cooldown and fallback:

  NOCA (noca-agent) -> http://127.0.0.1:<PIXI_PORT>/api/noca/v1/chat/completions
                    -> tries NOCA_MODEL, then each entry in NOCA_MODELS in order:
                       openrouter/<model>  (OPENROUTER_API_KEY)
                       nvidia/<model>      (NVIDIA_API_KEY)
                       groq/<model>        (GROQ_API_KEY)
                       gemini/<model>      (GEMINI_API_KEY)
                       custom/<model>      (NOCA_API_BASE_URL + NOCA_API_KEY)

Only loopback clients can reach this route (enforced in ``main.py``).
"""
from __future__ import annotations

import base64
import io
import json
import logging
import time
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, StreamingResponse

from . import config

log = logging.getLogger("pixi.noca_provider")

# (endpoint_url, headers, body, label, chain_key)
Candidate = tuple[str, dict[str, str], dict[str, Any], str, str]

_COOLDOWNS: dict[str, float] = {}
# Cache Gemini 3/3.5 thought_signatures by tool_call_id so multi-turn tool replay
# preserves the exact signature (falling back to Google's documented bypass token).
_GEMINI_THOUGHT_SIGS: dict[str, str] = {}
_GEMINI_SKIP_SIG = "skip_thought_signature_validator"

_PROVIDER_BASES: dict[str, str] = {
    "opencode": "https://opencode.ai/zen/v1",
    "kilo": "https://api.kilo.ai/api/gateway",
    "openrouter": "https://openrouter.ai/api/v1",
    "nvidia": "https://integrate.api.nvidia.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "openai": "https://api.openai.com/v1",
}

_OPENCODE_AUTH_JSON = Path.home() / ".local" / "share" / "opencode" / "auth.json"


def _auth_json_key(provider: str) -> str:
    """Read a stored API key from OpenCode's local auth.json when env var is blank."""
    try:
        if not _OPENCODE_AUTH_JSON.exists():
            return ""
        data = json.loads(_OPENCODE_AUTH_JSON.read_text(encoding="utf-8", errors="ignore"))
        item = data.get(provider) if isinstance(data, dict) else None
        if isinstance(item, dict):
            return str(item.get("key") or item.get("apiKey") or item.get("access") or "").strip()
        if isinstance(item, str):
            return item.strip()
    except Exception:
        pass
    return ""


def _is_placeholder(value: str) -> bool:
    v = (value or "").strip()
    if not v:
        return True
    upper = v.upper()
    return upper.startswith("YOUR_") or upper in ("CHANGEME", "REPLACE_ME", "<API_KEY>")


def _provider_credentials(provider: str) -> tuple[str, str, dict[str, str]]:
    """Return (base_url, api_key, extra_headers) for a provider prefix."""
    p = (provider or "").strip().lower()
    if p == "colab":
        try:
            from . import colab_gateway
            if colab_gateway.is_vllm_ready():
                return colab_gateway.vllm_base_url(), "colab-local", {}
        except Exception:
            pass
        return "", "", {}
    if p == "opencode":
        key = config.OPENCODE_API_KEY or _auth_json_key("opencode")
        base = config.OPENCODE_BASE_URL or _PROVIDER_BASES["opencode"]
        return base, key, {}
    if p == "kilo":
        key = config.KILO_API_KEY or _auth_json_key("kilo")
        base = config.KILO_BASE_URL or _PROVIDER_BASES["kilo"]
        return base, key, {}
    if p == "openrouter":
        key = config.OPENROUTER_API_KEY or _auth_json_key("openrouter")
        extra = {
            "HTTP-Referer": "http://127.0.0.1",
            "X-Title": "PIXI NOCA",
        }
        return _PROVIDER_BASES["openrouter"], key, extra
    if p == "nvidia":
        return _PROVIDER_BASES["nvidia"], config.NVIDIA_API_KEY, {}
    if p == "groq":
        return config.GROQ_BASE_URL, config.GROQ_API_KEY, {}
    if p in ("gemini", "google"):
        key = config.GEMINI_API_KEY or _auth_json_key("google") or _auth_json_key("gemini")
        return _PROVIDER_BASES["gemini"], key, {}
    if p == "openai":
        base = config.NOCA_API_BASE_URL or _PROVIDER_BASES["openai"]
        return base, config.NOCA_API_KEY, {}
    # "custom" or bare model id -> explicit NOCA_API_BASE_URL + NOCA_API_KEY
    return config.NOCA_API_BASE_URL, config.NOCA_API_KEY, {}


def _split_spec(spec: str) -> tuple[str, str]:
    raw = (spec or "").strip()
    if "/" in raw:
        prefix, rest = raw.split("/", 1)
        p = prefix.strip().lower()
        if p in ("colab", "opencode", "kilo", "openrouter", "nvidia", "groq", "gemini", "google", "openai", "custom"):
            model_id = rest.strip()
            if p == "colab" and model_id.lower() in ("auto", "default", "vllm"):
                try:
                    from . import colab_gateway
                    model_id = colab_gateway.vllm_model()
                except Exception:
                    model_id = config.COLAB_VLLM_MODEL
            return ("gemini" if p == "google" else p), model_id
    return "custom", raw


def ordered_specs() -> list[str]:
    """Return deduplicated [colab/auto (when live)] + [NOCA_MODEL] + NOCA_MODELS chain."""
    seen: set[str] = set()
    out: list[str] = []
    try:
        from . import colab_gateway
        if colab_gateway.is_vllm_ready():
            out.append("colab/auto")
            seen.add("colab/auto")
    except Exception:
        pass
    primary = (config.NOCA_MODEL or "").strip()
    for item in ([primary] if primary else []) + list(config.NOCA_MODELS or []):
        s = str(item or "").strip()
        if not s or _is_placeholder(s):
            continue
        key = s.lower()
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out


def configured_chain() -> list[dict[str, str]]:
    """List every model in the NOCA chain that currently has a valid API key."""
    active: list[dict[str, str]] = []
    now = time.time()
    for spec in ordered_specs():
        provider, model_id = _split_spec(spec)
        if not model_id:
            continue
        base, key, _ = _provider_credentials(provider)
        if _is_placeholder(base) or _is_placeholder(key):
            continue
        cd_until = _COOLDOWNS.get(spec.lower(), 0.0)
        active.append({
            "spec": spec,
            "provider": provider,
            "model": model_id,
            "base_url": base.rstrip("/"),
            "cooldown_remaining": str(max(0, int(cd_until - now))),
        })
    return active


def available() -> bool:
    return len(configured_chain()) > 0


def reset_cooldowns() -> None:
    _COOLDOWNS.clear()


def _mark_cooldown(chain_key: str, status_code: int = 0) -> None:
    if status_code in (401, 402, 403, 404):
        _COOLDOWNS[chain_key.lower()] = time.time() + float(max(60, config.NOCA_MODEL_COOLDOWN))
    elif status_code in (429, 500, 502, 503, 504) or status_code == 0:
        # Short cooldown for transient rate-limit / upstream gateway blips so
        # healthy free models recover within the same multi-step NOCA task.
        _COOLDOWNS[chain_key.lower()] = time.time() + 20.0


def _compress_large_png_url(url: str) -> str:
    """Re-encode large base64 PNG screenshots as JPEG at the EXACT same pixel
    dimensions so free vision gateways respond in seconds without changing
    coordinate geometry."""
    prefix = "data:image/png;base64,"
    if not isinstance(url, str) or not url.startswith(prefix) or len(url) < 150_000:
        return url
    try:
        from PIL import Image

        raw = base64.b64decode(url[len(prefix):])
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=75, optimize=True)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return url


def _cache_gemini_thought_signatures(data: dict[str, Any]) -> None:
    choices = data.get("choices")
    if not isinstance(choices, list):
        return
    for ch in choices:
        if not isinstance(ch, dict):
            continue
        msg = ch.get("message")
        if not isinstance(msg, dict):
            continue
        msg_sig = ""
        ec = msg.get("extra_content")
        if isinstance(ec, dict) and isinstance(ec.get("google"), dict):
            msg_sig = str(ec["google"].get("thought_signature") or "")
        tcs = msg.get("tool_calls")
        if not isinstance(tcs, list):
            continue
        for tc in tcs:
            if not isinstance(tc, dict):
                continue
            tc_id = str(tc.get("id") or "")
            if not tc_id:
                continue
            tc_sig = ""
            tec = tc.get("extra_content")
            if isinstance(tec, dict) and isinstance(tec.get("google"), dict):
                tc_sig = str(tec["google"].get("thought_signature") or "")
            sig = tc_sig or msg_sig
            if sig:
                if len(_GEMINI_THOUGHT_SIGS) > 512:
                    _GEMINI_THOUGHT_SIGS.clear()
                _GEMINI_THOUGHT_SIGS[tc_id] = sig


def _sanitize_messages_for_gemini(msgs: list[Any]) -> list[Any]:
    """Adapt OpenAI chat history for Google Gemini's OpenAI-compatible endpoint:
    1. Restore (or inject bypass) extra_content.google.thought_signature on
       assistant tool_calls so Gemini 3/3.5 never returns HTTP 400.
    2. Move image_url parts out of role='tool' messages into a following
       role='user' message (Gemini rejects image_url inside role='tool')."""
    out_msgs: list[Any] = []
    pending_images: list[dict[str, Any]] = []

    def _flush_pending_images() -> None:
        if not pending_images:
            return
        out_msgs.append({
            "role": "user",
            "content": [
                {"type": "text", "text": "Screenshot captured by the previous tool call:"},
                *pending_images,
            ],
        })
        pending_images.clear()

    for m in msgs:
        if not isinstance(m, dict):
            out_msgs.append(m)
            continue
        role = str(m.get("role") or "")
        if role != "tool" and pending_images:
            _flush_pending_images()

        if role == "assistant":
            m_copy = {k: v for k, v in m.items() if k != "reasoning_content"}
            tcs = m_copy.get("tool_calls")
            if isinstance(tcs, list) and tcs:
                new_tcs = []
                for tc in tcs:
                    if not isinstance(tc, dict):
                        new_tcs.append(tc)
                        continue
                    tc_copy = dict(tc)
                    tc_id = str(tc_copy.get("id") or "")
                    ec = dict(tc_copy.get("extra_content") or {}) if isinstance(tc_copy.get("extra_content"), dict) else {}
                    gg = dict(ec.get("google") or {}) if isinstance(ec.get("google"), dict) else {}
                    if not gg.get("thought_signature"):
                        gg["thought_signature"] = _GEMINI_THOUGHT_SIGS.get(tc_id) or _GEMINI_SKIP_SIG
                    ec["google"] = gg
                    tc_copy["extra_content"] = ec
                    new_tcs.append(tc_copy)
                m_copy["tool_calls"] = new_tcs
            out_msgs.append(m_copy)
            continue

        if role == "tool" and isinstance(m.get("content"), list):
            text_parts: list[str] = []
            for part in m["content"]:
                if isinstance(part, dict) and (
                    part.get("type") in ("image_url", "input_image", "image")
                    or "image_url" in part
                ):
                    pending_images.append(part)
                elif isinstance(part, dict) and part.get("type") == "text":
                    text_parts.append(str(part.get("text") or ""))
                elif isinstance(part, str):
                    text_parts.append(part)
            tool_text = "\n".join(t for t in text_parts if t).strip() or "Screenshot captured (attached below)."
            out_msgs.append({**m, "content": tool_text})
            continue

        out_msgs.append(m)

    if pending_images:
        _flush_pending_images()
    return out_msgs


_GEMINI_DROP_SCHEMA_KEYS = {
    "minLength", "maxLength", "minimum", "maximum", "exclusiveMinimum",
    "exclusiveMaximum", "minItems", "maxItems", "pattern", "format",
    "additionalProperties", "title", "default", "examples", "$schema",
    "propertyNames", "uniqueItems", "multipleOf", "$defs", "definitions",
}


def _simplify_schema_for_gemini(
    node: Any,
    defs: dict[str, Any] | None = None,
    depth: int = 0,
) -> Any:
    """Reduce deeply nested discriminated-union JSON schemas (such as NOCA's
    computer_action tool) so Gemini's constrained-decoding compiler never
    fails with HTTP 400 'too many states for serving'."""
    if not isinstance(node, dict):
        return node
    if defs is None:
        raw_defs = node.get("$defs") or node.get("definitions") or {}
        defs = raw_defs if isinstance(raw_defs, dict) else {}

    # Resolve $ref up to depth 2
    if "$ref" in node and isinstance(node["$ref"], str):
        ref_name = node["$ref"].rsplit("/", 1)[-1]
        target = defs.get(ref_name)
        if isinstance(target, dict) and depth < 2:
            merged = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
            return _simplify_schema_for_gemini(merged, defs, depth + 1)
        desc = str(node.get("description") or ref_name)
        return {"type": "object", "description": desc}

    # Collapse anyOf / oneOf unions
    for union_key in ("anyOf", "oneOf"):
        variants = node.get(union_key)
        if isinstance(variants, list) and variants:
            non_null = [v for v in variants if not (isinstance(v, dict) and v.get("type") == "null")]
            desc = str(node.get("description") or "")
            if len(non_null) == 1:
                simplified = _simplify_schema_for_gemini(non_null[0], defs, depth + 1)
                if isinstance(simplified, dict) and desc and not simplified.get("description"):
                    simplified["description"] = desc
                return simplified
            # Multiple non-null variants (e.g. NOCA action union): summarize into
            # a single clean object/string schema to stay well under Gemini's FSM cap.
            types = set()
            variant_hints: list[str] = []
            for v in non_null:
                if not isinstance(v, dict):
                    continue
                if "$ref" in v:
                    variant_hints.append(str(v["$ref"]).rsplit("/", 1)[-1])
                    types.add("object")
                elif v.get("type"):
                    types.add(str(v["type"]))
                elif "properties" in v:
                    types.add("object")
            chosen_type = "object" if "object" in types else (next(iter(types), "string"))
            if variant_hints:
                hint_txt = "Allowed variants: " + ", ".join(variant_hints[:12])
                desc = f"{desc} ({hint_txt})".strip() if desc else hint_txt
            out_u: dict[str, Any] = {"type": chosen_type}
            if desc:
                out_u["description"] = desc[:300]
            return out_u

    if depth >= 3 and node.get("type") == "object":
        out_leaf: dict[str, Any] = {"type": "object"}
        if node.get("description"):
            out_leaf["description"] = str(node["description"])[:240]
        return out_leaf

    out: dict[str, Any] = {}
    for k, v in node.items():
        if k in _GEMINI_DROP_SCHEMA_KEYS:
            continue
        if k == "const":
            out["enum"] = [v]
            continue
        if k == "properties" and isinstance(v, dict):
            out["properties"] = {
                pk: _simplify_schema_for_gemini(pv, defs, depth + 1)
                for pk, pv in v.items()
            }
            continue
        if k == "items" and isinstance(v, dict):
            out["items"] = _simplify_schema_for_gemini(v, defs, depth + 1)
            continue
        if k == "enum" and isinstance(v, list) and len(v) > 20:
            # Huge enums inflate FSM state counts; document them in description instead.
            out["description"] = (
                (str(node.get("description") or "") + f" Values include: {', '.join(map(str, v[:12]))}").strip()
            )[:300]
            continue
        out[k] = v
    if "properties" in out and "type" not in out:
        out["type"] = "object"
    return out


def _sanitize_body_for_provider(provider: str, body: dict[str, Any]) -> dict[str, Any]:
    """Strip OpenAI-only strict tool flags, compress oversized PNG data URLs
    (preserving exact dimensions), and adapt multi-turn tool/image messages for
    Gemini's OpenAI-compatible gateway."""
    out = dict(body)
    msgs = out.get("messages")
    if isinstance(msgs, list):
        new_msgs = []
        for m in msgs:
            if isinstance(m, dict) and isinstance(m.get("content"), list):
                new_parts = []
                for part in m["content"]:
                    if isinstance(part, dict) and isinstance(part.get("image_url"), dict):
                        u = part["image_url"].get("url")
                        cu = _compress_large_png_url(u)
                        if cu != u:
                            new_parts.append({**part, "image_url": {**part["image_url"], "url": cu}})
                            continue
                    new_parts.append(part)
                new_msgs.append({**m, "content": new_parts})
            else:
                new_msgs.append(m)
        if provider == "gemini":
            new_msgs = _sanitize_messages_for_gemini(new_msgs)
        out["messages"] = new_msgs
    if provider in ("groq", "openrouter", "kilo", "opencode", "gemini", "nvidia"):
        tools = out.get("tools")
        if isinstance(tools, list):
            cleaned_tools = []
            for t in tools:
                if isinstance(t, dict) and isinstance(t.get("function"), dict):
                    fn = {k: v for k, v in t["function"].items() if k != "strict"}
                    if (
                        provider == "gemini"
                        and isinstance(fn.get("parameters"), dict)
                        and len(json.dumps(fn["parameters"])) > 4000
                    ):
                        fn["parameters"] = _simplify_schema_for_gemini(fn["parameters"])
                    cleaned_tools.append({**t, "function": fn})
                else:
                    cleaned_tools.append(t)
            out["tools"] = cleaned_tools
    return out


_VISION_HINTS = (
    "colab/", "vl", "vision", "omni", "particle-1", "gemma-4", "llama-4", "gemini", "gpt-4", "gpt-5",
    "claude", "pixtral", "llava", "internvl", "minicpm-v", "openrouter/free",
)


def _payload_has_image(payload: dict[str, Any]) -> bool:
    msgs = payload.get("messages")
    if not isinstance(msgs, list):
        return False
    for m in msgs:
        if not isinstance(m, dict):
            continue
        content = m.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and (
                    part.get("type") in ("image_url", "input_image", "image")
                    or "image_url" in part
                ):
                    return True
    return False


def _is_vision_spec(spec: str) -> bool:
    low = (spec or "").lower()
    return any(h in low for h in _VISION_HINTS)


def _candidates(payload: dict[str, Any]) -> list[Candidate]:
    requested = str(payload.get("model") or "").strip()
    specs = ordered_specs()
    # If caller explicitly requests a concrete provider/model, put it first.
    if requested and requested.lower() not in ("noca-chain", "noca-planner", "noca-executor", "default"):
        specs = [requested] + [s for s in specs if s.lower() != requested.lower()]

    needs_vision = _payload_has_image(payload)
    if needs_vision:
        vision_specs = [s for s in specs if _is_vision_spec(s)]
        if vision_specs:
            specs = vision_specs
    else:
        # On text-only turns (e.g. NOCA planner/assessor), prioritize fast direct
        # Gemini / Groq / kilo-auto models so planning finishes in ~1-2s.
        preferred_text = (
            "gemini/gemini-3.5-flash-lite",
            "gemini/gemini-3-flash-preview",
            "gemini/gemini-3.1-flash-lite",
            "groq/openai/gpt-oss-120b",
            "kilo/kilo-auto/free",
            "groq/qwen/qwen3.8-27b",
        )
        fast_text = [s for p in preferred_text for s in specs if s.lower() == p]
        fast_text += [
            s for s in specs
            if s.lower().startswith(("gemini/", "groq/", "kilo/kilo-auto/")) and s not in fast_text
        ]
        if fast_text:
            rest = [s for s in specs if s not in fast_text]
            specs = fast_text + rest

    now = time.time()
    ready: list[Candidate] = []
    cooled: list[Candidate] = []

    for spec in specs:
        provider, model_id = _split_spec(spec)
        if not model_id:
            continue
        base, key, extra_headers = _provider_credentials(provider)
        if _is_placeholder(base) or _is_placeholder(key):
            continue
        endpoint = f"{base.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            **extra_headers,
        }
        body = _sanitize_body_for_provider(provider, {**payload, "model": model_id})
        cand: Candidate = (endpoint, headers, body, f"{provider}:{model_id}", spec.lower())
        if _COOLDOWNS.get(spec.lower(), 0.0) > now:
            cooled.append(cand)
        else:
            ready.append(cand)

    return ready + cooled


def _error_text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")[:260]


def _normalize_chat_completion(data: dict[str, Any], fallback_model: str) -> dict[str, Any] | None:
    """Ensure the OpenAI chat completion payload is valid for pydantic-ai / openai SDK
    and contains actual content or tool_calls (not an empty reasoning-only reply)."""
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    normalized_choices = []
    has_usable = False
    for idx, ch in enumerate(choices):
        if not isinstance(ch, dict):
            continue
        msg = ch.get("message")
        if not isinstance(msg, dict):
            continue
        msg = dict(msg)
        msg.setdefault("role", "assistant")
        tcs = msg.get("tool_calls")
        if isinstance(tcs, list) and tcs:
            clean_tcs = []
            for j, tc in enumerate(tcs):
                if not isinstance(tc, dict):
                    continue
                tc = dict(tc)
                tc["id"] = str(tc.get("id") or f"call_{idx}_{j}_{int(time.time() * 1000)}")
                tc["type"] = "function"
                fn = tc.get("function")
                if isinstance(fn, dict):
                    fn = dict(fn)
                    args = fn.get("arguments")
                    if not isinstance(args, str):
                        fn["arguments"] = json.dumps(args if args is not None else {})
                    tc["function"] = fn
                clean_tcs.append(tc)
            if clean_tcs:
                msg["tool_calls"] = clean_tcs
                has_usable = True
        content = msg.get("content")
        if isinstance(content, str) and content.strip():
            has_usable = True
        elif isinstance(content, list) and content:
            has_usable = True
        ch_out = dict(ch)
        ch_out["index"] = int(ch.get("index") if ch.get("index") is not None else idx)
        ch_out["message"] = msg
        ch_out["finish_reason"] = str(ch.get("finish_reason") or ("tool_calls" if msg.get("tool_calls") else "stop"))
        normalized_choices.append(ch_out)
    if not normalized_choices or not has_usable:
        return None
    out = dict(data)
    out["id"] = str(out.get("id") or f"chatcmpl-{int(time.time() * 1000)}")
    out["object"] = "chat.completion"
    out["created"] = int(out.get("created") or time.time())
    out["model"] = str(out.get("model") or fallback_model)
    out["choices"] = normalized_choices
    return out


async def _non_stream(candidates: list[Candidate]) -> JSONResponse:
    errors: list[str] = []
    # Keep per-candidate timeout well below noca-agent's request_timeout_seconds (120s)
    # so slow/hanging free models fail fast and fall through to the next candidate.
    timeout = httpx.Timeout(22.0, connect=8.0)
    for endpoint, headers, body, label, chain_key in candidates:
        client = httpx.AsyncClient(timeout=timeout)
        try:
            resp = await client.post(endpoint, headers=headers, json=body)
            if resp.status_code >= 400:
                detail = _error_text(resp.content)
                errors.append(f"{label}: HTTP {resp.status_code} {detail}")
                log.warning("NOCA chain %s failed (HTTP %s: %s), trying next", label, resp.status_code, detail[:160])
                _mark_cooldown(chain_key, resp.status_code)
                continue
            try:
                data = resp.json()
            except Exception as exc:
                errors.append(f"{label}: invalid JSON ({str(exc)[:120]})")
                _mark_cooldown(chain_key, 502)
                continue
            if isinstance(data, dict) and label.startswith("gemini:"):
                _cache_gemini_thought_signatures(data)
            normalized = _normalize_chat_completion(data, str(body.get("model") or label)) if isinstance(data, dict) else None
            if normalized is None:
                err = data.get("error") if isinstance(data, dict) else None
                errors.append(f"{label}: empty/invalid choices ({str(err or data)[:180]})")
                log.warning("NOCA chain %s returned empty/invalid completion, trying next", label)
                _mark_cooldown(chain_key, 502)
                continue
            log.info("NOCA chain -> %s (non-stream)", label)
            return JSONResponse(content=normalized, status_code=200)
        except Exception as exc:
            errors.append(f"{label}: {str(exc)[:180]}")
            log.warning("NOCA chain %s transport error: %s", label, exc)
            _mark_cooldown(chain_key, 0)
        finally:
            await client.aclose()

    detail = "; ".join(errors)[-900:] or "No NOCA model provider has a configured API key."
    log.warning("NOCA model chain exhausted: %s", detail)
    return JSONResponse({"error": {"message": detail}}, status_code=502)


async def _stream(candidates: list[Candidate]) -> StreamingResponse | JSONResponse:
    errors: list[str] = []
    timeout = httpx.Timeout(22.0, connect=8.0)
    for endpoint, headers, body, label, chain_key in candidates:
        client = httpx.AsyncClient(timeout=timeout)
        try:
            req = client.build_request("POST", endpoint, headers=headers, json=body)
            resp = await client.send(req, stream=True)
            if resp.status_code >= 400:
                raw = await resp.aread()
                await resp.aclose()
                await client.aclose()
                errors.append(f"{label}: HTTP {resp.status_code} {_error_text(raw)}")
                log.warning("NOCA chain %s stream failed (HTTP %s), trying next", label, resp.status_code)
                _mark_cooldown(chain_key, resp.status_code)
                continue

            log.info("NOCA chain -> %s (stream)", label)

            async def _iter() -> AsyncIterator[bytes]:
                try:
                    async for chunk in resp.aiter_raw():
                        if chunk:
                            yield chunk
                finally:
                    await resp.aclose()
                    await client.aclose()

            return StreamingResponse(_iter(), media_type="text/event-stream", status_code=200)
        except Exception as exc:
            await client.aclose()
            errors.append(f"{label}: {str(exc)[:180]}")
            log.warning("NOCA chain %s stream error: %s", label, exc)
            _mark_cooldown(chain_key, 0)

    detail = "; ".join(errors)[-900:] or "No NOCA model provider has a configured API key."
    return JSONResponse({"error": {"message": detail}}, status_code=502)


async def chat_completions(request: Request) -> StreamingResponse | JSONResponse:
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"error": {"message": "Invalid JSON body."}}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"error": {"message": "Expected a JSON object."}}, status_code=400)

    candidates = _candidates(payload)
    if not candidates:
        return JSONResponse(
            {"error": {"message": "No NOCA model provider is configured. Add OPENROUTER_API_KEY, NVIDIA_API_KEY, GROQ_API_KEY, GEMINI_API_KEY, or NOCA_API_KEY in pixi/.env."}},
            status_code=503,
        )
    if payload.get("stream"):
        return await _stream(candidates)
    return await _non_stream(candidates)


def list_models() -> dict[str, Any]:
    items = [{"id": "noca-chain", "object": "model", "owned_by": "pixi"}]
    for entry in configured_chain():
        items.append({"id": entry["spec"], "object": "model", "owned_by": entry["provider"]})
    return {"object": "list", "data": items}
