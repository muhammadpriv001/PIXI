import { NextRequest, NextResponse } from "next/server";
import type { Intent } from "@/lib/types";

const SYSTEM_PROMPT = `You are the command interpreter for an AR navigation HUD.
Convert the user's spoken command into strict JSON (no markdown, no prose) matching:
{
  "action": "navigate" | "search" | "cancel" | "recenter" | "unknown",
  "query": string?,
  "confidence": number?
}
Rules:
- "navigate": user wants directions/routing to a destination ("take me to X", "navigate to X", "how do I get to X", "go to X").
- "search": user wants to find/look up a place without explicitly asking for navigation ("find X", "where is X", "show me coffee shops").
- "cancel": stop navigation ("stop", "cancel navigation", "end route"). No query.
- "recenter": re-center the map. No query.
- "unknown": anything else.
- "query" must be a clean place search string: strip filler words like "please", "take me to". Keep names as heard.
- confidence: 0..1 estimate of transcription+intent reliability.`;

function fallbackParse(transcript: string): Intent {
  const t = transcript.trim().toLowerCase();
  const navMatch = t.match(
    /^(?:ok |hey )?(?:(?:start|begin)\s+)?(?:navigate|navigation|directions?|route|take me|drive me|go|head|get me)\s+(?:to|towards)?\s*(?:the )?(.+)$/
  );
  if (navMatch) return { action: "navigate", query: navMatch[1], confidence: 0.7 };
  const searchMatch = t.match(
    /^(?:ok |hey )?(?:find|search(?:\s+for)?|look up|where is|where's|show me)\s+(?:the\s+|a\s+|nearest\s+|closest\s+)?(.+)$/
  );
  if (searchMatch)
    return { action: "search", query: searchMatch[1], confidence: 0.7 };
  if (/^(?:stop|cancel|end)(?:\s+(?:navigation|route|this))?$/.test(t))
    return { action: "cancel", confidence: 0.9 };
  if (/re[- ]?center|center map/.test(t))
    return { action: "recenter", confidence: 0.9 };
  return {
    action: "unknown",
    reply: "Sorry, I did not catch a valid command.",
    confidence: 0,
  };
}

async function parseWithAnthropic(
  transcript: string,
  key: string
): Promise<Intent | null> {
  const res = await fetch("https://api.anthropic.com/v1/messages", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "x-api-key": key,
      "anthropic-version": "2023-06-01",
    },
    body: JSON.stringify({
      model: "claude-haiku-4-5",
      max_tokens: 200,
      system: SYSTEM_PROMPT,
      messages: [{ role: "user", content: transcript }],
    }),
    signal: AbortSignal.timeout(8000),
  });
  if (!res.ok) return null;
  const data = await res.json();
  try {
    const text = data.content[0].text;
    return JSON.parse(text) as Intent;
  } catch {
    return null;
  }
}

async function parseWithOpenAICompatible(
  transcript: string,
  key: string,
  baseUrl: string,
  model: string
): Promise<Intent | null> {
  const res = await fetch(`${baseUrl}/chat/completions`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${key}`,
    },
    body: JSON.stringify({
      model,
      max_tokens: 200,
      response_format: { type: "json_object" },
      messages: [
        { role: "system", content: SYSTEM_PROMPT },
        { role: "user", content: transcript },
      ],
    }),
    signal: AbortSignal.timeout(8000),
  });
  if (!res.ok) return null;
  const data = await res.json();
  try {
    return JSON.parse(data.choices[0].message.content) as Intent;
  } catch {
    return null;
  }
}

export async function POST(request: NextRequest) {
  let transcript: string;
  try {
    ({ transcript } = (await request.json()) as { transcript: string });
  } catch {
    return NextResponse.json({ error: "invalid body" }, { status: 400 });
  }
  if (!transcript || !transcript.trim()) {
    return NextResponse.json({ error: "empty transcript" }, { status: 400 });
  }

  // Handle unambiguous navigation language locally so an LLM outage or an
  // overly conservative model response cannot block hands-free routing.
  const fallbackIntent = fallbackParse(transcript);
  if (fallbackIntent.action !== "unknown") {
    return NextResponse.json(fallbackIntent);
  }

  const groqKey = process.env.GROQ_API_KEY;
  const xaiKey = process.env.XAI_API_KEY;
  const anthropicKey = process.env.ANTHROPIC_API_KEY;
  const openaiKey = process.env.OPENAI_API_KEY;

  try {
    if (groqKey) {
      const intent = await parseWithOpenAICompatible(
        transcript,
        groqKey,
        "https://api.groq.com/openai/v1",
        process.env.GROQ_MODEL ?? "llama-3.3-70b-versatile"
      );
      if (intent?.action) return NextResponse.json(intent);
    }
    if (xaiKey) {
      const intent = await parseWithOpenAICompatible(
        transcript,
        xaiKey,
        "https://api.x.ai/v1",
        process.env.XAI_MODEL ?? "grok-4.3"
      );
      if (intent?.action) return NextResponse.json(intent);
    }
    if (anthropicKey) {
      const intent = await parseWithAnthropic(transcript, anthropicKey);
      if (intent?.action) return NextResponse.json(intent);
    }
    if (openaiKey) {
      const intent = await parseWithOpenAICompatible(
        transcript,
        openaiKey,
        "https://api.openai.com/v1",
        "gpt-4o-mini"
      );
      if (intent?.action) return NextResponse.json(intent);
    }
  } catch (err) {
    console.error("LLM intent parse failed, using fallback", err);
  }

  return NextResponse.json(fallbackParse(transcript));
}
