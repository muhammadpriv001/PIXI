"""LLM client (Groq by default, OpenAI-compatible) with model chain fallback.

PIXI runs on free-tier models, so every completion goes through the same
ordered model chain used by the main brain.  If one model is unavailable,
rate-limited, returns an API error or produces unusable output, the next model
in the chain is tried automatically.  Failed models are parked briefly so the
same dead model is not retried on every request.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx

from .config import GROQ_BASE_URL, GROQ_MODEL
from . import config, db

log = logging.getLogger("pixi.grok")


class NoKey(RuntimeError):
    pass


_MODEL_COOLDOWN: dict[str, float] = {}
_ACTIVE_MODEL: str = ""
_ACTIVE_MODEL_KEY = "llm_chain_active_model"
_AUTH_JSON_PATHS = (
    Path.home() / ".local" / "share" / "opencode" / "auth.json",
    Path.home() / ".config" / "opencode" / "auth.json",
)
_PROVIDER_PREFIXES = {"colab", "groq", "google", "gemini", "openrouter", "deepseek", "xai", "kilo", "opencode"}


def credentials() -> tuple[str, str, str]:
    keys = db.api_keys()
    key = (
        (keys.get("groq") or "").strip()
        or (keys.get("xai") or "").strip()
        or os.environ.get("GROQ_API_KEY", "").strip()
        or os.environ.get("XAI_API_KEY", "").strip()
    )
    model = (
        (keys.get("groq_model") or "").strip()
        or (keys.get("xai_model") or "").strip()
        or os.environ.get("GROQ_MODEL", "").strip()
        or os.environ.get("XAI_MODEL", "").strip()
        or GROQ_MODEL
    )
    base = (
        os.environ.get("GROQ_BASE_URL", "").strip()
        or os.environ.get("XAI_BASE_URL", "").strip()
        or GROQ_BASE_URL
    ).rstrip("/")
    return key, model, base


def _opencode_auth() -> dict[str, Any]:
    """Read provider API keys that opencode saved in its auth.json, if any."""
    paths: list[Path] = []
    explicit = (os.environ.get("OPENCODE_AUTH_JSON") or "").strip()
    if explicit:
        paths.append(Path(explicit))
    paths.extend(_AUTH_JSON_PATHS)
    for path in paths:
        try:
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        except Exception:
            continue
    return {}


def _auth_api_key(provider: str) -> str:
    item = _opencode_auth().get(provider) or {}
    if isinstance(item, dict) and str(item.get("type") or "").lower() in ("api", "key", ""):
        return str(item.get("key") or "").strip()
    return ""


def _provider_credentials(provider: str) -> tuple[str, str]:
    """Return (api_key, base_url) for a chain provider prefix."""
    prov = str(provider or "").lower()
    if prov == "colab":
        try:
            from . import colab_gateway
            if colab_gateway.is_vllm_ready():
                base = colab_gateway.vllm_base_url()
                if base:
                    return "colab-local", base
        except Exception:
            pass
        return "", ""
    if prov == "groq":
        _key, _model, base = credentials()
        key = (
            (db.api_keys().get("groq") or "").strip()
            or os.environ.get("GROQ_API_KEY", "").strip()
        )
        return key, base
    if prov == "xai":
        _key, _model, _base = credentials()
        xkeys = db.api_keys()
        key = (
            (xkeys.get("xai") or "").strip()
            or os.environ.get("XAI_API_KEY", "").strip()
        )
        base = (
            os.environ.get("XAI_BASE_URL", "").strip()
            or os.environ.get("GROQ_BASE_URL", "").strip()
            or GROQ_BASE_URL
        ).rstrip("/")
        return key, base
    if prov == "openrouter":
        key = (
            os.environ.get("OPENROUTER_API_KEY", "").strip()
            or _auth_api_key("openrouter")
        )
        base = (
            os.environ.get("OPENROUTER_BASE_URL", "").strip()
            or "https://openrouter.ai/api/v1"
        ).rstrip("/")
        return key, base
    if prov == "deepseek":
        key = (
            os.environ.get("DEEPSEEK_API_KEY", "").strip()
            or _auth_api_key("deepseek")
        )
        base = (
            os.environ.get("DEEPSEEK_BASE_URL", "").strip()
            or "https://api.deepseek.com/v1"
        ).rstrip("/")
        return key, base
    if prov == "kilo":
        key = (
            os.environ.get("KILO_API_KEY", "").strip()
            or _auth_api_key("kilo")
        )
        base = (os.environ.get("KILO_BASE_URL", "").strip() or "").rstrip("/")
        return key, base
    if prov in ("google", "gemini"):
        key = (
            os.environ.get("GEMINI_API_KEY", "").strip()
            or os.environ.get("GOOGLE_GENERATIVE_AI_API_KEY", "").strip()
            or _auth_api_key("google")
            or _auth_api_key("gemini")
        )
        base = (
            os.environ.get("GEMINI_BASE_URL", "").strip()
            or "https://generativelanguage.googleapis.com/v1beta/openai"
        ).rstrip("/")
        return key, base
    if prov == "opencode":
        key = (
            os.environ.get("OPENCODE_API_KEY", "").strip()
            or _auth_api_key("opencode")
        )
        base = (os.environ.get("OPENCODE_BASE_URL", "").strip() or "").rstrip("/")
        return key, base
    return "", ""


def _resolve_model(spec: str) -> dict[str, str] | None:
    """Resolve a chain entry like ``openrouter/google/model:free`` to an
    OpenAI-compatible endpoint + credentials.  Returns None when the provider
    cannot be reached directly (for example opencode-only free models)."""
    raw = str(spec or "").strip()
    if not raw:
        return None
    provider = ""
    model = raw
    if "/" in raw:
        head, rest = raw.split("/", 1)
        if head.lower() in _PROVIDER_PREFIXES and rest.strip():
            provider = head.lower()
            model = rest.strip()
    if provider:
        key, base = _provider_credentials(provider)
        if not key or not base:
            return None
        if provider == "colab" and model.lower() in ("auto", "default", "vllm"):
            try:
                from . import colab_gateway
                model = colab_gateway.vllm_model()
            except Exception:
                model = config.COLAB_VLLM_MODEL
        return {"spec": raw, "key": key, "base": base, "model": model, "provider": provider}
    # Bare model id: use the configured direct Groq/xAI credentials.
    key, _cfg_model, base = credentials()
    if not key or not base:
        return None
    return {"spec": raw, "key": key, "base": base, "model": raw, "provider": "groq"}


def model_chain(profile: str = "background") -> list[str]:
    """Ordered model chain, matching the main brain's chain/profile logic."""
    profile = str(profile or "").strip()
    if profile:
        try:
            from . import model_profiles

            chosen = model_profiles.chain(profile)
            if chosen:
                return chosen
        except Exception:
            log.debug("model profile lookup failed", exc_info=True)
    chain: list[str] = []
    preferred = (getattr(config, "OPENCODE_MODEL", "") or "").strip()
    pool = [preferred, *(getattr(config, "OPENCODE_MODELS", []) or [])]
    for m in pool:
        m = (m or "").strip()
        if m and m not in chain:
            chain.append(m)
    return chain


def _candidates(profile: str = "background") -> list[dict[str, str]]:
    """Every directly reachable model in chain order (deduplicated).
    When the self-hosted $0 Google Colab VLM gateway is live, it is always
    placed FIRST as primary (with the existing cloud chain as fallback)."""
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    specs = list(model_chain(profile))
    try:
        from . import colab_gateway
        if colab_gateway.is_vllm_ready() and not any(s.lower().startswith("colab/") for s in specs):
            specs.insert(0, "colab/auto")
    except Exception:
        pass
    for spec in specs:
        resolved = _resolve_model(spec)
        if not resolved:
            continue
        ident = (resolved["base"], resolved["model"])
        if ident in seen:
            continue
        seen.add(ident)
        out.append(resolved)
    # Make sure the explicitly configured direct credentials are included even
    # if the main chain was customised without them.
    try:
        key, model, base = credentials()
        if key and base and model:
            ident = (base.rstrip("/"), model)
            if ident not in seen:
                seen.add(ident)
                out.append({
                    "spec": f"groq/{model}",
                    "key": key,
                    "base": base.rstrip("/"),
                    "model": model,
                    "provider": "groq",
                })
    except Exception:
        pass
    return out


def available(profile: str = "background") -> bool:
    return bool(_candidates(profile))


def has_key() -> bool:
    return available()


def key_source() -> str:
    """Where the active key comes from: 'settings', 'env', or ''."""
    keys = db.api_keys()
    if (keys.get("groq") or "").strip() or (keys.get("xai") or "").strip():
        return "settings"
    if os.environ.get("GROQ_API_KEY", "").strip() or os.environ.get("XAI_API_KEY", "").strip():
        return "env"
    return ""


def _cooldown_seconds() -> int:
    return max(60, int(getattr(config, "OPENCODE_MODEL_COOLDOWN", 1800) or 1800))


def _mark_model_failed(spec: str, err: str = "") -> None:
    if not spec:
        return
    low = str(err or "").lower()
    # Transient rate-limit / upstream gateway errors recover in 20s so fast
    # Groq/Gemini models aren't locked out for 30 minutes on a brief 429 blip.
    if any(tok in low for tok in (" 429", "429:", "rate limit", " 500", " 502", " 503", " 504", "timeout")):
        _MODEL_COOLDOWN[spec] = time.time() + 20.0
    else:
        _MODEL_COOLDOWN[spec] = time.time() + _cooldown_seconds()


def _model_is_cooling(spec: str) -> bool:
    until = _MODEL_COOLDOWN.get(spec, 0)
    if until and until > time.time():
        return True
    if until:
        _MODEL_COOLDOWN.pop(spec, None)
    return False


def _mark_model_ok(spec: str) -> None:
    global _ACTIVE_MODEL
    if not spec:
        return
    _MODEL_COOLDOWN.pop(spec, None)
    if _ACTIVE_MODEL == spec:
        return
    _ACTIVE_MODEL = spec
    try:
        with db.connect() as conn:
            db.set_setting(conn, _ACTIVE_MODEL_KEY, spec)
    except Exception:
        log.debug("could not persist active chain model", exc_info=True)


def _stored_active_model() -> str:
    global _ACTIVE_MODEL
    if _ACTIVE_MODEL:
        return _ACTIVE_MODEL
    try:
        _ACTIVE_MODEL = (db.get_setting(_ACTIVE_MODEL_KEY, "") or "").strip()
    except Exception:
        _ACTIVE_MODEL = ""
    return _ACTIVE_MODEL


def _ordered_candidates(profile: str = "background") -> list[dict[str, str]]:
    """Healthy models first, then models whose cooldown expired/hasn't elapsed.

    When the $0 self-hosted Colab VLM is live and healthy, it always stays
    primary at the head of the chain; otherwise the last successfully used
    fallback model goes first.
    """
    candidates = _candidates(profile)
    if not candidates:
        return []
    colab_cands = [c for c in candidates if c.get("provider") == "colab" and not _model_is_cooling(c["spec"])]
    active = _stored_active_model()
    ordered: list[dict[str, str]] = list(colab_cands)
    if active:
        for c in candidates:
            if c["spec"] == active and c not in ordered:
                ordered.append(c)
                break
    for c in candidates:
        if c not in ordered:
            ordered.append(c)
    healthy = [c for c in ordered if not _model_is_cooling(c["spec"])]
    cooling = [c for c in ordered if _model_is_cooling(c["spec"])]
    return healthy + cooling


async def _complete_raw(
    messages: list[dict[str, Any]],
    *,
    key: str,
    model: str,
    base: str,
    tools: list[dict[str, Any]] | None = None,
    temperature: float = 0.7,
    max_tokens: int = 1200,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    if not key:
        raise NoKey("No API key configured.")

    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=120) as client:
        r = await client.post(f"{base.rstrip('/')}/chat/completions", headers=headers, json=payload)
        if r.status_code >= 400:
            raise RuntimeError(f"LLM API error {r.status_code}: {r.text[:500]}")
        data = r.json()

    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    calls = []
    for call in msg.get("tool_calls") or []:
        fn = call.get("function") or {}
        calls.append({
            "id": call.get("id") or db.uid(),
            "name": fn.get("name") or "",
            "arguments": fn.get("arguments") or "{}",
        })
    content = msg.get("content") or ""
    # Some models may place text in reasoning; prefer content, fallback to reasoning if empty.
    if not content and msg.get("reasoning"):
        content = msg.get("reasoning") or ""
    return {
        "content": content,
        "tool_calls": calls,
        "finish_reason": choice.get("finish_reason"),
        "model": data.get("model") or model,
        "usage": data.get("usage") or {},
    }


async def complete(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    temperature: float = 0.7,
    max_tokens: int = 1200,
    reasoning_effort: str | None = None,
    model_spec: str | None = None,
) -> dict[str, Any]:
    """Single-model completion.  When ``model_spec`` is given it is resolved
    from the chain; otherwise the configured direct credentials are used."""
    if model_spec:
        cand = _resolve_model(model_spec)
        if not cand:
            raise NoKey(f"Model {model_spec!r} is not directly reachable.")
        key, model, base = cand["key"], cand["model"], cand["base"]
    else:
        key, model, base = credentials()
    out = await _complete_raw(
        messages,
        key=key,
        model=model,
        base=base,
        tools=tools,
        temperature=temperature,
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
    )
    if model_spec:
        out["route"] = model_spec
    return out


async def complete_chain(
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    temperature: float = 0.7,
    max_tokens: int = 1200,
    reasoning_effort: str | None = None,
    profile: str = "background",
) -> dict[str, Any]:
    """Try each model in the chain until one succeeds."""
    candidates = _ordered_candidates(profile)
    if not candidates:
        raise NoKey("No API key configured.")
    errors: list[str] = []
    for cand in candidates:
        try:
            out = await _complete_raw(
                messages,
                key=cand["key"],
                model=cand["model"],
                base=cand["base"],
                tools=tools,
                temperature=temperature,
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
            )
            _mark_model_ok(cand["spec"])
            out["route"] = cand["spec"]
            return out
        except Exception as exc:
            errors.append(f"{cand['spec']}: {str(exc)[:180]}")
            _mark_model_failed(cand["spec"], str(exc))
            log.warning("LLM model %s failed (%s); trying next in chain",
                        cand["spec"], str(exc)[:180])
    detail = "; ".join(errors[-4:]) or "unknown error"
    raise RuntimeError(f"All LLM models failed: {detail}")


async def complete_text(system: str, user: str, temperature: float = 0.4,
                        max_tokens: int = 900, reasoning_effort: str | None = None,
                        use_chain: bool = True,
                        profile: str = "background") -> str:
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    if use_chain:
        out = await complete_chain(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
            profile=profile,
        )
    else:
        out = await complete(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
        )
    return out["content"].strip()


def _parse_json_text(text: str) -> Any:
    """Parse JSON from an LLM response that may include fences or prose."""
    s = str(text or "").strip()
    if not s:
        raise ValueError("empty LLM response")
    if "```" in s:
        for block in s.split("```")[1::2]:
            cand = block.strip()
            if cand.lower().startswith("json"):
                cand = cand[4:].lstrip()
            try:
                return json.loads(cand)
            except Exception:
                pass
    try:
        return json.loads(s)
    except Exception:
        pass
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(s):
        if ch not in "[{":
            continue
        try:
            obj, _end = decoder.raw_decode(s[idx:])
            return obj
        except Exception:
            continue
    raise ValueError("LLM response did not contain valid JSON")


async def json_task(system: str, user: str, max_tokens: int = 1200,
                    reasoning_effort: str | None = None,
                    profile: str = "background",
                    use_chain: bool = True) -> Any:
    """Return parsed JSON from the LLM, with reasoning retry + chain failover.

    For each model in the chain:
      * reasoning models (e.g. gpt-oss) can spend the whole token budget
        thinking and return truncated prose; retry once with low reasoning
        effort and a larger budget;
      * if that model still fails or returns invalid JSON, roll over to the
        next model in the chain (matching the main brain's fallback order).
    """
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    if use_chain:
        candidates = _ordered_candidates(profile)
    else:
        key, model, base = credentials()
        candidates = [{"spec": f"direct/{model}", "key": key, "model": model,
                       "base": base, "provider": "groq"}] if key and base else []
    if not candidates:
        raise NoKey("No API key configured.")

    attempts: list[tuple[str | None, int]] = [(reasoning_effort, max_tokens)]
    if reasoning_effort != "low":
        attempts.append(("low", max(max_tokens, 2500)))

    errors: list[str] = []
    for cand in candidates:
        try:
            for effort, budget in attempts:
                out = await _complete_raw(
                    messages,
                    key=cand["key"],
                    model=cand["model"],
                    base=cand["base"],
                    temperature=0.2,
                    max_tokens=budget,
                    reasoning_effort=effort,
                )
                content = str(out.get("content") or "").strip()
                try:
                    parsed = _parse_json_text(content)
                    _mark_model_ok(cand["spec"])
                    return parsed
                except Exception as exc:
                    errors.append(f"{cand['spec']}: {str(exc)[:120]}")
        except Exception as exc:
            errors.append(f"{cand['spec']}: {str(exc)[:180]}")
            _mark_model_failed(cand["spec"], str(exc))
            log.warning("LLM JSON model %s failed (%s); trying next in chain",
                        cand["spec"], str(exc)[:180])
            continue
        _mark_model_failed(cand["spec"])
        log.warning("LLM model %s did not return valid JSON; trying next in chain",
                    cand["spec"])
    detail = "; ".join(errors[-4:]) or "unknown error"
    raise ValueError(f"LLM did not return valid JSON from any model: {detail}")
