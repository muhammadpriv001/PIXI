import { NextRequest, NextResponse } from "next/server";
import { resolveIpCoords } from "@/lib/ipLocation";

export async function GET(request: NextRequest) {
  const coords = await resolveIpCoords(
    request.headers.get("x-forwarded-for")
  );
  if (!coords) {
    return NextResponse.json({ error: "no ip location" }, { status: 404 });
  }
  return NextResponse.json(coords, {
    headers: { "Cache-Control": "no-store" },
  });
}
