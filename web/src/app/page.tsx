"use client";

import dynamic from "next/dynamic";
import CameraFeed from "@/components/CameraFeed";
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

  return (
    <main className="hud-scanlines hud-vignette h-dvh w-screen overflow-hidden bg-black">
      <CameraFeed />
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
