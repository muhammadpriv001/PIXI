import { NextRequest, NextResponse } from "next/server";
import http from "http";

let activeSocket: any = null;
let isConnecting = false;
let lastHeading = 0;
let lastUpdatedAt = 0;

function connectBridge(host: string, port: string) {
  if (activeSocket || isConnecting) return;
  isConnecting = true;

  try {
    const req = http.request(`http://${host}:${port}/sensor/connect?type=android.sensor.orientation`, {
      headers: {
        Connection: "Upgrade",
        Upgrade: "websocket",
        "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        "Sec-WebSocket-Version": "13",
      },
    });

    req.on("upgrade", (_res, socket) => {
      activeSocket = socket;
      isConnecting = false;

      socket.on("data", (chunk: Buffer) => {
        try {
          const text = chunk.toString("utf8");
          const idx = text.indexOf("values");
          if (idx !== -1) {
            const startIdx = text.lastIndexOf("{", idx);
            const endIdx = text.indexOf("}", idx);
            if (startIdx !== -1 && endIdx !== -1 && endIdx > startIdx) {
              const jsonStr = text.slice(startIdx, endIdx + 1);
              const data = JSON.parse(jsonStr);
              if (Array.isArray(data.values) && data.values.length > 0) {
                let azimuth = Number(data.values[0]);
                if (!Number.isNaN(azimuth)) {
                  if (Math.abs(azimuth) <= 2 * Math.PI) {
                    azimuth = (azimuth * 180) / Math.PI;
                  }
                  lastHeading = (azimuth + 360) % 360;
                  lastUpdatedAt = Date.now();
                }
              }
            }
          }
        } catch {
          /* ignore non-json frame */
        }
      });

      socket.on("close", () => {
        activeSocket = null;
        isConnecting = false;
      });

      socket.on("error", () => {
        activeSocket = null;
        isConnecting = false;
      });
    });

    req.on("error", () => {
      activeSocket = null;
      isConnecting = false;
    });

    req.end();
  } catch {
    activeSocket = null;
    isConnecting = false;
  }
}

export async function GET(req: NextRequest) {
  const { searchParams } = new URL(req.url);
  const host = searchParams.get("host") || "192.168.100.81";
  const port = searchParams.get("port") || "8080";

  connectBridge(host, port);

  return NextResponse.json({
    connected: activeSocket !== null,
    heading: lastHeading,
    updatedAt: lastUpdatedAt,
  });
}
