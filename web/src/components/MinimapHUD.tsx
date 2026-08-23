"use client";

import { useEffect, useRef } from "react";
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { useStore } from "@/lib/store";

/* ── Free dark tiles — no API key needed ── */
const TILE_URL =
  "https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png";
const TILE_ATTRIBUTION =
  '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> &copy; <a href="https://carto.com/">CARTO</a>';

/* ── Neon glow colors ── */
const CYAN = "#22d3ee";
const CYAN_DIM = "rgba(34,211,238,0.25)";
const ORANGE = "#f97316";
const ROUTE_GLOW = "#67e8f9";

export default function MinimapHUD() {
  const mapDivRef = useRef<HTMLDivElement>(null);
  const leafletRef = useRef<L.Map | null>(null);
  const routeLayerRef = useRef<L.LayerGroup | null>(null);
  const accuracyLayerRef = useRef<L.LayerGroup | null>(null);
  const fittedRef = useRef(false);
  const lastRecenterRef = useRef(0);
  const rotateRef = useRef<HTMLDivElement>(null);
  const compassRingRef = useRef<HTMLDivElement>(null);
  const position = useStore((s) => s.position);
  const positionAccuracy = useStore((s) => s.positionAccuracy);
  const route = useStore((s) => s.route);
  const selectedPlace = useStore((s) => s.selectedPlace);
  const recenterNonce = useStore((s) => s.recenterNonce);

  /* ── Init Leaflet ── */
  useEffect(() => {
    if (!mapDivRef.current || leafletRef.current) return;

    const map = L.map(mapDivRef.current, {
      zoomControl: false,
      attributionControl: false,
      dragging: false,
      scrollWheelZoom: false,
      doubleClickZoom: false,
      touchZoom: false,
      boxZoom: false,
      keyboard: false,
      zoomSnap: 0.25,
    }).setView([0, 0], 17);

    L.tileLayer(TILE_URL, {
      attribution: TILE_ATTRIBUTION,
      maxZoom: 19,
      subdomains: "abcd",
    }).addTo(map);

    routeLayerRef.current = L.layerGroup().addTo(map);
    accuracyLayerRef.current = L.layerGroup().addTo(map);
    leafletRef.current = map;

    return () => {
      map.remove();
      leafletRef.current = null;
      routeLayerRef.current = null;
      accuracyLayerRef.current = null;
    };
  }, []);

  /* ── Rotate map + compass ring by heading ── */
  useEffect(() => {
    let raf = 0;
    const tick = () => {
      const h = useStore.getState().heading;
      if (rotateRef.current) {
        rotateRef.current.style.transform = `rotate(${-h}deg)`;
      }
      if (compassRingRef.current) {
        compassRingRef.current.style.transform = `rotate(${-h}deg)`;
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, []);

  /* ── Recenter / pan to position ── */
  useEffect(() => {
    const map = leafletRef.current;
    if (!map || !position) return;

    if (!fittedRef.current || recenterNonce !== lastRecenterRef.current) {
      fittedRef.current = true;
      lastRecenterRef.current = recenterNonce;
      map.flyTo([position.lat, position.lng], 17, { duration: 0.8 });
    } else {
      map.panTo([position.lat, position.lng], {
        animate: true,
        duration: 0.5,
      });
    }

    // Ensure Leaflet tile calculations stay sharp
    map.invalidateSize();
  }, [position, recenterNonce]);

  /* ── User position marker + accuracy ring ── */
  useEffect(() => {
    const layer = accuracyLayerRef.current;
    const map = leafletRef.current;
    if (!layer || !map || !position) {
      layer?.clearLayers();
      return;
    }
    layer.clearLayers();

    // Accuracy ring
    if (positionAccuracy && positionAccuracy < 800) {
      L.circle([position.lat, position.lng], {
        radius: positionAccuracy,
        color: CYAN,
        weight: 1,
        opacity: 0.4,
        fillColor: CYAN,
        fillOpacity: 0.06,
      }).addTo(layer);
    }
  }, [position, positionAccuracy]);

  /* ── Route polyline + destination marker ── */
  useEffect(() => {
    const layer = routeLayerRef.current;
    if (!layer) return;
    layer.clearLayers();

    const dest = route?.destination ?? selectedPlace?.location ?? null;

    // Route glow line (wider, dimmer)
    if (route && route.points.length > 1) {
      L.polyline(
        route.points.map((p) => [p.lat, p.lng] as [number, number]),
        {
          color: CYAN_DIM,
          weight: 12,
          opacity: 0.5,
          lineCap: "round",
          lineJoin: "round",
        }
      ).addTo(layer);

      // Route core line
      L.polyline(
        route.points.map((p) => [p.lat, p.lng] as [number, number]),
        {
          color: ROUTE_GLOW,
          weight: 4,
          opacity: 0.95,
          lineCap: "round",
          lineJoin: "round",
        }
      ).addTo(layer);
    }

    // Destination marker
    if (dest) {
      // Outer glow
      L.circleMarker([dest.lat, dest.lng], {
        radius: 12,
        color: ORANGE,
        weight: 0,
        fillColor: ORANGE,
        fillOpacity: 0.25,
      }).addTo(layer);
      // Inner dot
      L.circleMarker([dest.lat, dest.lng], {
        radius: 6,
        color: "#fff",
        weight: 2,
        fillColor: ORANGE,
        fillOpacity: 1,
      }).addTo(layer);
    }

    if (!dest && route && route.points.length > 1) {
      const last = route.points[route.points.length - 1];
      L.circleMarker([last.lat, last.lng], {
        radius: 6,
        color: "#fff",
        weight: 2,
        fillColor: ORANGE,
        fillOpacity: 1,
      }).addTo(layer);
    }
  }, [route, selectedPlace]);

  return (
    <div
      id="hud-minimap"
      className="fixed bottom-5 left-5 aspect-square w-[min(38vh,320px)] select-none"
      style={{ zIndex: 15 }}
    >
      {/* Outer ring glow */}
      <div
        className="absolute -inset-1 rounded-full"
        style={{
          background:
            "conic-gradient(from 0deg, transparent 0%, rgba(34,211,238,0.15) 25%, transparent 50%, rgba(34,211,238,0.1) 75%, transparent 100%)",
          animation: "hud-ring-spin 12s linear infinite",
        }}
      />

      {/* Border ring */}
      <div className="absolute inset-0 rounded-full border-2 border-cyan-400/30 shadow-[0_0_40px_rgba(34,211,238,0.2),inset_0_0_30px_rgba(0,0,0,0.6)]" />

      {/* Circular Clipping Mask */}
      <div className="absolute inset-[2px] rounded-full overflow-hidden" style={{ zIndex: 1 }}>
        {/* Rotated Container for Map */}
        <div
          ref={rotateRef}
          className="absolute -inset-[30%] w-[160%] h-[160%] will-change-transform"
          style={{ transformOrigin: "center center" }}
        >
          <div
            ref={mapDivRef}
            className="h-full w-full"
            style={{
              filter: "saturate(0.7) brightness(0.85) contrast(1.1)",
            }}
          />
        </div>
      </div>
          
          {/* Compass Ring Container (Rotates with Map) */}
          <div ref={compassRingRef} className="absolute inset-0 pointer-events-none will-change-transform" style={{ zIndex: 2, transformOrigin: "center center" }}>
            {/* North indicator */}
            <div className="absolute left-1/2 top-1 -translate-x-1/2 flex flex-col items-center">
              <div
                className="h-0 w-0"
                style={{
                  borderLeft: "5px solid transparent",
                  borderRight: "5px solid transparent",
                  borderBottom: "8px solid #22d3ee",
                  filter: "drop-shadow(0 0 4px rgba(34,211,238,0.9))",
                }}
              />
              <span className="mt-0.5 text-[9px] font-black tracking-widest text-cyan-300" style={{ textShadow: "0 0 6px rgba(34,211,238,0.8)" }}>
                N
              </span>
            </div>

            {/* Compass cardinal points around the ring */}
            {(["E", "S", "W"] as const).map((dir, i) => {
              const angle = (i + 1) * 90; // E=90, S=180, W=270
              return (
                <div
                  key={dir}
                  className="absolute"
                  style={{
                    top: "50%",
                    left: "50%",
                    transform: `rotate(${angle}deg) translateY(-46%) rotate(-${angle}deg)`,
                    transformOrigin: "0 0",
                    marginLeft: "-0.25rem", // offset for centering letter
                    marginTop: "-0.5rem"
                  }}
                >
                  <span className="text-[10px] font-bold tracking-wider text-cyan-400/70" style={{ textShadow: "0 0 4px rgba(0,0,0,0.8)" }}>
                    {dir}
                  </span>
                </div>
              );
            })}
          </div>

        {/* Inner ring overlay */}
        <div className="pointer-events-none absolute inset-[2px] rounded-full ring-1 ring-inset ring-cyan-400/10" style={{ zIndex: 3 }} />

        {/* Center player chevron (always points up = forward) */}
        <div className="pointer-events-none absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2" style={{ zIndex: 10 }}>
          <svg
            width="36"
            height="36"
            viewBox="0 0 24 24"
            style={{ filter: "drop-shadow(0 0 8px rgba(34,211,238,0.9)) drop-shadow(0 0 16px rgba(34,211,238,0.4))" }}
          >
            <path
              d="M12 2 L18 20 L12 16 L6 20 Z"
              fill="#67e8f9"
              stroke="#0e7490"
              strokeWidth="0.8"
              opacity="0.95"
            />
          </svg>
        </div>

        {/* Crosshair rings */}
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center" style={{ zIndex: 10 }}>
          <div className="h-3 w-3 rounded-full border border-cyan-400/20" />
        </div>

      <div
        className="pointer-events-none absolute -top-1 left-1/2 -translate-x-1/2"
        style={{
          width: "10px",
          height: "10px",
          transform: "translateX(-50%) rotate(45deg)",
          borderLeft: "2px solid rgba(34,211,238,0.7)",
          borderTop: "2px solid rgba(34,211,238,0.7)",
          background: "rgba(0,0,0,0.7)",
          borderRadius: "3px 0 0 0",
          zIndex: 20
        }}
      />
    </div>
  );
}
