/* PIXI - holographic desktop companion front end */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const S = {
  token: sessionStorage.getItem("pixi_token") || "",
  partial: "",
  personaId: null,
  personas: [],
  editing: null,
  tts: localStorage.getItem("pixi_tts") !== "0",
  lang: localStorage.getItem("pixi_lang") || "auto",
  needsSetup: true,
  faceEnrolled: false,
  faceRequired: false,
  hasPin: false,
  appLock: false,
  onboarded: false,
  voiceCount: 0,
  voiceDir: "",
  setupSamples: [],
  busy: false,
  ws: null,
  wsRetry: null,
  micStop: null,
  awareness: false,
  awarenessTimer: null,
  clockTimer: null,
  hubRot: { x: 56, z: -42, zoom: 1 },
  hubDragging: null,
  ob: { step: 1, faceShots: [], faceUploaded: false, voiceReady: false, busy: false },
  avatars: [],
  selectedAvatar: "/static/avatars/pixi.webp",
};

const VOICE_CATALOG = [
  { id: "pixi",  label: "Pixi - female, warm (Friday-like)",   gender: "female", hint: ["zira","aria","jenny","samantha","victoria","google uk english female","female"], rate: 1.02, pitch: 1.12, volume: 1 },
  { id: "atlas", label: "Atlas - male, British (JARVIS-like)",  gender: "male",   hint: ["george","ryan","daniel","google uk english male","brian","guy","english united kingdom","male"], rate: 0.96, pitch: 0.88, volume: 1 },
  { id: "nova",  label: "Nova - female, bright",               gender: "female", hint: ["ava","sara","libby","hazel","emma","google us english","female"], rate: 1.08, pitch: 1.18, volume: 1 },
  { id: "mira",  label: "Mira - female, calm",                 gender: "female", hint: ["sonia","natasha","susan","linda","serena","female"], rate: 0.96, pitch: 1.04, volume: 0.98 },
  { id: "ember", label: "Ember - female, bold",                gender: "female", hint: ["michelle","jenny","aria","female"], rate: 1.04, pitch: 1.08, volume: 1 },
  { id: "sage",  label: "Sage - neutral, steady",              gender: "neutral",hint: ["alex","davis","mark","guy","male"], rate: 0.98, pitch: 0.96, volume: 1 },
];

function voiceProfileFor(persona) {
  const id = (persona?.voice_id || persona?.id || "pixi").toLowerCase();
  return VOICE_CATALOG.find(v => v.id === id) || VOICE_CATALOG.find(v => id.includes("atlas") ? v.id==="atlas" : id.includes("nova") ? v.id==="nova" : id.includes("mira") ? v.id==="mira" : false) || VOICE_CATALOG[0];
}

function pickBrowserVoice(profile) {
  const voices = window.speechSynthesis ? window.speechSynthesis.getVoices() : [];
  if (!voices.length) return null;
  const lang = (LANG_LOCALE[S.lang] || "en-US").toLowerCase();
  const hints = profile.hint || [];
  let best = null, bestScore = -999;
  for (const v of voices) {
    const name = (v.name || "").toLowerCase();
    const vl = (v.lang || "").toLowerCase();
    let score = 0;
    if (vl === lang) score += 8;
    else if (vl.startsWith(lang.slice(0,2))) score += 5;
    else if (vl.startsWith("en")) score += 3;
    hints.forEach((h, i) => { if (name.includes(h) || vl.includes(h)) score += (hints.length - i) * 1.4; });
    if (profile.gender === "male" && /(david|mark|george|daniel|guy|ryan|james|brian|male)/.test(name)) score += 4;
    if (profile.gender === "female" && /(zira|jenny|aria|sara|sonia|ava|hazel|libby|samantha|victoria|susan|female)/.test(name)) score += 4;
    if (profile.id === "atlas" && /(en-gb|united kingdom|british)/.test(name + " " + vl)) score += 8;
    if (score > bestScore) { bestScore = score; best = v; }
  }
  return best;
}

function avatarFace(url) {
  if (!url) return "";
  if (url.includes("-face.") || url.endsWith("/face.webp")) return url;
  if (url.endsWith("/avatar.webp")) return url.replace(/\/avatar\.webp$/, "/face.webp");
  if (url.includes("/images/")) return url.replace(/\/[^\/]+\.webp$/, "/face.webp");
  return url.replace(/\.webp(\?|$)/, "-face.webp");
}
function avatarImg(url, cls="") {
  if (!url) return "";
  return `<img class="${cls}" src="${escapeHtml(url)}" alt="" loading="lazy" decoding="async" />`;
}

function personaAvatarHTML(p, cls="avatar") {
  const url = p?.avatar_img || "";
  if (url) return `<span class="${cls} has-img" style="--c:${escapeHtml(p?.color || "#7dd3fc")}">${avatarImg(avatarFace(url),"avatar-img")}</span>`;
  return `<span class="${cls}" style="--c:${escapeHtml(p?.color || "#7dd3fc")}">${escapeHtml((p?.avatar || p?.name || "P").slice(0,1))}</span>`;
}

async function loadAvatars() {
  try {
    const r = await api("/api/avatars");
    S.avatars = r.avatars || [];
  } catch { S.avatars = []; }
}

function renderAvatarGallery(containerId, selectedUrl) {
  const el = document.getElementById(containerId);
  if (!el) return;
  el.innerHTML = (S.avatars || []).map(a => `
    <button type="button" class="avatar-choice ${selectedUrl === a.url ? "active" : ""}" data-url="${escapeHtml(a.url)}" title="${escapeHtml(a.name)}">
      <img src="${escapeHtml(avatarFace(a.url))}" alt="${escapeHtml(a.name)}" loading="lazy" />
      <span>${escapeHtml(a.name)}</span>
    </button>`).join("");
}

function wireAvatarGallery(containerId, onPick) {
  const el = document.getElementById(containerId);
  if (!el) return;
  el.onclick = (e) => {
    const btn = e.target.closest(".avatar-choice");
    if (!btn) return;
    el.querySelectorAll(".avatar-choice").forEach(b => b.classList.toggle("active", b === btn));
    onPick(btn.dataset.url);
  };
}

function fillVoiceSelect(selectId, selectedId) {
  const el = document.getElementById(selectId);
  if (!el) return;
  el.innerHTML = VOICE_CATALOG.map(v => `<option value="${v.id}" ${v.id===selectedId?"selected":""}>${escapeHtml(v.label)}</option>`).join("");
}


const LANG_LOCALE = { auto: "en-US", en: "en-US", hi: "hi-IN", ur: "ur-PK", roman: "en-IN" };

/* ------------------------------------------------------------------ */
/* plumbing */
/* ------------------------------------------------------------------ */
async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  if (S.token) headers["X-Pixi-Token"] = S.token;
  if (opts.body && !(opts.body instanceof FormData)) headers["Content-Type"] = "application/json";
  const res = await fetch(path, { ...opts, headers });
  let data = {};
  try { data = await res.json(); } catch { /* empty */ }
  if (res.status === 401) { lockOut(data.error || "Session locked."); throw new Error(data.error || "Locked"); }
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

async function apiForm(path, form) {
  const headers = {};
  if (S.token) headers["X-Pixi-Token"] = S.token;
  const res = await fetch(path, { method: "POST", headers, body: form });
  let data = {};
  try { data = await res.json(); } catch { /* empty */ }
  if (res.status === 401) { lockOut(data.error || "Session locked."); throw new Error(data.error || "Locked"); }
  return { ...data, httpOk: res.ok };
}

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function toast(text, kind = "") {
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.textContent = text;
  $("#toasts").appendChild(el);
  setTimeout(() => { el.style.opacity = "0"; el.style.transform = "translateY(6px)"; }, 3400);
  setTimeout(() => el.remove(), 4000);
}

function setTicker(text) {
  const t = $("#ticker");
  if (!t) return;
  t.innerHTML = text ? `<div class="ticker-line">${escapeHtml(text)}</div>` : "";
}

function logEvent(text) {
  const box = $("#voice-eventlog");
  if (!box) return;
  const el = document.createElement("div");
  el.textContent = `> ${text}`;
  box.prepend(el);
  while (box.children.length > 3) box.lastChild.remove();
}

function fmtTime(ts) {
  try { return new Date((ts || 0) * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }); }
  catch { return ""; }
}

/* ------------------------------------------------------------------ */
/* audio recording -> 16 kHz mono WAV */
/* ------------------------------------------------------------------ */
async function startRecording() {
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
  const Ctx = window.AudioContext || window.webkitAudioContext;
  const ctx = new Ctx();
  const src = ctx.createMediaStreamSource(stream);
  const proc = ctx.createScriptProcessor(4096, 1, 1);
  const chunks = [];
  proc.onaudioprocess = (e) => chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
  src.connect(proc);
  proc.connect(ctx.destination);
  return { stream, ctx, src, proc, chunks, sampleRate: ctx.sampleRate };
}

function downsample(buffer, from, to) {
  if (from === to) return buffer;
  const ratio = from / to;
  const length = Math.round(buffer.length / ratio);
  const out = new Float32Array(length);
  let pos = 0;
  for (let i = 0; i < length; i++) {
    const next = Math.round((i + 1) * ratio);
    let sum = 0, n = 0;
    for (let j = pos; j < next && j < buffer.length; j++) { sum += buffer[j]; n++; }
    out[i] = n ? sum / n : 0;
    pos = next;
  }
  return out;
}

function encodeWav(samples, rate) {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  const write = (offset, str) => { for (let i = 0; i < str.length; i++) view.setUint8(offset + i, str.charCodeAt(i)); };
  write(0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  write(8, "WAVE");
  write(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  write(36, "data");
  view.setUint32(40, samples.length * 2, true);
  let offset = 44;
  for (let i = 0; i < samples.length; i++, offset += 2) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return buffer;
}

async function stopRecording(rec) {
  try { rec.proc.disconnect(); rec.src.disconnect(); } catch { /* noop */ }
  rec.stream.getTracks().forEach(t => t.stop());
  const sr = rec.sampleRate;
  const total = rec.chunks.reduce((a, c) => a + c.length, 0);
  const merged = new Float32Array(total);
  let at = 0;
  for (const c of rec.chunks) { merged.set(c, at); at += c.length; }
  try { await rec.ctx.close(); } catch { /* noop */ }
  const pcm = downsample(merged, sr, 16000);
  return new Blob([encodeWav(pcm, 16000)], { type: "audio/wav" });
}

async function recordFor() {
  if (S.busy) throw new Error("Already recording");
  S.busy = true;
  const rec = await startRecording();
  const started = Date.now();
  return new Promise((resolve) => {
    const finish = async () => {
      window.removeEventListener("pointerup", finish);
      window.removeEventListener("pointercancel", finish);
      const elapsed = Date.now() - started;
      if (elapsed < 500) await new Promise(r => setTimeout(r, 500 - elapsed));
      const blob = await stopRecording(rec);
      S.busy = false;
      resolve(blob);
    };
    window.addEventListener("pointerup", finish, { once: true });
    window.addEventListener("pointercancel", finish, { once: true });
  });
}

/* Double-press Space: start listening, double-press again (or Esc) to send. */
async function recordToggle() {
  if (S.busy) throw new Error("Already recording");
  S.busy = true;
  let rec;
  try {
    rec = await startRecording();
  } catch (err) {
    S.busy = false;
    throw err;
  }
  const started = Date.now();
  return new Promise((resolve) => {
    const stop = async () => {
      if (!S.micStop) return;
      S.micStop = null;
      const elapsed = Date.now() - started;
      if (elapsed < 400) await new Promise(r => setTimeout(r, 400 - elapsed));
      const blob = await stopRecording(rec);
      S.busy = false;
      resolve(blob);
    };
    S.micStop = stop;
  });
}

async function recordFixed(ms = 3500) {
  if (S.busy) throw new Error("Already recording");
  S.busy = true;
  const rec = await startRecording();
  await new Promise(r => setTimeout(r, ms));
  const blob = await stopRecording(rec);
  S.busy = false;
  return blob;
}

async function recordClips(n, ms = 3500, label = "sample") {
  const out = [];
  for (let i = 0; i < n; i++) {
    toast(`Recording ${label} ${i + 1}/${n} - speak now (${Math.round(ms / 1000)}s)...`);
    out.push(await recordFixed(ms));
  }
  return out;
}

/* browser speech recognition (Chrome/Edge) */
function startSpeech() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) return null;
  const rec = new SR();
  rec.lang = LANG_LOCALE[S.lang] || "en-US";
  rec.interimResults = true;
  rec.continuous = true;
  let finalText = "";
  rec.onresult = (e) => {
    let interim = "";
    for (let i = e.resultIndex; i < e.results.length; i++) {
      const t = e.results[i][0].transcript;
      if (e.results[i].isFinal) finalText += t + " ";
      else interim += t;
    }
    if (interim.trim()) setTicker(`"${interim.trim()}"`);
  };
  rec.onerror = () => {};
  try { rec.start(); } catch { return null; }
  return {
    stop: () => { try { rec.stop(); } catch { /* noop */ } },
    text: () => finalText.trim(),
  };
}

/* ------------------------------------------------------------------ */
/* tts */
/* ------------------------------------------------------------------ */
function speak(text) {
  if (!S.tts || !window.speechSynthesis) return;
  const clean = String(text)
    .replace(/```[\s\S]*?```/g, " code block ")
    .replace(/[*_`#>]/g, "")
    .replace(/\[(.*?)\]\(.*?\)/g, "$1")
    .slice(0, 900);
  if (!clean.trim()) return;
  window.speechSynthesis.cancel();
  const persona = (S.personas || []).find(x => x.id === S.personaId) || S.personas[0] || { voice_id: "pixi" };
  const profile = voiceProfileFor(persona);
  const u = new SpeechSynthesisUtterance(clean);
  const locale = LANG_LOCALE[S.lang] || "en-US";
  u.lang = locale;
  const match = pickBrowserVoice(profile);
  if (match) u.voice = match;
  u.rate = profile.rate ?? 1.0;
  u.pitch = profile.pitch ?? 1.0;
  u.volume = profile.volume ?? 1.0;
  window.speechSynthesis.speak(u);
}

/* ------------------------------------------------------------------ */
/* lock / setup */
/* ------------------------------------------------------------------ */
function showLock(panel) {
  $("#lock").classList.remove("hidden");
  $("#app").classList.add("hidden");
  $("#onboard").classList.add("hidden");
  $("#setup-panel").classList.toggle("hidden", panel !== "setup");
  $("#unlock-panel").classList.toggle("hidden", panel !== "unlock");
}

function refreshLockButtons() {
  $("#unlock-face").classList.toggle("hidden", !S.faceEnrolled);
  $("#unlock-pin").classList.toggle("hidden", !S.hasPin);
}

function lockOut(message) {
  S.token = "";
  S.partial = "";
  sessionStorage.removeItem("pixi_token");
  if (S.ws) { try { S.ws.close(); } catch { /* noop */ } S.ws = null; }
  showLock("unlock");
  refreshLockButtons();
  $("#unlock-status").textContent = message || "Locked.";
  $("#unlock-status").className = "status bad";
}

async function setupRecord(btn) {
  if (S.busy) return;
  btn.classList.add("rec");
  btn.innerHTML = '<span class="dot"></span>Recording... release to stop';
  try {
    const blob = await recordFor();
    if (blob && blob.size > 4000) S.setupSamples.push(blob);
  } catch (err) {
    toast(err.message || "Microphone unavailable", "bad");
  }
  btn.classList.remove("rec");
  btn.innerHTML = `<span class="dot"></span>Record sample <b id="setup-count">${S.setupSamples.length}/3</b>`;
  if (S.setupSamples.length >= 2) $("#setup-save").disabled = false;
}

async function setupSave() {
  const name = ($("#setup-name").value || "owner").trim();
  if (S.setupSamples.length < 2) return toast("Record at least 2 samples.", "bad");
  const form = new FormData();
  form.append("name", name);
  S.setupSamples.forEach((b, i) => form.append("files", b, `sample-${i}.wav`));
  $("#setup-save").disabled = true;
  $("#setup-hint").textContent = "Building your voiceprint...";
  try {
    const res = await apiForm("/api/voice/enroll", form);
    if (!res.httpOk || res.ok === false) throw new Error(res.error || "Enrollment failed");
    toast("Voiceprint created. Now speak to unlock.", "ok");
    S.setupSamples = [];
    await loadState();
    showLock("unlock");
    refreshLockButtons();
    $("#unlock-status").textContent = "Voice profile ready - hold the mic and say something.";
  } catch (err) {
    toast(err.message, "bad");
    $("#setup-save").disabled = false;
    $("#setup-hint").textContent = "Something went wrong. Try recording again.";
  }
}

async function importPackages() {
  try {
    const res = await apiForm("/api/voice/import", new FormData());
    if (res.ok) {
      const names = (res.voices || []).join(", ") || "none";
      toast(`Imported: ${names}`, "ok");
      await loadState();
      refreshLockButtons();
      showLock(res.needs_setup === false ? "unlock" : "setup");
    } else {
      toast(res.error || "Nothing found in Voice profile/", "bad");
    }
  } catch (err) { toast(err.message, "bad"); }
}

async function unlockVoice(button) {
  if (S.busy) return;
  button.classList.add("rec");
  $("#lock-orb").classList.add("listening");
  $("#unlock-status").textContent = "Listening... hold and speak naturally.";
  $("#unlock-status").className = "status";
  let blob;
  try {
    blob = await recordFor();
  } catch (err) {
    button.classList.remove("rec");
    $("#lock-orb").classList.remove("listening");
    $("#unlock-status").textContent = err.message || "Microphone unavailable.";
    $("#unlock-status").className = "status bad";
    return;
  }
  button.classList.remove("rec");
  $("#lock-orb").classList.remove("listening");
  $("#unlock-status").textContent = "Checking your voiceprint...";
  const form = new FormData();
  form.append("audio", blob, "unlock.wav");
  const res = await apiForm("/api/voice/verify", form);
  if (res.ok) {
    if (res.next === "face") {
      S.partial = res.token;
      $("#unlock-status").textContent = "Voice matched. Face check next.";
      openCamera("unlock");
      return;
    }
    S.token = res.token;
    sessionStorage.setItem("pixi_token", S.token);
    S.partial = "";
    await enterApp(`Welcome back, ${res.speaker || "owner"}.`);
  } else {
    const near = res.best ? ` Closest: ${res.best} (${Number(res.score).toFixed(2)}).` : "";
    $("#unlock-status").textContent = (res.reason === "not_recognised"
      ? "That didn't match your voiceprint."
      : `Couldn't verify (${res.reason || "try again"}).`) + near;
    $("#unlock-status").className = "status bad";
    setTimeout(() => { $("#unlock-status").textContent = ""; }, 6000);
  }
}

async function unlockPin() {
  const input = $("#unlock-pin-input");
  const pin = input.value.trim();
  if (!pin) { input.focus(); return; }
  try {
    const form = new FormData();
    form.append("pin", pin);
    const res = await apiForm("/api/unlock/pin", form);
    if (res.ok) {
      S.token = res.token;
      sessionStorage.setItem("pixi_token", S.token);
      input.value = "";
      $("#unlock-pin-row").classList.add("hidden");
      await enterApp("Unlocked.");
    } else {
      $("#unlock-status").textContent = res.message || "Wrong PIN.";
      $("#unlock-status").className = "status bad";
    }
  } catch (err) { toast(err.message, "bad"); }
}

/* ------------------------------------------------------------------ */
/* camera / face */
/* ------------------------------------------------------------------ */
let camera = { stream: null, mode: null, shots: [], need: 1, name: "" };

async function openCamera(mode, name = "") {
  camera.mode = mode;
  camera.shots = [];
  camera.name = name;
  camera.need = mode === "enroll" ? 3 : 1;
  $("#camera-title").textContent = mode === "enroll" ? "Enroll your face" : "Face check";
  $("#camera-hint").textContent = mode === "enroll"
    ? "Capture three angles: straight, slightly left, slightly right."
    : "Look straight at the camera in good light.";
  $("#camera-count").textContent = "";
  $("#camera-modal").classList.remove("hidden");
  try {
    camera.stream = await navigator.mediaDevices.getUserMedia({ video: { width: 640, height: 480, facingMode: "user" } });
    $("#camera").srcObject = camera.stream;
  } catch (err) {
    toast("Camera unavailable: " + err.message, "bad");
    closeCamera();
  }
}

function closeCamera() {
  if (camera.stream) camera.stream.getTracks().forEach(t => t.stop());
  camera.stream = null;
  $("#camera-modal").classList.add("hidden");
}

async function captureShot() {
  const v = $("#camera");
  const c = document.createElement("canvas");
  c.width = v.videoWidth || 640;
  c.height = v.videoHeight || 480;
  c.getContext("2d").drawImage(v, 0, 0, c.width, c.height);
  const blob = await new Promise(r => c.toBlob(r, "image/jpeg", 0.92));
  camera.shots.push(blob);
  $("#camera-count").textContent = `${camera.shots.length}/${camera.need} captured`;
  if (camera.shots.length < camera.need) return;

  if (camera.mode === "enroll") {
    const form = new FormData();
    form.append("name", camera.name || "owner");
    camera.shots.forEach((b, i) => form.append("files", b, `face-${i}.jpg`));
    const res = await apiForm("/api/face/enroll", form);
    closeCamera();
    if (res.ok) { toast("Face enrolled.", "ok"); S.faceEnrolled = true; }
    else toast(res.error || "Face enrollment failed", "bad");
    return;
  }

  const form = new FormData();
  form.append("image", camera.shots[0], "face.jpg");
  const headers = {};
  if (S.partial) headers["X-Pixi-Token"] = S.partial;
  const raw = await fetch("/api/face/verify", { method: "POST", headers, body: form });
  const res = await raw.json().catch(() => ({}));
  closeCamera();
  if (res.ok) {
    S.token = res.token;
    sessionStorage.setItem("pixi_token", S.token);
    S.partial = "";
    await enterApp(`Welcome back, ${res.name || "owner"}.`);
  } else {
    $("#unlock-status").textContent = "Face didn't match. Try again or use your voice.";
    $("#unlock-status").className = "status bad";
  }
}

/* ------------------------------------------------------------------ */
/* state + personas */
/* ------------------------------------------------------------------ */
async function loadState() {
  const st = await api("/api/state");
  await loadAvatars();
  S.personas = st.personas || [];
  S.needsSetup = !!st.needs_setup;
  S.faceEnrolled = !!st.face_enrolled;
  S.faceRequired = !!st.settings?.face_required;
  S.hasPin = !!st.settings?.has_pin;
  S.appLock = !!st.settings?.app_lock;
  S.onboarded = !!st.onboarded;
  S.voiceCount = (st.voices || []).length;
  S.voiceNames = (st.voices || []).map(v => v.name);
  S.voiceDir = st.voice_dir || S.voiceDir;
  S.userName = st.settings?.user_name || "";
  S.userLanguage = st.settings?.user_language || "auto";
  if (!localStorage.getItem("pixi_lang") && st.settings?.user_language) S.lang = st.settings.user_language;
  const active = st.active || S.personas.find(p => p.is_active) || S.personas[0];
  if (active) S.personaId = active.id;

  $("#engine-pill").textContent = st.settings?.has_key ? (st.settings.xai_model || "grok") : "offline";
  $("#engine-pill").classList.toggle("live", !!st.settings?.has_key);
  $("#engine-pill").classList.toggle("off", !st.settings?.has_key);
  $("#voice-pill").textContent = st.voices?.length ? `${st.voices.length} voice filter${st.voices.length > 1 ? "s" : ""}` : "voice filter off";
  $("#unlock-voices").textContent = st.voices?.length
    ? "Enrolled: " + st.voices.map(v => v.name).join(", ")
    : "No voice packages found yet.";
  $("#node-memory-count").textContent = st.stats?.memories ?? 0;

  renderPersonas();
  if (active) applyPersona(active);
  return st;
}


function ensurePresenceBox() {
  if ($("#character-presence")) return;
  const host = $("#stage") || $("#messages")?.parentElement || document.body;
  const box = document.createElement("div");
  box.id = "character-presence";
  box.className = "character-presence";
  box.innerHTML = `<img id="character-pose" class="character-pose" alt="" /><div class="character-presence-text"><b id="character-presence-name">PIXI</b><span id="character-presence-line">Ready.</span></div>`;
  host.appendChild(box);
}

function setCharacterPose(pose="idle", text="") {
  ensurePresenceBox();
  const p = (S.personas||[]).find(x=>x.id===S.personaId) || {};
  const id = p.id || "pixi";
  const img = $("#character-pose");
  if (img) { img.src = `/api/characters/${encodeURIComponent(id)}/poses/${encodeURIComponent(pose)}.webp`; img.style.display="block"; img.onerror=()=>{ img.style.display="none"; }; }
  const name = $("#character-presence-name"); if (name) name.textContent = p.name || "PIXI";
  const line = $("#character-presence-line"); if (line && text) line.textContent = text;
}

async function loadCharacterGreeting() {
  const p = (S.personas||[]).find(x=>x.id===S.personaId) || {};
  if (!p.id) return;
  try {
    const r = await api(`/api/characters/${encodeURIComponent(p.id)}/greeting`);
    if (r?.ok) { setCharacterPose(r.pose || "idle", r.text || ""); }
  } catch {
    setCharacterPose("idle", p.tagline || "Ready.");
  }
}
function applyPersona(p) {
  if (!p) return;
  const color = p.color || "#22d3ee";
  document.documentElement.style.setProperty("--accent", color);
  $("#persona-name")?.replaceChildren(document.createTextNode(p.name || "PIXI"));
  $("#persona-avatar") && ($("#persona-avatar").textContent = p.avatar || (p.name || "P")[0]);
  $("#brand").textContent = p.avatar || (p.name || "P")[0];
  $("#orb-letter").textContent = p.avatar || (p.name || "P")[0];
  $("#node-character-name").textContent = p.name || "-";
  const title = $("#voice-title");
  if (title) title.textContent = p.id === "pixi" ? "SYSTEM READY" : (p.name || "CHARACTER").toUpperCase() + " READY";
  const hero = $("#voice-sub");
  if (hero) hero.textContent = p.tagline || "Speak or type - I can act on this PC.";
  setCharacterPose("idle", p.tagline || "Ready.");
  setTimeout(loadCharacterGreeting, 800);
}

function renderPersonas() {
  const strip = $("#persona-strip-list");
  if (!strip) return;
  strip.innerHTML = "";
  for (const p of S.personas) {
    const b = document.createElement("button");
    b.className = "persona" + (p.id === S.personaId ? " active" : "");
    b.style.setProperty("--persona-color", p.color || "#22d3ee");
    b.style.color = p.color || "#22d3ee";
    b.textContent = p.avatar || (p.name || "?")[0];
    b.title = `${p.name} - ${p.role || "character"} (click to select, double-click to edit)`;
    b.onclick = () => selectPersona(p.id);
    b.ondblclick = () => openPersonaEditor(p);
    strip.appendChild(b);
  }
}

async function selectPersona(id, activate = true) {
  const p = S.personas.find(x => x.id === id);
  if (!p) return;
  if (activate) {
    try { await api(`/api/personas/${id}/activate`, { method: "POST" }); } catch { return; }
    S.personas.forEach(x => { x.is_active = x.id === id ? 1 : 0; });
  }
  S.personaId = id;
  applyPersona(p);
  renderPersonas();
  await Promise.allSettled([loadHistory(), loadMemory(), loadNotes(), loadWorld()]);
}

async function enterApp(message = "") {
  S.needsSetup = false;
  $("#lock").classList.add("hidden");
  $("#onboard").classList.add("hidden");
  $("#app").classList.remove("hidden");
  try {
    await loadState();
  } catch { /* state is best-effort */ }
  applyPersona(S.personas.find(p => p.id === S.personaId));
  await Promise.allSettled([loadHistory(), loadWorld(), loadSkills(), loadNotes(), loadTools()]);
  connectWs();
  startClock();
  if (message) toast(message, "ok");
}

/* ------------------------------------------------------------------ */
/* chat */
/* ------------------------------------------------------------------ */
function addMessage(role, text, meta = "") {
  $("#messages .welcome")?.remove();
  const wrap = document.createElement("div");
  wrap.className = "msg " + role;
  const p = S.personas.find(x => x.id === S.personaId);
  const badge = document.createElement("div");
  badge.className = "badge" + (role !== "user" && p?.avatar_img ? " has-img" : "");
  if (role === "user") badge.textContent = "YOU";
  else badge.innerHTML = p?.avatar_img ? avatarImg(avatarFace(p.avatar_img), "avatar-img") : escapeHtml(p?.avatar || "P");
  const body = document.createElement("div");
  body.className = "body";
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.textContent = text;
  body.appendChild(bubble);
  if (meta) {
    const m = document.createElement("div");
    m.className = "meta";
    m.textContent = meta;
    body.appendChild(m);
  }
  wrap.append(badge, body);
  $("#messages").appendChild(wrap);
  scrollBottom();
  return wrap;
}

function addTyping() {
  $("#messages .welcome")?.remove();
  const wrap = document.createElement("div");
  wrap.className = "msg assistant typing-wrap";
  wrap.innerHTML = `<div class="badge">...</div><div class="body"><div class="bubble"><span class="typing"><i></i><i></i><i></i></span></div></div>`;
  $("#messages").appendChild(wrap);
  scrollBottom();
  return wrap;
}

function scrollBottom() {
  const m = $("#messages");
  if (m) m.scrollTop = m.scrollHeight;
}

function autosize() {
  const el = $("#text");
  el.style.height = "auto";
  el.style.height = Math.min(110, el.scrollHeight) + "px";
}

async function sendText(text) {
  text = (text || "").trim();
  if (!text) return;
  addMessage("user", text);
  $("#text").value = "";
  autosize();
  const typing = addTyping();
  $("#orb").classList.add("listening");
  try {
    const res = await api("/api/chat", {
      method: "POST",
      body: JSON.stringify({ text, persona_id: S.personaId, lang: S.lang }),
    });
    typing.remove();
    if (res.tools?.length) {
      for (const t of res.tools.slice(-3)) {
        const ok = t.result?.ok !== false;
        setTicker(`${t.tool}  /  ${ok ? "done" : "failed"}`);
        logEvent(`${t.tool} ${ok ? "done" : "failed"}`);
      }
    }
    addMessage("assistant", res.reply || "(no reply)", `${res.model || "offline"} / ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`);
    if (res.error) toast(`Grok: ${res.error}`, "bad");
    const mood = (res.reply||"").toLowerCase();
    const pose = /error|failed|sorry|cannot|can't/.test(mood) ? "sad" : /done|ready|great|success|nice|good|happy|perfect/.test(mood) ? "happy" : /wow|surpris|whoa|oh!/.test(mood) ? "surprised" : /checking|looking|let me|working|hmm/.test(mood) ? "side" : "idle";
    setCharacterPose(pose, (res.reply||"").split(/[.!?\n]/)[0].slice(0,70));
    speak(res.reply || "");
    loadMemory();
    loadNotes();
    loadWorld();
    loadTools();
  } catch (err) {
    typing.remove();
    addMessage("assistant", "I hit an error: " + err.message);
    toast(err.message, "bad");
  } finally {
    $("#orb").classList.remove("listening");
  }
}

async function talk(button, mode = "hold") {
  if (S.busy) {
    if (mode === "space" && S.micStop) S.micStop();
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia) return toast("Microphone not available.", "bad");
  button?.classList.add("rec");
  $("#orb").classList.add("listening");
  $("#vc-label").textContent = mode === "space"
    ? "Listening... double-press Space (or Esc) to send"
    : "Listening... release to stop";
  setTicker("listening...");
  const speech = startSpeech();
  let blob;
  try {
    blob = mode === "space" ? await recordToggle() : await recordFor();
  } catch (err) {
    button?.classList.remove("rec");
    $("#orb").classList.remove("listening");
    $("#vc-label").textContent = "Opening the voice channel...";
    setTicker("");
    const msg = err?.name === "NotAllowedError"
      ? "Microphone permission denied. Allow mic access for this site, then double-press Space again."
      : (err.message || "Microphone unavailable");
    return toast(msg, "bad");
  }
  button?.classList.remove("rec");
  if (speech) {
    await new Promise(r => setTimeout(r, 700));
    speech.stop();
  }
  setTicker("checking voiceprint...");
  $("#vc-label").textContent = "Checking your voiceprint...";
  const form = new FormData();
  form.append("audio", blob, "voice.wav");
  form.append("persona_id", S.personaId || "");
  form.append("lang", S.lang);
  const check = await apiForm("/api/chat/voice", form);
  $("#orb").classList.remove("listening");
  $("#vc-label").textContent = "Opening the voice channel...";
  if (!check.ok) {
    setTicker("");
    if (check.reason === "no_models") {
      toast("No voiceprint yet. Add one in Settings, then spoken commands will work. Typing always works.", "bad");
    } else {
      toast("Voice not recognized - ignored (background speaker).", "bad");
    }
    return;
  }
  const text = speech?.text() || "";
  if (!text) {
    setTicker("");
    toast("Verified, but speech-to-text found nothing. Type it instead (or use Chrome).", "bad");
    return;
  }
  setTicker("");
  sendText(text);
}

async function loadHistory() {
  if (!S.personaId) return;
  try {
    const res = await api(`/api/history?persona_id=${encodeURIComponent(S.personaId)}&limit=40`);
    const msgs = res.messages || [];
    const box = $("#messages");
    box.innerHTML = "";
    if (!msgs.length) {
      box.innerHTML = `<div class="welcome"><div class="hello">Hey.</div><p class="muted">I'm here. Ask me anything, or just say "open Chrome".</p></div>`;
      return;
    }
    for (const m of msgs) addMessage(m.role === "assistant" ? "assistant" : "user", m.text);
  } catch { /* ignore */ }
}

/* ------------------------------------------------------------------ */
/* memory + notes */
/* ------------------------------------------------------------------ */
function renderStats(stats) {
  const box = $("#memory-stats");
  if (!box || !stats) return;
  box.innerHTML = "";
  [["Memories", stats.memories], ["Turns", stats.turns], ["Sessions", stats.sessions]].forEach(([k, v]) => {
    const el = document.createElement("div");
    el.className = "mem-stat";
    el.innerHTML = `<b>${v ?? 0}</b><span>${k}</span>`;
    box.appendChild(el);
  });
}

async function loadMemory(query = "") {
  if (!S.token) return [];
  try {
    const res = await api(`/api/memory?persona_id=${encodeURIComponent(S.personaId || "")}&q=${encodeURIComponent(query)}&limit=200`);
    renderStats(res.stats);
    const items = res.memories || [];
    const list = $("#memory-list");
    if (list) {
      list.innerHTML = "";
      if (!items.length) {
        list.innerHTML = `<p class="muted small">Nothing stored yet. Talk, or add a memory with +.</p>`;
      } else {
        for (const m of items) {
          const el = document.createElement("div");
          el.className = "memory-item";
          el.innerHTML = `<div class="kind">${escapeHtml(m.kind || "fact")}  /  ${Number(m.importance || 0).toFixed(1)}  /  ${escapeHtml(fmtTime(m.created_at))}</div>
            <div>${escapeHtml(m.text)}</div><button class="del" title="Delete">x</button>`;
          el.querySelector(".del").onclick = async () => {
            await api(`/api/memory/${m.id}`, { method: "DELETE" });
            el.remove();
            loadMemory($("#memory-search").value.trim());
            loadNotes();
          };
          list.appendChild(el);
        }
      }
    }
    const notes = items.filter(m => (m.kind || "") === "note");
    renderNotes(notes);
    if (res.stats) $("#node-memory-count").textContent = res.stats.memories ?? 0;
    return items;
  } catch { return []; }
}

function renderNotes(items) {
  const list = $("#notes-list");
  if (!list) return;
  list.innerHTML = "";
  if (!items.length) {
    list.innerHTML = `<p class="muted small">No notes yet. Add one - PIXI will remember it.</p>`;
    return;
  }
  for (const m of items.slice(0, 40)) {
    const el = document.createElement("div");
    el.className = "note-item";
    el.innerHTML = `${escapeHtml(m.text)}<div class="note-meta"><span>${escapeHtml(fmtTime(m.created_at))}</span><span>note</span></div>`;
    list.appendChild(el);
  }
}

async function loadNotes() {
  if (!S.token) return;
  try { await loadMemory(""); } catch { /* ignore */ }
}

async function addMemory(kind = "fact") {
  const text = prompt(kind === "note" ? "New note:" : "Save a memory about you:");
  if (!text) return;
  try {
    await api("/api/memory", { method: "POST", body: JSON.stringify({ text, persona_id: S.personaId, kind, importance: kind === "note" ? 0.6 : 0.8 }) });
    await loadMemory();
    toast("Saved.", "ok");
  } catch (err) { toast(err.message, "bad"); }
}

async function compressMemory() {
  try {
    const res = await api("/api/memory/chunk?keep_last=40", { method: "POST" });
    toast(`Compressed ${res.chunked || 0} old turns into ${res.stored || 0} memories.`, "ok");
    await loadMemory();
    loadTools();
  } catch (err) { toast(err.message, "bad"); }
}

/* ------------------------------------------------------------------ */
/* world + skills + tools */
/* ------------------------------------------------------------------ */
async function loadWorld() {
  if (!S.token) return;
  const box = $("#world-cards");
  try {
    const res = await api("/api/world");
    $("#world-date").textContent = res.date || "Today";
    box.innerHTML = "";
    for (const c of res.cards || []) {
      const el = document.createElement("article");
      el.className = "world-card";
      el.innerHTML = `<span class="tag">${escapeHtml(c.tag || "PIXI")}</span>
        <h4>${escapeHtml(c.title || "")}</h4>
        <p>${escapeHtml(c.text || "")}</p>`;
      box.appendChild(el);
    }
    const st = res.stats || {};
    $("#world-stats").textContent = `${st.memories ?? 0} memories  /  ${st.intentions ?? 0} open loops`;
  } catch {
    box.innerHTML = `<div class="world-card"><span class="tag">LOCAL</span><h4>Your bridge is ready</h4><p>Speak from the lock screen to load today's briefing.</p></div>`;
  }
}

async function loadSkills() {
  if (!S.token) return;
  try {
    const res = await api("/api/skills");
    const sections = res.sections || [];
    $("#node-skills-count").textContent = sections.length;
    const list = $("#skills-list");
    if (!list) return;
    list.innerHTML = "";
    for (const s of sections) {
      const el = document.createElement("div");
      el.className = "skill-item";
      el.innerHTML = `<h4>${escapeHtml(s.title)}</h4><p>${escapeHtml(s.body.slice(0, 1400))}</p>`;
      list.appendChild(el);
    }
  } catch { /* ignore */ }
}

async function loadTools() {
  if (!S.token) return;
  try {
    const res = await api("/api/tools/runs?limit=30");
    const list = $("#tool-list");
    if (!list) return;
    list.innerHTML = "";
    const runs = res.runs || [];
    if (!runs.length) list.innerHTML = `<p class="muted small">No tool runs yet.</p>`;
    for (const t of runs) {
      const el = document.createElement("div");
      el.className = "tool-item";
      let out = "";
      try { out = JSON.stringify(JSON.parse(t.output || "{}"), null, 0).slice(0, 260); } catch { out = t.output || ""; }
      el.innerHTML = `<span class="tool-name">${escapeHtml(t.tool)}</span><span class="tool-status">${escapeHtml(t.status)}</span><pre>${escapeHtml(out)}</pre>`;
      list.appendChild(el);
    }
  } catch { /* ignore */ }
}

/* ------------------------------------------------------------------ */
/* visual hub */
/* ------------------------------------------------------------------ */
function applyHubTransform() {
  const scene = $("#iso-scene");
  if (!scene) return;
  const r = S.hubRot;
  scene.style.transform = `rotateX(${r.x}deg) rotateZ(${r.z}deg) scale(${r.zoom})`;
}

function renderVisual(spec) {
  const scene = $("#iso-scene");
  if (!scene) return;
  scene.innerHTML = `<div class="iso-glow"></div>`;
  (spec.layers || []).slice(0, 5).forEach((layer, i) => {
    const el = document.createElement("div");
    el.className = "iso-layer";
    el.style.setProperty("--i", i);
    if (layer.color) {
      el.style.borderColor = layer.color;
      el.style.background = `linear-gradient(135deg, ${layer.color}22, rgba(5, 16, 24, 0.55))`;
    }
    const items = (layer.items || []).slice(0, 3).map(x => `<em> /  ${escapeHtml(x)}</em>`).join("");
    el.innerHTML = `<div class="iso-items">${items}</div><span>${escapeHtml(layer.label || "Layer")}</span>`;
    scene.appendChild(el);
  });
  $("#hub-title").textContent = spec.title || "Visual sketch";
  $("#hub-caption").textContent = spec.caption || "";
  const flow = (spec.flow || []).join("  ->  ");
  $("#hub-result").textContent = flow ? `Flow: ${flow}` : "";
  S.hubRot = { x: 56, z: -42, zoom: 1 };
  applyHubTransform();
}

async function loadVisual(prompt) {
  prompt = (prompt || "").trim();
  if (!prompt) return;
  $("#hub-engine").textContent = "drawing...";
  $("#hub-title").textContent = "Sketching...";
  $("#hub-caption").textContent = prompt;
  try {
    const res = await api("/api/visual", { method: "POST", body: JSON.stringify({ prompt }) });
    renderVisual(res.spec || {});
    $("#hub-engine").textContent = res.engine === "grok" ? "grok visual" : "offline visual";
    setTicker(`visual  /  ${res.spec?.title || prompt}`);
    logEvent(`visual  /  ${prompt.slice(0, 48)}`);
  } catch (err) {
    $("#hub-engine").textContent = "error";
    toast(err.message, "bad");
  }
}

function bindHubGestures() {
  const canvas = $("#hub-canvas");
  if (!canvas) return;
  canvas.addEventListener("pointerdown", (e) => {
    if (e.target.closest("button, input, li")) return;
    S.hubDragging = { x: e.clientX, y: e.clientY, rx: S.hubRot.x, rz: S.hubRot.z };
    canvas.classList.add("dragging");
    canvas.setPointerCapture?.(e.pointerId);
  });
  canvas.addEventListener("pointermove", (e) => {
    if (!S.hubDragging) return;
    const dx = e.clientX - S.hubDragging.x;
    const dy = e.clientY - S.hubDragging.y;
    S.hubRot.z = S.hubDragging.rz + dx * 0.35;
    S.hubRot.x = Math.max(18, Math.min(82, S.hubDragging.rx - dy * 0.3));
    applyHubTransform();
  });
  const end = () => { S.hubDragging = null; canvas.classList.remove("dragging"); };
  canvas.addEventListener("pointerup", end);
  canvas.addEventListener("pointercancel", end);
  canvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    S.hubRot.zoom = Math.max(0.55, Math.min(1.7, S.hubRot.zoom - e.deltaY * 0.0012));
    applyHubTransform();
  }, { passive: false });
}

/* ------------------------------------------------------------------ */
/* settings + personas editors */
/* ------------------------------------------------------------------ */
async function openSettings() {
  try {
    const st = await api("/api/state");
    const s = st.settings || {};
    $("#set-name").value = s.user_name || "";
    $("#set-key").value = "";
    $("#set-key").placeholder = s.has_key
      ? (s.key_source === "env"
        ? "using XAI_API_KEY from aura/.env - leave blank to keep"
        : "key saved - leave blank to keep")
      : "xai-... (stored locally in pixi.db)";
    $("#set-model").value = s.xai_model || "";
    $("#set-pin").value = "";
    $("#voice-thresh").value = Number(s.voice_threshold || 2.5);
    $("#voice-thresh-label").textContent = Number(s.voice_threshold || 2.5).toFixed(2);
    $("#face-thresh").value = Number(s.face_threshold || 0.363);
    $("#face-thresh-label").textContent = Number(s.face_threshold || 0.363).toFixed(3);
    $("#set-face-required").checked = !!s.face_required;
    $("#set-app-lock").checked = !!s.app_lock;
    $("#face-state").textContent = st.face_models_ready
      ? (st.face_enrolled ? "Face models ready  /  face enrolled." : "Face models ready  /  not enrolled yet.")
      : "Face models not downloaded yet.";
    const box = $("#voice-profiles");
    box.innerHTML = "";
    for (const v of st.voices || []) {
      const el = document.createElement("div");
      el.className = "profile-row";
      el.innerHTML = `<b>${escapeHtml(v.name)}</b><span class="muted small">${v.samples || 0} samples</span><span class="pill">enrolled</span>`;
      box.appendChild(el);
    }
    if (!st.voices?.length) box.innerHTML = `<p class="muted small">No voice profiles yet.</p>`;
    $("#memory-db-info").textContent = `${st.stats?.memories ?? 0} memories  /  ${st.stats?.turns ?? 0} turns  /  local SQLite`;
    $("#settings-modal").classList.remove("hidden");
  } catch (err) { toast(err.message, "bad"); }
}

async function saveSettings() {
  const body = {
    user_name: $("#set-name").value.trim(),
    xai_model: $("#set-model").value.trim(),
    voice_threshold: Number($("#voice-thresh").value),
    face_threshold: Number($("#face-thresh").value),
    face_required: $("#set-face-required").checked,
    app_lock: $("#set-app-lock").checked,
  };
  const key = $("#set-key").value.trim();
  if (key) body.xai_api_key = key;
  const pin = $("#set-pin").value.trim();
  if (pin) body.pin = pin;
  if (body.app_lock && !S.voiceCount && !S.hasPin && !pin) {
    return toast("Add a voiceprint or PIN before turning on the privacy lock.", "bad");
  }
  try {
    await api("/api/settings", { method: "POST", body: JSON.stringify(body) });
    toast("Settings saved.", "ok");
    $("#settings-modal").classList.add("hidden");
    await loadState();
    if (pin) S.hasPin = true;
  } catch (err) { toast(err.message, "bad"); }
}

function openCharacters() {
  const list = $("#characters-list");
  list.innerHTML = "";
  for (const p of S.personas) {
    const row = document.createElement("div");
    row.className = "character-row";
    row.innerHTML = `<div class="avatar ${p.avatar_img ? "has-img":""}" style="color:${escapeHtml(p.color || "#22d3ee")};background:${escapeHtml(p.color || "#22d3ee")}18">${p.avatar_img ? avatarImg(avatarFace(p.avatar_img),"avatar-img") : escapeHtml(p.avatar || p.name[0])}</div>
      <div class="info"><b>${escapeHtml(p.name)}${p.is_active ? " / active" : ""}</b><span>${escapeHtml(p.role || "character")} - ${escapeHtml(p.tagline || "")}</span></div>
      <button class="btn ghost tiny" data-activate>Use</button>
      <button class="btn ghost tiny" data-edit>Edit</button>`;
    row.querySelector("[data-activate]").onclick = async () => { await selectPersona(p.id); openCharacters(); };
    row.querySelector("[data-edit]").onclick = () => openPersonaEditor(p);
    list.appendChild(row);
  }
  $("#characters-modal").classList.remove("hidden");
}

function openPersonaEditor(p = null) {
  S.editing = p?.id || null;
  S.selectedAvatar = p?.avatar_img || (S.avatars[0]?.url || "/static/avatars/pixi.webp");
  $("#persona-modal-title").textContent = p ? `Edit ${p.name}` : "New character";
  const pid = $("#p-id"); if (pid) pid.value = p?.id || "";
  $("#p-name").value = p?.name || "";
  $("#p-avatar").value = p?.avatar || "";
  $("#p-color").value = p?.color || "#7dd3fc";
  $("#p-role").value = p?.role || "";
  $("#p-tagline").value = p?.tagline || "";
  $("#p-prompt").value = p?.system_prompt || "";
  $("#p-language").value = p?.language || "auto";
  fillVoiceSelect("p-voice", p?.voice_id || (p?.name || "pixi").toLowerCase());
  renderAvatarGallery("p-avatar-gallery", S.selectedAvatar);
  wireAvatarGallery("p-avatar-gallery", (url) => { S.selectedAvatar = url; const st=$("#p-avatar-status"); if(st) st.textContent = "Avatar selected."; });
  const st=$("#p-avatar-status"); if(st) st.textContent = "Pick a game-style avatar, or upload/capture a photo to stylize it into the same 2D style.";
  $("#p-delete").classList.toggle("hidden", !p || !!p.is_active);
  $("#p-delete").onclick = () => deletePersona(p.id);
  $("#persona-modal").classList.remove("hidden");
}

async function stylizeAvatarFile(file) {
  if (!file) return;
  const st = $("#p-avatar-status");
  if (st) st.textContent = "Stylizing photo into a 2D game character...";
  const fd = new FormData();
  fd.append("image", file, file.name || "photo.png");
  try {
    const r = await apiForm("/api/avatar/stylize", fd);
    if (!r.ok) throw new Error(r.error || "Stylize failed");
    S.selectedAvatar = r.url;
    if (!S.avatars.find(a => a.url === r.url)) S.avatars.unshift({id:"custom-"+Date.now(),name:"Custom",url:r.url});
    renderAvatarGallery("p-avatar-gallery", S.selectedAvatar);
    wireAvatarGallery("p-avatar-gallery", (url) => { S.selectedAvatar = url; if(st) st.textContent = "Avatar selected."; });
    if (st) st.textContent = "Custom 2D avatar created.";
    toast("Avatar created.", "ok");
  } catch (e) { if(st) st.textContent = e.message; toast(e.message, "bad"); }
}

async function captureAvatarPhoto() {
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "user" }, audio: false });
    const video = document.createElement("video");
    video.srcObject = stream; video.muted = true; await video.play();
    await new Promise(r => setTimeout(r, 600));
    const c = document.createElement("canvas"); c.width = 512; c.height = 512;
    const ctx = c.getContext("2d");
    const side = Math.min(video.videoWidth, video.videoHeight);
    ctx.drawImage(video, (video.videoWidth-side)/2, (video.videoHeight-side)/2, side, side, 0, 0, 512, 512);
    stream.getTracks().forEach(t => t.stop());
    const blob = await new Promise(r => c.toBlob(r, "image/png"));
    await stylizeAvatarFile(new File([blob], "capture.png", {type:"image/png"}));
  } catch (e) { toast("Camera unavailable: " + e.message, "bad"); }
}

async function savePersona() {
  const name = $("#p-name").value.trim();
  if (!name) return toast("Name is required.", "bad");
  const body = {
    name,
    avatar: ($("#p-avatar").value || name[0]).toUpperCase(),
    avatar_img: S.selectedAvatar || "",
    color: $("#p-color").value,
    role: $("#p-role").value.trim(),
    tagline: $("#p-tagline").value.trim(),
    system_prompt: $("#p-prompt").value.trim(),
    language: $("#p-language").value,
    voice_id: $("#p-voice")?.value || "pixi",
  };
  try {
    if (S.editing) await api(`/api/personas/${S.editing}`, { method: "PUT", body: JSON.stringify(body) });
    else {
      // AI-assisted creation: generate full character folder/sprites from brief
      const brief = {
        name,
        type: body.role || "companion",
        looks: ($("#p-looks")?.value || "").trim(),
        persona: body.system_prompt || body.tagline || "friendly companion",
        role: body.role,
        tagline: body.tagline,
        voice_id: body.voice_id,
        color: body.color,
      };
      toast("Creating character...", "");
      const created = await api("/api/characters/create", { method: "POST", body: JSON.stringify(brief) });
      const pid = created?.character?.persona_id || created?.character?.id;
      if (pid) await selectPersona(pid);
    }
    $("#persona-modal").classList.add("hidden");
    await loadState();
    toast("Character saved.", "ok");
  } catch (err) { toast(err.message, "bad"); }
}

async function deletePersona() {
  if (!S.editing) return;
  if (!confirm("Delete this character? Their memories stay in the database.")) return;
  try {
    await api(`/api/personas/${S.editing}`, { method: "DELETE" });
    S.personas = await api("/api/personas");
    $("#persona-modal").classList.add("hidden");
    renderPersonas();
    toast("Character deleted.", "ok");
  } catch (err) { toast(err.message, "bad"); }
}

/* ------------------------------------------------------------------ */
/* approvals + websocket */
/* ------------------------------------------------------------------ */
function showApproval(a) {
  if ($(`[data-approval="${a.id}"]`)) return;
  const card = document.createElement("div");
  card.className = "approval-card";
  card.dataset.approval = a.id;
  card.innerHTML = `<h4>Approval needed - ${escapeHtml(a.tool)}</h4>
    <p class="muted small">${escapeHtml(a.reason || "This action changes something on your PC.")}</p>
    <pre>${escapeHtml(JSON.stringify(a.args || {}, null, 2))}</pre>
    <div class="row"><button class="btn danger tiny" data-no>Deny</button><button class="btn primary tiny" data-yes>Approve</button></div>`;
  card.querySelector("[data-yes]").onclick = () => decideApproval(a.id, true, card);
  card.querySelector("[data-no]").onclick = () => decideApproval(a.id, false, card);
  $("#approvals").appendChild(card);
  speak("I need your approval for a system action.");
  logEvent(`approval  /  ${a.tool}`);
}

async function decideApproval(id, approved, card) {
  try {
    await api(`/api/approvals/${id}`, { method: "POST", body: JSON.stringify({ approved }) });
    card.remove();
  } catch (err) { toast(err.message, "bad"); }
}

function connectWs() {
  if (S.ws && S.ws.readyState <= 1) return;
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  try {
    S.ws = new WebSocket(`${proto}//${location.host}/ws`);
  } catch { return; }
  S.ws.onmessage = (ev) => {
    let data = {};
    try { data = JSON.parse(ev.data); } catch { return; }
    if (data.type === "tool") {
      if (data.status === "start") {
        setTicker(`${data.tool}  /  running...`);
        logEvent(`${data.tool} running`);
      } else if (data.status === "done") {
        setTicker(`${data.tool}  /  ${data.result?.ok === false ? "failed" : "done"}`);
        logEvent(`${data.tool} ${data.result?.ok === false ? "failed" : "done"}`);
        loadTools();
      }
    } else if (data.type === "approval") {
      showApproval(data);
    } else if (data.type === "approval.resolved") {
      $(`[data-approval="${data.id}"]`)?.remove();
    }
  };
  S.ws.onclose = () => {
    S.ws = null;
    clearTimeout(S.wsRetry);
    if (!$("#app").classList.contains("hidden")) S.wsRetry = setTimeout(connectWs, 4000);
  };
  S.ws.onerror = () => {};
}

/* ------------------------------------------------------------------ */
/* clock + awareness */
/* ------------------------------------------------------------------ */
function tickClock() {
  const d = new Date();
  const el = $("#clock-pill");
  if (el) el.textContent = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}
function startClock() {
  tickClock();
  clearInterval(S.clockTimer);
  S.clockTimer = setInterval(tickClock, 15000);
}

async function refreshAwareness() {
  if (!S.awareness || !S.token) return;
  try {
    const a = await api("/api/awareness");
    $("#clock-pill").textContent = a.time || $("#clock-pill").textContent;
    const bits = [a.date, a.os, a.cpu != null ? `cpu ${a.cpu}%` : "", a.memory != null ? `ram ${a.memory}%` : "", a.disk_free_gb != null ? `${a.disk_free_gb} GB free` : ""].filter(Boolean);
    $("#clock-pill").title = bits.join("  /  ");
    logEvent(bits.join("  /  "));
  } catch { /* ignore */ }
}

function toggleAwareness() {
  S.awareness = !S.awareness;
  const btn = $("#awareness-toggle");
  btn.setAttribute("aria-pressed", S.awareness ? "true" : "false");
  clearInterval(S.awarenessTimer);
  if (S.awareness) {
    refreshAwareness();
    S.awarenessTimer = setInterval(refreshAwareness, 15000);
    toast("Awareness on - ambient status is live.", "ok");
  } else {
    $("#clock-pill").title = "";
    toast("Awareness off.");
  }
}

/* ------------------------------------------------------------------ */
/* first-run onboarding */
/* ------------------------------------------------------------------ */
const OB_PRESETS = {
  pixi: {
    name: "Pixi", role: "Personal companion", tagline: "Warm, sharp, always a step ahead.",
    prompt: "", color: "#22d3ee", avatar: "P", avatar_img: "/static/avatars/pixi.webp", voice_id: "pixi",
  },
  atlas: {
    name: "Atlas", role: "Mission control", tagline: "Composed. Precise. Always online.",
    prompt: "You are Atlas, a mission-control companion. Be precise, structured and calm. Lead with the answer, then the steps. Challenge vague plans and keep the user on track.",
    color: "#34d399", avatar: "A", avatar_img: "/static/avatars/atlas.webp", voice_id: "atlas",
  },
  nova: {
    name: "Nova", role: "Creative spark", tagline: "Bright ideas, fast moves.",
    prompt: "You are Nova, a bright, energetic creative partner. Be warm, witty and encouraging. Keep momentum high and make hard problems feel possible.",
    color: "#fbbf24", avatar: "N", avatar_img: "/static/avatars/nova.webp", voice_id: "nova",
  },
};

const obCam = { stream: null, urls: [] };

function obHint(text) {
  const el = $("#ob-hint");
  if (el) el.textContent = text || "";
}

function obApplyPreset(key) {
  const p = OB_PRESETS[key];
  if (!p) return;
  $("#ob-persona-name").value = p.name;
  $("#ob-role").value = p.role;
  $("#ob-tagline").value = p.tagline;
  $("#ob-prompt").value = p.prompt;
  $("#ob-color").value = p.color;
  $("#ob-avatar").value = p.avatar;
  if (p.avatar_img) { S.selectedAvatar = p.avatar_img; renderAvatarGallery("ob-avatar-gallery", S.selectedAvatar); wireAvatarGallery("ob-avatar-gallery",(url)=>{S.selectedAvatar=url;}); }
  if (p.voice_id) fillVoiceSelect("ob-voice", p.voice_id);
  $$(".ob-preset").forEach(b => b.classList.toggle("active", b.dataset.preset === key));
}

function showOnboarding() {
  $("#lock").classList.add("hidden");
  $("#app").classList.add("hidden");
  $("#onboard").classList.remove("hidden");
  S.ob = { step: 1, faceShots: [], faceUploaded: false, voiceReady: S.voiceCount > 0, busy: false };
  obClearFace();
  $("#ob-name").value = S.userName || "";
  $("#ob-lang").value = S.userLanguage || "auto";
  $("#ob-voice-path").textContent = `${S.voiceDir || "aura\\Voice profile"}\\models\\`;
  $("#ob-app-lock").checked = !!S.appLock;
  $("#ob-pin").value = "";

  const active = S.personas.find(p => p.id === S.personaId) || S.personas[0] || {};
  if (active.name) {
    $("#ob-persona-name").value = active.name;
    $("#ob-role").value = active.role || OB_PRESETS.pixi.role;
    $("#ob-tagline").value = active.tagline || "";
    $("#ob-prompt").value = active.system_prompt || "";
    $("#ob-color").value = active.color || "#22d3ee";
    $("#ob-avatar").value = active.avatar || active.name[0];
    const key = (active.name || "").toLowerCase();
    $$(".ob-preset").forEach(b => b.classList.toggle("active", b.dataset.preset === key));
  } else {
    obApplyPreset("pixi");
  }
  fillVoiceSelect("ob-voice", active.voice_id || "pixi");
  renderAvatarGallery("ob-avatar-gallery", active.avatar_img || S.selectedAvatar || "/static/avatars/pixi.webp");
  wireAvatarGallery("ob-avatar-gallery", (url)=>{ S.selectedAvatar = url; });
  S.selectedAvatar = active.avatar_img || S.selectedAvatar || "/static/avatars/pixi.webp";
  obVoiceStatus();
  obRenderStep();
}

function obVoiceStatus() {
  const el = $("#ob-voice-status");
  if (!el) return;
  el.className = "ob-status" + (S.ob.voiceReady ? " ok" : "");
  el.textContent = S.ob.voiceReady
    ? `Voiceprint ready${S.voiceNames?.length ? ": " + S.voiceNames.join(", ") : ""}. Spoken commands will be checked against it.`
    : "No voiceprint yet. Record samples, import a package, or skip - typed commands still work.";
}

function obRenderStep() {
  const step = S.ob.step;
  $$(".ob-step").forEach(s => s.classList.toggle("active", Number(s.dataset.step) === step));
  $$("#ob-progress i").forEach((dot, i) => {
    dot.classList.toggle("done", i + 1 < step);
    dot.classList.toggle("active", i + 1 === step);
  });
  $("#ob-back").classList.toggle("hidden", step === 1);
  $("#ob-next").textContent = step === 5 ? "Finish setup" : "Continue";
  $("#ob-next").disabled = false;
  obHint(step === 1 ? "Voice filters spoken commands - it never locks the app."
    : step === 2 ? "You can create more characters afterwards."
    : step === 3 ? "You can skip this and add face photos later."
    : step === 4 ? "Optional, but recommended for spoken commands."
    : "");
  if (step === 3) obStartCamera(); else obStopCamera();
  if (step === 5) obRenderSummary();
}

function obRenderSummary() {
  const box = $("#ob-summary");
  if (!box) return;
  const rows = [
    ["You", $("#ob-name").value.trim() || "-"],
    ["Companion", $("#ob-persona-name").value.trim() || "Pixi"],
    ["Voice", S.ob.voiceReady ? "ready" : "not added"],
    ["Face photos", S.ob.faceShots.length ? `${S.ob.faceShots.length} captured` : (S.faceEnrolled ? "already enrolled" : "skipped")],
    ["Privacy lock", $("#ob-app-lock").checked ? "on" : "off"],
    ["Typed commands", "always available"],
  ];
  box.innerHTML = rows.map(([k, v]) => `<div><span>${escapeHtml(k)}</span><b>${escapeHtml(v)}</b></div>`).join("");
}

async function obStartCamera() {
  if (obCam.stream || !navigator.mediaDevices?.getUserMedia) {
    if (!navigator.mediaDevices?.getUserMedia) $("#ob-face-hint").textContent = "Camera unavailable - skip this step.";
    return;
  }
  try {
    obCam.stream = await navigator.mediaDevices.getUserMedia({ video: { width: 640, height: 480, facingMode: "user" } });
    $("#ob-camera").srcObject = obCam.stream;
  } catch {
    $("#ob-face-hint").textContent = "Camera unavailable or permission denied - you can skip.";
  }
}

function obStopCamera() {
  if (obCam.stream) obCam.stream.getTracks().forEach(t => t.stop());
  obCam.stream = null;
  const v = $("#ob-camera");
  if (v) v.srcObject = null;
}

async function obShoot() {
  const v = $("#ob-camera");
  if (!v?.videoWidth) return toast("Camera is not ready yet.", "bad");
  if (S.ob.faceShots.length >= 3) return toast("Three photos captured. Clear them to redo.", "");
  const c = document.createElement("canvas");
  c.width = v.videoWidth;
  c.height = v.videoHeight;
  c.getContext("2d").drawImage(v, 0, 0, c.width, c.height);
  const blob = await new Promise(r => c.toBlob(r, "image/jpeg", 0.92));
  S.ob.faceShots.push(blob);
  const url = URL.createObjectURL(blob);
  obCam.urls.push(url);
  const img = document.createElement("img");
  img.src = url;
  img.alt = `Face capture ${S.ob.faceShots.length}`;
  $("#ob-face-thumbs").appendChild(img);
  $("#ob-face-count").textContent = `${S.ob.faceShots.length}/3`;
  $("#ob-shoot").disabled = S.ob.faceShots.length >= 3;
}

function obClearFace() {
  S.ob.faceShots = [];
  S.ob.faceUploaded = false;
  obCam.urls.forEach(u => URL.revokeObjectURL(u));
  obCam.urls = [];
  $("#ob-face-thumbs").innerHTML = "";
  $("#ob-face-count").textContent = "0/3";
  $("#ob-shoot").disabled = false;
}

async function obUploadFace() {
  if (!S.ob.faceShots.length || S.ob.faceUploaded) return true;
  const form = new FormData();
  S.ob.faceShots.forEach((b, i) => form.append("files", b, `face-${i}.jpg`));
  const res = await apiForm("/api/profile/face", form);
  if (!res.ok) {
    toast(res.error || "Could not save face photos.", "bad");
    return false;
  }
  S.ob.faceUploaded = true;
  toast(res.enrolled ? "Face saved and enrolled." : "Face photos saved for later enrollment.", "ok");
  return true;
}

async function obRecordVoice() {
  const name = $("#ob-name").value.trim() || "owner";
  const btn = $("#ob-voice-record");
  if (S.busy) return;
  btn.disabled = true;
  const status = $("#ob-voice-status");
  status.className = "ob-status";
  status.textContent = "Recording three samples. Speak naturally each time...";
  try {
    const samples = await recordClips(3, 4000, "voice sample");
    const form = new FormData();
    form.append("name", name);
    samples.forEach((s, i) => form.append("files", s, `sample-${i}.wav`));
    const res = await apiForm("/api/voice/enroll", form);
    if (res.ok) {
      S.ob.voiceReady = true;
      S.voiceCount = Math.max(1, S.voiceCount);
      S.voiceNames = [name];
      obVoiceStatus();
      toast("Voiceprint created.", "ok");
    } else {
      status.className = "ob-status bad";
      status.textContent = res.error || "Enrollment failed. Try longer samples.";
    }
  } catch (err) {
    status.className = "ob-status bad";
    status.textContent = err.message || "Microphone unavailable.";
  } finally {
    btn.disabled = false;
  }
}

async function obImportVoice() {
  const status = $("#ob-voice-status");
  status.className = "ob-status";
  status.textContent = "Scanning the Voice profile folder...";
  try {
    const res = await apiForm("/api/voice/import", new FormData());
    if (res.ok && res.voices?.length) {
      S.ob.voiceReady = true;
      S.voiceCount = res.voices.length;
      S.voiceNames = res.voices;
      obVoiceStatus();
      toast(`Imported: ${res.voices.join(", ")}`, "ok");
    } else {
      status.className = "ob-status bad";
      status.textContent = "No .gmm package found. Paste the models folder at the path above, then import again.";
    }
  } catch (err) {
    status.className = "ob-status bad";
    status.textContent = err.message;
  }
}

async function obNext() {
  if (S.ob.busy) return;
  const step = S.ob.step;
  if (step === 1 && !$("#ob-name").value.trim()) return obHint("Tell me what to call you first.");
  if (step === 2 && !$("#ob-persona-name").value.trim()) return obHint("Give your companion a name.");
  if (step === 5) return obFinish();
  if (step === 3 && S.ob.faceShots.length && !S.ob.faceUploaded) {
    S.ob.busy = true;
    $("#ob-next").disabled = true;
    obHint("Saving face photos...");
    const ok = await obUploadFace();
    S.ob.busy = false;
    $("#ob-next").disabled = false;
    if (!ok) return;
  }
  S.ob.step = Math.min(5, step + 1);
  obRenderStep();
}

function obBack() {
  if (S.ob.busy || S.ob.step <= 1) return;
  S.ob.step -= 1;
  obRenderStep();
}

async function obFinish() {
  if (S.ob.busy) return;
  const appLock = $("#ob-app-lock").checked;
  const pin = $("#ob-pin").value.trim();
  if (appLock && !S.ob.voiceReady && !pin && !S.hasPin) {
    return obHint("Add a voiceprint or PIN before turning on the privacy lock.");
  }
  S.ob.busy = true;
  $("#ob-next").disabled = true;
  $("#ob-next").textContent = "Saving...";
  obHint("Saving your setup...");
  const body = {
    user_name: $("#ob-name").value.trim(),
    language: $("#ob-lang").value,
    persona_name: $("#ob-persona-name").value.trim(),
    persona_role: $("#ob-role").value.trim(),
    persona_tagline: $("#ob-tagline").value.trim(),
    persona_prompt: $("#ob-prompt").value.trim(),
    persona_color: $("#ob-color").value,
    persona_avatar: $("#ob-avatar").value.trim(),
    persona_avatar_img: S.selectedAvatar || "/static/avatars/pixi.webp",
    persona_voice_id: $("#ob-voice")?.value || "pixi",
    app_lock: appLock,
    pin,
  };
  try {
    const res = await api("/api/onboarding", { method: "POST", body: JSON.stringify(body) });
    if (res.token) {
      S.token = res.token;
      sessionStorage.setItem("pixi_token", S.token);
    }
    localStorage.setItem("pixi_lang", body.language);
    S.lang = body.language;
    S.userName = body.user_name;
    S.userLanguage = body.language;
    S.appLock = !!res.app_lock;
    await enterApp(appLock ? "Setup saved. Privacy lock is on." : "Welcome to PIXI.");
  } catch (err) {
    obHint(err.message || "Could not save setup.");
    $("#ob-next").disabled = false;
    $("#ob-next").textContent = "Finish setup";
  } finally {
    S.ob.busy = false;
  }
}

async function rerunOnboarding() {
  try {
    await api("/api/onboarding/reset", { method: "POST" });
    $("#settings-modal").classList.add("hidden");
    showOnboarding();
  } catch (err) { toast(err.message, "bad"); }
}

/* ------------------------------------------------------------------ */
/* events */
/* ------------------------------------------------------------------ */
function setTtsUi() {
  const btn = $("#tts-toggle");
  if (!btn) return;
  btn.setAttribute("aria-pressed", S.tts ? "true" : "false");
  btn.classList.toggle("on", S.tts);
}

function setMode(classic) {
  document.body.classList.toggle("classic", classic);
  $("#mode-toggle").textContent = classic ? "Classic mode" : "New mode";
  $("#seg-new").classList.toggle("active", !classic);
  $("#seg-classic").classList.toggle("active", classic);
  setTimeout(applyHubTransform, 30);
}

async function clearConversation() {
  if (!confirm("Clear all conversation history?")) return;
  try {
    const res = await api("/api/history", { method: "POST", body: JSON.stringify({ clear: true, persona_id: S.personaId }) });
    if (res.ok) {
      $("#messages").innerHTML = `<div class="welcome"><div class="hello">Hey.</div><p class="muted">Clean slate. What are we doing?</p></div>`;
      toast("Conversation cleared.", "ok");
    }
  } catch (err) { toast(err.message, "bad"); }
}

function bind() {
  /* onboarding */
  $("#ob-next").onclick = obNext;
  $("#ob-back").onclick = obBack;
  $("#ob-shoot").onclick = obShoot;
  $("#ob-face-clear").onclick = obClearFace;
  $("#ob-voice-record").onclick = obRecordVoice;
  $("#ob-voice-import").onclick = obImportVoice;
  $("#ob-open-folder").onclick = async () => {
    try {
      const res = await api("/api/voice/open-folder", { method: "POST" });
      if (res.path) toast("Opened " + res.path, "ok");
    } catch (err) { toast(err.message, "bad"); }
  };
  $("#ob-copy-path").onclick = async () => {
    const text = $("#ob-voice-path").textContent;
    try { await navigator.clipboard.writeText(text); toast("Folder path copied.", "ok"); }
    catch { toast(text, ""); }
  };
  $("#ob-presets").addEventListener("click", (e) => {
    const btn = e.target.closest(".ob-preset");
    if (btn) obApplyPreset(btn.dataset.preset);
  });
  $("#ob-app-lock").addEventListener("change", obRenderSummary);
  $("#rerun-onboarding").onclick = rerunOnboarding;
  $("#p-avatar-photo") && ($("#p-avatar-photo").onclick = captureAvatarPhoto);
  $("#p-avatar-upload") && ($("#p-avatar-upload").onclick = () => $("#p-avatar-file").click());
  $("#p-avatar-file") && ($("#p-avatar-file").onchange = (e) => { const f=e.target.files?.[0]; if(f) stylizeAvatarFile(f); e.target.value=""; });

  /* setup */
  $("#setup-record").addEventListener("pointerdown", (e) => { e.preventDefault(); setupRecord($("#setup-record")); });
  $("#setup-save").onclick = setupSave;
  $("#setup-import").onclick = importPackages;
  $("#clear-conv").onclick = clearConversation;

  /* unlock */
  $("#unlock-mic").addEventListener("pointerdown", (e) => { e.preventDefault(); unlockVoice($("#unlock-mic")); });
  $("#unlock-retry").onclick = importPackages;
  $("#unlock-face").onclick = () => openCamera("unlock");
  $("#unlock-pin").onclick = () => {
    $("#unlock-pin-row").classList.remove("hidden");
    $("#unlock-pin-input").focus();
  };
  $("#unlock-pin-go").onclick = unlockPin;
  $("#unlock-pin-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); unlockPin(); }
  });

  /* chat */
  $("#send").onclick = () => sendText($("#text").value);
  $("#text").addEventListener("input", autosize);
  $("#text").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendText($("#text").value); }
  });
  $("#mic").addEventListener("pointerdown", (e) => { e.preventDefault(); talk($("#mic")); });
  $("#orb").addEventListener("pointerdown", (e) => { e.preventDefault(); talk($("#orb")); });

  /* double-press Space toggles the mic; Esc cancels */
  let lastSpace = 0;
  document.addEventListener("keydown", (e) => {
    if (e.code !== "Space" || e.repeat) return;
    const t = e.target;
    if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable)) return;
    if ($("#app").classList.contains("hidden")) return;
    if (document.querySelector(".modal:not(.hidden)")) return;
    const now = Date.now();
    if (now - lastSpace > 420) { lastSpace = now; return; }
    lastSpace = 0;
    e.preventDefault();
    talk(null, "space");
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || !S.micStop) return;
    e.preventDefault();
    S.micStop();
  });
  $("#voice-channel").addEventListener("click", () => talk($("#voice-channel")));
  $("#voice-clear").onclick = clearConversation;
  $("#lang").value = S.lang;
  $("#lang").onchange = () => { S.lang = $("#lang").value; localStorage.setItem("pixi_lang", S.lang); };
  $("#tts-toggle").onclick = () => {
    S.tts = !S.tts;
    localStorage.setItem("pixi_tts", S.tts ? "1" : "0");
    setTtsUi();
    if (!S.tts) window.speechSynthesis?.cancel();
  };
  setTtsUi();

  /* top nav */
  $("#open-settings").onclick = openSettings;
  $("#open-memory").onclick = () => { $("#memory-modal").classList.remove("hidden"); loadMemory($("#memory-search").value.trim()); };
  $("#open-skills").onclick = () => { loadSkills(); $("#skills-modal").classList.remove("hidden"); };
  $("#open-characters").onclick = openCharacters;
  $("#lock-now").onclick = () => {
    if (!S.appLock) {
      toast('App lock is off. Turn on "Require PIN or voice to open PIXI" in Settings to use it.', '');
      return;
    }
    lockOut("Locked. Use your voice or PIN.");
  };
  $("#new-persona").onclick = () => openPersonaEditor();
  $("#character-new").onclick = () => openPersonaEditor();
  $("#mode-toggle").onclick = () => setMode(!document.body.classList.contains("classic"));
  $("#seg-new").onclick = () => setMode(false);
  $("#seg-classic").onclick = () => setMode(true);
  $("#float-toggle").onclick = () => {
    const on = !document.body.classList.contains("floating");
    document.body.classList.toggle("floating", on);
    $("#float-toggle").textContent = on ? "Docked" : "Floating";
    setTimeout(applyHubTransform, 30);
  };
  $("#awareness-toggle").onclick = toggleAwareness;

  /* node chips */
  $$(".node").forEach(btn => btn.onclick = () => {
    const node = btn.dataset.node;
    if (node === "memory") { $("#memory-modal").classList.remove("hidden"); loadMemory(""); }
    else if (node === "skills") $("#open-skills").click();
    else if (node === "character") openCharacters();
    else if (node === "settings") openSettings();
  });

  /* voice tabs */
  $$(".mini-tab[data-vtab]").forEach(tab => tab.onclick = () => {
    $$(".mini-tab[data-vtab]").forEach(t => t.classList.toggle("active", t === tab));
    $("#voice-pane").classList.toggle("hidden", tab.dataset.vtab !== "voice");
    $("#notes-pane").classList.toggle("hidden", tab.dataset.vtab !== "notes");
  });

  /* hub tabs */
  $$(".mini-tab[data-htab]").forEach(tab => tab.onclick = () => {
    $$(".mini-tab[data-htab]").forEach(t => t.classList.toggle("active", t === tab));
    $("#hub-canvas").dataset.tab = tab.dataset.htab;
    $("#hub-hint").textContent = tab.dataset.htab === "gesture"
      ? "Drag to rotate  /  scroll to zoom  /  release to settle"
      : "Drag to rotate the sketch  /  scroll to zoom";
  });
  $$("#hub-suggestions li").forEach(li => li.onclick = () => {
    $("#hub-input").value = li.dataset.prompt;
    loadVisual(li.dataset.prompt);
  });
  $("#hub-go").onclick = () => loadVisual($("#hub-input").value);
  $("#hub-input").addEventListener("keydown", (e) => { if (e.key === "Enter") loadVisual($("#hub-input").value); });

  /* world */
  $("#world-refresh").onclick = loadWorld;

  /* memory */
  let timer;
  $("#memory-search").addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => loadMemory($("#memory-search").value.trim()), 350);
  });
  $("#memory-add").onclick = () => addMemory("fact");
  $("#note-add").onclick = () => addMemory("note");
  $("#memory-chunk").onclick = compressMemory;
  $("#memory-chunk-2").onclick = compressMemory;
  $("#memory-refresh").onclick = () => loadMemory();

  /* settings */
  $("#settings-modal").addEventListener("click", (e) => { if (e.target.id === "settings-modal") $("#settings-modal").classList.add("hidden"); });
  const saveBtn = document.createElement("button");
  saveBtn.className = "btn primary";
  saveBtn.textContent = "Save settings";
  saveBtn.onclick = saveSettings;
  $("#settings-modal .modal-body").appendChild(saveBtn);
  $("#set-key-test").onclick = async () => {
    const btn = $("#set-key-test");
    btn.disabled = true;
    try {
      const r = await api("/api/settings/test", { method: "POST" });
      if (r.ok) {
        const src = r.source === "env" ? "  /  from aura/.env" : r.source === "settings" ? "  /  from Settings" : "";
        toast(`Key works  /  ${r.model || "grok"}${src}`, "ok");
      } else {
        toast(`Key check failed: ${r.error || "unknown error"}`, "bad");
      }
    } catch (e) { toast(e.message, "bad"); }
    finally { btn.disabled = false; }
  };
  $("#voice-import").onclick = importPackages;
  $("#voice-new-record").onclick = async () => {
    const name = $("#voice-new-name").value.trim();
    if (!name) return toast("Enter a name first.", "bad");
    try {
      const samples = await recordClips(3);
      const form = new FormData();
      form.append("name", name);
      samples.forEach((s, i) => form.append("files", s, `s${i}.wav`));
      const res = await apiForm("/api/voice/enroll", form);
      toast(res.ok ? "Voice enrolled." : (res.error || "Failed"), res.ok ? "ok" : "bad");
    } catch (err) { toast(err.message, "bad"); }
  };
  $("#voice-calibrate").onclick = async () => {
    try {
      toast("Recording a calibration sentence...", "");
      const blob = await recordFixed(4000);
      const form = new FormData();
      form.append("audio", blob, "calibrate.wav");
      const res = await apiForm("/api/voice/calibrate", form);
      if (res.suggested != null) {
        $("#voice-thresh").value = res.suggested;
        $("#voice-thresh-label").textContent = Number(res.suggested).toFixed(2);
        toast(`Suggested threshold ${res.suggested}. Save to apply.`, "ok");
      } else {
        toast(res.message || "Calibration needs a longer, clearer sample.", "bad");
      }
    } catch (err) { toast(err.message, "bad"); }
  };
  $("#voice-thresh").oninput = () => { $("#voice-thresh-label").textContent = Number($("#voice-thresh").value).toFixed(2); };
  $("#face-thresh").oninput = () => { $("#face-thresh-label").textContent = Number($("#face-thresh").value).toFixed(3); };
  $("#face-models").onclick = async () => {
    toast("Downloading OpenCV face models...", "");
    try {
      const r = await api("/api/face/models", { method: "POST" });
      toast(r.ready ? "Face models ready." : (r.error || "Download failed"), r.ready ? "ok" : "bad");
    } catch (err) { toast(err.message, "bad"); }
  };
  $("#face-enroll").onclick = async () => {
    const name = $("#set-name").value.trim() || "owner";
    await openCamera("enroll", name);
  };

  /* personae */
  $("#persona-modal").addEventListener("click", (e) => { if (e.target.id === "persona-modal") $("#persona-modal").classList.add("hidden"); });
  $("#p-save").onclick = savePersona;
  $("#p-delete").onclick = deletePersona;
  $$("[data-close]").forEach(b => b.onclick = () => b.closest(".modal").classList.add("hidden"));

  /* camera */
  $("#camera-shoot").onclick = captureShot;
  $("#camera-modal").addEventListener("click", (e) => { if (e.target.id === "camera-modal") closeCamera(); });

  bindHubGestures();
  applyHubTransform();
  window.addEventListener("beforeunload", () => { if (S.ws) S.ws.close(); });
}

async function boot() {
  bind();
  try {
    const st = await loadState();
    // First run: account + character + face + voice questions.
    if (!st.onboarded) {
      showOnboarding();
      return;
    }
    // Voice NEVER locks the app by itself. Only the optional privacy lock does.
    if (st.settings?.app_lock) {
      if (S.token) {
        try {
          await api("/api/memory?limit=1");
          await enterApp();
          return;
        } catch { /* token expired */ }
      }
      showLock("unlock");
      refreshLockButtons();
      return;
    }
    // Normal launch: no lock screen, typed commands work immediately.
    await enterApp();
  } catch (err) {
    console.error(err);
    showLock("unlock");
    refreshLockButtons();
    toast("Could not reach the PIXI server: " + err.message, "bad");
  }
}

window.addEventListener("load", boot);
