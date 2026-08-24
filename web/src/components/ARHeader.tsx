"use client";

import { useStore } from "@/lib/store";

export default function ARHeader() {
  const panelOpen = useStore((s) => s.panelOpen);
  const togglePanel = useStore((s) => s.togglePanel);

  /*
   * Position inside the HUD top-left trapezoid box.
   * The top-left box in the HUD png spans roughly:
     *   left: 0.5% to 22%, top: 5% to 18%
     * Place the logo/text slightly inset at left:2.25%, top:9%.
   */
  return (
    <div
        className="hud-header fixed flex items-center gap-2 px-2 py-1.5 select-none"
       style={{
         zIndex: 30,
         left: "2.25%",
         top: "9%",
         transform: "rotate(4deg) scaleX(1.55) scaleY(1.15)",
         transformOrigin: "top left",
       }}
     >
       {/* AR-Map Reticle Logo Badge */}
       <div className="relative flex h-7 w-7 items-center justify-center rounded-lg border border-cyan-400/60 bg-cyan-500/10 shadow-[0_0_10px_rgba(34,211,238,0.4)]">
         <svg
           viewBox="0 0 24 24"
           className="h-4 w-4 text-cyan-300 animate-pulse"
           fill="none"
           stroke="currentColor"
           strokeWidth="1.8"
         >
           <circle cx="12" cy="12" r="9" strokeOpacity="0.5" strokeDasharray="3 2" />
           <path d="M12 3v3M12 18v3M3 12h3M18 12h3" strokeOpacity="0.8" />
           <path d="M12 7l4 8-4-2-4 2z" fill="currentColor" fillOpacity="0.8" />
         </svg>
       </div>

       {/* Brand Title & Themed Subtext — no background, just text shadow */}
       <div className="flex flex-col">
           <div className="flex items-center gap-1.5">
             <span className="text-sm font-black tracking-[0.2em] hud-readout text-cyan-300">
               AR-MAP
             </span>
             <span className="rounded border border-cyan-400/40 bg-cyan-500/20 px-1 py-px text-[7.5px] font-bold tracking-widest text-cyan-200 hud-readout">
               NAV
             </span>
           </div>
           <span className="text-[8px] font-medium tracking-[0.16em] uppercase text-cyan-400/80 hud-readout">
             CYBER HUD // ACTIVE
           </span>
       </div>

       {/* Quick Action Toggles */}
       <div className="ml-2 flex items-center gap-1 border-l border-cyan-400/35 pl-2">
         <button
           onClick={togglePanel}
           className="flex h-6 w-6 items-center justify-center rounded border border-cyan-400/40 bg-black/40 text-[10px] font-bold text-cyan-300 transition-all hover:border-cyan-400 hover:bg-cyan-500/20 hover:text-cyan-100 shadow-[0_0_6px_rgba(34,211,238,0.3)]"
           title="Toggle Navigation Menu"
         >
           {panelOpen ? "✕" : "☰"}
         </button>
         <button
          onClick={() => {
            if (!document.fullscreenElement) {
              document.documentElement.requestFullscreen().catch(() => {});
            } else {
              document.exitFullscreen().catch(() => {});
            }
          }}
           className="flex h-6 px-1.5 items-center justify-center rounded border border-cyan-400/40 bg-black/40 text-[9px] font-bold tracking-wider text-cyan-300 transition-all hover:border-cyan-400 hover:bg-cyan-500/20 hover:text-cyan-100 shadow-[0_0_6px_rgba(34,211,238,0.3)]"
           title="Toggle Fullscreen Immersive Mode"
         >
           ⛶
         </button>
       </div>
    </div>
  );
}
