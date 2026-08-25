"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { useStore } from "@/lib/store";
import type { PlaceResult } from "@/lib/types";
import { formatDistance, formatDuration } from "@/lib/geo";

export default function ControlPanel() {
  const panelOpen = useStore((s) => s.panelOpen);
  const searchResults = useStore((s) => s.searchResults);
  const setSearchResults = useStore((s) => s.setSearchResults);
  const selectedPlace = useStore((s) => s.selectedPlace);
  const route = useStore((s) => s.route);
  const listening = useStore((s) => s.listening);
  const transcript = useStore((s) => s.transcript);
  const pendingIntent = useStore((s) => s.pendingIntent);
  const sensorServerConnected = useStore((s) => s.sensorServerConnected);
  const sensorServerUrl = useStore((s) => s.sensorServerUrl);
  const sensorOrientationOffset = useStore((s) => s.sensorOrientationOffset);
  const discoveredServers = useStore((s) => s.discoveredServers);
  const scanningServers = useStore((s) => s.scanningServers);

  const [query, setQuery] = useState("");
  const [searching, setSearching] = useState(false);
  const [deviceDropdownOpen, setDeviceDropdownOpen] = useState(false);
  const [customUrlMode, setCustomUrlMode] = useState(false);
  const [customUrl, setCustomUrl] = useState("");
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const runSearch = useCallback(
    async (q: string) => {
      if (q.trim().length < 2) {
        setSearchResults([]);
        return;
      }
      setSearching(true);
      try {
        const params = new URLSearchParams({ q });
        const pos = useStore.getState().position;
        if (pos) {
          params.set("lat", String(pos.lat));
          params.set("lng", String(pos.lng));
        }
        const res = await fetch(`/api/places?${params}`);
        const data = await res.json();
        setSearchResults(Array.isArray(data) ? data : []);
      } catch {
        setSearchResults([]);
      } finally {
        setSearching(false);
      }
    },
    [setSearchResults]
  );

  useEffect(() => {
    if (debounceRef.current) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(() => runSearch(query), 350);
    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current);
    };
  }, [query, runSearch]);

  const scanForDevices = useCallback(async () => {
    useStore.getState().setScanningServers(true);
    try {
      const res = await fetch("/api/discover-servers");
      if (res.ok) {
        const data = await res.json();
        useStore.getState().setDiscoveredServers(data.devices ?? []);
      }
    } catch {
      useStore.getState().setDiscoveredServers([]);
    } finally {
      useStore.getState().setScanningServers(false);
    }
  }, []);

  const startNavigation = useCallback(
    async (place: PlaceResult) => {
      setQuery("");
      setSearchResults([]);
      await useStore.getState().executeIntent(
        { action: "navigate", query: place.name },
        place
      );
    },
    [setSearchResults]
  );

  /* 
   * The HUD right-side blue frame line runs from top-right corner 
   * down diagonally, creating a safe region for the panel.
   * Position the panel well inside that region:
    *   top: ~20% (below the top-right HUD box)
    *   right: ~3.5% (inset from the right HUD border)
    *   width: use vw-based sizing to stay responsive
   */
  return (
    <aside
       className={`hud-control-panel fixed transition-transform duration-300 select-none overflow-visible ${
        panelOpen ? "translate-x-0" : "translate-x-[calc(100%+60px)]"
      }`}
      style={{
        zIndex: 25,
         top: "23%",
         right: "1%",
         width: "min(20vw, 340px)",
         height: "fit-content",
         maxHeight: "64vh",
      }}
    >
      {/* Glass background – only this element gets the background panel */}
      <div className="absolute inset-0 rounded-2xl hud-glass overflow-hidden" />

      <div className="relative flex flex-col gap-2 p-2 text-white overflow-visible">
        {/* Header */}
        <header className="shrink-0 border-b border-cyan-400/20 pb-1">
          <h2 className="text-sm font-black tracking-[0.2em] hud-readout text-cyan-300">
            CONTROL PANEL
          </h2>
          <p className="text-[8px] font-medium uppercase tracking-[0.18em] text-cyan-400/60">
            Navigation & Device Settings
          </p>
        </header>

        {/* Keyboard hints */}
        <div className="shrink-0 flex flex-wrap gap-1">
          <Hint k="SPACE" label="talk" />
          <Hint icon={<ClapIcon />} label="clap ×2 talk" />
          <Hint k="↵" label="confirm" />
          <Hint k="ESC" label="cancel" />
          <Hint k="← →" label="heading" />
        </div>

        {/* Search Bar section with Left-Side Popout Dropdown */}
        <section className="shrink-0 relative flex flex-col space-y-1 overflow-visible">
          <label className="text-[8.5px] font-bold uppercase tracking-[0.18em] text-cyan-400/60">
            SEARCH DESTINATION
          </label>
          <div className="relative w-full overflow-visible">
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search place or address…"
              className="w-full rounded-lg border border-cyan-400/30 bg-black/60 px-2.5 py-1.5 text-[11px] text-cyan-100 placeholder:text-cyan-400/30 focus:border-cyan-400 focus:bg-cyan-500/10 focus:outline-none focus:shadow-[0_0_12px_rgba(34,211,238,0.25)] transition-all"
            />
            {searching && (
              <p className="mt-0.5 text-[9px] text-cyan-300/80 hud-readout">
                ■ Searching…
              </p>
            )}

            {/* Popout Search Dropdown to the LEFT */}
            {searchResults.length > 0 && (
              <div
                className="absolute top-0 max-h-[55vh] overflow-y-auto space-y-1 rounded-xl border border-cyan-400/40 bg-black/95 p-2.5 shadow-[0_0_35px_rgba(0,0,0,0.95)] backdrop-blur-xl z-50"
                style={{ right: "calc(100% + 8px)", width: "min(22vw, 310px)" }}
              >
                <div className="flex items-center justify-between border-b border-cyan-400/20 pb-1 mb-1">
                  <span className="text-[8px] font-bold uppercase tracking-widest text-cyan-300 hud-readout">
                    RESULTS ({searchResults.length})
                  </span>
                  <button
                    onClick={() => setSearchResults([])}
                    className="text-[10px] text-cyan-300/50 hover:text-white"
                  >
                    ✕
                  </button>
                </div>
                {searchResults.map((r) => (
                  <button
                    key={r.id}
                    onClick={() => void startNavigation(r)}
                    className="block w-full rounded-lg border border-cyan-400/20 bg-cyan-500/10 px-2 py-1.5 text-left transition-all hover:border-cyan-400/60 hover:bg-cyan-500/25 hover:shadow-[0_0_12px_rgba(34,211,238,0.3)]"
                  >
                    <p className="truncate text-[11px] font-semibold text-white">
                      {r.name}
                    </p>
                    <p className="truncate text-[9px] text-cyan-300/50">
                      {r.address}
                    </p>
                  </button>
                ))}
              </div>
            )}
          </div>
        </section>

        {/* Active route card */}
        {route && (
          <section className="shrink-0 rounded-xl border border-cyan-400/30 bg-cyan-500/10 p-2 shadow-[inset_0_0_15px_rgba(34,211,238,0.08)]">
            <p className="text-[8px] font-bold uppercase tracking-[0.18em] text-cyan-300">
              ▸ Active Route
            </p>
            <p className="truncate text-[11px] font-semibold text-white">
              {route.destinationName}
            </p>
            <div className="mt-1.5 flex items-end justify-between">
              <div>
                <p className="text-base font-black leading-none text-cyan-200 hud-readout">
                  {formatDuration(route.durationSeconds)}
                </p>
                <p className="text-[9px] text-cyan-300/60 hud-readout">
                  {formatDistance(route.distanceMeters)}
                </p>
              </div>
              <button
                onClick={() =>
                  useStore.setState({ route: null, statusMessage: "" })
                }
                className="rounded border border-red-400/40 bg-red-500/20 px-2 py-0.5 text-[9px] font-bold text-red-200 transition hover:bg-red-500/35 hover:border-red-400"
              >
                CANCEL
              </button>
            </div>
          </section>
        )}

        {/* Selected place (no route) */}
        {!route && selectedPlace && (
          <section className="shrink-0 rounded-xl border border-cyan-400/20 bg-white/[0.04] p-2">
            <p className="text-[8px] font-bold uppercase tracking-[0.18em] text-cyan-400/60">
              Selected Target
            </p>
            <p className="truncate text-[11px] font-semibold text-white">
              {selectedPlace.name}
            </p>
            <p className="truncate text-[9px] text-white/40">
              {selectedPlace.address}
            </p>
            <button
              onClick={() => void startNavigation(selectedPlace)}
              className="mt-1.5 w-full rounded-lg bg-gradient-to-r from-cyan-500 to-sky-500 py-1 text-[11px] font-bold text-black transition hover:from-cyan-400 hover:to-sky-400 shadow-[0_0_12px_rgba(34,211,238,0.3)]"
            >
              ▸ Start AR Guidance
            </button>
          </section>
        )}

        {/* Voice status & Sensor Server config — pushed to bottom */}
        <section className="shrink-0 rounded-xl border border-cyan-400/20 bg-cyan-500/5 p-2">
          <div className="flex items-center gap-1.5">
            <span
              className={`h-2 w-2 rounded-full transition-all ${
                listening
                  ? "animate-pulse bg-red-400 shadow-[0_0_10px_rgba(248,113,113,0.9)]"
                  : "bg-cyan-400/30"
              }`}
            />
            <p className="text-[8.5px] font-bold uppercase tracking-[0.18em] text-cyan-400/70">
              {listening ? "● Listening…" : "VOICE IDLE"}
            </p>
          </div>
          {transcript && (
            <p className="mt-0.5 text-[11px] italic text-cyan-100">
              &ldquo;{transcript}&rdquo;
            </p>
          )}

          {/* Sensor Server config */}
          <div className="mt-1.5 border-t border-cyan-400/15 pt-1">
            <div className="flex items-center justify-between">
              <p className="text-[8px] font-bold uppercase tracking-[0.18em] text-cyan-400/70">
                SENSOR SERVER
              </p>
              <span
                className={`text-[7.5px] font-bold uppercase tracking-wider ${
                  sensorServerConnected
                    ? "text-emerald-400"
                    : "text-white/40"
                }`}
              >
                {sensorServerConnected
                  ? "● LIVE"
                  : "○ OFF"}
              </span>
            </div>

            {/* Device selector row */}
            <div className="mt-0.5 flex items-center gap-1">
              <button
                onClick={() => setDeviceDropdownOpen((v) => !v)}
                className="flex min-w-0 flex-1 items-center gap-1 rounded border border-cyan-400/25 bg-black/60 px-2 py-0.5 text-left text-[10px] text-cyan-100 hover:border-cyan-400/40 transition"
              >
                <span className="truncate">
                  {customUrlMode
                    ? customUrl || "Enter URL..."
                    : sensorServerUrl
                      ? sensorServerUrl.replace(/^ws:\/\//, "")
                      : "No device selected"}
                </span>
                <svg
                  className={`ml-auto h-2.5 w-2.5 shrink-0 text-cyan-400/60 transition-transform ${
                    deviceDropdownOpen ? "rotate-180" : ""
                  }`}
                  viewBox="0 0 12 12"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                >
                  <path d="M2 4.5L6 8.5L10 4.5" />
                </svg>
              </button>
              <button
                onClick={() => void scanForDevices()}
                disabled={scanningServers}
                className="shrink-0 rounded border border-cyan-400/25 bg-black/60 px-1.5 py-0.5 text-[8px] font-bold uppercase tracking-wider text-cyan-400/70 hover:border-cyan-400/50 hover:text-cyan-300 disabled:opacity-40 transition"
              >
                {scanningServers ? "..." : "SCAN"}
              </button>
            </div>

            {/* Dropdown list */}
            {deviceDropdownOpen && (
              <div className="mt-1 max-h-32 overflow-y-auto rounded-lg border border-cyan-400/30 bg-black/90 backdrop-blur-md">
                {discoveredServers.length === 0 && !scanningServers && (
                  <p className="px-2 py-1.5 text-[9px] text-cyan-400/40">
                    No devices found. Tap SCAN.
                  </p>
                )}
                {scanningServers && (
                  <p className="px-2 py-1.5 text-[9px] text-cyan-300/60">
                    Scanning network...
                  </p>
                )}
                {discoveredServers.map((d) => {
                  const url = `ws://${d.ip}:${d.port}`;
                  const active = sensorServerUrl === url;
                  return (
                    <button
                      key={`${d.ip}:${d.port}`}
                      onClick={() => {
                        useStore.getState().setSensorServerUrl(url);
                        setCustomUrlMode(false);
                        setDeviceDropdownOpen(false);
                      }}
                      className={`flex w-full items-center gap-1.5 px-2 py-1 text-left transition hover:bg-cyan-500/15 ${
                        active ? "bg-cyan-500/10" : ""
                      }`}
                    >
                      <span
                        className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                          active ? "bg-emerald-400" : "bg-cyan-400/30"
                        }`}
                      />
                      <span className="text-[10px] text-cyan-100">
                        {d.ip}:{d.port}
                      </span>
                    </button>
                  );
                })}
                <button
                  onClick={() => {
                    setCustomUrlMode(true);
                    setDeviceDropdownOpen(false);
                  }}
                  className="flex w-full items-center gap-1.5 border-t border-cyan-400/15 px-2 py-1 text-left transition hover:bg-cyan-500/15"
                >
                  <span className="text-[10px] text-cyan-400/50">Custom URL...</span>
                </button>
              </div>
            )}

            {/* Custom URL input */}
            {customUrlMode && (
              <div className="mt-0.5 flex items-center gap-1">
                <input
                  type="text"
                  value={customUrl}
                  onChange={(e) => setCustomUrl(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && customUrl.trim()) {
                      let url = customUrl.trim();
                      if (!url.startsWith("ws://") && !url.startsWith("wss://")) {
                        url = `ws://${url}`;
                      }
                      useStore.getState().setSensorServerUrl(url);
                      setCustomUrlMode(false);
                    }
                  }}
                  placeholder="ws://192.168.100.81:8080"
                  className="w-full rounded border border-cyan-400/25 bg-black/60 px-2 py-0.5 text-[10px] text-cyan-100 placeholder-cyan-400/30 focus:border-cyan-400 focus:outline-none"
                />
                <button
                  onClick={() => setCustomUrlMode(false)}
                  className="shrink-0 text-[9px] text-cyan-400/50 hover:text-white"
                >
                  ✕
                </button>
              </div>
            )}

            {/* Mount Mode Selector */}
            <div className="mt-1 flex items-center justify-between">
              <p className="text-[8px] font-bold uppercase tracking-[0.15em] text-cyan-400/70">
                MOUNT
              </p>
              <div className="flex gap-0.5">
                {[
                  { label: "Port", value: 0 },
                  { label: "L-R", value: 90 },
                  { label: "L-L", value: 270 },
                ].map((opt) => (
                  <button
                    key={opt.value}
                    onClick={() =>
                      useStore.getState().setSensorOrientationOffset(opt.value)
                    }
                    className={`rounded px-1 py-0.5 text-[8px] font-bold transition ${
                      sensorOrientationOffset === opt.value
                        ? "border border-cyan-400/60 bg-cyan-500/30 text-cyan-100"
                        : "border border-cyan-400/15 bg-black/40 text-cyan-300/50 hover:text-cyan-100"
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>
          </div>

          {pendingIntent && pendingIntent.query && (
            <div className="mt-1.5 rounded-lg border border-amber-400/40 bg-amber-400/10 p-2">
              <p className="text-[10px] font-medium text-white">
                {pendingIntent.action === "navigate" ? "▸ Nav" : "▸ Search"}{" "}
                → {pendingIntent.query}?
              </p>
              <div className="mt-1 flex gap-1">
                <button
                  onClick={() => {
                    const intent = pendingIntent;
                    useStore.getState().setPendingIntent(null);
                    if (intent)
                      void useStore.getState().executeIntent(intent);
                  }}
                  className="flex-1 rounded bg-emerald-500/80 py-0.5 text-[9px] font-bold text-black hover:bg-emerald-400 transition"
                >
                  Confirm
                </button>
                <button
                  onClick={() => {
                    useStore.getState().setPendingIntent(null);
                    useStore.getState().setStatusMessage("Cancelled.");
                  }}
                  className="flex-1 rounded bg-white/10 py-0.5 text-[9px] font-semibold hover:bg-white/20 transition"
                >
                  Cancel
                </button>
              </div>
            </div>
          )}
        </section>
      </div>
    </aside>
  );
}

function Hint({ k, icon, label }: { k?: string; icon?: ReactNode; label: string }) {
  return (
    <span className="inline-flex items-center gap-0.5 rounded border border-cyan-400/20 bg-cyan-500/10 px-1 py-0.5 text-[8px]">
      {icon ?? (
        <kbd className="font-bold tracking-wider text-cyan-300 hud-readout">
          {k}
        </kbd>
      )}
      <span className="text-cyan-100/50">{label}</span>
    </span>
  );
}

function ClapIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      className="h-2.5 w-2.5 text-cyan-300"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
    >
      <circle cx="12" cy="12" r="1.4" fill="currentColor" stroke="none" />
      <path d="M8.2 8.2a5.4 5.4 0 0 0 0 7.6M15.8 8.2a5.4 5.4 0 0 1 0 7.6" />
      <path
        d="M5.4 5.4a9.3 9.3 0 0 0 0 13.2M18.6 5.4a9.3 9.3 0 0 1 0 13.2"
        strokeOpacity="0.55"
      />
    </svg>
  );
}
