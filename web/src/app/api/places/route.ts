import { NextRequest, NextResponse } from "next/server";
import type { PlaceResult } from "@/lib/types";
import { resolveIpCoords } from "@/lib/ipLocation";

const PHOTON_URL = "https://photon.komoot.io/api/";
const NOMINATIM_URL = "https://nominatim.openstreetmap.org/search";
const USER_AGENT = "AR-Map-Voice-HUD/1.0 (personal navigation project)";
const MAPTILER_KEY =
  process.env.MAPTILER_KEY ?? process.env.NEXT_PUBLIC_MAPTILER_KEY;

let lastFallbackCallAt = 0;

interface PhotonFeature {
  geometry?: { coordinates?: [number, number] };
  properties?: {
    osm_id?: number;
    osm_type?: string;
    name?: string;
    housenumber?: string;
    street?: string;
    district?: string;
    city?: string;
    county?: string;
    state?: string;
    country?: string;
    postcode?: string;
  };
}

function composeAddress(p: NonNullable<PhotonFeature["properties"]>): string {
  const street = [p.street, p.housenumber].filter(Boolean).join(" ");
  return [
    street,
    p.district,
    p.city,
    p.county,
    p.state,
    p.postcode,
    p.country,
  ]
    .filter(Boolean)
    .join(", ");
}

// Generic category words ("coffee", "atm") don't match place names, so they
// need OSM tag filtering via Overpass instead of plain text search.
const CATEGORY_PATTERNS: Array<{ re: RegExp; tags: string[] }> = [
  { re: /^(caf[eé]s?|coffee)(\s+(shops?|houses?))?$/i, tags: ["amenity:cafe"] },
  {
    re: /^(restaurants?|food|places to eat|lunch|dinner|breakfast)$/i,
    tags: ["amenity:restaurant", "amenity:fast_food"],
  },
  { re: /^(hotels?|places to stay)$/i, tags: ["tourism:hotel"] },
  { re: /^(fuel|gas|petrol)(\s+stations?)?$/i, tags: ["amenity:fuel"] },
  { re: /^pharmac(y|ies)$/i, tags: ["amenity:pharmacy"] },
  { re: /^hospitals?$/i, tags: ["amenity:hospital"] },
  { re: /^(atms?|cash machines?)$/i, tags: ["amenity:atm"] },
  { re: /^banks?$/i, tags: ["amenity:bank"] },
  { re: /^(supermarkets?|groceries?|grocery)$/i, tags: ["shop:supermarket"] },
  { re: /^(shopping )?malls?$/i, tags: ["shop:mall"] },
  { re: /^parks?$/i, tags: ["leisure:park"] },
];

function detectCategoryTags(rawQ: string): string[] | null {
  const q = rawQ.trim().replace(/\s*(near me|nearby|around here)$/i, "");
  for (const { re, tags } of CATEGORY_PATTERNS) {
    if (re.test(q)) return tags;
  }
  return null;
}

async function photonSearch(
  q: string,
  lat: number | null,
  lng: number | null
): Promise<PlaceResult[]> {
  const params = new URLSearchParams({ q, limit: "8", lang: "en" });
  if (lat !== null && lng !== null) {
    params.set("lat", String(lat));
    params.set("lon", String(lng));
  }
  const res = await fetch(`${PHOTON_URL}?${params}`, {
    headers: { Accept: "application/json" },
    cache: "no-store",
    signal: AbortSignal.timeout(6000),
  });
  if (!res.ok) return [];
  const data = (await res.json()) as { features?: PhotonFeature[] };
  return (data.features ?? [])
    .map((f) => ({ f, p: f.properties ?? {} }))
    .filter(
      ({ f }) =>
        f.geometry?.coordinates?.[1] !== undefined &&
        f.geometry?.coordinates?.[0] !== undefined
    )
    .map(({ f, p }) => {
      const address = composeAddress(p);
      return {
        id: `ph-${p.osm_type ?? "osm"}-${p.osm_id ?? address}`,
        name: p.name || address.split(",")[0] || "Unknown place",
        address,
        location: {
          lat: f.geometry!.coordinates![1],
          lng: f.geometry!.coordinates![0],
        },
      };
    });
}

async function maptilerSearch(
  q: string,
  lat: number | null,
  lng: number | null
): Promise<PlaceResult[]> {
  if (!MAPTILER_KEY) return [];
  const url = new URL(
    `https://api.maptiler.com/geocoding/${encodeURIComponent(q)}.json`
  );
  url.searchParams.set("key", MAPTILER_KEY);
  url.searchParams.set("limit", "8");
  if (lat !== null && lng !== null) {
    url.searchParams.set("prox", `${lng},${lat}`);
  }
  const res = await fetch(url, {
    headers: { Accept: "application/json" },
    cache: "no-store",
    signal: AbortSignal.timeout(6000),
  });
  if (!res.ok) return [];
  const data = (await res.json()) as {
    features?: Array<{
      text?: string;
      place_name?: string;
      center?: [number, number];
      id?: string;
    }>;
  };
  return (data.features ?? [])
    .filter((f) => f.center && f.center.length === 2)
    .map((f) => {
      const fullName = f.place_name ?? f.text ?? "Unknown place";
      const name = f.text || fullName.split(",")[0];
      const address =
        fullName === name ? "" : fullName.slice(name.length + 2);
      return {
        id: `mt-${f.id ?? fullName}`,
        name,
        address,
        location: { lat: f.center![1], lng: f.center![0] },
      };
    });
}

function dedupeMerge(a: PlaceResult[], b: PlaceResult[]): PlaceResult[] {
  const out = [...a];
  for (const cand of b) {
    const dup = out.some(
      (p) =>
        p.name.toLowerCase() === cand.name.toLowerCase() &&
        Math.abs(p.location.lat - cand.location.lat) < 0.005 &&
        Math.abs(p.location.lng - cand.location.lng) < 0.005
    );
    if (!dup) out.push(cand);
  }
  return out.slice(0, 10);
}

function sortByProximity(
  places: PlaceResult[],
  lat: number,
  lng: number
): PlaceResult[] {
  return [...places].sort(
    (a, b) =>
      (a.location.lat - lat) ** 2 +
      (a.location.lng - lng) ** 2 -
      ((b.location.lat - lat) ** 2 + (b.location.lng - lng) ** 2)
  );
}

async function nominatimSearch(q: string): Promise<PlaceResult[]> {
  const wait = 1100 - (Date.now() - lastFallbackCallAt);
  if (wait > 0) await new Promise((r) => setTimeout(r, wait));
  lastFallbackCallAt = Date.now();

  const params = new URLSearchParams({
    q,
    format: "jsonv2",
    limit: "8",
    addressdetails: "0",
  });
  const res = await fetch(`${NOMINATIM_URL}?${params}`, {
    headers: { "User-Agent": USER_AGENT, Accept: "application/json" },
    cache: "no-store",
  });
  if (!res.ok) return [];
  const data = (await res.json()) as Array<{
    place_id: number;
    osm_type?: string;
    lat: string;
    lon: string;
    name?: string;
    display_name: string;
  }>;
  return data.map((p) => {
    const segments = p.display_name.split(", ");
    return {
      id: `nm-${p.osm_type ?? "osm"}-${p.place_id}`,
      name: p.name || segments[0] || "Unknown place",
      address: segments.slice(1).join(", "),
      location: { lat: parseFloat(p.lat), lng: parseFloat(p.lon) },
    };
  });
}

const OVERPASS_ENDPOINTS = [
  "https://overpass-api.de/api/interpreter",
  "https://overpass.kumi.systems/api/interpreter",
];

async function overpassCategorySearch(
  tags: string[],
  lat: number,
  lng: number
): Promise<PlaceResult[]> {
  const tagExprs = Array.from(
    new Set(
      tags.map((t) => {
        const [k] = t.split(":");
        const values = tags
          .filter((x) => x.startsWith(`${k}:`))
          .map((x) => x.split(":")[1]);
        return `[${k}~"^(${values.join("|")})$"]`;
      })
    )
  );
  const tagExpr = tagExprs.join("");

  const query = `[out:json][timeout:6];(node(around:5000,${lat},${lng})${tagExpr};way(around:5000,${lat},${lng})${tagExpr};);out center 16;`;

  for (const endpoint of OVERPASS_ENDPOINTS) {
    try {
      const res = await fetch(endpoint, {
        method: "POST",
        body: "data=" + encodeURIComponent(query),
        headers: {
          "Content-Type": "application/x-www-form-urlencoded",
          Accept: "application/json",
          "User-Agent": USER_AGENT,
        },
        cache: "no-store",
        signal: AbortSignal.timeout(10000),
      });
      if (!res.ok) continue;
      const data = (await res.json()) as {
        elements?: Array<{
          lat?: number;
          lon?: number;
          center?: { lat: number; lon: number };
          tags?: Record<string, string>;
        }>;
      };
      const seen = new Set<string>();
      const places: PlaceResult[] = [];
      for (const el of data.elements ?? []) {
        const pLat = el.lat ?? el.center?.lat;
        const pLng = el.lon ?? el.center?.lon;
        const name = el.tags?.name ?? el.tags?.brand;
        if (
          typeof pLat !== "number" ||
          typeof pLng !== "number" ||
          !name ||
          seen.has(name)
        )
          continue;
        seen.add(name);
        const tags_ = el.tags ?? {};
        places.push({
          id: `op-${Object.keys(tags_)[0] ?? "osm"}-${pLat}-${pLng}`,
          name,
          address: [
            tags_["addr:street"],
            tags_["addr:housenumber"],
            tags_["addr:city"],
          ]
            .filter(Boolean)
            .join(" "),
          location: { lat: pLat, lng: pLng },
        });
        if (places.length >= 8) break;
      }
      places.sort(
        (a, b) =>
          (a.location.lat - lat) ** 2 +
          (a.location.lng - lng) ** 2 -
          ((b.location.lat - lat) ** 2 + (b.location.lng - lng) ** 2)
      );
      return places;
    } catch {
      continue;
    }
  }
  return [];
}

export async function GET(request: NextRequest) {
  const q = request.nextUrl.searchParams.get("q")?.trim();

  if (!q || q.length < 2) return NextResponse.json([]);

  let lat = parseFloat(request.nextUrl.searchParams.get("lat") ?? "");
  let lng = parseFloat(request.nextUrl.searchParams.get("lng") ?? "");

  if (Number.isNaN(lat) || Number.isNaN(lng)) {
    const ipCoords = await resolveIpCoords(
      request.headers.get("x-forwarded-for")
    );
    if (ipCoords) {
      lat = ipCoords.lat;
      lng = ipCoords.lng;
    }
  }
  const hasCoords = !Number.isNaN(lat) && !Number.isNaN(lng);

  // 1. Category words -> Overpass POI lookup sorted by distance.
  const categoryTags = detectCategoryTags(q);
  if (categoryTags && hasCoords) {
    const categoryPlaces = await overpassCategorySearch(categoryTags, lat, lng);
    if (categoryPlaces.length) {
      return NextResponse.json(sortByProximity(categoryPlaces, lat, lng), {
        headers: { "Cache-Control": "no-store" },
      });
    }
  }

  // 2. Named places -> Photon (POI relevance) + MapTiler (addresses/streets)
  //    in parallel, merged and deduped.
  try {
    const [photonPlaces, maptilerPlaces] = await Promise.all([
      photonSearch(q, hasCoords ? lat : null, hasCoords ? lng : null).catch(
        () => [] as PlaceResult[]
      ),
      maptilerSearch(q, hasCoords ? lat : null, hasCoords ? lng : null).catch(
        () => [] as PlaceResult[]
      ),
    ]);
    const merged = dedupeMerge(photonPlaces, maptilerPlaces);
    if (merged.length) {
      return NextResponse.json(sortByProximity(merged, lat, lng), {
        headers: { "Cache-Control": "no-store" },
      });
    }
  } catch {
    /* fall through to Nominatim */
  }

  // 3. Last resort: Nominatim.
  try {
    const places = await nominatimSearch(q);
    return NextResponse.json(
      hasCoords ? sortByProximity(places, lat, lng) : places,
      {
      headers: { "Cache-Control": "no-store" },
      }
    );
  } catch (err) {
    console.error("geocode failed", err);
    return NextResponse.json({ error: "Search failed" }, { status: 502 });
  }
}
