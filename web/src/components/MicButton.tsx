"use client";

import { useStore } from "@/lib/store";

/**
 * Floating mic button positioned at the HUD chin — 
 * bottom center, just above the lower HUD border frame.
 */
export default function MicButton() {
  const listening = useStore((s) => s.listening);

  const fire = (type: "keydown" | "keyup") => {
    window.dispatchEvent(
      new KeyboardEvent(type, { code: "Space", bubbles: true })
    );
  };

  return (
    <button
      onPointerDown={() => fire("keydown")}
      onPointerUp={() => fire("keyup")}
      onPointerCancel={() => fire("keyup")}
      className={`hud-mic-button fixed left-1/2 -translate-x-1/2 flex h-11 w-11 items-center justify-center rounded-full border-2 transition-all duration-200 select-none ${
        listening
          ? "mic-pulse border-red-400/80 bg-red-500/40 shadow-[0_0_20px_rgba(239,68,68,0.6)]"
          : "border-cyan-400/50 bg-black/70 shadow-[0_0_20px_rgba(34,211,238,0.3)] backdrop-blur-md hover:border-cyan-400 hover:bg-cyan-500/20"
      }`}
      style={{ zIndex: 30, bottom: "7%" }}
      aria-label={listening ? "Stop listening" : "Hold to talk"}
    >
      {listening ? (
        <div className="flex items-center gap-[2px]">
          {[0, 1, 2, 3, 4].map((i) => (
            <div
              key={i}
              className="w-[2.5px] rounded-full bg-red-300"
              style={{
                height: `${8 + Math.random() * 12}px`,
                animation: `hud-mic-bar ${0.4 + i * 0.1}s ease-in-out infinite alternate`,
                animationDelay: `${i * 0.08}s`,
              }}
            />
          ))}
        </div>
      ) : (
        <svg
          width="18"
          height="18"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
          className="text-cyan-300"
        >
          <rect x="9" y="1" width="6" height="12" rx="3" />
          <path d="M5 10a7 7 0 0 0 14 0" />
          <line x1="12" y1="17" x2="12" y2="22" />
          <line x1="8" y1="22" x2="16" y2="22" />
        </svg>
      )}
    </button>
  );
}
