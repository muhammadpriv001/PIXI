import { NextRequest, NextResponse } from "next/server";
import { decodePolyline } from "@/lib/geo";

const OSRM_URL = "https://router.project-osrm.org/route/v1/bike";

function instructionFromManeuver(
  type: string,
  modifier: string | undefined,
  roadName: string
): string {
  const on = roadName ? ` onto ${roadName}` : "";
  const dir = modifier ?? "";

  switch (type) {
    case "depart":
      return roadName ? `Head out on ${roadName}` : "Start driving";
    case "arrive":
      return "Arrive at your destination";
    case "turn":
    case "end of road":
      if (modifier === "uturn") return "Make a U-turn";
      if (modifier === "straight") return `Continue straight${on}`;
      return `Turn ${dir}${on}`;
    case "new name":
      return `Continue${on}`;
    case "merge":
      return `Merge ${dir}${on}`;
    case "on ramp":
      return `Take the ramp${dir ? ` on the ${dir}` : ""}${on}`;
    case "off ramp":
      return `Take the exit${dir ? ` on the ${dir}` : ""}${on}`;
    case "fork":
      return `Keep ${dir} at the fork${on}`;
    case "roundabout":
    case "rotary":
      return `Enter the roundabout${on}`;
    case "exit roundabout":
    case "exit rotary":
      return `Exit the roundabout${on}`;
    case "continue":
      return dir && dir !== "straight" ? `Continue ${dir}${on}` : `Continue${on}`;
    default:
      return roadName ? `Continue on ${roadName}` : type.replace(/_/g, " ");
  }
}

export async function GET(request: NextRequest) {
  const origin = request.nextUrl.searchParams.get("origin");
  const destination = request.nextUrl.searchParams.get("destination");
  const destName =
    request.nextUrl.searchParams.get("dest_name") ?? "Destination";

  if (!origin || !destination) {
    return NextResponse.json(
      { error: "origin and destination are required" },
      { status: 400 }
    );
  }

  const parseCoords = (v: string) => {
    const [lat, lng] = v.split(",").map((s) => parseFloat(s.trim()));
    if (Number.isNaN(lat) || Number.isNaN(lng)) return null;
    return { lat, lng };
  };

  const from = parseCoords(origin);
  const to = parseCoords(destination);
  if (!from || !to) {
    return NextResponse.json({ error: "invalid coordinates" }, { status: 400 });
  }

  console.log('[API DIRECTIONS] Request:', { origin, destination, destName, from, to });

  const url = `${OSRM_URL}/${from.lng},${from.lat};${to.lng},${to.lat}?overview=full&geometries=polyline&steps=true`;
  
  console.log('[API DIRECTIONS] Calling OSRM:', url);
  try {
    const res = await fetch(url, { cache: "no-store" });
    const data = (await res.json()) as {
      code?: string;
      message?: string;
      routes?: Array<{
        distance: number;
        duration: number;
        geometry: string;
        legs: Array<{
          steps: Array<{
            maneuver: { type: string; modifier?: string; location: [number, number] };
            name: string;
            distance: number;
          }>;
        }>;
      }>;
    };

    if (data.code !== "Ok" || !data.routes?.length) {
      console.error("osrm error", data.code, data.message);
      return NextResponse.json(
        { error: `Routing failed: ${data.code ?? "unknown"}` },
        { status: 502 }
      );
    }

    const route0 = data.routes[0];
    const points = decodePolyline(route0.geometry);
    const rawSteps = route0.legs.flatMap((leg) => leg.steps);

    const steps = rawSteps
      .filter((s) => s.maneuver?.location)
      .map((s) => ({
        location: { lat: s.maneuver.location[1], lng: s.maneuver.location[0] },
        instruction: instructionFromManeuver(
          s.maneuver.type,
          s.maneuver.modifier,
          s.name
        ),
        distanceMeters: s.distance,
        maneuver:
          [s.maneuver.type, s.maneuver.modifier].filter(Boolean).join("-") ??
          "",
      }));

    return NextResponse.json(
      {
        destinationName: destName,
        destination: to,
        points,
        steps,
        distanceMeters: route0.distance,
        durationSeconds: route0.duration,
      },
      { headers: { "Cache-Control": "no-store" } }
    );
  } catch (err) {
    console.error("routing failed", err);
    return NextResponse.json({ error: "Routing failed" }, { status: 502 });
  }
}
