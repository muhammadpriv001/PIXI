"use client";

import { useEffect, useRef } from "react";
import { useStore } from "@/lib/store";
import { bearingDegrees, haversineMeters } from "@/lib/geo";

function angleLerp(a: number, b: number, t: number): number {
  const diff = ((b - a + 540) % 360) - 180;
  return (((a + diff * t) % 360) + 360) % 360;
}

/**
 * Real-time geolocation hook.
 *
 * Strategy:
 * 1. Immediately request high-accuracy GPS via watchPosition
 * 2. In parallel, fire a one-shot getCurrentPosition for a fast first fix
 * 3. After 3 s with no GPS fix, fall back to IP geolocation (city-level)
 * 4. If high-accuracy fails twice, degrade to low-accuracy mode and
 *    schedule a retry for high-accuracy in 30 s
 * 5. GPS heading is derived from successive fixes (>4 m apart)
 *    and from the browser's built-in course/speed when available
 */
export function useGeolocation() {
  const startedRef = useRef(false);

  useEffect(() => {
    if (startedRef.current) return;
    startedRef.current = true;

    let watchId: number | null = null;
    let highAccuracy = true;
    let failures = 0;
    let degradedRetry: ReturnType<typeof setTimeout> | null = null;
    let lastMsg = "";
    let smoothedHeading: number | null = null;
    let prevFix: { lat: number; lng: number } | null = null;
    let gotGpsFix = false;
    let ipTimer: ReturnType<typeof setTimeout> | null = null;

    const report = (msg: string) => {
      if (msg === lastMsg) return;
      lastMsg = msg;
      useStore.getState().setStatusMessage(msg);
    };

    const applyHeading = (deg: number, source: "gps") => {
      const base = smoothedHeading ?? useStore.getState().heading;
      smoothedHeading = angleLerp(base, deg, 0.45);
      useStore.getState().setHeading(smoothedHeading, source);
    };

    /* ── IP fallback (city-level, only if GPS hasn't fired yet) ── */
    const useIpFallback = async () => {
      if (gotGpsFix) return; // GPS already working, skip
      try {
        const res = await fetch("/api/geo-ip");
        if (res.ok) {
          const c = (await res.json()) as { lat: number; lng: number };
          if (!gotGpsFix) {
            useStore.getState().setPosition(c.lat, c.lng, 20000);
            report("Approximate location (city level). Waiting for GPS…");
          }
        }
      } catch {
        /* no fallback available */
      }
    };

    /* ── Handle a GPS fix ── */
    const handleFix = (pos: GeolocationPosition) => {
      failures = 0;
      gotGpsFix = true;

      const { latitude, longitude, accuracy, heading: course, speed } =
        pos.coords;

      // Clear "waiting" messages once we have a real fix
      if (accuracy < 200) {
        report("");
      } else {
        report(`GPS accuracy: ±${Math.round(accuracy)}m`);
      }

      if (highAccuracy && accuracy <= 150) {
        if (degradedRetry) {
          clearTimeout(degradedRetry);
          degradedRetry = null;
        }
      }

      useStore.getState().setPosition(latitude, longitude, accuracy);

      // Derive heading from movement
      const here = { lat: latitude, lng: longitude };
      if (prevFix) {
        const d = haversineMeters(prevFix, here);
        if (d > 4 && d < 500) {
          applyHeading(bearingDegrees(prevFix, here), "gps");
        }
      }
      prevFix = here;

      // Use browser-reported course when moving
      if (
        typeof course === "number" &&
        !Number.isNaN(course) &&
        typeof speed === "number" &&
        speed > 0.8
      ) {
        applyHeading(course, "gps");
      }
    };

    /* ── Handle GPS errors ── */
    const handleError = (err: GeolocationPositionError) => {
      if (err.code === err.PERMISSION_DENIED) {
        report("Location permission denied — using approximate location.");
        void useIpFallback();
        return;
      }
      failures++;
      if (highAccuracy && failures >= 2) {
        highAccuracy = false;
        report("Weak GPS signal — trying low-accuracy mode.");
        if (degradedRetry) clearTimeout(degradedRetry);
        degradedRetry = setTimeout(() => {
          highAccuracy = true;
          failures = 0;
          startWatch();
        }, 30000);
        startWatch();
        return;
      }
      report(
        err.code === err.TIMEOUT
          ? "Waiting for GPS…"
          : "Location unavailable — retrying…"
      );
    };

    /* ── Start / restart watchPosition ── */
    const startWatch = () => {
      if (watchId !== null) navigator.geolocation.clearWatch(watchId);
      watchId = navigator.geolocation.watchPosition(handleFix, handleError, {
        enableHighAccuracy: highAccuracy,
        maximumAge: 2000,
        timeout: 20000,
      });
    };

    /* ── Init ── */
    if (!("geolocation" in navigator)) {
      report("No GPS on this device — using approximate location.");
      void useIpFallback();
      return;
    }

    if (!window.isSecureContext) {
      report("GPS needs HTTPS or localhost — using approximate location.");
      void useIpFallback();
      return;
    }

    // 1. Start continuous watch
    startWatch();

    // 2. Fire a one-shot for a faster first fix
    navigator.geolocation.getCurrentPosition(handleFix, () => {}, {
      enableHighAccuracy: true,
      maximumAge: 5000,
      timeout: 10000,
    });

    // 3. IP fallback if GPS hasn't responded in 3 seconds
    ipTimer = setTimeout(() => void useIpFallback(), 3000);

    return () => {
      if (watchId !== null) navigator.geolocation.clearWatch(watchId);
      if (ipTimer) clearTimeout(ipTimer);
      if (degradedRetry) clearTimeout(degradedRetry);
    };
  }, []);
}
