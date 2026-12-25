'use strict';

/**
 * Safe bridge between the PIXI web UI and the Electron desktop shell.
 * The renderer never gets Node.js access; only these explicit calls.
 */

const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld(
  'pixiDesktop',
  Object.freeze({
    isElectron: true,
    platform: process.platform,
    versions: Object.freeze({
      electron: process.versions.electron,
      chrome: process.versions.chrome,
      node: process.versions.node,
    }),
    appInfo: () => ipcRenderer.invoke('pixi:app-info'),
    openExternal: (url) => ipcRenderer.invoke('pixi:open-external', String(url || '')),
    windowState: () => ipcRenderer.invoke('pixi:window-state'),
    contentOrigin: () => ipcRenderer.invoke('pixi:content-origin'),
    minimize: () => ipcRenderer.invoke('pixi:window-minimize'),
    toggleMaximize: () => ipcRenderer.invoke('pixi:window-toggle-maximize'),
    close: () => ipcRenderer.invoke('pixi:window-close'),
    listInstalledApps: () => ipcRenderer.invoke('pixi:list-installed-apps'),
    openEmbeddedApp: (payload) => ipcRenderer.invoke('pixi:embed-app-open', payload && typeof payload === 'object' ? payload : {}),
    secondDesktopInfo: () => ipcRenderer.invoke('pixi:second-desktop-info'),
    layoutEmbeddedApp: (rect) => ipcRenderer.invoke('pixi:embed-app-layout', rect && typeof rect === 'object' ? rect : {}),
    maximizeEmbeddedApp: () => ipcRenderer.invoke('pixi:embed-app-maximize'),
    closeEmbeddedApp: () => ipcRenderer.invoke('pixi:embed-app-close'),
    qrDataUrl: (text) => ipcRenderer.invoke('pixi:qr-data-url', String(text || '')),
    setOverlayBackground: (enabled) => ipcRenderer.invoke('pixi:set-overlay-background', !!enabled),
    getLocation: () => ipcRenderer.invoke('pixi:get-location'),
    launchApp: (app) => ipcRenderer.invoke(
      'pixi:launch-app',
      app && typeof app === 'object'
        ? {
            appId: String(app.appId || ''),
            launch: String(app.launch || 'shell'),
            exe: String(app.exe || ''),
          }
        : { appId: String(app || ''), launch: 'shell' },
    ),
    getDriveRoots: () => ipcRenderer.invoke('pixi:get-drive-roots'),
    listDirectory: (_drive, _maxDepth) => ipcRenderer.invoke('pixi:list-directory', _drive, _maxDepth),
  }),
);
