"use client";

import { useEffect, useRef } from "react";
import { useStore } from "@/lib/store";

export default function CameraFeed() {
  const videoRef = useRef<HTMLVideoElement>(null);
  const setCameraError = useStore((s) => s.setCameraError);
  const cameraError = useStore((s) => s.cameraError);

  useEffect(() => {
    let stream: MediaStream | null = null;
    let cancelled = false;

    async function start() {
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          video: {
            facingMode: "environment",
            width: { ideal: 1920 },
            height: { ideal: 1080 },
          },
          audio: false,
        });
        if (cancelled) {
          stream.getTracks().forEach((t) => t.stop());
          return;
        }
        const video = videoRef.current;
        if (video) {
          video.srcObject = stream;
          await video.play().catch(() => {});
        }
      } catch (err) {
        if (!cancelled) {
          setCameraError(
            err instanceof Error
              ? err.message
              : "Camera access failed"
          );
        }
      }
    }

    start();

    return () => {
      cancelled = true;
      stream?.getTracks().forEach((t) => t.stop());
    };
  }, [setCameraError]);

  return (
    <>
      <video
        ref={videoRef}
        className="fixed inset-0 h-full w-full object-cover"
        style={{ zIndex: 0 }}
        autoPlay
        muted
        playsInline
      />

      {/* Grid background fallback when no camera */}
      {cameraError && (
        <div
          className="fixed inset-0"
          style={{
            zIndex: 0,
            background: `
              radial-gradient(ellipse at center, rgba(15,23,42,1) 0%, rgba(0,0,0,1) 100%)
            `,
          }}
        >
          {/* Animated grid */}
          <div
            className="absolute inset-0 opacity-20"
            style={{
              backgroundImage: `
                linear-gradient(rgba(34,211,238,0.15) 1px, transparent 1px),
                linear-gradient(90deg, rgba(34,211,238,0.15) 1px, transparent 1px)
              `,
              backgroundSize: "40px 40px",
              animation: "hud-grid-drift 20s linear infinite",
            }}
          />
          {/* Info overlay */}
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-4">
            <div className="rounded-xl border border-cyan-400/15 bg-black/40 px-8 py-6 text-center backdrop-blur-sm">
              <p className="text-sm font-bold uppercase tracking-[0.2em] text-cyan-300/70 hud-readout">
                Camera offline
              </p>
              <p className="mt-2 max-w-sm text-xs text-white/40">
                {cameraError}. Grant camera permission and reload, or continue with map-only mode.
                The app must run on localhost or HTTPS.
              </p>
              <button
                onClick={() => window.location.reload()}
                className="mt-4 rounded-lg border border-cyan-400/30 bg-cyan-500/15 px-5 py-2 text-xs font-bold uppercase tracking-widest text-cyan-200 transition hover:bg-cyan-500/25"
              >
                Retry
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
