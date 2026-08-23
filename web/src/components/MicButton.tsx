"use client";

import { useStore } from "@/lib/store";

/**
 * Floating mic button for mobile (no keyboard).
 * Dispatches the same spacebar press/release events that VoiceController listens to.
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
      className={`fixed bottom-6 right-4 z-30 flex h-14 w-14 items-center justify-center rounded-full border-2 transition-all duration-200 md:bottom-8 md:right-8 ${
        listening
          ? "mic-pulse border-red-400/60 bg-red-500/30 shadow-[0_0_20px_rgba(239,68,68,0.4)]"
          : "border-cyan-400/30 bg-black/60 shadow-[0_0_20px_rgba(34,211,238,0.15)] backdrop-blur-md hover:border-cyan-400/50 hover:bg-cyan-500/10"
      }`}
      style={{ zIndex: 28 }}
      aria-label={listening ? "Stop listening" : "Hold to talk"}
    >
      {listening ? (
        /* Animated sound waves */
        <div className="flex items-center gap-[3px]">
          {[0, 1, 2, 3, 4].map((i) => (
            <div
              key={i}
              className="w-[3px] rounded-full bg-red-300"
              style={{
                height: `${10 + Math.random() * 14}px`,
                animation: `hud-mic-bar ${0.4 + i * 0.1}s ease-in-out infinite alternate`,
                animationDelay: `${i * 0.08}s`,
              }}
            />
          ))}
        </div>
      ) : (
        /* Mic icon */
        <svg
          width="22"
          height="22"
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
