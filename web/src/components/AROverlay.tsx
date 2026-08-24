"use client";

export default function AROverlay() {
  return (
    <div
      className="pointer-events-none fixed inset-0 select-none"
      style={{ zIndex: 5, width: "100%", height: "100%" }}
    >
      {/* 
        object-fill stretches the HUD image to exactly fill the viewport,
        regardless of its native aspect ratio. This ensures the frame 
        hits all 4 corners on any screen size and in fullscreen mode.
      */}
      <img
        src="/hud.png"
        alt=""
        style={{
          display: "block",
          width: "100%",
          height: "100%",
          objectFit: "fill",
          opacity: 0.92,
        }}
      />
    </div>
  );
}
