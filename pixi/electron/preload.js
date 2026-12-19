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
    minimize: () => ipcRenderer.invoke('pixi:window-minimize'),
    toggleMaximize: () => ipcRenderer.invoke('pixi:window-toggle-maximize'),
    close: () => ipcRenderer.invoke('pixi:window-close'),
  }),
);
