const IPAPI_URL = "http://ip-api.com/json";

export interface IpCoords {
  lat: number;
  lng: number;
}

function normalizeIp(header: string | null): string | null {
  const ip = header?.split(",")[0]?.trim();
  if (
    !ip ||
    ip === "::1" ||
    ip === "127.0.0.1" ||
    ip.startsWith("192.168.") ||
    ip.startsWith("10.") ||
    ip.startsWith("172.")
  ) {
    return null;
  }
  return ip;
}

async function queryIpApi(ip: string | null): Promise<IpCoords | null> {
  try {
    const url = ip
      ? `${IPAPI_URL}/${encodeURIComponent(ip)}?fields=status,lat,lon`
      : `${IPAPI_URL}?fields=status,lat,lon`;
    const res = await fetch(url, {
      cache: "no-store",
      signal: AbortSignal.timeout(4000),
    });
    const data = (await res.json()) as {
      status?: string;
      lat?: number;
      lon?: number;
    };
    if (
      data.status === "success" &&
      typeof data.lat === "number" &&
      typeof data.lon === "number"
    ) {
      return { lat: data.lat, lng: data.lon };
    }
  } catch {
    /* fall through */
  }
  return null;
}

export async function resolveIpCoords(
  forwardedFor: string | null
): Promise<IpCoords | null> {
  // Public visitor IP first (production). On localhost/LAN there is none,
  // so fall back to resolving the server's own public IP — same network
  // as the developer, accurate enough for a city-level starting point.
  const ip = normalizeIp(forwardedFor);
  if (ip) {
    const coords = await queryIpApi(ip);
    if (coords) return coords;
  }
  return queryIpApi(null);
}
