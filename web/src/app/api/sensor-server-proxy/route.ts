import { NextRequest, NextResponse } from "next/server";
import http from "http";
import crypto from "crypto";

const SENSOR_TYPES = [
  "android.sensor.orientation",
  "android.sensor.rotation_vector",
  "android.sensor.game_rotation_vector",
  "android.sensor.magnetic_field",
];

let activeSocket: any = null;
let isConnecting = false;
let lastHeading = 0;
let lastUpdatedAt = 0;
let currentSensorIdx = 0;

function generateWebSocketKey(): string {
  return crypto.randomBytes(16).toString("base64");
}

function connectBridge(host: string, port: string, sensorType: string) {
  if (activeSocket || isConnecting) return;
  isConnecting = true;

  try {
  const wsKey = generateWebSocketKey();
    const req = http.request(`http://${host}:${port}/sensor/connect?type=${sensorType}`, {
      headers: {
        Connection: "Upgrade",
        Upgrade: "websocket",
        "Sec-WebSocket-Key": generateWebSocketKey(),
        "Sec-WebSocket-Version": "13",
      },
    });

    req.on("upgrade", (_res, socket) => {
      activeSocket = socket;
      isConnecting = false;

      socket.on("data", (chunk: Buffer) => {
        try {
          const text = chunk.toString("utf8");
          const match = text.match(/\{[^{}]*"values"[^{}]*\}/);
          if (!match) return;
          const data = JSON.parse(match[0]);
          if (!Array.isArray(data.values) || data.values.length === 0) return;

          let heading = 0;

          if (sensorType === "android.sensor.orientation") {
            let azimuth = Number(data.values[0]);
            if (!Number.isNaN(azimuth)) {
              if (Math.abs(azimuth) <= 2 * Math.PI) azimuth = (azimuth * 180) / Math.PI;
              heading = (azimuth + 360) % 360;
            }
          } else if (
            sensorType === "android.sensor.rotation_vector" ||
            sensorType === "android.sensor.game_rotation_vector"
          ) {
            const x = Number(data.values[0]);
            const y = Number(data.values[1]);
            const z = Number(data.values[2]);
            const w = data.values.length >= 4 ? Number(data.values[3]) : 0;
            let azimuth: number;
            if (w !== 0) {
              azimuth = Math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z));
            } else {
              azimuth = Math.atan2(y, x);
            }
            heading = ((azimuth * 180) / Math.PI + 360) % 360;
          } else if (sensorType === "android.sensor.magnetic_field") {
            const bx = Number(data.values[0]);
            const by = Number(data.values[1]);
            heading = ((Math.atan2(by, bx) * 180) / Math.PI + 360) % 360;
          }

          lastHeading = heading;
          lastUpdatedAt = Date.now();
        } catch {
          /* ignore non-json frame */
        }
      });

      socket.on("close", (code: number | boolean) => {
        activeSocket = null;
        isConnecting = false;
        if (Number(code) === 4001 && currentSensorIdx < SENSOR_TYPES.length - 1) {
          currentSensorIdx++;
          connectBridge(host, port, SENSOR_TYPES[currentSensorIdx]);
        }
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
  const host = searchParams.get("host");
  const port = searchParams.get("port");
  if (!host || !port) {
    return NextResponse.json({ connected: false, heading: 0, updatedAt: 0 });
  }

  connectBridge(host, port, SENSOR_TYPES[currentSensorIdx]);

  return NextResponse.json({
    connected: activeSocket !== null,
    heading: lastHeading,
    updatedAt: lastUpdatedAt,
  });
}
