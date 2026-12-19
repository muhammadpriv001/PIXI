'use strict';

/**
 * PIXI desktop shell (Electron).
 *
 * The FastAPI/uvicorn server is the application backend and also serves the
 * UI.  This process is the desktop frontend: it makes sure the backend is
 * running, then opens the PIXI window and gives the web UI real desktop
 * behaviour (a real top-level Windows window, OS media permissions, external
 * links in the default browser, and window controls over a safe preload API).
 */

const {
  app,
  BrowserWindow,
  Menu,
  dialog,
  ipcMain,
  session,
  shell,
} = require('electron');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { spawn, spawnSync } = require('node:child_process');

const ROOT = path.resolve(__dirname, '..');
const PORT = Number(process.env.PIXI_PORT || 8765);
const ORIGIN = `http://127.0.0.1:${PORT}`;
const APP_TITLE = 'PIXI - Personal Interactive eXpression Interpreter';
const IS_DEV = process.env.PIXI_DEV === '1' || !app.isPackaged;

app.setName('PIXI');
app.setAppUserModelId('com.pixi.desktop');

// Keep PIXI responsive and audible while it is minimised, covered, or the
// user is working in another app.  PIXI listens and reacts in real time, so
// Chromium's background throttling must not park its timers or audio.
app.commandLine.appendSwitch('disable-background-timer-throttling');
app.commandLine.appendSwitch('disable-backgrounding-occluded-windows');
app.commandLine.appendSwitch('disable-renderer-backgrounding');
app.commandLine.appendSwitch('autoplay-policy', 'no-user-gesture-required');

let mainWindow = null;
let serverProc = null;
let serverSpawnedByUs = false;
let quitting = false;

function log(...args) {
  console.log('[pixi-electron]', ...args);
}

function logPath() {
  const dir = path.join(ROOT, 'data', 'logs');
  try {
    fs.mkdirSync(dir, { recursive: true });
  } catch {
    /* best effort */
  }
  return path.join(dir, 'electron_server.log');
}

function checkHealth(timeoutMs = 1500) {
  return new Promise((resolve) => {
    const req = http.get(
      {
        host: '127.0.0.1',
        port: PORT,
        path: '/api/health',
        timeout: timeoutMs,
      },
      (res) => {
        let body = '';
        res.setEncoding('utf8');
        res.on('data', (chunk) => {
          body += chunk;
        });
        res.on('end', () => {
          if (res.statusCode !== 200) {
            resolve(false);
            return;
          }
          try {
            const parsed = JSON.parse(body);
            resolve(Boolean(parsed && parsed.app === 'PIXI'));
          } catch {
            resolve(false);
          }
        });
      },
    );
    req.on('timeout', () => req.destroy());
    req.on('error', () => resolve(false));
  });
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function findPython() {
  const candidates = [
    path.join(ROOT, '.venv', 'Scripts', 'python.exe'),
    path.join(ROOT, 'venv', 'Scripts', 'python.exe'),
  ];
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) return candidate;
  }
  return '';
}

async function waitForServer(seconds) {
  const deadline = Date.now() + seconds * 1000;
  while (Date.now() < deadline) {
    if (await checkHealth()) return true;
    if (serverProc && serverProc.exitCode !== null) return false;
    await delay(400);
  }
  return checkHealth();
}

async function ensureServer() {
  if (await checkHealth()) {
    log(`reusing running PIXI backend at ${ORIGIN}`);
    return true;
  }

  // The command-line launcher (run.cmd/run.ps1) starts uvicorn in the
  // foreground and then opens this app.  Give that backend a grace period to
  // come up before spawning a second one and fighting over the port.
  const grace = Number(process.env.PIXI_SERVER_START_GRACE || 5);
  if (grace > 0 && (await waitForServer(grace))) {
    log(`reusing PIXI backend that started during the launch grace period`);
    return true;
  }

  const python = findPython();
  if (!python) {
    dialog.showErrorBox(
      'PIXI backend not found',
      'PIXI could not find its Python environment. Run run.cmd once so the ' +
        'private .venv is created, then start PIXI again.',
    );
    return false;
  }

  log(`starting PIXI backend with ${python}`);
  const out = fs.openSync(logPath(), 'a');
  try {
    serverProc = spawn(
      python,
      ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(PORT)],
      {
        cwd: ROOT,
        env: { ...process.env, PIXI_PORT: String(PORT), PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' },
        stdio: ['ignore', out, out],
        windowsHide: true,
      },
    );
    serverSpawnedByUs = true;
    serverProc.on('exit', (code, signal) => {
      log(`backend exited (code=${code}, signal=${signal})`);
      serverProc = null;
    });
  } catch (err) {
    log('could not start backend:', err);
    dialog.showErrorBox('PIXI could not start', String(err));
    return false;
  }

  const ok = await waitForServer(90);
  if (!ok) {
    dialog.showErrorBox(
      'PIXI backend did not start',
      `The PIXI server did not answer at ${ORIGIN}. Check ` +
        `data/logs/electron_server.log for details.`,
    );
  }
  return ok;
}

function stopServer() {
  if (!serverSpawnedByUs || !serverProc) return;
  const pid = serverProc.pid;
  serverProc = null;
  serverSpawnedByUs = false;
  if (!pid) return;
  try {
    if (process.platform === 'win32') {
      // Kill the whole backend tree (uvicorn plus its overlay helper) so
      // closing PIXI never leaves orphan processes behind.
      spawnSync('taskkill', ['/pid', String(pid), '/T', '/F'], {
        windowsHide: true,
        stdio: 'ignore',
      });
    } else {
      process.kill(pid);
    }
  } catch {
    /* best effort */
  }
}

function installPermissionHandlers() {
  const ses = session.defaultSession;
  const allow = new Set([
    'media',
    'audioCapture',
    'videoCapture',
    'display-capture',
    'notifications',
    'fullscreen',
    'clipboard-read',
    'clipboard-sanitized-write',
  ]);

  ses.setPermissionRequestHandler((_webContents, permission, callback, details) => {
    // Microphone, camera and screen access are core PIXI features.
    if (permission === 'media') {
      callback(true);
      return;
    }
    callback(allow.has(permission));
    void details;
  });

  ses.setPermissionCheckHandler((_wc, permission) => {
    return permission === 'media' || permission === 'notifications' || allow.has(permission);
  });

  ses.setDevicePermissionHandler((details) => {
    const type = String(details.deviceType || '');
    return type === 'audioinput' || type === 'videoinput' || type === 'audiooutput';
  });
}

function openExternal(url) {
  try {
    const parsed = new URL(url);
    if (!['http:', 'https:', 'mailto:'].includes(parsed.protocol)) return false;
    shell.openExternal(parsed.toString());
    return true;
  } catch {
    return false;
  }
}

function createWindow() {
  const iconPath = path.join(ROOT, 'static', 'favicon.png');
  mainWindow = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1024,
    minHeight: 680,
    show: false,
    title: APP_TITLE,
    backgroundColor: '#06070b',
    autoHideMenuBar: true,
    icon: fs.existsSync(iconPath) ? iconPath : undefined,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: false,
      backgroundThrottling: false,
      devTools: true,
    },
  });

  const wc = mainWindow.webContents;

  // Keep the native window title stable so the OS/Agent S3 can identify this
  // exact window even if the page changes its <title>.
  const forceTitle = () => {
    if (mainWindow && !mainWindow.isDestroyed()) mainWindow.setTitle(APP_TITLE);
  };
  mainWindow.on('page-title-updated', (event) => {
    event.preventDefault();
    forceTitle();
  });

  // The UI is a single-window app.  Any external link (OAuth consent, Google
  // setup, Spotify dashboard) opens in the user's normal browser instead of a
  // half-functional Electron popup.  The backend keeps polling the link status.
  wc.setWindowOpenHandler(({ url }) => {
    if (/^https?:/i.test(url) || /^mailto:/i.test(url)) openExternal(url);
    return { action: 'deny' };
  });

  wc.on('will-navigate', (event, url) => {
    if (url.startsWith(ORIGIN) || url.startsWith('file:')) return;
    event.preventDefault();
    openExternal(url);
  });

  wc.on('render-process-gone', (_event, details) => {
    log('renderer gone:', details.reason);
    if (!quitting && mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.reload();
    }
  });

  wc.on('did-fail-load', (_event, code, description, url, isMainFrame) => {
    if (!isMainFrame || url.startsWith('about:')) return;
    log(`load failed (${code} ${description}) for ${url}; retrying`);
    setTimeout(() => {
      if (!quitting && mainWindow && !mainWindow.isDestroyed()) mainWindow.loadURL(ORIGIN);
    }, 1200);
  });

  wc.on('did-finish-load', () => {
    log(`UI loaded from ${ORIGIN}`);
    wc.executeJavaScript(
      '({ electron: Boolean(window.pixiDesktop && window.pixiDesktop.isElectron), ' +
        'media: Boolean(navigator.mediaDevices && navigator.mediaDevices.getUserMedia), ' +
        'title: document.title })',
    )
      .then((info) => log('renderer ready:', JSON.stringify(info)))
      .catch((err) => log('renderer probe failed:', String(err)));
  });

  // Ctrl+Shift+I opens DevTools in development, never in normal use.
  wc.on('before-input-event', (event, input) => {
    if (!IS_DEV) return;
    if (input.type === 'keyDown' && input.control && input.shift && input.key.toLowerCase() === 'i') {
      wc.toggleDevTools();
      event.preventDefault();
    }
  });

  mainWindow.once('ready-to-show', () => {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    forceTitle();
    mainWindow.show();
    mainWindow.focus();
  });

  mainWindow.on('closed', () => {
    mainWindow = null;
  });

  mainWindow.loadURL(ORIGIN);
  log(`window opened at ${ORIGIN}`);
}

function registerIpc() {
  ipcMain.handle('pixi:app-info', () => ({
    isElectron: true,
    title: APP_TITLE,
    origin: ORIGIN,
    port: PORT,
    platform: process.platform,
    versions: {
      electron: process.versions.electron,
      chrome: process.versions.chrome,
      node: process.versions.node,
    },
  }));

  ipcMain.handle('pixi:open-external', (_event, url) => openExternal(String(url || '')));

  ipcMain.handle('pixi:window-state', () => {
    if (!mainWindow || mainWindow.isDestroyed()) return { maximized: false, fullscreen: false };
    return {
      maximized: mainWindow.isMaximized(),
      fullscreen: mainWindow.isFullScreen(),
    };
  });

  ipcMain.handle('pixi:window-minimize', () => {
    if (mainWindow && !mainWindow.isDestroyed()) mainWindow.minimize();
  });

  ipcMain.handle('pixi:window-toggle-maximize', () => {
    if (!mainWindow || mainWindow.isDestroyed()) return false;
    if (mainWindow.isMaximized()) mainWindow.unmaximize();
    else mainWindow.maximize();
    return mainWindow.isMaximized();
  });

  ipcMain.handle('pixi:window-close', () => {
    if (mainWindow && !mainWindow.isDestroyed()) mainWindow.close();
  });
}

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on('second-instance', async () => {
    if (!mainWindow) {
      await createWindow();
      return;
    }
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.show();
    mainWindow.focus();
  });

  app.whenReady().then(async () => {
    Menu.setApplicationMenu(null);
    installPermissionHandlers();
    registerIpc();

    if (!(await ensureServer())) {
      quitting = true;
      app.quit();
      return;
    }
    createWindow();

    app.on('activate', () => {
      if (BrowserWindow.getAllWindows().length === 0) createWindow();
    });
  });

  app.on('window-all-closed', () => {
    app.quit();
  });

  app.on('before-quit', () => {
    quitting = true;
  });

  app.on('will-quit', () => {
    stopServer();
  });
}

process.on('uncaughtException', (err) => {
  log('uncaught exception:', err);
});
process.on('unhandledRejection', (err) => {
  log('unhandled rejection:', err);
});
