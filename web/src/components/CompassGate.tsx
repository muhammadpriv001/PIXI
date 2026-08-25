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
  // iOS requires a user gesture for permission; other platforms auto-start.
  const [showButton, setShowButton] = useState(
    () =>
      typeof window !== "undefined" &&
      !!getOrientationCtor()?.requestPermission &&
      navigator.maxTouchPoints > 0
  );
  const [busy, setBusy] = useState(false);
  const listenersRef = useRef<Array<{ event: string; handler: EventListener }>>(
    []
  );
  const smoothedRef = useRef<number | null>(null);
  const lastUpdateRef = useRef(0);

  const lastCompassAt = useStore((s) => s.lastCompassAt);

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
  }, [applyHeading]);

  /** Auto-start on Android (no permission needed) */
  useEffect(() => {
    const ctor = getOrientationCtor();

    // Android: no requestPermission → just start immediately
    if (!ctor?.requestPermission) {
      startCompass();
      return;
    }

    // iOS: needs user gesture for permission (button shown via initial state)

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

    return () => {
      window.removeEventListener("pointerdown", tryAutoEnable);
    };
  }, [startCompass]);

  /* ── Hydrate saved sensor URL from localStorage (after mount to avoid hydration mismatch) ── */
  useEffect(() => {
    try {
      const saved = localStorage.getItem("sensorServerUrl");
      if (saved && saved !== useStore.getState().sensorServerUrl) {
        useStore.getState().setSensorServerUrl(saved);
      }
    } catch {}
  }, []);

  /* ── Android Sensor Server WebSocket Client ── */
  useEffect(() => {
    let wsUrl = useStore.getState().sensorServerUrl;
    if (!wsUrl || typeof window === "undefined") return;

    const sockets: WebSocket[] = [];
    let destroyed = false;

    // Sensor fallback chain: try these in order
    const SENSOR_TYPES = [
      "android.sensor.orientation",         // e-compass (best, needs magnetometer)
      "android.sensor.rotation_vector",     // quaternion-based heading
      "android.sensor.game_rotation_vector",// no magnetometer, relative heading
      "android.sensor.magnetic_field",      // raw magnetometer → heading from atan2
    ];

    let currentSensorIdx = 0;

    const connect = (url: string) => {
      let baseUrl = url.trim();
      if (!baseUrl.startsWith("ws://") && !baseUrl.startsWith("wss://")) {
        baseUrl = `ws://${baseUrl}`;
      }
      if (baseUrl.endsWith("/")) baseUrl = baseUrl.slice(0, -1);

      if (destroyed) return;

      const tryNextSensor = () => {
        if (destroyed) return;
        currentSensorIdx++;
        if (currentSensorIdx < SENSOR_TYPES.length) {
          startConnection(baseUrl, SENSOR_TYPES[currentSensorIdx]);
        }
      };

      const startConnection = (baseUrl: string, sensorType: string) => {
        const targetUrl = baseUrl.includes("/sensor/connect")
          ? baseUrl
          : `${baseUrl}/sensor/connect?type=${sensorType}`;

        try {
          const ws = new WebSocket(targetUrl);

          ws.onopen = () => {
            useStore.getState().setSensorServerConnected(true);
          };

          ws.onmessage = async (msg) => {
            try {
              let raw: string;
              if (typeof msg.data === "string") {
                raw = msg.data;
              } else if (msg.data instanceof ArrayBuffer) {
                raw = new TextDecoder().decode(msg.data);
              } else if (msg.data instanceof Blob) {
                raw = await msg.data.text();
              } else {
                return;
              }

              let parsed: unknown;
              try {
                parsed = JSON.parse(raw);
              } catch {
                const match = raw.match(/\{[\s\S]*\}/);
                if (match) {
                  parsed = JSON.parse(match[0]);
                } else {
                  return;
                }
              }

              useStore.getState().setSensorServerConnected(true);

              const items = Array.isArray(parsed) ? parsed : [parsed];

              for (const item of items) {
                if (!item) continue;
                const values = item.values || item.data || item.vector || item.orient;

                // ── Orientation sensor: values[0] = azimuth degrees ──
                if (sensorType === "android.sensor.orientation") {
                  let azimuth = NaN;
                  if (Array.isArray(values) && values.length > 0) {
                    azimuth = Number(values[0]);
                  } else if (typeof item.azimuth === "number") {
                    azimuth = item.azimuth;
                  } else if (typeof item.heading === "number") {
                    azimuth = item.heading;
                  }
                  if (!Number.isNaN(azimuth)) {
                    if (Math.abs(azimuth) <= 2 * Math.PI) azimuth = (azimuth * 180) / Math.PI;
                    const offset = useStore.getState().sensorOrientationOffset || 0;
                    azimuth = (azimuth + offset + 360) % 360;
                    applyHeading(azimuth);
                  }
                }

                // ── Rotation vector: quaternion → heading ──
                if (
                  sensorType === "android.sensor.rotation_vector" ||
                  sensorType === "android.sensor.game_rotation_vector"
                ) {
                  if (Array.isArray(values) && values.length >= 3) {
                    const x = Number(values[0]);
                    const y = Number(values[1]);
                    const z = Number(values[2]);
                    const w = values.length >= 4 ? Number(values[3]) : 0;
                    // Heading from rotation vector (yaw)
                    let azimuth: number;
                    if (w !== 0) {
                      // Full quaternion
                      azimuth = Math.atan2(
                        2 * (w * z + x * y),
                        1 - 2 * (y * y + z * z)
                      );
                    } else {
                      // 3-component rotation vector (sinθ/2 * axis)
                      azimuth = Math.atan2(y, x);
                    }
                    let deg = ((azimuth * 180) / Math.PI + 360) % 360;
                    const offset = useStore.getState().sensorOrientationOffset || 0;
                    deg = (deg + offset + 360) % 360;
                    applyHeading(deg);
                  }
                }

                // ── Magnetic field: heading from atan2(By, Bx) ──
                if (sensorType === "android.sensor.magnetic_field") {
                  if (Array.isArray(values) && values.length >= 2) {
                    const bx = Number(values[0]);
                    const by = Number(values[1]);
                    let azimuth = ((Math.atan2(by, bx) * 180) / Math.PI + 360) % 360;
                    const offset = useStore.getState().sensorOrientationOffset || 0;
                    azimuth = (azimuth + offset + 360) % 360;
                    applyHeading(azimuth);
                  }
                }
              }
            } catch {
              /* ignore parse errors */
            }
          };

          ws.onclose = (e) => {
            if (e.code === 4001) {
              tryNextSensor();
              return;
            }
            const anyConnected = sockets.some((s) => s.readyState === WebSocket.OPEN);
            useStore.getState().setSensorServerConnected(anyConnected);
          };

          ws.onerror = () => {};

          sockets.push(ws);
        } catch {
          /* connection error */
        }
      };

      startConnection(baseUrl, SENSOR_TYPES[currentSensorIdx]);
    };

    connect(wsUrl);

    // Reconnect when URL changes via store subscription
    const unsub = useStore.subscribe((s) => {
      if (s.sensorServerUrl !== wsUrl) {
        wsUrl = s.sensorServerUrl;
        currentSensorIdx = 0;
        for (const s of sockets) {
          try { s.close(); } catch {}
        }
        sockets.length = 0;
        connect(wsUrl);
      }
    });

    // Server-side Node proxy fallback for browser security / CORS bypass
    const proxyPollTimer = setInterval(async () => {
      try {
        const rawUrl = useStore.getState().sensorServerUrl;
        if (!rawUrl) return;
        const hostMatch = rawUrl.match(/(?:ws:\/\/)?([^\/:]+)(?::(\d+))?/);
        const host = hostMatch?.[1];
        const port = hostMatch?.[2];
        if (!host || !port) return;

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
      destroyed = true;
      unsub();
      clearInterval(proxyPollTimer);
      for (const s of sockets) {
        try {
          s.close();
        } catch {}
      }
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

  // Hide the prompt as soon as live compass data arrives.
  if (!showButton || lastCompassAt > 0) return null;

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
