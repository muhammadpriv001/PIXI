"use client";

import { useEffect } from "react";
import { useStore } from "@/lib/store";
import { bearingDegrees } from "@/lib/geo";

export default function HeadingSimulator() {
  useEffect(() => {
    let raf = 0;
    const tick = () => {
      const s = useStore.getState();
      const now = Date.now();

      if (
        s.route &&
        s.position &&
        s.route.points.length > 3 &&
        now - s.lastCompassAt > 8000 &&
        now - s.lastGpsAt > 10000
      ) {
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
        const ahead = Math.min(bi + 6, pts.length - 1);
        if (ahead > bi) {
          const targetBearing = bearingDegrees(s.position, pts[ahead]);
          const diff = ((targetBearing - s.heading + 540) % 360) - 180;
          useStore.setState({
            heading: (((s.heading + diff * 0.02) % 360) + 360) % 360,
            headingSource: "route",
          });
        }
      }

      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);

    return () => cancelAnimationFrame(raf);
  }, []);

  return null;
}
