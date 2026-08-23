"use client";

import { useEffect, useRef } from "react";
import { useStore } from "@/lib/store";
import { haversineMeters } from "@/lib/geo";

const SPEED_MPS = 13;

export default function RouteProgressor() {
  const idxRef = useRef(0);
  const routeRef = useRef<unknown>(null);

  useEffect(() => {
    let raf = 0;
    let last = performance.now();
    let elapsed = 0;

    const tick = (now: number) => {
      const dt = Math.min((now - last) / 1000, 0.5);
      last = now;
      elapsed += dt;

      // Emit position updates ~8x/sec so map animations stay smooth.
      if (elapsed < 0.12) {
        raf = requestAnimationFrame(tick);
        return;
      }
      const stepSeconds = elapsed;
      elapsed = 0;

      const s = useStore.getState();

      if (!s.route || s.route.points.length < 2) {
        routeRef.current = null;
        idxRef.current = 0;
      } else if (
        Date.now() - s.lastGpsAt > 10000 &&
        Date.now() - s.lastCompassAt > 10000 &&
        s.position
      ) {
        if (routeRef.current !== s.route) {
          routeRef.current = s.route;
          let bi = 0;
          let bd = Infinity;
          const pts = s.route.points;
          for (let i = 0; i < pts.length; i++) {
            const d =
              (pts[i].lat - s.position.lat) ** 2 +
              (pts[i].lng - s.position.lng) ** 2;
            if (d < bd) {
              bd = d;
              bi = i;
            }
          }
          idxRef.current = bi;
        }

        const pts = s.route.points;
        let remaining = SPEED_MPS * stepSeconds;
        let i = idxRef.current;

        while (remaining > 0 && i < pts.length - 1) {
          const a = pts[i];
          const b = pts[i + 1];
          const segLen = haversineMeters(a, b);
          if (segLen >= remaining || segLen === 0) {
            const t = remaining / segLen;
            useStore.getState().setPosition(
              a.lat + (b.lat - a.lat) * t,
              a.lng + (b.lng - a.lng) * t,
              12
            );
            remaining = 0;
          } else {
            remaining -= segLen;
            i++;
            idxRef.current = i;
            if (i === pts.length - 1) {
              const end = pts[i];
              useStore.getState().setPosition(end.lat, end.lng, 12);
              useStore.setState({
                route: null,
                statusMessage: "Arrived at your destination.",
              });
              routeRef.current = null;
              idxRef.current = 0;
            }
          }
        }
      }

      raf = requestAnimationFrame(tick);
    };

    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, []);

  return null;
}
