import { NextRequest, NextResponse } from "next/server";

interface SensorData {
  heading: number;
  lat?: number;
  lng?: number;
  accuracy?: number;
  updatedAt: number;
}

let latestSensorData: SensorData = {
  heading: 0,
  updatedAt: 0,
};

export async function POST(req: NextRequest) {
  try {
    const body = (await req.json()) as Partial<SensorData>;
    if (typeof body.heading === "number") {
      latestSensorData = {
        heading: body.heading,
        lat: body.lat,
        lng: body.lng,
        accuracy: body.accuracy,
        updatedAt: Date.now(),
      };
    }
    return NextResponse.json({ success: true });
  } catch {
    return NextResponse.json({ error: "Invalid sensor payload" }, { status: 400 });
  }
}

export async function GET() {
  return NextResponse.json(latestSensorData, {
    headers: { "Cache-Control": "no-store, max-age=0" },
  });
}
