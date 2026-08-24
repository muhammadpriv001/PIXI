"use client";

import { useEffect, useRef } from "react";
import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { useStore } from "@/lib/store";

const TILE_URL =
  "https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png";
const TILE_ATTRIBUTION =
  '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> &copy; <a href="https://carto.com/">CARTO</a>';

const CYAN = "#22d3ee";
const CYAN_DIM = "rgba(34,211,238,0.25)";
const ORANGE = "#f97316";
const ROUTE_GLOW = "#67e8f9";

/*
 * HUD png ring center (percentage of the image):
 *   Original image: 1529×861
 *   Ring center approx: x≈200/1529 ≈ 13.1%, y≈660/861 ≈ 76.7%
 *   Ring radius approx: 100px in a 1529-wide image ≈ 6.5%
 *
 * Since we stretch with object-fill, these percentages
 * map directly to viewport percentages.
 */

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

    if (dest) {
      L.circleMarker([dest.lat, dest.lng], {
        radius: 12,
        color: ORANGE,
        weight: 0,
        fillColor: ORANGE,
        fillOpacity: 0.25,
      }).addTo(layer);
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

  /*
   * Position: center of the HUD ring in the png is at ~13.1% from left, ~76.7% from top.
   * The ring diameter is roughly 13vw (responsive).
   * We use transform: translate(-50%, -50%) to center the element on that point.
   */
  return (
    <div
      id="hud-minimap"
      className="fixed select-none rounded-full overflow-hidden"
      style={{
        zIndex: 15,
        left: "16.2%",
        top: "80.5%",
        width: "min(14.5vw, 185px)",
        height: "min(14.5vw, 185px)",
        transform: "translate(-50%, -50%)",
        border: "2.5px solid rgba(18, 97, 167, 1)",
        boxShadow:
          "0 0 0 1px rgba(165, 243, 252, 0.95), 0 0 0 3px rgba(8, 47, 73, 0.8), 0 0 18px rgba(34, 211, 238, 0.42), 0 0 36px rgba(14, 165, 233, 0.2), inset 1px 1px 2px rgba(207, 250, 254, 0.65), inset -3px -3px 5px rgba(8, 47, 73, 0.9)",
      }}
    >
      {/* Circular Mask for Map Tiles */}
      <div className="absolute inset-0 rounded-full overflow-hidden">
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
      <div
        ref={compassRingRef}
        className="absolute inset-0 pointer-events-none will-change-transform"
        style={{ zIndex: 2, transformOrigin: "center center" }}
      >
        <div className="absolute left-1/2 top-0.5 -translate-x-1/2 flex flex-col items-center">
          <div
            className="h-0 w-0"
            style={{
              borderLeft: "4px solid transparent",
              borderRight: "4px solid transparent",
              borderBottom: "6px solid #22d3ee",
              filter: "drop-shadow(0 0 4px rgba(34,211,238,0.9))",
            }}
          />
          <span
            className="text-[7px] font-black tracking-widest text-cyan-300"
            style={{ textShadow: "0 0 6px rgba(34,211,238,0.8)" }}
          >
            N
          </span>
        </div>

        {(["E", "S", "W"] as const).map((dir, i) => {
          const angle = (i + 1) * 90;
          return (
            <div
              key={dir}
              className="absolute"
              style={{
                top: "50%",
                left: "50%",
                transform: `rotate(${angle}deg) translateY(-45%) rotate(-${angle}deg)`,
                transformOrigin: "0 0",
                marginLeft: "-0.2rem",
                marginTop: "-0.4rem",
              }}
            >
              <span
                className="text-[8px] font-bold tracking-wider text-cyan-400/80"
                style={{ textShadow: "0 0 4px rgba(0,0,0,0.9)" }}
              >
                {dir}
              </span>
            </div>
          );
        })}
      </div>

      {/* Center player chevron */}
      <div
        className="pointer-events-none absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2"
        style={{ zIndex: 10 }}
      >
        <svg
          width="26"
          height="26"
          viewBox="0 0 24 24"
          style={{
            filter:
              "drop-shadow(0 0 8px rgba(34,211,238,0.9)) drop-shadow(0 0 16px rgba(34,211,238,0.4))",
          }}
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
    </div>
  );
}
