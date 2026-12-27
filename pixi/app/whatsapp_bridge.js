const { Client, LocalAuth, MessageMedia } = require('whatsapp-web.js');
const QRCode = require('qrcode');
const WebSocket = require('ws');
const fs = require('fs');
const path = require('path');

const WS_URL = process.env.WS_URL || 'ws://127.0.0.1:8766/?role=bridge';
const GROUP_NAME = (process.env.WHATSAPP_GROUP || 'PIXI').trim() || 'PIXI';
// Normalize group names so trailing spaces, non-breaking spaces and zero-width
// characters in a WhatsApp group title never stop PIXI from listening.
const groupKey = (name) => String(name || '')
  .replace(/[\u200B-\u200D\uFEFF]/g, '')
  .replace(/\u00A0/g, ' ')
  .replace(/\s+/g, ' ')
  .trim()
  .toLowerCase();
const GROUP_KEY = groupKey(GROUP_NAME);
const ignoredGroups = new Set();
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
let clientReady = false;
let currentQr = null;
let consecutiveInitFailures = 0;
// Texts PIXI sent itself, so our own replies are never treated as user input.
const sentTexts = new Map();
// Voice-note ids already forwarded, preventing duplicate processing.
const seenVoiceIds = new Set();

function rememberVoiceId(id) {
  const key = String(id || '');
  if (!key) return true;
  if (seenVoiceIds.has(key)) return false;
  seenVoiceIds.add(key);
  if (seenVoiceIds.size > 400) {
    const first = seenVoiceIds.values().next().value;
    seenVoiceIds.delete(first);
  }
  return true;
}

function wsSend(payload) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    try { ws.send(JSON.stringify(payload)); return true; } catch (e) { return false; }
  }
  return false;
}

function connectWS() {
  ws = new WebSocket(WS_URL);
  ws.on('open', () => {
    console.log('[bridge] WebSocket connected to PIXI');
    // If we have a pending QR, resend it
    if (currentQr) {
      wsSend({ type: 'qr', qr: currentQr });
    }
    // If the WhatsApp client is already linked/ready, tell PIXI immediately
    // (important when the Python server restarts while this bridge stays up).
    if (clientReady) {
      wsSend({ type: 'ready' });
    }
  });
  ws.on('message', (data) => {
    try {
      const msg = JSON.parse(data);
      if (msg.type === 'send_message' && msg.to && msg.text) {
        sendWhatsAppMessage(msg.to, msg.text, msg.request_id || '');
      } else if (msg.type === 'send_media' && msg.to && msg.path) {
        sendWhatsAppMedia(msg.to, msg.path, msg.caption || '', msg.request_id || '');
      } else if (msg.type === 'get_contacts') {
        sendContactsAndGroups(msg.request_id || '');
      } else if (msg.type === 'set_group_icon') {
        setGroupIcon(msg.to, msg.path, msg.request_id || '');
      } else if (msg.type === 'get_qr') {
        if (clientReady) {
          wsSend({ type: 'ready' });
        } else if (currentQr) {
          wsSend({ type: 'qr', qr: currentQr });
        } else {
          wsSend({ type: 'status', message: 'Initializing WhatsApp Web… (this takes ~15–30 seconds)' });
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

async function sendWhatsAppMessage(to, text, requestId) {
  const reply = (ok, extra) => {
    if (!requestId) return;
    wsSend(Object.assign({ type: 'send_result', request_id: requestId, ok, to }, extra || {}));
  };
  if (!client || !clientReady) {
    reply(false, { error: 'WhatsApp is not connected yet. Link your phone from the Connect Mobile Device button.' });
    return;
  }
  try {
    let target = String(to).trim();
    // Allow phone numbers (digits) as targets: resolve them to a WhatsApp JID.
    if (!target.includes('@')) {
      const digits = target.replace(/[^\d]/g, '');
      const numberId = await client.getNumberId(digits);
      if (!numberId) {
        reply(false, { error: `The phone number +${digits} is not registered on WhatsApp.` });
        return;
      }
      target = numberId._serialized;
    }
    const sentKey = String(text).trim();
    // Record BEFORE sending so the message event (which may fire before the
    // sendMessage promise resolves) is always recognized as PIXI's own reply
    // and never treated as a new user input.
    sentTexts.set(sentKey, Date.now());
    let sent;
    try {
      sent = await client.sendMessage(target, text);
    } catch (e) {
      sentTexts.delete(sentKey);
      throw e;
    }
    console.log('[bridge] Sent via WhatsApp to', target);
    reply(true, { message_id: sent && sent.id ? sent.id._serialized : '', target });
  } catch (e) {
    console.error('[bridge] Failed to send WhatsApp message:', e.message);
    reply(false, { error: String((e && e.message) || e) });
  }
}

async function sendWhatsAppMedia(to, mediaPath, caption, requestId) {
  const reply = (ok, extra) => {
    if (!requestId) return;
    wsSend(Object.assign({ type: 'send_result', request_id: requestId, ok, to }, extra || {}));
  };
  if (!client || !clientReady) {
    reply(false, { error: 'WhatsApp is not connected yet. Link your phone from the Connect Mobile Device button.' });
    return;
  }
  try {
    const filePath = String(mediaPath || '').trim();
    if (!filePath || !fs.existsSync(filePath)) {
      reply(false, { error: 'Media file not found: ' + filePath });
      return;
    }
    let target = String(to).trim();
    if (!target.includes('@')) {
      const digits = target.replace(/[^\d]/g, '');
      const numberId = await client.getNumberId(digits);
      if (!numberId) {
        reply(false, { error: `The phone number +${digits} is not registered on WhatsApp.` });
        return;
      }
      target = numberId._serialized;
    }
    const media = MessageMedia.fromFilePath(filePath);
    const opts = {};
    const sentKey = String(caption || '').trim();
    if (sentKey) {
      opts.caption = sentKey;
      // Record BEFORE sending: the caption arrives as a fromMe message_create
      // event and must be recognized as PIXI's own outgoing media, not as a
      // new user input routed back through the agent.
      sentTexts.set(sentKey, Date.now());
    }
    let sent;
    try {
      sent = await client.sendMessage(target, media, opts);
    } catch (e) {
      if (sentKey) sentTexts.delete(sentKey);
      throw e;
    }
    console.log('[bridge] Sent media via WhatsApp to', target, '(' + path.basename(filePath) + ')');
    reply(true, { message_id: sent && sent.id ? sent.id._serialized : '', target });
  } catch (e) {
    console.error('[bridge] Failed to send WhatsApp media:', e.message);
    reply(false, { error: String((e && e.message) || e) });
  }
}

async function setGroupIcon(to, imagePath, requestId) {
  const reply = (ok, extra) => {
    if (!requestId) return;
    wsSend(Object.assign({ type: 'icon_result', request_id: requestId, ok, to }, extra || {}));
  };
  if (!client || !clientReady) {
    reply(false, { error: 'WhatsApp is not connected yet. Link your phone from the Connect Mobile Device button.' });
    return;
  }
  try {
    const target = String(to || '').trim();
    if (!target) {
      reply(false, { error: 'No group specified.' });
      return;
    }
    if (!imagePath || !fs.existsSync(imagePath)) {
      reply(false, { error: 'Icon image file not found.' });
      return;
    }
    let chat;
    try {
      chat = await client.getChatById(target);
    } catch (e) {
      chat = null;
    }
    if (!chat || !chat.isGroup) {
      reply(false, { error: 'That WhatsApp chat is not a group.' });
      return;
    }
    const media = MessageMedia.fromFilePath(imagePath);
    const ok = await chat.setPicture(media);
    if (!ok) {
      reply(false, { error: 'WhatsApp did not accept the new group icon (you may not be a group admin).' });
      return;
    }
    console.log('[bridge] Updated group icon for', chat.name || target);
    reply(true, { target: chat.id && chat.id._serialized ? chat.id._serialized : target, name: chat.name || '' });
  } catch (e) {
    console.error('[bridge] Failed to update group icon:', e.message);
    reply(false, { error: String((e && e.message) || e) });
  }
}

function contactRecord(c) {
  const id = c && c.id && c.id._serialized ? c.id._serialized : '';
  let name = (c && (c.name || c.shortName || c.pushname)) || '';
  const number = (c && c.number) ? String(c.number) : '';
  if (!name && number) name = '+' + number;
  return {
    id,
    name: String(name || '').trim(),
    pushname: String((c && c.pushname) || '').trim(),
    shortName: String((c && c.shortName) || '').trim(),
    number,
    isBusiness: !!(c && c.isBusiness),
    isMyContact: !!(c && c.isMyContact),
  };
}

async function sendContactsAndGroups(requestId) {
  const reply = (payload) => {
    if (!requestId) return;
    wsSend(Object.assign({ type: 'contacts_result', request_id: requestId }, payload));
  };
  if (!client || !clientReady) {
    reply({ ok: false, error: 'WhatsApp is not connected yet.' });
    return;
  }
  try {
    const contacts = [];
    const groups = [];
    try {
      const rawContacts = await client.getContacts();
      const seen = new Set();
      for (const c of rawContacts || []) {
        if (!c || !c.id || !c.id._serialized) continue;
        if (c.isGroup) continue;
        if (c.id._serialized === 'status@broadcast') continue;
        if (seen.has(c.id._serialized)) continue;
        seen.add(c.id._serialized);
        const rec = contactRecord(c);
        if (!rec.name && !rec.number) continue;
        contacts.push(rec);
        if (contacts.length >= 5000) break;
      }
    } catch (e) {
      console.error('[bridge] getContacts failed:', e.message);
    }
    try {
      const chats = await client.getChats();
      for (const chat of chats || []) {
        if (!chat || !chat.isGroup || !chat.id || !chat.id._serialized) continue;
        groups.push({
          id: chat.id._serialized,
          name: String(chat.name || '').trim() || 'Unnamed group',
          participants: Array.isArray(chat.participants) ? chat.participants.length : 0,
        });
      }
    } catch (e) {
      console.error('[bridge] getChats failed:', e.message);
    }
    let self = null;
    try {
      if (client.info && client.info.wid) {
        self = {
          id: client.info.wid._serialized || '',
          name: String(client.info.pushname || client.info.name || '').trim(),
          number: String(client.info.wid.user || ''),
        };
      }
    } catch {}
    console.log(`[bridge] Contacts/groups fetched: ${contacts.length} contacts, ${groups.length} groups`);
    reply({ ok: true, contacts, groups, self });
  } catch (e) {
    console.error('[bridge] Failed to fetch contacts/groups:', e.message);
    reply({ ok: false, error: String((e && e.message) || e) });
  }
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
  clientReady = false;
  if (!old) return;
  try {
    await old.destroy();
  } catch (e) {
    console.error('[bridge] Failed to destroy WhatsApp client:', e.message);
  }
}

// Only pin a WhatsApp Web build when WA_WEB_VERSION is explicitly set.
// Stale pinned builds expire on WhatsApp's servers and stall Client.inject().
const WEB_VERSION = (process.env.WA_WEB_VERSION || '').trim();

function findBrowserExecutable() {
  const candidates = [
    process.env.CHROME_PATH,
    process.env.PUPPETEER_EXECUTABLE_PATH,
    'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
    'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
    path.join(process.env.LOCALAPPDATA || '', 'Google', 'Chrome', 'Application', 'chrome.exe'),
    'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
    'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
  ].filter(Boolean);
  for (const p of candidates) {
    try {
      if (fs.existsSync(p)) return p;
    } catch {}
  }
  return undefined;
}

async function handleVoiceMessage(msg, chat, groupName) {
  const msgId = msg && msg.id && msg.id._serialized ? msg.id._serialized : '';
  const author = (msg && (msg.author || msg.from)) || '';
  try {
    console.log(`[bridge] Voice message from ${author || 'unknown'} in "${groupName}" — downloading...`);
    let media;
    try {
      media = await msg.downloadMedia();
    } catch (e) {
      console.error('[bridge] Failed to download voice message:', e.message);
      wsSend({
        type: 'incoming_voice',
        from: chat.id._serialized,
        author,
        fromMe: !!msg.fromMe,
        group: GROUP_NAME,
        message_id: msgId,
        timestamp: msg.timestamp,
        duration: msg.duration || 0,
        data: '',
        error: 'download_failed',
      });
      return;
    }
    const b64 = media && media.data ? String(media.data) : '';
    if (!b64) {
      console.error('[bridge] Voice message download returned no audio data.');
      wsSend({
        type: 'incoming_voice',
        from: chat.id._serialized,
        author,
        fromMe: !!msg.fromMe,
        group: GROUP_NAME,
        message_id: msgId,
        timestamp: msg.timestamp,
        duration: msg.duration || 0,
        data: '',
        error: 'empty_audio',
      });
      return;
    }
    const approxBytes = Math.floor(b64.length * 3 / 4);
    if (approxBytes > 24 * 1024 * 1024) {
      console.error('[bridge] Voice message too large:', approxBytes, 'bytes');
      wsSend({
        type: 'incoming_voice',
        from: chat.id._serialized,
        author,
        fromMe: !!msg.fromMe,
        group: GROUP_NAME,
        message_id: msgId,
        timestamp: msg.timestamp,
        duration: msg.duration || 0,
        data: '',
        error: 'too_large',
      });
      return;
    }
    const ok = wsSend({
      type: 'incoming_voice',
      from: chat.id._serialized,
      author,
      fromMe: !!msg.fromMe,
      group: GROUP_NAME,
      message_id: msgId,
      mimetype: (media && media.mimetype) || msg.mimetype || 'audio/ogg',
      filename: (media && media.filename) || '',
      duration: msg.duration || 0,
      timestamp: msg.timestamp,
      data: b64,
    });
    if (!ok) {
      console.error('[bridge] WebSocket not open, cannot forward voice message');
    } else {
      console.log(`[bridge] Forwarded voice message (${approxBytes} bytes, ${(media && media.mimetype) || msg.mimetype || 'audio/ogg'})`);
    }
  } catch (e) {
    console.error('[bridge] Voice message handler failed:', (e && (e.stack || e.message)) || e);
  }
}

function initClient() {
  const browserPath = findBrowserExecutable();
  const clientOpts = {
    authStrategy: new LocalAuth(),
    // Use the real installed Chrome user-agent (whatsapp-web.js's bundled
    // default is an old Chrome 101 UA that can stall web.whatsapp.com login).
    userAgent: false,
    // Allow slower networks more time for WhatsApp Web to become ready.
    authTimeoutMs: 60000,
    puppeteer: {
      headless: true,
      ...(browserPath ? { executablePath: browserPath } : {}),
      args: ['--no-sandbox', '--disable-setuid-sandbox', '--disable-gpu'],
    },
  };
  if (WEB_VERSION) {
    clientOpts.webVersion = WEB_VERSION;
    clientOpts.webVersionCache = {
      type: 'local',
      path: path.join(__dirname, '..', '.wwebjs_cache'),
      strict: true,
    };
  }
  client = new Client(clientOpts);
  wsSend({ type: 'status', message: 'Launching headless browser for WhatsApp Web…' });

  client.on('qr', (qr) => {
    consecutiveInitFailures = 0;
    console.log('[bridge] WhatsApp QR code received');
    sendQrToFrontend(qr);
  });

  client.on('loading_screen', (percent, message) => {
    const label = `Loading WhatsApp Web: ${percent}% ${message || ''}`.trim();
    console.log(`[bridge] ${label}`);
    wsSend({ type: 'status', message: label });
  });

  client.on('ready', () => {
    consecutiveInitFailures = 0;
    console.log('[bridge] WhatsApp client is ready!');
    currentQr = null;
    clientReady = true;
    wsSend({ type: 'ready' });
  });

  const handleMessage = async (msg) => {
    try {
      // Only process messages from the PIXI group
      const chat = await msg.getChat();
      if (!chat || !chat.isGroup) return;
      const groupName = chat.name || '';
      if (groupKey(groupName) !== GROUP_KEY) {
        // Log each ignored group once so a renamed/mistyped group is obvious.
        const key = String(groupName || '(unnamed group)');
        if (!ignoredGroups.has(key)) {
          ignoredGroups.add(key);
          console.log(`[bridge] Ignoring group "${key}" (listening for "${GROUP_NAME}")`);
        }
        return;
      }

      const msgId = msg.id && msg.id._serialized ? msg.id._serialized : '';
      const mimetype = String(msg.mimetype || '');
      const isVoice = !!msg.hasMedia && (
        msg.type === 'ptt' || msg.type === 'audio' || /^audio\//i.test(mimetype)
      );
      if (isVoice) {
        if (!rememberVoiceId(msgId || `${msg.timestamp || ''}:${msg.from || ''}`)) return;
        await handleVoiceMessage(msg, chat, groupName);
        return;
      }

      const text = (msg.body || '').trim();
      if (!text) return;

      // PIXI's own replies are sent from this same account (fromMe=true). The
      // user's own phone messages in the PIXI group are also fromMe=true, so we
      // accept those and only drop texts that PIXI itself just sent.
      if (msg.fromMe) {
        const sentAt = sentTexts.get(text);
        if (sentAt && Date.now() - sentAt < 60000) {
          return; // this is PIXI's own reply, never an input
        }
      }

      // Drop old bookkeeping entries.
      for (const [body, ts] of sentTexts) {
        if (Date.now() - ts > 120000) sentTexts.delete(body);
      }

      console.log(`[bridge] WhatsApp message from ${msg.author || msg.from} in "${groupName}": ${text}`);

      // Send to PIXI via WebSocket. Reply goes back to the group itself.
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({
          type: 'incoming_message',
          from: chat.id._serialized,
          author: msg.author,
          fromMe: !!msg.fromMe,
          text: text,
          group: GROUP_NAME,
          timestamp: msg.timestamp,
          message_id: msgId,
        }));
      } else {
        console.error('[bridge] WebSocket not open, cannot forward message');
      }
    } catch (e) {
      console.error('[bridge] message handler failed:', (e && (e.stack || e.message)) || e);
    }
  };

  // `message` only fires for messages from other people; messages the linked
  // phone sends to the PIXI group are `fromMe` and only fire `message_create`.
  // Listen to message_create so the owner's own messages are handled too (the
  // fromMe guard above still drops PIXI's own replies).
  client.on('message_create', handleMessage);

  client.on('auth_failure', (msg) => {
    console.error('[bridge] Auth failure:', msg);
  });

  client.on('disconnected', async (reason) => {
    console.log('[bridge] WhatsApp disconnected:', reason);
    currentQr = null;
    clientReady = false;
    await destroyClient();
    // Re-initialize after disconnect
    setTimeout(initClient, 5000);
  });

  client.initialize().catch(async (e) => {
    consecutiveInitFailures += 1;
    console.error('[bridge] Failed to initialize WhatsApp client:', (e && (e.stack || e.message)) || e);
    await destroyClient();
    // If initialization keeps timing out, the cached LocalAuth session or
    // .wwebjs_cache may be stale/corrupted — reset it once to force a fresh QR.
    if (consecutiveInitFailures >= 2) {
      consecutiveInitFailures = 0;
      console.log('[bridge] Resetting stale .wwebjs_auth/.wwebjs_cache after repeated init failures...');
      wsSend({ type: 'status', message: 'Resetting stale WhatsApp session — generating fresh QR…' });
      for (const dir of [path.join(__dirname, '..', '.wwebjs_auth'), path.join(__dirname, '..', '.wwebjs_cache')]) {
        try { fs.rmSync(dir, { recursive: true, force: true }); } catch {}
      }
    }
    setTimeout(initClient, 5000);
  });
}

connectWS();
initClient();

console.log('[bridge] WhatsApp WebSocket bridge started.');
console.log('[bridge] Web version mode:', WEB_VERSION ? `pinned (${WEB_VERSION})` : 'live (default)');
console.log('[bridge] WS URL:', WS_URL);
console.log('[bridge] Target group:', GROUP_NAME);
