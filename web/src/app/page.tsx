"use client";

import { useEffect } from "react";
import dynamic from "next/dynamic";
import CameraFeed from "@/components/CameraFeed";
import AROverlay from "@/components/AROverlay";
import ARHeader from "@/components/ARHeader";
import ARArrowLayer from "@/components/ARArrowLayer";
import ControlPanel from "@/components/ControlPanel";
import VoiceController from "@/components/VoiceController";
import CompassGate from "@/components/CompassGate";
import HeadingSimulator from "@/components/HeadingSimulator";
import RouteProgressor from "@/components/RouteProgressor";
import HUDReadout from "@/components/HUDReadout";
import MicButton from "@/components/MicButton";
import { useGeolocation } from "@/hooks/useGeolocation";

const MinimapHUD = dynamic(() => import("@/components/MinimapHUD"), {
  ssr: false,
});

export default function Home() {
  useGeolocation();

  useEffect(() => {
    // Supported installed/mobile browsers lock the device; CSS preserves the
    // landscape HUD viewport when the browser cannot grant the lock.
    const orientation = screen.orientation as ScreenOrientation & {
      lock?: (mode: "landscape") => Promise<void>;
    };
    const lock = orientation?.lock;
    if (lock) void lock.call(orientation, "landscape").catch(() => {});
  }, []);

  return (
    <main className="hud-stage hud-scanlines hud-vignette overflow-hidden bg-black">
      <CameraFeed />
      <AROverlay />
      <ARHeader />
      <ARArrowLayer />
      <HUDReadout />
      <MinimapHUD />
      <ControlPanel />
      <MicButton />
      <VoiceController />
      <CompassGate />
      <HeadingSimulator />
      <RouteProgressor />
    </main>
  );
}
