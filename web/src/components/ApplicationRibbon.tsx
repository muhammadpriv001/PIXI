import React, { useEffect, useRef, useState } from 'react';

interface AppEntry {
  id: string;
  name: string;
  exe: string;
  icon: string;
}

interface ApplicationRibbonProps {
  /** Called when an app icon is clicked/activated */
  onAppClick: (appId: string, exe: string) => void;
}

/**
 * Vertical application ribbon attached to the top-left of the screen.
 * - Shows installed applications with their original icons
 * - Vertically scrollable if there are many apps
 * - Hidden scrollbars
 * - On hover: icon expands slightly and glows
 * - Each app has a unique ID for automation triggers
 */
export const ApplicationRibbon: React.FC<ApplicationRibbonProps> = ({
  onAppClick,
}) => {
  const [apps, setApps] = useState<AppEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const ribbonRef = useRef<HTMLDivElement>(null);

  // Fetch installed applications from the Electron main process via IPC
  useEffect(() => {
    async function fetchApps() {
      try {
        if ((window as any).pixiDesktop && (window as any).pixiDesktop.isElectron) {
          const ipc = (window as any).pixiDesktop;
          if (ipc.listInstalledApps) {
            const result: any = await ipc.listInstalledApps();
            if (Array.isArray(result)) {
              const formattedApps: AppEntry[] = result.map((app: any) => ({
                id: app.id || app.name.replace(/\s+/g, '_').toLowerCase() || 'app_' + Math.random().toString(36).substr(2, 9),
                name: app.name || 'Unknown Application',
                exe: app.exe || '',
                icon: app.icon || 'https://cdn-icons-png.flaticon.com/512/292/292655.png',
              }));
              setApps(formattedApps);
            }
          }
        }
        setLoading(false);
      } catch (err) {
        console.error('Failed to fetch applications via IPC:', err);
        // Fallback to generating some apps
        setApps(generateFallbackApps());
        setLoading(false);
      }
    }

    fetchApps();
  }, [onAppClick]);

  // Fallback apps if IPC fails
  const generateFallbackApps = (): AppEntry[] => [
    {
      id: 'calculator',
      name: 'Calculator',
      exe: 'calc',
      icon: 'data:image/svg+xml;base64,PHN2ZyB3aWR0aD0iMTI4IiBoZWlnaHQ9IjEyOiIgZmlsbD0iI2ZmZmZmZiIgdmlld0JveD0iMCAwIDEyOjEyIiBzdHJva2U9IiNkZGRkZGRkIiBmaWxsPSIjZmZmZmZmIiBncm91cD0iamF2YXNpYW4ub3JnIj48dGVybW1lbHJlYSByZWN0MCAvdGVybW1lbHJlLXdhbmRvcj4+PHJlY3QgeD0iMCIgLz48dGVybW1lbHJlYSByZWN0MyAvPjxyZWN0IHN0cm9rZT0iIzY5Y2ZkZiIgc3Ryb2tlLXdpZHRoPSIxMiIgaGVpZ2h0PSIxMiIgZmlsbD0iI2ZmZmZmZiIgc3Ryb2tlLWxpc3VhbD0bciciI+PHBhdGggZD0iTTIgMy4yNUwyIDIuNDh2LjM0Yy0uNjIgLjUgLjIgLjIgLjJIMFYzLjhjLjYyLjUgLjIgLjIgLjIgLjJ6IiBmaWxsPSIjZmZmZmZmIiBmaWxsLXJ1bGU9Im5vbmUiIGVsbG93aW5nPSJyZ2IgeDEgNSAxIDUgMiIvPjwvc3ZnPg==',
    },
    {
      id: 'notepad',
      name: 'Notepad',
      exe: 'notepad',
      icon: 'data:image/svg+xml;base64,PHN2ZyB3aWR0aD0iMTI4IiBoZWlnaHQ9IjEyOiIgZmlsbD0iI2ZmZmZmZiIgdmlld0JveD0iMCAwIDEyOjEyIiBzdHJva2U9IiNkZGRkZGRkIiBmaWxsPSIjZmZmZmZmIiBncm91cD0iamF2YXNpYW4ub3JnIj48dGVybW1lbHJlYSByZWN0MyAvPjxyZWN0IHN0cm9rZT0iIzY5Y2ZkZiIgc3Ryb2tlLXdpZHRoPSIxMiIgaGVpZ2h0PSIxMiIgZmlsbD0iI2ZmZmZmZiIgc3Ryb2tlLWxpc3VhbD0bciciI+PHBhdGggZD0iTTQgMy4yNUw0IDIuNDh2LjM0Yy0uNjIgLjUgLjIgLjIgLjJIMy44Yy0uNjIgLjUgLjIgLjIgLjJ2LjM0Yy0uNjIgLjUgLjIgLjIgLjJ6IiBmaWxsPSIjZmZmZmZmIiBmaWxsLXJ1bGU9Im5vbmUiIGVsbG93aW5nPSJyZ2IgeDEgNSAxIDUgMiIvPjwvc3ZnPg==',
    },
    {
      id: 'browser',
      name: 'Chrome',
      exe: 'chrome',
      icon: 'data:image/svg+xml;base64,PHN2ZyB3aWR0aD0iMTI4IiBoZWlnaHQ9IjEyOiIgZmlsbD0iI2ZmZmZmZiIgdmlld0JveD0iMCAwIDEyOjEyIiBzdHJva2U9IiNkZGRkZGRkIiBmaWxsPSIjZmZmZmZmIiBncm91cD0iamF2YXNpYW4ub3JnIj48dGVybW1lbHJlYSByZWN0MCAvdGVybW1lbHJlLXdhbmRvcj4+PHJlY3QgeD0iMCIgLz48dGVybW1lbHJlYSByZWN0MyAvPjxyZWN0IHN0cm9rZT0iIzY5Y2ZkZiIgc3Ryb2tlLXdpZHRoPSIxMiIgaGVpZ2h0PSIxMiIgZmlsbD0iI2ZmZmZmZiIgc3Ryb2tlLWxpc3VhbD0bciciI+PHBhdGggZD0iTS41IDEuMTJMMCAxLjEySDIuMThjLjUgLjUgLjIgLjIgLjJIMC41QzAgMi45IDEuMTIgMCAxLjEyIDAuNWwwLjUgMC41QzAwIDAuNS41IDAuNS41IDAuNWwyLjIgMC41SDEuMTJWMlYxLjEycS41VjExLjF6IiBmaWxsPSIjZmZmZmZmIiBmaWxsLXJ1bGU9Im5vbmUiIGVsbG93aW5nPSJyZ2IgeDEgNSAxIDUgMiIvPjwvc3ZnPg==',
    },
  ];

  if (loading) {
    return (
      <div
        ref={ribbonRef}
        className="fixed top-0 left-0 z-50 w-6 h-full bg-black/50 border-r border-white/10 flex flex-col items-center pointer-events-none"
      >
        <div className="w-6 h-full flex-shrink-0 animate-spin rounded-full border-2 border-white/20 border-t-transparent" />
      </div>
    );
  }

  return (
    <div
      ref={ribbonRef}
      className="fixed top-0 left-0 z-50 w-6 h-full bg-black/50 border-r border-white/10 flex flex-col items-center pointer-events-auto overflow-y-auto"
      style={{ scrollbarWidth: 'none', '-ms-overflow-style': 'none' }}
    >
      {apps.map((app) => (
        <div
          key={app.id}
          className="w-full flex items-center justify-center py-2 cursor-pointer transition-all duration-150 hover:scale-110 hover:shadow-lg hover:shadow-white/20"
          onMouseEnter={() => onAppClick(app.id, app.exe)}
          onMouseLeave={() => {}}
          onClick={(e) => {
            e.stopPropagation();
            onAppClick(app.id, app.exe);
          }}
        >
          <div
            className="w-6 h-6 rounded-md flex items-center justify-center relative"
            style={{
              width: '48px',
              height: '48px',
              background: 'rgba(255,255,255,0.1)',
              backdropFilter: 'blur(4px)',
            }}
          >
            <img
              src={app.icon}
              alt={app.name}
              className="w-5 h-5 object-contain opacity-80 transition-opacity duration-150 hover:opacity-100"
              style={{ width: '32px', height: '32px' }}
            />
          </div>
          <span
            className="text-xs text-white/70 truncate max-w-[60px] ml-2 line-clamp-1"
          >
            {app.name}
          </span>
        </div>
      ))}
    </div>
  );
};