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
  desktopCapturer,
  dialog,
  ipcMain,
  nativeImage,
  screen,
  session,
  shell,
} = require('electron');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const readline = require('node:readline');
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

function killProcessTree(pid) {
  if (!pid) return;
  try {
    if (process.platform === 'win32') {
      // Kill the whole tree (uvicorn plus its overlay helper / bridge child
      // processes) so closing PIXI never leaves orphan processes behind.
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

function stopServer() {
  if (serverSpawnedByUs && serverProc) {
    const pid = serverProc.pid;
    serverProc = null;
    serverSpawnedByUs = false;
    killProcessTree(pid);
    return;
  }
  // run.ps1 starts the backend before launching Electron and passes its PID
  // here so closing the window still shuts the backend down cleanly.
  const launcherPid = Number(process.env.PIXI_SERVER_PID || 0);
  if (!serverSpawnedByUs && launcherPid > 0) {
    killProcessTree(launcherPid);
  }
}

function installPermissionHandlers() {
  const ses = session.defaultSession;
  const allow = new Set([
    'media',
    'audioCapture',
    'videoCapture',
    'display-capture',
    'geolocation',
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
    return permission === 'media' || permission === 'geolocation' || permission === 'notifications' || allow.has(permission);
  });

  ses.setDevicePermissionHandler((details) => {
    const type = String(details.deviceType || '');
    return type === 'audioinput' || type === 'videoinput' || type === 'audiooutput';
  });

  // Route getDisplayMedia() directly to Monitor 2 (the secondary/virtual
  // automation desktop used by NOCA) with hardware-accelerated capture and
  // live cursor, avoiding any cross-process Win32 GDI popup window.
  ses.setDisplayMediaRequestHandler(async (_request, callback) => {
    try {
      const primary = screen.getPrimaryDisplay();
      const displays = screen.getAllDisplays();
      const target = displays.find((d) => d.id !== primary.id) || primary;
      const sources = await desktopCapturer.getSources({ types: ['screen'] });
      let match = sources.find((s) => String(s.display_id) === String(target.id));
      if (!match && target.id !== primary.id && sources.length > 1) {
        match = sources.find((s) => String(s.display_id) !== String(primary.id)) || sources[sources.length - 1];
      }
      if (!match) match = sources[0];
      callback(match ? { video: match } : {});
    } catch (err) {
      log('display media capture failed:', String((err && err.message) || err));
      callback({});
    }
  });
}

function fetchJsonWithTimeout(url, timeoutMs = 6000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  return fetch(url, { signal: controller.signal, headers: { Accept: 'application/json' } })
    .then((res) => {
      if (!res.ok) throw new Error('HTTP ' + res.status);
      return res.json();
    })
    .finally(() => clearTimeout(timer));
}

// Renderer geolocation can be denied or unavailable in Electron. Resolve a
// coarse location in the main process (no CORS/CSP restrictions) so the
// topbar weather widget always has coordinates to work with.
let geolocationCache = null;
async function getGeolocation() {
  if (geolocationCache && Date.now() - geolocationCache.at < 60 * 60 * 1000) {
    return { ...geolocationCache.value, cached: true };
  }
  const sources = [
    {
      url: 'https://ipapi.co/json/',
      pick: (j) => ({ latitude: j.latitude, longitude: j.longitude, city: j.city, country: j.country_name }),
    },
    {
      url: 'https://ipwho.is/',
      pick: (j) => ({ latitude: j.latitude, longitude: j.longitude, city: j.city, country: j.country }),
    },
    {
      url: 'http://ip-api.com/json/',
      pick: (j) => ({ latitude: j.lat, longitude: j.lon, city: j.city, country: j.country }),
    },
  ];
  for (const source of sources) {
    try {
      const data = await fetchJsonWithTimeout(source.url);
      const loc = source.pick(data) || {};
      const latitude = Number(loc.latitude);
      const longitude = Number(loc.longitude);
      if (Number.isFinite(latitude) && Number.isFinite(longitude)) {
        const value = {
          ok: true,
          latitude,
          longitude,
          city: String(loc.city || ''),
          country: String(loc.country || ''),
          source: source.url,
        };
        geolocationCache = { at: Date.now(), value };
        return value;
      }
    } catch (err) {
      log('geolocation lookup failed:', source.url, String((err && err.message) || err));
    }
  }
  return { ok: false, error: 'Could not determine location.' };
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
  // Pin PIXI's Electron window to the primary monitor (Monitor 1) so it stays
  // untouched while NOCA automates applications maximized on Monitor 2.
  let primaryArea = { x: 0, y: 0, width: 1440, height: 900 };
  try {
    const primary = screen.getPrimaryDisplay();
    if (primary && primary.workArea) {
      primaryArea = primary.workArea;
    }
  } catch { /* use defaults */ }
  mainWindow = new BrowserWindow({
    x: primaryArea.x,
    y: primaryArea.y,
    width: primaryArea.width || 1440,
    height: primaryArea.height || 900,
    minWidth: 1024,
    minHeight: 680,
    show: false,
    title: APP_TITLE,
    backgroundColor: '#06070b',
    autoHideMenuBar: true,
    maximized: true,
    alwaysOnTop: true,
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
    mainWindow.maximize();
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

  // Screen-physical pixel origin of the web contents area.  Renderer rects are
  // CSS pixels relative to the viewport; adding this origin (after scaling by
  // devicePixelRatio) yields real desktop screen coordinates for automation.
  ipcMain.handle('pixi:content-origin', () => {
    if (!mainWindow || mainWindow.isDestroyed()) return { x: 0, y: 0, scaleFactor: 1 };
    try {
      const cb = mainWindow.getContentBounds();
      let sf = 1;
      try {
        const display = screen.getDisplayMatching(cb);
        if (display && Number(display.scaleFactor) > 0) sf = Number(display.scaleFactor);
      } catch { /* use 1 */ }
      return {
        x: Math.round(cb.x * sf),
        y: Math.round(cb.y * sf),
        scaleFactor: sf,
      };
    } catch {
      return { x: 0, y: 0, scaleFactor: 1 };
    }
  });

  ipcMain.handle('pixi:list-installed-apps', () => listInstalledApps());

  ipcMain.handle('pixi:launch-app', (_event, payload) => launchInstalledApp(payload));

  ipcMain.handle('pixi:embed-app-open', (_event, payload) => openEmbeddedApp(payload));
  ipcMain.handle('pixi:second-desktop-info', () => {
    try {
      const primary = screen.getPrimaryDisplay();
      const displays = screen.getAllDisplays();
      const secondary = displays.find((d) => d.id !== primary.id) || null;
      const target = secondary || primary;
      return {
        ok: true,
        hasSecondary: Boolean(secondary),
        primary: primary ? primary.bounds : null,
        secondary: secondary ? secondary.bounds : null,
        target: target ? target.bounds : null,
      };
    } catch {
      return { ok: false, hasSecondary: false, primary: null, secondary: null, target: null };
    }
  });

  ipcMain.handle('pixi:qr-data-url', async (_event, text) => {
    try {
      const QR = require('qrcode');
      return { ok: true, dataUrl: await QR.toDataURL(String(text || ''), { margin: 1, width: 240, errorCorrectionLevel: 'M' }) };
    } catch (err) {
      return { ok: false, error: String((err && err.message) || err) };
    }
  });

  ipcMain.handle('pixi:set-overlay-background', (_event, enabled) => {
    try {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.setBackgroundColor(enabled ? '#00000000' : '#06070b');
      }
      return { ok: true, transparent: !!enabled };
    } catch (err) {
      return { ok: false, error: String((err && err.message) || err) };
    }
  });
  ipcMain.handle('pixi:embed-app-layout', (_event, rect) => layoutEmbeddedApp(rect));
  ipcMain.handle('pixi:embed-app-maximize', () => maximizeEmbeddedApp());
  ipcMain.handle('pixi:embed-app-close', () => closeEmbeddedApp());

  ipcMain.handle('pixi:get-location', () => getGeolocation());

  ipcMain.handle('pixi:get-drive-roots', () => listDriveRoots());

  ipcMain.handle('pixi:list-directory', async (_event, drive, maxDepth) => {
    return await listDirectoryRecursive(drive, maxDepth);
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

let installedAppsCache = null;
const appIconCache = new Map();
const APP_LIST_SCRIPT = path.join(__dirname, 'list_apps.ps1');

function readInstalledAppsRaw() {
  // list_apps.ps1 enumerates canonical Start-menu entries (Win32 exes, UWP
  // packages and aliases), filters out uninstallers/installers/docs/utilities,
  // dedupes them and resolves a real icon source for each entry.
  const result = spawnSync(
    'powershell.exe',
    ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', APP_LIST_SCRIPT],
    { encoding: 'utf8', windowsHide: true, timeout: 30000, maxBuffer: 4 * 1024 * 1024 }
  );
  if (!result || !result.stdout) {
    if (result && result.stderr) log('list apps stderr:', String(result.stderr).slice(0, 500));
    return [];
  }
  try {
    const parsed = JSON.parse(String(result.stdout).replace(/^\uFEFF/, '').trim());
    const list = Array.isArray(parsed) ? parsed : (parsed ? [parsed] : []);
    const seenNames = new Set();
    const seenTargets = new Set();
    const out = [];
    for (const it of list) {
      if (!it || typeof it !== 'object') continue;
      const name = String(it.name || '').trim();
      const appId = String(it.appId || '').trim();
      const kind = String(it.kind || '').trim();
      const launch = String(it.launch || '').trim();
      const exe = String(it.exe || '').trim();
      if (!name || !appId || !['exe', 'uwp', 'alias', 'auto'].includes(kind)) continue;
      if (!['exe', 'shell'].includes(launch)) continue;
      if (launch === 'exe' && (!exe || !fs.existsSync(exe))) continue;
      const nameKey = name.toLowerCase();
      const targetKey = (exe || appId).toLowerCase();
      if (seenNames.has(nameKey) || seenTargets.has(targetKey)) continue;
      seenNames.add(nameKey);
      seenTargets.add(targetKey);
      const iconPath = String(it.iconPath || '').trim();
      const id = String(it.id || ('app_' + out.length)).trim();
      out.push({ id, name, appId, kind, launch, exe: launch === 'exe' ? exe : '', iconPath });
    }
    return out;
  } catch (err) {
    log('failed to parse installed apps:', err);
    return [];
  }
}

async function resolveAppIcon(entry) {
  const iconPath = entry.iconPath;
  if (!iconPath) return '';
  const cacheKey = iconPath.toLowerCase();
  if (appIconCache.has(cacheKey)) return appIconCache.get(cacheKey);
  let icon = '';
  try {
    if (/\.png$/i.test(iconPath)) {
      if (fs.existsSync(iconPath)) {
        const img = nativeImage.createFromPath(iconPath);
        if (!img.isEmpty()) {
          const resized = img.resize({ width: 64, height: 64, quality: 'best' });
          if (!resized.isEmpty()) icon = resized.toDataURL();
        }
      }
    } else if (fs.existsSync(iconPath)) {
      const img = await app.getFileIcon(iconPath, { size: 'normal' });
      if (img && !img.isEmpty()) icon = img.toDataURL();
    }
  } catch {
    /* fall back to letter badge in the UI */
  }
  appIconCache.set(cacheKey, icon);
  return icon;
}

async function listInstalledApps() {
  if (installedAppsCache && Date.now() - installedAppsCache.at < 5 * 60 * 1000) {
    return installedAppsCache.items;
  }
  const raw = readInstalledAppsRaw();
  const items = await Promise.all(
    raw.map(async (entry) => ({
      id: entry.id,
      name: entry.name,
      appId: entry.appId,
      kind: entry.kind,
      launch: entry.launch,
      exe: entry.exe,
      targetExe: entry.kind === 'exe'
        ? entry.exe
        : (entry.iconPath && /\.exe$/i.test(entry.iconPath) ? entry.iconPath : ''),
      icon: await resolveAppIcon(entry),
    }))
  );
  installedAppsCache = { at: Date.now(), items };
  return items;
}

function launchInstalledApp(payload) {
  const info = (payload && typeof payload === 'object')
    ? payload
    : { appId: String(payload || '') };
  const launch = String(info.launch || 'shell').trim() === 'exe' ? 'exe' : 'shell';
  const appId = String(info.appId || '').trim();
  const exe = String(info.exe || '').trim();
  try {
    if (launch === 'exe') {
      if (!exe) return { ok: false, error: 'Missing application path.' };
      if (!fs.existsSync(exe)) return { ok: false, error: `Application not found: ${exe}` };
      const child = spawn(exe, [], {
        detached: true,
        stdio: 'ignore',
        cwd: path.dirname(exe),
        windowsHide: false,
      });
      child.on('error', (err) => log('launch failed:', exe, err));
      child.unref();
      return { ok: true };
    }
    if (!appId) return { ok: false, error: 'Missing application identifier.' };
    const child = spawn('explorer.exe', [`shell:AppsFolder\\${appId}`], {
      detached: true,
      stdio: 'ignore',
      windowsHide: false,
    });
    child.on('error', (err) => log('launch failed:', appId, err));
    child.unref();
    return { ok: true };
  } catch (err) {
    log('launch failed:', err);
    return { ok: false, error: String(err) };
  }
}

/* ------------------------------------------------------------------ */
/* embedded applications (native window hosted inside the world panel) */
/* ------------------------------------------------------------------ */
let embedHelper = null;
let embedHelperSeq = 0;
const embedHelperPending = new Map();
let embeddedWindow = null; // { hwnd, pid, appId, name }

function startEmbedHelper() {
  if (embedHelper && !embedHelper.killed) return embedHelper;
  const scriptPath = path.join(__dirname, 'embed_app.ps1');
  const child = spawn(
    'powershell.exe',
    ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', scriptPath, '-Persistent'],
    { stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true }
  );
  embedHelper = child;
  const rl = readline.createInterface({ input: child.stdout });
  rl.on('line', (line) => {
    const text = String(line || '').trim();
    if (!text) return;
    let msg;
    try {
      msg = JSON.parse(text);
    } catch {
      log('embed helper output:', text.slice(0, 240));
      return;
    }
    const pending = embedHelperPending.get(msg.id);
    if (pending) {
      embedHelperPending.delete(msg.id);
      clearTimeout(pending.timer);
      pending.resolve(msg);
    }
  });
  child.stderr.on('data', (chunk) => {
    const text = String(chunk || '').trim();
    if (text) log('embed helper stderr:', text.slice(0, 400));
  });
  child.stdin.on('error', () => {});
  child.on('exit', (code) => {
    if (embedHelper === child) embedHelper = null;
    for (const pending of embedHelperPending.values()) {
      clearTimeout(pending.timer);
      pending.resolve({ ok: false, error: 'Embed helper stopped.', embedded: false });
    }
    embedHelperPending.clear();
    log('embed helper exited:', code);
  });
  child.on('error', (err) => {
    log('embed helper spawn failed:', err);
    if (embedHelper === child) embedHelper = null;
  });
  return child;
}

function embedHelperCall(cmd, payload = {}, timeoutMs = 30000) {
  return new Promise((resolve) => {
    let child;
    try {
      child = startEmbedHelper();
    } catch (err) {
      resolve({ ok: false, error: String(err) });
      return;
    }
    const id = ++embedHelperSeq;
    const timer = setTimeout(() => {
      if (embedHelperPending.has(id)) {
        embedHelperPending.delete(id);
        resolve({ ok: false, error: 'Application window operation timed out.' });
      }
    }, timeoutMs);
    embedHelperPending.set(id, { resolve, timer });
    try {
      child.stdin.write(JSON.stringify({ id, cmd, ...payload }) + '\n', 'utf8');
    } catch (err) {
      clearTimeout(timer);
      embedHelperPending.delete(id);
      resolve({ ok: false, error: String(err) });
    }
  });
}

function nativeWindowHandle() {
  if (!mainWindow || mainWindow.isDestroyed()) return 0;
  try {
    const buf = mainWindow.getNativeWindowHandle();
    if (buf.length >= 8) return Number(buf.readBigUInt64LE(0));
    return buf.readUInt32LE(0);
  } catch {
    return 0;
  }
}

function sanitizeRect(rect) {
  const r = (rect && typeof rect === 'object') ? rect : {};
  return {
    x: Math.max(0, Math.round(Number(r.x) || 0)),
    y: Math.max(0, Math.round(Number(r.y) || 0)),
    width: Math.max(0, Math.round(Number(r.width) || 0)),
    height: Math.max(0, Math.round(Number(r.height) || 0)),
  };
}

function sanitizeAlpha(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return 255;
  return Math.max(40, Math.min(255, Math.round(n)));
}

async function openEmbeddedApp(payload) {
  const info = (payload && typeof payload === 'object') ? payload : {};
  const appRecord = (info.app && typeof info.app === 'object') ? info.app : {};
  const rect = sanitizeRect(info.rect);
  const alpha = sanitizeAlpha(info.alpha);
  const hwnd = nativeWindowHandle();
  if (!hwnd) return { ok: false, error: 'PIXI window is not ready.' };
  embeddedWindow = null;
  const res = await embedHelperCall('open', {
    electronHwnd: hwnd,
    appId: String(appRecord.appId || ''),
    launch: String(appRecord.launch || 'shell'),
    exe: String(appRecord.exe || ''),
    matchExe: String(appRecord.targetExe || appRecord.exe || ''),
    name: String(appRecord.name || ''),
    x: rect.x,
    y: rect.y,
    width: Math.max(1, rect.width),
    height: Math.max(1, rect.height),
    alpha,
    thumbnail: !!info.thumbnail,
    scale: Number(info.scale) || 1,
  }, 40000);
  if (res && res.ok) {
    embeddedWindow = {
      hwnd: res.hwnd,
      pid: res.pid,
      appId: String(appRecord.appId || ''),
      name: String(appRecord.name || ''),
      scaled: !!res.scaled,
      desktop: !!res.desktop,
      secondary: !!res.secondary,
    };
    return {
      ok: true,
      hwnd: res.hwnd,
      title: res.title || appRecord.name || '',
      scaled: !!res.scaled,
      desktop: !!res.desktop,
      secondary: !!res.secondary,
    };
  }
  if (res && res.standalone) {
    let bounds = null;
    let hwnd = 0;
    let pid = 0;
    try {
      hwnd = Number(res.hwnd || 0);
      pid = Number(res.pid || 0);
      if (hwnd) {
        const b = await embedHelperCall('bounds', { hwnd }, 4000);
        if (b && b.ok) {
          bounds = {
            x: Number(b.x) || 0,
            y: Number(b.y) || 0,
            width: Math.max(1, Number(b.width) || 1),
            height: Math.max(1, Number(b.height) || 1),
          };
          if (Number(b.pid)) pid = Number(b.pid);
        }
      }
    } catch { /* bounds are best-effort */ }
    return {
      ok: false,
      fallback: true,
      error: res.error || 'Could not embed application window.',
      bounds,
      hwnd,
      pid,
    };
  }
  return { ok: false, error: (res && res.error) || 'Could not open application.' };
}

async function layoutEmbeddedApp(rect) {
  if (!embeddedWindow) return { ok: true, embedded: false };
  const r = sanitizeRect(rect);
  const visible = !(rect && rect.visible === false) && r.width > 0 && r.height > 0;
  const res = await embedHelperCall('layout', {
    x: visible ? r.x : 0,
    y: visible ? r.y : 0,
    width: visible ? r.width : 0,
    height: visible ? r.height : 0,
    visible,
    alpha: sanitizeAlpha(rect && rect.alpha),
    scaled: !!embeddedWindow.scaled,
  }, 6000);
  if (res && res.embedded === false) {
    embeddedWindow = null;
    return { ok: true, embedded: false };
  }
  return res || { ok: false };
}

async function maximizeEmbeddedApp() {
  if (!embeddedWindow) return { ok: false, error: 'No embedded application.' };
  embeddedWindow = null;
  const res = await embedHelperCall('maximize', {}, 8000);
  return res || { ok: false, error: 'Could not open application window.' };
}

async function closeEmbeddedApp() {
  if (!embeddedWindow) {
    return { ok: true };
  }
  embeddedWindow = null;
  const res = await embedHelperCall('close', {}, 8000);
  return res || { ok: true };
}

function listDriveRoots() {
  try {
    const { spawnSync } = require('child_process');
    const result = spawnSync(
      'powershell',
      ['-NoProfile', '-Command', 'Get-PSDrive -FileSystem | Select-Object -ExpandProperty Root'],
      { encoding: 'utf8', windowsHide: true }
    );
    if (result.ErrorLevel === 0 && result.stdout) {
      return result.stdout.trim().split('\n').filter((d) => d.length > 0);
    }
    return ['C:\\'];
  } catch (err) {
    console.error('Error listing drive roots:', err);
    return ['C:\\'];
  }
}

async function listDirectoryRecursive(drive, maxDepth = 2) {
  const fs = require('node:fs');
  const path = require('node:path');

  const results = [];

  function walk(dir, depth) {
    if (depth > maxDepth) return;

    try {
      const items = fs.readdirSync(dir, { withFileTypes: true });
      for (const item of items) {
        const fullPath = path.join(dir, item.name);
        if (item.isDirectory()) {
          results.push({
            name: item.name,
            path: fullPath,
            type: 'directory',
            drive: drive
          });
          walk(fullPath, depth + 1);
        } else if (item.isFile()) {
          try {
            results.push({
              name: item.name,
              path: fullPath,
              type: 'file',
              drive: drive,
              size: fs.statSync(fullPath).size
            });
          } catch {
            // Skip files we can't stat
          }
        }
      }
    } catch {
      // Skip directories we can't read
    }
  }

  walk(drive, 0);
  return results;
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
    // Warm the installed-app list while the backend starts so the ribbon is
    // populated as soon as the window appears.
    listInstalledApps().catch((err) => log('app list preload failed:', err));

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
    // Closing the helper's stdin makes it clean up any embedded application.
    if (embedHelper && !embedHelper.killed) {
      try { embedHelper.stdin.end(); } catch { /* ignore */ }
    }
    stopServer();
  });
}

process.on('uncaughtException', (err) => {
  log('uncaught exception:', err);
});
process.on('unhandledRejection', (err) => {
  log('unhandled rejection:', err);
});
