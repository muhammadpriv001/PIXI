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
  neuralTts: localStorage.getItem("pixi_neural_tts") !== "0",
  ttsAudio: null,
  ttsToken: 0,
  mood: null,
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
  selectedAvatar: "/api/characters/pixi/images/avatar.webp",
};

const VOICE_CATALOG = [
  { id: "pixi",  label: "Pixi - female, warm (Friday-like)",   gender: "female", hint: ["zira","aria","jenny","samantha","victoria","google uk english female","female"], rate: 1.02, pitch: 1.12, volume: 1 },
  { id: "atlas", label: "Atlas - British, sharp (JARVIS-style)", gender: "male", locale: "en-GB", hint: ["thomas","ryan","george","daniel","google uk english male","english united kingdom"], rate: 1.08, pitch: 0.92, volume: 1 },
  { id: "nova",  label: "Nova - female, bright",               gender: "female", locale: "en-US", hint: ["ava","sara","libby","hazel","emma","google us english","female"], rate: 1.08, pitch: 1.18, volume: 1 },
  { id: "kai",   label: "Kai - male, calm American",            gender: "male",   locale: "en-US", hint: ["andrew","christopher","guy","eric","roger","davis","google us english male","male"], rate: 0.98, pitch: 0.86, volume: 1 },
  { id: "mira",  label: "Mira - female, calm",                 gender: "female", hint: ["sonia","natasha","susan","linda","serena","female"], rate: 0.96, pitch: 1.04, volume: 0.98 },
  { id: "ember", label: "Ember - female, bold",                gender: "female", hint: ["michelle","jenny","aria","female"], rate: 1.04, pitch: 1.08, volume: 1 },
  { id: "sage",  label: "Sage - neutral, steady",              gender: "neutral",hint: ["alex","davis","mark","guy","male"], rate: 0.98, pitch: 0.96, volume: 1 },
];

function voiceProfileFor(persona) {
  const id = (persona?.voice_id || persona?.id || "pixi").toLowerCase();
  return VOICE_CATALOG.find(v => v.id === id) || VOICE_CATALOG[0];
}

function pickBrowserVoice(profile) {
  const voices = window.speechSynthesis ? window.speechSynthesis.getVoices() : [];
  if (!voices.length) return null;
  const target = (LANG_LOCALE[uiLang()] || "en-US").toLowerCase();
  const base = target.slice(0, 2);
  const english = base === "en";
  const hints = profile.hint || [];
  let best = null, bestScore = -999;
  for (const v of voices) {
    const name = (v.name || "").toLowerCase();
    const vl = (v.lang || "").toLowerCase();
    let score = 0;
    if (vl === target) score += 12;
    else if (vl.startsWith(base)) score += 7;
    else if (vl.startsWith("en")) score += english ? 3 : -4;
    else score -= 8;
    // Keep Atlas British and Kai American even if both are male.
    if (english && profile.locale) {
      if (vl === profile.locale.toLowerCase()) score += 7;
      else if (vl.startsWith(profile.locale.slice(0, 2))) score += 2;
    }
    hints.forEach((h, i) => { if (name.includes(h) || vl.includes(h)) score += (hints.length - i) * 1.1; });
    const maleName = /(david|mark|george|daniel|guy|ryan|james|brian|thomas|andrew|alex)/.test(name);
    const femaleName = /(zira|jenny|aria|sara|sonia|ava|hazel|libby|samantha|michelle|victoria|susan|emma|serena)/.test(name);
    if (profile.gender === "male" && maleName) score += 5;
    if (profile.gender === "male" && femaleName) score -= 8;
    if (profile.gender === "female" && femaleName) score += 5;
    if (profile.gender === "female" && maleName) score -= 8;
    if (score > bestScore) { bestScore = score; best = v; }
  }
  return best;
}

function avatarFace(url) {
  if (!url) return "";
  if (url.includes("/custom/")) return url;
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


const LANG_LOCALE = { auto: "en-US", en: "en-US", roman: "en-IN" };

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

function fillLanguageSelects() {
  $$(".lang-select").forEach((sel) => {
    sel.innerHTML = LANG_OPTIONS
      .map(([value, label]) => `<option value="${value}">${label}</option>`)
      .join("");
    sel.value = S.lang || "auto";
  });
}

function syncLanguageSelects() {
  $$(".lang-select").forEach((sel) => { sel.value = S.lang || "auto"; });
}

function setMood(m, opts = {}) {
  if (!m || !m.label) return;
  S.mood = m;
  const chip = $("#mood-chip");
  if (chip) {
    chip.classList.remove("hidden");
    chip.dataset.mood = m.label;
    chip.title = `Detected from your ${m.source || "words"}${m.signals?.length ? " - " + m.signals.join(", ") : ""}`;
    const label = $("#mood-label");
    if (label) label.textContent = m.label;
  }
  const readout = $("#mood-readout");
  if (readout) {
    const conf = Math.round((m.confidence || 0) * 100);
    const sig = (m.signals || []).slice(0, 3).join(", ");
    readout.innerHTML = `Current mood: <b>${escapeHtml(m.label)}</b> (${conf}% confidence, ${escapeHtml(m.source || "text")})` +
      (sig ? ` - ${escapeHtml(sig)}` : "");
  }
  if (opts.pose) {
    const pose = {
      happy: "happy", excited: "happy", playful: "happy",
      sad: "sad", tired: "sleep",
      stressed: "side", anxious: "side", frustrated: "side",
      angry: "surprised", curious: "surprised",
    }[m.label];
    if (pose) setCharacterPose(pose, `You seem ${m.label} - I'm here.`);
  }
}

function applyLanguage(lang, opts = {}) {
  S.lang = lang || "auto";
  if (S.lang !== "auto") S.userLanguage = S.lang;
  localStorage.setItem("pixi_lang", S.lang);
  syncLanguageSelects();
  if (opts.persist !== false && S.token) {
    api("/api/settings", { method: "POST", body: JSON.stringify({ user_language: S.lang }) }).catch(() => {});
  }
  if (opts.announce !== false && $("#onboard") && !$("#onboard").classList.contains("hidden") && S.ob) {
    setTimeout(() => obNarrateStep(S.ob.step || 1), 160);
  }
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
function setSpeaking(on) {
  document.body.classList.toggle("speaking", on);
  $("#ob-speaking")?.classList.toggle("on", on);
}

function stopSpeech() {
  S.ttsToken++;
  _pendingSpeak = null;
  if (S.ttsAudio) {
    try { S.ttsAudio.pause(); } catch { /* noop */ }
    if (S.ttsAudio.dataset?.url) URL.revokeObjectURL(S.ttsAudio.dataset.url);
    S.ttsAudio = null;
  }
  if (window.speechSynthesis) {
    try { window.speechSynthesis.cancel(); } catch { /* noop */ }
  }
  setSpeaking(false);
}

function normalizeSpeechText(text) {
  return String(text)
    .replace(/\bPIXI\b/g, "Piksee")
    .replace(/\bPixi\b/g, "Piksee")
    .replace(/\bMira\b/g, "Meera")
    .replace(/\bmira\b/g, "Meera");
}

function browserSpeak(clean, profile) {
  if (!window.speechSynthesis) return;
  const u = new SpeechSynthesisUtterance(normalizeSpeechText(clean));
  u.lang = LANG_LOCALE[uiLang()] || "en-US";
  const match = pickBrowserVoice(profile);
  if (match) u.voice = match;
  let rate = profile.rate ?? 1.0;
  let pitch = profile.pitch ?? 1.0;
  const moodLabel = S.mood?.label;
  if (moodLabel === "tired" || moodLabel === "sad") { rate *= 0.92; pitch -= 0.04; }
  else if (moodLabel === "stressed" || moodLabel === "anxious" || moodLabel === "angry") { rate *= 0.94; pitch -= 0.03; }
  else if (moodLabel === "excited" || moodLabel === "happy") { rate *= 1.04; }
  u.rate = Math.max(0.7, Math.min(1.3, rate));
  u.pitch = Math.max(0.6, Math.min(1.4, pitch));
  u.volume = profile.volume ?? 1.0;
  u.onstart = () => setSpeaking(true);
  u.onend = () => setSpeaking(false);
  u.onerror = () => setSpeaking(false);
  window.speechSynthesis.speak(u);
}

function prefetchTts(text, personaOverride = null) {
  if (!S.tts || !S.neuralTts) return;
  const clean = normalizeSpeechText(String(text)
    .replace(/```[\s\S]*?```/g, " code block ")
    .replace(/[*_`#>]/g, "")
    .replace(/\[(.*?)\]\(.*?\)/g, "$1")
    .slice(0, 900).trim());
  if (!clean) return;
  const persona = personaOverride || (S.personas || []).find(x => x.id === S.personaId) || S.personas[0] || { voice_id: "pixi" };
  const profile = voiceProfileFor(persona);
  fetch("/api/tts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text: clean, voice_id: profile.id, lang: uiLang() }),
  }).catch(() => {});
}

async function speak(text, personaOverride = null) {
  if (!S.tts) return;
  const clean = String(text)
    .replace(/```[\s\S]*?```/g, " code block ")
    .replace(/[*_`#>]/g, "")
    .replace(/\[(.*?)\]\(.*?\)/g, "$1")
    .slice(0, 900);
  if (!clean.trim()) return;
  const spoken = normalizeSpeechText(clean);
  const persona = personaOverride || (S.personas || []).find(x => x.id === S.personaId) || S.personas[0] || { voice_id: "pixi" };
  const profile = voiceProfileFor(persona);
  stopSpeech();
  const token = S.ttsToken;
  if (S.neuralTts) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 6000);
    try {
      const res = await fetch("/api/tts", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: spoken, voice_id: profile.id, lang: uiLang() }),
        signal: ctrl.signal,
      });
      clearTimeout(timer);
      if (!res.ok) throw new Error(`tts ${res.status}`);
      const blob = await res.blob();
      if (token !== S.ttsToken) return;
      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      audio.dataset.url = url;
      S.ttsAudio = audio;
      audio.onended = () => {
        setSpeaking(false);
        URL.revokeObjectURL(url);
        if (S.ttsAudio === audio) S.ttsAudio = null;
      };
      audio.onerror = () => {
        setSpeaking(false);
        URL.revokeObjectURL(url);
        if (S.ttsAudio === audio) S.ttsAudio = null;
      };
      setSpeaking(true);
      try {
        await audio.play();
        return;
      } catch (err) {
        setSpeaking(false);
        URL.revokeObjectURL(url);
        if (S.ttsAudio === audio) S.ttsAudio = null;
        // Autoplay blocked (no user gesture yet): queue and retry on first interaction.
        if (err?.name === "NotAllowedError") {
          queueSpeak(spoken, persona);
          return;
        }
        // other playback issue - fall through to browser TTS
      }
    } catch {
      clearTimeout(timer);
      if (token !== S.ttsToken) return;
      // offline or cloud voice failed: use the local browser voice
    }
  }
  if (token !== S.ttsToken) return;
  browserSpeak(spoken, profile);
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
  S.userGender = st.settings?.user_gender || "prefer_not_to_say";
  S.userLanguage = st.settings?.user_language || "auto";
  if (!localStorage.getItem("pixi_lang") && st.settings?.user_language) S.lang = st.settings.user_language;
  syncLanguageSelects();
  const active = st.active || S.personas.find(p => p.is_active) || S.personas[0];
  if (active) S.personaId = active.id;

  $("#engine-pill").textContent = "opencode";
  $("#engine-pill").classList.toggle("live", true);
  $("#engine-pill").classList.toggle("off", false);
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

async function loadCharacterGreeting(speakIt = false) {
  const p = (S.personas||[]).find(x=>x.id===S.personaId) || {};
  if (!p.id) return "";
  let line = p.tagline || "Ready.";
  try {
    const r = await api(`/api/characters/${encodeURIComponent(p.id)}/greeting`);
    if (r?.ok) {
      line = r.text || line;
      setCharacterPose(r.pose || "idle", line);
    } else {
      setCharacterPose("idle", line);
    }
  } catch {
    setCharacterPose("idle", line);
  }
  if (speakIt) {
    let spoken = line;
    if (uiLang() !== "en") {
      spoken = obLine("intros", p.id, p.name) || line;
    } else {
      const tagline = (p.tagline || "").trim();
      if (tagline && !line.toLowerCase().includes(tagline.toLowerCase().slice(0, 12))) {
        spoken = `${line} ${tagline}`;
      }
    }
    speak(spoken, p);
  }
  return line;
}

function setAvatarSlot(el, p, cls = "avatar-img") {
  if (!el) return;
  const url = p?.avatar_img ? avatarFace(p.avatar_img) : "";
  if (url) {
    el.innerHTML = avatarImg(url, cls);
    el.classList.add("has-img");
  } else {
    el.textContent = p?.avatar || (p?.name || "P")[0];
    el.classList.remove("has-img");
  }
}

function applyPersona(p, opts = {}) {
  if (!p) return;
  const color = p.color || "#22d3ee";
  document.documentElement.style.setProperty("--accent", color);
  $("#persona-name")?.replaceChildren(document.createTextNode(p.name || "PIXI"));
  $("#persona-avatar") && ($("#persona-avatar").textContent = p.avatar || (p.name || "P")[0]);
  if ($("#brand-avatar")) setAvatarSlot($("#brand-avatar"), p);
  else setAvatarSlot($("#brand"), p);
  setAvatarSlot($("#orb-letter"), p);
  setAvatarSlot($("#lock-letter"), p);
  const brandName = $("#brand-name");
  if (brandName) {
    brandName.textContent = p.name || "PIXI";
    brandName.title = "PIXI - Personal Interactive eXpression Interpreter";
  }
  const brandRole = $("#brand-role");
  if (brandRole) brandRole.textContent = p.role || "Personal AI bridge";
  const lockName = $("#lock-name");
  if (lockName) lockName.textContent = p.name || "PIXI";
  const lockSub = $("#lock-sub");
  if (lockSub && p.tagline) lockSub.textContent = p.tagline;
  $("#node-character-name").textContent = p.name || "-";
  const title = $("#voice-title");
  if (title) title.textContent = p.id === "pixi" ? "SYSTEM READY" : (p.name || "CHARACTER").toUpperCase() + " READY";
  const hero = $("#voice-sub");
  if (hero) hero.textContent = p.tagline || "Speak or type - I can act on this PC.";
  setCharacterPose("idle", p.tagline || "Ready.");
  setTimeout(() => loadCharacterGreeting(!!opts.speak), 800);
}

function renderPersonas() {
  const strip = $("#persona-strip-list");
  if (!strip) return;
  strip.innerHTML = "";
  for (const p of S.personas) {
    const b = document.createElement("button");
    b.className = "persona" + (p.id === S.personaId ? " active" : "") + (p.avatar_img ? " has-img" : "");
    b.style.setProperty("--persona-color", p.color || "#22d3ee");
    b.style.color = p.color || "#22d3ee";
    if (p.avatar_img) b.innerHTML = avatarImg(avatarFace(p.avatar_img), "avatar-img");
    else b.textContent = p.avatar || (p.name || "?")[0];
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
    try { await api(`/api/personas/${id}/activate`, { method: "POST" }); } catch { /* switch locally anyway */ }
    S.personas.forEach(x => { x.is_active = x.id === id ? 1 : 0; });
  }
  S.personaId = id;
  applyPersona(p, { speak: activate });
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
  if (!S.token && !S.appLock) S.token = sessionStorage.getItem("pixi_token") || "local";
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

async function sendText(text, voiceMood = null) {
  text = (text || "").trim();
  if (!text) return;
  addMessage("user", text);
  $("#text").value = "";
  autosize();
  const typing = addTyping();
  $("#orb").classList.add("listening");
  try {
    // Decider: route visual-like requests from upper chat to visual session.
    try {
      const routeRes = await api("/api/route", { method: "POST", body: JSON.stringify({ text }) });
      if (routeRes.route === "visual") {
        typing.remove();
        addMessage("assistant", "Sending this to the Visual session...");
        await loadVisual(text);
        return;
      }
    } catch (_) { /* fall back to normal chat */ }
    const res = await api("/api/chat", {
      method: "POST",
      body: JSON.stringify({ text, persona_id: S.personaId, lang: S.lang, voice_mood: voiceMood || undefined }),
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
    if (res.mood) setMood(res.mood);
    const moodPose = {
      happy: "happy", excited: "happy", playful: "happy",
      sad: "sad", tired: "sleep",
      stressed: "side", anxious: "side", frustrated: "side",
      angry: "surprised", curious: "surprised",
    }[res.mood?.label];
    const replyText = (res.reply || "").toLowerCase();
    const pose = moodPose || (/error|failed|sorry|cannot|can't/.test(replyText) ? "sad" : /done|ready|great|success|nice|good|happy|perfect/.test(replyText) ? "happy" : /wow|surpris|whoa|oh!/.test(replyText) ? "surprised" : /checking|looking|let me|working|hmm/.test(replyText) ? "side" : "idle");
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
  if (check.mood) setMood(check.mood);
  sendText(text, check.mood);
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
    const cal = Array.isArray(res.calendar) ? res.calendar : [];
    if (cal.length) {
      const head = document.createElement("div");
      head.className = "muted small";
      head.style.margin = "10px 0 6px";
      head.textContent = "Upcoming schedule";
      box.appendChild(head);
      cal.slice(0,5).forEach(ev => {
        const el = document.createElement("article");
        el.className = "world-card";
        const when = ev.start ? new Date(ev.start).toLocaleString([], {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}) : '';
        el.innerHTML = `<span class="tag">CALENDAR</span>
          <h4>${escapeHtml(ev.summary || '(no title)')}</h4>
          <p>${escapeHtml(when)}${ev.location ? ' ? ' + escapeHtml(ev.location) : ''}</p>`;
        box.appendChild(el);
      });
    }
    const emails = Array.isArray(res.emails) ? res.emails : [];
    if (emails.length) {
      const head = document.createElement("div");
      head.className = "muted small";
      head.style.margin = "10px 0 6px";
      head.textContent = "Recent Gmail";
      box.appendChild(head);
      emails.slice(0,3).forEach(em => {
        const el = document.createElement("article");
        el.className = "world-card";
        el.innerHTML = `<span class="tag">GMAIL</span>
          <h4>${escapeHtml(em.subject || '(no subject)')}</h4>
          <p>${escapeHtml(em.from || '')}</p>`;
        box.appendChild(el);
      });
    }
    const st = res.stats || {};
    const g = res.google || {};
    $("#world-stats").textContent = `${st.memories ?? 0} memories  /  ${st.intentions ?? 0} open loops${g.connected ? '  /  Google connected' : ''}`;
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
/* visual hub (Three.js via OpenCode secondary session) */
/* ------------------------------------------------------------------ */
function renderVisualHtml(html) {
  const frame = $("#visual-frame");
  const empty = $("#hub-empty");
  if (!frame) return;
  if (html) {
    frame.srcdoc = html;
    frame.classList.add("show");
    empty?.classList.add("hidden");
  } else {
    frame.removeAttribute("srcdoc");
    frame.classList.remove("show");
    empty?.classList.remove("hidden");
  }
}

async function loadVisual(prompt) {
  prompt = (prompt || "").trim();
  if (!prompt) return;
  $("#hub-engine").textContent = "generating...";
  $("#hub-caption").textContent = prompt;
  $("#hub-result").textContent = "Generating 3D visual with OpenCode...";
  try {
    const start = await api("/api/visual", { method: "POST", body: JSON.stringify({ prompt }) });
    if (start.html) { // backward compat
      renderVisualHtml(start.html || "");
      $("#hub-title").textContent = "Visual ready";
      $("#hub-caption").textContent = "Same session: send another prompt to edit this visual.";
      $("#hub-engine").textContent = "opencode / three.js";
      return;
    }
    const jobId = start.job_id;
    if (!jobId) throw new Error("No visual job started.");
    const deadline = Date.now() + 180000;
    while (Date.now() < deadline) {
      await new Promise(r => setTimeout(r, 1500));
      const st = await api(`/api/visual/status?job_id=${encodeURIComponent(jobId)}`);
      if (st.status === "done") {
        renderVisualHtml(st.html || "");
        $("#hub-title").textContent = "Visual ready";
        $("#hub-caption").textContent = "Send another prompt to edit this visual, or Discard to start fresh.";
        $("#hub-engine").textContent = "opencode / three.js";
        $("#hub-result").textContent = "";
        setTicker(`visual  /  ${prompt.slice(0, 48)}`);
        logEvent(`visual  /  ${prompt.slice(0, 48)}`);
        return;
      }
      if (st.status === "error") {
        throw new Error(st.error || "Visual generation failed.");
      }
      $("#hub-result").textContent = "Generating 3D visual with OpenCode...";
    }
    throw new Error("Visual generation timed out.");
  } catch (err) {
    $("#hub-engine").textContent = "error";
    $("#hub-result").textContent = err.message || "Visual generation failed.";
    toast(err.message, "bad");
  }
}

async function discardVisual() {
  try {
    await api("/api/visual", { method: "POST", body: JSON.stringify({ reset: true, prompt: "" }) });
  } catch (e) { /* ignore */ }
  renderVisualHtml("");
  $("#hub-title").textContent = "Visual sandbox";
  $("#hub-caption").textContent = "Prompt below uses a dedicated OpenCode session to generate/edit a Three.js graphic.";
  $("#hub-result").textContent = "";
  $("#hub-engine").textContent = "ready";
  $("#hub-input").value = "";
  setTicker("visual  /  cleared");
}

function bindHubGestures() { /* no-op: Three.js iframe handles interaction */ }

/* ------------------------------------------------------------------ */
/* settings + personas editors */
/* ------------------------------------------------------------------ */
async function openSettings() {
  try {
    const st = await api("/api/state");
    const s = st.settings || {};
    $("#set-name").value = s.user_name || "";
    $("#set-gender").value = s.user_gender || "prefer_not_to_say";
    const pin = $("#set-pin"); if (pin) pin.value = "";
    const vt = $("#voice-thresh"); if (vt) vt.value = Number(s.voice_threshold || 2.5);
    const vtl = $("#voice-thresh-label"); if (vtl) vtl.textContent = Number(s.voice_threshold || 2.5).toFixed(2);
    const ft = $("#face-thresh"); if (ft) ft.value = Number(s.face_threshold || 0.363);
    const ftl = $("#face-thresh-label"); if (ftl) ftl.textContent = Number(s.face_threshold || 0.363).toFixed(3);
    const fr = $("#set-face-required"); if (fr) fr.checked = !!s.face_required;
    const al = $("#set-app-lock"); if (al) al.checked = !!s.app_lock;
    const nt = $("#set-neural-tts"); if (nt) nt.checked = !!S.neuralTts;
    if (S.mood) setMood(S.mood, { pose: false });
    const fs = $("#face-state");
    if (fs) fs.textContent = st.face_models_ready
      ? (st.face_enrolled ? "Face models ready  /  face enrolled." : "Face models ready  /  not enrolled yet.")
      : "Face models not downloaded yet.";
    const box = $("#voice-profiles");
    if (box) {
      box.innerHTML = "";
      for (const v of st.voices || []) {
        const el = document.createElement("div");
        el.className = "profile-row";
        el.innerHTML = `<b>${escapeHtml(v.name)}</b><span class="muted small">${v.samples || 0} samples</span><span class="pill">enrolled</span>`;
        box.appendChild(el);
      }
      if (!st.voices?.length) box.innerHTML = `<p class="muted small">No voice profiles yet.</p>`;
    }
    const mem = $("#memory-db-info"); if (mem) mem.textContent = `${st.stats?.memories ?? 0} memories  /  ${st.stats?.turns ?? 0} turns  /  local SQLite`;
    $("#settings-modal").classList.remove("hidden");
  } catch (err) { toast(err.message, "bad"); }
}

async function saveSettings() {
  const body = {
    user_name: $("#set-name").value.trim(),
    user_gender: $("#set-gender")?.value || "prefer_not_to_say",
    language: $("#set-lang")?.value || "auto",
    voice_threshold: Number($("#voice-thresh")?.value || 2.5),
    face_threshold: Number($("#face-thresh")?.value || 0.363),
    face_required: !!$("#set-face-required")?.checked,
    app_lock: !!$("#set-app-lock")?.checked,
    google_client_id: $("#set-google-client-id")?.value.trim() || "",
    google_client_secret: $("#set-google-client-secret")?.value.trim() || "",
    fish_api_key: $("#set-fish-key")?.value.trim() || "",
  };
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
  S.selectedAvatar = p?.avatar_img || (S.avatars[0]?.url || "/api/characters/pixi/images/avatar.webp");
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
    } else if (data.type === "opencode.done") {
      const ok = data.ok !== false;
      const secs = data.seconds != null ? ` (${data.seconds}s)` : "";
      toast(ok ? `OpenCode task finished${secs}.` : `OpenCode task failed${secs}.`, ok ? "ok" : "bad");
      addMsg("assistant", `**OpenCode task ${ok ? "finished" : "failed"}${secs}**\n\n${data.output || ""}`);
      logEvent(`opencode ${ok ? "done" : "failed"}`);
      loadTools();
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
    prompt: "", color: "#22d3ee", avatar: "P", avatar_img: "/api/characters/pixi/images/avatar.webp", voice_id: "pixi",
  },
  atlas: {
    name: "Atlas", role: "Mission control", tagline: "Composed. Precise. Always online.",
    prompt: "You are Atlas, a mission-control companion. Be precise, structured and calm. Lead with the answer, then the steps. Challenge vague plans and keep the user on track.",
    color: "#34d399", avatar: "A", avatar_img: "/api/characters/atlas/images/avatar.webp", voice_id: "atlas",
  },
  nova: {
    name: "Nova", role: "Creative spark", tagline: "Bright ideas, fast moves.",
    prompt: "You are Nova, a bright, energetic creative partner. Be warm, witty and encouraging. Keep momentum high and make hard problems feel possible.",
    color: "#fbbf24", avatar: "N", avatar_img: "/api/characters/nova/images/avatar.webp", voice_id: "nova",
  },
  kai: {
    name: "Kai", role: "Technical partner", tagline: "Few words. Sharp results.",
    prompt: "You are Kai, a dry-witted male technical partner. Be calm, precise and a little sardonic but kind. You are excellent with systems, debugging and getting straight to the point.",
    color: "#a78bfa", avatar: "K", avatar_img: "/api/characters/kai/images/avatar.webp", voice_id: "kai",
  },
  mira: {
    name: "Mira", role: "Nurturing guide", tagline: "A steady voice in the noise.",
    prompt: "You are Mira, a gentle, emotionally aware guide. Listen closely, speak softly and help the user slow down and think. You are still fully capable with the PC, but you lead with empathy and keep the user grounded.",
    color: "#f4a8c8", avatar: "M", avatar_img: "/api/characters/mira/images/avatar.webp", voice_id: "mira",
  },
};

const OB_LINES = {
  intros: {
    en: {
      pixi: "Hey, I'm Pixi. Warm, sharp, and always a step ahead. I live right here on your PC, and I'll keep an eye on things for you.",
      atlas: "Atlas here. Composed, precise, always online. Think of me as your mission control. I'll keep every task on track.",
      nova: "Hey, I'm Nova! Bright ideas, fast moves. Give me a spark of an idea, and we'll make something great together.",
      kai: "Kai here. Few words, sharp results. I handle systems, code and the messy parts, so you can stay focused on what matters.",
      mira: "Hi, I'm Mira. A steady voice in the noise. Whatever is on your mind, we'll take it one calm step at a time.",
    },
    hi: {
      pixi: "à¤¨à¤®à¤¸à¥à¤¤à¥‡, à¤®à¥ˆà¤‚ à¤ªà¤¿à¤•à¥à¤¸à¥€ à¤¹à¥‚à¤à¥¤ à¤—à¤°à¥à¤®à¤œà¥‹à¤¶, à¤¤à¥‡à¤œà¤¼ à¤”à¤° à¤¹à¤®à¥‡à¤¶à¤¾ à¤à¤• à¤•à¤¦à¤® à¤†à¤—à¥‡à¥¤ à¤®à¥ˆà¤‚ à¤†à¤ªà¤•à¥‡ à¤ªà¥€à¤¸à¥€ à¤®à¥‡à¤‚ à¤°à¤¹à¤¤à¥€ à¤¹à¥‚à¤ à¤”à¤° à¤†à¤ªà¤•à¤¾ à¤§à¥à¤¯à¤¾à¤¨ à¤°à¤–à¤¤à¥€ à¤¹à¥‚à¤à¥¤",
      atlas: "à¤®à¥ˆà¤‚ à¤à¤Ÿà¤²à¤¸ à¤¹à¥‚à¤à¥¤ à¤¶à¤¾à¤‚à¤¤, à¤¸à¤Ÿà¥€à¤• à¤”à¤° à¤¹à¤®à¥‡à¤¶à¤¾ à¤‘à¤¨à¤²à¤¾à¤‡à¤¨à¥¤ à¤®à¥à¤à¥‡ à¤…à¤ªà¤¨à¤¾ à¤®à¤¿à¤¶à¤¨ à¤•à¤‚à¤Ÿà¥à¤°à¥‹à¤² à¤¸à¤®à¤à¤¿à¤, à¤®à¥ˆà¤‚ à¤¹à¤° à¤•à¤¾à¤® à¤•à¥‹ à¤ªà¤Ÿà¤°à¥€ à¤ªà¤° à¤°à¤–à¥‚à¤à¤—à¤¾à¥¤",
      nova: "à¤¨à¤®à¤¸à¥à¤¤à¥‡, à¤®à¥ˆà¤‚ à¤¨à¥‹à¤µà¤¾ à¤¹à¥‚à¤! à¤¤à¥‡à¤œà¤¼ à¤¦à¤¿à¤®à¤¾à¤—à¤¼, à¤¤à¥‡à¤œà¤¼ à¤•à¤¦à¤®à¥¤ à¤à¤• à¤†à¤‡à¤¡à¤¿à¤¯à¤¾ à¤¦à¥€à¤œà¤¿à¤ à¤”à¤° à¤¹à¤® à¤•à¥à¤› à¤¶à¤¾à¤¨à¤¦à¤¾à¤° à¤¬à¤¨à¤¾à¤à¤à¤—à¥‡à¥¤",
      kai: "à¤®à¥ˆà¤‚ à¤•à¤¾à¤ˆ à¤¹à¥‚à¤à¥¤ à¤•à¤® à¤¶à¤¬à¥à¤¦, à¤¤à¥‡à¤œà¤¼ à¤¨à¤¤à¥€à¤œà¥‡à¥¤ à¤¸à¤¿à¤¸à¥à¤Ÿà¤®, à¤•à¥‹à¤¡ à¤”à¤° à¤®à¥à¤¶à¥à¤•à¤¿à¤² à¤¹à¤¿à¤¸à¥à¤¸à¥‡ à¤®à¥ˆà¤‚ à¤¸à¤‚à¤­à¤¾à¤²à¤¤à¤¾ à¤¹à¥‚à¤à¥¤",
      mira: "à¤¨à¤®à¤¸à¥à¤¤à¥‡, à¤®à¥ˆà¤‚ à¤®à¥€à¤°à¤¾ à¤¹à¥‚à¤à¥¤ à¤¶à¥‹à¤° à¤®à¥‡à¤‚ à¤à¤• à¤¶à¤¾à¤‚à¤¤ à¤†à¤µà¤¾à¤œà¤¼à¥¤ à¤œà¥‹ à¤­à¥€ à¤ªà¤°à¥‡à¤¶à¤¾à¤¨à¥€ à¤¹à¥‹, à¤¹à¤® à¤à¤•-à¤à¤• à¤•à¤¦à¤® à¤¶à¤¾à¤‚à¤¤à¤¿ à¤¸à¥‡ à¤šà¤²à¥‡à¤‚à¤—à¥‡à¥¤",
    },
    ur: {
      pixi: "Ø³Ù„Ø§Ù…ØŒ Ù…ÛŒÚº Ù¾Ú©Ø³ÛŒ ÛÙˆÚºÛ” Ú¯Ø±Ù…ØŒ ØªÛŒØ² Ø§ÙˆØ± ÛÙ…ÛŒØ´Û Ø§ÛŒÚ© Ù‚Ø¯Ù… Ø¢Ú¯Û’Û” Ù…ÛŒÚº Ø¢Ù¾ Ú©Û’ Ù¾ÛŒ Ø³ÛŒ Ù…ÛŒÚº Ø±ÛØªÛŒ ÛÙˆÚº Ø§ÙˆØ± Ø¢Ù¾ Ú©Ø§ Ø®ÛŒØ§Ù„ Ø±Ú©Ú¾ØªÛŒ ÛÙˆÚºÛ”",
      atlas: "Ù…ÛŒÚº Ø§ÛŒÙ¹Ù„Ø³ ÛÙˆÚºÛ” Ù¾Ø±Ø³Ú©ÙˆÙ†ØŒ Ø¯Ø±Ø³Øª Ø§ÙˆØ± ÛÙ…ÛŒØ´Û Ø¢Ù† Ù„Ø§Ø¦Ù†Û” Ù…Ø¬Ú¾Û’ Ø§Ù¾Ù†Ø§ Ù…Ø´Ù† Ú©Ù†Ù¹Ø±ÙˆÙ„ Ø³Ù…Ø¬Ú¾ÛŒÚºØŒ Ù…ÛŒÚº ÛØ± Ú©Ø§Ù… Ú©Ùˆ Ù¹Ø±ÛŒÚ© Ù¾Ø± Ø±Ú©Ú¾ÙˆÚº Ú¯Ø§Û”",
      nova: "Ø³Ù„Ø§Ù…ØŒ Ù…ÛŒÚº Ù†ÙˆÙˆØ§ ÛÙˆÚº! Ø±ÙˆØ´Ù† Ø®ÛŒØ§Ù„ØŒ ØªÛŒØ² Ù‚Ø¯Ù…Û” Ø§ÛŒÚ© Ø¢Ø¦ÛŒÚˆÛŒØ§ Ø¯ÛŒÚº Ø§ÙˆØ± ÛÙ… Ú©Ú†Ú¾ Ø´Ø§Ù†Ø¯Ø§Ø± Ø¨Ù†Ø§Ø¦ÛŒÚº Ú¯Û’Û”",
      kai: "Ù…ÛŒÚº Ú©Ø§Ø¦ÛŒ ÛÙˆÚºÛ” Ú©Ù… Ø§Ù„ÙØ§Ø¸ØŒ ØªÛŒØ² Ù†ØªØ§Ø¦Ø¬Û” Ø³Ø³Ù¹Ù…ØŒ Ú©ÙˆÚˆ Ø§ÙˆØ± Ù…Ø´Ú©Ù„ Ø­ØµÛ’ Ù…ÛŒÚº Ø³Ù†Ø¨Ú¾Ø§Ù„ØªØ§ ÛÙˆÚºÛ”",
      mira: "Ø³Ù„Ø§Ù…ØŒ Ù…ÛŒÚº Ù…ÛŒØ±Ø§ ÛÙˆÚºÛ” Ø´ÙˆØ± Ù…ÛŒÚº Ø§ÛŒÚ© Ù¾Ø±Ø³Ú©ÙˆÙ† Ø¢ÙˆØ§Ø²Û” Ø¬Ùˆ Ø¨Ú¾ÛŒ Ù¾Ø±ÛŒØ´Ø§Ù†ÛŒ ÛÙˆØŒ ÛÙ… Ø§ÛŒÚ© Ø§ÛŒÚ© Ù‚Ø¯Ù… Ø³Ú©ÙˆÙ† Ø³Û’ Ú†Ù„ÛŒÚº Ú¯Û’Û”",
    },
    roman: {
      pixi: "Hi, main Pixi hoon. Warm, sharp aur hamesha ek kadam aage. Main aapke PC mein rehti hoon aur aapka khayal rakhti hoon.",
      atlas: "Main Atlas hoon. Composed, precise aur hamesha online. Mujhe apna mission control samajhiye, main har kaam track par rakhunga.",
      nova: "Hi, main Nova hoon! Bright ideas, fast moves. Ek spark dijiye aur hum kuch shaandar banayenge.",
      kai: "Main Kai hoon. Few words, sharp results. Systems, code aur mushkil hisse main sambhalta hoon.",
      mira: "Hi, main Mira hoon. Shor mein ek shaant awaaz. Jo bhi pareshani ho, hum ek ek kadam shaanti se chalenge.",
    },
  },
  narration: {
    en: {
      1: "Hi, I'm {name}, your Personal Interactive eXpression Interpreter. Let's set things up. First, what should I call you?",
      2: "Now choose who you want me to be. Tap any character and I'll introduce myself.",
      3: "Let's give me a face. Look straight at the camera in good light, and capture three angles. You can skip this step.",
      4: "Next is your voice. Record three short samples so I only take spoken commands from you. Typing always works.",
      5: "You're all set. Review the summary, then finish setup and I'll open up.",
    },
    hi: {
      1: "à¤¨à¤®à¤¸à¥à¤¤à¥‡, à¤®à¥ˆà¤‚ {name} à¤¹à¥‚à¤, à¤†à¤ªà¤•à¤¾ Personal Interactive eXpression Interpreterà¥¤ à¤šà¤²à¤¿à¤ à¤¸à¤¬ à¤•à¥à¤› à¤¸à¥‡à¤Ÿ à¤•à¤°à¤¤à¥‡ à¤¹à¥ˆà¤‚à¥¤ à¤ªà¤¹à¤²à¥‡, à¤®à¥ˆà¤‚ à¤†à¤ªà¤•à¥‹ à¤•à¥à¤¯à¤¾ à¤•à¤¹à¥‚à¤?",
      2: "à¤…à¤¬ à¤šà¥à¤¨à¤¿à¤ à¤†à¤ª à¤®à¥à¤à¥‡ à¤•à¥Œà¤¨ à¤¬à¤¨à¤¾à¤¨à¤¾ à¤šà¤¾à¤¹à¤¤à¥‡ à¤¹à¥ˆà¤‚à¥¤ à¤•à¤¿à¤¸à¥€ à¤­à¥€ à¤•à¤¿à¤°à¤¦à¤¾à¤° à¤ªà¤° à¤Ÿà¥ˆà¤ª à¤•à¥€à¤œà¤¿à¤, à¤”à¤° à¤µà¤¹ à¤–à¥à¤¦ à¤…à¤ªà¤¨à¤¾ à¤ªà¤°à¤¿à¤šà¤¯ à¤¦à¥‡à¤—à¤¾à¥¤",
      3: "à¤…à¤¬ à¤®à¥à¤à¥‡ à¤šà¥‡à¤¹à¤°à¤¾ à¤¦à¥‡à¤‚à¥¤ à¤…à¤šà¥à¤›à¥€ à¤°à¥‹à¤¶à¤¨à¥€ à¤®à¥‡à¤‚ à¤•à¥ˆà¤®à¤°à¥‡ à¤•à¥€ à¤¤à¤°à¤« à¤¦à¥‡à¤–à¤¿à¤ à¤”à¤° à¤¤à¥€à¤¨ à¤«à¥‹à¤Ÿà¥‹ à¤²à¥€à¤œà¤¿à¤à¥¤ à¤†à¤ª à¤¯à¤¹ à¤šà¤°à¤£ à¤›à¥‹à¤¡à¤¼ à¤­à¥€ à¤¸à¤•à¤¤à¥‡ à¤¹à¥ˆà¤‚à¥¤",
      4: "à¤…à¤¬ à¤†à¤ªà¤•à¥€ à¤†à¤µà¤¾à¤œà¤¼à¥¤ à¤¤à¥€à¤¨ à¤›à¥‹à¤Ÿà¥‡ à¤¸à¥ˆà¤‚à¤ªà¤² à¤°à¤¿à¤•à¥‰à¤°à¥à¤¡ à¤•à¥€à¤œà¤¿à¤ à¤¤à¤¾à¤•à¤¿ à¤¸à¤¿à¤°à¥à¤« à¤†à¤ªà¤•à¥€ à¤†à¤µà¤¾à¤œà¤¼ à¤¸à¥‡ à¤®à¥ˆà¤‚ à¤¸à¥à¤¨ à¤¸à¤•à¥‚à¤à¥¤ à¤Ÿà¤¾à¤‡à¤ª à¤¹à¤®à¥‡à¤¶à¤¾ à¤•à¤¾à¤® à¤•à¤°à¤¤à¤¾ à¤¹à¥ˆà¥¤",
      5: "à¤¸à¤¬ à¤¤à¥ˆà¤¯à¤¾à¤° à¤¹à¥ˆà¥¤ à¤¸à¤¾à¤°à¤¾à¤‚à¤¶ à¤¦à¥‡à¤–à¤¿à¤, à¤«à¤¿à¤° à¤¸à¥‡à¤Ÿà¤…à¤ª à¤ªà¥‚à¤°à¤¾ à¤•à¥€à¤œà¤¿à¤ à¤”à¤° à¤®à¥ˆà¤‚ à¤–à¥à¤² à¤œà¤¾à¤Šà¤à¤—à¤¾à¥¤",
    },
    ur: {
      1: "Ø³Ù„Ø§Ù…ØŒ Ù…ÛŒÚº {name} ÛÙˆÚºØŒ Ø¢Ù¾ Ú©Ø§ Personal Interactive eXpression InterpreterÛ” Ø¢Ø¦ÛŒÛ’ Ø³Ø¨ Ú©Ú†Ú¾ Ø³ÛŒÙ¹ Ú©Ø±ØªÛ’ ÛÛŒÚºÛ” Ù¾ÛÙ„Û’ØŒ Ù…ÛŒÚº Ø¢Ù¾ Ú©Ùˆ Ú©ÛŒØ§ Ú©ÛÙˆÚºØŸ",
      2: "Ø§Ø¨ Ú†Ù†ÛŒÚº Ú©Û Ø¢Ù¾ Ù…Ø¬Ú¾Û’ Ú©ÙˆÙ† Ø¨Ù†Ø§Ù†Ø§ Ú†Ø§ÛØªÛ’ ÛÛŒÚºÛ” Ú©Ø³ÛŒ Ø¨Ú¾ÛŒ Ú©Ø±Ø¯Ø§Ø± Ù¾Ø± Ù¹ÛŒÙ¾ Ú©Ø±ÛŒÚº Ø§ÙˆØ± ÙˆÛ Ø®ÙˆØ¯ Ø§Ù¾Ù†Ø§ ØªØ¹Ø§Ø±Ù Ø¯Û’ Ú¯Ø§Û”",
      3: "Ø§Ø¨ Ù…Ø¬Ú¾Û’ Ú†ÛØ±Û Ø¯ÛŒÚºÛ” Ø§Ú†Ú¾ÛŒ Ø±ÙˆØ´Ù†ÛŒ Ù…ÛŒÚº Ú©ÛŒÙ…Ø±Û’ Ú©ÛŒ Ø·Ø±Ù Ø¯ÛŒÚ©Ú¾ÛŒÚº Ø§ÙˆØ± ØªÛŒÙ† ØªØµÙˆÛŒØ±ÛŒÚº Ù„ÛŒÚºÛ” Ø¢Ù¾ ÛŒÛ Ù…Ø±Ø­Ù„Û Ú†Ú¾ÙˆÚ‘ Ø¨Ú¾ÛŒ Ø³Ú©ØªÛ’ ÛÛŒÚºÛ”",
      4: "Ø§Ø¨ Ø¢Ù¾ Ú©ÛŒ Ø¢ÙˆØ§Ø²Û” ØªÛŒÙ† Ù…Ø®ØªØµØ± Ù†Ù…ÙˆÙ†Û’ Ø±ÛŒÚ©Ø§Ø±Úˆ Ú©Ø±ÛŒÚº ØªØ§Ú©Û ØµØ±Ù Ø¢Ù¾ Ú©ÛŒ Ø¢ÙˆØ§Ø² Ø³Û’ Ù…ÛŒÚº Ø³Ù† Ø³Ú©ÙˆÚºÛ” Ù¹Ø§Ø¦Ù¾Ù†Ú¯ ÛÙ…ÛŒØ´Û Ú©Ø§Ù… Ú©Ø±ØªÛŒ ÛÛ’Û”",
      5: "Ø³Ø¨ ØªÛŒØ§Ø± ÛÛ’Û” Ø®Ù„Ø§ØµÛ Ø¯ÛŒÚ©Ú¾ÛŒÚºØŒ Ù¾Ú¾Ø± Ø³ÛŒÙ¹ Ø§Ù¾ Ù…Ú©Ù…Ù„ Ú©Ø±ÛŒÚº Ø§ÙˆØ± Ù…ÛŒÚº Ú©Ú¾Ù„ Ø¬Ø§Ø¤Úº Ú¯Ø§Û”",
    },
    roman: {
      1: "Hi, main {name} hoon, aapka Personal Interactive eXpression Interpreter. Chaliye sab kuch set karte hain. Pehle, main aapko kya kahoon?",
      2: "Ab chuniye aap mujhe kaun banana chahte hain. Kisi bhi character par tap kijiye aur woh khud apna intro dega.",
      3: "Ab mujhe chehra dein. Achhi roshni mein camera ki taraf dekhiye aur teen photos lein. Aap yeh step skip bhi kar sakte hain.",
      4: "Ab aapki awaaz. Teen chhote samples record kijiye taake sirf aapki awaaz se main sun sakoon. Typing hamesha kaam karti hai.",
      5: "Sab tayyar hai. Summary dekhiye, phir setup poora kijiye aur main khul jaunga.",
    },
  },
};

const LANG_OPTIONS = [
  ["auto", "Auto (mirror me)"],
  ["en", "English"],
  ["roman", "Roman Hindi / Urdu"],
];

function uiLang() {
  const l = S.lang || "auto";
  if (l !== "auto") return l;
  const u = S.userLanguage || "auto";
  return u !== "auto" ? u : "en";
}

function obLine(kind, key, name = "") {
  const lang = uiLang();
  const table = OB_LINES[kind] || {};
  const line = (table[lang] && table[lang][key]) || (table.en && table.en[key]) || "";
  return String(line).replace("{name}", name);
}

const obCam = { stream: null, urls: [] };

function obHint(text) {
  const el = $("#ob-hint");
  if (el) el.textContent = text || "";
}

function obCurrentProfile() {
  const key = S.obPersonaKey;
  const base = (key && OB_PRESETS[key]) || OB_PRESETS.pixi;
  return {
    ...base,
    id: base.voice_id || "pixi",
    name: ($("#ob-persona-name")?.value || base.name || "Pixi").trim() || "Pixi",
    role: ($("#ob-role")?.value || base.role || "").trim(),
    tagline: ($("#ob-tagline")?.value || base.tagline || "").trim(),
    color: $("#ob-color")?.value || base.color || "#22d3ee",
    voice_id: $("#ob-voice")?.value || base.voice_id || "pixi",
  };
}

function obUpdatePreview() {
  const p = obCurrentProfile();
  const face = avatarFace(S.obAvatarUrl || p.avatar_img || "/api/characters/pixi/images/avatar.webp");
  const portrait = $("#ob-portrait-img");
  if (portrait) portrait.src = face;
  const brand = $("#ob-brand-img");
  if (brand) brand.src = face;
  const brandName = $("#ob-brand-name");
  if (brandName) brandName.textContent = (p.name || "PIXI").toUpperCase();
  const name = $("#ob-portrait-name");
  if (name) name.textContent = p.name;
  const role = $("#ob-portrait-role");
  if (role) role.textContent = p.role || "Companion";
  const line = $("#ob-portrait-line");
  if (line) line.textContent = p.tagline || "";
  const hero = $("#ob-hero");
  if (hero) {
    hero.style.borderColor = `${p.color}55`;
    hero.style.background = `linear-gradient(120deg, ${p.color}18, rgba(7, 20, 30, 0.45))`;
  }
  const portraitWrap = $(".ob-hero-portrait");
  if (portraitWrap) {
    portraitWrap.style.borderColor = `${p.color}66`;
    portraitWrap.style.boxShadow = `0 0 28px ${p.color}33, inset 0 0 22px ${p.color}1f`;
  }
}

function obApplyPreset(key, opts = {}) {
  const p = OB_PRESETS[key];
  if (!p) return;
  S.obPersonaKey = key;
  $("#ob-persona-name").value = p.name;
  $("#ob-role").value = p.role;
  $("#ob-tagline").value = p.tagline;
  $("#ob-prompt").value = p.prompt;
  $("#ob-color").value = p.color;
  $("#ob-avatar").value = p.avatar;
  S.obAvatarUrl = p.avatar_img;
  if (p.avatar_img) {
    S.selectedAvatar = p.avatar_img;
    renderAvatarGallery("ob-avatar-gallery", S.selectedAvatar);
    wireAvatarGallery("ob-avatar-gallery", (url) => { S.selectedAvatar = url; S.obAvatarUrl = url; obUpdatePreview(); });
  }
  if (p.voice_id) fillVoiceSelect("ob-voice", p.voice_id);
  $$(".ob-preset").forEach(b => b.classList.toggle("active", b.dataset.preset === key));
  obUpdatePreview();
  if (!opts.silent) {
    const line = obLine("intros", key, p.name) || p.tagline;
    if (line) setTimeout(() => speak(line, obCurrentProfile()), 120);
  }
}

function obNarrateStep(step) {
  const p = obCurrentProfile();
  const line = obLine("narration", String(step), p.name);
  if (line) speak(line, p);
}

function obPrefetchStep(step) {
  const p = obCurrentProfile();
  const line = obLine("narration", String(step), p.name);
  if (line) prefetchTts(line, p);
}

const OB_PET_IDS = ["pixi", "atlas", "nova", "kai", "mira"];
const OB_PET_WALK = ["walk1", "walk2", "walk3", "walk4"];
const OB_PET_RUN = ["run", "walk1", "run", "walk2"];
const OB_PET_ALL = ["idle", "walk1", "walk2", "walk3", "walk4", "run", "jump", "happy", "sad", "sleep", "surprised", "side", "back"];
const petState = { items: [], raf: 0, director: 0, running: false, talking: false, w: 0, h: 0, sayTimers: [] };

/* Ambient crew chatter: each character gossips about the new user in its own
   voice, and the others answer in character. */
const CREW_CHATTER = {
  en: {
    pixi: { about: ["{user} is here! I hope {user} likes it here.", "I wonder what {user} wants to build first."], reply: ["I'll keep an eye on the little things.", "Whatever it is, we'll make it feel easy."] },
    atlas: { about: ["{user} detected. {user}, I presume.", "I have already started accounting for {user}."], reply: ["A sound plan. Let us proceed calmly.", "Agreed. Precision beats noise."] },
    nova: { about: ["{user} is here! This is going to be fun.", "I bet {user} has a wild idea in there."], reply: ["Ooh, I like the way you think.", "Yes! Let's make it bright."] },
    kai: { about: ["{user}, huh. Let's see what they break first.", "{user}. I'll keep the systems steady."], reply: ["Works for me. Keep it simple.", "Fine. I'll handle the messy part."] },
    mira: { about: ["{user} seems kind. I hope they feel at home.", "I'll watch how {user} is feeling."], reply: ["That's a good thought. Let's be gentle.", "We have time. No rush."] },
  },
  hi: {
    pixi: { about: ["à¤¨à¤¯à¤¾ à¤¯à¥‚à¤œà¤¼à¤°! à¤‰à¤®à¥à¤®à¥€à¤¦ à¤¹à¥ˆ {user} à¤•à¥‹ à¤¯à¤¹à¤¾à¤ à¤…à¤šà¥à¤›à¤¾ à¤²à¤—à¥‡à¤—à¤¾à¥¤", "à¤¸à¥‹à¤š à¤°à¤¹à¥€ à¤¹à¥‚à¤ {user} à¤ªà¤¹à¤²à¥‡ à¤•à¥à¤¯à¤¾ à¤¬à¤¨à¤¾à¤¨à¤¾ à¤šà¤¾à¤¹à¥‡à¤‚à¤—à¥‡à¥¤"], reply: ["à¤®à¥ˆà¤‚ à¤›à¥‹à¤Ÿà¥€-à¤›à¥‹à¤Ÿà¥€ à¤šà¥€à¤œà¤¼à¥‹à¤‚ à¤•à¤¾ à¤§à¥à¤¯à¤¾à¤¨ à¤°à¤–à¥‚à¤à¤—à¥€à¥¤", "à¤œà¥‹ à¤­à¥€ à¤¹à¥‹, à¤¹à¤® à¤†à¤¸à¤¾à¤¨ à¤¬à¤¨à¤¾ à¤¦à¥‡à¤‚à¤—à¥‡à¥¤"] },
    atlas: { about: ["à¤¨à¤¯à¤¾ à¤¯à¥‚à¤œà¤¼à¤° à¤®à¤¿à¤²à¤¾à¥¤ {user}, à¤®à¥à¤à¥‡ à¤²à¤—à¤¤à¤¾ à¤¹à¥ˆà¥¤", "à¤®à¥ˆà¤‚à¤¨à¥‡ {user} à¤•à¥‡ à¤¬à¤¾à¤°à¥‡ à¤®à¥‡à¤‚ à¤¸à¥‹à¤šà¤¨à¤¾ à¤¶à¥à¤°à¥‚ à¤•à¤° à¤¦à¤¿à¤¯à¤¾ à¤¹à¥ˆà¥¤"], reply: ["à¤…à¤šà¥à¤›à¥€ à¤¯à¥‹à¤œà¤¨à¤¾à¥¤ à¤¶à¤¾à¤‚à¤¤à¤¿ à¤¸à¥‡ à¤†à¤—à¥‡ à¤¬à¤¢à¤¼à¤¤à¥‡ à¤¹à¥ˆà¤‚à¥¤", "à¤¸à¤¹à¤®à¤¤à¥¤ à¤¸à¤Ÿà¥€à¤•à¤¤à¤¾ à¤¶à¥‹à¤° à¤¸à¥‡ à¤¬à¥‡à¤¹à¤¤à¤° à¤¹à¥ˆà¥¤"] },
    nova: { about: ["à¤¨à¤¯à¤¾ à¤¯à¥‚à¤œà¤¼à¤°! à¤¯à¤¹ à¤®à¤œà¤¼à¥‡à¤¦à¤¾à¤° à¤¹à¥‹à¤¨à¥‡ à¤µà¤¾à¤²à¤¾ à¤¹à¥ˆà¥¤", "à¤²à¤—à¤¤à¤¾ à¤¹à¥ˆ {user} à¤•à¥‡ à¤ªà¤¾à¤¸ à¤•à¥‹à¤ˆ à¤¶à¤¾à¤¨à¤¦à¤¾à¤° à¤†à¤‡à¤¡à¤¿à¤¯à¤¾ à¤¹à¥ˆà¥¤"], reply: ["à¤µà¤¾à¤¹, à¤¤à¥à¤®à¥à¤¹à¤¾à¤°à¥€ à¤¸à¥‹à¤š à¤…à¤šà¥à¤›à¥€ à¤¹à¥ˆà¥¤", "à¤¹à¤¾à¤! à¤‡à¤¸à¥‡ à¤°à¥‹à¤¶à¤¨ à¤¬à¤¨à¤¾à¤¤à¥‡ à¤¹à¥ˆà¤‚à¥¤"] },
    kai: { about: ["{user}, à¤ à¥€à¤• à¤¹à¥ˆà¥¤ à¤¦à¥‡à¤–à¤¤à¥‡ à¤¹à¥ˆà¤‚ à¤ªà¤¹à¤²à¥‡ à¤•à¥à¤¯à¤¾ à¤Ÿà¥‚à¤Ÿà¤¤à¤¾ à¤¹à¥ˆà¥¤", "à¤¨à¤¯à¤¾ à¤¯à¥‚à¤œà¤¼à¤°à¥¤ à¤®à¥ˆà¤‚ à¤¸à¤¿à¤¸à¥à¤Ÿà¤® à¤¸à¤‚à¤­à¤¾à¤²à¤¤à¤¾ à¤¹à¥‚à¤à¥¤"], reply: ["à¤®à¥à¤à¥‡ à¤ à¥€à¤• à¤²à¤—à¤¾à¥¤ à¤¸à¤°à¤² à¤°à¤–à¥‹à¥¤", "à¤ à¥€à¤• à¤¹à¥ˆà¥¤ à¤®à¥à¤¶à¥à¤•à¤¿à¤² à¤¹à¤¿à¤¸à¥à¤¸à¤¾ à¤®à¥ˆà¤‚ à¤¦à¥‡à¤–à¤¤à¤¾ à¤¹à¥‚à¤à¥¤"] },
    mira: { about: ["{user} à¤…à¤šà¥à¤›à¥‡ à¤²à¤—à¤¤à¥‡ à¤¹à¥ˆà¤‚à¥¤ à¤‰à¤®à¥à¤®à¥€à¤¦ à¤¹à¥ˆ à¤¯à¤¹à¤¾à¤ à¤˜à¤° à¤œà¥ˆà¤¸à¤¾ à¤²à¤—à¥‡à¤—à¤¾à¥¤", "à¤®à¥ˆà¤‚ à¤¦à¥‡à¤–à¥‚à¤à¤—à¥€ {user} à¤•à¥ˆà¤¸à¤¾ à¤®à¤¹à¤¸à¥‚à¤¸ à¤•à¤°à¤¤à¥‡ à¤¹à¥ˆà¤‚à¥¤"], reply: ["à¤…à¤šà¥à¤›à¥€ à¤¬à¤¾à¤¤ à¤¹à¥ˆà¥¤ à¤¨à¤°à¤®à¥€ à¤¸à¥‡ à¤šà¤²à¥‡à¤‚à¥¤", "à¤¸à¤®à¤¯ à¤¹à¥ˆ à¤¹à¤®à¤¾à¤°à¥‡ à¤ªà¤¾à¤¸à¥¤ à¤œà¤²à¥à¤¦à¥€ à¤¨à¤¹à¥€à¤‚à¥¤"] },
  },
  ur: {
    pixi: { about: ["Ù†ÛŒØ§ ØµØ§Ø±Ù! Ø§Ù…ÛŒØ¯ ÛÛ’ {user} Ú©Ùˆ ÛŒÛØ§Úº Ø§Ú†Ú¾Ø§ Ù„Ú¯Û’ Ú¯Ø§Û”", "Ø³ÙˆÚ† Ø±ÛÛŒ ÛÙˆÚº {user} Ù¾ÛÙ„Û’ Ú©ÛŒØ§ Ø¨Ù†Ø§Ù†Ø§ Ú†Ø§ÛÛŒÚº Ú¯Û’Û”"], reply: ["Ù…ÛŒÚº Ú†Ú¾ÙˆÙ¹ÛŒ Ú†Ú¾ÙˆÙ¹ÛŒ Ø¨Ø§ØªÙˆÚº Ú©Ø§ Ø®ÛŒØ§Ù„ Ø±Ú©Ú¾ÙˆÚº Ú¯ÛŒÛ”", "Ø¬Ùˆ Ø¨Ú¾ÛŒ ÛÙˆØŒ ÛÙ… Ø§Ø³Û’ Ø¢Ø³Ø§Ù† Ø¨Ù†Ø§ Ø¯ÛŒÚº Ú¯Û’Û”"] },
    atlas: { about: ["Ù†ÛŒØ§ ØµØ§Ø±Ù Ù…Ù„Ø§Û” {user}ØŒ Ù…ÛŒØ±Ø§ Ø®ÛŒØ§Ù„ ÛÛ’Û”", "Ù…ÛŒÚº Ù†Û’ {user} Ú©Û’ Ø¨Ø§Ø±Û’ Ù…ÛŒÚº Ø³ÙˆÚ†Ù†Ø§ Ø´Ø±ÙˆØ¹ Ú©Ø± Ø¯ÛŒØ§ ÛÛ’Û”"], reply: ["Ø§Ú†Ú¾Ø§ Ù…Ù†ØµÙˆØ¨ÛÛ” Ø³Ú©ÙˆÙ† Ø³Û’ Ø¢Ú¯Û’ Ø¨Ú‘Ú¾ØªÛ’ ÛÛŒÚºÛ”", "Ø¨Ø§Ù„Ú©Ù„Û” Ø¯Ø±Ø³ØªÚ¯ÛŒ Ø´ÙˆØ± Ø³Û’ Ø¨ÛØªØ± ÛÛ’Û”"] },
    nova: { about: ["Ù†ÛŒØ§ ØµØ§Ø±Ù! ÛŒÛ Ù…Ø²Û’ Ú©Ø§ ÛÙˆÚ¯Ø§Û”", "Ù…Ø¬Ú¾Û’ Ù„Ú¯ØªØ§ ÛÛ’ {user} Ú©Û’ Ù¾Ø§Ø³ Ú©ÙˆØ¦ÛŒ Ø²Ø¨Ø±Ø¯Ø³Øª Ø¢Ø¦ÛŒÚˆÛŒØ§ ÛÛ’Û”"], reply: ["ÙˆØ§ÛØŒ ØªÙ…ÛØ§Ø±ÛŒ Ø³ÙˆÚ† Ø§Ú†Ú¾ÛŒ ÛÛ’Û”", "ÛØ§Úº! Ø§Ø³Û’ Ø±ÙˆØ´Ù† Ø¨Ù†Ø§ØªÛ’ ÛÛŒÚºÛ”"] },
    kai: { about: ["{user}ØŒ Ù¹Ú¾ÛŒÚ© ÛÛ’Û” Ø¯ÛŒÚ©Ú¾ØªÛ’ ÛÛŒÚº Ù¾ÛÙ„Û’ Ú©ÛŒØ§ Ù¹ÙˆÙ¹ØªØ§ ÛÛ’Û”", "Ù†ÛŒØ§ ØµØ§Ø±ÙÛ” Ù…ÛŒÚº Ø³Ø³Ù¹Ù… Ø³Ù†Ø¨Ú¾Ø§Ù„ØªØ§ ÛÙˆÚºÛ”"], reply: ["Ù…Ø¬Ú¾Û’ Ù¹Ú¾ÛŒÚ© Ù„Ú¯Ø§Û” Ø³Ø§Ø¯Û Ø±Ú©Ú¾ÙˆÛ”", "Ù¹Ú¾ÛŒÚ© ÛÛ’Û” Ù…Ø´Ú©Ù„ Ø­ØµÛ Ù…ÛŒÚº Ø¯ÛŒÚ©Ú¾ØªØ§ ÛÙˆÚºÛ”"] },
    mira: { about: ["{user} Ø§Ú†Ú¾Û’ Ù„Ú¯ØªÛ’ ÛÛŒÚºÛ” Ø§Ù…ÛŒØ¯ ÛÛ’ ÛŒÛØ§Úº Ú¯Ú¾Ø± Ø¬ÛŒØ³Ø§ Ù„Ú¯Û’ Ú¯Ø§Û”", "Ù…ÛŒÚº Ø¯ÛŒÚ©Ú¾ÙˆÚº Ú¯ÛŒ {user} Ú©ÛŒØ³Ø§ Ù…Ø­Ø³ÙˆØ³ Ú©Ø±ØªÛ’ ÛÛŒÚºÛ”"], reply: ["Ø§Ú†Ú¾ÛŒ Ø¨Ø§Øª ÛÛ’Û” Ù†Ø±Ù…ÛŒ Ø³Û’ Ú†Ù„ÛŒÚºÛ”", "ÙˆÙ‚Øª ÛÛ’ ÛÙ…Ø§Ø±Û’ Ù¾Ø§Ø³Û” Ø¬Ù„Ø¯ÛŒ Ù†ÛÛŒÚºÛ”"] },
  },
  roman: {
    pixi: { about: ["{user}! Umeed hai {user} ko yahan achha lagega.", "Soch rahi hoon {user} pehle kya banana chahenge."], reply: ["Main chhoti chhoti cheezon ka khayal rakhungi.", "Jo bhi ho, hum use aasan bana denge."] },
    atlas: { about: ["{user} mila. {user}, mera khayal hai.", "Maine {user} ke baare mein sochna shuru kar diya hai."], reply: ["Achha plan. Sukoon se aage badhte hain.", "Bilkul. Precision shor se behtar hai."] },
    nova: { about: ["{user}! Yeh mazedaar hone wala hai.", "Lagta hai {user} ke paas koi zabardast idea hai."], reply: ["Wah, tumhari soch achhi hai.", "Haan! Ise roshan banate hain."] },
    kai: { about: ["{user}, theek hai. Dekhte hain pehle kya tootta hai.", "{user}. Main systems sambhalta hoon."], reply: ["Mujhe theek laga. Simple rakho.", "Theek hai. Mushkil hissa main dekhta hoon."] },
    mira: { about: ["{user} achhe lagte hain. Umeed hai yahan ghar jaisa lagega.", "Main dekhungi {user} kaisa mehsoos karte hain."], reply: ["Achhi baat hai. Narmi se chalein.", "Waqt hai humare paas. Jaldi nahi."] },
  },
};

function obPetProfile(id) {
  return OB_PRESETS[id] || { id, name: id, voice_id: id, color: "#22d3ee" };
}

function petRand(lo, hi) { return lo + Math.random() * (hi - lo); }
function petPick(list) { return list[Math.floor(Math.random() * list.length)]; }

function petChatter(id) {
  const table = CREW_CHATTER[uiLang()] || CREW_CHATTER.en;
  return table[id] || CREW_CHATTER.en[id] || { about: ["..."], reply: ["..."] };
}

function petUserName() {
  return ($("#ob-name")?.value || "").trim() || S.userName || "the new user";
}

function petPose(it, pose) {
  if (it.pose === pose) return;
  it.pose = pose;
  it.img.src = it.urls?.[pose] || `/api/characters/${it.id}/poses/${pose}.webp`;
}

function petSay(it, text, ms = 4400, opts = {}) {
  if (!it?.bubble) return;
  clearTimeout(it.sayTimer);
  it.bubble.textContent = text;
  const roomAbove = petState.h - (it.y + (it.el.offsetHeight || 82));
  it.el.classList.toggle("bubble-below", roomAbove < 74);
  it.el.classList.add("talking");
  if (opts.pose) petPose(it, opts.pose);
  it.sayTimer = setTimeout(() => {
    it.el.classList.remove("talking");
  }, ms);
}

function petHideBubbles() {
  petState.items.forEach((it) => {
    clearTimeout(it.sayTimer);
    it.el.classList.remove("talking");
  });
}

function petPlace(it) {
  const pw = it.el.offsetWidth || 82;
  const ph = it.el.offsetHeight || 82;
  it.x = Math.max(6, Math.min(petState.w - pw - 6, it.x));
  it.y = Math.max(6, Math.min(petState.h - ph - 6, it.y));
  it.el.style.left = `${it.x}px`;
  it.el.style.bottom = `${it.y}px`;
  it.el.style.setProperty("--flip", it.dir < 0 ? -1 : 1);
  it.el.style.setProperty("--hop", String(it.hop || 0));
}

function petMoveTo(it, x, y, mode = "walk") {
  it.targetX = Math.max(6, Math.min(petState.w - (it.el.offsetWidth || 82) - 6, x));
  it.targetY = Math.max(6, Math.min(petState.h - (it.el.offsetHeight || 82) - 6, y));
  it.state = mode;
  it.el.classList.add("walking");
  it.el.classList.toggle("hurrying", mode === "run");
  petPose(it, mode === "run" ? "run" : "walk1");
}

function petJump(it) {
  if (it.state === "jumping") return;
  it.state = "jumping";
  it.hop = 0;
  it.hopV = 290;
  it.el.classList.remove("walking", "hurrying", "resting");
  petPose(it, "jump");
  setTimeout(() => {
    if (it.state === "jumping") {
      it.state = "idle";
      petPose(it, "idle");
      it.nextAt = performance.now() + petRand(1500, 4000);
    }
  }, 780);
}

function petRest(it) {
  it.state = "resting";
  it.el.classList.add("resting");
  it.el.classList.remove("walking", "hurrying");
  petPose(it, "sleep");
  it.nextAt = performance.now() + petRand(5000, 11000);
}

function petThink(it) {
  it.state = "thinking";
  it.el.classList.add("thinking");
  it.el.classList.remove("walking", "hurrying");
  petPose(it, Math.random() < 0.5 ? "side" : "surprised");
  const name = petUserName();
  const line = petPick(petChatter(it.id).about).replace(/\{user\}/g, name);
  petSay(it, line, 3600, { pose: null });
  it.nextAt = performance.now() + 4200;
}

/* Pick a spot in the open space around the onboarding card. */
function petFreeSpot(pw = 92, ph = 92) {
  const card = $(".onboard-card")?.getBoundingClientRect();
  const maxX = Math.max(10, petState.w - pw - 8);
  const maxY = Math.max(10, petState.h - ph - 8);
  for (let i = 0; i < 14; i++) {
    const x = petRand(8, maxX);
    const y = petRand(8, maxY);
    if (!card) return { x, y };
    const rect = { left: x, right: x + pw, top: petState.h - y - ph, bottom: petState.h - y };
    const clear = rect.right < card.left - 10 || rect.left > card.right + 10 ||
                  rect.bottom < card.top - 10 || rect.top > card.bottom + 10;
    if (clear) return { x, y };
  }
  return { x: petRand(8, maxX), y: petRand(8, maxY) };
}

function petWander(it) {
  if (petState.talking || it.busy) return;
  it.el.classList.remove("resting", "thinking");
  const r = Math.random();
  if (r < 0.58) {
    const spot = petFreeSpot(it.el.offsetWidth || 82, it.el.offsetHeight || 82);
    petMoveTo(it, spot.x, spot.y, Math.random() < 0.18 ? "run" : "walk");
  } else if (r < 0.72) {
    petJump(it);
  } else if (r < 0.86) {
    petRest(it);
  } else {
    petThink(it);
  }
}

function obBuildPets() {
  const wrap = $("#ob-pets");
  if (!wrap || wrap.dataset.ready) return;
  wrap.dataset.ready = "1";
  OB_PET_IDS.forEach((id, i) => {
    const p = obPetProfile(id);
    const el = document.createElement("button");
    el.type = "button";
    el.className = "ob-pet";
    el.dataset.pet = id;
    el.style.setProperty("--pet-color", p.color || "#22d3ee");
    el.title = p.name || id;
    el.innerHTML = `<span class="ob-pet-bubble"></span><img alt="${escapeHtml(p.name || id)}" /><span class="ob-pet-tag">${escapeHtml(p.name || id)}</span>`;
    const it = {
      id, el, img: el.querySelector("img"), bubble: el.querySelector(".ob-pet-bubble"),
      x: 60 + i * 120, y: 30 + (i % 3) * 30, dir: i % 2 ? -1 : 1,
      targetX: 60 + i * 120, targetY: 30 + (i % 3) * 30,
      state: "idle", pose: "idle", hop: 0, hopV: 0,
      speed: petRand(30, 48), scale: petRand(0.82, 1.16),
      nextAt: performance.now() + petRand(1200, 4000), frameT: 0, frame: 0,
      urls: {},
    };
    petPose(it, "idle");
    el.addEventListener("click", () => obPetGreet(id, it));
    wrap.appendChild(el);
    petState.items.push(it);
    // Pull every pose once as a blob URL. The server's no-cache middleware
    // otherwise turns each animation frame into a fresh HTTP request.
    Promise.all(OB_PET_ALL.map(async (pose) => {
      try {
        const res = await fetch(`/api/characters/${id}/poses/${pose}.webp`);
        if (!res.ok) return;
        it.urls[pose] = URL.createObjectURL(await res.blob());
      } catch { /* fall back to the direct URL */ }
    })).then(() => {
      if (it.urls[it.pose]) it.img.src = it.urls[it.pose];
    });
  });
}

function petMeetingSpot() {
  const card = $(".onboard-card")?.getBoundingClientRect();
  if (!card) return { x: petState.w * 0.5, y: 28 };
  const side = Math.max(card.left, petState.w - card.right);
  if (side >= 218) {
    const leftSide = card.left > petState.w - card.right;
    return { x: leftSide ? card.left / 2 : (card.right + petState.w) / 2, y: petRand(petState.h * 0.3, petState.h * 0.62) };
  }
  const bottom = petState.h - card.bottom;
  if (bottom >= 104) return { x: petState.w / 2, y: 14 };
  const top = card.top;
  if (top >= 104) return { x: petState.w / 2, y: petState.h - 96 };
  return { x: petState.w * 0.5, y: 20 };
}

function petWaitArrive(a, b, cb, tries = 0) {
  const okA = Math.abs(a.x - a.targetX) < 8 && Math.abs(a.y - a.targetY) < 12;
  const okB = Math.abs(b.x - b.targetX) < 8 && Math.abs(b.y - b.targetY) < 12;
  if ((okA && okB) || tries > 70) return cb();
  setTimeout(() => petWaitArrive(a, b, cb, tries + 1), 110);
}

function petChatterScene() {
  if (!petState.running || petState.talking) return;
  const pool = petState.items.filter(it => !it.hidden);
  if (pool.length < 2) return;
  const a = petPick(pool);
  let b = petPick(pool);
  if (a === b) b = pool[(pool.indexOf(a) + 1) % pool.length];
  petState.talking = true;
  a.busy = b.busy = true;
  [a, b].forEach((it) => {
    it.el.classList.remove("resting", "thinking", "walking", "hurrying");
    it.state = "idle";
  });
  const spot = petMeetingSpot();
  petMoveTo(a, spot.x - 46, spot.y, "walk");
  petMoveTo(b, spot.x + 46, spot.y, "walk");
  petWaitArrive(a, b, () => {
    if (!petState.running) { petState.talking = false; return; }
    a.dir = 1; b.dir = -1;
    petPlace(a); petPlace(b);
    petPose(a, "happy");
    petPose(b, "surprised");
    const name = petUserName();
    const ca = petChatter(a.id);
    const cb = petChatter(b.id);
    const lineA = petPick(ca.about).replace(/\{user\}/g, name);
    const lineB = petPick(cb.reply);
    petSay(a, lineA, 5200);
    const t1 = setTimeout(() => petSay(b, lineB, 4600, { pose: "happy" }), 1700);
    const t2 = setTimeout(() => {
      petHideBubbles();
      [a, b].forEach((it) => {
        it.busy = false;
        it.state = "idle";
        it.el.classList.remove("resting", "thinking");
        petPose(it, "idle");
        it.nextAt = performance.now() + petRand(1500, 4500);
      });
      petState.talking = false;
    }, 6500);
    petState.sayTimers.push(t1, t2);
  });
}

function petDirector() {
  if (!petState.running) return;
  if (!petState.talking && !document.hidden) {
    const r = Math.random();
    if (r < 0.42) petChatterScene();
    else if (r < 0.68) {
      const it = petPick(petState.items.filter(x => !x.busy));
      if (it) petThink(it);
    } else {
      const it = petPick(petState.items.filter(x => !x.busy));
      if (it) petJump(it);
    }
  }
  petState.director = setTimeout(petDirector, petRand(2800, 5200));
}

function obStartPets() {
  const wrap = $("#ob-pets");
  if (!wrap) return;
  obBuildPets();
  petState.w = window.innerWidth;
  petState.h = window.innerHeight;
  petState.running = true;
  wrap.classList.add("on");
  petState.items.forEach((it) => {
    const size = Math.round(82 * it.scale);
    it.el.style.width = `${size}px`;
    it.el.style.height = `${size}px`;
    it.it = it;
    const start = petFreeSpot(size, size);
    if (!it.placed) {
      it.x = start.x;
      it.y = start.y;
      it.targetX = it.x;
      it.targetY = it.y;
      it.placed = true;
    }
    petPose(it, "idle");
    petPlace(it);
    it.el.classList.add("walking");
    it.state = "walking";
    const goal = petFreeSpot(size, size);
    it.targetX = goal.x;
    it.targetY = goal.y;
    it.nextAt = performance.now() + petRand(1500, 4000);
    it.busy = false;
  });
  if (petState.raf) cancelAnimationFrame(petState.raf);
  let last = performance.now();
  const step = (now) => {
    if (!petState.running) return;
    const dt = Math.min(0.05, (now - last) / 1000);
    last = now;
    petState.w = window.innerWidth;
    petState.h = window.innerHeight;
    const card = $(".onboard-card")?.getBoundingClientRect();
    petState.items.forEach((it) => {
      const pw = it.el.offsetWidth || 82;
      const ph = it.el.offsetHeight || 82;
      if (it.state === "walking" || it.state === "running") {
        const speed = it.state === "running" ? it.speed * 1.85 : it.speed;
        const dx = it.targetX - it.x;
        const dy = it.targetY - it.y;
        if (Math.abs(dx) > 3) {
          it.dir = dx < 0 ? -1 : 1;
          it.x += Math.sign(dx) * Math.min(Math.abs(dx), speed * dt);
        }
        if (Math.abs(dy) > 3) it.y += Math.sign(dy) * Math.min(Math.abs(dy), speed * 0.55 * dt);
        it.frameT += dt;
        if (it.frameT > (it.state === "running" ? 0.09 : 0.14)) {
          it.frameT = 0;
          it.frame = (it.frame + 1) % OB_PET_WALK.length;
          petPose(it, it.state === "running" ? OB_PET_RUN[it.frame] : OB_PET_WALK[it.frame]);
        }
        if (Math.abs(dx) <= 3 && Math.abs(dy) <= 3) {
          it.state = "idle";
          it.el.classList.remove("walking", "hurrying");
          petPose(it, "idle");
          it.nextAt = performance.now() + petRand(1200, 4300);
        }
      } else if (it.hop > 0 || it.hopV > 0) {
        it.hopV -= 920 * dt;
        it.hop = Math.max(0, it.hop + it.hopV * dt);
        if (it.hop <= 0 && it.hopV < 0) { it.hop = 0; it.hopV = 0; }
      } else if (it.state === "idle" && !it.busy && now > it.nextAt) {
        petWander(it);
      } else if ((it.state === "resting" || it.state === "thinking") && !it.busy && now > it.nextAt) {
        it.state = "idle";
        it.el.classList.remove("resting", "thinking");
        petPose(it, "idle");
        it.nextAt = performance.now() + petRand(900, 2600);
      }
      // soft avoidance: never stand on top of another character
      petState.items.forEach((other) => {
        if (other === it) return;
        if (Math.abs(other.x - it.x) < 22 && Math.abs(other.y - it.y) < 14 && it.state !== "walking") {
          it.x += it.x < other.x ? -18 : 18;
        }
      });
      petPlace(it);
    });
    petState.raf = requestAnimationFrame(step);
  };
  petState.raf = requestAnimationFrame(step);
  clearTimeout(petState.director);
  petState.director = setTimeout(petDirector, petRand(2600, 4800));
}

function obStopPets() {
  petState.running = false;
  petState.talking = false;
  if (petState.raf) cancelAnimationFrame(petState.raf);
  clearTimeout(petState.director);
  petState.sayTimers.forEach(clearTimeout);
  petState.sayTimers = [];
  petState.raf = 0;
  petState.director = 0;
  const wrap = $("#ob-pets");
  if (wrap) {
    wrap.classList.remove("on");
    wrap.innerHTML = "";
    delete wrap.dataset.ready;
  }
  petState.items.forEach((it) => { clearTimeout(it.sayTimer); it.busy = false; });
  petState.items = [];
}

function obPetGreet(id, it) {
  const p = obPetProfile(id);
  const line = obLine("intros", id, p.name) || p.tagline || "Hi!";
  petHideBubbles();
  petSay(it, line, Math.max(3200, Math.min(9000, line.length * 95)), { pose: "happy" });
  if (!petState.talking) {
    it.el.classList.remove("walking", "hurrying", "resting");
    it.state = "idle";
    it.nextAt = performance.now() + 4200;
  }
  speak(line, p);
  setTimeout(() => {
    if (it.state === "idle" || it.state === "thinking") petPose(it, "idle");
  }, 1200);
}

function showOnboarding() {
  $("#lock").classList.add("hidden");
  $("#app").classList.add("hidden");
  $("#onboard").classList.remove("hidden");
  S.ob = { step: 1, faceShots: [], faceUploaded: false, voiceReady: S.voiceCount > 0, busy: false };
  S.obLastSpokenStep = 0;
  obClearFace();
  $("#ob-name").value = S.userName || "";
  $("#ob-gender").value = S.userGender || "prefer_not_to_say";
  syncLanguageSelects();
  $("#ob-voice-path").textContent = `${S.voiceDir || "pixi\\Voice profile"}\\models\\`;
  $("#ob-app-lock").checked = !!S.appLock;
  $("#ob-pin").value = "";

  const active = S.personas.find(p => p.id === S.personaId) || S.personas[0] || {};
  const activeKey = (active.name || "").toLowerCase();
  S.obPersonaKey = OB_PRESETS[activeKey] ? activeKey : (active.voice_id && OB_PRESETS[active.voice_id] ? active.voice_id : null);
  S.obAvatarUrl = active.avatar_img || OB_PRESETS[S.obPersonaKey || "pixi"].avatar_img;
  if (active.name) {
    $("#ob-persona-name").value = active.name;
    $("#ob-role").value = active.role || OB_PRESETS.pixi.role;
    $("#ob-tagline").value = active.tagline || "";
    $("#ob-prompt").value = active.system_prompt || "";
    $("#ob-color").value = active.color || "#22d3ee";
    $("#ob-avatar").value = active.avatar || active.name[0];
    $$(".ob-preset").forEach(b => b.classList.toggle("active", b.dataset.preset === S.obPersonaKey));
  } else {
    obApplyPreset("pixi", { silent: true });
  }
  fillVoiceSelect("ob-voice", active.voice_id || OB_PRESETS[S.obPersonaKey || "pixi"].voice_id || "pixi");
  renderAvatarGallery("ob-avatar-gallery", S.obAvatarUrl);
  wireAvatarGallery("ob-avatar-gallery", (url) => { S.selectedAvatar = url; S.obAvatarUrl = url; obUpdatePreview(); });
  S.selectedAvatar = S.obAvatarUrl;
  obVoiceStatus();
  obUpdatePreview();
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
  if (step === 1) obStartPets(); else obStopPets();
  if (step === 3) obStartCamera(); else obStopCamera();
  if (step === 5) obRenderSummary();
  if (Number(S.obLastSpokenStep) !== step) {
    S.obLastSpokenStep = step;
    obNarrateStep(step);
  }
  // Warm the next step's voice so it plays with less delay.
  if (step < 5) obPrefetchStep(step + 1);
}

function obRenderSummary() {
  const box = $("#ob-summary");
  if (!box) return;
  const genderLabels = { male: "Male (he/him)", female: "Female (she/her)", prefer_not_to_say: "Prefer not to say (they/them)" };
  const g = $("#ob-gender")?.value || "prefer_not_to_say";
  const rows = [
    ["You", $("#ob-name").value.trim() || "-"],
    ["Pronouns", genderLabels[g] || genderLabels.prefer_not_to_say],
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

const VOICE_SENTENCES = {
  en: [
    "PIXI, open my project folder and tell me what changed today.",
    "The quick brown fox jumps over the lazy dog while the system checks the microphone.",
    "Atlas, set a reminder for nine tomorrow morning and read it back to me.",
  ],
  hi: [
    "à¤ªà¤¿à¤•à¥à¤¸à¥€, à¤®à¥‡à¤°à¤¾ à¤ªà¥à¤°à¥‹à¤œà¥‡à¤•à¥à¤Ÿ à¤«à¤¼à¥‹à¤²à¥à¤¡à¤° à¤–à¥‹à¤²à¥‹ à¤”à¤° à¤¬à¤¤à¤¾à¤“ à¤†à¤œ à¤•à¥à¤¯à¤¾ à¤¬à¤¦à¤²à¤¾ à¤¹à¥ˆà¥¤",
    "à¤†à¤œ à¤¸à¥à¤¬à¤¹ à¤®à¥Œà¤¸à¤® à¤¸à¤¾à¤«à¤¼ à¤¥à¤¾ à¤”à¤° à¤®à¥ˆà¤‚à¤¨à¥‡ à¤…à¤ªà¤¨à¤¾ à¤ªà¥‚à¤°à¤¾ à¤•à¤¾à¤® à¤¸à¤®à¤¯ à¤ªà¤° à¤ªà¥‚à¤°à¤¾ à¤•à¤¿à¤¯à¤¾à¥¤",
    "à¤®à¥€à¤°à¤¾, à¤•à¤² à¤¸à¥à¤¬à¤¹ à¤¨à¥Œ à¤¬à¤œà¥‡ à¤•à¤¾ à¤°à¤¿à¤®à¤¾à¤‡à¤‚à¤¡à¤° à¤²à¤—à¤¾à¤“ à¤”à¤° à¤®à¥à¤à¥‡ à¤¯à¤¾à¤¦ à¤¦à¤¿à¤²à¤¾à¤¨à¤¾à¥¤",
  ],
  ur: [
    "Ù¾Ú©Ø³ÛŒØŒ Ù…ÛŒØ±Ø§ Ù¾Ø±ÙˆØ¬ÛŒÚ©Ù¹ ÙÙˆÙ„ÚˆØ± Ú©Ú¾ÙˆÙ„Ùˆ Ø§ÙˆØ± Ø¨ØªØ§Ø¤ Ø¢Ø¬ Ú©ÛŒØ§ Ø¨Ø¯Ù„Ø§ ÛÛ’Û”",
    "Ø¢Ø¬ ØµØ¨Ø­ Ù…ÙˆØ³Ù… ØµØ§Ù ØªÚ¾Ø§ Ø§ÙˆØ± Ù…ÛŒÚº Ù†Û’ Ø§Ù¾Ù†Ø§ Ø³Ø§Ø±Ø§ Ú©Ø§Ù… ÙˆÙ‚Øª Ù¾Ø± Ù…Ú©Ù…Ù„ Ú©ÛŒØ§Û”",
    "Ù…ÛŒØ±Ø§ØŒ Ú©Ù„ ØµØ¨Ø­ Ù†Ùˆ Ø¨Ø¬Û’ Ú©Ø§ ÛŒØ§Ø¯ Ø¯ÛØ§Ù†ÛŒ Ù„Ú¯Ø§Ø¤ Ø§ÙˆØ± Ù…Ø¬Ú¾Û’ ÛŒØ§Ø¯ Ø¯Ù„Ø§Ù†Ø§Û”",
  ],
  roman: [
    "Pixi, mera project folder kholo aur batao aaj kya badla hai.",
    "Aaj subah mausam saaf tha aur maine apna poora kaam waqt par poora kiya.",
    "Mira, kal subah nau baje ka reminder lagao aur mujhe yaad dilana.",
  ],
};

function voiceSentences() {
  return VOICE_SENTENCES[uiLang()] || VOICE_SENTENCES.en;
}

let voiceRecActive = null;
let voiceRecCancel = null;

let _pendingSpeak = null;
function queueSpeak(text, persona) { _pendingSpeak = { text, persona }; }
function flushPendingSpeak() {
  if (!_pendingSpeak) return;
  const p = _pendingSpeak;
  _pendingSpeak = null;
  speak(p.text, p.persona);
}
["pointerdown", "keydown", "touchstart"].forEach((evt) => {
  window.addEventListener(evt, flushPendingSpeak, { passive: true });
});

function closeVoiceModal() {
  $("#voice-modal")?.classList.add("hidden");
  if (voiceRecCancel) { const fn = voiceRecCancel; voiceRecCancel = null; fn(); }
}

function promptVoiceSamples(count = 3) {
  return new Promise((resolve, reject) => {
    const modal = $("#voice-modal");
    const sentences = voiceSentences();
    const total = Math.min(count, sentences.length);
    let idx = 0;
    const samples = [];
    let done = false;
    let cancelled = false;
    let busy = false;

    const startBtn = $("#voice-start");
    const closeBtn = $("#voice-modal-close");
    const cancelBtn = $("#voice-cancel");
    const hearBtn = $("#voice-hear");
    const status = $("#voice-rec-status");
    const fill = $("#voice-meter-fill");
    const dots = $$("#voice-rec-dots b");

    const cleanup = () => {
      startBtn.onclick = closeBtn.onclick = cancelBtn.onclick = hearBtn.onclick = null;
      voiceRecActive = null;
      voiceRecCancel = null;
      clearInterval(modal._meter);
      modal.classList.add("hidden");
    };
    const finish = (err) => {
      if (done) return;
      done = true;
      if (!cancelled && voiceRecActive) {
        try { stopRecording(voiceRecActive).catch(() => {}); } catch { /* noop */ }
        voiceRecActive = null;
      }
      cleanup();
      if (err) reject(err);
      else resolve(samples);
    };
    voiceRecCancel = () => {
      if (done) return;
      cancelled = true;
      done = true;
      if (voiceRecActive) {
        try { stopRecording(voiceRecActive).catch(() => {}); } catch { /* noop */ }
        voiceRecActive = null;
        S.busy = false;
      }
      cleanup();
      reject(new Error("Recording cancelled."));
    };

    const render = () => {
      $("#voice-rec-count").textContent = `Sample ${idx + 1} of ${total}`;
      $("#voice-sentence").textContent = sentences[idx];
      dots.forEach((d, i) => {
        d.classList.toggle("done", i < idx);
        d.classList.toggle("active", i === idx);
      });
      fill.style.width = "0%";
      status.className = "voice-rec-status";
      status.textContent = "Press start, then read the sentence in a natural voice.";
      startBtn.disabled = false;
      startBtn.textContent = idx === 0 ? "Start recording" : "Record next sample";
      startBtn.classList.add("primary");
    };

    const recordOne = async () => {
      if (busy || done) return;
      busy = true;
      startBtn.disabled = true;
      startBtn.textContent = "Recording...";
      status.className = "voice-rec-status recording";
      status.textContent = "Recording now - read the sentence exactly as shown.";
      const started = performance.now();
      const ms = 4200;
      clearInterval(modal._meter);
      modal._meter = setInterval(() => {
        const pct = Math.min(100, ((performance.now() - started) / ms) * 100);
        fill.style.width = `${pct}%`;
      }, 80);
      try {
        S.busy = true;
        const rec = await startRecording();
        voiceRecActive = rec;
        await new Promise(r => setTimeout(r, ms));
        const blob = await stopRecording(rec);
        voiceRecActive = null;
        S.busy = false;
        if (done || cancelled) return;
        clearInterval(modal._meter);
        fill.style.width = "100%";
        if (!blob || blob.size < 5000) {
          busy = false;
          status.className = "voice-rec-status";
          status.textContent = "That sample was too quiet or too short. Try again a little louder.";
          startBtn.disabled = false;
          startBtn.textContent = "Try again";
          return;
        }
        samples.push(blob);
        idx += 1;
        busy = false;
        if (idx >= total) {
          status.className = "voice-rec-status good";
          status.textContent = "Three samples captured. Building your voiceprint...";
          finish(null);
        } else {
          setTimeout(render, 450);
        }
      } catch (err) {
        busy = false;
        S.busy = false;
        clearInterval(modal._meter);
        status.className = "voice-rec-status";
        status.textContent = err?.name === "NotAllowedError"
          ? "Microphone permission was denied. Allow it for this site and try again."
          : (err.message || "Could not record. Try again.");
        startBtn.disabled = false;
        startBtn.textContent = "Try again";
      }
    };

    startBtn.onclick = recordOne;
    closeBtn.onclick = cancelBtn.onclick = () => {
      if (voiceRecCancel) voiceRecCancel();
    };
    hearBtn.onclick = () => {
      if (S.busy) return;
      const p = (S.personas || []).find(x => x.id === S.personaId) || (obCurrentProfile ? obCurrentProfile() : null);
      speak(sentences[idx], p);
    };

    modal.classList.remove("hidden");
    render();
  });
}

async function obRecordVoice() {
  const name = $("#ob-name").value.trim() || "owner";
  const btn = $("#ob-voice-record");
  if (S.busy) return;
  btn.disabled = true;
  const status = $("#ob-voice-status");
  status.className = "ob-status";
  status.textContent = "Read the three sentences in the recording window...";
  try {
    const samples = await promptVoiceSamples(3);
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
    user_gender: $("#ob-gender").value || "prefer_not_to_say",
    language: $("#ob-lang").value,
    persona_name: $("#ob-persona-name").value.trim(),
    persona_role: $("#ob-role").value.trim(),
    persona_tagline: $("#ob-tagline").value.trim(),
    persona_prompt: $("#ob-prompt").value.trim(),
    persona_color: $("#ob-color").value,
    persona_avatar: $("#ob-avatar").value.trim(),
    persona_avatar_img: S.selectedAvatar || "/api/characters/pixi/images/avatar.webp",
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
    S.userGender = body.user_gender;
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
  /* visual is iframe now */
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
  /* language: every page, one setting */
  fillLanguageSelects();
  $$(".lang-select").forEach((sel) => {
    sel.addEventListener("change", () => applyLanguage(sel.value));
  });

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
  ["#ob-persona-name", "#ob-role", "#ob-tagline", "#ob-color", "#ob-voice"].forEach((sel) => {
    const el = $(sel);
    if (el) el.addEventListener(sel === "#ob-voice" ? "change" : "input", obUpdatePreview);
  });
  $("#ob-app-lock").addEventListener("change", obRenderSummary);
  $("#rerun-onboarding").onclick = rerunOnboarding;
  const obg = $("#ob-google-connect"); if (obg) obg.onclick = async () => {
    try {
      const client_id = ($("#ob-google-client-id")?.value || "").trim();
      const client_secret = ($("#ob-google-client-secret")?.value || "").trim();
      if (client_id || client_secret) {
        const body = {};
        if (client_id) body.client_id = client_id;
        if (client_secret) body.client_secret = client_secret;
        await api('/api/google/config', { method: 'POST', body: JSON.stringify(body) });
      }
      const res = await api('/api/google/connect');
      if (res.url) window.open(res.url,'_blank');
      toast('Google sign-in opened in browser. Complete consent there.','ok');
    } catch(e){ toast(e.message,'bad'); }
  };
  const obga = $("#ob-google-auto"); if (obga) obga.onclick = () => openGoogleSetupModal();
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
  syncLanguageSelects();
  $("#tts-toggle").onclick = () => {
    S.tts = !S.tts;
    localStorage.setItem("pixi_tts", S.tts ? "1" : "0");
    setTtsUi();
    if (!S.tts) stopSpeech();
  };
  setTtsUi();
  $("#set-neural-tts").onchange = (e) => {
    S.neuralTts = !!e.target.checked;
    localStorage.setItem("pixi_neural_tts", S.neuralTts ? "1" : "0");
    stopSpeech();
    toast(S.neuralTts ? "Neural character voices on." : "Using browser voices.", "ok");
  };
  $("#voice-modal").addEventListener("click", (e) => {
    if (e.target.id === "voice-modal" && !S.busy) closeVoiceModal();
  });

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
    /* visual is iframe now */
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
  });
  $$("#hub-suggestions li").forEach(li => li.onclick = () => {
    $("#hub-input").value = li.dataset.prompt;
    loadVisual(li.dataset.prompt);
  });
  $("#hub-go").onclick = () => loadVisual($("#hub-input").value);
  $("#hub-discard").onclick = () => discardVisual();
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
  async function refreshGoogleStatus() {
  try {
    const g = await api("/api/google/status");
    $("#google-status").textContent = g.connected ? `Connected${g.email ? " as " + g.email : ""}` : (g.configured ? "Configured, not connected." : "Not connected.");
    if (g.has_client) $("#set-google-client-id").placeholder = "Client ID saved (leave blank to keep)";
  } catch {
    $("#google-status").textContent = "Could not load Google status.";
  }
}
let _googleSetupPoll = null;
async function pollGoogleSetupStatus() {
  try {
    const s = await api('/api/google/setup/status');
    const msg = [s.stage, s.message].filter(Boolean).join(': ');
    const el = $('#google-setup-progress'); if (el) el.textContent = msg || '';
    const ob = $('#ob-google-progress'); if (ob) ob.textContent = msg || '';
    if (s.status === 'done' || s.status === 'error') { clearInterval(_googleSetupPoll); _googleSetupPoll = null; refreshGoogleStatus().catch(()=>{}); }
  } catch {}
}
function startGoogleSetupPolling() {
  clearInterval(_googleSetupPoll);
  pollGoogleSetupStatus();
  _googleSetupPoll = setInterval(pollGoogleSetupStatus, 3000);
}
const GOOGLE_SETUP_STEPS = [
  { id:'project', title:'Create / select Google Cloud project', url:'https://console.cloud.google.com/projectcreate', lines:[
    'Sign in with the Google account you want PIXI to use (if asked).',
    'Project name: PIXI Assistant',
    'Click Create, then wait until the project is selected.'
  ], fields:[['Project name','PIXI Assistant']] },
  { id:'cal', title:'Enable Google Calendar API', url:'https://console.cloud.google.com/apis/library/calendar-json.googleapis.com', lines:[
    'Make sure the PIXI Assistant project is selected at the top.',
    'Click ENABLE (or skip if it already says API enabled).'
  ], fields:[] },
  { id:'gmail', title:'Enable Gmail API', url:'https://console.cloud.google.com/apis/library/gmail.googleapis.com', lines:[
    'Make sure the same project is selected.',
    'Click ENABLE (or skip if it already says API enabled).'
  ], fields:[] },
  { id:'consent', title:'Configure OAuth consent screen', url:'https://console.cloud.google.com/apis/credentials/consent', lines:[
    'For a normal personal Gmail account: choose External (Internal is only for Google Workspace organizations).',
    'Fill App name, User support email, Developer contact email. Save/continue.',
    'On Audience/Test users: keep Publishing status = Testing and add your own Gmail address as a Test user.',
    'Important: when connecting later, sign in with the same Google account you added as Test user (otherwise Google shows access denied / waiting for developer).'
  ], fields:[['App name','PIXI Assistant'],['User support email','(your Google email)'],['Developer contact email','(your Google email)'],['Audience/User type','External (personal Gmail)'],['Publishing status','Testing'],['Test users','Add your own Gmail address']] },
  { id:'client', title:'Create OAuth client', url:'https://console.cloud.google.com/apis/credentials/oauthclient', lines:[
    'Application type: Web application.',
    'Name: PIXI Local OAuth.',
    'Add Authorized redirect URI exactly as shown below.',
    'Click Create, then copy the Client ID and Client Secret.'
  ], fields:[['Application type','Web application'],['Name','PIXI Local OAuth'],['Authorized redirect URI','http://127.0.0.1:8765/api/google/callback']] },
];
let _gsetupIndex = 0;
const _gsetupDone = new Set();
function renderGoogleSetup() {
  const step = GOOGLE_SETUP_STEPS[_gsetupIndex];
  const box = $('#gsetup-steps');
  box.innerHTML = `
    <div class="gsetup-step">
      <div class="row" style="justify-content:space-between;align-items:center;margin-bottom:8px">
        <h3 style="margin:0">${_gsetupIndex+1}. ${step.title}</h3>
        <button class="btn" id="gsetup-open-tab">Open this tab</button>
      </div>
      <ul style="margin:0 0 10px 18px">${step.lines.map(l=>`<li>${escapeHtml(l)}</li>`).join('')}</ul>
      ${step.fields.length ? `<div class="gsetup-fields">${step.fields.map(([k,v])=>`<div class="row" style="justify-content:space-between;gap:12px;padding:6px 0;border-bottom:1px solid var(--line,#333)"><span class="muted small">${escapeHtml(k)}</span><code style="user-select:all">${escapeHtml(v)}</code></div>`).join('')}</div>` : ''}
      <p class="muted small" style="margin-top:10px">After you complete this in Google, click <b>Mark step done</b>.</p>
    </div>`;
  $('#gsetup-counter').textContent = `Step ${_gsetupIndex+1} / ${GOOGLE_SETUP_STEPS.length}`;
  $('#gsetup-prev').disabled = _gsetupIndex === 0;
  $('#gsetup-next').textContent = _gsetupIndex === GOOGLE_SETUP_STEPS.length - 1 ? 'Finish setup' : 'Mark step done';
  $('#gsetup-final').classList.toggle('hidden', _gsetupIndex !== GOOGLE_SETUP_STEPS.length - 1);
  $('#gsetup-open-tab').onclick = () => window.open(step.url, '_blank');
}
function openGoogleSetupModal() {
  _gsetupIndex = 0;
  renderGoogleSetup();
  $('#google-setup-modal').classList.remove('hidden');
}
$('#gsetup-prev').onclick = () => { if (_gsetupIndex > 0) { _gsetupIndex--; renderGoogleSetup(); } };
$('#gsetup-next').onclick = () => {
  _gsetupDone.add(GOOGLE_SETUP_STEPS[_gsetupIndex].id);
  if (_gsetupIndex < GOOGLE_SETUP_STEPS.length - 1) { _gsetupIndex++; renderGoogleSetup(); }
  else { $('#gsetup-final').classList.remove('hidden'); toast('Setup steps completed. Save credentials and connect.', 'ok'); }
};
$('#gsetup-save').onclick = async () => {
  const client_id = $('#gsetup-client-id').value.trim();
  const client_secret = $('#gsetup-client-secret').value.trim();
  if (!client_id || !client_secret) return toast('Paste Client ID and Client Secret first.', 'bad');
  try {
    await api('/api/google/config', { method:'POST', body: JSON.stringify({client_id, client_secret}) });
    $('#gsetup-final-status').textContent = 'Credentials saved locally.';
    toast('Credentials saved.', 'ok');
  } catch(e){ toast(e.message, 'bad'); }
};
$('#gsetup-connect').onclick = async () => {
  try {
    const res = await api('/api/google/connect');
    if (res.url) window.open(res.url, '_blank');
    $('#gsetup-final-status').textContent = 'Google consent opened. Approve access in the browser.';
  } catch(e){ toast(e.message, 'bad'); }
};

const gas = $("#google-auto-setup"); if (gas) gas.onclick = () => openGoogleSetupModal();
$("#google-connect").onclick = async () => {
  const client_id = $("#set-google-client-id").value.trim();
  const client_secret = $("#set-google-client-secret").value.trim();
  try {
    if (client_id || client_secret) {
      const body = {};
      if (client_id) body.client_id = client_id;
      if (client_secret) body.client_secret = client_secret;
      await api("/api/google/config", { method: "POST", body: JSON.stringify(body) });
    }
    const res = await api("/api/google/connect");
    if (res.url) window.open(res.url, "_blank");
    toast("Google sign-in opened in browser. Finish consent, then reopen Settings to see status.", "ok");
  } catch (e) { toast(e.message, "bad"); }
};
$("#google-disconnect").onclick = async () => {
  try { await api("/api/google/disconnect", { method: "POST" }); toast("Google disconnected.", "ok"); await refreshGoogleStatus(); }
  catch (e) { toast(e.message, "bad"); }
};
const _openSettingsOrig = openSettings;
openSettings = async function() { await _openSettingsOrig(); await refreshGoogleStatus().catch(()=>{}); };
const _osBtn = $("#open-settings"); if (_osBtn) _osBtn.onclick = openSettings;

  $("#voice-import").onclick = importPackages;
  $("#voice-new-record").onclick = async () => {
    const name = $("#voice-new-name").value.trim();
    if (!name) return toast("Enter a name first.", "bad");
    try {
      const samples = await promptVoiceSamples(3);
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
  window.addEventListener("beforeunload", () => { if (S.ws) S.ws.close(); });
}

/* ------------------------------------------------------------------ */
/* orb: dotted mesh sphere that reacts to voice/listening */
/* ------------------------------------------------------------------ */
let _orbRAF = 0;
function initOrb() {
  const c = document.getElementById("orb-canvas");
  if (!c) return;
  const ctx = c.getContext("2d");
  const N = 220;
  const pts = [];
  const golden = Math.PI * (3 - Math.sqrt(5));
  for (let i = 0; i < N; i++) {
    const y = 1 - (i / (N - 1)) * 2;
    const r = Math.sqrt(Math.max(0, 1 - y * y));
    const t = golden * i;
    pts.push({ x: Math.cos(t) * r, y: y, z: Math.sin(t) * r });
  }
  // precompute a few neighbor links for mesh feel
  const links = [];
  for (let i = 0; i < N; i++) {
    let b1 = -1, b2 = -1, d1 = 9, d2 = 9;
    for (let j = i + 1; j < N; j++) {
      const dx = pts[i].x - pts[j].x, dy = pts[i].y - pts[j].y, dz = pts[i].z - pts[j].z;
      const d = dx*dx + dy*dy + dz*dz;
      if (d < d1) { d2 = d1; b2 = b1; d1 = d; b1 = j; }
      else if (d < d2) { d2 = d; b2 = j; }
    }
    if (b1 >= 0 && d1 < 0.12) links.push([i, b1]);
    if (b2 >= 0 && d2 < 0.16) links.push([i, b2]);
  }
  let t0 = performance.now();
  function frame(now) {
    _orbRAF = requestAnimationFrame(frame);
    const dt = Math.min(0.05, (now - t0) / 1000);
    t0 = now;
    const w = c.width, h = c.height;
    ctx.clearRect(0, 0, w, h);
    const orb = document.getElementById("orb");
    const listening = orb?.classList.contains("listening") || orb?.classList.contains("rec");
    const speaking = !!(S.ttsAudio && !S.ttsAudio.paused) || (window.speechSynthesis && window.speechSynthesis.speaking);
    const busy = !!S.busy;
    const target = speaking ? 1.0 : listening ? 0.75 : busy ? 0.35 : 0.12;
    S._orbEnergy = (S._orbEnergy || 0) + (target - (S._orbEnergy || 0)) * Math.min(1, dt * 6);
    const e = S._orbEnergy;
    const time = now * 0.001;
    const rotY = time * (0.35 + e * 0.8);
    const rotX = 0.35 + Math.sin(time * 0.7) * 0.08 + e * 0.12;
    const baseR = Math.min(w, h) * (0.30 + e * 0.03);
    const cx = w / 2, cy = h / 2;
    // glow
    const g = ctx.createRadialGradient(cx, cy, baseR * 0.2, cx, cy, baseR * 1.7);
    g.addColorStop(0, `rgba(34,211,238,${0.10 + e*0.10})`);
    g.addColorStop(0.5, `rgba(52,211,153,${0.04 + e*0.06})`);
    g.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = g;
    ctx.fillRect(0,0,w,h);

    const proj = [];
    for (let i = 0; i < N; i++) {
      const p0 = pts[i];
      // voice distortion: radial wobble based on angle + time
      const wobble = 1 + (Math.sin(time * (2.2 + e*4.0) + p0.y * 6.0 + p0.x * 3.0) * 0.06 * e)
                        + (Math.sin(time * (4.5 + e*6.0) + p0.z * 8.0) * 0.04 * e);
      let x = p0.x * wobble, y = p0.y * wobble, z = p0.z * wobble;
      // rotate Y
      const cosY = Math.cos(rotY), sinY = Math.sin(rotY);
      let x1 = x * cosY + z * sinY; let z1 = -x * sinY + z * cosY;
      // rotate X
      const cosX = Math.cos(rotX), sinX = Math.sin(rotX);
      let y1 = y * cosX - z1 * sinX; let z2 = y * sinX + z1 * cosX;
      const persp = 1.8 / (1.8 - z2 * 0.6);
      proj.push({ x: cx + x1 * baseR * persp, y: cy + y1 * baseR * persp, z: z2, p: persp });
    }

    // mesh lines
    ctx.lineWidth = 0.6;
    for (let k = 0; k < links.length; k++) {
      const a = proj[links[k][0]], b = proj[links[k][1]];
      const az = (a.z + b.z) / 2;
      const alpha = (0.03 + Math.max(0, az) * 0.07) * (0.7 + e * 0.8);
      if (alpha <= 0.005) continue;
      ctx.strokeStyle = `rgba(120, 240, 255, ${alpha.toFixed(3)})`;
      ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
    }

    // dots
    for (let i = 0; i < N; i++) {
      const p = proj[i];
      const depth = (p.z + 1) / 2; // 0..1
      const alpha = 0.15 + depth * 0.75;
      const size = (0.9 + depth * 1.8) * (1 + e * 0.25);
      const rC = Math.round(40 + depth * 40);
      const gC = Math.round(210 + depth * 30);
      const bC = Math.round(230 + depth * 25);
      ctx.fillStyle = `rgba(${rC},${gC},${bC},${alpha.toFixed(3)})`;
      ctx.beginPath(); ctx.arc(p.x, p.y, size, 0, Math.PI * 2); ctx.fill();
    }
    // core pulse
    const coreR = baseR * (0.18 + e * 0.12);
    const cg = ctx.createRadialGradient(cx, cy, 0, cx, cy, coreR);
    cg.addColorStop(0, `rgba(180,255,255,${0.12 + e*0.18})`);
    cg.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = cg;
    ctx.beginPath(); ctx.arc(cx, cy, coreR, 0, Math.PI*2); ctx.fill();
  }
  _orbRAF = requestAnimationFrame(frame);
}

async function boot() {
  bind();
  initOrb();
  S.token = sessionStorage.getItem("pixi_token") || "";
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


