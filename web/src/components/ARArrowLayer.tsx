"use client";

import { useEffect, useRef } from "react";
import { useStore } from "@/lib/store";
import {
  bearingDegrees,
  formatDistance,
  haversineMeters,
  normalizeAngle,
} from "@/lib/geo";

/**
 * Lightweight 2D HUD arrow — a simple SVG chevron that rotates to point
 * toward the next maneuver. Positioned in the upper-center of the viewport,
 * sized responsively so it's noticeable but unobtrusive.
 */
export default function ARArrowLayer() {
  const wrapRef = useRef<HTMLDivElement>(null);
  const arrowRef = useRef<SVGSVGElement>(null);
  const textRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let raf = 0;
    let smoothRot = 0;

    const tick = () => {
      const state = useStore.getState();
      const { position, heading, route } = state;
      const wrap = wrapRef.current;
      const arrow = arrowRef.current;
      const text = textRef.current;

      if (!position || !route || route.steps.length === 0) {
        if (wrap) wrap.style.opacity = "0";
        raf = requestAnimationFrame(tick);
        return;
      }

      // Find next step
      let nextIdx = -1;
      let bestDist = Infinity;
      for (let i = 0; i < route.steps.length; i++) {
        const d = haversineMeters(position, route.steps[i].location);
        if (d > 12 && d < bestDist) {
          bestDist = d;
          nextIdx = i;
        }
      }
      if (nextIdx === -1) nextIdx = route.steps.length - 1;

      const step = route.steps[nextIdx];
      const dist = haversineMeters(position, step.location);
      const rel = normalizeAngle(
        bearingDegrees(position, step.location) - heading
      );

      const close = dist < 60;
      const nearish = dist < 150;

      // Smooth rotation
      let diff = rel - smoothRot;
      if (diff > 180) diff -= 360;
      if (diff < -180) diff += 360;
      smoothRot += diff * 0.12;

      // Colors
      const color = close
        ? "#fb7185"
        : nearish
        ? "#38bdf8"
        : "#67e8f9";
      const glowColor = close
        ? "rgba(251,113,133,0.6)"
        : nearish
        ? "rgba(56,189,248,0.5)"
        : "rgba(103,232,249,0.4)";

      if (wrap) wrap.style.opacity = "1";

      if (arrow) {
        arrow.style.transform = `rotate(${smoothRot}deg)`;
        arrow.style.filter = `drop-shadow(0 0 8px ${glowColor}) drop-shadow(0 0 16px ${glowColor})`;
        const path = arrow.querySelector("path");
        if (path) {
          path.setAttribute("fill", color);
          path.setAttribute("stroke", close ? "#fff" : "#0e7490");
        }
      }

      if (text) {
        const distEl = text.querySelector<HTMLElement>("[data-dist]");
        const instrEl = text.querySelector<HTMLElement>("[data-instr]");
        if (distEl) distEl.textContent = formatDistance(dist);
        if (instrEl)
          instrEl.textContent =
            step.instruction.length > 60
              ? `${step.instruction.slice(0, 60)}…`
              : step.instruction;
        text.style.color = close ? "#fecdd3" : "#dff5ff";
      }

      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);

    return () => cancelAnimationFrame(raf);
  }, []);

  return (
    <div
      ref={wrapRef}
      className="hud-navigation-cue pointer-events-none fixed left-1/2 -translate-x-1/2 flex flex-col items-center gap-2 transition-opacity duration-500"
      style={{
        zIndex: 11,
        opacity: 0,
        top: "22%",
      }}
    >
      {/* 2D chevron arrow */}
      <svg
        ref={arrowRef}
        viewBox="0 0 40 40"
        className="w-[clamp(36px,8vw,56px)] h-[clamp(36px,8vw,56px)] transition-transform"
        style={{ willChange: "transform, filter" }}
      >
        <path
          d="M20 6 L32 30 L20 24 L8 30 Z"
          fill="#67e8f9"
          stroke="#0e7490"
          strokeWidth="1.2"
          strokeLinejoin="round"
          opacity="0.9"
        />
      </svg>

      {/* Instruction + distance text */}
      <div
        ref={textRef}
        className="text-center"
        style={{
          textShadow:
            "0 0 12px rgba(34,211,238,0.6), 0 1px 4px rgba(0,0,0,0.8)",
          fontFamily: "var(--font-geist-mono), monospace",
        }}
      >
        <p
          data-instr
          className="text-[clamp(10px,2.2vw,13px)] font-medium tracking-widest uppercase opacity-80"
        />
        <p
          data-dist
          className="text-[clamp(18px,4.5vw,28px)] font-black leading-tight"
        />
      </div>
    </div>
  );
}
