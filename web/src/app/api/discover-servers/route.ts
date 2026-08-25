import { NextResponse } from "next/server";
import net from "net";
import os from "os";

const PROBE_PORTS = [8080, 8081];
const TIMEOUT_MS = 300;
const BATCH_SIZE = 30;

function getLocalSubnet(): string | null {
  const interfaces = os.networkInterfaces();
  for (const name of Object.keys(interfaces)) {
    for (const iface of interfaces[name] ?? []) {
      if (iface.family === "IPv4" && !iface.internal) {
        const parts = iface.address.split(".");
        if (parts.length === 4) {
          return `${parts[0]}.${parts[1]}.${parts[2]}`;
        }
      }
    }
  }
  return null;
}

function probePort(ip: string, port: number): Promise<boolean> {
  return new Promise((resolve) => {
    const socket = new net.Socket();
    let settled = false;

    const done = (result: boolean) => {
      if (settled) return;
      settled = true;
      try { socket.destroy(); } catch {}
      resolve(result);
    };

    socket.setTimeout(TIMEOUT_MS);
    socket.on("connect", () => done(true));
    socket.on("timeout", () => done(false));
    socket.on("error", () => done(false));

    socket.connect(port, ip);
  });
}

export async function GET() {
  const subnet = getLocalSubnet();
  if (!subnet) {
    return NextResponse.json({ devices: [], error: "Could not determine local subnet" });
  }

  const devices: Array<{ ip: string; port: number }> = [];

  // Build all IP:port combos
  const targets: Array<{ ip: string; port: number }> = [];
  for (let i = 1; i <= 254; i++) {
    const ip = `${subnet}.${i}`;
    for (const port of PROBE_PORTS) {
      targets.push({ ip, port });
    }
  }

  // Probe in batches
  for (let i = 0; i < targets.length; i += BATCH_SIZE) {
    const batch = targets.slice(i, i + BATCH_SIZE);
    const results = await Promise.all(
      batch.map(({ ip, port }) => probePort(ip, port).then((ok) => (ok ? { ip, port } : null)))
    );
    for (const r of results) {
      if (r) devices.push(r);
    }
  }

  return NextResponse.json({ devices });
}
