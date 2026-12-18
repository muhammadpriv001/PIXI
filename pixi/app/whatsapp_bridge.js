const { Client, LocalAuth } = require('whatsapp-web.js');
const QRCode = require('qrcode');
const WebSocket = require('ws');
const fs = require('fs');
const path = require('path');

const WS_URL = process.env.WS_URL || 'ws://127.0.0.1:8766/?role=bridge';
const GROUP_NAME = process.env.WHATSAPP_GROUP || 'PIXI';
const LOCK_PATH = path.join(__dirname, '..', 'data', 'whatsapp_bridge.lock');

// Single-instance guard: PIXI starts this bridge automatically, so avoid a
// second copy (e.g. if an old one is still alive) hijacking the session.
function acquireLock() {
  try { fs.mkdirSync(path.dirname(LOCK_PATH), { recursive: true }); } catch {}
  try {
    const pid = parseInt(fs.readFileSync(LOCK_PATH, 'utf8').trim(), 10);
    if (pid && pid !== process.pid) {
      try {
        process.kill(pid, 0);
        console.log('[bridge] Already running (pid ' + pid + '), exiting.');
        process.exit(0);
      } catch {}
    }
  } catch {}
  try { fs.writeFileSync(LOCK_PATH, String(process.pid)); } catch {}
  const cleanup = () => {
    try {
      if (parseInt(fs.readFileSync(LOCK_PATH, 'utf8').trim(), 10) === process.pid) {
        fs.unlinkSync(LOCK_PATH);
      }
    } catch {}
  };
  process.on('exit', cleanup);
  process.on('SIGINT', () => process.exit(0));
  process.on('SIGTERM', () => process.exit(0));
}

acquireLock();

let ws = null;
let client = null;
let currentQr = null;
// Texts PIXI sent itself, so our own replies are never treated as user input.
const sentTexts = new Map();

function connectWS() {
  ws = new WebSocket(WS_URL);
  ws.on('open', () => {
    console.log('[bridge] WebSocket connected to PIXI');
    // If we have a pending QR, resend it
    if (currentQr) {
      ws.send(JSON.stringify({ type: 'qr', qr: currentQr }));
    }
  });
  ws.on('message', (data) => {
    try {
      const msg = JSON.parse(data);
      if (msg.type === 'send_message' && msg.to && msg.text) {
        sendWhatsAppMessage(msg.to, msg.text);
      } else if (msg.type === 'get_qr') {
        // Resend current QR if available
        if (currentQr) {
          ws.send(JSON.stringify({ type: 'qr', qr: currentQr }));
        }
      }
    } catch (e) {
      console.error('[bridge] Invalid WS message:', e.message);
    }
  });
  ws.on('close', () => {
    console.log('[bridge] WebSocket closed, reconnecting in 5s...');
    setTimeout(connectWS, 5000);
  });
  ws.on('error', (e) => {
    console.error('[bridge] WS error:', e.message);
  });
}

function sendWhatsAppMessage(to, text) {
  if (!client) return;
  client.sendMessage(to, text).then(() => {
    console.log('[bridge] Sent via WhatsApp to', to);
    sentTexts.set(text.trim(), Date.now());
  }).catch((e) => {
    console.error('[bridge] Failed to send WhatsApp message:', e.message);
  });
}

function sendQrToFrontend(qr) {
  QRCode.toDataURL(qr, { margin: 1, scale: 4, color: { dark: '#000000', light: '#FFFFFFFF' } })
    .then((dataUrl) => {
      currentQr = dataUrl;
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: 'qr', qr: dataUrl }));
        console.log('[bridge] Sent QR code to frontend');
      }
    })
    .catch((e) => {
      console.error('[bridge] Failed to generate QR image:', e.message);
    });
}

async function destroyClient() {
  const old = client;
  client = null;
  if (!old) return;
  try {
    await old.destroy();
  } catch (e) {
    console.error('[bridge] Failed to destroy WhatsApp client:', e.message);
  }
}

// WhatsApp Web's bleeding-edge live build can break whatsapp-web.js's internal
// module injection (WAWebSocketModel unresolved dependencies). Pin a matching
// cached build from the wppconnect wa-version archive instead.
const WEB_VERSION = process.env.WA_WEB_VERSION || '2.3000.1059767802-alpha';

function initClient() {
  client = new Client({
    authStrategy: new LocalAuth(),
    // Use the real installed Chrome user-agent (whatsapp-web.js's bundled
    // default is an old Chrome 101 UA that can stall web.whatsapp.com login).
    userAgent: false,
    // Allow slower networks more time for WhatsApp Web to become ready.
    authTimeoutMs: 60000,
    webVersion: WEB_VERSION,
    webVersionCache: {
      type: 'local',
      path: path.join(__dirname, '..', '.wwebjs_cache'),
      strict: true,
    },
    puppeteer: {
      headless: true,
      executablePath: 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
      args: ['--no-sandbox', '--disable-setuid-sandbox', '--disable-gpu'],
    },
  });

  client.on('qr', (qr) => {
    console.log('[bridge] WhatsApp QR code received');
    sendQrToFrontend(qr);
  });

  client.on('loading_screen', (percent, message) => {
    console.log(`[bridge] Loading WhatsApp Web: ${percent}% ${message || ''}`.trim());
  });

  client.on('ready', () => {
    console.log('[bridge] WhatsApp client is ready!');
    currentQr = null;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: 'ready' }));
    }
  });

  client.on('message', async (msg) => {
    // Only process messages from the PIXI group
    const chat = await msg.getChat();
    const isGroup = chat.isGroup;
    const groupName = isGroup ? chat.name : null;

    if (!isGroup || groupName !== GROUP_NAME) {
      // Ignore messages not from the PIXI group
      return;
    }

    const text = (msg.body || '').trim();
    if (!text) return;

    // A solo group posts the owner's phone messages as `fromMe`, so we accept
    // those while ignoring the replies PIXI itself just sent.
    if (msg.fromMe) {
      const sentAt = sentTexts.get(text);
      if (sentAt && Date.now() - sentAt < 15000) {
        return; // this is PIXI's own reply, never an input
      }
    }

    // Drop old bookkeeping entries.
    for (const [body, ts] of sentTexts) {
      if (Date.now() - ts > 60000) sentTexts.delete(body);
    }

    console.log(`[bridge] WhatsApp message from ${msg.author}: ${text}`);

    // Send to PIXI via WebSocket. Reply goes back to the group itself.
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({
        type: 'incoming_message',
        from: chat.id._serialized,
        author: msg.author,
        text: text,
        group: GROUP_NAME,
        timestamp: msg.timestamp,
      }));
    } else {
      console.error('[bridge] WebSocket not open, cannot forward message');
    }
  });

  client.on('auth_failure', (msg) => {
    console.error('[bridge] Auth failure:', msg);
  });

  client.on('disconnected', async (reason) => {
    console.log('[bridge] WhatsApp disconnected:', reason);
    currentQr = null;
    await destroyClient();
    // Re-initialize after disconnect
    setTimeout(initClient, 5000);
  });

  client.initialize().catch(async (e) => {
    console.error('[bridge] Failed to initialize WhatsApp client:', (e && (e.stack || e.message)) || e);
    await destroyClient();
    setTimeout(initClient, 10000);
  });
}

connectWS();
initClient();

console.log('[bridge] WhatsApp WebSocket bridge started.');
console.log('[bridge] WS URL:', WS_URL);
console.log('[bridge] Target group:', GROUP_NAME);
