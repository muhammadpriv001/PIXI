"""Separate internet identity-investigation service.

Only called *after* local YuNet + SFace recognition reports a face as
``UNKNOWN`` (or when the user explicitly asks PIXI to investigate a face),
and only with consent.  It never touches local recognition, never sends a
continuous stream, caches every lookup by tracking key + evidence hash, and
never presents an online candidate as a confirmed identity.

Providers are optional and key-driven (credentials stay in ``pixi/.env``):

* Google Cloud Vision Web Detection - ``PIXI_GOOGLE_VISION_API_KEY``
* Bing Visual Search - ``PIXI_BING_VISUAL_SEARCH_KEY``
* SerpApi Google Lens - ``PIXI_SERPAPI_KEY``

If no provider is configured (or the machine is offline) the result is
``INVESTIGATION_FAILED`` and local vision keeps working normally.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import time
from typing import Any
from urllib.parse import urlparse

import httpx

from .. import config, db
from .store import MediaStore
from .types import IdentityStatus

log = logging.getLogger("pixi.vision.investigation")

SETTING_CONSENT = "identity_investigation_consent"
SETTING_AUTO = "identity_investigation_auto"

DISCLAIMER = (
    "Online candidates come from public visual-search signals and are not proof of identity. "
    "Always corroborate with the person or an authoritative source."
)


def _domain(url: str) -> str:
    try:
        host = (urlparse(str(url or "")).hostname or "").lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


def _dedupe_sources(items: list[dict[str, Any]], limit: int = 12) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        title = str(item.get("title") or "").strip()[:240]
        domain = _domain(url)
        key = url or f"{domain}|{title}"
        if not key or key in seen:
            continue
        seen.add(key)
        out.append({"url": url[:900], "title": title, "domain": domain})
        if len(out) >= limit:
            break
    return out


def _normalize_candidates(raw_candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for cand in raw_candidates:
        if not isinstance(cand, dict):
            continue
        name = " ".join(str(cand.get("name") or "").split())[:160]
        if not name:
            continue
        key = name.lower()
        cur = merged.setdefault(key, {
            "name": name, "confidence": 0.0, "sources": [],
            "kind": str(cand.get("kind") or "visual_match")[:40],
        })
        try:
            conf = float(cand.get("confidence") or 0.0)
        except Exception:
            conf = 0.0
        cur["confidence"] = max(cur["confidence"], min(1.0, max(0.0, conf)))
        if isinstance(cand.get("sources"), list):
            cur["sources"].extend(cand["sources"])
    out: list[dict[str, Any]] = []
    for cur in merged.values():
        cur["sources"] = _dedupe_sources(cur["sources"])
        domains = sorted({s["domain"] for s in cur["sources"] if s.get("domain")})
        cur["domains"] = domains
        cur["confidence"] = round(float(cur["confidence"]), 3)
        out.append(cur)
    out.sort(key=lambda c: (float(c["confidence"]), len(c.get("domains") or [])), reverse=True)
    return out[:10]


# --------------------------------------------------------------------------- #
# Providers
# --------------------------------------------------------------------------- #
class GoogleVisionProvider:
    name = "google_vision_web_detection"
    requires = "PIXI_GOOGLE_VISION_API_KEY"

    def configured(self) -> bool:
        return bool(config.GOOGLE_VISION_API_KEY)

    async def search(self, face_jpeg: bytes, timeout: float = 15.0) -> dict[str, Any]:
        url = "https://vision.googleapis.com/v1/images:annotate"
        payload = {
            "requests": [{
                "image": {"content": base64.b64encode(face_jpeg).decode("ascii")},
                "features": [{"type": "WEB_DETECTION", "maxResults": 10}],
            }]
        }
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, params={"key": config.GOOGLE_VISION_API_KEY}, json=payload)
            resp.raise_for_status()
            data = resp.json()
        responses = data.get("responses") or []
        web = (responses[0] or {}).get("webDetection") if responses and isinstance(responses[0], dict) else {}
        web = web if isinstance(web, dict) else {}
        pages = []
        for p in web.get("pagesWithMatchingImages") or []:
            if isinstance(p, dict):
                pages.append({"url": p.get("url") or "", "title": p.get("pageTitle") or p.get("title") or ""})
        for p in web.get("fullMatchingImages") or []:
            if isinstance(p, dict):
                pages.append({"url": p.get("url") or "", "title": "matching image"})
        sources = _dedupe_sources(pages)
        best_guess = ""
        labels = web.get("bestGuessLabels") or []
        if labels and isinstance(labels[0], dict):
            best_guess = str(labels[0].get("label") or "").strip()
        candidates: list[dict[str, Any]] = []
        for ent in web.get("webEntities") or []:
            if not isinstance(ent, dict):
                continue
            desc = str(ent.get("description") or "").strip()
            if not desc:
                continue
            score = float(ent.get("score") or 0.0)
            candidates.append({
                "name": desc, "confidence": score or 0.4, "kind": "web_entity",
                "sources": sources if not best_guess or desc.lower() == best_guess.lower() else [],
            })
        if best_guess and not any(c["name"].lower() == best_guess.lower() for c in candidates):
            candidates.append({
                "name": best_guess, "confidence": 0.6, "kind": "best_guess_label", "sources": sources,
            })
        elif best_guess:
            for c in candidates:
                if c["name"].lower() == best_guess.lower() and not c["sources"]:
                    c["sources"] = sources
        return {
            "provider": self.name, "best_guess": best_guess,
            "candidates": _normalize_candidates(candidates), "sources": sources,
            "raw_count": len(candidates),
        }


class BingVisualSearchProvider:
    name = "bing_visual_search"
    requires = "PIXI_BING_VISUAL_SEARCH_KEY"

    def configured(self) -> bool:
        return bool(config.BING_VISUAL_SEARCH_KEY)

    async def search(self, face_jpeg: bytes, timeout: float = 15.0) -> dict[str, Any]:
        url = "https://api.bing.microsoft.com/v7.0/images/visualsearch"
        headers = {"Ocp-Apim-Subscription-Key": config.BING_VISUAL_SEARCH_KEY}
        files = {"imageBin": ("face.jpg", face_jpeg, "image/jpeg")}
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, headers=headers, files=files)
            resp.raise_for_status()
            data = resp.json()
        candidates: list[dict[str, Any]] = []
        pages: list[dict[str, Any]] = []
        for tag in data.get("tags") or []:
            if not isinstance(tag, dict):
                continue
            tag_name = str(tag.get("displayName") or "").strip()
            actions = tag.get("actions") or []
            if tag_name and not tag_name.lower().startswith(("person", "people", "human face")):
                candidates.append({"name": tag_name, "confidence": 0.55, "kind": "bing_tag"})
            for action in actions:
                if not isinstance(action, dict):
                    continue
                action_name = str(action.get("displayName") or "").strip()
                if action_name and action_name.lower() not in ("pages including this image", "related content"):
                    candidates.append({"name": action_name, "confidence": 0.5, "kind": "bing_action"})
                act_data = action.get("data") or {}
                if isinstance(act_data, dict):
                    for value in act_data.get("value") or []:
                        if not isinstance(value, dict):
                            continue
                        pages.append({
                            "url": value.get("hostPageUrl") or value.get("contentUrl") or value.get("url") or "",
                            "title": value.get("name") or value.get("title") or "",
                        })
        sources = _dedupe_sources(pages)
        candidates = _normalize_candidates(candidates)
        if candidates and not candidates[0]["sources"]:
            candidates[0]["sources"] = sources
        return {
            "provider": self.name, "best_guess": candidates[0]["name"] if candidates else "",
            "candidates": candidates, "sources": sources, "raw_count": len(candidates),
        }


class SerpApiLensProvider:
    name = "serpapi_google_lens"
    requires = "PIXI_SERPAPI_KEY"

    def configured(self) -> bool:
        return bool(config.SERPAPI_KEY)

    async def search(self, face_jpeg: bytes, timeout: float = 15.0) -> dict[str, Any]:
        url = "https://serpapi.com/search.json"
        data = {
            "engine": "google_lens",
            "encoded_image": base64.b64encode(face_jpeg).decode("ascii"),
            "api_key": config.SERPAPI_KEY,
        }
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, data=data)
            resp.raise_for_status()
            payload = resp.json()
        pages: list[dict[str, Any]] = []
        candidates: list[dict[str, Any]] = []
        for kr in payload.get("knowledge_results") or []:
            if not isinstance(kr, dict):
                continue
            title = str(kr.get("title") or "").strip()
            if title:
                candidates.append({
                    "name": title, "confidence": 0.7, "kind": "knowledge_result",
                    "sources": [{"url": kr.get("link") or kr.get("source") or "", "title": title}],
                })
        for vm in payload.get("visual_matches") or []:
            if not isinstance(vm, dict):
                continue
            link = str(vm.get("link") or vm.get("source") or "")
            title = str(vm.get("title") or "").strip()
            if link:
                pages.append({"url": link, "title": title})
        sources = _dedupe_sources(pages)
        if not candidates and sources:
            # Without a knowledge panel the top page title is only a weak guess.
            top = sources[0]
            label = top.get("title") or top.get("domain") or ""
            if label:
                candidates.append({
                    "name": label[:120], "confidence": 0.35,
                    "kind": "visual_match_title", "sources": sources[:4],
                })
        candidates = _normalize_candidates(candidates)
        if candidates and not candidates[0]["sources"]:
            candidates[0]["sources"] = sources[:6]
        return {
            "provider": self.name, "best_guess": candidates[0]["name"] if candidates else "",
            "candidates": candidates, "sources": sources, "raw_count": len(candidates),
        }


_PROVIDERS: list[Any] = [GoogleVisionProvider(), BingVisualSearchProvider(), SerpApiLensProvider()]


class InternetInvestigationService:
    """Consent-gated, cached, public-source identity investigation."""

    def __init__(self, store: MediaStore) -> None:
        self.store = store
        self._locks: dict[str, asyncio.Lock] = {}
        self._pending: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------ #
    # privacy / consent / config
    # ------------------------------------------------------------------ #
    def consent(self) -> bool:
        try:
            return str(db.get_setting(SETTING_CONSENT, "0") or "0").strip().lower() in ("1", "true", "yes", "on")
        except Exception:
            return False

    def set_consent(self, enabled: bool) -> dict[str, Any]:
        with db.connect() as conn:
            db.set_setting(conn, SETTING_CONSENT, "1" if enabled else "0")
            conn.commit()
        return self.privacy_status()

    def auto_enabled(self) -> bool:
        try:
            setting = str(db.get_setting(SETTING_AUTO, "") or "").strip().lower()
        except Exception:
            setting = ""
        env_on = bool(config.IDENTITY_INVESTIGATION_AUTO)
        setting_on = setting in ("1", "true", "yes", "on")
        return bool((env_on or setting_on) and self.consent())

    def set_auto(self, enabled: bool) -> dict[str, Any]:
        with db.connect() as conn:
            db.set_setting(conn, SETTING_AUTO, "1" if enabled else "0")
            conn.commit()
        return self.privacy_status()

    def configured_providers(self) -> list[Any]:
        return [p for p in _PROVIDERS if p.configured()]

    def privacy_status(self) -> dict[str, Any]:
        providers = self.configured_providers()
        return {
            "ok": True,
            "consent": self.consent(),
            "auto": self.auto_enabled(),
            "auto_env_default": bool(config.IDENTITY_INVESTIGATION_AUTO),
            "providers_configured": [p.name for p in providers],
            "providers_available": [p.name for p in _PROVIDERS],
            "provider_requirements": {p.name: p.requires for p in _PROVIDERS},
            "local_recognition_offline": True,
            "cache_ttl_seconds": config.IDENTITY_INVESTIGATION_TTL,
            "max_attempts": config.IDENTITY_INVESTIGATION_MAX_ATTEMPTS,
            "disclaimer": DISCLAIMER,
        }

    # ------------------------------------------------------------------ #
    # investigation
    # ------------------------------------------------------------------ #
    def cached(self, tracking_key: str, evidence_hash: str, *, allow_failed: bool = False) -> dict[str, Any] | None:
        try:
            rec = self.store.latest_investigation(tracking_key)
        except Exception:
            rec = None
        if not rec:
            return None
        if evidence_hash and rec.get("evidence_hash") and rec["evidence_hash"] != evidence_hash:
            return None
        age = time.time() - float(rec.get("updated_at") or 0)
        status = str(rec.get("status") or "")
        if status == IdentityStatus.INVESTIGATION_FAILED.value:
            if not allow_failed:
                return None
            if int(rec.get("attempt_count") or 0) >= int(config.IDENTITY_INVESTIGATION_MAX_ATTEMPTS):
                return rec
            if age < 20.0:
                return rec
            return None
        if age > float(config.IDENTITY_INVESTIGATION_TTL):
            return None
        return rec

    async def investigate(
        self,
        tracking_key: str,
        face_jpeg: bytes,
        *,
        consent: bool | None = None,
        force: bool = False,
        timeout: float | None = None,
        session_id: str = "",
    ) -> dict[str, Any]:
        clean_key = str(tracking_key or "").strip()[:160]
        if not clean_key:
            return {"ok": False, "status": IdentityStatus.UNKNOWN.value,
                    "error": "Tracking key is required.", "candidates": [], "sources": []}
        if not face_jpeg:
            return {"ok": False, "status": IdentityStatus.UNKNOWN.value,
                    "error": "No face evidence available.", "candidates": [], "sources": []}
        allowed = self.consent() if consent is None else bool(consent)
        if not allowed:
            return {
                "ok": False, "status": IdentityStatus.UNKNOWN.value,
                "error": "Internet identity investigation needs explicit consent.",
                "consent_required": True, "candidates": [], "sources": [],
            }

        evidence_hash = hashlib.sha256(face_jpeg).hexdigest()[:24]
        if not force:
            cached = self.cached(clean_key, evidence_hash)
            if cached:
                return {**cached, "cached": True, "ok": True}

        # One in-flight investigation per tracking key.
        lock = self._locks.setdefault(clean_key, asyncio.Lock())
        async with lock:
            if not force:
                cached = self.cached(clean_key, evidence_hash)
                if cached:
                    return {**cached, "cached": True, "ok": True}
                prev = None
                try:
                    prev = self.store.latest_investigation(clean_key)
                except Exception:
                    prev = None
                if prev and prev.get("status") == IdentityStatus.INVESTIGATION_FAILED.value:
                    if int(prev.get("attempt_count") or 0) >= int(config.IDENTITY_INVESTIGATION_MAX_ATTEMPTS):
                        return {**prev, "cached": True, "ok": False}

            attempt = 1
            try:
                prev = self.store.latest_investigation(clean_key)
                if prev and prev.get("evidence_hash") == evidence_hash:
                    attempt = int(prev.get("attempt_count") or 0) + 1
            except Exception:
                pass

            # Record pending state first (never expose as a confirmed person).
            try:
                self.store.save_investigation({
                    "tracking_key": clean_key,
                    "evidence_hash": evidence_hash,
                    "status": IdentityStatus.INVESTIGATION_PENDING.value,
                    "provider": "", "sources": [], "candidates": [],
                    "error": "", "attempt_count": attempt,
                })
            except Exception:
                pass
            self._pending[clean_key] = {"started_at": time.time(), "evidence_hash": evidence_hash}
            try:
                providers = self.configured_providers()
                if not providers:
                    return self._finish(
                        clean_key, evidence_hash, attempt,
                        status=IdentityStatus.INVESTIGATION_FAILED.value,
                        provider="", candidates=[], sources=[], best_guess="", confidence=0.0,
                        error="No visual-search provider is configured. Set PIXI_GOOGLE_VISION_API_KEY, "
                              "PIXI_BING_VISUAL_SEARCH_KEY or PIXI_SERPAPI_KEY in pixi/.env.",
                    )
                timeouts = float(timeout) if timeout else float(config.IDENTITY_INVESTIGATION_TIMEOUT)
                errors: list[str] = []
                merged_candidates: list[dict[str, Any]] = []
                merged_sources: list[dict[str, Any]] = []
                provider_names: list[str] = []
                best_guess = ""
                for provider in providers:
                    try:
                        raw = await asyncio.wait_for(provider.search(face_jpeg, timeout=timeouts), timeout=timeouts + 2.0)
                    except Exception as exc:
                        errors.append(f"{provider.name}: {str(exc)[:160]}")
                        log.info("investigation provider %s failed: %s", provider.name, exc)
                        continue
                    provider_names.append(provider.name)
                    for c in raw.get("candidates") or []:
                        c = dict(c)
                        c["sources"] = list(c.get("sources") or [])
                        c.setdefault("kind", provider.name)
                        merged_candidates.append(c)
                    merged_sources.extend(raw.get("sources") or [])
                    if not best_guess and raw.get("best_guess"):
                        best_guess = str(raw.get("best_guess"))
                candidates = _normalize_candidates(merged_candidates)
                sources = _dedupe_sources(merged_sources)
                if not provider_names:
                    return self._finish(
                        clean_key, evidence_hash, attempt,
                        status=IdentityStatus.INVESTIGATION_FAILED.value,
                        provider="", candidates=[], sources=[], best_guess="", confidence=0.0,
                        error="Visual-search providers failed: " + "; ".join(errors)[:400],
                    )
                if not candidates and not sources:
                    return self._finish(
                        clean_key, evidence_hash, attempt,
                        status=IdentityStatus.UNKNOWN.value,
                        provider=",".join(provider_names), candidates=[], sources=[],
                        best_guess=best_guess, confidence=0.0, error="",
                    )
                top = candidates[0] if candidates else {
                    "name": best_guess or "", "confidence": 0.0, "sources": sources, "domains": [],
                }
                # Public-source corroboration is based on the pages tied to the
                # top candidate; global result pages are only a fallback when the
                # candidate did not carry any page of its own.
                domains = set(top.get("domains") or [])
                domains.update(s["domain"] for s in top.get("sources") or [] if s.get("domain"))
                if not domains:
                    domains.update(s["domain"] for s in sources if s.get("domain"))
                corroborated = len({d for d in domains if d}) >= int(config.IDENTITY_INVESTIGATION_CORROBORATE_DOMAINS)
                status = (
                    IdentityStatus.ONLINE_CORROBORATED.value if corroborated
                    else IdentityStatus.ONLINE_CANDIDATE.value
                )
                return self._finish(
                    clean_key, evidence_hash, attempt,
                    status=status, provider=",".join(provider_names),
                    candidates=candidates, sources=sources,
                    best_guess=top.get("name") or best_guess,
                    confidence=float(top.get("confidence") or 0.0),
                    error="",
                )
            finally:
                self._pending.pop(clean_key, None)

    def _finish(
        self,
        tracking_key: str,
        evidence_hash: str,
        attempt: int,
        *,
        status: str,
        provider: str,
        candidates: list[dict[str, Any]],
        sources: list[dict[str, Any]],
        best_guess: str,
        confidence: float,
        error: str,
    ) -> dict[str, Any]:
        record = {
            "tracking_key": tracking_key,
            "evidence_hash": evidence_hash,
            "status": status,
            "candidate_name": best_guess[:160],
            "confidence": round(float(confidence), 3),
            "provider": provider[:300],
            "sources": sources,
            "candidates": candidates,
            "error": str(error or "")[:500],
            "attempt_count": attempt,
        }
        try:
            saved = self.store.save_investigation(record)
        except Exception as exc:
            log.warning("investigation save failed: %s", exc)
            saved = {**record, "id": "", "updated_at": int(time.time())}
        out = {**saved, "ok": status in (
            IdentityStatus.ONLINE_CANDIDATE.value, IdentityStatus.ONLINE_CORROBORATED.value,
            IdentityStatus.UNKNOWN.value,
        ), "disclaimer": DISCLAIMER, "cached": False}
        log.info("investigation key=%s status=%s candidate=%s domains=%s",
                 tracking_key, status, best_guess, len({s.get("domain") for s in sources}))
        return out

    async def trigger(
        self,
        tracking_key: str,
        face_jpeg: bytes,
        *,
        consent: bool | None = None,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Fire-and-forget investigation used by the live pipeline."""
        if not face_jpeg:
            return None
        allowed = self.consent() if consent is None else bool(consent)
        if not allowed:
            return None
        try:
            return await self.investigate(tracking_key, face_jpeg, consent=True, force=force)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("background investigation failed: %s", exc)
            return None
