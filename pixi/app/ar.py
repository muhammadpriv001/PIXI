"""AR / VR view backend.

Ported from the former ``web`` Next.js map app and extended for PIXI:
* nearby place search (Photon / MapTiler / Overpass / Nominatim), always
  ordered by real distance from the connected device's location;
* OSRM bike routing with decoded polyline + maneuver steps;
* IP-based coarse location fallback (used when GPS is unavailable);
* OpenCode-backed natural-language command brain (navigation intents and
  PC-control / chat hand-off to the same PIXI agent pipeline);
* voice transcription (Groq Whisper, same credentials as the main app);
* a tiny LAN mobile relay (default port 8767) so a phone can pair by QR and
  stream location, compass and optional camera frames without exposing the
  main PIXI API beyond localhost.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import secrets
import socket
import threading
import time
from datetime import datetime, timedelta
from typing import Any

import httpx
from fastapi import APIRouter, FastAPI, File, Form, Header, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from . import config, events

log = logging.getLogger("pixi.ar")

router = APIRouter(prefix="/api/ar")

USER_AGENT = "PIXI-AR-HUD/1.0 (personal navigation assistant)"
PHOTON_URL = "https://photon.komoot.io/api/"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OSRM_URL = "https://router.project-osrm.org/route/v1/bike"
OVERPASS_ENDPOINTS = [
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
MAPTILER_KEY = (
    os.environ.get("MAPTILER_KEY")
    or os.environ.get("NEXT_PUBLIC_MAPTILER_KEY")
    or ""
).strip()

_EARTH_M = 6371000.0


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
def _now() -> float:
    return time.time()


def haversine_meters(a: dict[str, float], b: dict[str, float]) -> float:
    lat1 = math.radians(float(a["lat"]))
    lat2 = math.radians(float(b["lat"]))
    dlat = lat2 - lat1
    dlng = math.radians(float(b["lng"]) - float(a["lng"]))
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    return 2 * _EARTH_M * math.asin(min(1.0, math.sqrt(h)))


def bearing_degrees(a: dict[str, float], b: dict[str, float]) -> float:
    lat1 = math.radians(float(a["lat"]))
    lat2 = math.radians(float(b["lat"]))
    dlng = math.radians(float(b["lng"]) - float(a["lng"]))
    y = math.sin(dlng) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlng)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def _search_cache_get(key: tuple[Any, ...]) -> list[dict[str, Any]] | None:
    hit = _SEARCH_CACHE.get(key)
    if not hit:
        return None
    at, value = hit
    if _now() - at > 240:
        _SEARCH_CACHE.pop(key, None)
        return None
    return [dict(p) for p in value]


def _search_cache_put(key: tuple[Any, ...], value: list[dict[str, Any]]) -> None:
    if len(_SEARCH_CACHE) > 120:
        _SEARCH_CACHE.clear()
    _SEARCH_CACHE[key] = (_now(), [dict(p) for p in value])


_SEARCH_CACHE: dict[tuple[Any, ...], tuple[float, list[dict[str, Any]]]] = {}

_AR_ACTIVE_UNTIL = 0.0


def mark_ar_active(seconds: float = 300.0) -> None:
    global _AR_ACTIVE_UNTIL
    _AR_ACTIVE_UNTIL = max(_AR_ACTIVE_UNTIL, _now() + seconds)
    try:
        from . import db
        with db.connect() as conn:
            db.set_setting(conn, "ar_mode_active_until", str(_AR_ACTIVE_UNTIL))
    except Exception:
        pass


def deactivate_ar_mode() -> None:
    """Clear the in-memory and persisted AR-mode flag."""
    global _AR_ACTIVE_UNTIL
    _AR_ACTIVE_UNTIL = 0.0
    try:
        from . import db
        with db.connect() as conn:
            db.set_setting(conn, "ar_mode_active_until", "0")
    except Exception:
        pass


def ar_mode_active() -> bool:
    global _AR_ACTIVE_UNTIL
    if _now() < _AR_ACTIVE_UNTIL:
        return True
    try:
        from . import db
        v = float(db.get_setting("ar_mode_active_until", "0") or 0)
        if _now() < v:
            _AR_ACTIVE_UNTIL = v
            return True
    except Exception:
        pass
    return False


def _format_distance(meters: float) -> str:
    if meters < 1000:
        return f"{int(round(meters))} m"
    return f"{meters / 1000:.1f} km"


def _parse_float(value: Any) -> float | None:
    try:
        num = float(value)
        if math.isfinite(num):
            return num
    except Exception:
        pass
    return None


# --------------------------------------------------------------------------- #
# coarse IP location
# --------------------------------------------------------------------------- #
_IP_LOCATION: dict[str, Any] = {"at": 0.0, "value": None}


async def resolve_ip_location(force: bool = False) -> dict[str, Any] | None:
    cached = _IP_LOCATION.get("value")
    if not force and cached and _now() - float(_IP_LOCATION.get("at") or 0) < 3600:
        return dict(cached)
    sources = [
        ("https://ipwho.is/", lambda j: (j.get("latitude"), j.get("longitude"), j.get("city"), j.get("country"))),
        ("https://ipapi.co/json/", lambda j: (j.get("latitude"), j.get("longitude"), j.get("city"), j.get("country_name"))),
        ("http://ip-api.com/json/", lambda j: (j.get("lat"), j.get("lon"), j.get("city"), j.get("country"))),
    ]
    try:
        async with httpx.AsyncClient(timeout=5.0, headers={"Accept": "application/json"}) as client:
            for url, pick in sources:
                try:
                    res = await client.get(url)
                    if res.status_code != 200:
                        continue
                    lat, lng, city, country = pick(res.json() or {})
                    lat_f, lng_f = _parse_float(lat), _parse_float(lng)
                    if lat_f is None or lng_f is None:
                        continue
                    value = {
                        "lat": lat_f,
                        "lng": lng_f,
                        "city": str(city or ""),
                        "country": str(country or ""),
                        "source": url,
                    }
                    _IP_LOCATION.update(at=_now(), value=value)
                    return dict(value)
                except Exception as exc:
                    log.debug("AR IP location source failed %s: %s", url, exc)
    except Exception as exc:
        log.debug("AR IP location failed: %s", exc)
    return None


class LocationIn(BaseModel):
    lat: float | None = None
    lng: float | None = None


@router.get("/location")
async def ar_location() -> dict[str, Any]:
    mark_ar_active()
    loc = await resolve_ip_location()
    if not loc:
        return {"ok": False, "error": "Could not determine a coarse location."}
    return {"ok": True, **loc}


@router.post("/ping")
async def ar_ping() -> dict[str, Any]:
    mark_ar_active()
    return {"ok": True, "ar_mode": True}


@router.get("/manager")
async def ar_manager() -> dict[str, Any]:
    """Display name of the actual Manager character (never provider/model names)."""
    info = _ar_manager_name()
    return {"ok": True, **info}


@router.post("/deactivate")
async def ar_deactivate() -> dict[str, Any]:
    deactivate_ar_mode()
    return {"ok": True, "ar_mode": False}


@router.get("/geo-ip")
async def ar_geo_ip() -> dict[str, Any]:
    loc = await resolve_ip_location()
    if not loc:
        return {"ok": False, "error": "no ip location"}
    return {"ok": True, "lat": loc["lat"], "lng": loc["lng"], "city": loc.get("city", ""), "country": loc.get("country", "")}


# --------------------------------------------------------------------------- #
# place search (ported from web/src/app/api/places)
# --------------------------------------------------------------------------- #
CATEGORY_PATTERNS: list[tuple[re.Pattern[str], list[str]]] = [
    (re.compile(r"^(caf[eé]s?|coffee)(\s+(shops?|houses?))?$", re.I), ["amenity:cafe"]),
    (re.compile(r"^(restaurants?|food|places to eat|lunch|dinner|breakfast)$", re.I), ["amenity:restaurant", "amenity:fast_food"]),
    (re.compile(r"^(hotels?|places to stay)$", re.I), ["tourism:hotel"]),
    (re.compile(r"^(fuel|gas|petrol)(\s+stations?)?$", re.I), ["amenity:fuel"]),
    (re.compile(r"^pharmac(y|ies)$", re.I), ["amenity:pharmacy"]),
    (re.compile(r"^hospitals?$", re.I), ["amenity:hospital"]),
    (re.compile(r"^(atms?|cash machines?)$", re.I), ["amenity:atm"]),
    (re.compile(r"^banks?$", re.I), ["amenity:bank"]),
    (re.compile(r"^(supermarkets?|groceries?|grocery)$", re.I), ["shop:supermarket"]),
    (re.compile(r"^(shopping )?malls?$", re.I), ["shop:mall"]),
    (re.compile(r"^parks?$", re.I), ["leisure:park"]),
]


def detect_category_tags(raw_q: str) -> list[str] | None:
    q = re.sub(r"\s*(near me|nearby|around here)$", "", raw_q.strip(), flags=re.I)
    for pattern, tags in CATEGORY_PATTERNS:
        if pattern.match(q):
            return tags
    return None


def _compose_address(p: dict[str, Any]) -> str:
    street = " ".join(str(x) for x in (p.get("street"), p.get("housenumber")) if x)
    parts = [
        street,
        p.get("district"),
        p.get("city"),
        p.get("county"),
        p.get("state"),
        p.get("postcode"),
        p.get("country"),
    ]
    return ", ".join(str(x) for x in parts if x)


async def photon_search(q: str, lat: float | None, lng: float | None) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"q": q, "limit": "8", "lang": "en"}
    if lat is not None and lng is not None:
        params["lat"] = str(lat)
        params["lon"] = str(lng)
    try:
        async with httpx.AsyncClient(timeout=7.0, headers={"Accept": "application/json"}) as client:
            res = await client.get(PHOTON_URL, params=params)
            if res.status_code != 200:
                return []
            data = res.json() or {}
    except Exception as exc:
        log.debug("photon search failed: %s", exc)
        return []
    out: list[dict[str, Any]] = []
    for f in data.get("features") or []:
        coords = ((f.get("geometry") or {}).get("coordinates") or [])
        if len(coords) < 2:
            continue
        p = f.get("properties") or {}
        address = _compose_address(p)
        out.append({
            "id": f"ph-{p.get('osm_type') or 'osm'}-{p.get('osm_id') or address}",
            "name": str(p.get("name") or (address.split(",")[0] if address else "") or "Unknown place"),
            "address": address,
            "location": {"lat": float(coords[1]), "lng": float(coords[0])},
        })
    return out


async def maptiler_search(q: str, lat: float | None, lng: float | None) -> list[dict[str, Any]]:
    if not MAPTILER_KEY:
        return []
    params: dict[str, Any] = {"key": MAPTILER_KEY, "limit": "8"}
    if lat is not None and lng is not None:
        params["prox"] = f"{lng},{lat}"
    try:
        from urllib.parse import quote

        async with httpx.AsyncClient(timeout=7.0, headers={"Accept": "application/json"}) as client:
            res = await client.get(f"https://api.maptiler.com/geocoding/{quote(q)}.json", params=params)
            if res.status_code != 200:
                return []
            data = res.json() or {}
    except Exception as exc:
        log.debug("maptiler search failed: %s", exc)
        return []
    out: list[dict[str, Any]] = []
    for f in data.get("features") or []:
        center = f.get("center") or []
        if len(center) < 2:
            continue
        full_name = str(f.get("place_name") or f.get("text") or "Unknown place")
        name = str(f.get("text") or full_name.split(",")[0])
        address = "" if full_name == name else full_name[len(name) + 2:]
        out.append({
            "id": f"mt-{f.get('id') or full_name}",
            "name": name,
            "address": address,
            "location": {"lat": float(center[1]), "lng": float(center[0])},
        })
    return out


def _dedupe_merge(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = [dict(x) for x in a]
    for cand in b:
        dup = any(
            str(p.get("name", "")).lower() == str(cand.get("name", "")).lower()
            and abs(float(p["location"]["lat"]) - float(cand["location"]["lat"])) < 0.005
            and abs(float(p["location"]["lng"]) - float(cand["location"]["lng"])) < 0.005
            for p in out
        )
        if not dup:
            out.append(dict(cand))
    return out[:14]


_NOMINATIM_LOCK = asyncio.Lock()
_NOMINATIM_LAST = 0.0


async def _nominatim_request(params: dict[str, Any]) -> list[dict[str, Any]]:
    global _NOMINATIM_LAST
    async with _NOMINATIM_LOCK:
        wait = 1.1 - (_now() - _NOMINATIM_LAST)
        if wait > 0:
            await asyncio.sleep(wait)
        _NOMINATIM_LAST = _now()
    try:
        async with httpx.AsyncClient(timeout=8.0, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}) as client:
            res = await client.get(NOMINATIM_URL, params=params)
            if res.status_code != 200:
                return []
            data = res.json() or []
            return data if isinstance(data, list) else []
    except Exception as exc:
        log.debug("nominatim search failed: %s", exc)
        return []


async def nominatim_search(q: str) -> list[dict[str, Any]]:
    params = {"q": q, "format": "jsonv2", "limit": "8", "addressdetails": "0", "accept-language": "en"}
    data = await _nominatim_request(params)
    out: list[dict[str, Any]] = []
    for p in data:
        lat, lng = _parse_float(p.get("lat")), _parse_float(p.get("lon"))
        if lat is None or lng is None:
            continue
        segments = str(p.get("display_name") or "").split(", ")
        out.append({
            "id": f"nm-{p.get('osm_type') or 'osm'}-{p.get('place_id')}",
            "name": str(p.get("name") or (segments[0] if segments else "") or "Unknown place"),
            "address": ", ".join(segments[1:]),
            "location": {"lat": lat, "lng": lng},
        })
    return out


_NOMINATIM_CATEGORY_TERMS = {
    "cafe": "cafe",
    "restaurant": "restaurant",
    "fast_food": "fast food",
    "fuel": "petrol station",
    "pharmacy": "pharmacy",
    "hospital": "hospital",
    "atm": "atm",
    "bank": "bank",
    "supermarket": "supermarket",
    "mall": "shopping mall",
    "park": "park",
    "hotel": "hotel",
}


async def nominatim_category_search(tags: list[str], lat: float, lng: float) -> list[dict[str, Any]]:
    """Category search around the device (nearest sorted later).

    Uses Nominatim with a location bias (no hard cap) so results can include
    farther places; callers sort by real haversine distance from the device.
    """
    value = ""
    if tags:
        value = str(tags[0]).partition(":")[2] or str(tags[0])
    term = _NOMINATIM_CATEGORY_TERMS.get(value, value.replace("_", " "))
    if not term:
        return []
    # Soft location bias only (bounded=0): prefer nearby, but do not cap distance.
    d_lat = 2.0
    d_lng = min(3.0, 2.0 / max(0.2, math.cos(math.radians(lat))))
    viewbox = f"{lng - d_lng:.6f},{lat + d_lat:.6f},{lng + d_lng:.6f},{lat - d_lat:.6f}"
    params = {
        "q": term,
        "format": "jsonv2",
        "limit": "30",
        "addressdetails": "0",
        "viewbox": viewbox,
        "bounded": "0",
        "accept-language": "en",
    }
    data = await _nominatim_request(params)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for p in data:
        p_lat, p_lng = _parse_float(p.get("lat")), _parse_float(p.get("lon"))
        if p_lat is None or p_lng is None:
            continue
        segments = str(p.get("display_name") or "").split(", ")
        name = str(p.get("name") or (segments[0] if segments else "") or term.title()).strip()
        if not name:
            continue
        # Dedupe by place identity/location, not by name (many POIs share names like "Cafe").
        dedupe_key = str(p.get("place_id") or "")
        if not dedupe_key:
            dedupe_key = f"{name.lower()}|{round(p_lat, 4)}|{round(p_lng, 4)}"
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        out.append({
            "id": f"nmc-{p.get('osm_type') or 'osm'}-{p.get('place_id')}",
            "name": name,
            "address": ", ".join(segments[1:]),
            "location": {"lat": p_lat, "lng": p_lng},
        })
    return out


async def overpass_category_search(tags: list[str], lat: float, lng: float) -> list[dict[str, Any]]:
    groups: dict[str, list[str]] = {}
    for t in tags:
        k, _, v = t.partition(":")
        if k and v:
            groups.setdefault(k, []).append(v)
    if not groups:
        return []
    clauses: list[str] = []
    for k, vals in groups.items():
        if len(vals) == 1:
            selector = f'["{k}"="{vals[0]}"]'
        else:
            selector = f'["{k}"~"^({"|".join(vals)})$"]'
        for kind in ("node", "way"):
            # No hard distance cap: use a very large radius, then sort by distance.
            clauses.append(f"{kind}(around:200000,{lat},{lng}){selector};")
    query = f"[out:json][timeout:20];({''.join(clauses)});out center 40;"
    async with httpx.AsyncClient(timeout=9.0, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}) as client:
        for endpoint in OVERPASS_ENDPOINTS:
            try:
                res = await client.post(endpoint, data={"data": query})
                if res.status_code != 200:
                    continue
                data = res.json() or {}
                if not isinstance(data, dict):
                    continue
            except Exception as exc:
                log.debug("overpass failed at %s: %s", endpoint, exc)
                continue
            seen: set[str] = set()
            places: list[dict[str, Any]] = []
            for el in data.get("elements") or []:
                center = el.get("center") or {}
                p_lat = _parse_float(el.get("lat") if el.get("lat") is not None else center.get("lat"))
                p_lng = _parse_float(el.get("lon") if el.get("lon") is not None else center.get("lon"))
                tg = el.get("tags") or {}
                name = tg.get("name") or tg.get("brand")
                if p_lat is None or p_lng is None or not name:
                    continue
                dedupe_key = str(el.get("id") or f"{str(name).lower()}|{round(p_lat,4)}|{round(p_lng,4)}")
                if dedupe_key in seen:
                    continue
                seen.add(dedupe_key)
                address = " ".join(
                    str(x) for x in (tg.get("addr:street"), tg.get("addr:housenumber"), tg.get("addr:city")) if x
                )
                places.append({
                    "id": f"op-{(next(iter(tg), 'osm'))}-{p_lat}-{p_lng}",
                    "name": str(name),
                    "address": address,
                    "location": {"lat": p_lat, "lng": p_lng},
                })
                if len(places) >= 24:
                    break
            return places
    return []


def _sort_by_proximity(places: list[dict[str, Any]], lat: float | None, lng: float | None) -> list[dict[str, Any]]:
    if lat is None or lng is None:
        return places
    origin = {"lat": lat, "lng": lng}
    for p in places:
        dist = haversine_meters(origin, p["location"])
        p["distanceMeters"] = round(dist, 1)
        p["distanceText"] = _format_distance(dist)
        angle = bearing_degrees(origin, p["location"])
        p["bearing"] = round(angle, 1)
    return sorted(places, key=lambda p: float(p.get("distanceMeters") or 1e12))


@router.get("/places")
async def ar_places(q: str = "", lat: float | None = None, lng: float | None = None) -> list[dict[str, Any]]:
    mark_ar_active()
    q = (q or "").strip()
    if len(q) < 2:
        return []
    if lat is None or lng is None:
        loc = await resolve_ip_location()
        if loc:
            lat, lng = float(loc["lat"]), float(loc["lng"])
    key = (q.lower(), round(lat, 3) if lat is not None else None, round(lng, 3) if lng is not None else None)
    cached = _search_cache_get(key)
    if cached is not None:
        return _sort_by_proximity(cached, lat, lng)

    result: list[dict[str, Any]] = []
    category_tags = detect_category_tags(q)
    if category_tags and lat is not None and lng is not None:
        try:
            result = await nominatim_category_search(category_tags, lat, lng)
        except Exception as exc:
            log.debug("nominatim category search failed: %s", exc)
            result = []
        if not result:
            result = await overpass_category_search(category_tags, lat, lng)
    if not result:
        photon_res, maptiler_res = await asyncio.gather(
            photon_search(q, lat, lng),
            maptiler_search(q, lat, lng),
            return_exceptions=True,
        )
        photon_list = photon_res if isinstance(photon_res, list) else []
        maptiler_list = maptiler_res if isinstance(maptiler_res, list) else []
        result = _dedupe_merge(photon_list, maptiler_list)
    if not result:
        result = await nominatim_search(q)
    result = _dedupe_merge(result, [])
    _search_cache_put(key, result)
    return _sort_by_proximity(result, lat, lng)


# --------------------------------------------------------------------------- #
# routing (ported from web/src/app/api/directions)
# --------------------------------------------------------------------------- #
def decode_polyline(encoded: str) -> list[dict[str, float]]:
    points: list[dict[str, float]] = []
    index = lat = lng = 0
    length = len(encoded or "")
    while index < length:
        for target in ("lat", "lng"):
            shift = result = 0
            while True:
                if index >= length:
                    return points
                b = ord(encoded[index]) - 63
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if (result & 1) else (result >> 1)
            if target == "lat":
                lat += delta
            else:
                lng += delta
        points.append({"lat": lat / 1e5, "lng": lng / 1e5})
    return points


def instruction_from_maneuver(mtype: str, modifier: str, road_name: str) -> str:
    onto = f" onto {road_name}" if road_name else ""
    direction = modifier or ""
    if mtype == "depart":
        return f"Head out on {road_name}" if road_name else "Start driving"
    if mtype == "arrive":
        return "Arrive at your destination"
    if mtype in ("turn", "end of road"):
        if modifier == "uturn":
            return "Make a U-turn"
        if modifier == "straight":
            return f"Continue straight{onto}"
        return f"Turn {direction}{onto}"
    if mtype == "new name":
        return f"Continue{onto}"
    if mtype == "merge":
        return f"Merge {direction}{onto}"
    if mtype == "on ramp":
        return f"Take the ramp{(' on the ' + direction) if direction else ''}{onto}"
    if mtype == "off ramp":
        return f"Take the exit{(' on the ' + direction) if direction else ''}{onto}"
    if mtype == "fork":
        return f"Keep {direction} at the fork{onto}"
    if mtype in ("roundabout", "rotary"):
        return f"Enter the roundabout{onto}"
    if mtype in ("exit roundabout", "exit rotary"):
        return f"Exit the roundabout{onto}"
    if mtype == "continue":
        return f"Continue {direction}{onto}" if direction and direction != "straight" else f"Continue{onto}"
    return f"Continue on {road_name}" if road_name else mtype.replace("_", " ")


@router.get("/directions")
async def ar_directions(
    origin: str = "",
    destination: str = "",
    dest_name: str = "Destination",
) -> dict[str, Any]:
    mark_ar_active()
    def parse_coords(value: str) -> dict[str, float] | None:
        bits = [x.strip() for x in value.split(",")]
        if len(bits) != 2:
            return None
        lat, lng = _parse_float(bits[0]), _parse_float(bits[1])
        if lat is None or lng is None:
            return None
        return {"lat": lat, "lng": lng}

    frm, to = parse_coords(origin), parse_coords(destination)
    if not frm or not to:
        return {"ok": False, "error": "origin and destination are required"}
    url = f"{OSRM_URL}/{frm['lng']},{frm['lat']};{to['lng']},{to['lat']}"
    params = {"overview": "full", "geometries": "polyline", "steps": "true"}
    try:
        async with httpx.AsyncClient(timeout=14.0, headers={"Accept": "application/json"}) as client:
            res = await client.get(url, params=params)
            data = res.json() if res.content else {}
    except Exception as exc:
        log.warning("AR routing failed: %s", exc)
        return {"ok": False, "error": "Routing failed"}
    if data.get("code") != "Ok" or not data.get("routes"):
        return {"ok": False, "error": f"Routing failed: {data.get('code') or 'unknown'}"}
    route0 = data["routes"][0]
    points = decode_polyline(str(route0.get("geometry") or ""))
    steps: list[dict[str, Any]] = []
    for leg in route0.get("legs") or []:
        for step in leg.get("steps") or []:
            maneuver = step.get("maneuver") or {}
            loc = maneuver.get("location") or []
            if len(loc) < 2:
                continue
            mtype = str(maneuver.get("type") or "")
            modifier = str(maneuver.get("modifier") or "")
            steps.append({
                "location": {"lat": float(loc[1]), "lng": float(loc[0])},
                "instruction": instruction_from_maneuver(mtype, modifier, str(step.get("name") or "")),
                "distanceMeters": float(step.get("distance") or 0),
                "maneuver": "-".join(x for x in (mtype, modifier) if x),
            })
    return {
        "ok": True,
        "destinationName": dest_name or "Destination",
        "destination": to,
        "points": points,
        "steps": steps,
        "distanceMeters": float(route0.get("distance") or 0),
        "durationSeconds": float(route0.get("duration") or 0),
    }


# --------------------------------------------------------------------------- #
# OpenCode command brain
# --------------------------------------------------------------------------- #
# Client-supplied AR state is normalized before it reaches the brain prompt.
_AR_HISTORY: dict[str, list[dict[str, str]]] = {}
_AR_HISTORY_LOCK = threading.Lock()
_AR_HISTORY_LIMIT = 16
_AR_BOX_MODES = ("map", "app", "visual", "media")
_AR_SECTIONS = ("camera", "navigation", "apps", "phone")
_AR_MODE_ALIASES = {
    "navigation": "map", "location": "map", "places": "map", "route": "map", "search": "map",
    "application": "app", "applications": "app", "apps": "app", "clipped": "app", "app_control": "app",
    "visuals": "visual", "visualisation": "visual", "visualization": "visual", "3d": "visual", "scene": "visual",
    "gallery": "media", "library": "media", "photos": "media", "captures": "media", "recordings": "media",
    "keep": "current", "unchanged": "current", "none": "current", "": "current",
}

_AR_BRAIN_PROMPT = """You are the command interpreter for PIXI's AR/VR HUD.
The user's connected-device location is: {location}.
The current time is: {clock}.

You receive the live AR HUD state and the recent conversation so you can resolve
follow-ups such as "navigate to the first one", "take me there", "the second cafe",
"that place", or "navigate to XYZ" using the conversation and the listed nearby places.

The AR box is ONE multipurpose card with exactly four modes:
- "map": the map, place search, routes, ETA and recenter view.
- "app": the unified embedded Second Desktop / application view box mirroring Monitor 2 live.
- "visual": a Three.js visual / 3D scene shown inside the box.
- "media": a saved camera photo or recording shown in the Smart Box. When
  several matching media items are displayed the Smart Box shows arrows to
  step through them; a single match has no arrows.

Full PIXI Application & Automation Brief:
- PIXI is an Electron desktop app pinned on Monitor 1 with **3 top-level UI modes**:
  1. **Main mode** (`new`) — main PIXI bridge with Chat Panel, Media Pill, Visual Hub, and Application View box.
  2. **Character Workspace** (`classic`) — 2D interactive office workspace with autonomous AI characters.
  3. **AR mode** (`ar`) — this full-screen AR/VR HUD.
- All Windows PC automation runs through **NVIDIA NOCA** strictly on **Monitor 2** (the virtual second monitor), where opened apps launch in separate maximized windows (never stealing Monitor 1 windows) and are mirrored live inside PIXI's unified application view box.
- Switching PIXI's top-level UI mode ("switch to main mode", "go to character workspace", "exit AR mode"), opening/closing PIXI's embedded application/desktop view ("close the application view"), minimizing/maximizing PIXI, closing Monitor 2 apps ("close Chrome/Notepad"), and all NOCA desktop automation tasks MUST use `"action": "pc"` with `"mode": "current"` so PIXI's main orchestrator executes them directly (do NOT confuse top-level PIXI mode switching with the 4 AR Smart Box tabs `map`/`app`/`visual`/`media`).
- General web lookups, factual research questions, and personal schedule/calendar/email questions ("am I free tomorrow?", "check my emails", "search X") use `"action": "chat"` (PIXI has built-in free live web search and direct Google Calendar / Gmail API access — never route calendar/email checks to `"pc"`).

Live AR state (JSON):
{context_json}

The JSON includes "box_mode" (which mode is active right now), "active_visual"
(the visual currently loaded in the box, if any) and "visuals" (existing visuals
with their ids and prompts). It also includes "section" (which AR HUD carousel
section is open: camera, navigation, apps or phone), "smart_box" (its mode,
the currently displayed media list and 1-based selected index) and "preview"
(whether a capture or recorder preview is visible). Use this state to
understand what the user is looking at and to touch ONLY the mode/panel the
request needs. Never redo work for a mode the request does not change.

Recent conversation (oldest to newest):
{history_text}

Allowed actions (pick EXACTLY ONE):
- "navigate": route to a destination, or follow up on a previous result ("take me to the first one", "go there", "navigate to XYZ").
- "eta": ask how long/far to a destination ("how long to X", "eta to X", "how far is the second one").
- "search": find nearby places without asking for navigation ("find a good cafe near me", "where is X", "show me coffee shops"). Requests phrased as asking PIXI or the manager to find/recommend a nearby place also use "search" with the place/category as query; AR runs the nearby search directly.
- "cancel": stop/cancel navigation ("stop", "cancel navigation", "end route").
- "recenter": re-center the map on the user ("recenter", "where am I").
- "visual": show, create, or edit a Three.js visual in the AR box ("show me a 3D rocket", "make it spin faster", "show the smart glasses visual"). Set "visual_action" to "load" (show an existing visual unchanged), "edit" (change an existing visual), or "new" (create a new scene). Set "visual_id" to the matching existing visual id for load/edit (use "visuals"; when the user says "this/that/the visual" or it is a follow-up, default to the "active_visual" id), and put a clean description in "visual_prompt" (for new: the scene to create; for edit: only the requested change; for load: empty). Set "mode":"visual".
- "mode": switch ONLY the AR Smart Box card between its 4 tabs without doing new work ("show the map", "go back to the map", "switch to the app box", "show the visual again", "show my photos"). Set "mode" to "map", "app", "visual" or "media". Do NOT use "mode" for switching PIXI's top-level app modes (Main / Character Workspace / exiting AR) — use "pc" for those.
- "capture": take a photo with the shared camera right now ("take a photo", "capture this", "snap a picture"). AR shows the capture preview centered in the HUD, saves the photo to the media library and briefly shows it.
- "record": start or stop a video recording with the shared camera ("start recording", "stop recording", "record a clip"). Set "record_action" to "start", "stop" or "toggle" (use the current recording state in "recording" from the context to resolve "toggle").
- "media": show saved photos/recordings in the Smart Box, or step through/select/close the media already shown ("show my photos from today", "show today's recording", "the next one", "previous photo", "open the second one", "show that photo again", "close the photo"). Set "media_action" to "show" (search/display a media list), "next"/"prev" (step through the currently displayed media list), "select" (choose an item in the list by 1-based "media_index"), or "close" (leave media view). Use "media_type" ("image" or "video", empty for any), "media_query" (clean subject/description/date filter) and "media_index" (1-based selection). leave "query"/"place_index" empty/0 for this action.
- "pc": control the Windows PC via NVIDIA NOCA on Monitor 2, close Monitor 2 apps, open/close PIXI's embedded application view, minimize/maximize PIXI, or switch PIXI's 3 top-level UI modes (Main mode, Character Workspace, exit AR mode). Examples: "open Chrome", "open ITU website on ITU profile", "close Notepad", "close the application view", "switch to main mode", "open character workspace", "play music".
- "chat": anything else, general questions, live web search/research, vague requests or conversation.

Context rules:
- "nearby_places" is the ordered result list (1 = first). If the user refers to one of these results by ordinal, position, pronoun, or by a name/address matching one of them, set "place_index" to its 1-based index.
- If the user names a new destination/category not in "nearby_places", set "place_index" to 0 and put the clean place or category in "query".
- Resolve references through the recent conversation and active query/route. For example, if a previous turn searched for cafes, "ok navigate to the first one" should be action "navigate" with place_index 1 (if nearby_places has cafes); if the first result was only mentioned in conversation, use its name as "query".
- A new explicit destination or category replaces the old one; do not carry over stale place_index then.
- For "pc", "chat", "cancel", "capture", "record", "media", "mode", "visual" and "recenter", place_index must be 0.
- Media follow-ups: "next/previous/that one/the second one/close the photo" refer to the "smart_box" media list and selected index in context. For next/prev/select keep "mode":"media" so the Smart Box stays in media view; for "close" set "mode":"current". If the user asks for media matching a date/subject/type, use media_action "show" with the filter in "media_query" and "media_type", and "mode":"media".
- Smart-box display rule (important): keep the AR smart box/panel in its current state by default. Do NOT switch the panel just because navigation/search/ETA/cancel/recenter/PC/chat was requested. For those actions, perform the work and update status/state but return mode "current" unless the user explicitly asked to show/switch/open/display a specific panel/mode.
- "capture" and "record" act on the HUD preview and shared recorder; they do NOT switch the Smart Box mode unless the user explicitly asked to show a panel too. Use "mode":"current" for those unless a panel was explicitly requested.
- Only return mode "map"/"app"/"visual"/"media" when the user explicitly asked to show/switch/open that panel, or when showing the panel is genuinely required to complete the requested work (for example a visual request, media browsing, or an app that must be visibly clipped/controlled in the box).
- If a panel must be shown temporarily for work (e.g. clipping an app to do a task) and the user did not ask to keep it shown, set "restore": true so the UI can return the panel to its previous state after the work.

Return strict JSON only, no markdown, no prose:
{{"action":"navigate|eta|search|cancel|recenter|visual|mode|capture|record|media|pc|chat","mode":"map|app|visual|media|current","query":"clean place search string or empty","place_index":0,"visual_action":"new|edit|load|","visual_id":"","visual_prompt":"","record_action":"start|stop|toggle|","media_action":"show|next|prev|select|close|","media_type":"image|video|","media_query":"","media_index":0,"reply":"short optional confirmation","restore":false,"confidence":0.0}}

Rules:
- "query" must be a clean place/category name with filler words removed (e.g. "take me to the nearest coffee shop" -> "coffee shop"; "open Chrome" -> "").
- Be liberal and context-aware; account for the current location and the current "box_mode" when interpreting places and requests.
- Use "pc" for any desktop automation/application control request, even vague ones like "open that app" or "clean up my desktop".
- Use "chat" for normal conversation or requests that are not navigation, PC control, visuals, media, capture/recording, or mode switching.
- Do not rely on fixed keywords; reason about the user's intent and the current state.
User utterance: {text}
"""


def _extract_json_object(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    raw = re.sub(r"<(?:thought|think)>.*?</(?:thought|think)>", "", raw, flags=re.S | re.I).strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.I)
    raw = re.sub(r"\s*```$", "", raw)
    try:
        val = json.loads(raw)
        if isinstance(val, dict):
            return val
    except Exception:
        pass
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start:
        try:
            val = json.loads(raw[start:end + 1])
            if isinstance(val, dict):
                return val
        except Exception:
            pass
    return None


def _safe_session_key(session_id: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(session_id or "").strip()).strip("_")
    return safe[:64] or "default"


def _clean_history(raw: Any, limit: int = _AR_HISTORY_LIMIT) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if not isinstance(raw, list):
        return out
    for item in raw[-limit:]:
        if not isinstance(item, dict):
            continue
        role = "assistant" if str(item.get("role") or "").strip().lower().startswith("assistant") else "user"
        message = re.sub(r"\s+", " ", str(item.get("text") or "")).strip()
        if not message:
            continue
        entry: dict[str, str] = {"role": role, "text": message[:800]}
        action = str(item.get("action") or "").strip()
        if action:
            entry["action"] = action[:40]
        query = str(item.get("query") or "").strip()
        if query:
            entry["query"] = query[:160]
        out.append(entry)
    return out[-limit:]


def _clean_media_item(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    mid = re.sub(r"[^A-Za-z0-9_-]+", "", str(raw.get("id") or ""))[:40]
    if not mid:
        return None
    mtype = str(raw.get("media_type") or raw.get("type") or "image").strip().lower()
    if mtype not in ("image", "video"):
        mtype = "image"
    subjects = raw.get("subjects")
    clean_subjects = []
    if isinstance(subjects, list):
        clean_subjects = [str(s).strip()[:60] for s in subjects[:8] if str(s).strip()]
    return {
        "id": mid,
        "media_type": mtype,
        "type": mtype,
        "created_date": str(raw.get("created_date") or "").strip()[:10],
        "created_time": str(raw.get("created_time") or "").strip()[:8],
        "duration": round(float(_parse_float(raw.get("duration")) or 0.0), 2),
        "description": str(raw.get("description") or "").strip()[:160],
        "subjects": clean_subjects,
        "url": f"/api/media/{mid}/file",
    }


def _clean_context(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    places: list[dict[str, Any]] = []
    raw_places = data.get("places")
    if isinstance(raw_places, list):
        for p in raw_places[:10]:
            if not isinstance(p, dict):
                continue
            name = str(p.get("name") or "").strip()[:160]
            address = str(p.get("address") or "").strip()[:240]
            distance = str(p.get("distanceText") or "").strip()[:40]
            loc = p.get("location") if isinstance(p.get("location"), dict) else {}
            lat = _parse_float(loc.get("lat"))
            lng = _parse_float(loc.get("lng"))
            item: dict[str, Any] = {"name": name, "address": address, "distanceText": distance}
            if lat is not None and lng is not None and abs(lat) <= 90 and abs(lng) <= 180:
                item["location"] = {"lat": lat, "lng": lng}
            if name or address:
                places.append(item)
    route = data.get("route") if isinstance(data.get("route"), dict) else None
    clean_route: dict[str, Any] | None = None
    if route:
        clean_route = {
            "name": str(route.get("name") or "").strip()[:160],
            "distanceMeters": _parse_float(route.get("distanceMeters")) or 0,
            "durationSeconds": _parse_float(route.get("durationSeconds")) or 0,
        }
    box_mode = str(data.get("box_mode") or "").strip().lower()
    if box_mode not in _AR_BOX_MODES:
        box_mode = "map"
    active_visual: dict[str, str] | None = None
    raw_visual = data.get("visual")
    if isinstance(raw_visual, dict):
        vid = str(raw_visual.get("id") or "").strip()[:40]
        vprompt = str(raw_visual.get("prompt") or "").strip()[:240]
        if vid or vprompt:
            active_visual = {"id": vid, "prompt": vprompt}
    # --- typed HUD context: carousel section, Smart Box media state, preview --- #
    section = str(
        data.get("section") or data.get("active_section") or data.get("carousel_mode") or ""
    ).strip().lower()
    if section not in _AR_SECTIONS:
        section = "camera"
    raw_box = data.get("smart_box") if isinstance(data.get("smart_box"), dict) else {}
    raw_media = raw_box.get("media") if isinstance(raw_box.get("media"), list) else (
        raw_box.get("items") if isinstance(raw_box.get("items"), list) else []
    )
    media_list = [m for m in (_clean_media_item(it) for it in raw_media[:12]) if m]
    smart_mode = str(raw_box.get("mode") or box_mode).strip().lower()
    if smart_mode not in _AR_BOX_MODES:
        smart_mode = box_mode
    try:
        media_index = int(
            raw_box.get("media_index") or raw_box.get("selected_index")
            or raw_box.get("index") or 0
        )
    except Exception:
        media_index = 0
    if media_index < 1 or media_index > len(media_list):
        media_index = 1 if media_list else 0
    active_media = media_list[media_index - 1] if 1 <= media_index <= len(media_list) else None
    raw_preview = data.get("preview") if isinstance(data.get("preview"), dict) else {}
    preview_kind = str(raw_preview.get("kind") or data.get("preview_kind") or "").strip().lower()
    if preview_kind not in ("", "capture", "recorder", "media"):
        preview_kind = ""
    preview = {
        "active": bool(raw_preview.get("active") or preview_kind),
        "kind": preview_kind,
        "media_type": str(raw_preview.get("media_type") or "").strip().lower()[:12],
    }
    rec_state = str(data.get("recording_state") or "").strip().upper()[:20]
    smart_box = {
        "mode": smart_mode,
        "media": media_list,
        "media_index": media_index,
        "count": len(media_list),
        "selected_media": active_media,
    }
    if rec_state:
        smart_box["recording_state"] = rec_state
    return {
        "places": places,
        "last_query": str(data.get("query") or "").strip()[:160],
        "route": clean_route,
        "active_tool": str(data.get("active_tool") or "").strip()[:40],
        "box_mode": box_mode,
        "visual": active_visual,
        "section": section,
        "smart_box": smart_box,
        "active_media": active_media,
        "preview": preview,
    }


def _visual_manifest_items() -> list[dict[str, Any]]:
    try:
        p = config.VISUALS / "manifest.json"
        if not p.exists():
            return []
        data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        return [it for it in data if isinstance(it, dict) and it.get("id")] if isinstance(data, list) else []
    except Exception:
        return []


def _visual_gallery_brief(limit: int = 20) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for it in _visual_manifest_items()[-limit:]:
        out.append({
            "id": str(it.get("id") or ""),
            "prompt": str(it.get("prompt") or "")[:220],
            "revision": int(it.get("revision") or 1),
            "updated_at": int(it.get("updated_at") or it.get("created_at") or 0),
        })
    return out


def _load_visual_item(item_id: str = "") -> dict[str, Any] | None:
    items = _visual_manifest_items()
    target = None
    if item_id:
        target = next((it for it in items if str(it.get("id")) == str(item_id)), None)
    elif items:
        target = sorted(items, key=lambda it: int(it.get("updated_at") or it.get("created_at") or 0))[-1]
    if not target:
        return None
    fp = config.VISUALS / str(target.get("file") or f"{target.get('id')}.html")
    try:
        html = fp.read_text(encoding="utf-8", errors="replace") if fp.exists() else ""
    except Exception:
        html = ""
    if not html.strip():
        return None
    return {"id": str(target.get("id") or ""), "prompt": str(target.get("prompt") or ""), "html": html}


def _merge_history(session_key: str, client_history: Any) -> list[dict[str, str]]:
    client = _clean_history(client_history)
    with _AR_HISTORY_LOCK:
        stored = list(_AR_HISTORY.get(session_key, []))
    if client:
        return client[-_AR_HISTORY_LIMIT:]
    return stored[-_AR_HISTORY_LIMIT:]


def _remember_turn(session_key: str, text: str, reply: str, action: str = "", query: str = "") -> None:
    if not session_key:
        return
    clean_text = re.sub(r"\s+", " ", str(text or "")).strip()[:800]
    clean_reply = re.sub(r"\s+", " ", str(reply or "")).strip()[:800]
    with _AR_HISTORY_LOCK:
        turns = list(_AR_HISTORY.get(session_key, []))
        if clean_text:
            if not (turns and turns[-1].get("role") == "user" and turns[-1].get("text") == clean_text):
                turns.append({"role": "user", "text": clean_text})
        if clean_reply:
            entry = {"role": "assistant", "text": clean_reply}
            if action:
                entry["action"] = str(action)[:40]
            if query:
                entry["query"] = str(query)[:160]
            turns.append(entry)
        _AR_HISTORY[session_key] = turns[-_AR_HISTORY_LIMIT:]


def _format_history(history: list[dict[str, str]]) -> str:
    if not history:
        return "(no previous turns)"
    lines: list[str] = []
    for item in history:
        who = "Assistant" if item.get("role") == "assistant" else "User"
        extra = ""
        if item.get("action"):
            extra += f" [action={item['action']}]"
        if item.get("query"):
            extra += f" [query={item['query']}]"
        lines.append(f"{who}: {item.get('text', '')}{extra}")
    return "\n".join(lines)


def _normalize_intent(data: dict[str, Any] | None, text: str) -> dict[str, Any] | None:
    if not isinstance(data, dict):
        return None
    action = str(data.get("action") or "").strip().lower().replace("-", "_")
    aliases = {
        "route": "navigate", "navigation": "navigate", "directions": "navigate", "go": "navigate",
        "time": "eta", "duration": "eta", "find": "search", "places": "search", "lookup": "search",
        "stop": "cancel", "end": "cancel", "center": "recenter", "pc_control": "pc", "control": "pc",
        "desktop": "pc", "assistant": "chat", "unknown": "chat", "none": "chat",
        "show_visual": "visual", "generate_visual": "visual", "create_visual": "visual",
        "edit_visual": "visual", "draw": "visual", "scene": "visual",
        "switch": "mode", "switch_mode": "mode", "set_mode": "mode", "box_mode": "mode", "show_mode": "mode",
        "take_photo": "capture", "photo": "capture", "snapshot": "capture", "take_picture": "capture",
        "record_video": "record", "recording": "record", "video_record": "record",
        "media_control": "media", "media_selection": "media", "gallery": "media", "photos": "media",
        "library": "media", "show_media": "media", "media_show": "media", "media_select": "media",
    }
    action = aliases.get(action, action)
    raw_mode = str(data.get("mode") or "").strip().lower().replace("-", "_")
    mode = _AR_MODE_ALIASES.get(raw_mode, raw_mode)
    if mode not in ("map", "app", "visual", "media", "current"):
        mode = "current"
    if action == "mode" and mode == "current":
        action = "chat"
    if action not in (
        "navigate", "eta", "search", "cancel", "recenter", "pc", "chat", "visual", "mode",
        "capture", "record", "media",
    ):
        return None
    query = str(data.get("query") or "").strip()
    reply = str(data.get("reply") or "").strip()
    conf = _parse_float(data.get("confidence"))
    raw_index = data.get("place_index", data.get("index", data.get("result_index", data.get("choice", 0))))
    try:
        place_index = int(float(raw_index or 0))
    except Exception:
        place_index = 0
    if place_index < 1:
        place_index = 0
    if action in ("cancel", "recenter", "pc", "chat", "visual", "mode", "capture", "record", "media"):
        place_index = 0
    raw_va = str(data.get("visual_action") or data.get("visual_mode") or "").strip().lower().replace("-", "_")
    visual_action = {
        "show": "load", "open": "load", "display": "load", "view": "load",
        "existing": "load", "load": "load",
        "create": "new", "generate": "new", "make": "new", "new": "new",
        "edit": "edit", "change": "edit", "modify": "edit", "update": "edit", "tweak": "edit",
    }.get(raw_va, "")
    visual_id = str(data.get("visual_id") or data.get("target_id") or "").strip()[:40]
    visual_prompt = str(data.get("visual_prompt") or data.get("prompt") or "").strip()
    if action == "visual":
        if not query and visual_prompt:
            query = visual_prompt
        elif query and not visual_prompt:
            visual_prompt = query
        if visual_action not in ("new", "edit", "load"):
            visual_action = "new" if visual_prompt else "load"
        mode = "visual"
    else:
        visual_action = ""
        visual_id = ""
        visual_prompt = ""

    # --- capture / recorder / media selection ------------------------- #
    raw_ra = str(data.get("record_action") or data.get("recording_action") or "").strip().lower()
    record_action = {
        "start": "start", "begin": "start", "on": "start", "record": "start",
        "stop": "stop", "end": "stop", "finish": "stop", "halt": "stop", "off": "stop",
        "toggle": "toggle",
    }.get(raw_ra, "")
    if action == "record" and record_action not in ("start", "stop", "toggle"):
        record_action = "toggle"
    if action != "record":
        record_action = ""
    raw_mi = data.get("media_index", data.get("media_item_index", data.get("item_index", 0)))
    try:
        media_index = int(float(raw_mi or 0))
    except Exception:
        media_index = 0
    if media_index < 1:
        media_index = 0
    raw_ma = str(data.get("media_action") or data.get("gallery_action") or "").strip().lower().replace("-", "_")
    media_action = {
        "show": "show", "display": "show", "open": "show", "view": "show", "list": "show",
        "search": "show", "find": "show", "filter": "show",
        "next": "next", "forward": "next", "right": "next", "advance": "next",
        "prev": "prev", "previous": "prev", "back": "prev", "left": "prev", "backward": "prev",
        "select": "select", "choose": "select", "pick": "select", "open_item": "select",
        "close": "close", "hide": "close", "dismiss": "close", "exit": "close",
    }.get(raw_ma, "")
    if action == "media" and media_action not in ("show", "next", "prev", "select", "close"):
        media_action = "select" if media_index else "show"
    if action != "media":
        media_action = ""
    raw_mt = str(data.get("media_type") or data.get("media_kind") or "").strip().lower()
    media_type = {
        "image": "image", "photo": "image", "picture": "image", "still": "image", "images": "image", "photos": "image",
        "video": "video", "clip": "video", "recording": "video", "movie": "video", "videos": "video", "recordings": "video",
    }.get(raw_mt, "")
    media_query = str(data.get("media_query") or data.get("media_filter") or "").strip()
    if action == "media":
        if not media_query and query:
            media_query = query
        query = ""
        if media_action == "close":
            mode = "current"
        elif media_action in ("show", "next", "prev", "select"):
            mode = "media"
    else:
        media_action = ""
        media_index = 0
        media_type = ""
        media_query = ""
    if action in ("capture", "record"):
        query = ""
    if action == "mode":
        query = ""
    restore = bool(data.get("restore") is True or str(data.get("restore") or "").strip().lower() in ("1", "true", "yes"))
    if mode == "current":
        restore = False
    return {
        "action": action,
        "mode": mode,
        "query": query,
        "place_index": place_index,
        "reply": reply,
        "confidence": conf if conf is not None else 0.7,
        "visual_action": visual_action,
        "visual_id": visual_id,
        "visual_prompt": visual_prompt,
        "record_action": record_action,
        "media_action": media_action,
        "media_index": media_index,
        "media_type": media_type,
        "media_query": media_query,
        "restore": restore,
    }


async def _classify_with_opencode(
    text: str,
    lat: float | None,
    lng: float | None,
    *,
    session_id: str = "",
    history: list[dict[str, str]] | None = None,
    context: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str, str]:
    """Classify via the same OpenCode session brain used by the main app.

    All conversational context is sent to the AI brain; there is intentionally
    no keyword/regex intent fallback. Returns ``(intent, engine, error)``.
    """
    location = (
        f"lat {lat:.6f}, lng {lng:.6f}" if lat is not None and lng is not None
        else "unknown (no device coordinates yet)"
    )
    clean_ctx = _clean_context(context)
    history_text = _format_history(_clean_history(history))
    context_json = json.dumps(
        {
            "nearby_places": clean_ctx["places"],
            "last_query": clean_ctx["last_query"],
            "active_route": clean_ctx["route"],
            "active_tool": clean_ctx["active_tool"],
            "box_mode": clean_ctx["box_mode"],
            "active_visual": clean_ctx["visual"],
            "visuals": _visual_gallery_brief(),
            "section": clean_ctx.get("section") or "camera",
            "smart_box": clean_ctx.get("smart_box") or {},
            "preview": clean_ctx.get("preview") or {},
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    prompt = _AR_BRAIN_PROMPT.format(
        location=location,
        clock=time.strftime("%Y-%m-%d %H:%M"),
        context_json=context_json,
        history_text=history_text,
        text=text,
    )
    engine = "unavailable"
    error = ""
    raw_output = ""
    # Fast direct HTTP JSON classification first (~0.5-1s), matching the upgraded
    # main pipeline so AR mode never stalls on opencode CLI rollovers.
    try:
        from . import grok

        jobj = await asyncio.wait_for(
            grok.json_task(
                "Return ONE strict JSON object matching the schema requested in the prompt. No markdown, no prose.",
                prompt,
                max_tokens=360,
                profile="fast",
            ),
            timeout=10.0,
        )
        parsed = _normalize_intent(jobj if isinstance(jobj, dict) else _extract_json_object(str(jobj or "")), text)
        if parsed:
            return parsed, "grok:fast", ""
    except Exception as exc:
        log.debug("AR fast json_task failed; falling back to opencode prompt: %s", exc)

    try:
        from . import agent

        session_key = "opencode_ar_command_session"
        if str(session_id or "").strip():
            session_key += "_" + _safe_session_key(session_id)
        result = await agent._run_opencode_prompt(
            prompt,
            cwd=str(config.ROOT.parent),
            session_key=session_key,
            timeout=25,
            continue_last=False,
            direct_fallback=True,
            prefer_direct=True,
        )
        raw_output = str(result.get("output") or "").strip()
        if result.get("ok"):
            engine = f"opencode:{result.get('model') or 'active'}"
        else:
            error = str(result.get("error") or result.get("stderr") or "OpenCode did not respond.")[:300]
    except Exception as exc:
        error = str(exc)[:300]
        log.warning("AR OpenCode classification failed: %s", exc)
    parsed = _normalize_intent(_extract_json_object(raw_output), text)
    if parsed:
        return parsed, engine, error
    # Graceful fallback: never fail a user request just because a free model
    # replied in prose instead of strict JSON — hand off cleanly to PIXI chat.
    if raw_output:
        fallback = _normalize_intent({"action": "chat", "mode": "current"}, text)
        if fallback:
            return fallback, engine, ""
    if not error:
        error = "The command brain returned no output."
    return None, engine, error


class CommandIn(BaseModel):
    text: str = ""
    lat: float | None = None
    lng: float | None = None
    persona_id: str | None = None
    lang: str = "auto"
    session_id: str = ""
    history: list[dict[str, Any]] = Field(default_factory=list)
    context: dict[str, Any] = Field(default_factory=dict)


AR_NATIVE_ACTIONS = {"navigate", "search", "eta", "cancel", "recenter", "visual", "mode"}


async def classify_command(
    text: str,
    lat: float | None = None,
    lng: float | None = None,
    *,
    session_id: str = "",
    history: list[dict[str, Any]] | None = None,
    context: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str, str, dict[str, Any], str, list[dict[str, str]]]:
    """Classify an AR command and return (intent, engine, brain_error, clean_ctx, session_key, merged_history)."""
    text = (text or "").strip()
    if not text:
        return None, "none", "Empty command.", {}, "default", []
    if lat is None or lng is None:
        loc = await resolve_ip_location()
        if loc:
            lat, lng = float(loc["lat"]), float(loc["lng"])
    session_key = _safe_session_key(session_id) if str(session_id or "").strip() else "default"
    clean_ctx = _clean_context(context)
    merged_history = _merge_history(session_key, history)
    intent, engine, brain_error = await _classify_with_opencode(
        text,
        lat,
        lng,
        session_id=session_id,
        history=merged_history,
        context=clean_ctx,
    )
    return intent, engine, brain_error, clean_ctx, session_key, merged_history


def _resolve_media_date(text: str) -> str:
    raw = str(text or "").strip().lower()
    if not raw:
        return ""
    m = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", raw)
    if m:
        try:
            return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        except Exception:
            return ""
    if re.search(r"\byesterday\b", raw):
        return (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    if re.search(r"\btoday\b", raw):
        return datetime.now().strftime("%Y-%m-%d")
    return ""


def _media_public(items: Any, limit: int = 24) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(items, list):
        return out
    for raw in items[:limit]:
        clean = _clean_media_item(raw)
        if not clean:
            continue
        item = dict(clean)
        try:
            item["created_at"] = int(raw.get("created_at") or 0)
            item["duration"] = round(float(raw.get("duration") or 0.0), 2)
            item["filename"] = str(raw.get("filename") or "")[:160]
        except Exception:
            pass
        out.append(item)
    return out


def _ar_manager_name() -> dict[str, str]:
    pid = "pixi"
    name = "Pixi"
    try:
        from . import agent

        pid = str(agent.manager_persona_id() or "pixi")
        p = agent.persona(pid) or {}
        name = str(p.get("name") or name).strip() or "Pixi"
    except Exception:
        pass
    return {"id": pid, "name": name}


async def execute_command(
    text: str,
    lat: float | None = None,
    lng: float | None = None,
    persona_id: str | None = None,
    lang: str = "auto",
    session_id: str = "",
    history: list[dict[str, Any]] | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    text = (text or "").strip()
    if not text:
        return {"ok": False, "error": "Empty command."}
    mark_ar_active()
    intent, engine, brain_error, clean_ctx, session_key, merged_history = await classify_command(
        text,
        lat,
        lng,
        session_id=session_id,
        history=history,
        context=context,
    )
    places = clean_ctx["places"]
    if not intent:
        reply = "The PIXI command brain is unavailable right now. Please try that again in a moment."
        _remember_turn(session_key, text, reply)
        return {
            "ok": False,
            "action": "chat",
            "query": "",
            "reply": reply,
            "error": brain_error or "The command brain did not return a usable classification.",
            "engine": engine,
            "brain_error": brain_error,
        }

    action = intent["action"]
    query = str(intent.get("query") or "").strip()
    reply = str(intent.get("reply") or "").strip()
    place_index = int(intent.get("place_index") or 0)
    intent_mode = str(intent.get("mode") or "current")
    restore = bool(intent.get("restore"))
    selected = places[place_index - 1] if 1 <= place_index <= len(places) else None
    result: dict[str, Any]

    if action in ("navigate", "search", "eta"):
        if selected:
            query = query or str(selected.get("name") or "").strip()
        if not query and not selected:
            reply = reply or "Which place should I look for?"
            result = {
                "ok": False,
                "action": action,
                "mode": intent_mode or "current",
                "restore": restore,
                "query": "",
                "reply": reply,
                "error": "I need a place name or category for that.",
                "engine": engine,
                "brain_error": brain_error,
            }
        else:
            label = str(selected.get("name") or query) if selected else query
            if action == "navigate":
                reply = reply or f"Navigating to {label}."
            elif action == "eta":
                reply = reply or f"Estimating the trip to {label}."
            else:
                reply = reply or f"Searching for {query} near you."
            result = {
                "ok": True,
                "action": action,
                "mode": intent_mode or "current",
                "restore": restore,
                "query": query,
                "reply": reply,
                "confidence": intent.get("confidence"),
                "engine": engine,
                "brain_error": brain_error,
                "place_index": place_index if selected else 0,
                "place": selected,
            }
    elif action == "cancel":
        result = {
            "ok": True,
            "action": "cancel",
            "mode": intent_mode or "current",
            "restore": restore,
            "query": "",
            "reply": reply or "Navigation stopped.",
            "engine": engine,
            "brain_error": brain_error,
        }
    elif action == "recenter":
        result = {
            "ok": True,
            "action": "recenter",
            "mode": intent_mode or "current",
            "restore": restore,
            "query": "",
            "reply": reply or "Recentering on your location.",
            "engine": engine,
            "brain_error": brain_error,
        }
    elif action == "capture":
        result = {
            "ok": True,
            "action": "capture",
            "ar_command": "capture",
            "mode": intent_mode or "current",
            "restore": restore,
            "query": "",
            "reply": reply or "Capturing a photo.",
            "engine": engine,
            "brain_error": brain_error,
        }
    elif action == "record":
        from . import visual_intelligence

        svc = visual_intelligence.get_service()
        rec_snap = svc.camera.recording_snapshot()
        cur_state = str(rec_snap.get("state") or "IDLE").upper()
        ra = str(intent.get("record_action") or "toggle").lower()
        if ra not in ("start", "stop", "toggle"):
            ra = "toggle"
        if ra == "toggle":
            ra = "stop" if cur_state in ("INITIALIZING", "RECORDING", "STOPPING") else "start"
        active_rec = cur_state in ("INITIALIZING", "RECORDING", "STOPPING")
        if ra == "start":
            default_rec_reply = "Recording started." if not active_rec else "Already recording."
        else:
            default_rec_reply = "Stopping the recording." if active_rec else "There is no recording in progress."
        result = {
            "ok": True,
            "action": "record",
            "ar_command": "record_start" if ra == "start" else "record_stop",
            "record_action": ra,
            "recording_state": cur_state,
            "mode": intent_mode or "current",
            "restore": restore,
            "query": "",
            "reply": reply or default_rec_reply,
            "engine": engine,
            "brain_error": brain_error,
        }
    elif action == "media":
        from . import visual_intelligence

        svc = visual_intelligence.get_service()
        svc.ensure_ready()
        ma = str(intent.get("media_action") or "show").lower()
        mtype = str(intent.get("media_type") or "")
        mq = str(intent.get("media_query") or "").strip()
        box = clean_ctx.get("smart_box") or {}
        box_media = _media_public(box.get("media") or [])
        box_index = int(box.get("media_index") or 0)
        media_items: list[dict[str, Any]] = []
        out_index = 0
        if ma == "close":
            media_items = box_media
            out_index = 0
            default_media_reply = "Closing the media view."
            res_mode = "current"
        elif ma in ("next", "prev"):
            if box_media:
                media_items = box_media
                base = box_index - 1 if 1 <= box_index <= len(media_items) else 0
                if ma == "next":
                    out_index = (base + 1) % len(media_items) + 1
                else:
                    out_index = (base - 1) % len(media_items) + 1
            else:
                try:
                    media_items = _media_public(await asyncio.to_thread(svc.list_media, limit=24))
                except Exception:
                    media_items = []
                out_index = 1 if media_items else 0
            default_media_reply = "Showing the next item." if ma == "next" else "Showing the previous item."
            res_mode = "media"
        elif ma == "select":
            media_items = box_media
            want = int(intent.get("media_index") or 0)
            if not media_items:
                try:
                    media_items = _media_public(await asyncio.to_thread(svc.list_media, limit=24))
                except Exception:
                    media_items = []
            if media_items:
                out_index = want if 1 <= want <= len(media_items) else 1
            default_media_reply = "Showing that item." if out_index else "There is no media to show."
            res_mode = "media"
        else:  # show
            date_str = _resolve_media_date(mq)
            try:
                if date_str:
                    items = await asyncio.to_thread(
                        svc.list_media, date=date_str, media_type=mtype, limit=24
                    )
                else:
                    items = await asyncio.to_thread(
                        svc.list_media, media_type=mtype, q=mq, limit=24
                    )
            except Exception:
                items = []
            media_items = _media_public(items)
            out_index = 1 if media_items else 0
            default_media_reply = (
                f"Showing {len(media_items)} matching media item(s)." if media_items
                else "I couldn't find any saved media matching that."
            )
            res_mode = "media"
        selected_media = media_items[out_index - 1] if 1 <= out_index <= len(media_items) else None
        result = {
            "ok": True,
            "action": "media",
            "mode": res_mode,
            "restore": restore,
            "media_action": ma,
            "query": mq,
            "media_query": mq,
            "media_type": mtype,
            "media": media_items,
            "media_index": out_index,
            "selected_media": selected_media,
            "reply": reply or default_media_reply,
            "engine": engine,
            "brain_error": brain_error,
        }
    elif action == "mode":
        target = intent_mode if intent_mode in _AR_BOX_MODES else "map"
        visual_payload = None
        media_payload = None
        media_index_out = 0
        if target == "visual":
            active_vid = str((clean_ctx.get("visual") or {}).get("id") or "")
            visual_payload = _load_visual_item(active_vid) if active_vid else None
            if not visual_payload:
                visual_payload = _load_visual_item("")
        if target == "media":
            box_media = _media_public((clean_ctx.get("smart_box") or {}).get("media") or [])
            if not box_media:
                try:
                    from . import visual_intelligence

                    svc = visual_intelligence.get_service()
                    svc.ensure_ready()
                    box_media = _media_public(await asyncio.to_thread(svc.list_media, limit=24))
                except Exception:
                    box_media = []
            media_payload = box_media
            media_index_out = 1 if box_media else 0
        default_reply = {
            "map": "Switching back to the map.",
            "app": "Switching to the app.",
            "visual": "Showing the visual.",
            "media": "Showing your media." if media_payload else "There is no saved media to show yet.",
        }.get(target, "")
        if target == "visual" and not visual_payload and not reply:
            reply = "There is no visual to show yet. Ask me to create one."
        if target == "media" and not media_payload and not reply:
            reply = default_reply
        result = {
            "ok": True,
            "action": "mode",
            "mode": target,
            "restore": restore,
            "query": "",
            "reply": reply or default_reply,
            "engine": engine,
            "brain_error": brain_error,
            "visual": visual_payload,
            "media": media_payload,
            "media_index": media_index_out,
            "media_action": "show" if target == "media" else "",
        }
    elif action == "visual":
        vaction = str(intent.get("visual_action") or "").strip().lower()
        vid = str(intent.get("visual_id") or "").strip()
        vprompt = str(intent.get("visual_prompt") or query or "").strip()
        active_vid = str((clean_ctx.get("visual") or {}).get("id") or "")
        if vaction not in ("new", "edit", "load"):
            vaction = "new" if vprompt else ("load" if (vid or active_vid) else "new")
        if vaction == "load":
            target_id = vid or active_vid
            item = _load_visual_item(target_id) if target_id else None
            if not item and not target_id:
                item = _load_visual_item("")
            if item:
                result = {
                    "ok": True,
                    "action": "visual",
                    "mode": "visual",
                    "visual_action": "load",
                    "query": "",
                    "item_id": item["id"],
                    "visual": item,
                    "reply": reply or f"Showing the visual: {item.get('prompt') or item['id']}.",
                    "engine": engine,
                    "brain_error": brain_error,
                }
            else:
                result = {
                    "ok": False,
                    "action": "visual",
                    "mode": "visual",
                    "visual_action": "load",
                    "query": "",
                    "reply": reply or "I couldn't find that visual.",
                    "error": "Visual not found.",
                    "engine": engine,
                    "brain_error": brain_error,
                }
        elif not vprompt:
            result = {
                "ok": False,
                "action": "visual",
                "mode": "visual",
                "visual_action": vaction,
                "query": "",
                "reply": reply or "What should the visual show?",
                "error": "Missing visual description.",
                "engine": engine,
                "brain_error": brain_error,
            }
        else:
            selected_id = vid if vaction == "edit" else ""
            if vaction == "edit" and not selected_id:
                selected_id = active_vid
            try:
                from . import main as app_main
                job_id = await app_main.enqueue_visual_job(vprompt, selected_id=selected_id)
            except Exception as exc:
                log.warning("AR visual job start failed: %s", exc)
                result = {
                    "ok": False,
                    "action": "visual",
                    "mode": "visual",
                    "visual_action": vaction,
                    "query": vprompt,
                    "reply": reply or "I couldn't start visual generation.",
                    "error": str(exc)[:400],
                    "engine": engine,
                    "brain_error": brain_error,
                }
            else:
                default_reply = ("Vega is creating the visual..." if vaction == "new"
                                 else "Vega is updating the visual...")
                result = {
                    "ok": True,
                    "action": "visual",
                    "mode": "visual",
                    "visual_action": vaction,
                    "query": vprompt,
                    "visual_id": selected_id,
                    "job_id": job_id,
                    "reply": reply or default_reply,
                    "engine": engine,
                    "brain_error": brain_error,
                }
    else:
        # PC control / general conversation -> same PIXI agent pipeline as the main app.
        try:
            from . import agent
        except Exception as exc:
            result = {
                "ok": False,
                "action": action,
                "mode": intent_mode if intent_mode in _AR_BOX_MODES else "",
                "reply": reply,
                "error": str(exc),
                "engine": engine,
                "brain_error": brain_error,
            }
        else:
            route_hint = "pc_control" if action == "pc" else ""
            try:
                agent_result = await agent.respond(
                    text,
                    persona_id=persona_id or None,
                    lang=lang or "auto",
                    allow_tools=True,
                    route=route_hint,
                )
            except Exception as exc:
                log.warning("AR agent hand-off failed: %s", exc)
                result = {
                    "ok": False,
                    "action": action,
                    "mode": intent_mode if intent_mode in _AR_BOX_MODES else "",
                    "reply": reply,
                    "error": str(exc)[:400],
                    "engine": engine,
                    "brain_error": brain_error,
                }
            else:
                answer = str(agent_result.get("reply") or "").strip() or reply or "Done."
                result = {
                    "ok": True,
                    "action": action,
                    "mode": intent_mode if intent_mode in _AR_BOX_MODES else "current",
                    "restore": restore,
                    "query": "",
                    "reply": answer,
                    "engine": engine,
                    "brain_error": brain_error,
                    "model": agent_result.get("model") or "",
                    "agent_engine": "pc_control" if action == "pc" else "chat",
                    "persona_id": agent_result.get("persona_id") or persona_id or "",
                    "tools": agent_result.get("tools") or [],
                    "task_id": agent_result.get("task_id") or "",
                    "task_status": agent_result.get("task_status") or "",
                    "assigned_to": agent_result.get("assigned_to") or "",
                    "team_turns": agent_result.get("team_turns") or [],
                    "error": agent_result.get("error") or "",
                }
    _remember_turn(
        session_key,
        text,
        str(result.get("reply") or ""),
        action=str(result.get("action") or ""),
        query=str(result.get("query") or ""),
    )
    return result


@router.post("/command")
async def ar_command(body: CommandIn) -> dict[str, Any]:
    return await execute_command(
        body.text,
        body.lat,
        body.lng,
        body.persona_id,
        body.lang,
        session_id=body.session_id,
        history=body.history,
        context=body.context,
    )


async def _transcribe_audio(raw: bytes, lang: str = "auto") -> tuple[str, str]:
    """Transcribe AR voice with Google Web Speech (no Groq/LLM key needed)."""
    import asyncio

    from . import stt

    if not raw:
        return "", "empty_audio"
    return await asyncio.to_thread(stt.transcribe_google, raw, lang)


def _parse_json_field(raw: str, fallback: Any) -> Any:
    value = (raw or "").strip()
    if not value:
        return fallback
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, type(fallback)) else fallback
    except Exception:
        return fallback


@router.post("/voice")
async def ar_voice(
    audio: UploadFile = File(...),
    browser_text: str = Form(""),
    lang: str = Form("auto"),
    lat: str = Form(""),
    lng: str = Form(""),
    persona_id: str = Form(""),
    session_id: str = Form(""),
    history: str = Form(""),
    context: str = Form(""),
    token: str = Header("", alias="X-Pixi-Token"),
) -> dict[str, Any]:
    raw = await audio.read()
    text = (browser_text or "").strip()
    stt_error = ""
    if not text:
        text, stt_error = await _transcribe_audio(raw, lang)
    if not text:
        return {"ok": False, "error": "I did not catch that.", "stt_error": stt_error or "empty"}
    lat_f, lng_f = _parse_float(lat), _parse_float(lng)
    result = await execute_command(
        text,
        lat_f,
        lng_f,
        persona_id or None,
        lang or "auto",
        session_id=session_id or "",
        history=_parse_json_field(history, []),
        context=_parse_json_field(context, {}),
    )
    result["transcript"] = text
    result["stt_error"] = stt_error
    return result


# --------------------------------------------------------------------------- #
# mobile hardware relay (LAN side server, default port 8767)
# --------------------------------------------------------------------------- #
_MOBILE_PORT = int(os.environ.get("PIXI_AR_MOBILE_PORT") or "8767")
_MOBILE_HOST = os.environ.get("PIXI_AR_MOBILE_HOST") or "0.0.0.0"
_SESSIONS: dict[str, dict[str, Any]] = {}
_MOBILE_WS: dict[str, Any] = {}
_SESSIONS_LOCK = threading.Lock()
_MAIN_LOOP: asyncio.AbstractEventLoop | None = None
_RELAY_SERVER: Any = None


def _lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.settimeout(0.6)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        finally:
            s.close()
    except Exception:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    return "127.0.0.1"


def _clean_code(raw: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(raw or "").upper())[:8]


def create_mobile_session() -> dict[str, Any]:
    code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
    token = secrets.token_urlsafe(18)
    now = _now()
    lan = _lan_ip()
    url = f"http://{lan}:{_MOBILE_PORT}/m?code={code}"
    session = {
        "code": code, "token": token, "created_at": now, "expires_at": now + 600,
        "paired": False, "connected": False, "last_seen": 0.0, "device": "",
        "sensors": {}, "url": url, "lan_ip": lan, "port": _MOBILE_PORT,
    }
    with _SESSIONS_LOCK:
        # prune expired sessions occasionally
        for k, v in list(_SESSIONS.items()):
            if now - float(v.get("expires_at") or 0) > 60:
                _SESSIONS.pop(k, None)
        _SESSIONS[code] = session
    return {k: v for k, v in session.items() if k not in ("token",)}


def _session_public(session: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": True,
        "code": session.get("code"),
        "paired": bool(session.get("paired")),
        "connected": bool(session.get("connected")),
        "last_seen": session.get("last_seen") or 0,
        "device": session.get("device") or "",
        "sensors": session.get("sensors") or {},
        "url": session.get("url") or "",
        "lan_ip": session.get("lan_ip") or "",
        "port": session.get("port") or _MOBILE_PORT,
        "expires_at": session.get("expires_at") or 0,
    }


@router.post("/mobile/session")
async def ar_mobile_session() -> dict[str, Any]:
    session = create_mobile_session()
    session["ok"] = True
    return session


@router.get("/mobile/status")
async def ar_mobile_status(code: str = "") -> dict[str, Any]:
    code = _clean_code(code)
    with _SESSIONS_LOCK:
        session = _SESSIONS.get(code)
        if not session:
            return {"ok": False, "error": "Pairing session not found.", "paired": False, "connected": False}
        return _session_public(session)


@router.post("/mobile/disconnect")
async def ar_mobile_disconnect(code: str = "") -> dict[str, Any]:
    code = _clean_code(code)
    with _SESSIONS_LOCK:
        session = _SESSIONS.pop(code, None)
        ws = _MOBILE_WS.pop(code, None)
    if session is not None:
        _broadcast_from_thread({
            "type": "ar.mobile.status", "code": code, "paired": False, "connected": False,
            "device": "", "sensors": {},
        })
    if ws is not None:
        # Close the live phone relay socket so it stops streaming frames/sensors.
        try:
            await ws.close(code=4401)
        except Exception:
            pass
    return {"ok": True}


def _broadcast_from_thread(payload: dict[str, Any]) -> None:
    loop = _MAIN_LOOP
    if not loop or loop.is_closed():
        return
    try:
        asyncio.run_coroutine_threadsafe(events.broadcast(payload), loop)
    except Exception:
        pass


mobile_app = FastAPI(title="PIXI AR Mobile Link")


@mobile_app.get("/m")
async def mobile_page() -> HTMLResponse:
    return HTMLResponse(MOBILE_HTML)


@mobile_app.get("/m/health")
async def mobile_health() -> dict[str, Any]:
    return {"ok": True, "app": "PIXI AR Mobile Link"}


@mobile_app.websocket("/ar/mobile/ws")
async def mobile_ws(ws: WebSocket, code: str = "") -> None:
    code = _clean_code(code)
    with _SESSIONS_LOCK:
        session = _SESSIONS.get(code)
    if not session or _now() > float(session.get("expires_at") or 0) + 30:
        await ws.close(code=4404)
        return
    await ws.accept()
    with _SESSIONS_LOCK:
        session["paired"] = True
        session["connected"] = True
        session["last_seen"] = _now()
        _MOBILE_WS[code] = ws
    _broadcast_from_thread({
        "type": "ar.mobile.status", "code": code, "paired": True, "connected": True,
        "device": session.get("device") or "", "sensors": session.get("sensors") or {},
    })
    try:
        while True:
            raw = await ws.receive_text()
            try:
                data = json.loads(raw)
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            kind = str(data.get("type") or "sensors")
            now = _now()
            if kind == "hello":
                with _SESSIONS_LOCK:
                    session["device"] = str(data.get("device") or "")[:120]
                    session["last_seen"] = now
                _broadcast_from_thread({
                    "type": "ar.mobile.status", "code": code, "paired": True, "connected": True,
                    "device": session.get("device") or "", "sensors": session.get("sensors") or {},
                })
                continue
            if kind == "frame":
                frame = str(data.get("data") or "")
                if frame.startswith("data:image/"):
                    _broadcast_from_thread({
                        "type": "ar.mobile.frame", "code": code, "data": frame, "ts": now,
                    })
                continue
            lat, lng = _parse_float(data.get("lat")), _parse_float(data.get("lng"))
            heading = _parse_float(data.get("heading"))
            acc = _parse_float(data.get("accuracy"))
            sensors = dict(session.get("sensors") or {})
            if lat is not None and lng is not None:
                sensors.update(lat=lat, lng=lng, accuracy=acc or 0, location_at=now)
            if heading is not None:
                sensors.update(heading=heading % 360.0, heading_at=now)
            with _SESSIONS_LOCK:
                session["sensors"] = sensors
                session["last_seen"] = now
            _broadcast_from_thread({
                "type": "ar.mobile.sensor", "code": code,
                "lat": lat, "lng": lng, "accuracy": acc, "heading": heading, "ts": now,
            })
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.debug("mobile relay socket ended: %s", exc)
    finally:
        with _SESSIONS_LOCK:
            session["connected"] = False
            session["last_seen"] = _now()
            if _MOBILE_WS.get(code) is ws:
                _MOBILE_WS.pop(code, None)
            still_active = _SESSIONS.get(code) is session
        if still_active:
            _broadcast_from_thread({
                "type": "ar.mobile.status", "code": code, "paired": True, "connected": False,
                "device": session.get("device") or "", "sensors": session.get("sensors") or {},
            })


def start_mobile_relay() -> None:
    """Start the LAN phone relay in a daemon thread (idempotent)."""
    global _MAIN_LOOP, _RELAY_SERVER
    try:
        _MAIN_LOOP = asyncio.get_running_loop()
    except RuntimeError:
        pass
    if os.environ.get("PIXI_AR_RELAY", "1").strip() in ("0", "false", "off"):
        return
    if _RELAY_SERVER is not None:
        return
    try:
        import uvicorn

        cfg = uvicorn.Config(
            mobile_app,
            host=_MOBILE_HOST,
            port=_MOBILE_PORT,
            log_level="warning",
            access_log=False,
            lifespan="off",
        )
        server = uvicorn.Server(cfg)
        _RELAY_SERVER = server
        thread = threading.Thread(target=server.run, name="pixi-ar-mobile-relay", daemon=True)
        thread.start()
        log.info("AR mobile relay starting on http://%s:%s/m", _MOBILE_HOST, _MOBILE_PORT)
    except Exception as exc:
        log.warning("Could not start AR mobile relay: %s", exc)


# Self-contained phone page. Works over plain HTTP on the LAN by falling back
# to coarse IP location when browser GPS/camera APIs require a secure context.
MOBILE_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"/>
<meta name="theme-color" content="#050b12"/>
<title>PIXI AR Mobile Link</title>
<style>
:root{--bg:#050b12;--panel:rgba(10,24,36,.86);--line:rgba(56,189,248,.26);--cyan:#22d3ee;--cyan2:#34d399;--text:#e6fbff;--muted:#8fb2c4;--warn:#fbbf24;--bad:#fb7185}
*{box-sizing:border-box}html,body{margin:0;min-height:100%;background:radial-gradient(800px 500px at 50% -10%,rgba(34,211,238,.18),transparent 60%),var(--bg);color:var(--text);font-family:"Segoe UI",system-ui,-apple-system,sans-serif}
body{padding:18px 16px 34px;max-width:560px;margin:0 auto}
.brand{display:flex;align-items:center;gap:12px;margin-bottom:14px}
.badge{width:46px;height:46px;border-radius:14px;display:grid;place-items:center;background:linear-gradient(135deg,var(--cyan),var(--cyan2));color:#04141c;font-weight:900;font-size:20px;box-shadow:0 0 26px rgba(34,211,238,.35)}
.brand b{display:block;letter-spacing:.2em;font-size:15px}.brand span{font-size:11px;color:var(--muted);letter-spacing:.08em}
.card{border:1px solid var(--line);background:var(--panel);border-radius:18px;padding:16px;margin-bottom:12px;box-shadow:0 18px 50px rgba(0,0,0,.35);backdrop-filter:blur(12px)}
.code{font-family:ui-monospace,Consolas,monospace;font-size:30px;letter-spacing:.28em;text-align:center;padding:10px 0 4px;color:#a5f3fc;text-shadow:0 0 18px rgba(34,211,238,.55)}
.sub{text-align:center;color:var(--muted);font-size:12px;margin-bottom:8px}
.status{display:flex;align-items:center;gap:8px;font-size:12.5px;border:1px solid var(--line);border-radius:999px;padding:7px 12px;margin-top:8px;background:rgba(6,16,24,.6)}
.dot{width:8px;height:8px;border-radius:50%;background:var(--warn);box-shadow:0 0 10px currentColor;flex:none}.dot.ok{background:var(--cyan2)}.dot.bad{background:var(--bad)}.dot.wait{background:var(--warn)}
button{font:inherit;color:inherit;cursor:pointer}
.primary{width:100%;border:0;border-radius:14px;padding:14px 16px;font-weight:800;letter-spacing:.06em;color:#04141c;background:linear-gradient(135deg,var(--cyan),var(--cyan2));box-shadow:0 0 26px rgba(34,211,238,.32);margin-top:10px}
.primary:disabled{opacity:.5;cursor:default}
.ghost{border:1px solid var(--line);background:rgba(8,21,32,.7);border-radius:11px;padding:9px 12px;font-size:12.5px;color:#b9e9f7}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}.row>*{flex:1 1 auto}.row .shrink{flex:0 0 auto}
h3{margin:0 0 10px;font-size:11px;letter-spacing:.18em;text-transform:uppercase;color:#9adff0}
video{width:100%;border-radius:14px;border:1px solid var(--line);background:#02060a;aspect-ratio:4/3;object-fit:cover;display:block}
.small{font-size:11.5px;color:var(--muted);line-height:1.55}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.metric{border:1px solid var(--line);border-radius:12px;padding:9px 10px;background:rgba(6,16,24,.55)}
.metric span{display:block;font-size:9.5px;letter-spacing:.14em;color:var(--muted);text-transform:uppercase}.metric b{font-size:14px;font-family:ui-monospace,Consolas,monospace;color:#c9f7ff}
input[type=range]{width:100%;accent-color:#22d3ee}
input[type=text]{border:1px solid var(--line);background:rgba(5,13,20,.8);color:var(--text);border-radius:10px;padding:10px 12px;font:inherit;min-width:0}
.note{border:1px dashed rgba(251,191,36,.4);color:#fde68a;border-radius:12px;padding:9px 11px;font-size:11.5px;line-height:1.5;margin-top:8px;display:none}
.note.on{display:block}
a{color:#67e8f9}
</style>
</head>
<body>
<div class="brand"><div class="badge">P</div><div><b>PIXI AR LINK</b><span>Phone sensors &bull; location &bull; camera</span></div></div>

<div class="card">
  <div class="code" id="code">------</div>
  <div class="sub" id="pairLine">Pairing code &mdash; waiting for desktop</div>
  <div class="status"><span class="dot wait" id="wsDot"></span><span id="wsText">Connecting to PIXI...</span></div>
  <button class="primary" id="startBtn" type="button">Start AR Link</button>
  <div class="small" style="margin-top:8px">Keep this page open while navigating. Your phone streams its location, compass and camera to PIXI on your PC. Nothing leaves your local network.</div>
</div>

<div class="card">
  <h3>Live link</h3>
  <div class="status"><span class="dot" id="gpsDot"></span><span id="gpsText">Location: not started</span></div>
  <div class="status"><span class="dot" id="magDot"></span><span id="magText">Compass: not started</span></div>
  <div class="status"><span class="dot" id="camDot"></span><span id="camText">Camera: not started</span></div>
  <div class="note" id="secureNote">This page is on local HTTP. Some phones block GPS / camera / motion sensors outside HTTPS. Tap <b>Use approximate location</b> or enter coordinates to keep location working; the compass dial below always works.</div>
</div>

<div class="card">
  <h3>Camera stream</h3>
  <video id="cam" playsinline muted autoplay></video>
  <div class="small" id="camHelp" style="margin-top:8px">Point the rear camera at what you see. PIXI shows this as the AR background.</div>
</div>

<div class="card">
  <h3>Location</h3>
  <div class="grid2">
    <div class="metric"><span>Latitude</span><b id="latVal">--</b></div>
    <div class="metric"><span>Longitude</span><b id="lngVal">--</b></div>
  </div>
  <div class="row" style="margin-top:10px">
    <button class="ghost" id="ipLocBtn" type="button">Use approximate location</button>
    <button class="ghost" id="gpsBtn" type="button">Retry GPS</button>
  </div>
  <div class="row" style="margin-top:8px">
    <input type="text" id="manualLoc" placeholder="Manual: lat, lng" inputmode="decimal"/>
    <button class="ghost shrink" id="manualBtn" type="button">Set</button>
  </div>
</div>

<div class="card">
  <h3>Compass / aim</h3>
  <div class="row"><div class="metric"><span>Heading</span><b id="headVal">0&deg;</b></div><div class="small">If sensors are blocked, drag the dial to aim north (0&deg; = up).</div></div>
  <input type="range" id="headingRange" min="0" max="359" value="0" step="1"/>
</div>

<script>
(function(){
  var params = new URLSearchParams(location.search);
  var code = (params.get('code') || '').toUpperCase().replace(/[^A-Z0-9]/g, '');
  document.getElementById('code').textContent = code || '------';
  var $ = function(id){ return document.getElementById(id); };
  var ws = null, started = false, stream = null, frameTimer = 0, sendTimer = 0, camCanvas = document.createElement('canvas'), camCtx = camCanvas.getContext('2d');
  var state = { lat:null, lng:null, accuracy:null, heading:0, headingAt:0, watching:-1 };
  var lastFrameAt = 0, lastSendAt = 0;

  function setDot(id, cls, text, textId){ var d=$(id); d.className='dot'+(cls?' '+cls:''); if(text!=null && textId) $(textId).textContent=text; }
  function fmt(v, digits){ return (typeof v === 'number' && isFinite(v)) ? v.toFixed(digits) : '--'; }

  function wsSend(obj){
    if(!ws || ws.readyState !== 1) return false;
    try { ws.send(JSON.stringify(obj)); return true; } catch(e){ return false; }
  }

  function connect(){
    if(!code){ $('wsText').textContent='Missing pairing code. Scan the QR code again.'; return; }
    try { ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ar/mobile/ws?code=' + encodeURIComponent(code)); }
    catch(e){ setDot('wsDot','bad','Connection failed','wsText'); return; }
    ws.onopen = function(){
      setDot('wsDot','ok','Linked to PIXI desktop','wsText');
      $('pairLine').textContent = 'Paired &mdash; streaming to PIXI';
      wsSend({ type:'hello', device: (navigator.userAgent || '').slice(0, 110) });
      if(started) flush(true);
    };
    ws.onclose = function(){
      setDot('wsDot','bad','Link closed &mdash; reconnect in 3s','wsText');
      setTimeout(connect, 3000);
    };
    ws.onerror = function(){ setDot('wsDot','bad','Link error &mdash; check Wi-Fi','wsText'); };
  }

  function flush(force){
    if(!ws || ws.readyState !== 1) return;
    var now = Date.now();
    if(!force && now - lastSendAt < 220) return;
    lastSendAt = now;
    var payload = { type:'sensors', heading: state.heading, ts: now };
    if(typeof state.lat === 'number' && typeof state.lng === 'number'){ payload.lat = state.lat; payload.lng = state.lng; payload.accuracy = state.accuracy || 0; }
    wsSend(payload);
    $('latVal').textContent = fmt(state.lat, 5); $('lngVal').textContent = fmt(state.lng, 5);
  }

  function setLocation(lat, lng, acc, label){
    lat = Number(lat); lng = Number(lng);
    if(!isFinite(lat) || !isFinite(lng) || Math.abs(lat) > 90 || Math.abs(lng) > 180) return false;
    state.lat = lat; state.lng = lng; state.accuracy = Number(acc) || 0;
    setDot('gpsDot','ok', label + ' (' + fmt(lat,4) + ', ' + fmt(lng,4) + ')', 'gpsText');
    flush(true);
    return true;
  }

  function startGps(){
    if(!navigator.geolocation){ setDot('gpsDot','bad','Geolocation not supported on this browser','gpsText'); return; }
    if(state.watching >= 0){ try { navigator.geolocation.clearWatch(state.watching); } catch(e){} }
    setDot('gpsDot','wait','Requesting phone GPS...','gpsText');
    try {
      state.watching = navigator.geolocation.watchPosition(function(pos){
        var c = pos.coords || {};
        setLocation(c.latitude, c.longitude, c.accuracy, 'Phone GPS');
      }, function(err){
        setDot('gpsDot','bad','GPS unavailable: ' + (err && err.message ? err.message : 'blocked') + ' - trying approximate location','gpsText');
        $('secureNote').classList.add('on');
        approximateLocation();
      }, { enableHighAccuracy:true, maximumAge:1500, timeout:12000 });
    } catch(e){ setDot('gpsDot','bad','GPS failed: ' + e.message,'gpsText'); approximateLocation(); }
  }

  function approximateLocation(){
    if(typeof state.lat === 'number' && state.lat !== null){ return; }
    var urls = ['https://ipwho.is/', 'https://ipapi.co/json/'];
    var i = 0;
    function next(){
      if(i >= urls.length) return;
      var u = urls[i++];
      fetch(u).then(function(r){ return r.json(); }).then(function(j){
        var lat = j.latitude != null ? j.latitude : j.lat;
        var lng = j.longitude != null ? j.longitude : j.lon;
        if(setLocation(lat, lng, 5000, 'Approx. IP location')) $('secureNote').classList.add('on');
        else next();
      }).catch(next);
    }
    next();
  }

  function startCamera(){
    if(!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia){ setDot('camDot','bad','Camera API unavailable','camText'); return; }
    setDot('camDot','wait','Requesting camera...','camText');
    navigator.mediaDevices.getUserMedia({ video:{ facingMode:{ ideal:'environment' }, width:{ ideal:1280 }, height:{ ideal:720 } }, audio:false }).then(function(s){
      stream = s; $('cam').srcObject = s;
      setDot('camDot','ok','Rear camera streaming','camText');
      $('camHelp').textContent = 'Camera is live. PIXI is receiving frames.';
      clearInterval(frameTimer);
      frameTimer = setInterval(sendFrame, 520);
    }).catch(function(err){
      setDot('camDot','bad','Camera blocked: ' + (err && err.name ? err.name : 'unavailable'),'camText');
      $('camHelp').textContent = 'Camera is optional. Location + compass still stream to PIXI.';
      $('secureNote').classList.add('on');
    });
  }

  function sendFrame(){
    if(!ws || ws.readyState !== 1 || !stream) return;
    var v = $('cam');
    if(!v.videoWidth || !v.videoHeight) return;
    var now = Date.now(); if(now - lastFrameAt < 450) return; lastFrameAt = now;
    try {
      camCanvas.width = 480; camCanvas.height = Math.round(480 * v.videoHeight / v.videoWidth);
      camCtx.drawImage(v, 0, 0, camCanvas.width, camCanvas.height);
      wsSend({ type:'frame', data: camCanvas.toDataURL('image/jpeg', 0.56), ts: now });
    } catch(e){ /* keep sensors alive */ }
  }

  function onOrientation(e){
    var h = null;
    if(typeof e.webkitCompassHeading === 'number' && !isNaN(e.webkitCompassHeading)) h = e.webkitCompassHeading;
    else if(typeof e.alpha === 'number') h = 360 - e.alpha;
    if(h == null) return;
    state.heading = ((h % 360) + 360) % 360; state.headingAt = Date.now();
    $('headVal').textContent = Math.round(state.heading) + '\u00b0';
    $('headingRange').value = Math.round(state.heading);
    setDot('magDot','ok','Compass: ' + Math.round(state.heading) + '\u00b0 (' + (e.webkitCompassHeading != null ? 'iOS' : 'orientation') + ')','magText');
  }

  function startCompass(){
    var D = window.DeviceOrientationEvent;
    if(!D){ setDot('magDot','bad','Compass not supported - use the dial','magText'); return; }
    function bind(){
      window.addEventListener('deviceorientationabsolute', onOrientation, true);
      window.addEventListener('deviceorientation', onOrientation, true);
      setDot('magDot','wait','Waiting for compass readings...','magText');
      setTimeout(function(){
        if(Date.now() - state.headingAt > 2500) setDot('magDot','bad','No compass data (blocked on HTTP) - use the dial','magText');
      }, 2800);
    }
    if(typeof D.requestPermission === 'function'){
      D.requestPermission().then(function(res){
        if(res === 'granted') bind(); else { setDot('magDot','bad','Compass permission denied - use the dial','magText'); }
      }).catch(function(){ setDot('magDot','bad','Compass permission failed - use the dial','magText'); });
    } else bind();
  }

  $('headingRange').addEventListener('input', function(){
    state.heading = Number(this.value) % 360; state.headingAt = Date.now();
    $('headVal').textContent = Math.round(state.heading) + '\u00b0';
    setDot('magDot','ok','Manual aim: ' + Math.round(state.heading) + '\u00b0','magText');
    flush(true);
  });
  $('gpsBtn').onclick = startGps;
  $('ipLocBtn').onclick = function(){ if(typeof state.lat === 'number'){ setDot('gpsDot','ok','Using cached location','gpsText'); flush(true); } else { state.lat = null; approximateLocation(); } };
  $('manualBtn').onclick = function(){
    var bits = ($('manualLoc').value || '').split(/[ ,]+/).filter(Boolean);
    if(bits.length < 2 || !setLocation(bits[0], bits[1], 100, 'Manual location')){ $('manualLoc').focus(); $('manualLoc').style.borderColor = '#fb7185'; }
  };

  $('startBtn').onclick = function(){
    if(started) return; started = true;
    this.disabled = true; this.textContent = 'AR Link active - keep page open';
    if(location.protocol === 'http:' && !/localhost|127\.0\.0\.1/.test(location.hostname)) $('secureNote').classList.add('on');
    startGps(); startCamera(); startCompass();
    sendTimer = setInterval(function(){ flush(false); }, 250);
  };

  connect();
  window.addEventListener('beforeunload', function(){
    clearInterval(frameTimer); clearInterval(sendTimer);
    if(stream) stream.getTracks().forEach(function(t){ t.stop(); });
    if(state.watching >= 0 && navigator.geolocation){ try { navigator.geolocation.clearWatch(state.watching); } catch(e){} }
    if(ws) try { ws.close(); } catch(e){}
  });
})();
</script>
</body>
</html>
"""
