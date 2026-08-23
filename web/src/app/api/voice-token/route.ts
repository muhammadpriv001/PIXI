import { NextResponse } from "next/server";

const GRANT_URL = "https://api.deepgram.com/v1/auth/grant";

export async function POST() {
  const key = process.env.DEEPGRAM_API_KEY;
  if (!key) {
    return NextResponse.json(
      { error: "DEEPGRAM_API_KEY is not configured" },
      { status: 500 }
    );
  }

  try {
    const res = await fetch(GRANT_URL, {
      method: "POST",
      headers: {
        Authorization: `Token ${key}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ ttl_seconds: 60 }),
      cache: "no-store",
    });

    if (!res.ok) {
      const detail = await res.text();
      console.error("deepgram grant error", res.status, detail);
      return NextResponse.json(
        {
          error:
            res.status === 401 || res.status === 403
              ? "Deepgram rejected the configured API key — replace DEEPGRAM_API_KEY in web/.env.local with a valid key from console.deepgram.com."
              : "Could not create speech session token",
        },
        { status: 502 }
      );
    }

    const data = (await res.json()) as { access_token?: string };
    if (!data.access_token) throw new Error("missing access_token");

    return NextResponse.json(
      { token: data.access_token },
      { headers: { "Cache-Control": "no-store" } }
    );
  } catch (err) {
    console.error("deepgram grant failed", err);
    return NextResponse.json(
      { error: "Could not create speech session token" },
      { status: 502 }
    );
  }
}
