"use client";

import { create } from "zustand";
import type { Intent, PlaceResult, RouteData } from "./types";
import { formatDuration } from "./geo";

function speak(text: string) {
  try {
    const u = new SpeechSynthesisUtterance(text);
    u.rate = 1.05;
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(u);
  } catch {
    /* speech synthesis unavailable */
  }
}

export type HeadingSource = "gps" | "compass" | "manual" | "route";

interface AppState {
  position: { lat: number; lng: number } | null;
  positionAccuracy: number;
  heading: number;
  headingSource: HeadingSource;
  route: RouteData | null;
  selectedPlace: PlaceResult | null;
  searchResults: PlaceResult[];
  panelOpen: boolean;
  listening: boolean;
  transcript: string;
  pendingIntent: Intent | null;
  statusMessage: string;
  cameraError: string | null;
  recenterNonce: number;
  lastCompassAt: number;
  lastGpsAt: number;
  sensorServerUrl: string;
  sensorServerConnected: boolean;
  sensorOrientationOffset: number;
  discoveredServers: Array<{ ip: string; port: number }>;
  scanningServers: boolean;

  setPosition: (lat: number, lng: number, accuracy?: number) => void;
  setHeading: (deg: number, source: HeadingSource) => void;
  nudgeHeading: (delta: number) => void;
  setRoute: (route: RouteData | null) => void;
  setSelectedPlace: (place: PlaceResult | null) => void;
  setSearchResults: (results: PlaceResult[]) => void;
  togglePanel: () => void;
  setListening: (v: boolean) => void;
  setTranscript: (t: string) => void;
  setPendingIntent: (intent: Intent | null) => void;
  setStatusMessage: (msg: string) => void;
  setCameraError: (err: string | null) => void;
  requestRecenter: () => void;
  setSensorServerUrl: (url: string) => void;
  setSensorServerConnected: (v: boolean) => void;
  setSensorOrientationOffset: (offset: number) => void;
  setDiscoveredServers: (devices: Array<{ ip: string; port: number }>) => void;
  setScanningServers: (v: boolean) => void;
  executeIntent: (intent: Intent, exact?: PlaceResult) => Promise<void>;
}

export const useStore = create<AppState>((set, get) => ({
  position: null,
  positionAccuracy: 0,
  heading: 0,
  headingSource: "gps",
  route: null,
  selectedPlace: null,
  searchResults: [],
  panelOpen: true,
  listening: false,
  transcript: "",
  pendingIntent: null,
  statusMessage: "",
  cameraError: null,
  recenterNonce: 0,
  lastCompassAt: 0,
  lastGpsAt: 0,
  sensorServerUrl: "",
  sensorServerConnected: false,
  sensorOrientationOffset: 90,
  discoveredServers: [],
  scanningServers: false,

  setPosition: (lat, lng, accuracy = 0) =>
    set({ position: { lat, lng }, positionAccuracy: accuracy }),
  setHeading: (deg, source) => {
    const now = Date.now();
    if (source === "compass") set({ lastCompassAt: now });
    if (source === "gps") set({ lastGpsAt: now });
    if (source === "gps" && now - get().lastCompassAt < 8000) return;
    set({ heading: ((deg % 360) + 360) % 360, headingSource: source });
  },
  nudgeHeading: (delta) =>
    set((s) => ({
      heading: (((s.heading + delta) % 360) + 360) % 360,
      headingSource: "manual",
    })),
  setRoute: (route) => set({ route }),
  setSelectedPlace: (place) => set({ selectedPlace: place }),
  setSearchResults: (results) => set({ searchResults: results }),
  togglePanel: () => set((s) => ({ panelOpen: !s.panelOpen })),
  setListening: (v) => set({ listening: v }),
  setTranscript: (t) => set({ transcript: t }),
  setPendingIntent: (intent) =>
    set({
      pendingIntent: intent,
      statusMessage: intent?.reply ?? "",
    }),
  setStatusMessage: (msg) => set({ statusMessage: msg }),
  setCameraError: (err) => set({ cameraError: err }),
  requestRecenter: () =>
    set((s) => ({ recenterNonce: s.recenterNonce + 1 })),
  setSensorServerUrl: (url) => {
    try { localStorage.setItem("sensorServerUrl", url); } catch {}
    set({ sensorServerUrl: url });
  },
  setSensorServerConnected: (connected) => set({ sensorServerConnected: connected }),
  setSensorOrientationOffset: (offset) => set({ sensorOrientationOffset: offset }),
  setDiscoveredServers: (devices) => set({ discoveredServers: devices }),
  setScanningServers: (v) => set({ scanningServers: v }),

  executeIntent: async (intent, exact) => {
    const store = get();

    if (intent.action === "cancel") {
      set({ route: null, selectedPlace: null, statusMessage: "" });
      return;
    }
    if (intent.action === "recenter") {
      store.requestRecenter();
      set({ statusMessage: "Recentered." });
      return;
    }

    let pos = store.position;
    if (!pos) {
      try {
        const ipRes = await fetch("/api/geo-ip");
        if (ipRes.ok) {
          pos = (await ipRes.json()) as { lat: number; lng: number };
          set({ position: pos });
        }
      } catch {
        /* keep null */
      }
    }
    if (!pos) {
      set({
        statusMessage:
          "No location available — enable GPS or check your connection.",
      });
      return;
    }

    try {
      let target: PlaceResult;

      if (exact?.location) {
        target = exact;
      } else {
        const query = intent.query?.trim();
        if (!query) return;

        const params = new URLSearchParams({ q: query });
        if (intent.placeId) params.set("place_id", intent.placeId);
        params.set("lat", String(pos.lat));
        params.set("lng", String(pos.lng));
        const res = await fetch(`/api/places?${params}`);
        if (!res.ok) throw new Error(`places ${res.status}`);
        const places: PlaceResult[] = await res.json();

        if (!places.length) {
          set({ statusMessage: `No results for “${query}”.` });
          return;
        }
        target = places[0];
      }

if (intent.action === "search") {
      set({
        selectedPlace: target,
        route: null,
        statusMessage: `Found ${target.name}, ${target.address}.`,
      });
      return;
    }

    if (intent.action === "eta") {
      const query = intent.query?.trim();
      if (!query) return;
      // Search for the place using the query and user location
      const params = new URLSearchParams({ q: query });
      if (intent.placeId) params.set("place_id", intent.placeId);
      params.set("lat", String(pos.lat));
      params.set("lng", String(pos.lng));
      const res = await fetch(`/api/places?${params}`);
      if (!res.ok) throw new Error(`places ${res.status}`);
      const places: PlaceResult[] = await res.json();
      if (!places.length) {
        set({ statusMessage: `No results for “${query}”.` });
        return;
      }
      // Use the nearest place
      const place = places[0];
      const dirParams = new URLSearchParams({
        origin: `${pos.lat},${pos.lng}`,
        destination: `${place.location.lat},${place.location.lng}`,
        dest_name: place.name,
      });
      const dirRes = await fetch(`/api/directions?${dirParams}`);
      if (!dirRes.ok) throw new Error(`directions ${dirRes.status}`);
      const route = (await dirRes.json()) as RouteData;
      // Only display the ETA time, do NOT set route or selectedPlace
      const etaText = `ETA ${formatDuration(route.durationSeconds)}.`;
      set({ statusMessage: etaText });
      speak(etaText);
      return;
    }

    const dirParams = new URLSearchParams({
        origin: `${pos.lat},${pos.lng}`,
        destination: `${target.location.lat},${target.location.lng}`,
        dest_name: target.name,
      });
      const dirRes = await fetch(`/api/directions?${dirParams}`);
      if (!dirRes.ok) throw new Error(`directions ${dirRes.status}`);
      const route = (await dirRes.json()) as RouteData;

      set({
        selectedPlace: target,
        route,
        statusMessage: `Navigating to ${target.name}.`,
      });
      get().requestRecenter();
    } catch (err) {
      console.error(err);
      set({ statusMessage: "Routing failed. Check your connection." });
    }
  },
}));
