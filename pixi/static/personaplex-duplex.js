/* PIXI v9.1.0 — Full-Duplex PersonaPlex Binary WebSocket Client
 *
 * Implements the unified 1-byte prefix wire protocol over /ws/personaplex/{id}:
 *   0x00 (S->C): Handshake ready signal
 *   0x01 (Bi):   24kHz Ogg/Opus audio chunks (chunked < 44 KB)
 *   0x02 (S->C): Live UTF-8 text tokens from System 1 (PersonaPlex)
 *   0x03 (Bi):   UTF-8 JSON control/intent/response channel (epoch_id cancellation)
 */
(function () {
  "use strict";

  const MAX_CHUNK = 44000;
  const encoder = new TextEncoder();
  const decoder = new TextDecoder();

  let ws = null;
  let mediaStream = null;
  let recorder = null;
  let active = false;
  let handshakeReady = false;
  let currentPersonaId = "pixi";
  let callbacks = {};
  let audioQueue = [];
  let playing = false;
  let audioCtx = null;

  function _notifyStatus(text, live) {
    if (typeof callbacks.onStatus === "function") callbacks.onStatus(text, !!live);
  }

  function _sendPrefixed(prefixByte, payloadBytes) {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    if (payloadBytes.length <= MAX_CHUNK) {
      const frame = new Uint8Array(1 + payloadBytes.length);
      frame[0] = prefixByte;
      frame.set(payloadBytes, 1);
      ws.send(frame.buffer);
      return;
    }
    for (let i = 0; i < payloadBytes.length; i += MAX_CHUNK) {
      const slice = payloadBytes.subarray(i, i + MAX_CHUNK);
      const frame = new Uint8Array(1 + slice.length);
      frame[0] = prefixByte;
      frame.set(slice, 1);
      ws.send(frame.buffer);
    }
  }

  async function _drainAudioQueue() {
    if (playing || !audioQueue.length) return;
    playing = true;
    try {
      if (!audioCtx) {
        const AC = window.AudioContext || window.webkitAudioContext;
        if (AC) audioCtx = new AC({ sampleRate: 24000 });
      }
      while (audioQueue.length && active) {
        const chunk = audioQueue.shift();
        if (!audioCtx || !chunk || !chunk.byteLength) continue;
        try {
          const decoded = await audioCtx.decodeAudioData(chunk.slice(0));
          await new Promise((resolve) => {
            const src = audioCtx.createBufferSource();
            src.buffer = decoded;
            src.connect(audioCtx.destination);
            src.onended = resolve;
            src.start();
          });
        } catch {
          // Ogg/Opus streaming chunks may require concatenation; buffer next packet
        }
      }
    } finally {
      playing = false;
    }
  }

  async function _startMicStream() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return;
    mediaStream = await navigator.mediaDevices.getUserMedia({
      audio: {
        sampleRate: 24000,
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    const mime = MediaRecorder.isTypeSupported("audio/ogg;codecs=opus")
      ? "audio/ogg;codecs=opus"
      : (MediaRecorder.isTypeSupported("audio/webm;codecs=opus") ? "audio/webm;codecs=opus" : "");
    recorder = mime ? new MediaRecorder(mediaStream, { mimeType: mime }) : new MediaRecorder(mediaStream);
    recorder.ondataavailable = async (ev) => {
      if (!active || !handshakeReady || !ev.data || ev.data.size === 0) return;
      const buf = new Uint8Array(await ev.data.arrayBuffer());
      _sendPrefixed(0x01, buf);
    };
    recorder.start(100);
  }

  function stop() {
    active = false;
    handshakeReady = false;
    audioQueue = [];
    try { if (recorder && recorder.state !== "inactive") recorder.stop(); } catch {}
    recorder = null;
    try { if (mediaStream) mediaStream.getTracks().forEach((t) => t.stop()); } catch {}
    mediaStream = null;
    try { if (ws) ws.close(); } catch {}
    ws = null;
    _notifyStatus("Full-duplex voice off", false);
  }

  async function start(personaId, opts) {
    stop();
    currentPersonaId = personaId || "pixi";
    callbacks = opts || {};
    active = true;
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${location.host}/ws/personaplex/${encodeURIComponent(currentPersonaId)}`;
    _notifyStatus("Connecting to PersonaPlex full-duplex…", false);

    return new Promise((resolve) => {
      let settled = false;
      const done = (ok, detail) => {
        if (settled) return;
        settled = true;
        resolve({ ok, detail });
      };

      try {
        ws = new WebSocket(url);
        ws.binaryType = "arraybuffer";
      } catch (err) {
        stop();
        done(false, String(err));
        return;
      }

      ws.onmessage = async (ev) => {
        if (typeof ev.data === "string") {
          try {
            const msg = JSON.parse(ev.data);
            if (msg && msg.ok === false) {
              _notifyStatus(msg.error || "PersonaPlex GPU server offline", false);
              stop();
              done(false, msg.error || "offline");
            }
          } catch {}
          return;
        }
        const raw = new Uint8Array(ev.data);
        if (!raw.length) return;
        const kind = raw[0];
        const body = raw.subarray(1);
        if (kind === 0x00) {
          handshakeReady = true;
          _notifyStatus("Live Full-Duplex PersonaPlex", true);
          try { await _startMicStream(); } catch {}
          done(true, "handshake_ok");
        } else if (kind === 0x01) {
          audioQueue.push(body.buffer.slice(body.byteOffset, body.byteOffset + body.byteLength));
          _drainAudioQueue();
        } else if (kind === 0x02) {
          const tok = decoder.decode(body);
          if (tok && typeof callbacks.onToken === "function") callbacks.onToken(tok);
        } else if (kind === 0x03) {
          try {
            const obj = JSON.parse(decoder.decode(body));
            if (typeof callbacks.onControl === "function") callbacks.onControl(obj);
          } catch {}
        }
      };

      ws.onerror = () => {
        if (!settled) done(false, "ws_error");
      };

      ws.onclose = () => {
        if (active) stop();
        if (!settled) done(false, "closed");
      };

      setTimeout(() => {
        if (!settled) done(false, "timeout");
      }, 15000);
    });
  }

  function sendControl(obj) {
    if (!ws || ws.readyState !== WebSocket.OPEN) return false;
    _sendPrefixed(0x03, encoder.encode(JSON.stringify(obj)));
    return true;
  }

  function sendIntent(text, extra) {
    return sendControl(Object.assign({ type: "user_intent", text: String(text || "") }, extra || {}));
  }

  function abort() {
    audioQueue = [];
    return sendControl({ type: "abort" });
  }

  window.PixiDuplex = {
    start,
    stop,
    sendControl,
    sendIntent,
    abort,
    isActive: () => active && handshakeReady,
  };
})();
