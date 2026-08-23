"use client";

import { useEffect, useRef } from "react";
import { useStore } from "@/lib/store";
import { formatDistance, formatDuration } from "@/lib/geo";

const HEADING_LABELS: Record<string, string> = {
  gps: "GPS",
  compass: "MAG",
  manual: "MAN",
  route: "SIM",
};

export default function HUDReadout() {
  const topRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let raf = 0;
    const tick = () => {
      const s = useStore.getState();
      const top = topRef.current;

      if (top) {
        const headingEl = top.querySelector<HTMLElement>("[data-heading]");
        const srcEl = top.querySelector<HTMLElement>("[data-src]");
        const accEl = top.querySelector<HTMLElement>("[data-acc]");
        const coordsEl = top.querySelector<HTMLElement>("[data-coords]");
        const routeBox = top.querySelector<HTMLElement>("[data-route-box]");
        const etaEl = top.querySelector<HTMLElement>("[data-eta]");
        const totalEl = top.querySelector<HTMLElement>("[data-total]");

        if (headingEl) headingEl.textContent = `${Math.round(s.heading)}°`;
        if (srcEl)
          srcEl.textContent = HEADING_LABELS[s.headingSource] ?? "---";
        if (accEl)
          accEl.textContent = s.positionAccuracy
            ? `±${Math.round(s.positionAccuracy)}m`
            : "---";
        if (coordsEl && s.position) {
          coordsEl.textContent = `${s.position.lat.toFixed(5)} ${s.position.lng.toFixed(5)}`;
        }

        if (s.route) {
          if (routeBox) routeBox.style.display = "flex";
          if (etaEl) etaEl.textContent = formatDuration(s.route.durationSeconds);
          if (totalEl) totalEl.textContent = formatDistance(s.route.distanceMeters);
        } else {
          if (routeBox) routeBox.style.display = "none";
        }
      }

      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, []);

  return (
    <div
      ref={topRef}
      className="pointer-events-none fixed right-4 top-4 flex flex-col items-end gap-1"
      style={{ zIndex: 20 }}
    >
      {/* Heading & Source */}
      <div className="flex items-baseline gap-2 hud-readout">
        <span className="text-[10px] uppercase text-cyan-400/50">HDG</span>
        <span data-heading className="text-lg font-bold text-cyan-200">
          0°
        </span>
        <span
          data-src
          className="rounded border border-cyan-400/20 bg-cyan-500/10 px-1.5 py-0.5 text-[9px] font-bold text-cyan-300/70"
        >
          ---
        </span>
      </div>

      {/* Accuracy */}
      <div className="flex items-baseline gap-2 hud-readout">
        <span className="text-[10px] uppercase text-cyan-400/50">ACC</span>
        <span data-acc className="text-xs text-cyan-200/70">
          ---
        </span>
      </div>

      {/* Lat / Lng Coords */}
      <div className="hud-readout">
        <span data-coords className="text-[10px] text-cyan-300/40">
          ---.--- ---.---
        </span>
      </div>

      {/* Route ETA & DIST (grouped in top stats container) */}
      <div
        data-route-box
        className="mt-1 flex flex-col items-end gap-0.5 rounded-lg border border-cyan-400/20 bg-cyan-500/10 px-2.5 py-1.5 backdrop-blur-md"
        style={{ display: "none" }}
      >
        <div className="flex items-baseline gap-2 hud-readout">
          <span className="text-[10px] uppercase text-cyan-400/50">ETA</span>
          <span data-eta className="text-sm font-bold text-cyan-200">
            ---
          </span>
        </div>
        <div className="flex items-baseline gap-2 hud-readout">
          <span className="text-[10px] uppercase text-cyan-400/50">DIST</span>
          <span data-total className="text-xs text-cyan-200/70">
            ---
          </span>
        </div>
      </div>
    </div>
  );
}
