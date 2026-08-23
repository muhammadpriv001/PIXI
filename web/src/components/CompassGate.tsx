"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useStore } from "@/lib/store";

/**
 * E-Compass integration for Android & iOS devices.
 *
 * Android (Infinix Zero 30 4G, etc.):
 *   - Uses `deviceorientationabsolute` event — gives heading relative to
 *     magnetic north. Does NOT require HTTPS on most Android browsers.
 *   - alpha = rotation around Z axis (0-360), heading = (360 - alpha) % 360
 *
 * iOS:
 *   - Uses `webkitCompassHeading` from `deviceorientation` event.
 *   - Requires user gesture + permission via DeviceOrientationEvent.requestPermission()
 *
 * Smoothing:
 *   - Exponential moving average with shortest-path angle interpolation
 *   - Smoothing factor 0.2 (lower = smoother, higher = more responsive)
 */

const SMOOTH_FACTOR = 0.2;

type OrientationCtor = {
  requestPermission?: () => Promise<"granted" | "denied">;
};

function getOrientationCtor(): OrientationCtor | undefined {
  return (
    window as unknown as { DeviceOrientationEvent?: OrientationCtor }
  ).DeviceOrientationEvent;
}

export default function CompassGate() {
  const [showButton, setShowButton] = useState(false);
  const [busy, setBusy] = useState(false);
  const [compassActive, setCompassActive] = useState(false);
  const listenersRef = useRef<Array<{ event: string; handler: EventListener }>>(
    []
  );
  const smoothedRef = useRef<number | null>(null);
  const lastUpdateRef = useRef(0);

  const lastCompassAt = useStore((s) => s.lastCompassAt);

  useEffect(() => {
    if (lastCompassAt > 0) {
      setShowButton(false);
      setCompassActive(true);
    }
  }, [lastCompassAt]);

const getScreenAngle = (): number => {
  if (typeof window !== "undefined") {
    if (window.screen && window.screen.orientation) {
      return window.screen.orientation.angle || 0;
    }
    if (typeof window.orientation === "number") {
      return window.orientation;
    }
  }
  return 0;
};

  /** Apply a smoothed heading update to the store */
  const applyHeading = useCallback((rawHeading: number) => {
    // Compensate for landscape / portrait rotation
    const screenAngle = getScreenAngle();
    const correctedHeading = (rawHeading + screenAngle + 360) % 360;

    // Throttle to ~30 updates/sec max
    const now = Date.now();
    if (now - lastUpdateRef.current < 33) return;
    lastUpdateRef.current = now;

    if (smoothedRef.current === null) {
      smoothedRef.current = correctedHeading;
    } else {
      // Shortest-path interpolation
      let diff = correctedHeading - smoothedRef.current;
      if (diff > 180) diff -= 360;
      if (diff < -180) diff += 360;

      // Ignore micro-fluctuations / noise below 0.6 degrees when stationary
      if (Math.abs(diff) < 0.6) return;

      smoothedRef.current =
        ((smoothedRef.current + diff * SMOOTH_FACTOR) % 360 + 360) % 360;
    }

    useStore.getState().setHeading(smoothedRef.current, "compass");

    // Broadcast mobile phone compass to PC server
    if (now - lastUpdateRef.current > 100) {
      const pos = useStore.getState().position;
      const acc = useStore.getState().positionAccuracy;
      void fetch("/api/sensor-sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          heading: smoothedRef.current,
          lat: pos?.lat,
          lng: pos?.lng,
          accuracy: acc,
        }),
      }).catch(() => {});
    }
  }, []);

  /** Start listening to compass events */
  const startCompass = useCallback(() => {
    // Prevent double-registration
    if (listenersRef.current.length > 0) return;

    // ── Android: deviceorientationabsolute (preferred, gives true north) ──
    const absoluteHandler = (e: Event) => {
      const evt = e as DeviceOrientationEvent;
      if (typeof evt.alpha === "number" && !Number.isNaN(evt.alpha)) {
        // On Android, alpha=0 means device is pointing north
        // Heading to north = (360 - alpha) % 360
        applyHeading((360 - evt.alpha) % 360);
      }
    };

    // ── iOS + fallback: deviceorientation ──
    const orientationHandler = (e: Event) => {
      const evt = e as DeviceOrientationEvent & {
        webkitCompassHeading?: number;
      };

      // iOS provides webkitCompassHeading (true north, 0-360)
      if (
        typeof evt.webkitCompassHeading === "number" &&
        !Number.isNaN(evt.webkitCompassHeading)
      ) {
        applyHeading(evt.webkitCompassHeading);
        return;
      }

      // Android fallback: only use if absolute === true
      if (
        evt.absolute === true &&
        typeof evt.alpha === "number" &&
        !Number.isNaN(evt.alpha)
      ) {
        applyHeading((360 - evt.alpha) % 360);
      }
    };

    // Register both — Android fires `deviceorientationabsolute`,
    // iOS fires `deviceorientation` with webkitCompassHeading.
    // On Android, `deviceorientationabsolute` takes priority since
    // it fires first and throttling prevents double-updates.
    window.addEventListener("deviceorientationabsolute", absoluteHandler, true);
    window.addEventListener("deviceorientation", orientationHandler, true);

    listenersRef.current = [
      { event: "deviceorientationabsolute", handler: absoluteHandler },
      { event: "deviceorientation", handler: orientationHandler },
    ];

    setCompassActive(true);
  }, [applyHeading]);

  /** Auto-start on Android (no permission needed) */
  useEffect(() => {
    const ctor = getOrientationCtor();

    // Android: no requestPermission → just start immediately
    if (!ctor?.requestPermission) {
      startCompass();

      // Verify compass is actually firing after 2 seconds
      const checkTimer = setTimeout(() => {
        if (useStore.getState().lastCompassAt === 0) {
          // Compass didn't fire — device may not have a magnetometer
          // or the browser blocks it. Don't show error, GPS heading works.
          setCompassActive(false);
        }
      }, 2000);

      return () => clearTimeout(checkTimer);
    }

    // iOS: needs user gesture for permission
    if (navigator.maxTouchPoints > 0) setShowButton(true);

    // Try to auto-enable on first tap anywhere
    const tryAutoEnable = () => {
      window.removeEventListener("pointerdown", tryAutoEnable);
      if (useStore.getState().lastCompassAt > 0) return;
      void ctor
        .requestPermission?.()
        .then((res) => {
          if (res === "granted") {
            startCompass();
            setShowButton(false);
          }
        })
        .catch(() => undefined);
    };
    window.addEventListener("pointerdown", tryAutoEnable);

    // Laptop PC fallback: poll sensor sync server to receive live phone compass
    const syncInterval = setInterval(async () => {
      // Only poll if desktop hasn't received local compass event in last 2 seconds
      if (Date.now() - useStore.getState().lastCompassAt > 2000) {
        try {
          const res = await fetch("/api/sensor-sync");
          if (res.ok) {
            const data = await res.json();
            if (
              typeof data.heading === "number" &&
              Date.now() - data.updatedAt < 5000
            ) {
              useStore.getState().setHeading(data.heading, "compass");
              if (typeof data.lat === "number" && typeof data.lng === "number") {
                useStore.getState().setPosition(data.lat, data.lng, data.accuracy || 10);
              }
            }
          }
        } catch {
          /* offline or server issue */
        }
      }
    }, 100);

    return () => {
      clearInterval(syncInterval);
      window.removeEventListener("pointerdown", tryAutoEnable);
    };
  }, [startCompass]);

  /* ── Android Sensor Server WebSocket Client (ws://192.168.100.81:8080) ── */
  useEffect(() => {
    const wsUrl = useStore.getState().sensorServerUrl;
    if (!wsUrl || typeof window === "undefined") return;

    const sockets: WebSocket[] = [];
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;

    const connect = () => {
      let baseUrl = wsUrl.trim();
      if (!baseUrl.startsWith("ws://") && !baseUrl.startsWith("wss://")) {
        baseUrl = `ws://${baseUrl}`;
      }
      if (baseUrl.endsWith("/")) baseUrl = baseUrl.slice(0, -1);

      // Connect strictly to orientation sensor (e-compass azimuth) to avoid conflicts
      const targetUrls: string[] = [];
      if (baseUrl.includes("/sensor/connect")) {
        targetUrls.push(baseUrl);
      } else {
        targetUrls.push(`${baseUrl}/sensor/connect?type=android.sensor.orientation`);
      }

      for (const targetUrl of targetUrls) {
        try {
          const ws = new WebSocket(targetUrl);

          ws.onopen = () => {
            useStore.getState().setSensorServerConnected(true);
          };

          ws.onmessage = (msg) => {
            try {
              const data = JSON.parse(msg.data);
              useStore.getState().setSensorServerConnected(true);

              const items = Array.isArray(data) ? data : [data];

              for (const item of items) {
                if (!item) continue;
                const typeStr = String(
                  item.type || item.name || item.sensor || item.sensorType || ""
                ).toLowerCase();
                const values = item.values || item.data || item.vector || item.orient;

                // Conventional flat e-compass azimuth degree calculation
                let azimuth = NaN;
                if (Array.isArray(values) && values.length > 0) {
                  azimuth = Number(values[0]);
                } else if (typeof values === "number") {
                  azimuth = values;
                } else if (typeof item.azimuth === "number") {
                  azimuth = item.azimuth;
                } else if (typeof item.heading === "number") {
                  azimuth = item.heading;
                }

                if (!Number.isNaN(azimuth)) {
                  if (Math.abs(azimuth) <= 2 * Math.PI) {
                    azimuth = (azimuth * 180) / Math.PI;
                  }
                  const offset = useStore.getState().sensorOrientationOffset || 0;
                  azimuth = (azimuth + offset + 360) % 360;
                  applyHeading(azimuth);
                }

                // Extract Location / GPS
                if (
                  typeStr.includes("loc") ||
                  typeStr.includes("gps") ||
                  item.type === 1
                ) {
                  if (Array.isArray(values) && values.length >= 2) {
                    const lat = Number(values[0]);
                    const lng = Number(values[1]);
                    const acc = Number(values[2]) || 10;
                    if (!Number.isNaN(lat) && !Number.isNaN(lng)) {
                      useStore.getState().setPosition(lat, lng, acc);
                    }
                  }
                }
              }
            } catch {
              /* ignore non-json */
            }
          };

          ws.onclose = () => {
            // Check if any socket is still connected
            const anyConnected = sockets.some((s) => s.readyState === WebSocket.OPEN);
            useStore.getState().setSensorServerConnected(anyConnected);
          };

          ws.onerror = () => {};

          sockets.push(ws);
        } catch {
          /* connection error */
        }
      }
    };

    connect();

    // Server-side Node proxy fallback for browser security / CORS bypass
    const proxyPollTimer = setInterval(async () => {
      try {
        const rawUrl = useStore.getState().sensorServerUrl;
        const hostMatch = rawUrl.match(/(?:ws:\/\/)?([^\/:]+)(?::(\d+))?/);
        const host = hostMatch ? hostMatch[1] : "192.168.100.81";
        const port = hostMatch && hostMatch[2] ? hostMatch[2] : "8080";

        const res = await fetch(`/api/sensor-server-proxy?host=${host}&port=${port}`);
        if (res.ok) {
          const data = await res.json();
          if (data.connected) {
            useStore.getState().setSensorServerConnected(true);
          }
          if (
            typeof data.heading === "number" &&
            data.updatedAt > 0 &&
            Date.now() - data.updatedAt < 5000
          ) {
            const offset = useStore.getState().sensorOrientationOffset || 0;
            const shifted = (data.heading + offset + 360) % 360;
            applyHeading(shifted);
          }
        }
      } catch {
        /* ignore proxy fetch error */
      }
    }, 150);

    return () => {
      clearInterval(proxyPollTimer);
      for (const s of sockets) {
        try {
          s.close();
        } catch {}
      }
      if (reconnectTimer) clearTimeout(reconnectTimer);
    };
  }, [applyHeading]);

  /** Cleanup listeners on unmount */
  useEffect(() => {
    return () => {
      for (const { event, handler } of listenersRef.current) {
        window.removeEventListener(event, handler, true);
      }
      listenersRef.current = [];
    };
  }, []);

  /** Manual enable (iOS permission prompt) */
  const enable = async () => {
    setBusy(true);
    try {
      const ctor = getOrientationCtor();
      if (ctor?.requestPermission) {
        const res = await ctor.requestPermission();
        if (res !== "granted") {
          setBusy(false);
          return;
        }
      }
      startCompass();
      setShowButton(false);
    } finally {
      setBusy(false);
    }
  };

  if (!showButton) return null;

  return (
    <button
      onClick={() => void enable()}
      disabled={busy}
      className="fixed right-4 top-4 rounded-lg border border-cyan-400/25 bg-black/60 px-3 py-2 text-[10px] font-bold uppercase tracking-[0.2em] text-cyan-300/80 backdrop-blur-md transition-all hover:border-cyan-400/40 hover:bg-cyan-500/10 disabled:opacity-50"
      style={{ zIndex: 30 }}
    >
      ▸ Enable Compass
    </button>
  );
}
