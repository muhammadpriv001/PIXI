/* ==========================================================================
   PIXI shared Vision Core (New Mode / Character Workspace Mode / AR Mode)
   One camera stream, one real-time sampler, one recording state machine and
   one media client shared by every view in the SPA.
   States: IDLE -> INITIALIZING -> RECORDING -> STOPPING -> PROCESSING ->
           COMPLETED / FAILED -> IDLE
   ========================================================================== */
(function () {
  "use strict";

  const REC = ["IDLE", "INITIALIZING", "RECORDING", "STOPPING", "PROCESSING", "COMPLETED", "FAILED"];
  const PREF_KEY = "pixi_camera_id";
  const LABEL_KEY = "pixi_camera_label";

  const state = {
    stream: null,
    streamPromise: null,
    owners: new Set(),
    videos: new Map(), // owner -> HTMLVideoElement
    deviceId: "",
    deviceLabel: "",
    cameras: [],
    sourceEnv: "main",
    sessionId: "",
    recording: { state: "IDLE", startedAt: 0, error: "", mediaId: "", source: "" },
    recorder: null,
    chunks: [],
    recMime: "",
    recStopping: false,
    samplerTimer: 0,
    sampling: false,
    lastFrameAt: 0,
    framesSent: 0,
    context: null,
    ws: null,
    wsRetry: 800,
    listeners: new Map(),
    cameraStatus: "idle",
    ready: false,
    assistantIdleTimer: 0,
  };

  function emit(name, detail) {
    const set = state.listeners.get(name);
    if (set) {
      for (const fn of Array.from(set)) {
        try { fn(detail); } catch (err) { console.warn("[PIXIVision] listener failed", name, err); }
      }
    }
  }

  function on(name, fn) {
    if (!state.listeners.has(name)) state.listeners.set(name, new Set());
    state.listeners.get(name).add(fn);
    return () => state.listeners.get(name)?.delete(fn);
  }

  function uid() {
    if (!state.sessionId) {
      state.sessionId = "vs-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8);
    }
    return state.sessionId;
  }

  function authHeaders(extra) {
    const h = Object.assign({}, extra || {});
    try {
      const tok = sessionStorage.getItem("pixi_token") || localStorage.getItem("pixi_token") || "";
      if (tok) h["X-Pixi-Token"] = tok;
    } catch (_) { /* ignore */ }
    return h;
  }

  async function jsonFetch(url, opts) {
    const res = await fetch(url, Object.assign({ headers: authHeaders() }, opts || {}));
    let data = null;
    try { data = await res.json(); } catch (_) { data = null; }
    if (!res.ok) {
      const msg = (data && (data.detail || data.error)) || `Request failed (${res.status})`;
      const err = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  /* ------------------------------------------------------------------ */
  /* status + events                                                     */
  /* ------------------------------------------------------------------ */
  async function refreshStatus() {
    try {
      const data = await jsonFetch("/api/vision/status");
      if (data && data.camera) {
        const srvId = data.camera.device_id || "";
        if (!state.deviceId && srvId) {
          state.deviceId = srvId;
          state.deviceLabel = data.camera.device_label || "";
        }
      }
      if (data && data.recording && data.recording.state && !state.recorder) {
        // Recover an authoritative server state only when no local recorder owns it.
        if (state.recording.state === "IDLE" && ["IDLE", "COMPLETED", "FAILED"].includes(data.recording.state)) {
          state.recording.state = data.recording.state;
        }
      }
      state.ready = true;
      emit("status", data);
      return data;
    } catch (err) {
      console.warn("[PIXIVision] status failed:", err.message);
      return null;
    }
  }

  function connectEvents() {
    try {
      const proto = location.protocol === "https:" ? "wss:" : "ws:";
      const ws = new WebSocket(`${proto}//${location.host}/ws`);
      state.ws = ws;
      ws.onopen = () => { state.wsRetry = 800; };
      ws.onmessage = (ev) => {
        let data = null;
        try { data = JSON.parse(ev.data); } catch (_) { return; }
        if (!data || data.type !== "vision.command") return;
        handleRemoteCommand(data).catch((err) => console.warn("[PIXIVision] remote command failed", err));
      };
      ws.onclose = () => {
        if (state.ws !== ws) return;
        state.ws = null;
        setTimeout(connectEvents, state.wsRetry);
        state.wsRetry = Math.min(8000, state.wsRetry * 1.6);
      };
      ws.onerror = () => { try { ws.close(); } catch (_) { /* ignore */ } };
    } catch (err) {
      console.warn("[PIXIVision] events unavailable", err);
    }
  }

  async function handleRemoteCommand(data) {
    const action = String(data.action || "").toLowerCase();
    if (action === "activate") {
      await activateOnDemand(data);
    } else if (action === "deactivate") {
      releaseAssistantStream();
    } else if (action === "capture") {
      const item = await capturePhoto({ source: "ar" });
      if (item) await jsonFetch("/api/vision/context").catch(() => null);
    } else if (action === "record_start") {
      const recSource = String(data.source_env || data.source || state.sourceEnv || "main");
      await startRecording(recSource);
    } else if (action === "record_stop") {
      await stopRecording();
    } else if (action === "captured" && data.item) {
      emit("remote-media", data.item);
    }
  }

  /* ------------------------------------------------------------------ */
  /* camera stream (shared, reference-counted)                           */
  /* ------------------------------------------------------------------ */
  function loadPrefs() {
    try {
      state.deviceId = localStorage.getItem(PREF_KEY) || "";
      state.deviceLabel = localStorage.getItem(LABEL_KEY) || "";
    } catch (_) { /* ignore */ }
  }

  function savePrefs() {
    try {
      if (state.deviceId) {
        localStorage.setItem(PREF_KEY, state.deviceId);
        localStorage.setItem(LABEL_KEY, state.deviceLabel || "");
      } else {
        localStorage.removeItem(PREF_KEY);
        localStorage.removeItem(LABEL_KEY);
      }
    } catch (_) { /* ignore */ }
  }

  function constraints(deviceId) {
    const video = { width: { ideal: 1280 }, height: { ideal: 720 } };
    if (deviceId) video.deviceId = { exact: deviceId };
    return { video, audio: false };
  }

  async function postCameraStatus(status, error) {
    state.cameraStatus = status;
    emit("camera-status", { status, error: error || "" });
    try {
      await jsonFetch("/api/vision/camera/status", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status, error: error || "", source: state.sourceEnv || "main" }),
      });
    } catch (_) { /* backend hint is best-effort */ }
  }

  async function acquireStream(forceRestart) {
    if (state.stream && state.stream.active && !forceRestart) return state.stream;
    if (state.streamPromise && !forceRestart) return state.streamPromise;
    if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
      const err = new Error("Camera API not available in this browser.");
      await postCameraStatus("error", err.message);
      throw err;
    }
    state.streamPromise = (async () => {
      await postCameraStatus("requesting");
      let stream;
      try {
        stream = await navigator.mediaDevices.getUserMedia(constraints(state.deviceId));
      } catch (err) {
        if (state.deviceId) {
          // The remembered device may be unplugged: fall back to the default camera.
          try {
            state.deviceId = "";
            state.deviceLabel = "";
            savePrefs();
            stream = await navigator.mediaDevices.getUserMedia(constraints(""));
            try {
              await jsonFetch("/api/vision/camera/select", {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ device_id: "", label: "" }),
              });
            } catch (_) { /* ignore */ }
          } catch (err2) {
            await postCameraStatus("error", err2.message || "Camera unavailable");
            throw err2;
          }
        } else {
          await postCameraStatus("error", err.message || "Camera unavailable");
          throw err;
        }
      }
      state.stream = stream;
      const track = stream.getVideoTracks()[0];
      if (track) {
        track.addEventListener("ended", () => {
          if (state.recording.state !== "IDLE") failRecording("Camera stream ended.");
          emit("stream-ended");
        });
        const settings = track.getSettings ? track.getSettings() : {};
        const devId = settings.deviceId || state.deviceId || "";
        const label = (track.label || state.deviceLabel || "Camera").slice(0, 120);
        const changed = devId && devId !== state.deviceId;
        if (changed) {
          state.deviceId = devId;
          state.deviceLabel = label;
          savePrefs();
          try {
            await jsonFetch("/api/vision/camera/select", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ device_id: devId, label }),
            });
          } catch (_) { /* ignore */ }
        }
      }
      for (const [owner, video] of state.videos.entries()) {
        // Reattach every active owner video (including the dedicated recorder
        // hidden video) when the shared stream is (re)acquired.
        if (!state.owners.has(owner)) continue;
        attachVideo(video, owner);
      }
      await postCameraStatus("active");
      emit("stream", stream);
      return stream;
    })();
    try {
      return await state.streamPromise;
    } finally {
      state.streamPromise = null;
    }
  }

  async function getStream(owner) {
    const key = owner || "main";
    state.owners.add(key);
    try {
      return await acquireStream(false);
    } catch (err) {
      state.owners.delete(key);
      emit("error", err);
      throw err;
    }
  }

  function releaseStream(owner) {
    const key = owner || "main";
    state.owners.delete(key);
    const video = state.videos.get(key);
    if (video) {
      try { video.pause(); } catch (_) { /* ignore */ }
      video.srcObject = null;
      if (video.dataset && video.dataset.pixiTransient) {
        try { video.remove(); } catch (_) { /* ignore */ }
      }
    }
    state.videos.delete(key);
    if (!state.owners.size && state.stream) {
      // An active recording owns its own persistent "recorder" stream owner
      // and hidden video. Never let AR/assistant/chat cleanup tear it down
      // while the recording lifecycle is still running.
      if (["INITIALIZING", "RECORDING", "STOPPING", "PROCESSING"].includes(state.recording.state)) return;
      for (const t of state.stream.getTracks()) { try { t.stop(); } catch (_) { /* ignore */ } }
      state.stream = null;
      stopSampler();
      postCameraStatus("idle");
      emit("stream", null);
    }
  }

  function attachVideo(videoEl, owner) {
    if (!videoEl) return;
    const key = owner || "main";
    state.videos.set(key, videoEl);
    if (state.stream) {
      if (videoEl.srcObject !== state.stream) videoEl.srcObject = state.stream;
      videoEl.muted = true;
      videoEl.playsInline = true;
      const p = videoEl.play();
      if (p && p.catch) p.catch(() => { /* autoplay may need a gesture */ });
    }
  }

  /* ------------------------------------------------------------------ */
  /* autonomous on-demand activation (system decides to open the camera) */
  /* ------------------------------------------------------------------ */
  function ensureHiddenVideo(owner) {
    const key = owner || "assistant";
    let video = state.videos.get(key);
    if (video) return video;
    video = document.createElement("video");
    video.muted = true;
    video.playsInline = true;
    video.autoplay = true;
    video.dataset.pixiTransient = "1";
    video.setAttribute("aria-hidden", "true");
    video.tabIndex = -1;
    video.style.cssText = "position:fixed;left:-9999px;top:-9999px;width:1px;height:1px;opacity:0;pointer-events:none;";
    (document.body || document.documentElement).appendChild(video);
    attachVideo(video, key);
    return video;
  }

  function waitVideoReady(video, timeoutMs) {
    return new Promise((resolve) => {
      if (!video) return resolve(false);
      const ok = () => video.readyState >= 2 && video.videoWidth > 0 && video.videoHeight > 0;
      if (ok()) return resolve(true);
      let done = false;
      const cleanup = () => {
        window.clearTimeout(timer);
        video.removeEventListener("loadeddata", onReady);
        video.removeEventListener("playing", onReady);
        video.removeEventListener("resize", onReady);
      };
      const finish = (value) => {
        if (done) return;
        done = true;
        cleanup();
        resolve(value);
      };
      const onReady = () => { if (ok()) finish(true); };
      const timer = window.setTimeout(() => finish(ok()), Math.max(500, Number(timeoutMs) || 6000));
      video.addEventListener("loadeddata", onReady);
      video.addEventListener("playing", onReady);
      video.addEventListener("resize", onReady);
      try {
        const p = video.play();
        if (p && p.catch) p.catch(() => { /* muted autoplay is normally allowed */ });
      } catch (_) { /* ignore */ }
      // Poll as a fallback for browsers that don't fire media events on hidden videos.
      const poll = window.setInterval(() => {
        if (ok()) {
          window.clearInterval(poll);
          finish(true);
        } else if (done) {
          window.clearInterval(poll);
        }
      }, 120);
      window.setTimeout(() => window.clearInterval(poll), Math.max(500, Number(timeoutMs) || 6000) + 50);
    });
  }

  async function ensureOwnerStream(owner, options) {
    const key = String(owner || "assistant");
    const opts = options || {};
    const video = ensureHiddenVideo(key);
    try {
      const stream = await getStream(key);
      if (!stream) throw new Error("Camera stream unavailable.");
      attachVideo(video, key);
      startSampler();
      const ready = await waitVideoReady(video, opts.timeoutMs || 6000);
      if (!ready) throw new Error("The camera opened but no video frames arrived in time.");
      return { owner: key, stream, video };
    } catch (err) {
      try { releaseStream(key); } catch (_) { /* ignore */ }
      throw err;
    }
  }

  function releaseAssistantStream() {
    if (state.assistantIdleTimer) {
      window.clearTimeout(state.assistantIdleTimer);
      state.assistantIdleTimer = 0;
    }
    try { releaseStream("assistant"); } catch (_) { /* ignore */ }
    emit("assistant-released", { at: Date.now() });
  }

  async function activateOnDemand(data) {
    const opts = data || {};
    const sourceEnv = String(opts.source_env || "main").toLowerCase();
    if (["main", "ar", "workspace"].includes(sourceEnv)) setSourceEnv(sourceEnv);
    const idle = Math.max(3, Number(opts.idle_seconds) || 45);
    if (state.assistantIdleTimer) {
      window.clearTimeout(state.assistantIdleTimer);
      state.assistantIdleTimer = 0;
    }
    try {
      await ensureOwnerStream("assistant", { timeoutMs: 6000 });
      emit("assistant-activated", { sourceEnv: state.sourceEnv, idleSeconds: idle, at: Date.now() });
    } catch (err) {
      emit("error", err);
    } finally {
      state.assistantIdleTimer = window.setTimeout(() => {
        state.assistantIdleTimer = 0;
        try { releaseStream("assistant"); } catch (_) { /* ignore */ }
        emit("assistant-released", { at: Date.now() });
      }, idle * 1000);
    }
  }

  async function listCameras() {
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      const seen = new Set();
      state.cameras = [];
      for (const d of devices) {
        if (d.kind !== "videoinput" || !d.deviceId || seen.has(d.deviceId)) continue;
        seen.add(d.deviceId);
        state.cameras.push({ deviceId: d.deviceId, label: (d.label || "").trim() || `Camera ${state.cameras.length + 1}` });
      }
    } catch (_) {
      state.cameras = [];
    }
    emit("cameras", state.cameras);
    return state.cameras;
  }

  async function selectCamera(deviceId, label) {
    state.deviceId = String(deviceId || "");
    const found = state.cameras.find((c) => c.deviceId === state.deviceId);
    state.deviceLabel = String(label || (found && found.label) || "");
    savePrefs();
    try {
      await jsonFetch("/api/vision/camera/select", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ device_id: state.deviceId, label: state.deviceLabel }),
      });
    } catch (_) { /* local selection still applies */ }
    emit("camera", { deviceId: state.deviceId, label: state.deviceLabel });
    const active = state.stream && state.stream.active;
    if (active) {
      if (state.recording.state !== "IDLE" && state.recording.state !== "COMPLETED" && state.recording.state !== "FAILED") {
        emit("error", new Error("Stop recording before switching cameras."));
        return false;
      }
      for (const t of state.stream.getTracks()) { try { t.stop(); } catch (_) { /* ignore */ } }
      state.stream = null;
      emit("stream", null);
      try {
        await acquireStream(true);
      } catch (err) {
        emit("error", err);
        return false;
      }
    }
    return true;
  }

  /* ------------------------------------------------------------------ */
  /* real-time sampler (shared, throttled, non-blocking)                 */
  /* ------------------------------------------------------------------ */
  function setSourceEnv(env) {
    const clean = String(env || "main").toLowerCase();
    if (!["main", "ar", "workspace"].includes(clean)) return;
    if (state.sourceEnv === clean) return;
    state.sourceEnv = clean;
    emit("source-env", clean);
  }

  function startSampler() {
    if (state.samplerTimer) return;
    const interval = 500; // 2 Hz ceiling; server also throttles
    state.samplerTimer = window.setInterval(() => {
      sampleOnce().catch(() => { /* ignore frame failure */ });
    }, interval);
  }

  function stopSampler() {
    if (state.samplerTimer) {
      clearInterval(state.samplerTimer);
      state.samplerTimer = 0;
    }
  }

  function pickVideo() {
    const pref = state.videos.get("recorder") || state.videos.get(state.sourceEnv) || state.videos.get("ar") || state.videos.get("main") || state.videos.get("workspace");
    if (pref && pref.readyState >= 2 && pref.videoWidth) return pref;
    for (const v of state.videos.values()) {
      if (v && v.readyState >= 2 && v.videoWidth) return v;
    }
    const dom = document.querySelector("#ar-smart-camera.on") || document.querySelector("#ar-smart-camera")
      || document.querySelector("#ar-camera.on") || document.querySelector("#ar-camera");
    if (dom && dom.readyState >= 2 && dom.videoWidth) return dom;
    return null;
  }

  async function sampleOnce() {
    if (state.sampling) return;
    if (!state.stream || !state.stream.active) return;
    if (document.hidden && state.sourceEnv !== "ar" && !state.owners.has("assistant")) return;
    const video = pickVideo();
    if (!video) return;
    state.sampling = true;
    try {
      const w = 640;
      const h = Math.max(1, Math.round((video.videoHeight || 360) * (w / (video.videoWidth || 640))));
      const canvas = sampleCanvas || (sampleCanvas = document.createElement("canvas"));
      canvas.width = w;
      canvas.height = h;
      const ctx = canvas.getContext("2d");
      ctx.drawImage(video, 0, 0, w, h);
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.72));
      if (!blob) return;
      const fd = new FormData();
      fd.append("file", blob, "frame.jpg");
      fd.append("frame_id", String(Date.now()));
      fd.append("camera_id", state.deviceId || "");
      fd.append("source_env", state.sourceEnv || "main");
      fd.append("session_id", uid());
      fd.append("timestamp", String(Date.now() / 1000));
      const data = await jsonFetch("/api/vision/frame", { method: "POST", body: fd });
      state.framesSent += 1;
      state.lastFrameAt = Date.now();
      if (data && data.ok) {
        state.context = data;
        emit("context", data);
      }
    } finally {
      state.sampling = false;
    }
  }
  let sampleCanvas = null;

  /* ------------------------------------------------------------------ */
  /* capture                                                             */
  /* ------------------------------------------------------------------ */
  async function transition(target, extra) {
    try {
      const data = await jsonFetch("/api/vision/recording/transition", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.assign({ state: target, source: state.sourceEnv || "main" }, extra || {})),
      });
      return data && data.recording ? data.recording : null;
    } catch (err) {
      emit("error", err);
      return null;
    }
  }

  function setRecordingLocal(next, detail) {
    state.recording = Object.assign({}, state.recording, { state: next }, detail || {});
    state.recording.state = next;
    emit("recording", Object.assign({}, state.recording));
  }

  async function capturePhoto(opts) {
    const options = opts || {};
    let video = options.videoEl || pickVideo();
    let tempOwner = "";
    if (!video || video.readyState < 2 || !video.videoWidth) {
      // Manual or tool-driven capture can open the shared camera itself
      // instead of requiring the user to start a camera preview first.
      const owner = "capture-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 6);
      try {
        const res = await ensureOwnerStream(owner, { timeoutMs: 6000 });
        tempOwner = owner;
        video = res.video;
      } catch (err) {
        emit("error", err instanceof Error ? err : new Error("Camera is not ready yet."));
        return null;
      }
    }
    try {
      const w = Math.min(1920, video.videoWidth || 1280);
      const h = Math.max(1, Math.round((video.videoHeight || 720) * (w / (video.videoWidth || 1280))));
      const canvas = document.createElement("canvas");
      canvas.width = w;
      canvas.height = h;
      canvas.getContext("2d").drawImage(video, 0, 0, w, h);
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.92));
      if (!blob) { emit("error", new Error("Could not encode the photo.")); return null; }
      let dataUrl = "";
      try { dataUrl = canvas.toDataURL("image/jpeg", 0.72); } catch (_) { /* ignore */ }
      emit("capture-preview", { dataUrl, at: Date.now() });
      const fd = new FormData();
      fd.append("file", blob, `capture-${Date.now()}.jpg`);
      fd.append("media_type", "image");
      fd.append("source_env", options.source || state.sourceEnv || "main");
      fd.append("camera_device_id", state.deviceId || "");
      fd.append("camera_label", state.deviceLabel || "");
      fd.append("description", options.description || "");
      try {
        const data = await jsonFetch("/api/media/upload", { method: "POST", body: fd });
        const item = data && data.item;
        if (item) {
          emit("media-saved", item);
          emit("capture-complete", item);
        }
        return item || null;
      } catch (err) {
        emit("error", err);
        return null;
      }
    } finally {
      if (tempOwner) {
        try { releaseStream(tempOwner); } catch (_) { /* ignore */ }
      }
    }
  }

  /* ------------------------------------------------------------------ */
  /* recording state machine                                             */
  /* ------------------------------------------------------------------ */
  function pickMime() {
    const candidates = ["video/webm;codecs=vp9", "video/webm;codecs=vp8", "video/webm", "video/mp4"];
    for (const m of candidates) {
      try { if (window.MediaRecorder && MediaRecorder.isTypeSupported(m)) return m; } catch (_) { /* ignore */ }
    }
    return "";
  }

  async function startRecording(source) {
    const cur = state.recording.state;
    if (["INITIALIZING", "RECORDING", "STOPPING", "PROCESSING"].includes(cur)) return false;
    if (typeof window.MediaRecorder === "undefined") {
      emit("error", new Error("Recording is not supported in this browser."));
      return false;
    }
    setRecordingLocal("INITIALIZING", { startedAt: Date.now(), error: "", mediaId: "", source: source || state.sourceEnv || "main" });
    await transition("INITIALIZING");
    try {
      // Recording holds its own dedicated shared-stream owner and hidden video
      // so character tasks, AR view changes, assistant idle release or chat
      // activity never interrupt an in-progress recording.
      const owned = await ensureOwnerStream("recorder", { timeoutMs: 6000 });
      const stream = owned.stream;
      const mime = pickMime();
      const recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
      state.recorder = recorder;
      state.chunks = [];
      state.recMime = recorder.mimeType || mime || "video/webm";
      state.recStopping = false;
      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) state.chunks.push(ev.data);
      };
      recorder.onerror = (ev) => {
        const msg = (ev && ev.error && ev.error.message) || "Recorder error.";
        failRecording(msg);
      };
      recorder.onstart = async () => {
        setRecordingLocal("RECORDING", { startedAt: Date.now() });
        await transition("RECORDING");
      };
      recorder.onstop = () => {
        finishRecording().catch((err) => failRecording(err.message || "Could not save recording."));
      };
      recorder.start(250);
      // Some browsers do not fire onstart immediately; confirm state.
      setTimeout(() => {
        if (state.recording.state === "INITIALIZING" && state.recorder === recorder) {
          setRecordingLocal("RECORDING", { startedAt: Date.now() });
          transition("RECORDING");
        }
      }, 350);
      return true;
    } catch (err) {
      failRecording(err.message || "Could not start recording.");
      return false;
    }
  }

  async function stopRecording() {
    const cur = state.recording.state;
    const rec = state.recorder;
    if (!rec || !["RECORDING", "INITIALIZING"].includes(cur)) return false;
    if (state.recStopping) return false;
    state.recStopping = true;
    setRecordingLocal("STOPPING");
    await transition("STOPPING");
    try {
      if (rec.state !== "inactive") rec.stop();
      else finishRecording().catch((err) => failRecording(err.message || "Could not save recording."));
    } catch (err) {
      failRecording(err.message || "Could not stop recording.");
    }
    return true;
  }

  async function toggleRecording(source) {
    const cur = state.recording.state;
    if (["INITIALIZING", "RECORDING"].includes(cur)) return stopRecording();
    if (["STOPPING", "PROCESSING"].includes(cur)) return false;
    return startRecording(source);
  }

  function releaseRecorderOwner() {
    try { releaseStream("recorder"); } catch (_) { /* ignore */ }
  }

  async function finishRecording() {
    if (state.recording.state !== "STOPPING") {
      setRecordingLocal("STOPPING");
      await transition("STOPPING");
    }
    setRecordingLocal("PROCESSING");
    await transition("PROCESSING");
    const chunks = state.chunks.slice();
    state.chunks = [];
    state.recorder = null;
    if (!chunks.length) { failRecording("Recording was empty."); return; }
    const type = state.recMime || "video/webm";
    const ext = type.includes("mp4") ? "mp4" : "webm";
    const blob = new Blob(chunks, { type });
    const startedAt = state.recording.startedAt || Date.now();
    const duration = Math.max(0.1, (Date.now() - startedAt) / 1000);
    const fd = new FormData();
    fd.append("file", blob, `recording-${Date.now()}.${ext}`);
    fd.append("media_type", "video");
    fd.append("duration", String(duration.toFixed(2)));
    fd.append("source_env", state.recording.source || state.sourceEnv || "main");
    fd.append("camera_device_id", state.deviceId || "");
    fd.append("camera_label", state.deviceLabel || "");
    try {
      const data = await jsonFetch("/api/media/upload", { method: "POST", body: fd });
      const item = data && data.item;
      setRecordingLocal("COMPLETED", { mediaId: (item && item.id) || "", error: "" });
      await transition("COMPLETED", { duration, media_id: (item && item.id) || "" });
      releaseRecorderOwner();
      if (item) {
        emit("media-saved", item);
        emit("recording-complete", { item, duration });
      }
      window.setTimeout(async () => {
        if (state.recording.state === "COMPLETED") {
          setRecordingLocal("IDLE", { mediaId: "", error: "" });
          await transition("IDLE");
        }
      }, 1400);
    } catch (err) {
      failRecording(err.message || "Could not upload the recording.");
    }
  }

  function failRecording(message) {
    const msg = String(message || "Recording failed.").slice(0, 300);
    const rec = state.recorder;
    state.recorder = null;
    if (rec) {
      try {
        rec.ondataavailable = null;
        rec.onstop = null;
        rec.onerror = null;
        if (rec.state !== "inactive") rec.stop();
      } catch (_) { /* ignore */ }
    }
    state.chunks = [];
    state.recStopping = false;
    setRecordingLocal("FAILED", { error: msg });
    transition("FAILED", { error: msg }).catch(() => null);
    releaseRecorderOwner();
    emit("error", new Error(msg));
    window.setTimeout(async () => {
      if (state.recording.state === "FAILED") {
        setRecordingLocal("IDLE", { error: "" });
        await transition("IDLE");
      }
    }, 1800);
  }

  function elapsedSeconds() {
    const r = state.recording;
    if (!r.startedAt || !["INITIALIZING", "RECORDING", "STOPPING", "PROCESSING"].includes(r.state)) return 0;
    return Math.max(0, Math.floor((Date.now() - r.startedAt) / 1000));
  }

  /* ------------------------------------------------------------------ */
  /* media library client                                                */
  /* ------------------------------------------------------------------ */
  async function listMedia(filters) {
    const params = new URLSearchParams();
    const f = filters || {};
    for (const key of ["date", "type", "q", "subject", "limit", "offset"]) {
      if (f[key] !== undefined && f[key] !== null && String(f[key]) !== "") params.set(key, String(f[key]));
    }
    if (f.media_type && !params.has("type")) params.set("type", f.media_type);
    const data = await jsonFetch(`/api/media?${params.toString()}`);
    return data && Array.isArray(data.items) ? data.items : [];
  }

  async function getMedia(id) {
    const data = await jsonFetch(`/api/media/${encodeURIComponent(id)}`);
    return data && data.item ? data.item : null;
  }

  async function deleteMedia(id) {
    const data = await jsonFetch(`/api/media/${encodeURIComponent(id)}`, { method: "DELETE" });
    emit("media-deleted", { id });
    return data;
  }

  async function updateMedia(id, fields) {
    const data = await jsonFetch(`/api/media/${encodeURIComponent(id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields || {}),
    });
    if (data && data.item) emit("media-updated", data.item);
    return data && data.item;
  }

  /* ------------------------------------------------------------------ */
  /* boot                                                                */
  /* ------------------------------------------------------------------ */
  function init() {
    if (state.booted) return;
    state.booted = true;
    loadPrefs();
    uid();
    connectEvents();
    refreshStatus();
    if (document.visibilityState === "visible") startSampler();
    document.addEventListener("visibilitychange", () => {
      if (document.hidden && !state.owners.has("assistant")) stopSampler();
      else if (state.stream && state.stream.active) startSampler();
    });
    // The sampler always runs while a stream is held so the LLM gets context.
    const ensureSampler = () => { if (state.stream && state.stream.active) startSampler(); };
    on("stream", (s) => { if (s) startSampler(); else stopSampler(); });
    window.setInterval(ensureSampler, 2000);
  }

  window.PIXIVision = {
    RECORDING_STATES: REC,
    state,
    init,
    on,
    emit,
    uid,
    session: uid,
    getStream,
    releaseStream,
    attachVideo,
    activateOnDemand,
    releaseAssistantStream,
    ensureOwnerStream,
    listCameras,
    selectCamera,
    setSourceEnv,
    startSampler,
    stopSampler,
    sampleOnce,
    capturePhoto,
    startRecording,
    stopRecording,
    toggleRecording,
    elapsedSeconds,
    recordingOwner: "recorder",
    listMedia,
    getMedia,
    deleteMedia,
    updateMedia,
    refreshStatus,
    status: () => state,
    context: () => state.context,
    CameraSelector: {
      get deviceId() { return state.deviceId; },
      get label() { return state.deviceLabel; },
    },
  };

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init, { once: true });
  else init();
})();
