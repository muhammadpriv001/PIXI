const { Client, LocalAuth } = require('whatsapp-web.js');
const qrcode = require('qrcode-terminal');
const WebSocket = require('ws');

const WS_URL = process.env.WS_URL || 'ws://127.0.0.1:8766';
const GROUP_NAME = process.env.WHATSAPP_GROUP || 'PIXI';

let ws = null;
let client = null;

function connectWS() {
  ws = new WebSocket(WS_URL);
  ws.on('open', () => {
    console.log('[bridge] WebSocket connected to PIXI');
  });
  ws.on('message', (data) => {
    try {
      const msg = JSON.parse(data);
      if (msg.type === 'send_message' && msg.to && msg.text) {
        sendWhatsAppMessage(msg.to, msg.text);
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
  }).catch((e) => {
    console.error('[bridge] Failed to send WhatsApp message:', e.message);
  });
}

function initClient() {
  client = new Client({
    authStrategy: new LocalAuth(),
    puppeteer: {
      headless: false,
      executablePath: 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
      args: ['--no-sandbox', '--disable-setuid-sandbox'],
    },
  });

  client.on('qr', (qr) => {
    console.log('[bridge] WhatsApp QR code:');
    qrcode.generate(qr, { small: true });
    console.log('[bridge] Scan this QR code with WhatsApp on your phone to link.');
  });

  client.on('ready', () => {
    console.log('[bridge] WhatsApp client is ready!');
  });

  client.on('message', async (msg) => {
    // Only process messages from the PIXI group or direct messages
    const chat = await msg.getChat();
    const isGroup = chat.isGroup;
    const groupName = isGroup ? chat.name : null;

    if (!isGroup || groupName !== GROUP_NAME) {
      // Ignore messages not from the PIXI group
      return;
    }

    if (msg.fromMe) {
      // Ignore our own messages
      return;
    }

    const text = msg.body.trim();
    if (!text) return;

    console.log(`[bridge] WhatsApp message from ${msg.author}: ${text}`);

    // Send to PIXI via WebSocket
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({
        type: 'incoming_message',
        from: msg.author,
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

  client.on('disconnected', (reason) => {
    console.log('[bridge] WhatsApp disconnected:', reason);
    client = null;
  });

  client.initialize().catch((e) => {
    console.error('[bridge] Failed to initialize WhatsApp client:', e.message);
    setTimeout(initClient, 10000);
  });
}

connectWS();
initClient();

console.log('[bridge] WhatsApp WebSocket bridge started.');
console.log('[bridge] WS URL:', WS_URL);
console.log('[bridge] Target group:', GROUP_NAME);
