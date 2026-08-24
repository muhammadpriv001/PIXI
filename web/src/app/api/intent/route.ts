import { NextRequest, NextResponse } from "next/server";
import type { Intent } from "@/lib/types";

// ----- system prompt: capabilities + location awareness -----
const SYSTEM_PROMPT = `You are the command interpreter for an AR navigation HUD installed in a vehicle/glasses.
The user's current location is: lat LATITUDE, lng LONGITUDE.

Your capabilities:
- Navigate: give routing directions to a destination. Phrases: "take me to X", "navigate to X", "drive to X", "go to X", "route to X", "how do I get to X", "directions to X", "take me towards X".
- ETA: estimate time of arrival to a destination. Phrases: "how long to X", "ETA to X", "time to reach X", "when will I arrive at X", "how far is X", "minutes to X".
- Search: find/look up a place without explicitly asking for navigation ("find X", "where is X", "show me coffee shops").
- Cancel: stop navigation ("stop", "cancel navigation", "end route"). No query.
- Recenter: center the map on the user's location. No query.
- Unknown: anything else.

Always account for the user's current location when interpreting commands.
Convert the user's spoken command into strict JSON (no markdown, no prose) matching:
{
  "action": "navigate" | "search" | "cancel" | "recenter" | "eta" | "unknown",
  "query": string?,
  "confidence": number?
}
Rules:
- "query" must be a clean place search string: strip filler words like "please", "take me to". Keep names as heard.
- confidence: 0..1 estimate of transcription+intent reliability.
- Always consider the user's lat/lng when determining intent and forming responses.
- Be liberal in matching: users speak naturally, not in rigid commands.
`;

function fallbackParse(transcript: string): Intent {
  const t = transcript.trim().toLowerCase();
  
  // Navigation / routing
  const navMatch = t.match(
    /^(?:ok |hey )?(?:(?:start|begin)\s+)?(?:navigate|navigation|directions?|route|take me|drive me|go|head|get me)\s+(?:to|towards)?\s*(?:the )?(.+)$/
  );
  if (navMatch) return { action: "navigate", query: navMatch[1].trim(), confidence: 0.8 };

  // ETA / time estimates
  const etaMatch = t.match(
    /^(?:ok |hey )?(?:how (?:long|much|far)|(?:eta|estimate|time) (?:to|until)|minutes?)\s+(?:to|until)?\s*(?:the )?(.+)$/
  );
  if (etaMatch) return { action: "eta", query: etaMatch[1].trim(), confidence: 0.85 };

  // Search
  const searchMatch = t.match(
    /^(?:ok |hey )?(?:find|search(?:\s+for)?|look up|where is|where's|show me)\s+(?:the\s+|a\s+|nearest\s+|closest\s+)?(.+)$/
  );
  if (searchMatch) return { action: "search", query: searchMatch[1].trim(), confidence: 0.8 };

  // Cancel
  if (/^(?:stop|cancel|end)(?:\s+(?:navigation|route|this))?$/.test(t))
    return { action: "cancel", confidence: 0.95 };

  // Recenter
  if (/re[- ]?center|center map/.test(t))
    return { action: "recenter", confidence: 0.95 };

  return {
    action: "unknown",
    reply: "Sorry, I did not catch a valid command.",
    confidence: 0,
  };
}

// Always use fallback as primary - no external LLM dependency
export async function POST(request: NextRequest) {
  let transcript: string;
  let lat: number | null = null;
  let lng: number | null = null;
  
  try {
    const body = (await request.json()) as { transcript?: string; lat?: number; lng?: number };
    transcript = body.transcript ?? "";
    lat = body.lat ?? null;
    lng = body.lng ?? null;
  } catch {
    return NextResponse.json({ error: "invalid body" }, { status: 400 });
  }
  
  if (!transcript || !transcript.trim()) {
    return NextResponse.json({ error: "empty transcript" }, { status: 400 });
  }

  console.log('[API INTENT] Received request:', { 
    transcript: transcript.trim(), 
    lat, 
    lng 
  });

  // Build the system prompt with actual location filled in
  const locationTxt = lat !== null && lng !== null
    ? `The user's current location is: lat ${lat}, lng ${lng}.`
    : "The user's current location is unknown.";

  // Always try fallback first - it's fast, reliable, and handles common patterns
  const fallbackIntent = fallbackParse(transcript);
  console.log('[API INTENT] Fallback parse result:', fallbackIntent);
  
  if (fallbackIntent.action !== "unknown") {
    return NextResponse.json({
      ...fallbackIntent,
      locationContext: locationTxt,
    });
  }

  // If fallback didn't match, try to give a helpful response
  const unknownReply = `I didn't understand "${transcript}". Try saying "navigate to [place]", "ETA to [place]", or "search for [place]".`;
  return NextResponse.json({
    action: "unknown",
    reply: unknownReply,
    confidence: 0,
    locationContext: locationTxt,
  });
}