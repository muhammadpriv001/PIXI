"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useStore } from "@/lib/store";
import type { PlaceResult } from "@/lib/types";
import { formatDistance, formatDuration } from "@/lib/geo";

export default function ControlPanel() {
  const panelOpen = useStore((s) => s.panelOpen);
  const togglePanel = useStore((s) => s.togglePanel);
  const searchResults = useStore((s) => s.searchResults);
  const setSearchResults = useStore((s) => s.setSearchResults);
  const selectedPlace = useStore((s) => s.selectedPlace);
  const route = useStore((s) => s.route);
  const listening = useStore((s) => s.listening);
  const transcript = useStore((s) => s.transcript);
  const statusMessage = useStore((s) => s.statusMessage);
  const pendingIntent = useStore((s) => s.pendingIntent);

  const [query, setQuery] = useState("");
  const [searching, setSearching] = useState(false);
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

  const startNavigation = useCallback(async (place: PlaceResult) => {
    setQuery("");
    setSearchResults([]);
    await useStore.getState().executeIntent(
      { action: "navigate", query: place.name },
      place
    );
  }, [setSearchResults]);

  return (
    <>
      {/* Top action buttons */}
      <div className="fixed left-4 top-4 flex gap-2" style={{ zIndex: 30 }}>
        <button
          onClick={togglePanel}
          className="flex h-10 w-10 items-center justify-center rounded-lg border border-cyan-400/20 bg-black/60 text-sm font-bold tracking-wider text-cyan-300/80 backdrop-blur-md transition-all hover:border-cyan-400/40 hover:bg-cyan-500/10 hover:text-cyan-200"
          title="Toggle Navigation Menu"
        >
          {panelOpen ? "◀" : "☰"}
        </button>
        <button
          onClick={() => {
            if (!document.fullscreenElement) {
              document.documentElement.requestFullscreen().catch(() => {});
            } else {
              document.exitFullscreen().catch(() => {});
            }
          }}
          className="flex h-10 px-3 items-center justify-center rounded-lg border border-cyan-400/20 bg-black/60 text-[11px] font-bold tracking-wider text-cyan-300/80 backdrop-blur-md transition-all hover:border-cyan-400/40 hover:bg-cyan-500/10 hover:text-cyan-200"
          title="Toggle Fullscreen Immersive Mode"
        >
          ⛶ FULLSCREEN
        </button>
      </div>

      {/* Side panel */}
      <aside
        className={`fixed left-0 top-0 h-[calc(100dvh-min(38vh,320px)-36px)] w-[340px] max-w-[85vw] transition-transform duration-300 ${
          panelOpen ? "translate-x-0" : "-translate-x-full"
        }`}
        style={{ zIndex: 25 }}
      >
        {/* Glass background */}
        <div className="pointer-events-none absolute inset-0 hud-glass" />
        <div
          className="pointer-events-none absolute inset-0"
          style={{
            maskImage:
              "linear-gradient(to bottom, black 78%, transparent 100%)",
            WebkitMaskImage:
              "linear-gradient(to bottom, black 78%, transparent 100%)",
          }}
        />

        <div className="relative flex h-full min-h-0 flex-col gap-4 p-5 pt-16 text-white overflow-y-auto">
          {/* Header */}
          <header>
            <h1 className="text-xl font-black tracking-[0.3em] hud-readout">
              <span className="bg-gradient-to-r from-cyan-300 via-sky-400 to-cyan-500 bg-clip-text text-transparent">
                AR NAV
              </span>
            </h1>
            <p className="mt-1 text-[10px] font-medium uppercase tracking-[0.2em] text-cyan-400/40">
              Futuristic HUD Navigation
            </p>
          </header>

          {/* Keyboard hints */}
          <div className="flex flex-wrap gap-1.5">
            <Hint k="SPACE" label="hold to talk" />
            <Hint k="↵" label="confirm" />
            <Hint k="ESC" label="cancel" />
            <Hint k="← →" label="heading" />
          </div>

          {/* Search */}
          <section className="flex flex-col space-y-2 shrink-0">
            <label className="text-[10px] font-bold uppercase tracking-[0.2em] text-cyan-400/50">
              Search
            </label>
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search a place or address…"
              className="w-full shrink-0 rounded-lg border border-cyan-400/15 bg-white/5 px-3 py-2.5 text-sm text-white placeholder:text-white/25 focus:border-cyan-400/50 focus:bg-cyan-500/5 focus:outline-none focus:shadow-[0_0_12px_rgba(34,211,238,0.15)] transition-all"
            />
            {searching && (
              <p className="shrink-0 text-xs text-cyan-300/70 hud-readout">
                ■ Searching…
              </p>
            )}
            {searchResults.length > 0 && (
              <div className="flex-1 shrink-0 space-y-1.5 rounded-lg">
                {searchResults.map((r) => (
                  <button
                    key={r.id}
                    onClick={() => void startNavigation(r)}
                    className="block w-full rounded-lg border border-cyan-400/10 bg-white/[0.03] px-3 py-2.5 text-left transition-all active:scale-[0.98] hover:border-cyan-400/30 hover:bg-cyan-500/10 hover:shadow-[0_0_12px_rgba(34,211,238,0.1)]"
                  >
                    <p className="truncate text-sm font-medium text-white/90">
                      {r.name}
                    </p>
                    <p className="truncate text-xs text-white/35">{r.address}</p>
                  </button>
                ))}
              </div>
            )}
          </section>

          {/* Active route card */}
          {route && (
            <section className="shrink-0 rounded-xl border border-cyan-400/25 bg-cyan-500/10 p-4 shadow-[inset_0_0_20px_rgba(34,211,238,0.05)]">
              <p className="text-[10px] font-bold uppercase tracking-[0.2em] text-cyan-300/80">
                ▸ Navigating to
              </p>
              <p className="mt-1.5 truncate text-sm font-semibold text-white">
                {route.destinationName}
              </p>
              <div className="mt-3 flex items-end justify-between">
                <div>
                  <p className="text-2xl font-black leading-none text-cyan-200 hud-readout">
                    {formatDuration(route.durationSeconds)}
                  </p>
                  <p className="mt-0.5 text-xs text-cyan-300/50 hud-readout">
                    {formatDistance(route.distanceMeters)}
                  </p>
                </div>
                <button
                  onClick={() =>
                    useStore.setState({ route: null, statusMessage: "" })
                  }
                  className="rounded-lg border border-red-400/30 bg-red-500/15 px-3 py-1.5 text-xs font-bold text-red-300 transition hover:bg-red-500/25 hover:border-red-400/50"
                >
                  END
                </button>
              </div>
            </section>
          )}

          {/* Selected place (no route) */}
          {!route && selectedPlace && (
            <section className="shrink-0 rounded-xl border border-cyan-400/15 bg-white/[0.03] p-4">
              <p className="text-[10px] font-bold uppercase tracking-[0.2em] text-cyan-400/50">
                Selected
              </p>
              <p className="mt-1.5 truncate text-sm font-semibold text-white">
                {selectedPlace.name}
              </p>
              <p className="truncate text-xs text-white/35">
                {selectedPlace.address}
              </p>
              <button
                onClick={() => void startNavigation(selectedPlace)}
                className="mt-3 w-full rounded-lg bg-gradient-to-r from-cyan-500/80 to-sky-500/80 py-2 text-sm font-bold text-black transition hover:from-cyan-400 hover:to-sky-400 shadow-[0_0_16px_rgba(34,211,238,0.2)]"
              >
                ▸ Navigate
              </button>
            </section>
          )}

          {/* Voice status */}
          <section className="mt-auto min-h-[90px] shrink-0 rounded-xl border border-cyan-400/10 bg-cyan-500/5 p-4">
            <div className="flex items-center gap-2">
              <span
                className={`h-2.5 w-2.5 rounded-full transition-all ${
                  listening
                    ? "animate-pulse bg-red-400 shadow-[0_0_12px_rgba(248,113,113,0.9)]"
                    : "bg-cyan-400/20"
                }`}
              />
              <p className="text-[10px] font-bold uppercase tracking-[0.2em] text-cyan-400/50">
                {listening ? "● Listening…" : "Voice idle"}
              </p>
            </div>
            {transcript && (
              <p className="mt-2 text-sm italic text-white/60">
                &ldquo;{transcript}&rdquo;
              </p>
            )}

            {/* Sensor Server config */}
            <div className="mt-3 border-t border-cyan-400/10 pt-2.5">
              <div className="flex items-center justify-between">
                <p className="text-[10px] font-bold uppercase tracking-[0.2em] text-cyan-400/50">
                  Sensor Server (WS)
                </p>
                <span
                  className={`text-[9px] font-bold uppercase tracking-wider ${
                    useStore((s) => s.sensorServerConnected)
                      ? "text-emerald-400"
                      : "text-white/30"
                  }`}
                >
                  {useStore((s) => s.sensorServerConnected)
                    ? "● CONNECTED"
                    : "○ DISCONNECTED"}
                </span>
              </div>
              <input
                type="text"
                value={useStore((s) => s.sensorServerUrl)}
                onChange={(e) =>
                  useStore.getState().setSensorServerUrl(e.target.value)
                }
                placeholder="ws://192.168.100.81:8080"
                className="mt-1.5 w-full rounded-md border border-cyan-400/20 bg-black/40 px-2.5 py-1.5 text-xs text-cyan-100 placeholder-cyan-400/30 focus:border-cyan-400 focus:outline-none"
              />

              {/* Phone Mount Orientation Selector */}
              <div className="mt-2.5 flex items-center justify-between">
                <p className="text-[10px] font-bold uppercase tracking-[0.15em] text-cyan-400/50">
                  Mount Mode
                </p>
                <div className="flex gap-1">
                  {[
                    { label: "📱 Portrait (0°)", value: 0 },
                    { label: "🔄 Land R (90°)", value: 90 },
                    { label: "🔄 Land L (270°)", value: 270 },
                  ].map((opt) => (
                    <button
                      key={opt.value}
                      onClick={() =>
                        useStore.getState().setSensorOrientationOffset(opt.value)
                      }
                      className={`rounded px-2 py-0.5 text-[10px] font-bold transition ${
                        useStore((s) => s.sensorOrientationOffset) === opt.value
                          ? "border border-cyan-400/50 bg-cyan-500/20 text-cyan-200"
                          : "border border-cyan-400/10 bg-black/30 text-white/40 hover:text-white/70"
                      }`}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {pendingIntent && pendingIntent.query && (
              <div className="mt-3 rounded-lg border border-amber-400/30 bg-amber-400/10 p-3">
                <p className="text-sm font-medium text-white/90">
                  {pendingIntent.action === "navigate" ? "▸ Navigate" : "▸ Search"}{" "}
                  → {pendingIntent.query}?
                </p>
                <p className="mt-1 text-[10px] text-white/40 hud-readout">
                  Enter to confirm · Esc to cancel
                </p>
                <div className="mt-2 flex gap-2">
                  <button
                    onClick={() => {
                      const intent = pendingIntent;
                      useStore.getState().setPendingIntent(null);
                      if (intent)
                        void useStore.getState().executeIntent(intent);
                    }}
                    className="flex-1 rounded bg-emerald-500/70 py-1.5 text-xs font-bold text-black hover:bg-emerald-400 transition"
                  >
                    Confirm
                  </button>
                  <button
                    onClick={() => {
                      useStore.getState().setPendingIntent(null);
                      useStore.getState().setStatusMessage("Cancelled.");
                    }}
                    className="flex-1 rounded bg-white/10 py-1.5 text-xs font-semibold hover:bg-white/20 transition"
                  >
                    Cancel
                  </button>
                </div>
              </div>
            )}
          </section>
        </div>
      </aside>
    </>
  );
}

function Hint({ k, label }: { k: string; label: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 rounded-md border border-cyan-400/15 bg-cyan-500/5 px-2 py-1 text-[10px]">
      <kbd className="font-bold tracking-wider text-cyan-300/80 hud-readout">
        {k}
      </kbd>
      <span className="text-white/35">{label}</span>
    </span>
  );
}
