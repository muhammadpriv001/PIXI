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
  const routeRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let raf = 0;
    const tick = () => {
      const s = useStore.getState();
      const top = topRef.current;
      const routeBox = routeRef.current;

      if (top) {
        const headingEl = top.querySelector<HTMLElement>("[data-heading]");
        const srcEl = top.querySelector<HTMLElement>("[data-src]");
        const accEl = top.querySelector<HTMLElement>("[data-acc]");
        const coordsEl = top.querySelector<HTMLElement>("[data-coords]");

        if (headingEl) headingEl.textContent = `${Math.round(s.heading)}°`;
        if (srcEl)
          srcEl.textContent = HEADING_LABELS[s.headingSource] ?? "---";
        if (accEl)
          accEl.textContent = s.positionAccuracy
            ? `±${Math.round(s.positionAccuracy)}m`
            : "---";
        if (coordsEl && s.position) {
          coordsEl.textContent = `${s.position.lat.toFixed(5)}° N, ${s.position.lng.toFixed(5)}° E`;
        }
      }

      if (routeBox) {
        const etaEl = routeBox.querySelector<HTMLElement>("[data-eta]");
        const totalEl = routeBox.querySelector<HTMLElement>("[data-total]");
        const destEl = routeBox.querySelector<HTMLElement>("[data-dest]");

        if (s.route) {
          routeBox.style.display = "flex";
          if (etaEl) etaEl.textContent = formatDuration(s.route.durationSeconds);
          if (totalEl) totalEl.textContent = formatDistance(s.route.distanceMeters);
          if (destEl) destEl.textContent = s.route.destinationName || "DESTINATION";
        } else if (s.selectedPlace) {
          routeBox.style.display = "flex";
          if (etaEl) etaEl.textContent = "CALC…";
          if (totalEl) totalEl.textContent = "TARGET";
          if (destEl) destEl.textContent = s.selectedPlace.name;
        } else {
          routeBox.style.display = "none";
        }
      }

      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, []);

  /*
   * HUD frame reference points (as % of viewport, since image is object-fill):
    * - Top-right box: the blue framed trapezoid sits roughly at right:1%, top:1%
    *   with its inner text area aligned near right:5%, top:6%
    * - Route details: remain separate but sit to the top-right telemetry's left,
    *   aligned at top:5%
   */
  return (
    <>
      {/* Top Right Telemetry Stats — no background, text shadows only */}
      <div
        ref={topRef}
        className="hud-telemetry pointer-events-none fixed flex flex-col items-end gap-0.5 select-none"
        style={{
          zIndex: 30,
          right: "2.5%",
          top: "5%",
          transform: "rotate(-4deg) scale(0.9)",
          transformOrigin: "top right",
        }}
      >
        <div className="flex items-center gap-1.5 w-full justify-end">
          <span className="h-1.5 w-1.5 rounded-full bg-cyan-400 animate-pulse shadow-[0_0_8px_#22d3ee]" />
          <span className="text-[9px] font-bold tracking-widest text-cyan-300 hud-readout">
            SYS ONLINE
          </span>
        </div>

        {/* Heading & Source */}
        <div className="flex items-baseline gap-1.5 hud-readout">
          <span className="text-[9px] uppercase text-cyan-400/70">HDG</span>
          <span data-heading className="text-base font-bold text-cyan-200">
            0°
          </span>
          <span
            data-src
            className="rounded border border-cyan-400/40 bg-cyan-500/20 px-1 py-px text-[7.5px] font-bold text-cyan-200"
          >
            ---
          </span>
        </div>

        {/* Accuracy */}
        <div className="flex items-baseline gap-1.5 hud-readout">
          <span className="text-[8px] uppercase text-cyan-400/70">ACC</span>
          <span data-acc className="text-[11px] font-semibold text-cyan-200">
            ---
          </span>
        </div>

        {/* Lat / Lng Coords */}
        <div className="hud-readout">
          <span data-coords className="text-[9px] font-semibold tracking-wider text-cyan-300/80">
            ---.--- ---.---
          </span>
        </div>
      </div>

      {/* Navigation Metrics — separate from, but aligned with, top-right telemetry */}
      <div
        ref={routeRef}
        className="hud-route-readout pointer-events-none fixed flex max-h-[50px] w-[15vw] flex-col items-center justify-start overflow-hidden select-none"
        style={{
          zIndex: 30,
          display: "none",
          right: "calc(2.5% + 11rem)",
          top: "10%",
          transform: "rotate(-5deg) scale(0.9)",
          transformOrigin: "top right",
        }}
      >
        <span data-dest className="hud-route-destination w-full shrink-0 text-center text-[9px] font-bold leading-[0.7rem] tracking-wider text-cyan-200 uppercase hud-readout">
          DESTINATION
        </span>

        <div className="flex shrink-0 items-baseline gap-2 hud-readout">
          <div className="flex items-baseline gap-0.5">
            <span className="text-[7.5px] uppercase text-cyan-400/70">ETA</span>
            <span data-eta className="text-sm font-black text-cyan-200">
              ---
            </span>
          </div>
          <div className="flex items-baseline gap-0.5">
            <span className="text-[7.5px] uppercase text-cyan-400/70">DIST</span>
            <span data-total className="text-[11px] font-bold text-cyan-300">
              ---
            </span>
          </div>
        </div>
      </div>
    </>
  );
}
